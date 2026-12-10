import csv
import io
import json
import math
import re
from html.parser import HTMLParser
from pathlib import PurePath

import json5
from word_bank import read_docx


MAX_BANK_SIZE = 768 * 1024
MAX_QUESTIONS = 200
DIFFICULTIES = ("未标注", "简单", "中等", "困难")
ARRAY_TOKEN = re.compile(r'''"(?:\\[\s\S]|[^"\\])*"|'(?:\\[\s\S]|[^'\\])*'|//[^\r\n]*|/\*[\s\S]*?\*/|\[|\]''')
BANK_PATTERN = re.compile(r"\b(?:const|let|var)\s+questions\s*=\s*(\[)")


class BankError(ValueError):
    pass


class Scripts(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.scripts = []
        self.current = None

    def handle_starttag(self, tag, attrs):
        if tag == "script" and not any(name == "src" for name, _ in attrs):
            self.current = []

    def handle_endtag(self, tag):
        if tag == "script" and self.current is not None:
            self.scripts.append("".join(self.current))
            self.current = None

    def handle_data(self, data):
        if self.current is not None:
            self.current.append(data)


def parse_html(text):
    parser = Scripts()
    parser.feed(text)
    parser.close()
    for script in parser.scripts:
        match = BANK_PATTERN.search(script)
        if match:
            start = match.start(1)
            depth = 0
            for token in ARRAY_TOKEN.finditer(script, start):
                if token[0] == "[":
                    depth += 1
                elif token[0] == "]":
                    depth -= 1
                    if depth == 0:
                        return json5.loads(script[start: token.end()], allow_duplicate_keys=False)
                    if depth < 0:
                        break
    raise BankError("HTML 中没有找到静态 questions 题目数组。")


def text_value(value, fallback=""):
    if type(value) in (str, int):
        return str(value).strip()
    return fallback


def options_for(raw):
    if isinstance(raw, str):
        if raw.lstrip().startswith("["):
            raw = json.loads(raw)
        else:
            raw = raw.split("|")
    if not isinstance(raw, list):
        return []
    return [text_value(option) for option in raw]


def answer_index(answer, options):
    if type(answer) is int and 0 <= answer < len(options):
        return answer
    answer = text_value(answer)
    labels = [re.sub(r"^[A-L][.．、)）]\s*", "", option, flags=re.I) for option in options]
    if answer in options:
        return options.index(answer)
    if answer in labels and labels.count(answer) == 1:
        return labels.index(answer)
    match = re.fullmatch(r"([A-L])[.．、)）]?", answer, re.I)
    if match and ord(match[1].upper()) - 65 < len(options):
        return ord(match[1].upper()) - 65
    return None


def normalize(raw, position, strict=False):
    if not isinstance(raw, dict):
        raise BankError(f"第 {position} 题的数据格式无效。")
    source_id = text_value(raw.get("source_id") or raw.get("id") or raw.get("题目ID")) or f"Q{position:02d}"
    stem = text_value(raw.get("stem") or raw.get("题干"))
    explicit_type = text_value(raw.get("type") or raw.get("题型")).lower()
    options = options_for(raw.get("options") or raw.get("选项"))
    language = text_value(raw.get("language") or raw.get("语言"))
    starter = raw.get("starter_code", "")
    starter = starter if isinstance(starter, str) else ""
    if explicit_type in ("choice", "single_choice", "选择题", "单选题", "单选"):
        kind = "choice"
    elif explicit_type in ("code", "coding", "代码题", "编程题", "代码"):
        kind = "code"
    elif options:
        kind = "choice"
    elif language or starter or re.search(r"编写.{0,18}(?:程序|代码|函数)|实现.{0,12}(?:函数|算法)|完成.{0,15}代码", stem):
        kind = "code"
    else:
        raise BankError(f"{source_id} 无法识别题型。请为选择题提供选项，或把编程题的 type 标为 code。")
    answer = raw.get("answer", raw.get("correct_answer", raw.get("正确答案", "")))
    index = answer_index(raw.get("correct_index", answer), options) if kind == "choice" else None
    difficulty = text_value(raw.get("difficulty") or raw.get("难度")) or "未标注"
    difficulty = {"easy": "简单", "medium": "中等", "hard": "困难"}.get(difficulty.lower(), difficulty)
    try:
        points_raw = raw.get("points", raw.get("分值", 1))
        points = float(points_raw.strip().removesuffix("分") if isinstance(points_raw, str) else points_raw)
    except (TypeError, ValueError, OverflowError):
        points = math.nan
    problem = ""
    if not stem or len(stem) > 5000 or len(source_id) > 60:
        problem = "请填写题干（最多 5000 字）及有效的题目 ID（最多 60 字）。"
    elif kind == "choice" and (not 2 <= len(options) <= 12 or len(set(options)) != len(options)
                                or any(not option or len(option) > 500 for option in options) or index is None):
        problem = "请选择 2–12 个不重复的有效选项，并指定一个正确答案。"
    elif not math.isfinite(points) or not 0 < points <= 1000:
        problem = "分值须大于 0 且不超过 1000。"
    elif difficulty not in DIFFICULTIES:
        problem = "请选择有效的难度。"
    concept = text_value(raw.get("concept") or raw.get("知识点"))
    reference = text_value(answer) if kind == "code" else ""
    if len(concept) > 150 or len(language) > 40 or len(starter) > 8000 or len(reference) > 8000:
        problem = "知识点、语言、起始代码或参考答案过长。"
    if strict and problem:
        raise BankError(f"{source_id}：{problem}")
    result = dict(source_id=source_id, stem=stem, type=kind, options=options if kind == "choice" else [],
                  correct_index=index, answer=reference, concept=concept,
                  points=points if math.isfinite(points) else None, difficulty=difficulty,
                  language=language if kind == "code" else "", starter_code=starter if kind == "code" else "")
    if problem:
        result["issue"] = problem
    return result


def normalize_questions(raw, strict=False):
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_QUESTIONS:
        raise BankError(f"题库需包含 1–{MAX_QUESTIONS} 道题。")
    items = [normalize(item, index, strict) for index, item in enumerate(raw, 1)]
    if len({item["source_id"] for item in items}) != len(items):
        raise BankError("题库中有重复的题目 ID，请修改后重试。")
    return items


def parse_bank(filename, content):
    if not 0 < len(content) <= MAX_BANK_SIZE:
        raise BankError("题库文件不能为空，大小上限为 768 KB。")
    extension = PurePath(filename.lower()).suffix
    if extension == ".docx":
        try:
            return normalize_questions(read_docx(content))
        except (ValueError, RecursionError, OverflowError) as error:
            raise BankError(str(error)) from None
    try:
        try:
            text = content.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = content.decode("gb18030")
        if extension in (".html", ".htm"):
            raw = parse_html(text)
        elif extension == ".json":
            raw = json.loads(text)
            if isinstance(raw, dict):
                raw = raw.get("questions")
        elif extension == ".csv":
            raw = list(csv.DictReader(io.StringIO(text, newline="")))
        else:
            raise BankError("请选择 Word（.docx）、HTML、JSON 或 CSV 题库。")
        return normalize_questions(raw)
    except BankError:
        raise
    except (ValueError, csv.Error, RecursionError, OverflowError):
        raise BankError("题库格式无法解析。请检查题目数组或字段格式。") from None
