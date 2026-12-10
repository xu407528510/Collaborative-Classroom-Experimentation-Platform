import csv
import io
import json
import tempfile
import unittest
import zipfile
from xml.sax.saxutils import escape

from openpyxl import load_workbook

from answer_export import beijing_timestamp
from app import app
from fixtures import TEST_PASSWORD, classroom_fixture
from classroom_core import db
from question_bank import BankError, parse_bank


BANK = r"""<!doctype html><script>
throw Error('The platform must treat this script as data');
const questions = [
  {id: 'Q01', stem: "阅读代码：\nx = [1, 2] // 解释\n变量长度是？",
   options: ["A. 2", "B. 3"], answer: "A. 2", concept: "列表", points: 3, difficulty: "简单"},
  {id: 'Q02', stem: "编写一个返回列表长度的函数。", language: "Python",
   starter_code: "def size(items):\n    pass", points: 5, difficulty: "中等", answer: "return len(items)"},
];
</script>""".encode("utf-8")
HEADERS = {"X-Classroom": "1"}
PATH = "/api/courses/1/assignments"


class HomeworkTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        classroom_fixture(self.directory.name)
        app.config["TESTING"] = True
        self.teacher = self.login("teacher")
        self.student = self.login("student01")
        self.peer = self.login("student02")
        self.other = self.login("student03")

    def login(self, name):
        client = app.test_client()
        self.post(client, "/api/login", {"username": name, "password": TEST_PASSWORD})
        return client

    def post(self, client, path, values=None, status=200):
        response = client.post(path, json=values or {}, headers=HEADERS)
        self.assertEqual(response.status_code, status, response.get_json())
        return response.get_json()

    def upload(self, client, path, **files):
        return client.post(path, data=files, headers=HEADERS, content_type="multipart/form-data")

    def publish(self, author=None):
        author = author or self.teacher
        preview = self.upload(author, PATH + "/preview", bank=(io.BytesIO(BANK), "题庫.HTML"))
        self.assertEqual(preview.status_code, 200, preview.get_json())
        questions = preview.get_json()["questions"]
        self.assertEqual([question["type"] for question in questions], ["choice", "code"])
        self.assertEqual(questions[0]["correct_index"], 0)
        response = self.upload(author, PATH, payload=json.dumps(
            dict(title="信息技术作业", description="个人独立完成", group_id=1, questions=questions)),
            files=(io.BytesIO(b"resource"), "参考资料.txt"))
        self.assertEqual(response.status_code, 200, response.get_json())
        return PATH + f"/{response.get_json()['id']}"

    def zip_records(self, url):
        export = self.teacher.get(url)
        self.assertEqual(export.status_code, 200, export.get_json())
        with zipfile.ZipFile(io.BytesIO(export.data)) as archive:
            self.assertIn("answer_events.csv", archive.namelist())
            self.assertIn("questions.csv", archive.namelist())
            self.assertIn("participation.csv", archive.namelist())
            return [json.loads(line) for line in archive.read("answer_events.jsonl").decode().splitlines()]

    def test_homework_lifecycle_keeps_timestamps_correctness_and_points(self):
        admin = self.login("管理员")
        url = self.publish(admin)
        self.assertEqual(self.other.get(PATH).get_json(), [])
        self.post(self.other, url + "/next", status=404)
        self.assertEqual(self.peer.get(url + "/export").status_code, 403)
        listed = self.student.get(PATH).get_json()[0]
        self.assertNotIn("return len(items)", json.dumps(listed, ensure_ascii=False))
        self.assertEqual(self.student.get(url + f"/attachments/{listed['attachments'][0]['id']}").data, b"resource")
        first = self.post(self.student, url + "/next")["question"]
        repeat = self.post(self.student, url + "/next")["question"]
        self.assertEqual(first["shown_at"], repeat["shown_at"])
        self.assertNotIn("answer", first)
        self.post(self.student, url + "/submit", status=409)
        answer_url = url + f"/questions/{first['id']}/answer"
        confirmation = self.post(self.student, answer_url, {"option_index": 0})
        self.assertEqual(confirmation, self.post(self.student, answer_url, {"option_index": 0}))
        self.post(self.student, answer_url, {"option_index": 1}, status=409)
        second = self.post(self.student, url + "/next")["question"]
        self.assertEqual(second["type"], "code")
        self.assertNotIn("return len(items)", json.dumps(second))
        self.post(self.student, url + f"/questions/{second['id']}/answer", {"response": "    return len(items)\n"})
        self.assertTrue(self.post(self.student, url + "/next")["ready_to_submit"])
        submitted = self.post(self.student, url + "/submit")
        self.assertEqual(submitted, self.post(self.student, url + "/submit"))
        before = self.zip_records(url + "/export")
        self.assertEqual([row["is_correct"] for row in before], [1, None])
        self.assertEqual([row["grade_state"] for row in before], ["correct", "pending"])
        self.assertEqual(before[0]["max_score"], 3)
        self.assertEqual(before[0]["difficulty"], "简单")
        self.assertGreaterEqual(before[0]["response_time_seconds"], 0)
        self.assertRegex(before[0]["shown_at"], r"^\d{4}/\d{1,2}/\d{1,2}  \d{2}:\d{2}:\d{2}$")
        self.assertEqual(before[1]["student_answer"], "    return len(items)\n")
        self.assertEqual(before[1]["research_id"], "S0001")
        self.assertEqual(before[0]["student_name"], "学生甲")
        self.assertEqual(before[0]["student_number"], "900000000001")
        grade = url + f"/responses/{before[1]['response_id']}/grade"
        self.post(self.teacher, grade, {"grade_state": "partial", "score": 5}, 400)
        self.post(self.teacher, grade, {"grade_state": "partial", "score": 2.5})
        partial = self.zip_records(url + "/export")[1]
        self.assertEqual((partial["score"], partial["is_correct"], partial["grade_state"]), (2.5, None, "partial"))
        self.post(admin, grade, {"grade_state": "correct"})
        after = self.zip_records(PATH + "/export")
        self.assertEqual([row["is_correct"] for row in after], [1, 1])
        self.assertEqual(after[1]["score"], 5)
        self.assertEqual(after[1]["submitted_at"], beijing_timestamp(submitted["submitted_at"]))
        roster = self.teacher.get(url + "/results").get_json()["students"]
        self.assertEqual([row["attempt_status"] for row in roster], ["submitted", "not_started"])
        self.assertEqual(roster[0]["score"], 8)
        self.assertEqual(admin.get(url + "/results").get_json()["students"], roster)
        self.assertEqual(admin.get(url + "/export").status_code, 200)
        self.assertEqual(self.peer.get(url + f"/attempts/{roster[0]['attempt_id']}").status_code, 403)

    def test_export_matches_reference_columns_and_excel_preserves_text(self):
        self.post(self.teacher, "/api/courses/1/students/2/number", {"student_number": "00900000000001"})
        url = self.publish()
        question = self.post(self.student, url + "/next")["question"]
        self.post(self.student, url + f"/questions/{question['id']}/answer", {"option_index": 1})
        response = self.teacher.get(url + "/export")
        with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
            csv_rows = list(csv.reader(io.StringIO(archive.read("answer_events.csv").decode("utf-8-sig"))))
            book = load_workbook(io.BytesIO(archive.read("答题数据.xlsx")))
        sheet = book["答题数据"]
        expected = ["学号", "姓名", "题目ID", "题干", "选项", "正确答案", "学生答案", "结果", "出题时间", "答题时间", "知识点"]
        self.assertEqual(csv_rows[0][:11], expected)
        self.assertEqual([cell.value for cell in sheet[1]][:11], expected)
        self.assertEqual(csv_rows[1][0], "00900000000001")
        self.assertEqual(sheet["A2"].value, "00900000000001")
        self.assertEqual(sheet["A2"].data_type, "s")
        self.assertEqual(sheet["J2"].data_type, "s")
        self.assertGreaterEqual(sheet.column_dimensions["J"].width, 23)
        self.assertEqual(sheet["H2"].value, "错误")
        self.assertEqual(beijing_timestamp("2026-11-02T06:50:46.967+00:00"), "2026/11/2  14:50:46")

    def test_discussion_attachments_are_downloadable_by_target_group(self):
        response = self.upload(self.teacher, "/api/courses/1/tasks",
                               payload=json.dumps(dict(title="附资料任务", description="请先阅读附件。", mode="group", group_id=1)),
                               files=(io.BytesIO(b"<script>alert(1)</script>"), "讨论资料.html"))
        self.assertEqual(response.status_code, 200, response.get_json())
        task_id = response.get_json()["id"]
        task = self.student.get("/api/courses/1").get_json()["tasks"][0]
        self.assertEqual(task["id"], task_id)
        url = f"/api/courses/1/tasks/{task_id}/attachments/{task['attachments'][0]['id']}"
        file = self.student.get(url)
        self.assertEqual(file.data, b"<script>alert(1)</script>")
        self.assertEqual(file.mimetype, "application/octet-stream")
        self.assertTrue(file.headers["Content-Disposition"].startswith("attachment"))
        self.assertEqual(self.other.get(url).status_code, 404)
        self.assertEqual(app.test_client().get(url).status_code, 401)

    def test_delete_class_removes_class_data_and_preserves_other_enrolments(self):
        homework = self.publish()
        question = self.post(self.student, homework + "/next")["question"]
        self.post(self.student, homework + f"/questions/{question['id']}/answer", {"option_index": 0})
        task = self.upload(self.teacher, "/api/courses/1/tasks",
                           payload=json.dumps(dict(title="待删除任务", description="附带资料", mode="group")),
                           files=(io.BytesIO(b"resource"), "讨论资料.txt"))
        self.assertEqual(task.status_code, 200)
        task_id = task.get_json()["id"]
        self.post(self.student, f"/api/courses/1/tasks/{task_id}/submissions", {"content": "小组成果"})
        self.assertEqual(self.teacher.get("/api/courses/1/export").status_code, 200)

        keep = self.post(self.teacher, "/api/courses", {"title": "保留的班级"})["id"]
        self.post(self.teacher, f"/api/courses/{keep}/students", {"username": "student01", "name": "学生甲"})
        self.post(self.student, "/api/courses/1/rename", {"title": "无权限更名"}, 403)
        foreign = self.login("管理员")
        new_staff = {"name": "赵老师", "username": "teacher03", "password": TEST_PASSWORD}
        self.post(foreign, "/api/admin/teachers", new_staff)
        self.post(self.login("teacher03"), "/api/courses/1/delete", {"title": "协作学习实验"}, 403)

        self.post(self.teacher, "/api/courses/1/rename", {"title": "改名后的班级"})
        self.assertEqual(self.student.get("/api/courses/1").get_json()["title"], "改名后的班级")
        self.post(self.teacher, "/api/courses/1/delete", {"title": "协作学习实验"}, 409)
        self.post(self.teacher, "/api/courses/1/delete", {"title": "改名后的班级"})
        self.assertEqual(self.teacher.get(homework).status_code, 404)
        self.assertEqual(self.login("student01").get("/api/courses").get_json(), [{"id": keep, "title": "保留的班级"}])
        with app.app_context():
            for table in ("attachments", "assignments", "attempts", "questions", "responses", "exports",
                          "messages", "submissions", "tasks"):
                self.assertEqual(db().execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0, table)
            self.assertEqual(db().execute("PRAGMA foreign_key_check").fetchall(), [])

        self.post(self.teacher, f"/api/courses/{keep}/delete", {"title": "保留的班级"})
        new_course = self.post(self.teacher, "/api/courses", {"title": "新班级"})["id"]
        self.assertGreater(new_course, keep)

    def test_unauthorized_import_and_invalid_bank_do_not_publish(self):
        response = self.upload(self.student, PATH + "/preview", bank=(io.BytesIO(BANK), "example.html"))
        self.assertEqual(response.status_code, 403)
        invalid = {"title": "无答案", "questions": [{"stem": "举例", "options": ["甲", "乙"], "type": "choice"}]}
        self.post(self.teacher, PATH, invalid, 400)
        self.assertEqual(self.teacher.get(PATH).get_json(), [])


class BankParserTest(unittest.TestCase):
    def test_structured_csv_and_import_failures(self):
        bank = '题目ID,题干,选项,正确答案,知识点,分值,难度\nQ01,选择正确的值,甲|乙,B,条件判断,2,中等\n'
        question = parse_bank("list.csv", bank.encode("utf-8-sig"))[0]
        self.assertEqual((question["correct_index"], question["points"], question["concept"]), (1, 2, "条件判断"))
        with self.assertRaises(BankError):
            parse_bank("dynamic.html", b"<script>const questions = getQuestions();</script>")
        with self.assertRaises(BankError):
            parse_bank("broken.json", b'{"questions":[{"stem":"Write an essay"}]}')

    def test_word_question_bank_supports_paragraphs_and_tables(self):
        def word_paragraph(text):
            return f"<w:p><w:r><w:t>{escape(text)}</w:t></w:r></w:p>"

        lines = ["1. 长度是几？", "A. 两个 B. 三个", "【正确答案】A", "知识点：列表", "分值：2分", "难度：简单",
                 "2、编写一个返回列表长度的函数。", "题型：代码题", "语言：Python", "参考答案：return len(items)"]
        paragraph_xml = "".join(word_paragraph(line) for line in lines)
        table_rows = [["题号", "题干", "选项A", "选项B", "答案"], ["P03", "哪个是列表？", "[]", "{}", "A"]]
        table_xml = "<w:tbl>" + "".join("<w:tr>" + "".join(
            "<w:tc>" + word_paragraph(cell) + "</w:tc>" for cell in row) + "</w:tr>" for row in table_rows) + "</w:tbl>"
        document = (
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            f"<w:body>{paragraph_xml}{table_xml}</w:body></w:document>"
        )
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("word/document.xml", document)
        questions = parse_bank("题库.docx", buffer.getvalue())
        self.assertEqual([item["type"] for item in questions], ["choice", "code", "choice"])
        self.assertEqual([item["correct_index"] for item in questions], [0, None, 0])
        self.assertEqual(questions[0]["points"], 2)
        self.assertEqual(questions[1]["answer"], "return len(items)")
        self.assertEqual(questions[2]["source_id"], "P03")
