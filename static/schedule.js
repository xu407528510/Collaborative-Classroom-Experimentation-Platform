"use strict";

const scheduleDays = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"];
const scheduleDayName = new Intl.DateTimeFormat("en-US", {weekday: "short", timeZone: "Asia/Shanghai"});
const schedulePublishedTime = new Intl.DateTimeFormat("zh-CN", {
  year: "numeric", month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", timeZone: "Asia/Shanghai",
});

function scheduleContent() {
  if (!state.course) return heading("课表", state.user.role === "student" ? "加入班级后即可查看课表。" : "请先在课堂概览创建班级。");
  return `${heading("课表", `${state.course.title} · 每周课表 · 北京时间`)}
    <div id="class-schedule" class="stack"><p class="panel empty" role="status">正在加载课表…</p></div>`;
}

function scheduleBoard(lessons, canEdit, today) {
  const week = scheduleDays.map(() => []);
  lessons.forEach((lesson, index) => {
    const card = `<span class="schedule-time">${h(lesson.start)}–${h(lesson.end)}</span>
      <strong>${h(lesson.title)}</strong>
      ${lesson.location ? `<span class="meta">${h(lesson.location)}</span>` : ""}
      ${lesson.instructor ? `<span class="meta">${h(lesson.instructor)}</span>` : ""}
      ${lesson.notes ? `<span class="schedule-note meta">${h(lesson.notes)}</span>` : ""}`;
    week[lesson.day - 1].push(canEdit
      ? `<button class="schedule-card" type="button" data-edit-lesson="${index}" aria-label="编辑${h(lesson.title)}">${card}</button>`
      : `<div class="schedule-card">${card}</div>`);
  });

  return `<div class="schedule-scroll"><div class="schedule-week" aria-label="每周课表">
    ${week.map((cards, index) => `<section class="schedule-day${index + 1 === today ? " schedule-today" : ""}">
      <div class="schedule-day-head">
        <h2>${scheduleDays[index]}${index + 1 === today ? ' <span class="schedule-current">今天</span>' : ""}</h2>
        ${canEdit ? `<button class="btn compact schedule-add" type="button" data-add-lesson="${index + 1}"
          aria-label="添加${scheduleDays[index]}的课程" title="添加${scheduleDays[index]}的课程">＋</button>` : ""}
      </div>
      <div class="schedule-day-list">${cards.join("") || '<p class="meta">暂无课程</p>'}</div>
    </section>`).join("")}
  </div></div>`;
}

function wireSchedule(canEdit) {
  const panel = root.querySelector("#class-schedule");
  const path = coursePath("/schedule");
  const today = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"].indexOf(scheduleDayName.format(new Date())) + 1;
  let timetable = null;
  let requesting = false;

  const paint = () => {
    if (!panel.isConnected) return;
    const published = timetable.published_at
      ? `最近发布 ${schedulePublishedTime.format(new Date(timetable.published_at))}` : "尚未发布";
    const pending = timetable.revision > 0 && timetable.revision !== timetable.published_revision;
    const lessons = canEdit ? timetable.draft : timetable.lessons;
    panel.innerHTML = `<div class="panel between schedule-toolbar">
      <div class="row">${canEdit ? `${badge(pending ? "有未发布的更改" : timetable.published_at ? "已发布" : "草稿", pending)}
        <span class="meta">${lessons.length} 节课</span>` : ""}<span class="meta">${published}</span></div>
      <div class="row">
        ${canEdit ? `<button class="btn" type="button" data-add-lesson="${today}">添加课程</button>
          <button class="btn primary" type="button" data-publish-schedule${pending ? "" : " disabled"}>
            ${lessons.length ? "发布课表" : pending ? "发布空课表" : "发布课表"}</button>` : ""}
        <button class="btn quiet" type="button" data-refresh-schedule>刷新</button>
      </div>
    </div>
    ${canEdit || timetable.published_at ? scheduleBoard(lessons, canEdit, today)
      : '<p class="panel empty">老师发布后，课表会显示在这里。</p>'}`;
  };

  const load = async () => {
    requesting = true;
    try {
      timetable = await api(path);
      paint();
    } catch (error) {
      if (!panel.isConnected) return;
      if (error.status === 401 || error.status === 404) {
        await safe(loadSession);
        return;
      }
      panel.innerHTML = `<div class="panel between"><p class="error" role="alert">${h(error.message)}</p>
        <button class="btn" type="button" data-refresh-schedule>重试</button></div>`;
    } finally {
      requesting = false;
    }
  };

  panel.addEventListener("click", event => {
    const button = event.target.closest("button");
    if (!button || requesting) return;
    if (button.hasAttribute("data-refresh-schedule")) {
      button.disabled = true;
      load();
      return;
    }
    if (!canEdit || !timetable) return;
    if (button.hasAttribute("data-publish-schedule")) {
      requesting = true;
      button.disabled = true;
      safe(async () => {
        try {
          timetable = await api(path + "/publish", {revision: timetable.revision});
          paint();
          flash("课表已发布，学生现在可以查看。");
        } finally {
          requesting = false;
          if (button.isConnected) button.disabled = false;
        }
      });
      return;
    }

    const index = Number(button.dataset.editLesson ?? -1);
    if (!button.hasAttribute("data-add-lesson") && index < 0) return;
    const {draft, revision} = timetable;
    const lesson = draft[index] ?? {day: Number(button.dataset.addLesson)};
    editScheduleLesson(lesson, index >= 0, async (values, remove) => {
      const lessons = draft.slice();
      if (remove) lessons.splice(index, 1);
      else {
        values.day = Number(values.day);
        if (index >= 0) lessons[index] = values;
        else lessons.push(values);
      }
      timetable = await api(path, {revision, lessons});
      paint();
      flash("草稿已保存。发布后，学生将看到更新。");
    });
  });

  load();
}

function editScheduleLesson(lesson, editing, save) {
  const dialog = document.createElement("dialog");
  dialog.className = "confirm-dialog schedule-dialog";
  dialog.setAttribute("aria-labelledby", "schedule-dialog-title");
  dialog.innerHTML = `<form class="stack">
    <h2 id="schedule-dialog-title">${editing ? "编辑课程" : "添加课程"}</h2>
    ${field("课程名称", "title", {value: lesson.title, max: 80})}
    <div class="schedule-form-times">
      <label class="field">星期<select name="day" required>
        ${scheduleDays.map((label, index) => `<option value="${index + 1}"${selected(lesson.day === index + 1)}>${label}</option>`).join("")}
      </select></label>
      ${field("上课时间", "start", {type: "time", value: lesson.start})}
      ${field("下课时间", "end", {type: "time", value: lesson.end})}
    </div>
    <div class="cols">
      ${field("上课地点（选填）", "location", {value: lesson.location, max: 80, required: false})}
      ${field("任课教师（选填）", "instructor", {value: lesson.instructor, max: 40, required: false})}
    </div>
    <label class="field">备注（选填）<textarea name="notes" maxlength="240" rows="2">${h(lesson.notes)}</textarea></label>
    <p class="error" role="alert"></p>
    <div class="row between">
      ${editing ? '<button class="btn danger" type="submit" value="remove" formnovalidate>从草稿移除</button>' : "<span></span>"}
      <div class="row"><button class="btn" type="button">取消</button>
        <button class="btn primary" type="submit" value="save">保存草稿</button></div>
    </div>
  </form>`;
  document.body.append(dialog);
  const form = dialog.querySelector("form");
  const buttons = [...form.querySelectorAll("button")];
  let saving = false;
  dialog.addEventListener("cancel", event => { if (saving) event.preventDefault(); });
  dialog.addEventListener("close", () => dialog.remove(), {once: true});
  form.querySelector('[type="button"]').addEventListener("click", () => dialog.close());
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (saving) return;
    saving = true;
    buttons.forEach(button => { button.disabled = true; });
    const error = form.querySelector(".error");
    error.textContent = "";
    try {
      await save(formData(form), event.submitter?.value === "remove");
      dialog.close();
    } catch (failure) {
      error.textContent = failure.message;
    } finally {
      saving = false;
      buttons.forEach(button => { button.disabled = false; });
    }
  });
  dialog.showModal();
  form.elements.title.focus();
}
