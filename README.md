# 同研 · 课堂协作实验平台

同研是一套面向课堂小组协作与学习过程研究的 Web 平台。教师可以分组、发布任务和课表、查看作答并导出研究数据。学生可以与组员讨论、用 `@` 调用 AI、私聊 AI，并在线完成作业。

项目使用 Python、Flask、SQLite 和原生 HTML/CSS/JavaScript。聊天客户端约每 1.6 秒轮询新消息。模型调用由服务端后台线程处理。

## 界面

截图来自本项目，使用虚构的人名、班级、题目和对话。

![学生小组讨论与 Kimi 回复](docs/screenshots/student-chat.png)

| 教师工作台 | 学生逐题作答 |
| --- | --- |
| ![教师工作台](docs/screenshots/teacher-overview.png) | ![题库作业逐题作答](docs/screenshots/student-homework.png) |
| **教师交互日志导出** | **学生每周课表** |
| ![按会话类型筛选与导出日志](docs/screenshots/teacher-export.png) | ![学生每周课表](docs/screenshots/student-schedule.png) |

## 核心功能

| 场景 | 实现 |
| --- | --- |
| 班级管理 | 教师管理自己负责的班级与学生分组。管理员可管理所有班级，并添加、停用、恢复和删除教师账号。 |
| 协作任务 | 支持全班或指定小组、截止时间和附件。任务可按组或按人提交，并有独立讨论会话。 |
| 组内 AI 和 AI 私聊 | 教师按班级和小组启用模型。学生可用 `@kimi`、`@deepseek` 等名称触发模型，也可进入独立的 AI 私聊。一次调用读取当前会话的近期消息和明确引用的内容。 |
| 周课表 | 录入课程时间、地点、任课教师和备注，保存草稿后发布。学生查看班级已发布的版本。 |
| 题库作业 | 导入 `.docx`、结构化 JSON、CSV 或含静态 `questions` 数组的 HTML。发布前可修改题型、答案、知识点、分值和难度。选择题自动判分，代码题由教师批改。 |

## 本机运行

需要 Python 3.10 或更新版本。在项目目录运行以下命令。

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python app.py --port 8010
```

1. 打开 [本机课堂](http://127.0.0.1:8010/)，按页面提示创建教师账号。
2. 在 **课堂概览** 创建班级，在 **学生与分组** 添加学生和分组，并向每位学生发放各自的登录凭据。
3. 如需管理员，在服务器本机以教师账号登录，进入 **账号设置** 设置管理员密码，再使用「管理员」账号登录。
4. 在 **AI 模型** 保存供应商密钥，测试连接并启用模型。平台预置 DeepSeek 和 Kimi，也支持配置兼容 OpenAI Chat Completions 的 HTTPS 服务。模型标识可按供应商账号权限调整。

默认数据目录是 `data/classroom/`。使用 `--data-dir` 可为不同课堂指定独立的数据库和密钥。停止服务后，可用同一条启动命令继续之前的课堂。

## 研究数据导出

| 导出入口 | 数据 |
| --- | --- |
| 交互日志 | ZIP 包含 Excel、CSV 和 JSONL 聊天记录，以及 AI 调用、任务、提交和导出条件。消息含北京时间、UTC 时间、会话 ID 和引用消息 ID。AI 调用表记录触发消息和输入上下文的消息 ID。 |
| 题库作业 | 支持按单份作业或全班导出。记录研究编号、题目 ID、正确答案、学生答案、判分状态、出题与作答时间、得分、难度和知识点。 |

同一班级的两类数据可用研究编号关联。用于知识追踪时，可筛选已提交且 `is_correct` 为 `0` 或 `1` 的答题记录，按 `answered_at` 和 `response_id` 排序。学生之间的私聊正文导出由教师显式开启，覆盖开启后发送的相应消息。

## 项目结构

| 路径 | 内容 |
| --- | --- |
| `app.py`、`classroom_core.py`、`storage.py` | 登录、班级、聊天、角色权限和 SQLite 数据结构 |
| `models_api.py` | 模型连接和响应解析 |
| `homework.py`、`question_bank.py`、`word_bank.py` | 作业流程与题库导入 |
| `schedule.py`、`attachments.py`、`answer_export.py` | 课表、附件与数据导出 |
| `static/`、`tests/`、`docs/screenshots/` | 前端、自动化测试与界面截图 |

```powershell
.\.venv\Scripts\python -m unittest discover -s tests -v
```

运行时数据库、`server.key`、API Key、师生账号表和研究导出保存在本地。公开仓库只需要源码、依赖清单、测试、README 和使用虚构数据的截图。

