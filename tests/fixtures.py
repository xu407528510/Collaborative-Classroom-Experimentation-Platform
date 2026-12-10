from app import ADMIN_ACCOUNT, app, configure, create_user
from classroom_core import create_course, db
from storage import now


TEST_PASSWORD = "fixture-only-password"


def classroom_fixture(directory):
    configure(directory)
    with app.app_context(), db() as conn:
        teacher = create_user("teacher", TEST_PASSWORD, "张老师", "teacher")
        course = create_course("协作学习实验", teacher, "group")
        first_group = conn.execute("INSERT INTO groups_(course_id,name) VALUES(?,?)", (course, "第一小组")).lastrowid
        second_group = conn.execute("INSERT INTO groups_(course_id,name) VALUES(?,?)", (course, "第二小组")).lastrowid
        for index, name in enumerate(("学生甲", "学生乙", "学生丙"), 1):
            student_id = create_user(f"student{index:02}", TEST_PASSWORD, name, "student")
            conn.execute("INSERT INTO members(course_id,user_id,group_id,research_id,student_number) VALUES(?,?,?,?,?)",
                         (course, student_id, first_group if index < 3 else second_group, f"S{index:04}", f"900000000{index:03}"))
        create_user(ADMIN_ACCOUNT, TEST_PASSWORD, ADMIN_ACCOUNT, "admin")
        conn.execute("INSERT INTO tasks(course_id,title,description,mode,created) VALUES(?,?,?,'group',?)",
                     (course, "校园共享空间设计", "选择一个可改善校园自习空间的方案。", now()))
