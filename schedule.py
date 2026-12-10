import json
import re

from flask import Blueprint, jsonify, request

from classroom_core import course_access, data, db, one, require, value
from storage import now


schedule = Blueprint("schedule", __name__, url_prefix="/api/courses/<int:course_id>/schedule")
CLOCK = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")
WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


def validate_lessons(items):
    require(isinstance(items, list) and len(items) <= 100, "课表最多可录入 100 个时段。")
    lessons = []
    for item in items:
        require(isinstance(item, dict), "请填写有效的课程信息。")
        day = item.get("day")
        require(type(day) is int and 1 <= day <= 7, "请选择周一到周日。")
        start, end = value(item, "start", 5), value(item, "end", 5)
        require(CLOCK.fullmatch(start) and CLOCK.fullmatch(end), "请填写有效的上课和下课时间。")
        title = value(item, "title", 80)
        require(start < end, f"「{title}」的下课时间应晚于上课时间。")
        lessons.append({"day": day, "start": start, "end": end, "title": title,
                        "location": value(item, "location", 80, required=False),
                        "instructor": value(item, "instructor", 40, required=False),
                        "notes": value(item, "notes", 240, required=False)})
    lessons.sort(key=lambda item: (item["day"], item["start"]))
    for previous, current in zip(lessons, lessons[1:]):
        require(previous["day"] != current["day"] or previous["end"] <= current["start"],
                f'{WEEKDAYS[current["day"] - 1]}的「{previous["title"]}」和「{current["title"]}」时间重叠。')
    return lessons


def current_schedule(course_id):
    return one("SELECT * FROM schedules WHERE course_id=?", (course_id,))


def public_schedule(record):
    return {
        "lessons": json.loads(record["published"]) if record and record["published"] is not None else [],
        "published_at": record["published_at"] if record else None,
    }


def staff_schedule(record):
    return {
        **public_schedule(record),
        "draft": json.loads(record["draft"]) if record else [],
        "revision": record["revision"] if record else 0,
        "published_revision": record["published_revision"] if record else None,
    }


def check_revision(details, record):
    revision = details.get("revision")
    require(type(revision) is int and revision == (record["revision"] if record else 0),
            "课表草稿已在其他窗口更新。请刷新课表后重试。", 409)


@schedule.route("", methods=["GET", "POST"])
def timetable(course_id):
    if request.method == "GET":
        _, member = course_access(course_id)
        record = current_schedule(course_id)
        return jsonify(staff_schedule(record) if member is None else public_schedule(record))

    with db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        course_access(course_id, True)
        details = data()
        record = current_schedule(course_id)
        check_revision(details, record)
        lessons = validate_lessons(details.get("lessons"))
        encoded = json.dumps(lessons, ensure_ascii=False)
        connection.execute(
            "INSERT INTO schedules(course_id,draft,revision) VALUES(?,?,1) "
            "ON CONFLICT(course_id) DO UPDATE SET draft=excluded.draft,revision=schedules.revision+1 "
            "WHERE schedules.draft<>excluded.draft", (course_id, encoded),
        )
        updated = staff_schedule(current_schedule(course_id))
    return jsonify(updated)


@schedule.post("/publish")
def publish(course_id):
    with db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        course_access(course_id, True)
        record = current_schedule(course_id)
        check_revision(data(), record)
        require(record, "请先录入课程并保存草稿。", 409)
        if record["revision"] != record["published_revision"]:
            connection.execute("UPDATE schedules SET published=draft,published_revision=revision,published_at=? "
                               "WHERE course_id=?", (now(), course_id))
        updated = staff_schedule(current_schedule(course_id))
    return jsonify(updated)
