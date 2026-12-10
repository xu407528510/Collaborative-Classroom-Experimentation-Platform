import io
import json
import math
import zipfile
from datetime import datetime

from flask import Blueprint, abort, jsonify, request, send_file

from answer_export import REPORT_HEADERS, beijing_timestamp, convert_times, export_event, report_row, workbook_bytes
from attachments import download_attachment, list_attachments, read_uploads, save_attachments
from classroom_core import course_access, csv_bytes, data, db, future_due, group_in, identifier, one, require, rows, value
from question_bank import MAX_BANK_SIZE, BankError, normalize_questions, parse_bank
from storage import now


homework = Blueprint("homework", __name__, url_prefix="/api/courses/<int:course_id>/assignments")


@homework.post("/preview")
def preview(course_id):
    course_access(course_id, True)
    file = request.files.get("bank")
    require(file and file.filename, "请选择题库文件。")
    try:
        return jsonify(questions=parse_bank(file.filename, file.stream.read(MAX_BANK_SIZE + 1)))
    except BankError as error:
        abort(400, description=str(error))


@homework.route("", methods=["GET", "POST"])
def assignments(course_id):
    _, member = course_access(course_id, request.method == "POST")
    if request.method == "GET":
        return jsonify(list_assignments(course_id, member))
    details, attachments = read_uploads()
    group = identifier(details.get("group_id"), True)
    if group is not None:
        group_in(course_id, group)
    try:
        questions = normalize_questions(details.get("questions"), strict=True)
    except BankError as error:
        abort(400, description=str(error))
    except (ValueError, RecursionError):
        abort(400, description="题库数据格式无效。")
    record = (course_id, group, value(details, "title", 100),
              value(details, "description", 5000, required=False), future_due(details), now())
    with db():
        assignment_id = db().execute(
            "INSERT INTO assignments(course_id,group_id,title,description,due,published_at) VALUES(?,?,?,?,?,?)", record
        ).lastrowid
        db().executemany(
            "INSERT INTO questions(assignment_id,source_id,position,type,stem,options,answer,concept,points,difficulty,language,starter_code) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            [(assignment_id, question["source_id"], position, question["type"], question["stem"],
              json.dumps(question["options"], ensure_ascii=False),
              str(question["correct_index"]) if question["type"] == "choice" else question["answer"],
              question["concept"], question["points"], question["difficulty"], question["language"],
              question["starter_code"]) for position, question in enumerate(questions, 1)],
        )
        save_attachments("homework", assignment_id, attachments)
    return jsonify(id=assignment_id)


def list_assignments(course_id, member):
    query = ("SELECT a.*,(SELECT COUNT(*) FROM questions q WHERE q.assignment_id=a.id) AS question_count,"
             "(SELECT SUM(points) FROM questions q WHERE q.assignment_id=a.id) AS total_points")
    if member is None:
        result = rows(query + ",(SELECT COUNT(*) FROM attempts p WHERE p.assignment_id=a.id AND p.submitted_at IS NOT NULL) AS submitted_count "
                      "FROM assignments a WHERE a.course_id=? ORDER BY a.id DESC", (course_id,))
    else:
        result = rows(query + ",p.id AS attempt_id,p.submitted_at,"
                      "(SELECT COUNT(*) FROM responses r WHERE r.attempt_id=p.id AND r.answered_at IS NOT NULL) AS answered_count "
                      "FROM assignments a LEFT JOIN attempts p ON p.assignment_id=a.id AND p.user_id=? "
                      "WHERE a.course_id=? AND (a.group_id IS NULL OR a.group_id=? OR p.id IS NOT NULL) ORDER BY a.id DESC",
                      (member["user_id"], course_id, member["group_id"]))
    for item in result:
        item["attachments"] = list_attachments("homework", item["id"])
    return result


def assignment_access(course_id, assignment_id, role=None):
    course, member = course_access(course_id, role == "teacher")
    require(role != "student" or member is not None, "请用学生账号作答。", 403)
    assignment = one("SELECT * FROM assignments WHERE course_id=? AND id=?", (course["id"], assignment_id))
    require(assignment, "找不到该作业。", 404)
    attempt = None
    if member is not None:
        attempt = one("SELECT * FROM attempts WHERE assignment_id=? AND user_id=?", (assignment_id, member["user_id"]))
        require(attempt is not None or assignment["group_id"] in (None, member["group_id"]), "找不到该作业。", 404)
    return assignment, member, attempt


@homework.get("/<int:assignment_id>/attachments/<int:file_id>")
def attachment(course_id, assignment_id, file_id):
    assignment_access(course_id, assignment_id)
    return download_attachment("homework", assignment_id, file_id)


def active(assignment):
    require(not assignment["due"] or datetime.fromisoformat(now()) <= datetime.fromisoformat(assignment["due"]),
            "作业已截止。", 409)


@homework.post("/<int:assignment_id>/next")
def next_question(course_id, assignment_id):
    with db():
        db().execute("BEGIN IMMEDIATE")
        assignment, member, attempt = assignment_access(course_id, assignment_id, "student")
        if attempt and attempt["submitted_at"]:
            return jsonify(submitted_at=attempt["submitted_at"])
        active(assignment)
        if attempt is None:
            attempt_id = db().execute("INSERT INTO attempts(assignment_id,user_id,group_id,started_at) VALUES(?,?,?,?)",
                                     (assignment_id, member["user_id"], member["group_id"], now())).lastrowid
        else:
            attempt_id = attempt["id"]
        question = one(
            "SELECT q.id,q.source_id,q.position,q.type,q.stem,q.options,q.points,q.language,q.starter_code,"
            "r.shown_at,r.id AS response_id FROM questions q "
            "LEFT JOIN responses r ON r.question_id=q.id AND r.attempt_id=? "
            "WHERE q.assignment_id=? AND r.answered_at IS NULL ORDER BY q.position LIMIT 1",
            (attempt_id, assignment_id),
        )
        if question is None:
            return jsonify(ready_to_submit=True)
        public = dict(question)
        if question["response_id"] is None:
            shown_at = now()
            db().execute("INSERT INTO responses(attempt_id,question_id,shown_at) VALUES(?,?,?)",
                         (attempt_id, question["id"], shown_at))
            public["shown_at"] = shown_at
        public.pop("response_id")
        public["options"] = json.loads(public["options"])
    return jsonify(question=public)


@homework.post("/<int:assignment_id>/questions/<int:question_id>/answer")
def answer_question(course_id, assignment_id, question_id):
    details = data()
    with db():
        db().execute("BEGIN IMMEDIATE")
        assignment, _, attempt = assignment_access(course_id, assignment_id, "student")
        require(attempt, "请先开始作答。", 409)
        item = one("SELECT q.*,r.id AS response_id,r.answered_at,r.response,r.option_index FROM questions q "
                   "JOIN responses r ON r.question_id=q.id AND r.attempt_id=? WHERE q.assignment_id=? AND q.id=?",
                   (attempt["id"], assignment_id, question_id))
        require(item, "请先打开这道题。", 409)
        picked, correct, score, graded = None, None, None, None
        timestamp = now()
        if item["type"] == "choice":
            options = json.loads(item["options"])
            picked = details.get("option_index")
            require(type(picked) is int and 0 <= picked < len(options), "请选择一个答案。")
            response = options[picked]
            correct = int(picked == int(item["answer"]))
            score = item["points"] if correct else 0
            grade_state, graded = ("correct" if correct else "incorrect"), timestamp
        else:
            response = value(details, "response", 16000, strip=False)
            grade_state = "pending"
        if item["answered_at"]:
            require(item["response"] == response and item["option_index"] == picked, "这道题的答案已经保存。", 409)
            return jsonify(saved_at=item["answered_at"])
        require(not attempt["submitted_at"], "作业已经提交。", 409)
        active(assignment)
        db().execute("UPDATE responses SET response=?,option_index=?,answered_at=?,is_correct=?,score=?,grade_state=?,graded_at=? WHERE id=?",
                     (response, picked, timestamp, correct, score, grade_state, graded, item["response_id"]))
    return jsonify(saved_at=timestamp)


@homework.post("/<int:assignment_id>/submit")
def submit_attempt(course_id, assignment_id):
    with db():
        db().execute("BEGIN IMMEDIATE")
        assignment, _, attempt = assignment_access(course_id, assignment_id, "student")
        require(attempt, "请先完成作业。", 409)
        if attempt["submitted_at"]:
            return jsonify(submitted_at=attempt["submitted_at"])
        active(assignment)
        missing = one("SELECT 1 FROM questions q WHERE q.assignment_id=? AND NOT EXISTS "
                      "(SELECT 1 FROM responses r WHERE r.attempt_id=? AND r.question_id=q.id AND r.answered_at IS NOT NULL) LIMIT 1",
                      (assignment_id, attempt["id"]))
        require(not missing, "请完成全部题目后再提交。", 409)
        submitted = now()
        db().execute("UPDATE attempts SET submitted_at=? WHERE id=?", (submitted, attempt["id"]))
    return jsonify(submitted_at=submitted)


@homework.get("/<int:assignment_id>/results")
def results(course_id, assignment_id):
    assignment_access(course_id, assignment_id, "teacher")
    return jsonify(students=participation(course_id, assignment_id))


@homework.get("/<int:assignment_id>/attempts/<int:attempt_id>")
def attempt_detail(course_id, assignment_id, attempt_id):
    assignment_access(course_id, assignment_id, "teacher")
    attempt = one("SELECT p.id,p.submitted_at FROM attempts p JOIN users u ON u.id=p.user_id "
                  "WHERE p.assignment_id=? AND p.id=? AND u.disabled_at IS NULL", (assignment_id, attempt_id))
    require(attempt, "作答记录不存在。", 404)
    records = answer_records(course_id, assignment_id, attempt_id)
    return jsonify(attempt=dict(attempt), answers=records)


@homework.post("/<int:assignment_id>/responses/<int:response_id>/grade")
def grade_response(course_id, assignment_id, response_id):
    assignment_access(course_id, assignment_id, "teacher")
    details = data()
    state = value(details, "grade_state", 12)
    require(state in ("correct", "incorrect", "partial"), "请选择有效的评阅结果。")
    with db():
        db().execute("BEGIN IMMEDIATE")
        result = one("SELECT q.points FROM responses r JOIN questions q ON q.id=r.question_id "
                     "JOIN attempts p ON p.id=r.attempt_id JOIN users u ON u.id=p.user_id "
                     "WHERE p.assignment_id=? AND r.id=? AND u.disabled_at IS NULL "
                     "AND q.type='code' AND p.submitted_at IS NOT NULL AND r.answered_at IS NOT NULL",
                     (assignment_id, response_id))
        require(result, "代码题尚未提交或找不到该作答。", 409)
        if state == "partial":
            try:
                score = float(details.get("score"))
            except (TypeError, ValueError, OverflowError):
                abort(400, description="请填写有效的部分得分。")
            require(math.isfinite(score) and 0 < score < result["points"], "部分得分须在 0 和满分之间。")
            correct = None
        else:
            correct = int(state == "correct")
            score = result["points"] if correct else 0
        db().execute("UPDATE responses SET grade_state=?,is_correct=?,score=?,graded_at=? WHERE id=?",
                     (state, correct, score, now(), response_id))
    return jsonify(ok=True)


def participation(course_id, assignment_id=None):
    return rows(
        "SELECT a.id AS assignment_id,p.id AS attempt_id,m.research_id,m.student_number,u.name,"
        "CASE WHEN p.id IS NULL THEN m.group_id ELSE p.group_id END AS group_id,"
        "p.started_at,p.submitted_at,"
        "CASE WHEN p.submitted_at IS NOT NULL THEN 'submitted' WHEN p.id IS NOT NULL THEN 'in_progress' ELSE 'not_started' END AS attempt_status,"
        "(SELECT COUNT(*) FROM questions q WHERE q.assignment_id=a.id) AS question_count,"
        "(SELECT SUM(points) FROM questions q WHERE q.assignment_id=a.id) AS max_score,"
        "COUNT(r.answered_at) AS answered_count,COALESCE(SUM(r.score),0) AS score,"
        "COUNT(CASE WHEN r.grade_state='pending' THEN 1 END) AS pending_count "
        "FROM assignments a JOIN members m ON m.course_id=a.course_id JOIN users u ON u.id=m.user_id "
        "LEFT JOIN attempts p ON p.assignment_id=a.id AND p.user_id=m.user_id "
        "LEFT JOIN responses r ON r.attempt_id=p.id "
        "WHERE a.course_id=? AND (? IS NULL OR a.id=?) AND (a.group_id IS NULL OR a.group_id=m.group_id OR p.id IS NOT NULL) "
        "AND u.disabled_at IS NULL AND (m.removed_at IS NULL OR p.id IS NOT NULL) "
        "GROUP BY a.id,m.user_id ORDER BY a.id,m.research_id",
        (course_id, assignment_id, assignment_id),
    )


def quiz_items(course_id, assignment_id=None):
    result = rows(
        "SELECT q.id AS question_id,q.assignment_id,q.position,q.source_id,q.type,q.stem,q.options,"
        "q.answer,q.concept,q.difficulty,q.points AS max_score,q.language "
        "FROM questions q JOIN assignments a ON a.id=q.assignment_id WHERE a.course_id=? AND (? IS NULL OR a.id=?) "
        "ORDER BY a.id,q.position", (course_id, assignment_id, assignment_id),
    )
    return [question_export(item) for item in result]


def question_export(item):
    item["options"] = json.loads(item["options"])
    item["correct_option_index"] = int(item["answer"]) if item["type"] == "choice" else None
    item["correct_answer"] = item["options"][item["correct_option_index"]] if item["type"] == "choice" else item["answer"]
    item.pop("answer")
    return item


def epoch_ms(timestamp):
    return round(datetime.fromisoformat(timestamp).timestamp() * 1000) if timestamp else None


def answer_records(course_id, assignment_id=None, attempt_id=None):
    result = rows(
        "SELECT a.course_id,a.id AS assignment_id,a.title AS assignment_title,p.id AS attempt_id,m.research_id,p.group_id,"
        "m.student_number,u.name AS student_name,"
        "CASE WHEN p.submitted_at IS NULL THEN 'in_progress' ELSE 'submitted' END AS attempt_status,"
        "q.id AS question_id,q.source_id,q.position,q.type,q.stem,q.options,q.answer,q.concept,q.difficulty,q.points AS max_score,q.language,"
        "r.id AS response_id,r.shown_at,r.answered_at,r.graded_at,p.submitted_at,"
        "r.response AS student_answer,r.option_index AS student_option_index,r.is_correct,r.score,r.grade_state "
        "FROM responses r JOIN attempts p ON p.id=r.attempt_id JOIN questions q ON q.id=r.question_id "
        "JOIN assignments a ON a.id=p.assignment_id JOIN members m ON m.course_id=a.course_id AND m.user_id=p.user_id "
        "JOIN users u ON u.id=m.user_id "
        "WHERE u.disabled_at IS NULL AND a.course_id=? AND (? IS NULL OR a.id=?) AND (? IS NULL OR p.id=?) "
        "ORDER BY m.research_id,r.shown_at,r.id", (course_id, assignment_id, assignment_id, attempt_id, attempt_id),
    )
    for item in result:
        question_export(item)
        item["shown_at_ms"] = epoch_ms(item["shown_at"])
        item["answered_at_ms"] = epoch_ms(item["answered_at"])
        item["response_time_ms"] = (item["answered_at_ms"] - item["shown_at_ms"]) if item["answered_at_ms"] is not None else None
    return result


QUESTION_COLUMNS = ("assignment_id", "question_id", "source_id", "position", "type", "concept", "difficulty",
                    "max_score", "stem", "options", "correct_option_index", "correct_answer", "language")
PARTICIPATION_COLUMNS = ("assignment_id", "attempt_id", "student_number", "name", "research_id", "group_id", "attempt_status", "started_at",
                         "submitted_at", "question_count", "answered_count", "score", "max_score", "pending_count")


@homework.get("/export")
@homework.get("/<int:assignment_id>/export")
def export(course_id, assignment_id=None):
    course_access(course_id, True)
    if assignment_id is not None:
        assignment_access(course_id, assignment_id, "teacher")
    with db():
        db().execute("BEGIN")
        records = [export_event(record) for record in answer_records(course_id, assignment_id)]
        items = quiz_items(course_id, assignment_id)
        roster = [convert_times(member, ("started_at", "submitted_at")) for member in participation(course_id, assignment_id)]
    report = [report_row(record) for record in records]
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("answer_events.csv", csv_bytes(REPORT_HEADERS, report))
        archive.writestr("答题数据.xlsx", workbook_bytes(report))
        for name, columns, values in (("questions", QUESTION_COLUMNS, items),
                                      ("participation", PARTICIPATION_COLUMNS, roster)):
            csv_rows = ({**item, "options": json.dumps(item["options"], ensure_ascii=False)}
                        if "options" in item else item for item in values)
            archive.writestr(name + ".csv", csv_bytes(columns, csv_rows))
        archive.writestr("answer_events.jsonl", "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in records))
        archive.writestr("metadata.json", json.dumps({
            "course_id": course_id, "assignment_id": assignment_id, "generated_at": beijing_timestamp(now()), "rows": len(records),
            "timestamps": "北京时间（UTC+8），YYYY/M/D  HH:mm:ss。response_time_seconds 为完整的作答秒数，包含离开页面的时间。",
            "grading": {"correct": 1, "incorrect": 0, "pending": None, "partial": None, "unanswered": None},
            "kt_filter": "仅取已提交且 is_correct 为 0/1 的作答，将 answered_at 解析为北京时间后，按 research_id、answered_at、response_id 排序。",
            "keys": "research_id 与聊天日志同班共享；question_id 是作业题目唯一编号，source_id 保留题库编号。",
            "group_id": "已开始作答的记录使用开始时的小组；未开始名单使用当前小组。",
            "options": "JSONL 的选项索引从 0 起算。JSONL 保留原文；CSV 对公式样式的内容添加安全前缀。学号取班级名单中填写的值。",
        }, ensure_ascii=False, indent=2))
    buffer.seek(0)
    suffix = f"-{assignment_id}" if assignment_id is not None else ""
    return send_file(buffer, as_attachment=True, mimetype="application/zip", download_name=f"course-{course_id}-answers{suffix}.zip")
