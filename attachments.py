import io
import json
from pathlib import PurePath

from flask import abort, request, send_file

from classroom_core import ATTACHMENT_COUNT, ATTACHMENT_LIMIT, data, db, one, require, rows


def read_uploads():
    if request.is_json:
        return data(), []
    try:
        details = json.loads(request.form.get("payload", ""))
    except (ValueError, RecursionError):
        abort(400, description="上传表单缺少有效的任务信息。")
    require(isinstance(details, dict), "上传表单格式无效。")
    files = [file for file in request.files.getlist("files") if file.filename]
    require(len(files) <= ATTACHMENT_COUNT, f"每次最多上传 {ATTACHMENT_COUNT} 个附件。")
    attachments = []
    for file in files:
        name = file.filename.replace("\\", "/").rsplit("/", 1)[-1].strip()
        require(name and len(name) <= 180 and all(ord(char) >= 32 and ord(char) != 127 for char in name),
                "附件文件名无效或过长。")
        content = file.stream.read(ATTACHMENT_LIMIT + 1)
        require(0 < len(content) <= ATTACHMENT_LIMIT, "附件不能为空，每个附件最多 5 MB。", 413)
        attachments.append((name, content))
    return details, attachments


def save_attachments(owner, owner_id, attachments):
    db().executemany("INSERT INTO attachments(owner,owner_id,name,size,content) VALUES(?,?,?,?,?)",
                     [(owner, owner_id, name, len(content), content) for name, content in attachments])


def list_attachments(owner, owner_id):
    return rows("SELECT id,name,size FROM attachments WHERE owner=? AND owner_id=? ORDER BY id", (owner, owner_id))


def download_attachment(owner, owner_id, file_id):
    record = one("SELECT name,content FROM attachments WHERE id=? AND owner=? AND owner_id=?",
                 (file_id, owner, owner_id))
    require(record, "附件不存在。", 404)
    word_types = {".doc": "application/msword",
                  ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}
    mime_type = word_types.get(PurePath(record["name"]).suffix.lower(), "application/octet-stream")
    return send_file(io.BytesIO(record["content"]), mimetype=mime_type,
                     as_attachment=True, download_name=record["name"])
