import io
from datetime import datetime, timedelta, timezone

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter


BEIJING = timezone(timedelta(hours=8))
GRADE_LABEL = {"correct": "正确", "incorrect": "错误", "pending": "待批改", "partial": "部分得分", "unanswered": "未作答"}
TYPE_LABEL = {"choice": "选择题", "code": "代码题"}
ATTEMPT_LABEL = {"submitted": "已提交", "in_progress": "进行中"}
REPORT_FIELDS = (
    ("学号", "student_number", 21), ("姓名", "student_name", 14), ("题目ID", "source_id", 12),
    ("题干", "stem", 62), ("选项", "option_text", 55), ("正确答案", "correct_answer", 28),
    ("学生答案", "student_answer", 28), ("结果", "grade_label", 12), ("出题时间", "shown_at", 24),
    ("答题时间", "answered_at", 24), ("知识点", "concept", 25),
    ("分值", "max_score", 10), ("得分", "score", 10), ("题目难度", "difficulty", 13),
    ("作答用时（秒）", "response_time_seconds", 18), ("研究编号", "research_id", 14),
    ("题型", "type_label", 12), ("作业名称", "assignment_title", 25), ("作业ID", "assignment_id", 12),
    ("小组ID", "group_id", 12), ("平台题目ID", "question_id", 15), ("题目顺序", "position", 12),
    ("作答记录ID", "response_id", 15), ("整份作业状态", "attempt_label", 17),
    ("提交时间", "submitted_at", 24), ("批改时间", "graded_at", 24),
)
REPORT_HEADERS = tuple(label for label, _, _ in REPORT_FIELDS)
REPORT_WORKSHEET_FIELDS = tuple((label, label, width) for label, _, width in REPORT_FIELDS)


def beijing_timestamp(timestamp):
    if not timestamp:
        return None
    local = datetime.fromisoformat(timestamp).astimezone(BEIJING)
    return f"{local.year}/{local.month}/{local.day}  {local:%H:%M:%S}"


def convert_times(item, fields):
    return {**item, **{field: beijing_timestamp(item[field]) for field in fields}}


def export_event(item):
    row = convert_times(item, ("shown_at", "answered_at", "submitted_at", "graded_at"))
    duration = row.pop("response_time_ms")
    row.pop("shown_at_ms")
    row.pop("answered_at_ms")
    row["response_time_seconds"] = duration // 1000 if duration is not None else None
    return row


def report_row(item):
    item = {
        **item,
        "option_text": " | ".join(item["options"]),
        "grade_label": GRADE_LABEL[item["grade_state"]],
        "type_label": TYPE_LABEL[item["type"]],
        "attempt_label": ATTEMPT_LABEL[item["attempt_status"]],
    }
    return {label: item[key] for label, key, _ in REPORT_FIELDS}


def workbook_bytes(records, fields=REPORT_WORKSHEET_FIELDS, sheet_name="答题数据", freeze_panes="D2"):
    workbook = Workbook(write_only=True)
    sheet = workbook.create_sheet(sheet_name)
    sheet.freeze_panes = freeze_panes
    for position, (_, _, width) in enumerate(fields, 1):
        sheet.column_dimensions[get_column_letter(position)].width = width
    sheet.auto_filter.ref = f"A1:{get_column_letter(len(fields))}{len(records) + 1}"
    header_style = Font(bold=True, color="FFFFFF")
    header_fill = PatternFill("solid", fgColor="146C60")
    header = []
    for label, _, _ in fields:
        cell = WriteOnlyCell(sheet, value=label)
        cell.font, cell.fill = header_style, header_fill
        header.append(cell)
    sheet.append(header)
    wrap = Alignment(vertical="top", wrap_text=True)
    for record in records:
        cells = []
        for _, key, _ in fields:
            item = record[key]
            if isinstance(item, str):
                item = ILLEGAL_CHARACTERS_RE.sub("", item).replace("\ufffe", "").replace("\uffff", "")
            cell = WriteOnlyCell(sheet, value=item)
            if isinstance(item, str):
                cell.data_type = "s"
            cell.alignment = wrap
            cells.append(cell)
        sheet.append(cells)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()
