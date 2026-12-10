import csv
import io
from datetime import datetime

from flask import abort, current_app, g, request

from storage import connect, now


UPLOAD_LIMIT = 16 * 1024 * 1024
JSON_LIMIT = 2 * 1024 * 1024
ATTACHMENT_LIMIT = 5 * 1024 * 1024
ATTACHMENT_COUNT = 3


def db():
    if "db" not in g:
        g.db = connect(current_app.config["DATABASE"])
    return g.db


def one(sql, args=()):
    return db().execute(sql, args).fetchone()


def rows(sql, args=()):
    return [dict(row) for row in db().execute(sql, args)]


def require(condition, message, status=400):
    if not condition:
        abort(status, description=message)


def value(data, key, limit=100, required=True, strip=True):
    result = data.get(key, "")
    require(isinstance(result, str), "请输入有效的文本。")
    result = result.strip() if strip else result
    require(len(result) <= limit and (not required or bool(result.strip())), f"请填写有效内容，最多 {limit} 个字符。")
    return result


def identifier(raw, optional=False):
    if optional and raw in (None, ""):
        return None
    require(type(raw) in (str, int) and str(raw).isascii() and str(raw).isdigit() and len(str(raw)) < 18,
            "编号无效。")
    return int(raw)


def data():
    body = request.get_json()
    require(isinstance(body, dict), "请求格式无效。")
    return body


def user(role=None):
    require(g.user is not None, "请先登录。", 401)
    require(role is None or g.user["role"] == role, "当前账号无权访问。", 403)
    return g.user


def instructor():
    actor = user()
    require(actor["role"] in ("teacher", "admin"), "当前账号无权管理课堂。", 403)
    return actor


def course_access(course_id, teacher_only=False):
    actor = instructor() if teacher_only else user()
    course = one("SELECT * FROM courses WHERE id=?", (course_id,))
    require(course, "班级不存在。", 404)
    if actor["role"] == "admin":
        return course, None
    if actor["role"] == "teacher":
        require(course["teacher_id"] == actor["id"], "无法访问该班级。", 403)
        return course, None
    member = one("SELECT * FROM members WHERE course_id=? AND user_id=? AND removed_at IS NULL", (course_id, actor["id"]))
    require(member, "无法访问该班级。", 403)
    return course, member


def create_course(title, teacher_id, dm_mode="off"):
    return db().execute(
        "INSERT INTO courses(id,title,teacher_id,dm_mode) "
        "VALUES(MAX(COALESCE((SELECT MAX(id) FROM courses),0),"
        "COALESCE((SELECT MAX(id) FROM deleted_courses),0))+1,?,?,?)",
        (title, teacher_id, dm_mode),
    ).lastrowid


def delete_course(course_id):
    conn = db()
    for owner, table in (("discussion", "tasks"), ("homework", "assignments")):
        conn.execute(f"DELETE FROM attachments WHERE owner=? AND owner_id IN (SELECT id FROM {table} WHERE course_id=?)",
                     (owner, course_id))
    conn.execute("DELETE FROM ai_calls WHERE trigger_id IN (SELECT id FROM messages WHERE course_id=?)", (course_id,))
    conn.execute("DELETE FROM messages WHERE course_id=?", (course_id,))
    conn.execute("DELETE FROM responses WHERE attempt_id IN (SELECT p.id FROM attempts p "
                 "JOIN assignments a ON a.id=p.assignment_id WHERE a.course_id=?)", (course_id,))
    for table in ("attempts", "questions"):
        conn.execute(f"DELETE FROM {table} WHERE assignment_id IN (SELECT id FROM assignments WHERE course_id=?)", (course_id,))
    conn.execute("DELETE FROM submissions WHERE task_id IN (SELECT id FROM tasks WHERE course_id=?)", (course_id,))
    for table in ("tasks", "assignments", "exports", "members", "groups_"):
        conn.execute(f"DELETE FROM {table} WHERE course_id=?", (course_id,))
    conn.execute("INSERT INTO deleted_courses(id) VALUES(?)", (course_id,))
    conn.execute("DELETE FROM courses WHERE id=?", (course_id,))


def group_in(course_id, group_id):
    group = one("SELECT * FROM groups_ WHERE course_id=? AND id=?", (course_id, group_id))
    require(group, "找不到该小组。", 404)
    return group


def task_in(course_id, task_id, group_id=None, teacher=False):
    task = one("SELECT * FROM tasks WHERE course_id=? AND id=?", (course_id, task_id))
    require(task and (teacher or task["group_id"] in (None, group_id)), "找不到该任务。", 404)
    return task


def future_due(details):
    due = value(details, "due", 35, required=False)
    if not due:
        return None
    try:
        parsed = datetime.fromisoformat(due)
        require(parsed.tzinfo is not None, "截止时间需包含时区。")
    except ValueError:
        abort(400, description="截止时间无效。")
    require(parsed > datetime.fromisoformat(now()), "截止时间应晚于当前时间。")
    return parsed.isoformat()


def csv_bytes(columns, records):
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(columns)
    for row in records:
        writer.writerow([("'" + val if isinstance(val, str) and val.lstrip().startswith(("=", "+", "-", "@")) else val)
                         for val in (row.get(column) for column in columns)])
    return output.getvalue().encode("utf-8-sig")
