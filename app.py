import argparse
import base64
import io
import json
import mimetypes
import random
import re
import secrets
import sqlite3
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from cryptography.fernet import Fernet
from flask import Flask, abort, g, jsonify, request, send_file, session
from werkzeug.exceptions import HTTPException
from werkzeug.security import check_password_hash, generate_password_hash

from attachments import download_attachment, list_attachments, read_uploads, save_attachments
from answer_export import beijing_timestamp, workbook_bytes
from classroom_core import (JSON_LIMIT, UPLOAD_LIMIT, course_access, create_course, csv_bytes, data, db,
                            delete_course, future_due, group_in, identifier, instructor, one, require, rows,
                            task_in, user, value)
from homework import homework
from models_api import DIRECT_PROMPT_VERSION, DIRECT_SYSTEM_PROMPT, PROMPT_VERSION, SYSTEM_PROMPT, ModelError, complete, endpoint
from schedule import schedule
from storage import initialize, load_secret, models_for, now


ROOT = Path(__file__).resolve().parent
ADMIN_ACCOUNT = "管理员"
# Some Windows installations map .js to text/plain, which nosniff blocks.
mimetypes.add_type("text/javascript", ".js")
app = Flask(__name__, static_folder="static", static_url_path="/assets")
app.config.update(MAX_CONTENT_LENGTH=UPLOAD_LIMIT, MAX_FORM_MEMORY_SIZE=JSON_LIMIT, SESSION_COOKIE_HTTPONLY=True,
                  SESSION_COOKIE_SAMESITE="Strict", PERMANENT_SESSION_LIFETIME=timedelta(hours=12))
app.register_blueprint(homework)
app.register_blueprint(schedule)
workers = ThreadPoolExecutor(max_workers=4, thread_name_prefix="classroom-ai")
slots = threading.BoundedSemaphore(12)


def configure(directory, secure_cookie=False):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    secret = load_secret(directory / "server.key")
    app.config.update(DATABASE=directory / "classroom.sqlite",
                      SECRET_KEY=secret, SESSION_COOKIE_SECURE=secure_cookie)
    app.extensions["key_cipher"] = Fernet(base64.urlsafe_b64encode(secret))
    initialize(app.config["DATABASE"])


@app.teardown_appcontext
def close_db(_error):
    connection = g.pop("db", None)
    if connection is not None:
        connection.close()


@app.before_request
def prepare_request():
    if request.path.startswith("/api/") and request.method != "GET":
        multipart = (request.mimetype == "multipart/form-data"
                     and request.endpoint in {"add_task", "homework.preview", "homework.assignments"})
        require(request.headers.get("X-Classroom") == "1" and (request.is_json or multipart), "请求来源无效。", 403)
        if request.is_json:
            require(len(request.get_data(cache=True)) <= JSON_LIMIT, "请求的数据过大。", 413)
    g.user = None
    if request.path.startswith("/api/") and "uid" in session:
        g.user = one("SELECT id,username,name,role FROM users WHERE id=? AND disabled_at IS NULL AND session_version=?",
                     (session["uid"], session.get("version", 0)))
        if not g.user:
            session.clear()


@app.after_request
def headers(response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; "
        "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
    )
    if request.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.errorhandler(HTTPException)
def http_error(error):
    return jsonify(error=error.description), error.code


@app.errorhandler(sqlite3.IntegrityError)
def database_conflict(_error):
    return jsonify(error="该名称或账号已存在，请修改后重试。"), 409


@app.get("/")
def index():
    return app.send_static_file("index.html")


def create_user(username, password, name, role):
    require((role == "admin" and username == ADMIN_ACCOUNT) or re.fullmatch(r"[a-zA-Z0-9._-]{3,40}", username),
            "账号使用 3–40 位字母、数字、点或短横线。")
    require(8 <= len(password) <= 128, "密码需为 8–128 个字符。")
    return db().execute("INSERT INTO users(username,password,name,role) VALUES(?,?,?,?)",
                        (username.lower(), generate_password_hash(password), name, role)).lastrowid


def sign_in(user_id, version=0):
    session.clear()
    session.permanent = True
    session["uid"] = user_id
    session["version"] = version


def setup_needed():
    return not one("SELECT 1 FROM users WHERE role IN ('teacher','admin') LIMIT 1")


@app.get("/api/session")
def who_am_i():
    local_teacher = g.user and g.user["role"] == "teacher" and request.remote_addr in ("127.0.0.1", "::1")
    return jsonify(user=dict(g.user) if g.user else None, setup=setup_needed(),
                   can_setup_admin=bool(local_teacher and not one("SELECT 1 FROM users WHERE role='admin' LIMIT 1")))


@app.post("/api/setup")
def setup():
    require(request.remote_addr in ("127.0.0.1", "::1"), "请在服务器本机初始化教师账号。", 403)
    details = data()
    username = value(details, "username", 40)
    with db():
        db().execute("BEGIN IMMEDIATE")
        require(setup_needed(), "教师账号已初始化。", 409)
        teacher_id = create_user(username, value(details, "password", 128, strip=False),
                                 value(details, "name", 40), "teacher")
    sign_in(teacher_id)
    return jsonify(ok=True)


@app.post("/api/login")
def login():
    details = data()
    record = one("SELECT * FROM users WHERE username=? AND disabled_at IS NULL", (value(details, "username", 40).lower(),))
    password = value(details, "password", 128, strip=False)
    require(record and check_password_hash(record["password"], password), "账号或密码错误。", 401)
    if record["role"] == "student":
        require(one("SELECT 1 FROM members WHERE user_id=? AND removed_at IS NULL LIMIT 1", (record["id"],)),
                "该账号当前未加入任何班级。", 403)
    sign_in(record["id"], record["session_version"])
    return jsonify(ok=True)


@app.post("/api/logout")
def logout():
    session.clear()
    return jsonify(ok=True)


@app.post("/api/teacher/profile")
def teacher_profile():
    teacher = user("teacher")
    with db():
        db().execute("UPDATE users SET name=? WHERE id=?", (value(data(), "name", 40), teacher["id"]))
    return jsonify(ok=True)


@app.post("/api/admin/setup")
def setup_admin():
    user("teacher")
    require(request.remote_addr in ("127.0.0.1", "::1"), "请在服务器本机初始化管理员。", 403)
    password = value(data(), "password", 128, strip=False)
    with db():
        db().execute("BEGIN IMMEDIATE")
        require(not one("SELECT 1 FROM users WHERE role='admin' LIMIT 1"), "管理员账号已初始化。", 409)
        create_user(ADMIN_ACCOUNT, password, ADMIN_ACCOUNT, "admin")
    return jsonify(ok=True)


@app.get("/api/admin/accounts")
def admin_accounts():
    user("admin")
    return jsonify(rows("SELECT u.id,u.username,u.name,u.role,u.disabled_at,"
                        "(SELECT COUNT(*) FROM courses WHERE teacher_id=u.id) AS course_count FROM users u "
                        "WHERE u.role IN ('teacher','admin') AND u.deleted_at IS NULL ORDER BY u.id"))


@app.post("/api/admin/teachers")
def admin_add_teacher():
    user("admin")
    details = data()
    username = value(details, "username", 40)
    with db():
        teacher_id = create_user(username, value(details, "password", 128, strip=False), value(details, "name", 40), "teacher")
    return jsonify(id=teacher_id)


@app.post("/api/admin/teachers/<int:teacher_id>")
def admin_teacher_name(teacher_id):
    user("admin")
    with db():
        changed = db().execute("UPDATE users SET name=? WHERE id=? AND role='teacher' AND deleted_at IS NULL",
                               (value(data(), "name", 40), teacher_id))
        require(changed.rowcount, "教师账号不存在。", 404)
    return jsonify(ok=True)


@app.post("/api/admin/teachers/<int:teacher_id>/status")
def admin_teacher_status(teacher_id):
    user("admin")
    active = data().get("active")
    require(type(active) is bool, "请选择有效的账号状态。")
    with db():
        changed = db().execute(
            "UPDATE users SET disabled_at=?,session_version=session_version+? "
            "WHERE id=? AND role='teacher' AND deleted_at IS NULL",
            (None if active else now(), int(not active), teacher_id),
        )
        require(changed.rowcount, "教师账号不存在。", 404)
    return jsonify(ok=True)


@app.post("/api/admin/teachers/<int:teacher_id>/delete")
def admin_delete_teacher(teacher_id):
    administrator = user("admin")
    confirmed = value(data(), "username", 40)
    with db():
        db().execute("BEGIN IMMEDIATE")
        teacher = one("SELECT id,username FROM users WHERE id=? AND role='teacher' AND deleted_at IS NULL", (teacher_id,))
        require(teacher, "教师账号不存在。", 404)
        require(confirmed == teacher["username"], "确认账号不匹配。", 409)
        moved = db().execute("UPDATE courses SET teacher_id=? WHERE teacher_id=?", (administrator["id"], teacher_id))
        timestamp = now()
        db().execute("UPDATE users SET deleted_at=?,disabled_at=?,session_version=session_version+1,"
                     "username=?,password='',name='已删除教师' WHERE id=?",
                     (timestamp, timestamp, f"~deleted-teacher-{teacher_id}", teacher_id))
    return jsonify(ok=True, moved_courses=moved.rowcount)


@app.route("/api/courses", methods=["GET", "POST"])
def courses():
    actor = user()
    if request.method == "POST":
        instructor()
        with db():
            db().execute("BEGIN IMMEDIATE")
            teacher = actor if actor["role"] == "teacher" else one(
                "SELECT id FROM users WHERE role='teacher' AND disabled_at IS NULL ORDER BY id LIMIT 1"
            ) or actor
            course_id = create_course(value(data(), "title", 80), teacher["id"])
        return jsonify(id=course_id)
    if actor["role"] == "admin":
        return jsonify(rows("SELECT id,title FROM courses ORDER BY id"))
    if actor["role"] == "teacher":
        return jsonify(rows("SELECT id,title FROM courses WHERE teacher_id=? ORDER BY id", (actor["id"],)))
    user("student")
    return jsonify(rows("SELECT c.id,c.title FROM members m JOIN courses c ON c.id=m.course_id "
                        "WHERE m.user_id=? AND m.removed_at IS NULL ORDER BY c.id", (actor["id"],)))


@app.post("/api/courses/<int:course_id>/rename")
def rename_class(course_id):
    title = value(data(), "title", 80)
    with db():
        db().execute("BEGIN IMMEDIATE")
        course_access(course_id, True)
        db().execute("UPDATE courses SET title=? WHERE id=?", (title, course_id))
    return jsonify(ok=True)


@app.post("/api/courses/<int:course_id>/delete")
def delete_class(course_id):
    title = value(data(), "title", 80)
    with db():
        db().execute("BEGIN IMMEDIATE")
        course, _ = course_access(course_id, True)
        require(title == course["title"], "班级名称不一致，请刷新后确认。", 409)
        delete_course(course_id)
    return jsonify(ok=True)


def catalog(configured_ids=None):
    result = rows("SELECT id,name,alias,base_url,model_name,thinking,secret <> '' AS configured FROM models ORDER BY id")
    if configured_ids is None:
        return result
    return [{key: item[key] for key in ("id", "name", "alias")}
            for item in result if item["configured"] and item["id"] in configured_ids]


@app.get("/api/courses/<int:course_id>")
def course_details(course_id):
    course, member = course_access(course_id)
    common = {"id": course_id, "title": course["title"], "dm_mode": course["dm_mode"], "export_dm": course["export_dm"],
              "ai_dm_enabled": bool(course["ai_dm_enabled"])}
    if member is None:
        groups = rows("SELECT * FROM groups_ WHERE course_id=? ORDER BY id", (course_id,))
        for group in groups:
            if group["enabled_models"] is not None:
                group["enabled_models"] = json.loads(group["enabled_models"])
        return jsonify(**common, groups=groups, enabled_models=models_for(course), models=catalog(),
                       members=rows("SELECT m.user_id,m.group_id,m.research_id,m.student_number,u.name,u.username FROM members m "
                                    "JOIN users u ON u.id=m.user_id WHERE m.course_id=? AND m.removed_at IS NULL "
                                    "AND u.disabled_at IS NULL ORDER BY m.research_id", (course_id,)),
                       tasks=course_tasks(course_id))
    group_id = member["group_id"]
    group = group_in(course_id, group_id) if group_id else None
    classmates = []
    if course["dm_mode"] != "off":
        classmates = rows("SELECT u.id,u.name,m.group_id FROM members m JOIN users u ON u.id=m.user_id "
                          "WHERE m.course_id=? AND m.user_id<>? AND m.removed_at IS NULL AND u.disabled_at IS NULL "
                          "AND (?='class' OR m.group_id=?) ORDER BY m.research_id",
                          (course_id, member["user_id"], course["dm_mode"], group_id))
    models = catalog(models_for(course, group))
    return jsonify(**common, research_id=member["research_id"], group=dict(group) if group else None,
                   classmates=classmates, models=models, ai_private=direct_rooms(course, member, models),
                   tasks=course_tasks(course_id, member))


def direct_rooms(course, member, models):
    enabled = {item["id"]: {**item, "writable": True} for item in models} if course["ai_dm_enabled"] else {}
    history = rows("SELECT DISTINCT bot.id,bot.name,bot.alias FROM messages m JOIN models bot ON bot.id=m.direct_model_id "
                   "WHERE m.course_id=? AND m.channel='ai_private' AND m.direct_user_id=? ORDER BY bot.id",
                   (course["id"], member["user_id"]))
    return [*enabled.values(), *({**item, "writable": False} for item in history if item["id"] not in enabled)]


def course_tasks(course_id, member=None):
    query = "SELECT * FROM tasks WHERE course_id=?"
    params = (course_id,)
    if member is not None:
        query += " AND (group_id IS NULL OR group_id=?)"
        params += (member["group_id"],)
    tasks = rows(query + " ORDER BY id DESC", params)
    for task in tasks:
        task["attachments"] = list_attachments("discussion", task["id"])
    return tasks


def selected_models(raw):
    require(isinstance(raw, list) and len(raw) <= 40, "请选择有效的模型。")
    ids = list(dict.fromkeys(identifier(item) for item in raw))
    available = {item["id"] for item in catalog() if item["configured"]}
    require(set(ids) <= available, "请先为选中的模型保存 API Key。")
    return json.dumps(ids)


@app.post("/api/courses/<int:course_id>/settings")
def course_settings(course_id):
    course_access(course_id, True)
    details = data()
    dm_mode = value(details, "dm_mode")
    require(dm_mode in ("off", "group", "class"), "私聊范围无效。")
    require(type(details.get("export_dm")) is bool, "导出设置无效。")
    ai_dm_enabled = details.get("ai_dm_enabled")
    require(ai_dm_enabled is None or type(ai_dm_enabled) is bool, "AI 私聊设置无效。")
    with db():
        db().execute("UPDATE courses SET dm_mode=?,export_dm=?,enabled_models=?,ai_dm_enabled=COALESCE(?,ai_dm_enabled) WHERE id=?",
                     (dm_mode, details["export_dm"], selected_models(details.get("models")), ai_dm_enabled, course_id))
    return jsonify(ok=True)


@app.post("/api/courses/<int:course_id>/groups")
def create_group(course_id):
    course_access(course_id, True)
    with db():
        group = db().execute("INSERT INTO groups_(course_id,name) VALUES(?,?)",
                             (course_id, value(data(), "name", 40))).lastrowid
    return jsonify(id=group)


@app.post("/api/courses/<int:course_id>/groups/<int:group_id>/models")
def group_models(course_id, group_id):
    course_access(course_id, True)
    group_in(course_id, group_id)
    choice = data().get("models")
    with db():
        db().execute("UPDATE groups_ SET enabled_models=? WHERE id=?",
                     (None if choice is None else selected_models(choice), group_id))
    return jsonify(ok=True)


@app.post("/api/courses/<int:course_id>/students")
def add_student(course_id):
    course_access(course_id, True)
    details = data()
    group_id = identifier(details.get("group_id"), True)
    if group_id:
        group_in(course_id, group_id)
    name = value(details, "name", 40)
    username = value(details, "username", 40, required=False).lower()
    student_number = value(details, "student_number", 40, required=False)
    with db():
        db().execute("BEGIN IMMEDIATE")
        prior_number = None
        if student_number:
            prior_number = one("SELECT u.username,u.name,u.disabled_at FROM members m JOIN users u ON u.id=m.user_id "
                               "WHERE m.course_id=? AND m.student_number=?", (course_id, student_number))
        if not username and prior_number:
            require(prior_number["name"] == name and prior_number["disabled_at"] is None, "该学号已有记录，请核对姓名。", 409)
            username = prior_number["username"]
        if not username:
            last = one("SELECT MAX(CAST(SUBSTR(username,8) AS INTEGER)) AS last FROM users "
                       "WHERE username GLOB 'student[0-9]*' AND SUBSTR(username,8) NOT GLOB '*[^0-9]*'")["last"] or 0
            username = f"student{last+1:02}"
        existing = one("SELECT id,role,disabled_at FROM users WHERE username=?", (username,))
        password = None
        if existing:
            require(existing["role"] == "student" and existing["disabled_at"] is None, "该账号不可用。", 409)
            student_id = existing["id"]
        else:
            password = student_number if len(student_number) >= 8 else secrets.token_urlsafe(10)
            student_id = create_user(username, password, name, "student")
        previous = one("SELECT removed_at FROM members WHERE course_id=? AND user_id=?", (course_id, student_id))
        if previous:
            require(previous["removed_at"], "该学生已在班级中。", 409)
            db().execute("UPDATE members SET removed_at=NULL,group_id=?,student_number=COALESCE(NULLIF(?,''),student_number) "
                         "WHERE course_id=? AND user_id=?", (group_id, student_number, course_id, student_id))
        else:
            last = one("SELECT MAX(CAST(SUBSTR(research_id,2) AS INTEGER)) AS last FROM members "
                       "WHERE course_id=? AND research_id GLOB 'S[0-9]*'", (course_id,))["last"] or 0
            db().execute("INSERT INTO members(course_id,user_id,group_id,research_id,student_number) VALUES(?,?,?,?,?)",
                         (course_id, student_id, group_id, f"S{last+1:04}", student_number))
    return jsonify(username=username, password=password)


@app.post("/api/courses/<int:course_id>/students/<int:student_id>")
def move_student(course_id, student_id):
    course_access(course_id, True)
    group_id = identifier(data().get("group_id"), True)
    if group_id is not None:
        group_in(course_id, group_id)
    with db():
        result = db().execute("UPDATE members SET group_id=? WHERE course_id=? AND user_id=? AND removed_at IS NULL",
                              (group_id, course_id, student_id))
        require(result.rowcount, "学生不在该班级。", 404)
    return jsonify(ok=True)


@app.post("/api/courses/<int:course_id>/students/<int:student_id>/number")
def set_student_number(course_id, student_id):
    course_access(course_id, True)
    student_number = value(data(), "student_number", 40, required=False)
    with db():
        result = db().execute("UPDATE members SET student_number=? WHERE course_id=? AND user_id=? AND removed_at IS NULL",
                              (student_number, course_id, student_id))
        require(result.rowcount, "学生不在该班级。", 404)
    return jsonify(ok=True)


@app.post("/api/courses/<int:course_id>/students/<int:student_id>/remove")
def remove_student(course_id, student_id):
    course_access(course_id, True)
    with db():
        result = db().execute("UPDATE members SET removed_at=COALESCE(removed_at,?),group_id=NULL WHERE course_id=? AND user_id=?",
                              (now(), course_id, student_id))
        require(result.rowcount, "学生不在该班级。", 404)
    return jsonify(ok=True)


@app.post("/api/courses/<int:course_id>/shuffle")
def shuffle(course_id):
    course_access(course_id, True)
    with db():
        db().execute("BEGIN IMMEDIATE")
        groups = rows("SELECT id FROM groups_ WHERE course_id=? ORDER BY id", (course_id,))
        require(len(groups) >= 2, "请先创建至少两个小组。")
        students = rows("SELECT user_id FROM members WHERE course_id=? AND removed_at IS NULL", (course_id,))
        require(students, "请先添加学生。")
        random.SystemRandom().shuffle(students)
        db().executemany("UPDATE members SET group_id=? WHERE course_id=? AND user_id=?",
                         [(groups[index % len(groups)]["id"], course_id, student["user_id"])
                          for index, student in enumerate(students)])
    return jsonify(ok=True)


@app.route("/api/models", defaults={"model_id": None}, methods=["GET", "POST"])
@app.post("/api/models/<int:model_id>")
def model_settings(model_id):
    instructor()
    if request.method == "GET":
        return jsonify(catalog())
    details = data()
    name, alias = value(details, "name", 40), value(details, "alias", 32).lower()
    require(re.fullmatch(r"[a-z0-9][a-z0-9_-]*", alias), "@ 名称仅支持字母、数字、下划线和短横线。")
    base_url = value(details, "base_url", 300).rstrip("/")
    try:
        endpoint(base_url)
    except ModelError as error:
        abort(400, description=str(error))
    model_name = value(details, "model_name", 120)
    thinking = value(details, "thinking", 12)
    require(thinking in ("default", "enabled", "disabled"), "思考模式无效。")
    key = value(details, "key", 512, required=False)
    require(not key or re.fullmatch(r"[!-~]+", key), "API Key 格式无效。")
    cipher = app.extensions["key_cipher"]
    secret = cipher.encrypt(key.encode()).decode() if key else ""
    with db():
        if model_id is None:
            db().execute("INSERT INTO models(name,alias,base_url,model_name,thinking,secret) VALUES(?,?,?,?,?,?)",
                         (name, alias, base_url, model_name, thinking, secret))
        else:
            prior = one("SELECT base_url,secret FROM models WHERE id=?", (model_id,))
            require(prior, "模型不存在。", 404)
            if not key and not details.get("clear_key"):
                require(not prior["secret"] or endpoint(prior["base_url"])[0] == endpoint(base_url)[0],
                        "更换 API 域名时，请提供新域名对应的 API Key 或清除旧密钥。")
                secret = prior["secret"]
            db().execute("UPDATE models SET name=?,alias=?,base_url=?,model_name=?,thinking=?,secret=? WHERE id=?",
                         (name, alias, base_url, model_name, thinking, secret, model_id))
        if details.get("clear_key") and not secret and model_id:
            for table in ("courses", "groups_"):
                records = rows(f"SELECT id,enabled_models FROM {table} WHERE enabled_models IS NOT NULL")
                db().executemany(f"UPDATE {table} SET enabled_models=? WHERE id=?",
                                 [(json.dumps([mid for mid in json.loads(row["enabled_models"]) if mid != model_id]),
                                   row["id"]) for row in records])
    return jsonify(ok=True)


@app.post("/api/models/<int:model_id>/test")
def test_model(model_id):
    instructor()
    config = one("SELECT * FROM models WHERE id=?", (model_id,))
    require(config and config["secret"], "请先保存模型和 API Key。")
    require(slots.acquire(blocking=False), "AI 请求较多，请稍后再试。", 429)
    try:
        secret = app.extensions["key_cipher"].decrypt(config["secret"].encode()).decode()
        complete(config, secret, [{"role": "user", "content": "连接测试，请只回复：连接成功。"}])
    except ModelError as error:
        abort(502, description=str(error))
    finally:
        slots.release()
    return jsonify(ok=True)


@app.post("/api/courses/<int:course_id>/tasks")
def add_task(course_id):
    course_access(course_id, True)
    details, attachments = read_uploads()
    target = identifier(details.get("group_id"), True)
    if target is not None:
        group_in(course_id, target)
    mode = value(details, "mode", 10)
    require(mode in ("group", "individual"), "请选择提交方式。")
    due = future_due(details)
    with db():
        task_id = db().execute(
            "INSERT INTO tasks(course_id,group_id,title,description,due,mode,created) VALUES(?,?,?,?,?,?,?)",
            (course_id, target, value(details, "title", 100), value(details, "description", 5000),
             due, mode, now()),
        ).lastrowid
        save_attachments("discussion", task_id, attachments)
    return jsonify(id=task_id)


@app.get("/api/courses/<int:course_id>/tasks/<int:task_id>/attachments/<int:file_id>")
def task_attachment(course_id, task_id, file_id):
    _, member = course_access(course_id)
    task_in(course_id, task_id, member["group_id"] if member else None, teacher=member is None)
    return download_attachment("discussion", task_id, file_id)


@app.route("/api/courses/<int:course_id>/tasks/<int:task_id>/submissions", methods=["GET", "POST"])
def submissions(course_id, task_id):
    _, member = course_access(course_id)
    group_id = member["group_id"] if member else None
    task = task_in(course_id, task_id, group_id, teacher=member is None)
    if member is None:
        require(request.method == "GET", "请用学生账号提交。", 403)
        return jsonify(rows("SELECT s.*,m.research_id,u.name,g.name AS group_name FROM submissions s "
                            "JOIN members m ON m.user_id=s.user_id AND m.course_id=? JOIN users u ON u.id=s.user_id "
                            "LEFT JOIN groups_ g ON g.id=s.group_id WHERE s.task_id=? AND u.disabled_at IS NULL ORDER BY s.created",
                            (course_id, task_id)))
    if task["mode"] == "group" and group_id is None:
        require(request.method == "GET", "请先让教师将你加入小组。", 403)
        return jsonify([])
    owner = f"group:{group_id}" if task["mode"] == "group" else f"student:{member['user_id']}"
    if request.method == "GET":
        return jsonify(rows("SELECT content,created FROM submissions WHERE task_id=? AND owner_key=?", (task_id, owner)))
    require(not task["due"] or datetime.fromisoformat(now()) <= datetime.fromisoformat(task["due"]),
            "该任务已截止。", 409)
    content = value(data(), "content", 10000, strip=False)
    with db():
        db().execute("INSERT INTO submissions(task_id,user_id,group_id,owner_key,content,created) VALUES(?,?,?,?,?,?) "
                     "ON CONFLICT(task_id,owner_key) DO UPDATE SET user_id=excluded.user_id,group_id=excluded.group_id,"
                     "content=excluded.content,created=excluded.created",
                     (task_id, member["user_id"], group_id, owner, content, now()))
    return jsonify(ok=True)


@dataclass(frozen=True)
class ChatScope:
    where: str
    args: tuple
    channel: str
    task: sqlite3.Row | None = None
    peer_id: int | None = None
    direct_user_id: int | None = None
    direct_model_id: int | None = None
    writable: bool = True


def chat_scope(course_id, details, course, member):
    peer_id = identifier(details.get("peer_id"), True)
    model_id = identifier(details.get("ai_peer_id"), True)
    task_id = identifier(details.get("task_id"), True)
    group_id = identifier(details.get("group_id"), True)
    actor = member["user_id"]
    if model_id is not None:
        require(peer_id is None and task_id is None and group_id is None, "AI 私聊会话无效。")
        where = "m.course_id=? AND m.channel='ai_private' AND m.direct_user_id=? AND m.direct_model_id=?"
        args = (course_id, actor, model_id)
        group = group_in(course_id, member["group_id"]) if member["group_id"] is not None else None
        writable = bool(course["ai_dm_enabled"] and model_id in models_for(course, group)
                        and one("SELECT 1 FROM models WHERE id=? AND secret<>''", (model_id,)))
        require(writable or one(f"SELECT 1 FROM messages m WHERE {where} LIMIT 1", args),
                "当前班级或小组未启用此 AI 私聊。", 403)
        return ChatScope(where, args, "ai_private", direct_user_id=actor, direct_model_id=model_id, writable=writable)
    if peer_id is not None:
        require(task_id is None and group_id is None and peer_id != actor, "私聊会话无效。")
        peer = one("SELECT group_id FROM members WHERE course_id=? AND user_id=? AND removed_at IS NULL", (course_id, peer_id))
        same_group = peer and member["group_id"] is not None and peer["group_id"] == member["group_id"]
        require(peer and (course["dm_mode"] == "class" or (course["dm_mode"] == "group" and same_group)),
                "当前班级设置不允许此私聊。", 403)
        return ChatScope(
            "m.course_id=? AND m.channel='private' AND "
            "((m.sender_id=? AND m.recipient_id=?) OR (m.sender_id=? AND m.recipient_id=?))",
            (course_id, actor, peer_id, peer_id, actor), "private", peer_id=peer_id,
        )
    require(group_id is not None and group_id == member["group_id"], "当前账号无法访问该小组。", 403)
    task = task_in(course_id, task_id, group_id) if task_id is not None else None
    return ChatScope("m.course_id=? AND m.channel='group' AND m.group_id=? AND m.task_id IS ?",
                     (course_id, group_id, task_id), "group", task=task)


@app.route("/api/courses/<int:course_id>/chat", methods=["GET", "POST"])
def chat(course_id):
    user("student")
    if request.method == "POST":
        with db():
            db().execute("BEGIN IMMEDIATE")
            details = data()
            course, member = course_access(course_id)
            scope = chat_scope(course_id, details, course, member)
            message_id, job = store_message(course, member, details, scope)
        if job:
            if slots.acquire(blocking=False):
                workers.submit(run_ai, *job)
            else:
                mark_failed(job[0], message_id, "当前 AI 请求较多，请稍后再试。")
        return jsonify(id=message_id)

    course, member = course_access(course_id)
    scope = chat_scope(course_id, request.args, course, member)
    where, args = scope.where, scope.args
    after = identifier(request.args.get("after"), True)
    before = identifier(request.args.get("before"), True)
    direction = "DESC"
    bound = ""
    bindings = args
    if after is not None:
        bound, direction, bindings = " AND m.id>?", "ASC", (*args, after)
    elif before is not None:
        bound, bindings = " AND m.id<?", (*args, before)
    result = rows(
        "SELECT m.id,m.sender_id,m.content,m.created,m.reply_id,m.model_label, u.name AS sender_name, "
        "ref.content AS reply_content, COALESCE(ref.model_label, refuser.name) AS reply_author "
        "FROM messages m LEFT JOIN users u ON u.id=m.sender_id "
        "LEFT JOIN messages ref ON ref.id=m.reply_id LEFT JOIN users refuser ON refuser.id=ref.sender_id "
        f"WHERE {where}{bound} ORDER BY m.id {direction} LIMIT 101", bindings,
    )
    has_more = len(result) > 100
    result = result[:100]
    if direction == "DESC":
        result.reverse()
    calls = rows(
        "SELECT a.trigger_id,a.model_label,a.state,a.error FROM ai_calls a JOIN messages m ON m.id=a.trigger_id "
        f"WHERE {where} ORDER BY m.id DESC LIMIT 100", args,
    ) if scope.channel != "private" else []
    return jsonify(messages=result, calls=calls, has_more=has_more)


def context_for(scope, message_id, reply_id):
    history = rows(
        "SELECT m.id,m.content,m.model_label,p.research_id FROM messages m LEFT JOIN members p "
        f"ON p.course_id=m.course_id AND p.user_id=m.sender_id WHERE {scope.where} AND m.id<=? ORDER BY m.id DESC LIMIT 30",
        (*scope.args, message_id),
    )
    chosen = []
    characters = 0
    for entry in history:
        if characters + len(entry["content"]) > 26000 and chosen:
            break
        chosen.append(entry)
        characters += len(entry["content"])
    if reply_id and not any(entry["id"] == reply_id for entry in chosen):
        referenced = dict(one(
            "SELECT m.id,m.content,m.model_label,p.research_id FROM messages m LEFT JOIN members p "
            "ON p.course_id=m.course_id AND p.user_id=m.sender_id WHERE m.id=?", (reply_id,),
        ))
        chosen.append(referenced)
    chosen.sort(key=lambda entry: entry["id"])
    logs = [{"消息": entry["id"], "发言者": entry["model_label"] or entry["research_id"], "正文": entry["content"]}
            for entry in chosen[:-1]]
    task = scope.task
    payload = {"当前任务": {"题目": task["title"], "说明": task["description"]} if task else None,
               "讨论记录": logs, "当前学生提问": chosen[-1]["content"], "引用消息编号": reply_id}
    prompt = DIRECT_SYSTEM_PROMPT if scope.channel == "ai_private" else SYSTEM_PROMPT
    messages = [{"role": "system", "content": prompt},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}]
    return [entry["id"] for entry in chosen], messages


def store_message(course, member, details, scope):
    where, args = scope.where, scope.args
    content = value(details, "content", 8000, strip=False)
    client_id = value(details, "client_id", 64)
    require(re.fullmatch(r"[a-zA-Z0-9-]+", client_id), "消息标识无效。")
    existing = one(f"SELECT m.id FROM messages m WHERE {where} AND m.sender_id=? AND m.client_id=?",
                   (*args, member["user_id"], client_id))
    if existing:
        return existing["id"], None
    require(scope.writable, "此 AI 私聊已停用，可以查看历史消息。", 403)
    reply_id = identifier(details.get("reply_id"), True)
    if reply_id is not None:
        require(one(f"SELECT m.id FROM messages m WHERE {where} AND m.id=?", (*args, reply_id)), "引用消息不可访问。")
    task_id = scope.task["id"] if scope.task else None
    channel = scope.channel
    if channel == "private":
        require(type(details.get("export_dm")) is bool and details["export_dm"] == bool(course["export_dm"]),
                "私聊采集范围已更新。请刷新课堂，确认范围后再发送。", 409)
    historical_group = member["group_id"]
    message_id = db().execute(
        "INSERT INTO messages(course_id,group_id,task_id,channel,sender_id,recipient_id,reply_id,"
        "content,created,client_id,research_export,direct_user_id,direct_model_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (course["id"], historical_group, task_id, channel, member["user_id"], scope.peer_id, reply_id,
         content, now(), client_id, channel != "private" or course["export_dm"], scope.direct_user_id, scope.direct_model_id),
    ).lastrowid
    selected = scope.direct_model_id
    if channel == "group":
        aliases = re.findall(r"(?<![A-Za-z0-9_])@([a-zA-Z0-9][a-zA-Z0-9_-]*)", content)
        if aliases:
            models = catalog(models_for(course, group_in(course["id"], historical_group)))
            available = {item["alias"]: item["id"] for item in models}
            selected = next((available[alias.lower()] for alias in aliases if alias.lower() in available), None)
    if selected is None:
        return message_id, None
    config = dict(one("SELECT * FROM models WHERE id=?", (selected,)))
    context_ids, messages = context_for(scope, message_id, reply_id)
    prompt_version = DIRECT_PROMPT_VERSION if channel == "ai_private" else PROMPT_VERSION
    call_id = db().execute(
        "INSERT INTO ai_calls(trigger_id,model_id,model_label,model_name,context_ids,prompt_version,state,created) "
        "VALUES(?,?,?,?,?,?,'pending',?)",
        (message_id, selected, config["name"], config["model_name"], json.dumps(context_ids), prompt_version, now()),
    ).lastrowid
    return message_id, (call_id, course["id"], historical_group, task_id, scope, message_id, config, messages)


def run_ai(call_id, course_id, group_id, task_id, scope, trigger_id, config, messages):
    try:
        with app.app_context():
            if not one("SELECT 1 FROM ai_calls WHERE id=? AND trigger_id=?", (call_id, trigger_id)):
                return
            try:
                secret = app.extensions["key_cipher"].decrypt(config["secret"].encode()).decode()
                content, input_tokens, output_tokens = complete(config, secret, messages)
            except ModelError as error:
                mark_failed(call_id, trigger_id, str(error))
                return
            with db():
                db().execute("BEGIN IMMEDIATE")
                if not one("SELECT 1 FROM ai_calls WHERE id=? AND trigger_id=?", (call_id, trigger_id)):
                    return
                db().execute(
                    "INSERT INTO messages(course_id,group_id,task_id,channel,model_id,model_label,model_name,reply_id,"
                    "ai_call_id,content,created,recipient_id,direct_user_id,direct_model_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (course_id, group_id, task_id, scope.channel, config["id"], config["name"], config["model_name"],
                     trigger_id, call_id, content, now(), scope.direct_user_id, scope.direct_user_id, scope.direct_model_id),
                )
                db().execute("UPDATE ai_calls SET state='done',input_tokens=?,output_tokens=?,finished=? WHERE id=?",
                             (input_tokens, output_tokens, now(), call_id))
    except Exception:
        app.logger.exception("AI task %s failed", call_id)
        with app.app_context():
            mark_failed(call_id, trigger_id, "平台暂时无法完成 AI 调用。")
    finally:
        slots.release()


def mark_failed(call_id, trigger_id, error):
    with db():
        db().execute("UPDATE ai_calls SET state='failed',error=?,finished=? WHERE id=? AND trigger_id=?",
                     (error, now(), call_id, trigger_id))


MESSAGE_COLUMNS = (
    "message_id", "sent_at_utc", "sent_at_beijing", "course_id", "conversation_id", "channel", "group_id", "task_id",
    "sender_type", "sender_research_id", "recipient_research_id", "message_text", "reply_to_message_id",
    "ai_model", "ai_model_identifier", "ai_call_id", "conversation_model_id", "conversation_model",
    "conversation_student_research_id",
)
CHAT_CHANNEL_LABELS = {"group": "小组讨论", "private": "学生私聊", "ai_private": "AI 私聊"}
CHAT_WORKSHEET_FIELDS = (
    ("发送时间（北京时间）", "sent_at_beijing", 24), ("会话类型", "channel_label", 15),
    ("发送者", "sender_label", 18), ("接收者", "recipient_label", 18), ("聊天正文", "message_text", 70),
    ("会话ID", "conversation_id", 32), ("班级ID", "course_id", 12), ("小组ID", "group_id", 12),
    ("任务ID", "task_id", 12), ("消息ID", "message_id", 12), ("引用消息ID", "reply_to_message_id", 16),
    ("AI 模型", "ai_model", 18), ("AI 型号", "ai_model_identifier", 20),
    ("私聊 AI", "conversation_model", 18), ("私聊学生研究编号", "conversation_student_research_id", 22),
    ("发送时间（UTC）", "sent_at_utc", 33),
)
CALL_COLUMNS = ("call_id", "trigger_message_id", "ai_model", "ai_model_identifier", "context_message_ids",
                "prompt_version", "state", "error", "input_tokens", "output_tokens", "created_utc", "finished_utc")
TASK_COLUMNS = ("task_id", "group_id", "title", "description", "due", "mode", "created")
SUBMISSION_COLUMNS = ("submission_id", "task_id", "group_id", "research_id", "content", "submitted_utc")


def date_filter(raw):
    if not raw:
        return None
    try:
        date = datetime.fromisoformat(raw)
        require(date.tzinfo is not None, "时间筛选需包含时区。")
        return date.astimezone(datetime.fromisoformat(now()).tzinfo).isoformat(timespec="milliseconds")
    except ValueError:
        abort(400, description="时间范围格式无效。")


@app.get("/api/courses/<int:course_id>/export")
def export(course_id):
    course, _ = course_access(course_id, True)
    group_id = identifier(request.args.get("group_id"), True)
    task_id = identifier(request.args.get("task_id"), True)
    if group_id is not None:
        group_in(course_id, group_id)
    if task_id is not None:
        task_in(course_id, task_id, teacher=True)
    channel = request.args.get("channel", "group")
    require(channel in (*CHAT_CHANNEL_LABELS, "all"), "导出会话类型无效。")
    require(channel != "private" or course["export_dm"], "本班级当前未启用学生私聊正文导出。", 403)
    require(task_id is None or channel in ("group", "all"), "私聊没有关联任务。")
    start, end = (date_filter(request.args.get(key)) for key in ("start", "end"))
    require(not (start and end) or start < end, "结束时间应晚于开始时间。")
    condition = ["m.course_id=?", "m.research_export=1"]
    params = [course_id]
    if channel == "all" and not course["export_dm"]:
        condition.append("m.channel<>'private'")
    for key, val in (("channel", channel if channel != "all" else None), ("group_id", group_id), ("task_id", task_id)):
        if val is not None:
            condition.append(f"m.{key}=?")
            params.append(val)
    for operator, date in ((">=", start), ("<", end)):
        if date is not None:
            condition.append(f"m.created{operator}?")
            params.append(date)
    where = " AND ".join(condition)
    # Use one read snapshot so the archive can be joined while the classroom is active.
    with db():
        db().execute("BEGIN")
        records = rows(
            "SELECT m.id AS message_id, m.created AS sent_at_utc, m.course_id,m.channel,m.group_id,m.task_id,"
            "CASE WHEN m.model_id IS NULL THEN 'student' ELSE 'ai' END AS sender_type,"
            "s.research_id AS sender_research_id,r.research_id AS recipient_research_id,"
            "m.content AS message_text,m.reply_id AS reply_to_message_id,m.model_label AS ai_model,"
            "m.model_name AS ai_model_identifier,m.ai_call_id,m.direct_model_id AS conversation_model_id,"
            "COALESCE(m.model_label,trigger_call.model_label,bot.name) AS direct_model_label,"
            "participant.research_id AS conversation_student_research_id FROM messages m "
            "LEFT JOIN members s ON s.course_id=m.course_id AND s.user_id=m.sender_id "
            "LEFT JOIN members r ON r.course_id=m.course_id AND r.user_id=m.recipient_id "
            "LEFT JOIN members participant ON participant.course_id=m.course_id AND participant.user_id=m.direct_user_id "
            "LEFT JOIN models bot ON bot.id=m.direct_model_id "
            "LEFT JOIN ai_calls trigger_call ON trigger_call.trigger_id=m.id AND m.direct_model_id=trigger_call.model_id "
            f"WHERE {where} ORDER BY m.id",
            params,
        )
        calls = rows(
            "SELECT a.id AS call_id,a.trigger_id AS trigger_message_id,a.model_label AS ai_model,"
            "a.model_name AS ai_model_identifier,a.context_ids AS context_message_ids,a.prompt_version,"
            "a.state,a.error,a.input_tokens,a.output_tokens,a.created AS created_utc,a.finished AS finished_utc "
            f"FROM ai_calls a JOIN messages m ON m.id=a.trigger_id WHERE {where} ORDER BY a.id", params,
        )
        task_rows, submission_rows = export_work(course_id, task_id, group_id, start, end)
    for row in records:
        direct_label = row.pop("direct_model_label")
        row["conversation_model"] = direct_label if row["conversation_model_id"] is not None else None
        row["sent_at_beijing"] = beijing_timestamp(row["sent_at_utc"])
        if row["channel"] == "private":
            participants = sorted((row["sender_research_id"], row["recipient_research_id"]))
            row["conversation_id"] = f"private-{course_id}-" + "-".join(participants)
        elif row["channel"] == "ai_private":
            row["conversation_id"] = f"ai-private-{course_id}-{row['conversation_student_research_id']}-{row['conversation_model_id']}"
        else:
            row["conversation_id"] = f"group-{row['group_id']}-task-{row['task_id'] or 'general'}"
    filters = {"group_id": group_id, "task_id": task_id, "channel": channel, "start_utc": start, "end_utc_exclusive": end}
    encoded = io.BytesIO()
    with zipfile.ZipFile(encoded, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("chat_messages.csv", csv_bytes(MESSAGE_COLUMNS, records))
        archive.writestr("chat_messages.jsonl", "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in records))
        worksheet = [{**row, "channel_label": CHAT_CHANNEL_LABELS[row["channel"]],
                      "sender_label": row["sender_research_id"] or row["ai_model"],
                      "recipient_label": row["recipient_research_id"] or (
                          row["conversation_model"] if row["channel"] == "ai_private" else None)}
                     for row in records]
        archive.writestr("聊天记录.xlsx", workbook_bytes(worksheet, CHAT_WORKSHEET_FIELDS, "聊天记录", "B2"))
        archive.writestr("ai_calls.csv", csv_bytes(CALL_COLUMNS, calls))
        archive.writestr("tasks.csv", csv_bytes(TASK_COLUMNS, task_rows))
        archive.writestr("submissions.csv", csv_bytes(SUBMISSION_COLUMNS, submission_rows))
        archive.writestr("metadata.json", json.dumps({
            "course_id": course_id, "generated_at_utc": now(), "filters": filters, "message_count": len(records),
            "notes": ["JSONL 保留原始正文；Excel 适用于人工浏览；CSV 为安全打开会转义公式样式的单元格。",
                      "sent_at_utc 为服务器 UTC 时间（毫秒），sent_at_beijing 为北京时间（秒）。同一时间可按 message_id 保持顺序。",
                      "AI 私聊由教师导出，学生私聊按班级采集范围导出。小组字段记录发送时（AI 回复取触发时）的小组。",
                      "按时间筛选仅覆盖消息、调用触发和提交；任务表用于关联。"],
        }, ensure_ascii=False, indent=2))
    with db():
        db().execute("BEGIN IMMEDIATE")
        course_access(course_id, True)
        db().execute("INSERT INTO exports(course_id,teacher_id,filters,message_count,created) VALUES(?,?,?,?,?)",
                     (course_id, g.user["id"], json.dumps(filters), len(records), now()))
    encoded.seek(0)
    return send_file(encoded, as_attachment=True, download_name=f"classroom-{course_id}-logs.zip", mimetype="application/zip")


def export_work(course_id, task_id, group_id, start, end):
    tasks = rows(
        "SELECT id AS task_id,group_id,title,description,due,mode,created FROM tasks "
        "WHERE course_id=? AND (? IS NULL OR id=?) AND (? IS NULL OR group_id IS NULL OR group_id=?) ORDER BY id",
        (course_id, task_id, task_id, group_id, group_id),
    )
    submissions = rows(
        "SELECT s.id AS submission_id,s.task_id,s.group_id,m.research_id,s.content,s.created AS submitted_utc "
        "FROM submissions s JOIN tasks t ON t.id=s.task_id "
        "JOIN members m ON m.user_id=s.user_id AND m.course_id=t.course_id "
        "JOIN users u ON u.id=s.user_id "
        "WHERE u.disabled_at IS NULL AND t.course_id=? AND (? IS NULL OR s.task_id=?) AND (? IS NULL OR s.group_id=?) "
        "AND (? IS NULL OR s.created>=?) AND (? IS NULL OR s.created<?) ORDER BY s.id",
        (course_id, task_id, task_id, group_id, group_id, start, start, end, end),
    )
    return tasks, submissions


@app.get("/api/courses/<int:course_id>/exports")
def export_history(course_id):
    course_access(course_id, True)
    return jsonify(rows("SELECT id,filters,message_count,created FROM exports WHERE course_id=? "
                        "ORDER BY id DESC LIMIT 10", (course_id,)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="课堂协作实验平台")
    parser.add_argument("--data-dir", type=Path, help="指定数据库和密钥目录")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--host", default="127.0.0.1", help="本机试用默认仅监听 127.0.0.1")
    parser.add_argument("--secure-cookie", action="store_true", help="通过 HTTPS 代理使用时启用")
    options = parser.parse_args()
    directory = options.data_dir or ROOT / "data" / "classroom"
    configure(directory, secure_cookie=options.secure_cookie)
    if options.host != "127.0.0.1":
        with app.app_context():
            if setup_needed():
                parser.error("请在本机创建教师账号，再开放局域网访问。")
    app.run(host=options.host, port=options.port, threaded=True)
