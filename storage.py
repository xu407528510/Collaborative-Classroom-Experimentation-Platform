import json
import secrets
import sqlite3
from datetime import datetime, timezone
from pathlib import Path


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, password TEXT NOT NULL,
    name TEXT NOT NULL, role TEXT NOT NULL, disabled_at TEXT, deleted_at TEXT,
    session_version INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS courses (
    id INTEGER PRIMARY KEY, title TEXT NOT NULL, teacher_id INTEGER NOT NULL REFERENCES users(id),
    dm_mode TEXT NOT NULL DEFAULT 'off', export_dm INTEGER NOT NULL DEFAULT 0, ai_dm_enabled INTEGER NOT NULL DEFAULT 1,
    enabled_models TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS deleted_courses (id INTEGER PRIMARY KEY);
CREATE TABLE IF NOT EXISTS schedules (
    course_id INTEGER PRIMARY KEY REFERENCES courses(id) ON DELETE CASCADE,
    draft TEXT NOT NULL, revision INTEGER NOT NULL,
    published TEXT, published_revision INTEGER, published_at TEXT
);
CREATE TABLE IF NOT EXISTS groups_ (
    id INTEGER PRIMARY KEY, course_id INTEGER NOT NULL REFERENCES courses(id), name TEXT NOT NULL,
    enabled_models TEXT, UNIQUE(course_id, name)
);
CREATE TABLE IF NOT EXISTS members (
    course_id INTEGER NOT NULL REFERENCES courses(id), user_id INTEGER NOT NULL REFERENCES users(id),
    group_id INTEGER REFERENCES groups_(id), research_id TEXT NOT NULL, student_number TEXT NOT NULL DEFAULT '',
    removed_at TEXT,
    PRIMARY KEY(course_id, user_id), UNIQUE(course_id, research_id)
);
CREATE TABLE IF NOT EXISTS models (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, alias TEXT UNIQUE NOT NULL,
    base_url TEXT NOT NULL, model_name TEXT NOT NULL, secret TEXT NOT NULL DEFAULT '',
    thinking TEXT NOT NULL DEFAULT 'default'
);
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY, course_id INTEGER NOT NULL REFERENCES courses(id), group_id INTEGER REFERENCES groups_(id),
    title TEXT NOT NULL, description TEXT NOT NULL, due TEXT, mode TEXT NOT NULL, created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS submissions (
    id INTEGER PRIMARY KEY, task_id INTEGER NOT NULL REFERENCES tasks(id),
    user_id INTEGER NOT NULL REFERENCES users(id), group_id INTEGER REFERENCES groups_(id),
    owner_key TEXT NOT NULL, content TEXT NOT NULL, created TEXT NOT NULL, UNIQUE(task_id, owner_key)
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT, course_id INTEGER NOT NULL REFERENCES courses(id),
    group_id INTEGER REFERENCES groups_(id), task_id INTEGER REFERENCES tasks(id), channel TEXT NOT NULL,
    sender_id INTEGER REFERENCES users(id), recipient_id INTEGER REFERENCES users(id),
    direct_user_id INTEGER REFERENCES users(id), direct_model_id INTEGER REFERENCES models(id),
    model_id INTEGER REFERENCES models(id), model_label TEXT, model_name TEXT,
    reply_id INTEGER REFERENCES messages(id), ai_call_id INTEGER,
    content TEXT NOT NULL, created TEXT NOT NULL, client_id TEXT, research_export INTEGER NOT NULL DEFAULT 1,
    UNIQUE(sender_id, client_id)
);
CREATE INDEX IF NOT EXISTS group_feed ON messages(course_id, group_id, task_id, id);
CREATE INDEX IF NOT EXISTS private_feed ON messages(course_id, sender_id, recipient_id, id);
CREATE TABLE IF NOT EXISTS ai_calls (
    id INTEGER PRIMARY KEY, trigger_id INTEGER NOT NULL REFERENCES messages(id),
    model_id INTEGER NOT NULL REFERENCES models(id), model_label TEXT NOT NULL, model_name TEXT NOT NULL,
    context_ids TEXT NOT NULL, prompt_version TEXT NOT NULL, state TEXT NOT NULL,
    error TEXT, input_tokens INTEGER, output_tokens INTEGER,
    created TEXT NOT NULL, finished TEXT
);
CREATE TABLE IF NOT EXISTS exports (
    id INTEGER PRIMARY KEY, course_id INTEGER NOT NULL REFERENCES courses(id), teacher_id INTEGER NOT NULL REFERENCES users(id),
    filters TEXT NOT NULL, message_count INTEGER NOT NULL, created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS attachments (
    id INTEGER PRIMARY KEY, owner TEXT NOT NULL CHECK(owner IN ('discussion','homework')),
    owner_id INTEGER NOT NULL, name TEXT NOT NULL, size INTEGER NOT NULL, content BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS files_by_owner ON attachments(owner,owner_id);
CREATE TABLE IF NOT EXISTS assignments (
    id INTEGER PRIMARY KEY, course_id INTEGER NOT NULL REFERENCES courses(id),
    group_id INTEGER REFERENCES groups_(id), title TEXT NOT NULL, description TEXT NOT NULL,
    due TEXT, published_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS assignments_by_course ON assignments(course_id,id);
CREATE TABLE IF NOT EXISTS questions (
    id INTEGER PRIMARY KEY, assignment_id INTEGER NOT NULL REFERENCES assignments(id),
    source_id TEXT NOT NULL, position INTEGER NOT NULL, type TEXT NOT NULL CHECK(type IN ('choice','code')),
    stem TEXT NOT NULL, options TEXT NOT NULL, answer TEXT NOT NULL, concept TEXT NOT NULL,
    points REAL NOT NULL, difficulty TEXT NOT NULL, language TEXT NOT NULL, starter_code TEXT NOT NULL,
    UNIQUE(assignment_id, position), UNIQUE(assignment_id, source_id)
);
CREATE TABLE IF NOT EXISTS attempts (
    id INTEGER PRIMARY KEY, assignment_id INTEGER NOT NULL REFERENCES assignments(id),
    user_id INTEGER NOT NULL REFERENCES users(id), group_id INTEGER REFERENCES groups_(id),
    started_at TEXT NOT NULL, submitted_at TEXT, UNIQUE(assignment_id,user_id)
);
CREATE TABLE IF NOT EXISTS responses (
    id INTEGER PRIMARY KEY, attempt_id INTEGER NOT NULL REFERENCES attempts(id),
    question_id INTEGER NOT NULL REFERENCES questions(id),
    shown_at TEXT NOT NULL, answered_at TEXT, response TEXT, option_index INTEGER,
    is_correct INTEGER, score REAL, grade_state TEXT NOT NULL DEFAULT 'unanswered',
    graded_at TEXT, UNIQUE(attempt_id,question_id)
);
"""

PRESETS = [
    ("DeepSeek", "deepseek", "https://api.deepseek.com", "deepseek-flash", "disabled"),
    ("Kimi", "kimi", "https://api.moonshot.cn/v1", "kimi-k3.1-pro", "default"),
]


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def connect(path):
    db = sqlite3.connect(path, timeout=15)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


def ensure_columns(db, table, definitions):
    existing = {column["name"] for column in db.execute(f"PRAGMA table_info({table})")}
    for name, definition in definitions.items():
        if name not in existing:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")


def initialize(path):
    with connect(path) as db:
        db.execute("PRAGMA journal_mode = WAL")
        db.executescript(SCHEMA)
        db.execute("BEGIN IMMEDIATE")
        ensure_columns(db, "users", {"disabled_at": "TEXT", "deleted_at": "TEXT",
                                     "session_version": "INTEGER NOT NULL DEFAULT 0"})
        ensure_columns(db, "members", {"student_number": "TEXT NOT NULL DEFAULT ''", "removed_at": "TEXT"})
        ensure_columns(db, "courses", {"ai_dm_enabled": "INTEGER NOT NULL DEFAULT 1"})
        ensure_columns(db, "messages", {
            "direct_user_id": "INTEGER REFERENCES users(id)",
            "direct_model_id": "INTEGER REFERENCES models(id)",
        })
        db.execute("CREATE INDEX IF NOT EXISTS ai_private_feed ON messages(course_id,direct_user_id,direct_model_id,id) "
                   "WHERE channel='ai_private'")
        db.execute("CREATE UNIQUE INDEX IF NOT EXISTS members_student_number ON members(course_id,student_number) "
                   "WHERE student_number<>''")
        if not db.execute("SELECT 1 FROM models LIMIT 1").fetchone():
            db.executemany(
                "INSERT INTO models(name, alias, base_url, model_name, thinking) VALUES(?,?,?,?,?)", PRESETS
            )
        db.execute(
            "UPDATE ai_calls SET state='failed', error='服务已重启，请重新提问。', finished=? WHERE state='pending'",
            (now(),),
        )
    db.close()


def load_secret(path):
    path = Path(path)
    try:
        with path.open("x", encoding="ascii") as file:
            file.write(secrets.token_hex(32))
    except FileExistsError:
        pass
    return bytes.fromhex(path.read_text(encoding="ascii"))


def models_for(course, group=None):
    value = group["enabled_models"] if group else None
    return json.loads(course["enabled_models"] if value is None else value)
