import csv
import io
import json
import tempfile
import time
import unittest
import zipfile
from unittest.mock import patch

from openpyxl import load_workbook

from app import app, configure
from fixtures import TEST_PASSWORD, classroom_fixture
from models_api import ModelError, complete


class ClassroomTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        classroom_fixture(self.directory.name)
        app.config["TESTING"] = True
        self.teacher = self.login("teacher")
        self.student = self.login("student01")
        self.peer = self.login("student02")
        self.other = self.login("student03")

    def post(self, client, path, body, status=200):
        result = client.post(path, json=body, headers={"X-Classroom": "1"})
        self.assertEqual(result.status_code, status, result.get_json())
        return result.get_json()

    def login(self, account):
        client = app.test_client()
        self.post(client, "/api/login", {"username": account, "password": TEST_PASSWORD})
        return client

    def chat(self, client, text, tag, **extra):
        return self.post(client, "/api/courses/1/chat",
                         {"content": text, "client_id": tag, "group_id": 1, "task_id": 1, **extra})["id"]

    def archive(self, filters=""):
        result = self.teacher.get("/api/courses/1/export" + filters)
        self.assertEqual(result.status_code, 200)
        return zipfile.ZipFile(io.BytesIO(result.data))

    def raw(self, archive):
        return [json.loads(line) for line in archive.read("chat_messages.jsonl").decode().splitlines()]

    def wait_for_replies(self, length, url="/api/courses/1/chat?group_id=1&task_id=1", client=None):
        client = client or self.student
        end = time.monotonic() + 3
        while time.monotonic() < end:
            response = client.get(url).get_json()
            answers = [row for row in response["messages"] if row["model_label"]]
            if len(answers) >= length:
                return answers
            time.sleep(.03)
        self.fail("AI replies did not arrive")

    def configure_models(self):
        models = self.teacher.get("/api/models").get_json()
        for model in models:
            updated = {**model, "key": "test-key"}
            self.post(self.teacher, f"/api/models/{model['id']}", updated)
        self.post(self.teacher, "/api/courses/1/settings", {"models": [1, 2], "dm_mode": "group", "export_dm": False})
        self.assertNotIn("test-key", self.teacher.get("/api/models").get_data(as_text=True))

    def test_model_selection_and_cross_model_context(self):
        self.configure_models()
        self.post(self.teacher, "/api/models", {
            "name": "自定义助手", "alias": "custom", "base_url": "https://models.example.com/v1",
            "model_name": "classroom-example", "thinking": "default", "key": "third-key",
        })
        self.post(self.teacher, "/api/courses/1/groups/2/models", {"models": [3]})
        self.assertEqual(self.other.get("/api/courses/1").get_json()["models"][0]["alias"], "custom")
        inputs = []

        def provider(config, _key, messages):
            inputs.append((config["alias"], json.loads(messages[-1]["content"])))
            return f"来自 {config['name']} 的回答", 200, 30

        with patch("app.complete", side_effect=provider):
            first = self.chat(self.student, "@DeepSeek 给一个方案", "first")
            deepseek = self.wait_for_replies(1)[0]
            self.assertEqual(self.chat(self.student, "@DeepSeek 给一个方案", "first"), first)
            second = self.chat(self.peer, "@Kimi 补充这个方案", "second", reply_id=deepseek["id"])
            answers = self.wait_for_replies(2)
        self.assertEqual([name for name, _ in inputs], ["deepseek", "kimi"])
        self.assertEqual(answers[-1]["reply_id"], second)
        history = inputs[1][1]["讨论记录"]
        self.assertIn(deepseek["content"], [message["正文"] for message in history])
        self.assertIn("S0001", [message["发言者"] for message in history])
        self.assertNotIn("学生甲", str(inputs))
        with self.archive("?task_id=1") as archive:
            calls = list(csv.DictReader(io.StringIO(archive.read("ai_calls.csv").decode("utf-8-sig"))))
            self.assertIn(deepseek["id"], json.loads(calls[-1]["context_message_ids"]))
            self.assertEqual([record["sender_type"] for record in self.raw(archive)].count("ai"), 2)

    def test_interaction_logs_keep_original_text_and_research_ids(self):
        text = "  =1+2\n第二行，讨论原文。  "
        message_id = self.chat(self.student, text, "source")
        reply = self.chat(self.peer, "收到。", "reply", reply_id=message_id)
        self.assertEqual(self.other.get("/api/courses/1/chat?group_id=1&task_id=1").status_code, 403)
        self.assertEqual(self.peer.get("/api/courses/1/export").status_code, 403)
        with self.archive("?group_id=1&task_id=1") as archive:
            records = self.raw(archive)
            row = next(item for item in records if item["message_id"] == message_id)
            self.assertEqual(row["message_text"], text)
            self.assertEqual(row["sender_research_id"], "S0001")
            self.assertEqual(records[-1]["reply_to_message_id"], message_id)
            self.assertEqual(records[-1]["message_id"], reply)
            csv_rows = list(csv.DictReader(io.StringIO(archive.read("chat_messages.csv").decode("utf-8-sig"))))
            self.assertEqual(csv_rows[-2]["message_text"], "'" + text)
            self.assertNotIn("学生甲", json.dumps(records, ensure_ascii=False))
        self.assertEqual(len(self.teacher.get("/api/courses/1/exports").get_json()), 1)

    def test_private_logs_follow_capture_setting_and_are_excluded_from_ai(self):
        url = "/api/courses/1/chat"
        payload = {"peer_id": 3, "content": "私聊早期消息", "client_id": "private-before", "export_dm": False}
        self.post(self.student, url, payload)
        self.assertEqual(self.teacher.get("/api/courses/1/export?channel=private").status_code, 403)
        self.assertEqual(self.other.get("/api/courses/1/chat?peer_id=2").status_code, 403)
        self.configure_models()
        self.post(self.teacher, "/api/courses/1/settings", {"models": [1], "dm_mode": "group", "export_dm": True})
        updated = {**payload, "client_id": "private-after", "content": "@deepseek 私聊新消息"}
        self.post(self.student, url, updated, status=409)
        self.post(self.student, url, {**updated, "export_dm": True})
        with self.archive("?channel=private") as archive:
            rows = self.raw(archive)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["message_text"], "@deepseek 私聊新消息")
            self.assertEqual(rows[0]["recipient_research_id"], "S0002")
            self.assertEqual(len(archive.read("ai_calls.csv").splitlines()), 1)

    def test_ai_private_chat_is_personal_and_exports_both_sides(self):
        self.configure_models()
        course = "/api/courses/1"
        chat = course + "/chat"
        direct = chat + "?ai_peer_id=1"
        self.chat(self.student, "仅限组内历史", "prior-group")
        self.post(self.student, chat, {"peer_id": 3, "content": "仅限同学私聊", "client_id": "prior-peer", "export_dm": False})
        inputs = []

        def provider(config, _key, messages):
            inputs.append((config["alias"], json.loads(messages[-1]["content"])))
            return f"来自 {config['name']} 的私聊回复", 60, 20

        first = {"ai_peer_id": 1, "content": "咨询实验设计\n保留换行", "client_id": "direct-1"}
        with patch("app.complete", side_effect=provider):
            first_id = self.post(self.student, chat, first)["id"]
            deepseek = self.wait_for_replies(1, direct)[0]
            self.assertEqual(self.post(self.student, chat, first)["id"], first_id)
            self.post(self.student, chat, {**first, "ai_peer_id": 2, "reply_id": deepseek["id"]}, 400)
            self.post(self.student, chat, {**first, "ai_peer_id": 2, "content": "另一个模型的问题", "client_id": "direct-kimi"})
            self.wait_for_replies(1, chat + "?ai_peer_id=2")
            self.post(self.student, chat, {**first, "content": "继续刚才的问题", "reply_id": deepseek["id"], "client_id": "direct-2"})
            self.wait_for_replies(2, direct)
        self.assertEqual([alias for alias, _ in inputs], ["deepseek", "kimi", "deepseek"])
        self.assertIn(deepseek["content"], str(inputs[-1]))
        self.assertNotIn("另一个模型的问题", str(inputs[-1]))
        self.assertNotIn("仅限组内历史", str(inputs))
        self.assertNotIn("仅限同学私聊", str(inputs))
        self.assertEqual(self.peer.get(direct).get_json()["messages"], [])
        self.assertEqual(self.student.get(course).get_json()["ai_private"][0]["name"], "DeepSeek")
        self.assertEqual(self.student.get(course + "/export?channel=ai_private").status_code, 403)
        with self.archive("?channel=ai_private") as archive:
            records = self.raw(archive)
            self.assertEqual({row["channel"] for row in records}, {"ai_private"})
            self.assertEqual(len(records), 6)
            self.assertEqual(len({row["conversation_id"] for row in records}), 2)
            self.assertEqual(records[0]["message_text"], first["content"])
            self.assertEqual(records[0]["conversation_student_research_id"], "S0001")
            self.assertEqual(records[1]["recipient_research_id"], "S0001")
            self.assertEqual(records[1]["conversation_model"], "DeepSeek")
            self.assertEqual(records[1]["reply_to_message_id"], first_id)
            self.assertRegex(records[0]["sent_at_beijing"], r"^\d{4}/\d{1,2}/\d{1,2}  \d{2}:\d{2}:\d{2}$")
            self.assertTrue(records[0]["sent_at_utc"].endswith("+00:00"))
            book = load_workbook(io.BytesIO(archive.read("聊天记录.xlsx")), read_only=True)
            self.assertEqual(book["聊天记录"]["A2"].value, records[0]["sent_at_beijing"])
            self.assertEqual(book["聊天记录"]["E2"].value, first["content"])
            book.close()
        with self.archive("?channel=all") as archive:
            self.assertEqual({row["channel"] for row in self.raw(archive)}, {"group", "ai_private"})

    def test_ai_private_respects_class_and_group_switches(self):
        self.configure_models()
        course = "/api/courses/1"
        chat = course + "/chat"
        direct = chat + "?ai_peer_id=1"
        self.post(self.teacher, course + "/groups/2/models", {"models": []})
        self.assertEqual(self.other.get(course).get_json()["ai_private"], [])
        self.assertEqual(self.other.get(direct).status_code, 403)
        self.post(self.teacher, course + "/students/4", {"group_id": None})
        self.assertTrue(self.other.get(course).get_json()["ai_private"][0]["writable"])
        message = {"ai_peer_id": 1, "content": "未分组的学生也能提问", "client_id": "ungrouped"}
        with patch("app.complete", return_value=("这是单独的 AI 回复", 20, 10)):
            self.post(self.other, chat, message)
            self.wait_for_replies(1, direct, self.other)
        self.post(self.teacher, course + "/settings", {"models": [1, 2], "dm_mode": "off",
                                                       "export_dm": False, "ai_dm_enabled": False})
        self.assertFalse(self.other.get(course).get_json()["ai_private"][0]["writable"])
        self.assertEqual(len(self.other.get(direct).get_json()["messages"]), 2)
        self.post(self.other, chat, {**message, "client_id": "after-disabled"}, 403)
        self.assertEqual(self.student.get(direct).status_code, 403)
        with self.archive("?channel=ai_private") as archive:
            self.assertTrue(all(row["group_id"] is None for row in self.raw(archive)))

    def test_teacher_setup_roster_and_group_submissions(self):
        self.post(self.teacher, "/api/setup", {"username": "duplicate", "name": "何老师", "password": "12345678"}, 409)
        new_course = self.post(self.teacher, "/api/courses", {"title": "第二节课"})["id"]
        path = f"/api/courses/{new_course}"
        group = self.post(self.teacher, path + "/groups", {"name": "讨论组"})["id"]
        credentials = self.post(self.teacher, path + "/students", {"username": "student04", "name": "王同学", "group_id": group})
        self.post(self.teacher, path + "/students", {"username": "student02", "name": "学生乙", "group_id": group})
        new_student = app.test_client()
        self.post(new_student, "/api/login", credentials)
        task = self.post(self.teacher, path + "/tasks", {
            "title": "新任务", "description": "请小组合作完成。", "mode": "group", "group_id": group,
        })["id"]
        submission_url = path + f"/tasks/{task}/submissions"
        self.post(new_student, submission_url, {"content": "研究成果"})
        self.assertEqual(self.peer.get(submission_url).get_json()[0]["content"], "研究成果")
        self.assertEqual(self.teacher.get(submission_url).get_json()[0]["research_id"], "S0001")
        self.assertEqual(self.other.get(submission_url).status_code, 403)

    def test_remove_and_readd_student_preserves_course_history(self):
        first = "/api/courses/1"
        message_id = self.chat(self.student, "课程内既有消息", "historical")
        course = self.teacher.get(first).get_json()
        member = next(item for item in course["members"] if item["username"] == "student01")
        remove = first + f"/students/{member['user_id']}/remove"
        self.post(self.peer, remove, {}, 403)
        self.post(self.teacher, remove, {})
        self.post(self.teacher, remove, {})
        self.assertNotIn(member["user_id"], [item["user_id"] for item in self.teacher.get(first).get_json()["members"]])
        self.assertEqual(self.student.get(first).status_code, 403)
        self.assertEqual(self.student.get("/api/courses").get_json(), [])
        self.assertEqual(self.peer.get(first + f"/chat?peer_id={member['user_id']}").status_code, 403)
        self.post(app.test_client(), "/api/login", {"username": "student01", "password": TEST_PASSWORD}, 403)
        with self.archive() as archive:
            self.assertIn(message_id, [item["message_id"] for item in self.raw(archive)])
        self.post(self.teacher, first + "/students", {
            "name": member["name"], "student_number": member["student_number"], "group_id": 2,
        })
        restored = next(item for item in self.teacher.get(first).get_json()["members"] if item["user_id"] == member["user_id"])
        self.assertEqual(restored["group_id"], 2)
        self.assertEqual(restored["research_id"], member["research_id"])
        self.assertEqual(self.student.get(first).status_code, 200)

    def test_numbered_student_account_uses_student_number_for_initial_password(self):
        sid = "210000000004"
        result = self.post(self.teacher, "/api/courses/1/students", {"name": "示例同学", "student_number": sid})
        self.assertEqual(result, {"username": "student04", "password": sid})
        self.post(app.test_client(), "/api/login", result)

    def test_browser_script_has_javascript_mime_type(self):
        with self.teacher.get("/assets/app.js") as response:
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.mimetype, "text/javascript")
            self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")

    def test_admin_can_manage_existing_and_new_classes(self):
        self.assertEqual(self.teacher.get("/api/session").get_json()["user"]["name"], "张老师")
        self.assertEqual(self.teacher.get("/api/admin/accounts").status_code, 403)
        admin = self.login("管理员")
        accounts = admin.get("/api/admin/accounts").get_json()
        self.assertEqual([account["role"] for account in accounts], ["teacher", "admin"])
        self.assertEqual(accounts[1]["username"], "管理员")
        self.assertEqual(admin.get("/api/courses/1").get_json(), self.teacher.get("/api/courses/1").get_json())
        self.assertEqual(admin.get("/api/models").get_json(), self.teacher.get("/api/models").get_json())
        model = admin.get("/api/models").get_json()[0]
        self.post(admin, f"/api/models/{model['id']}", {**model, "key": "admin-test-key"})
        self.assertTrue(self.teacher.get("/api/models").get_json()[0]["configured"])
        with patch("app.complete", return_value=("连接成功", 1, 1)):
            self.post(admin, f"/api/models/{model['id']}/test", {})
        self.assertEqual(admin.get("/api/courses/1/export").status_code, 200)
        course_id = self.post(admin, "/api/courses", {"title": "管理员新建课堂"})["id"]
        path = f"/api/courses/{course_id}"
        self.assertIn(course_id, [course["id"] for course in self.teacher.get("/api/courses").get_json()])
        group_id = self.post(admin, path + "/groups", {"name": "实验组"})["id"]
        self.post(admin, path + "/students", {"username": "student01", "name": "学生甲", "group_id": group_id})
        task = self.post(admin, path + "/tasks", {
            "title": "管理员发布任务", "description": "讨论实验安排。", "mode": "group", "group_id": group_id,
        })["id"]
        self.assertEqual(self.teacher.get(path).get_json()["tasks"][0]["id"], task)
        self.assertEqual(self.student.get(path + "/export").status_code, 403)
        self.post(admin, "/api/admin/teachers/1", {"name": "张老师（教师）"})
        self.assertEqual(self.teacher.get("/api/session").get_json()["user"]["name"], "张老师（教师）")

    def test_admin_can_add_suspend_restore_and_delete_teacher(self):
        admin = self.login("管理员")
        credentials = {"username": "teacher02", "password": "teacher02-test"}
        new_account = {**credentials, "name": "李老师"}
        self.post(self.teacher, "/api/admin/teachers", new_account, 403)
        teacher_id = self.post(admin, "/api/admin/teachers", new_account)["id"]
        path = f"/api/admin/teachers/{teacher_id}"
        old_session = app.test_client()
        self.post(old_session, "/api/login", credentials)
        course_id = self.post(old_session, "/api/courses", {"title": "李老师的班级"})["id"]
        course_path = f"/api/courses/{course_id}"
        self.assertEqual(self.teacher.get(course_path).status_code, 403)

        self.post(self.teacher, path + "/status", {"active": False}, 403)
        self.post(admin, path + "/status", {"active": False})
        self.post(app.test_client(), "/api/login", credentials, 401)
        self.post(admin, path + "/status", {"active": True})
        self.assertEqual(old_session.get(course_path).status_code, 401)
        self.post(old_session, "/api/login", credentials)
        self.assertEqual(old_session.get(course_path).status_code, 200)

        self.post(admin, path + "/delete", {"username": "wrong"}, 409)
        self.assertEqual(self.post(admin, path + "/delete", {"username": credentials["username"]})["moved_courses"], 1)
        self.assertNotIn(teacher_id, [record["id"] for record in admin.get("/api/admin/accounts").get_json()])
        self.assertEqual(admin.get(course_path).status_code, 200)
        self.post(app.test_client(), "/api/login", credentials, 401)
        replacement = self.post(admin, "/api/admin/teachers", new_account)["id"]
        self.assertNotEqual(replacement, teacher_id)
        self.assertEqual(old_session.get("/api/courses").status_code, 401)

    def test_schedule_students_only_see_published_class_version(self):
        path = "/api/courses/1/schedule"
        first = {"title": "课表测试", "day": 1, "start": "09:00", "end": "09:45"}
        empty = {"lessons": [], "published_at": None}
        self.assertEqual(self.student.get(path).get_json(), empty)
        self.assertEqual(app.test_client().get(path).status_code, 401)
        self.post(self.student, path, {"revision": 0, "lessons": [first]}, 403)
        draft = self.post(self.teacher, path, {"revision": 0, "lessons": [first]})
        self.assertEqual(draft["revision"], 1)
        self.assertEqual(self.student.get(path).get_json(), empty)
        self.post(self.student, path + "/publish", {"revision": 1}, 403)
        self.post(self.teacher, path + "/publish", {"revision": 1})
        published = self.student.get(path).get_json()
        self.assertEqual(set(published), {"lessons", "published_at"})
        self.assertTrue(published["published_at"])
        self.assertEqual(published["lessons"][0]["title"], first["title"])

        admin = self.login("管理员")
        revised = {**first, "title": "调整后的课表", "location": "机房 302"}
        self.post(admin, path, {"revision": 1, "lessons": [revised]})
        self.post(self.teacher, path, {"revision": 1, "lessons": [first]}, 409)
        self.post(self.teacher, path + "/publish", {"revision": 1}, 409)
        self.assertEqual(self.student.get(path).get_json(), published)
        self.post(admin, path + "/publish", {"revision": 2})
        self.assertEqual(self.student.get(path).get_json()["lessons"][0]["location"], "机房 302")

        self.post(admin, path, {"revision": 2, "lessons": []})
        self.assertEqual(len(self.student.get(path).get_json()["lessons"]), 1)
        self.post(admin, path + "/publish", {"revision": 3})
        self.assertEqual(self.student.get(path).get_json()["lessons"], [])
        self.assertTrue(self.student.get(path).get_json()["published_at"])

    def test_schedule_sorts_lessons_and_rejects_invalid_or_overlapping_times(self):
        path = "/api/courses/1/schedule"
        first = {"title": "第一节", "day": 2, "start": "09:00", "end": "09:45"}
        for changes in ({"day": True}, {"day": 8}, {"start": "08:60"}, {"end": "08:45"}):
            self.post(self.teacher, path, {"revision": 0, "lessons": [{**first, **changes}]}, 400)
        overlap = {**first, "title": "冲突课程", "start": "09:30", "end": "10:45"}
        self.post(self.teacher, path, {"revision": 0, "lessons": [first, overlap]}, 400)
        second = {**overlap, "title": "第二节", "start": "09:45"}
        sunday = {**first, "title": "周日课程", "day": 7}
        result = self.post(self.teacher, path, {"revision": 0, "lessons": [sunday, second, first]})
        self.assertEqual([lesson["title"] for lesson in result["draft"]], ["第一节", "第二节", "周日课程"])

    def test_schedule_survives_restart_and_is_deleted_with_class(self):
        path = "/api/courses/1"
        lesson = {"title": "\u7814\u8ba8\u8bfe", "day": 1, "start": "09:00", "end": "09:45"}
        saved = self.post(self.teacher, path + "/schedule", {"revision": 0, "lessons": [lesson]})
        published = self.post(self.teacher, path + "/schedule/publish", {"revision": saved["revision"]})
        configure(self.directory.name)
        self.assertEqual(self.student.get(path + "/schedule").get_json()["lessons"], published["lessons"])
        title = self.teacher.get(path).get_json()["title"]
        self.post(self.teacher, path + "/delete", {"title": title})
        configure(self.directory.name)
        self.assertEqual(self.teacher.get(path + "/schedule").status_code, 404)
        self.assertEqual(self.student.get("/api/courses").get_json(), [])


class ProviderAdapterTest(unittest.TestCase):
    def test_provider_request_uses_configured_api_route_and_ignores_reasoning(self):
        config = {"base_url": "https://api.moonshot.cn/v1", "model_name": "kimi-k3.1-pro", "thinking": "default"}
        body = {"choices": [{"message": {"content": "公开回答", "reasoning_content": "内部推理"}}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 10}}
        with patch("models_api.PublicHTTPSConnection") as https:
            connection = https.return_value
            connection.getresponse.return_value.status = 200
            connection.getresponse.return_value.read.return_value = json.dumps(body).encode()
            self.assertEqual(complete(config, "credential", [{"role": "user", "content": "测试"}]), ("公开回答", 20, 10))
            method, endpoint, payload, headers = connection.request.call_args.args
            self.assertEqual((method, endpoint), ("POST", "/v1/chat/completions"))
            self.assertEqual(headers["Authorization"], "Bearer credential")
            self.assertEqual(json.loads(payload)["model"], "kimi-k3.1-pro")
            self.assertNotIn("thinking", json.loads(payload))
            connection.getresponse.return_value.status = 401
            with self.assertRaisesRegex(ModelError, "401"):
                complete(config, "credential", [])


class FreshInstallTest(unittest.TestCase):
    def test_first_run_can_create_teacher_and_empty_course(self):
        headers = {"X-Classroom": "1"}
        with tempfile.TemporaryDirectory() as directory:
            configure(directory)
            with app.test_client() as client:
                self.assertTrue(client.get("/api/session").get_json()["setup"])
                creation = client.post("/api/setup", headers=headers, json={
                    "name": "李老师", "username": "teacher", "password": "test-password",
                })
                self.assertEqual(creation.status_code, 200)
                self.assertEqual(client.get("/api/session").get_json()["user"]["role"], "teacher")
                course = client.post("/api/courses", headers=headers, json={"title": "第一门课"})
                self.assertEqual(course.status_code, 200)
                course_id = course.get_json()["id"]
                self.assertEqual(client.get(f"/api/courses/{course_id}").get_json()["members"], [])

    def test_real_admin_is_initialized_separately(self):
        headers = {"X-Classroom": "1"}
        with tempfile.TemporaryDirectory() as directory:
            configure(directory)
            teacher = app.test_client()
            admin = app.test_client()
            self.assertEqual(teacher.post("/api/setup", headers=headers, json={
                "name": "张老师", "username": "teacher", "password": "teacher-password",
            }).status_code, 200)
            self.assertTrue(teacher.get("/api/session").get_json()["can_setup_admin"])
            self.assertEqual(admin.post("/api/admin/setup", headers=headers, json={
                "password": "admin-password",
            }).status_code, 401)
            self.assertEqual(teacher.post("/api/admin/setup", headers=headers, json={
                "password": "admin-password",
            }).status_code, 200)
            self.assertEqual(admin.post("/api/login", headers=headers, json={
                "username": "管理员", "password": "admin-password",
            }).status_code, 200)
            self.assertFalse(teacher.get("/api/session").get_json()["can_setup_admin"])
