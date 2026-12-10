import io
import re
import zipfile
from xml.etree import ElementTree


W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
DOCUMENT_LIMIT = 4 * 1024 * 1024
NUMBERED = re.compile(r"^\s*(?:(Q\d+)\s*[.．、:：)）]?|第\s*(\d+)\s*题\s*[:：.．、]?|(\d+)\s*[.．、)）]|[（(](\d+)[）)])\s*(.*)$", re.I)
OPTION = re.compile(r"(?<!\S)([A-L])[.．、)）]\s*", re.I)
LABEL = re.compile(
    r"^\s*[【\[（(]?(正确答案|参考答案|标准答案|答案|知识点|难度|分值|分数|题型|编程语言|语言|起始代码|解析)"
    r"(?:\s*[】\]）)]\s*[:：]?|\s*[:：])\s*(.*)$"
)
KEYS = {
    "题号": "id", "题目ID": "id", "编号": "id", "id": "id", "题干": "stem", "题目": "stem", "stem": "stem",
    "选项": "options", "options": "options", "答案": "answer", "正确答案": "answer", "参考答案": "answer",
    "标准答案": "answer", "answer": "answer", "知识点": "concept", "concept": "concept", "难度": "difficulty",
    "difficulty": "difficulty", "分值": "points", "分数": "points", "points": "points", "题型": "type", "type": "type",
    "语言": "language", "编程语言": "language", "language": "language", "起始代码": "starter_code",
}


def paragraph_text(paragraph):
    parts = []
    for element in paragraph.iter():
        if element.tag == W + "t":
            parts.append(element.text or "")
        elif element.tag in (W + "br", W + "cr"):
            parts.append("\n")
        elif element.tag == W + "tab":
            parts.append("\t")
    return "".join(parts)


def table_questions(table):
    cells = [["\n".join(paragraph_text(p) for p in cell.findall(W + "p")).strip()
              for cell in row.findall(W + "tc")] for row in table.findall(W + "tr")]
    if not cells:
        return []
    labels = [re.sub(r"\s+", "", cell) for cell in cells[0]]
    keys = [KEYS.get(label) for label in labels]
    if "stem" not in keys:
        return []
    questions = []
    for row in cells[1:]:
        item = {key: cell for key, cell in zip(keys, row) if key and cell}
        options = []
        for label, cell in zip(labels, row):
            match = re.fullmatch(r"(?:选项)?([A-L])", label, re.I)
            if match and cell:
                options.append(f"{match[1].upper()}. {cell}")
        if options:
            item["options"] = options
        elif isinstance(item.get("options"), str):
            item["options"] = item["options"].replace("\n", "|")
        if item.get("stem"):
            questions.append(item)
    return questions


def paragraph_questions(lines):
    questions = []
    current = None
    target = None
    for line in lines:
        if not line.strip():
            continue
        heading = NUMBERED.match(line)
        if heading and heading[5].strip():
            question_id = heading[1] or next(group for group in heading.groups()[1:4] if group is not None)
            current = {"id": question_id, "stem": heading[5].strip(), "options": []}
            questions.append(current)
            target = "stem"
            continue
        if current is None:
            continue
        label = LABEL.match(line)
        if label:
            target = KEYS.get(label[1])
            if target:
                current[target] = label[2].strip()
            continue
        markers = list(OPTION.finditer(line))
        if markers and not line[:markers[0].start()].strip() and target in ("stem", "options"):
            for index, marker in enumerate(markers):
                end = markers[index + 1].start() if index + 1 < len(markers) else len(line)
                current["options"].append(f"{marker[1].upper()}. {line[marker.end():end].strip()}")
            target = "options"
        elif target in ("stem", "answer", "starter_code"):
            current[target] = "\n".join(part for part in (current.get(target, ""), line.rstrip()) if part)
        elif target == "options" and current["options"]:
            current["options"][-1] += " " + line.strip()
    return questions


def read_docx(content):
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            document = archive.getinfo("word/document.xml")
            if document.file_size > DOCUMENT_LIMIT:
                raise ValueError("Word 题库正文过大。")
            xml = archive.read(document)
        # Word-generated OOXML is UTF-8. Reject XML declarations that can expand entities.
        text = xml.decode("utf-8-sig")
        if re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b", text, re.I):
            raise ValueError("Word 题库正文含有不支持的 XML 声明。")
        body = ElementTree.fromstring(text).find(W + "body")
    except (KeyError, UnicodeError, zipfile.BadZipFile, ElementTree.ParseError, RuntimeError):
        raise ValueError("无法读取 Word 题库，请使用有效的 .docx 文件。") from None
    if body is None:
        raise ValueError("Word 题库没有正文。")
    questions = []
    lines = []
    for block in body:
        if block.tag == W + "p":
            lines.extend(paragraph_text(block).split("\n"))
        elif block.tag == W + "tbl":
            questions.extend(paragraph_questions(lines))
            lines.clear()
            questions.extend(table_questions(block))
    questions.extend(paragraph_questions(lines))
    if not questions:
        raise ValueError("未识别到 Word 题目。请使用带题号的段落或带「题干」表头的表格。")
    return questions
