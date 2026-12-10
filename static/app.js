"use strict";

const root = document.querySelector("#app");
const toast = document.querySelector("#toast");
const state = {
  user: null, setup: false, courses: [], courseId: null, course: null,
  page: "", room: null, feed: null, polling: null, toastTimer: null, credentials: null,
};
const teacherPages = [
  ["overview", "◫", "课堂概览"], ["groups", "⌘", "学生与分组"], ["tasks", "▤", "讨论任务"],
  ["homework", "▧", "题库作业"], ["schedule", "▦", "课表"],
  ["models", "✦", "AI 模型"], ["export", "⇩", "交互日志"], ["account", "○", "账号设置"],
];
const studentPages = [["chat", "◫", "课堂讨论"], ["tasks", "▤", "讨论任务"], ["homework", "▧", "题库作业"],
  ["schedule", "▦", "课表"]];
const adminPages = teacherPages.map(page => page[0] === "account" ? ["accounts", "○", "账号管理"] : page);

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, char => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[char]));
}
const h = escapeHtml;
const checked = condition => condition ? " checked" : "";
const selected = condition => condition ? " selected" : "";
const dateTime = value => value ? new Intl.DateTimeFormat("zh-CN", {
  month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", timeZone: "Asia/Shanghai",
}).format(new Date(value)) : "未设截止";
const chatClock = new Intl.DateTimeFormat("zh-CN", {
  month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", timeZone: "Asia/Shanghai",
});
const badge = (text, ready) => `<span class="pill${ready ? " ready" : ""}">${h(text)}</span>`;
const flash = message => {
  clearTimeout(state.toastTimer);
  toast.textContent = message;
  toast.hidden = false;
  state.toastTimer = setTimeout(() => { toast.hidden = true; }, 4600);
};

async function api(path, body, binary = false) {
  const options = {cache: "no-store"};
  if (body !== undefined) {
    Object.assign(options, {
      method: "POST", headers: {"X-Classroom": "1"},
      body: body instanceof FormData ? body : JSON.stringify(body),
    });
    if (!(body instanceof FormData)) options.headers["Content-Type"] = "application/json";
  }
  const response = await fetch(path, options);
  if (!response.ok) {
    const failure = await response.json().catch(() => ({}));
    const error = new Error(failure.error || "请求失败，请稍后重试。");
    error.status = response.status;
    throw error;
  }
  return binary ? response.blob() : response.json();
}

function formData(form) {
  return Object.fromEntries(new FormData(form));
}

function bindForm(selector, handler, container = root) {
  const form = container.querySelector(selector);
  if (!form) return;
  form.addEventListener("submit", async event => {
    event.preventDefault();
    const button = form.querySelector("button[type=submit]");
    if (button) button.disabled = true;
    const error = form.querySelector(".error");
    if (error) error.textContent = "";
    try {
      await handler(formData(form), form);
    } catch (failure) {
      if (error) error.textContent = failure.message;
      else flash(failure.message);
    } finally {
      if (button && button.isConnected) button.disabled = false;
    }
  });
}

function field(label, name, options = {}) {
  const {type = "text", placeholder = "", value = "", required = true, max = 100, hint = ""} = options;
  return `<label class="field">${h(label)}
    <input type="${type}" name="${name}" placeholder="${h(placeholder)}" value="${h(value)}"
      maxlength="${max}"${required ? " required" : ""}${type === "password" ? ' autocomplete="off"' : ""}>
    ${hint ? `<small>${h(hint)}</small>` : ""}
  </label>`;
}

function options(items, empty, current) {
  return `<option value="">${h(empty)}</option>` + items.map(item =>
    `<option value="${item.id}"${selected(item.id === current)}>${h(item.name ?? item.title)}</option>`).join("");
}

function heading(title, description) {
  return `<header class="page-head"><h1>${h(title)}</h1><p class="muted">${h(description)}</p></header>`;
}

function brand() {
  return '<div class="brand"><span class="logo" aria-hidden="true"></span><div><strong>同研</strong><small>课堂协作实验平台</small></div></div>';
}

function applyTheme(theme) {
  const page = document.documentElement;
  if (page.dataset.theme === theme) return;
  page.dataset.theme = theme;
  document.querySelector('meta[name="theme-color"]').content =
    getComputedStyle(page).getPropertyValue("--nav").trim();
}

function renderAuth() {
  applyTheme("staff");
  const setup = state.setup;
  root.innerHTML = `<div class="auth-layout">
    <section class="auth-brand">
      ${brand()}
      <div><h1>让课堂讨论<br>留下可分析的记录</h1><p>在同一个空间完成分组讨论、AI 协作和任务提交。</p></div>
      <div></div>
    </section>
    <section class="auth-main"><div class="auth-card stack">
      <div class="page-head"><h1>${setup ? "创建教师账号" : "登录课堂"}</h1>
        <p class="muted">${setup ? "首次使用请在本机初始化，随后可在班级里为学生创建账号。" : "教师、学生和管理员使用各自的账号登录。"}</p></div>
      <form id="auth" class="stack">
        ${setup ? field("显示名称", "name", {value: "张老师", max: 40}) : ""}
        ${field("账号", "username", {placeholder: "输入账号", max: 40})}
        ${field("密码", "password", {type: "password", placeholder: setup ? "至少 8 个字符" : "输入密码", max: 128})}
        <p class="error" role="alert"></p>
        <button type="submit" class="btn primary">${setup ? "创建并进入" : "登录"}</button>
      </form>
    </div></section>
  </div>`;
  bindForm("#auth", async values => {
    await api(setup ? "/api/setup" : "/api/login", values);
    await loadSession();
  });
}

async function loadSession() {
  stopPolling();
  const info = await api("/api/session");
  Object.assign(state, info, {courseId: null, course: null, room: null, feed: null, credentials: null});
  if (!state.user) {
    renderAuth();
    return;
  }
  state.page = state.user.role === "student" ? "chat" : "overview";
  state.courses = await api("/api/courses");
  state.courseId = state.courses[0]?.id ?? null;
  await refresh();
}

function coursePath(suffix = "") {
  return `/api/courses/${state.courseId}${suffix}`;
}

async function refresh() {
  state.course = state.courseId == null ? null : await api(coursePath());
  render();
}

async function refreshCourseList(preferredId = state.courseId) {
  state.courses = await api("/api/courses");
  state.courseId = state.courses.find(course => course.id === preferredId)?.id ?? state.courses[0]?.id ?? null;
  state.room = state.feed = state.credentials = null;
  await refresh();
}

function render() {
  stopPolling();
  applyTheme(state.user.role === "student" ? "student" : "staff");
  const teacher = state.user.role === "teacher";
  const admin = state.user.role === "admin";
  const roleLabel = admin ? "管理员" : teacher ? "教师" : "学生";
  const pages = admin ? adminPages : teacher ? teacherPages : studentPages;
  const pageName = pages.find(page => page[0] === state.page)?.[2] ?? "";
  const content = teacher || admin ? teacherContent() : studentContent();
  root.innerHTML = `<div class="layout">
    <aside class="sidebar">
      ${brand()}
      <nav class="nav" aria-label="${roleLabel}导航">${pages.map(([key, icon, label]) =>
        `<button type="button" data-page="${key}" class="${key === state.page ? "active" : ""}"
          ${key === state.page ? 'aria-current="page"' : ""}><span class="nav-icon" aria-hidden="true">${icon}</span>${label}</button>`).join("")}</nav>
      <div class="identity"><span class="avatar">${h(state.user.name.slice(0, 1))}</span>
        <span class="account" title="${h(state.user.name)}">${h(state.user.name)}</span><button id="logout" class="btn compact">退出</button></div>
    </aside>
    <div class="workspace">
      <div class="topbar between">
        <div class="row"><strong>${roleLabel}工作台</strong></div>
        ${state.courses.length ? `<label class="check">当前班级
          <select id="course-select">${state.courses.map(course => `<option value="${course.id}"${selected(course.id === state.courseId)}>${h(course.title)}</option>`).join("")}</select></label>` : ""}
      </div>
      <section class="content" data-view="${state.page}" aria-label="${h(pageName)}">${content}</section>
    </div>
  </div>`;
  root.querySelectorAll("[data-page]").forEach(button => button.addEventListener("click", () => {
    state.page = button.dataset.page;
    state.credentials = null;
    render();
  }));
  root.querySelector("#logout").addEventListener("click", async () => {
    await safe(async () => { await api("/api/logout", {}); await loadSession(); });
  });
  root.querySelector("#course-select")?.addEventListener("change", event => safe(async () => {
    state.courseId = Number(event.target.value);
    state.room = null;
    state.feed = null;
    state.credentials = null;
    await refresh();
  }));
  if (teacher || admin) wireTeacher();
  else wireStudent();
}

async function safe(callback) {
  try {
    await callback();
  } catch (error) {
    flash(error.message);
  }
}

function confirmDeletion(title, message, expected, label) {
  const dialog = document.createElement("dialog");
  dialog.className = "confirm-dialog";
  dialog.setAttribute("aria-labelledby", "delete-dialog-title");
  dialog.innerHTML = `<form class="stack">
    <h2 id="delete-dialog-title">${h(title)}</h2>
    <p>${h(message)}</p>
    ${field(`输入${label}以确认`, "confirmation", {placeholder: expected, max: 80})}
    <div class="confirm-actions row"><button class="btn" type="button">取消</button>
      <button class="btn primary danger" type="submit" disabled>确认删除</button></div>
  </form>`;
  document.body.append(dialog);
  const form = dialog.querySelector("form");
  const input = form.elements.confirmation;
  const confirm = form.querySelector('[type="submit"]');
  input.addEventListener("input", () => { confirm.disabled = input.value.trim() !== expected; });
  form.addEventListener("submit", event => {
    event.preventDefault();
    if (input.value.trim() === expected) dialog.close("confirm");
  });
  form.querySelector('[type="button"]').addEventListener("click", () => dialog.close());
  const decision = new Promise(resolve => dialog.addEventListener("close", () => {
    dialog.remove();
    resolve(dialog.returnValue === "confirm");
  }, {once: true}));
  dialog.showModal();
  input.focus();
  return decision;
}

function modelChecks(course, current) {
  if (!course.models.some(model => model.configured)) return '<p class="muted small">请在 AI 模型页配置 API Key。</p>';
  return `<div class="row">${course.models.filter(model => model.configured).map(model =>
    `<label class="check"><input type="checkbox" name="models" value="${model.id}"${checked(current.includes(model.id))}>
    ${h(model.name)}</label>`).join("")}</div>`;
}

function teacherContent() {
  if (state.page === "accounts") return adminContent();
  if (state.page === "account") return teacherAccount();
  if (state.page === "models") return renderModels();
  if (state.page === "schedule") return scheduleContent();
  if (!state.course || state.page === "overview") return teacherOverview();
  if (state.page === "homework") return renderHomework(true);
  if (state.page === "groups") return renderGroups();
  if (state.page === "tasks") return teacherTasks();
  return renderExport();
}

function teacherAccount() {
  return `${heading("账号设置", `当前登录账号 ${state.user.username}`)}
  <div class="stack">
    <section class="panel"><form id="teacher-profile" class="inline-form">
      ${field("教师显示名称", "name", {value: state.user.name, max: 40})}<button class="btn primary" type="submit">保存名称</button>
    </form></section>
    ${state.can_setup_admin ? `<section class="panel stack"><h2>初始化管理员</h2>
      <p class="muted small">管理员的登录账号为「管理员」。请设置独立的密码。</p>
      <form id="admin-setup" class="inline-form">
        ${field("管理员密码", "password", {type: "password", placeholder: "至少 8 个字符", max: 128})}
        <button class="btn" type="submit">创建管理员账号</button>
      </form></section>` : ""}
  </div>`;
}

function adminContent() {
  return `${heading("账号管理", "添加教师、修改显示名称，或管理教师账号的使用状态。")}
  <div class="stack">
    <section class="panel"><h2 class="panel-head">添加教师</h2>
      <form id="teacher-create" class="stack">
        <div class="inline-form">
          ${field("教师姓名", "name", {max: 40})}
          ${field("登录账号", "username", {placeholder: "例如 teacher02", max: 40})}
          ${field("初始密码", "password", {type: "password", placeholder: "至少 8 个字符", max: 128})}
          <button class="btn primary" type="submit">添加教师</button>
        </div><p class="error" role="alert"></p>
      </form>
    </section>
    <section class="panel stack"><h2>账号列表</h2>
      <div id="admin-accounts" class="stack"><p class="muted">正在读取账号…</p></div>
    </section>
  </div>`;
}

async function loadAdminAccounts() {
  const panel = root.querySelector("#admin-accounts");
  const accounts = await api("/api/admin/accounts");
  if (!panel?.isConnected) return;
  panel.innerHTML = accounts.map(account => `<div class="list-row">
    <div class="row"><strong>${h(account.name)}</strong>${badge(account.role === "admin" ? "管理员" : "教师")}
      <span class="meta">账号 ${h(account.username)}</span>
      ${account.role === "teacher" ? `${badge(account.disabled_at ? "已停用" : "启用中", !account.disabled_at)}
        <span class="meta">${account.course_count} 个班级</span>` : ""}</div>
    ${account.role === "teacher" ? `<div class="account-actions">
      <form class="inline-form account-rename" data-id="${account.id}">
        ${field("显示名称", "name", {value: account.name, max: 40})}<button class="btn compact" type="submit">保存名称</button>
      </form>
      <button class="btn compact account-status" type="button" data-id="${account.id}">${account.disabled_at ? "恢复账号" : "停用账号"}</button>
      <button class="btn compact danger account-delete" type="button" data-id="${account.id}">删除账号</button>
    </div>` : ""}
  </div>`).join("");
  panel.querySelectorAll(".account-rename").forEach(form => bindForm(`.account-rename[data-id="${form.dataset.id}"]`, async values => {
    await api(`/api/admin/teachers/${form.dataset.id}`, values);
    await loadAdminAccounts();
    flash("教师显示名称已更新。");
  }, panel));
  panel.querySelectorAll(".account-status").forEach(button => button.addEventListener("click", () => safe(async () => {
    const account = accounts.find(item => item.id === Number(button.dataset.id));
    const active = Boolean(account.disabled_at);
    button.disabled = true;
    try {
      await api(`/api/admin/teachers/${account.id}/status`, {active});
      await loadAdminAccounts();
      flash(active ? "教师账号已恢复。" : "教师账号已停用。");
    } finally {
      button.disabled = false;
    }
  })));
  panel.querySelectorAll(".account-delete").forEach(button => button.addEventListener("click", () => safe(async () => {
    const account = accounts.find(item => item.id === Number(button.dataset.id));
    const transfer = account.course_count ? `其 ${account.course_count} 个班级将交由管理员管理，课程记录保留。` : "";
    if (!await confirmDeletion(`删除 ${account.name} 的教师账号`, `删除后此账号无法恢复。${transfer}`, account.username, "登录账号")) return;
    const result = await api(`/api/admin/teachers/${account.id}/delete`, {username: account.username});
    await loadAdminAccounts();
    flash(result.moved_courses ? `教师账号已删除，${result.moved_courses} 个班级已交由管理员管理。` : "教师账号已删除。");
  })));
}

function teacherOverview() {
  const course = state.course;
  return `${heading("课堂概览", course ? course.title : "创建班级，开始组织课堂实验。")}
    <div class="stack">
      <section class="panel greeting"><div>
        <h2>${h(state.user.name)}，欢迎进入课堂</h2>
        <p class="muted">${course ? "在这里管理分组、发布协作任务，并导出课堂聊天记录。" : "添加学生后即可分组，再为小组发布讨论任务。"}</p>
      </div></section>
      ${course ? `<div class="metrics">
        <div class="panel metric"><span class="small muted">学生</span><strong>${course.members.length}</strong></div>
        <div class="panel metric"><span class="small muted">小组</span><strong>${course.groups.length}</strong></div>
        <div class="panel metric"><span class="small muted">已发布任务</span><strong>${course.tasks.length}</strong></div>
      </div>` : ""}
      <div class="${course ? "overview-panels" : ""}">
        <section class="panel"><h2 class="panel-head">新建班级</h2>
          <form id="course-form" class="stack">
            ${field("班级名称", "title", {placeholder: "例如 学习科学实验班", max: 80})}
            <div><button type="submit" class="btn primary">创建班级</button></div>
          </form>
        </section>
        ${course ? `<section class="panel stack"><h2>班级管理</h2>
          <form id="course-rename" class="stack">
            ${field("当前班级名称", "title", {value: course.title, max: 80})}
            <div class="row"><button class="btn" type="submit">保存名称</button>
              <button id="course-delete" class="btn danger" type="button">删除班级</button></div>
          </form>
        </section>` : ""}
        ${course ? `<section class="panel"><h2 class="panel-head">最近任务</h2>
          <div class="section-list">${course.tasks.slice(0, 3).map(task =>
            `<div class="list-row"><strong>${h(task.title)}</strong><small class="meta">${h(dateTime(task.due))}</small></div>`).join("")
            || '<p class="muted small">该班级还没有发布任务。</p>'}</div>
        </section>` : ""}
      </div>
    </div>`;
}

function renderGroups() {
  const course = state.course;
  const credential = state.credentials;
  return `${heading("学生与分组", "添加学生、调整小组，并设置组内可用的 AI。")}
  <div class="desk-split groups-desk">
    <div class="stack">
      ${credential ? `<div class="notice"><p><strong>${h(credential.username)}</strong>
        ${credential.password ? ` · 初始密码 <strong>${h(credential.password)}</strong>` : " · 已关联现有账号"}</p>
        ${credential.password ? '<p class="meta">密码仅在此处显示，请发给对应学生。</p>' : ""}</div>` : ""}
      <section class="panel"><h2 class="panel-head">班级名单</h2>
      ${course.members.length ? `<div class="table-wrap bounded-table"><table><thead><tr><th>研究编号</th><th>学生</th><th>账号</th><th>学号</th><th>所属小组</th><th>操作</th></tr></thead>
        <tbody>${course.members.map(member => `<tr><td>${h(member.research_id)}</td><td>${h(member.name)}</td><td>${h(member.username)}</td>
          <td><input type="text" maxlength="40" value="${h(member.student_number)}" class="student-number" data-student="${member.user_id}" aria-label="${h(member.name)}的学号"></td>
          <td><select class="move-student" data-student="${member.user_id}" aria-label="${h(member.name)}所在小组">
            ${options(course.groups, "未分组", member.group_id)}</select></td>
          <td><button class="btn compact remove-student" data-student="${member.user_id}" aria-label="移除 ${h(member.name)}">移除</button></td></tr>`).join("")}</tbody></table></div>`
        : '<p class="empty">添加第一位学生后，可在这里调整分组。</p>'}</section>
      ${course.groups.length ? `<details class="panel"><summary>小组 AI 设置</summary><div class="cols group-model-grid">
        ${course.groups.map(group => `<form class="question-editor model-form group-settings" data-group="${group.id}">
          <h3>${h(group.name)}</h3>
          <label class="check"><input type="checkbox" name="inherit"${checked(group.enabled_models === null)}>使用班级默认配置</label>
          <div data-group-models${group.enabled_models === null ? " hidden" : ""}>${modelChecks(course, group.enabled_models ?? [])}
          <p class="meta">全部取消勾选可为该组关闭 AI。</p></div>
          <div><button type="submit" class="btn compact">保存小组设置</button></div></form>`).join("")}</div></details>` : ""}
    </div>
    <div class="stack">
      <section class="panel"><h2 class="panel-head">添加学生</h2>
        <form id="add-student" class="stack">
          <div class="cols">${field("显示名称", "name", {max: 40})}${field("登录账号", "username", {max: 40, required: false, hint: "留空按 student01 的格式自动编号。"})}</div>
          <div class="cols">${field("学号", "student_number", {max: 40, required: false, hint: "学号至少 8 位时用作初始密码。"})}
          <label class="field">加入小组<select name="group_id">${options(course.groups, "暂不分组")}</select></label></div>
          <div><button type="submit" class="btn primary">添加学生</button></div>
        </form>
      </section>
      <section class="panel stack"><h2>创建小组</h2>
        <form id="add-group" class="inline-form">${field("小组名称", "name", {max: 40})}
          <button type="submit" class="btn primary">创建小组</button></form>
        <div class="between"><p class="meta">随机分组会重新分配当前全部学生。</p>
          <button id="shuffle" class="btn compact"${course.groups.length < 2 || !course.members.length ? " disabled" : ""}>随机均分</button></div>
      </section>
    </div>
  </div>`;
}

function teacherTasks() {
  const course = state.course;
  return `${heading("讨论任务", "发布课堂讨论任务，并查看学生提交的成果。")}
    <div class="desk-split">
      <section class="panel"><h2 class="panel-head">发布任务</h2>
        <form id="task-form" class="stack">
          ${field("任务标题", "title")}
          <label class="field">任务说明<textarea name="description" maxlength="5000" rows="3" required></textarea></label>
          <div class="cols">
            <label class="field">发布范围<select name="group_id">${options(course.groups, "全班")}</select></label>
            <label class="field">提交方式<select name="mode"><option value="group">每组提交一份</option><option value="individual">每人提交一份</option></select></label>
          </div>
          <div class="cols">
            <label class="field">截止时间 <input name="due" type="datetime-local"><small>北京时间，可留空。</small></label>
            ${attachmentInput()}
          </div>
          <div><button type="submit" class="btn primary">发布任务</button></div>
        </form>
      </section>
      <section class="panel stack"><h2>已发布任务</h2><div class="stack bounded-list">
        ${course.tasks.map(task => `<details class="list-disclosure submission-view" data-task="${task.id}">
          <summary>${h(task.title)} <span class="meta">· ${h(dateTime(task.due))}</span></summary>
          <div class="stack"><p class="pre small">${h(task.description)}</p>
          ${attachmentLinks(task.attachments, coursePath(`/tasks/${task.id}`))}
          <div class="submissions muted small">正在读取提交情况…</div></div></details>`).join("")
        || '<p class="empty">还没有发布任务。</p>'}
      </div></section>
    </div>`;
}

let availableModels = [];

function modelEditor(model = {}) {
  const isNew = model.id == null;
  return `<details class="panel">
    <summary>${isNew ? "添加兼容模型" : h(model.name) + " " + badge(model.configured ? "已保存密钥" : "待配置", model.configured)}</summary>
    <form class="model-form model-editor" data-model="${model.id ?? ""}">
      <div class="cols">
        ${field("显示名称", "name", {value: model.name, max: 40})}
        ${field("@ 名称", "alias", {value: model.alias, max: 32, placeholder: "例如 kimi"})}
        ${field("API 基础地址", "base_url", {type: "url", value: model.base_url, max: 300, placeholder: "https://provider.example/v1"})}
        ${field("模型标识", "model_name", {value: model.model_name, max: 120})}
      </div>
      <div class="cols">
        ${field("API Key", "key", {type: "password", required: false, max: 512,
          placeholder: model.configured ? "留空保留已保存的密钥" : "输入供应商 API Key"})}
        <label class="field">思考模式<select name="thinking">
          <option value="default"${selected(!model.thinking || model.thinking === "default")}>跟随供应商默认</option>
          <option value="disabled"${selected(model.thinking === "disabled")}>关闭</option>
          <option value="enabled"${selected(model.thinking === "enabled")}>开启</option>
        </select></label>
      </div>
      ${model.configured ? '<label class="check"><input name="clear_key" type="checkbox">清除密钥并停用该模型</label>' : ""}
      <div class="row"><button type="submit" class="btn ${isNew ? "primary" : ""}">${isNew ? "添加模型" : "保存模型"}</button>
        ${model.configured ? '<button type="button" class="btn quiet test-model">测试已保存配置</button>' : ""}</div>
    </form>
  </details>`;
}

function renderModels() {
  const course = state.course;
  return `${heading("AI 模型", "配置 DeepSeek、Kimi 或兼容 Chat Completions 的其他模型。")}
    <div class="stack">
      ${course ? `<section class="panel"><h2 class="panel-head">${h(course.title)} · 班级默认模型</h2>
        <form id="class-models" class="between">
          ${modelChecks(course, course.enabled_models)}
          <div><button type="submit" class="btn primary">保存班级模型</button></div>
        </form></section>` : ""}
      <h2>模型与 API 凭据</h2>
      <div id="model-list" class="cols model-grid">${(course?.models ?? availableModels).map(modelEditor).join("")}${modelEditor()}</div>
    </div>`;
}

function renderExport() {
  const course = state.course;
  return `${heading("交互日志", "按会话类型、小组、任务和时间导出聊天原文。")}
    <div class="desk-split">
      <section class="panel">
        <h2 class="panel-head">导出聊天记录</h2>
        <form id="export-form" class="stack">
          <div class="cols form-trio">
            <label class="field">小组<select name="group_id">${options(course.groups, "所有小组")}</select></label>
            <label class="field">任务<select name="task_id">${options(course.tasks, "所有任务与自由讨论")}</select></label>
            <label class="field">会话类型<select name="channel">
              <option value="all">全部可导出的会话</option><option value="group">小组讨论</option><option value="ai_private">AI 私聊</option>
              ${course.export_dm ? '<option value="private">学生私聊</option>' : ""}</select></label>
          </div>
          <div class="cols">
            <label class="field">开始时间 <span class="meta">北京时间</span><input type="datetime-local" name="start"></label>
            <label class="field">结束时间 <span class="meta">北京时间，不含该时刻</span><input type="datetime-local" name="end"></label>
          </div>
          <p class="notice small">用 Excel 查看，用 JSONL 分析。每条消息都附北京时间和 UTC 时间戳，学生以研究编号标识。</p>
          <div><button type="submit" class="btn primary">下载交互日志 ZIP</button></div>
        </form>
      </section>
      <div class="stack"><section class="panel"><h2 class="panel-head">私聊与采集范围</h2>
        <form id="privacy-form" class="stack">
          <label class="check"><input type="checkbox" name="ai_dm_enabled"${checked(course.ai_dm_enabled)}>允许学生与已启用的 AI 单独私聊</label>
          <p class="meta">AI 私聊可由教师导出。关闭 AI 私聊后，学生可以查看已保存的会话。</p>
          <label class="field">学生之间可私聊的范围<select name="dm_mode">
            <option value="off"${selected(course.dm_mode === "off")}>关闭私聊</option>
            <option value="group"${selected(course.dm_mode === "group")}>仅限本组学生</option>
            <option value="class"${selected(course.dm_mode === "class")}>同班学生</option>
          </select></label>
          <label class="check"><input type="checkbox" name="export_dm"${checked(course.export_dm)}>允许导出启用后发送的学生私聊正文</label>
          <p class="meta">学生端会显示当前采集范围。</p>
          <div><button type="submit" class="btn">保存范围</button></div>
        </form>
      </section>
      <section class="panel"><h2 class="panel-head">最近导出</h2><div id="export-history" class="section-list bounded-list"></div></section></div>
    </div>`;
}

const beijingDate = value => value ? `${value}:00+08:00` : "";
const modelChoices = form => new FormData(form).getAll("models").map(Number);

function wireTeacher() {
  if (state.page === "accounts") {
    bindForm("#teacher-create", async (values, form) => {
      await api("/api/admin/teachers", values);
      form.reset();
      await loadAdminAccounts();
      flash("教师账号已添加。");
    });
    safe(loadAdminAccounts);
    return;
  }
  bindForm("#teacher-profile", async values => {
    await api("/api/teacher/profile", values);
    Object.assign(state, await api("/api/session"));
    render();
    flash("教师显示名称已保存。");
  });
  bindForm("#admin-setup", async values => {
    await api("/api/admin/setup", values);
    Object.assign(state, await api("/api/session"));
    render();
    flash("管理员账号已创建。");
  });
  bindForm("#course-form", async values => {
    const course = await api("/api/courses", values);
    await refreshCourseList(course.id);
    flash("班级已创建。");
  });
  bindForm("#course-rename", async values => {
    await api(coursePath("/rename"), values);
    await refreshCourseList();
    flash("班级名称已更新。");
  });
  root.querySelector("#course-delete")?.addEventListener("click", () => safe(async () => {
    const course = state.course;
    if (!await confirmDeletion(`删除班级「${course.title}」`,
        "删除不可恢复。班级内的分组、聊天、讨论任务、作业和提交记录将永久删除，学生账号保留。",
        course.title, "班级名称")) return;
    await api(`/api/courses/${course.id}/delete`, {title: course.title});
    await refreshCourseList();
    flash("班级已删除。");
  }));
  if (state.page === "models") wireModels();
  if (!state.course) return;
  if (state.page === "schedule") wireSchedule(true);
  if (state.page === "homework") wireHomework(true);
  if (state.page === "groups") wireGroups();
  if (state.page === "tasks") wireTeacherTasks();
  if (state.page === "export") wireExport();
}

function wireGroups() {
  bindForm("#add-group", async values => {
    await api(coursePath("/groups"), values);
    await refresh();
    flash("小组已创建。");
  });
  bindForm("#add-student", async values => {
    state.credentials = await api(coursePath("/students"), values);
    await refresh();
    flash("学生已添加。");
  });
  root.querySelector("#shuffle").addEventListener("click", () => safe(async () => {
    if (!window.confirm("重新随机分配班级里的所有学生？")) return;
    await api(coursePath("/shuffle"), {});
    await refresh();
    flash("已完成随机分组。");
  }));
  root.querySelectorAll(".move-student").forEach(select => select.addEventListener("change", () => safe(async () => {
    try {
      await api(coursePath(`/students/${select.dataset.student}`), {group_id: select.value});
      await refresh();
      flash("小组已更新。");
    } catch (error) {
      await refresh();
      throw error;
    }
  })));
  root.querySelectorAll(".student-number").forEach(input => input.addEventListener("change", () => safe(async () => {
    const member = state.course.members.find(item => item.user_id === Number(input.dataset.student));
    const studentNumber = input.value.trim();
    try {
      await api(coursePath(`/students/${member.user_id}/number`), {student_number: studentNumber});
      member.student_number = studentNumber;
      input.value = studentNumber;
      flash("学号已保存。");
    } catch (error) {
      input.value = member.student_number;
      throw error;
    }
  })));
  root.querySelectorAll(".remove-student").forEach(button => button.addEventListener("click", () => safe(async () => {
    const member = state.course.members.find(item => item.user_id === Number(button.dataset.student));
    if (!window.confirm(`将 ${member.name} 移出当前班级？此前的课堂记录会保留。`)) return;
    button.disabled = true;
    try {
      await api(coursePath(`/students/${member.user_id}/remove`), {});
      state.credentials = null;
      await refresh();
      flash("学生已移出当前班级。");
    } finally {
      if (button.isConnected) button.disabled = false;
    }
  })));
  root.querySelectorAll(".group-settings").forEach(form => {
    form.elements.inherit.addEventListener("change", () => {
      form.querySelector("[data-group-models]").hidden = form.elements.inherit.checked;
    });
    bindForm(`.group-settings[data-group="${form.dataset.group}"]`, async (_values, target) => {
      await api(coursePath(`/groups/${form.dataset.group}/models`),
        {models: target.elements.inherit.checked ? null : modelChoices(target)});
      await refresh();
      flash("小组 AI 设置已保存。");
    });
  });
}

function wireTeacherTasks() {
  bindForm("#task-form", async (values, form) => {
    const details = {title: values.title, description: values.description, group_id: values.group_id,
      mode: values.mode, due: beijingDate(values.due)};
    await api(coursePath("/tasks"), uploadPayload(details, form));
    await refresh();
    flash("任务已发布。");
  });
  root.querySelectorAll(".submission-view").forEach(details => details.addEventListener("toggle", () => safe(async () => {
    if (!details.open) return;
    const container = details.querySelector(".submissions");
    const results = await api(coursePath(`/tasks/${details.dataset.task}/submissions`));
    if (!details.isConnected) return;
    container.innerHTML = results.length ? `<div class="section-list">${results.map(item =>
      `<div class="list-row"><div class="stack"><strong>${h(item.group_name ? item.group_name + " · " : "")}${h(item.name)} · ${h(item.research_id)}</strong>
      <p class="pre">${h(item.content)}</p></div><span class="meta">${h(dateTime(item.created))}</span></div>`).join("")}</div>`
      : "还没有提交。";
  })));
}

function wireModels() {
  const list = root.querySelector("#model-list");
  if (!state.course) {
    safe(async () => {
      availableModels = await api("/api/models");
      if (!list.isConnected) return;
      list.innerHTML = availableModels.map(modelEditor).join("") + modelEditor();
      bindModelEditors(list);
    });
  } else {
    bindModelEditors(list);
  }
  bindForm("#class-models", async (_values, form) => {
    await api(coursePath("/settings"), {models: modelChoices(form), dm_mode: state.course.dm_mode,
      export_dm: Boolean(state.course.export_dm)});
    await refresh();
    flash("班级 AI 设置已保存。");
  });
}

function bindModelEditors(list) {
  list.querySelectorAll(".model-editor").forEach(form => {
    const id = form.dataset.model;
    const path = id ? `/api/models/${id}` : "/api/models";
    bindForm(`.model-editor[data-model="${id}"]`, async values => {
      await api(path, {...values, clear_key: Boolean(values.clear_key)});
      await refresh();
      flash("模型配置已保存。");
    }, list);
    form.querySelector(".test-model")?.addEventListener("click", event => safe(async () => {
      const button = event.currentTarget;
      button.disabled = true;
      button.textContent = "测试中…";
      try {
        await api(path + "/test", {});
        flash("模型连接成功，已收到测试回复。");
      } finally {
        button.textContent = "测试已保存配置";
        button.disabled = false;
      }
    }));
  });
}

function wireExport() {
  bindForm("#privacy-form", async values => {
    await api(coursePath("/settings"), {dm_mode: values.dm_mode, export_dm: Boolean(values.export_dm),
      models: state.course.enabled_models, ai_dm_enabled: Boolean(values.ai_dm_enabled)});
    await refresh();
    flash("私聊范围已保存。");
  });
  const exportForm = root.querySelector("#export-form");
  exportForm.elements.channel.addEventListener("change", () => {
    const privateChat = ["private", "ai_private"].includes(exportForm.elements.channel.value);
    exportForm.elements.task_id.disabled = privateChat;
    if (privateChat) exportForm.elements.task_id.value = "";
  });
  bindForm("#export-form", async values => {
    const filters = new URLSearchParams({...values, start: beijingDate(values.start), end: beijingDate(values.end)});
    const courseId = state.courseId;
    const file = await api(coursePath("/export?") + filters, undefined, true);
    const url = URL.createObjectURL(file);
    const link = document.createElement("a");
    link.href = url;
    link.download = `classroom-${courseId}-logs.zip`;
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 5000);
    await loadExports();
    flash("交互日志已生成。");
  });
  safe(loadExports);
}

async function loadExports() {
  const panel = root.querySelector("#export-history");
  if (!panel) return;
  const logs = await api(coursePath("/exports"));
  if (!panel.isConnected) return;
  panel.innerHTML = logs.length ? logs.map(log => {
    const filters = JSON.parse(log.filters);
    const label = {group: "小组讨论", private: "学生私聊", ai_private: "AI 私聊", all: "全部可导出的会话"}[filters.channel];
    return `<div class="list-row"><span>${h(label)} · ${log.message_count} 条</span><span class="meta">${h(dateTime(log.created))}</span></div>`;
  }).join("") : '<p class="muted small">还没有导出记录。</p>';
}

function roomsFor(course) {
  const group = course.group;
  const rooms = group ? [
    {key: "general", title: "小组自由讨论", group_id: group.id},
    ...course.tasks.map(task => ({key: `task-${task.id}`, title: task.title, group_id: group.id, task_id: task.id})),
  ] : [];
  return rooms.concat((course.ai_private ?? []).map(model => ({
    key: `ai-${model.id}`, title: model.name, ai_peer_id: model.id, writable: model.writable,
  })), course.classmates.map(peer => ({key: `peer-${peer.id}`, title: peer.name, peer_id: peer.id})));
}

function studentContent() {
  if (state.page === "schedule") return scheduleContent();
  if (!state.course) return heading("课堂工作台", "请联系教师将你的账号加入班级。");
  if (state.page === "tasks") return studentTasks();
  if (state.page === "homework") return renderHomework(false);
  const course = state.course;
  const rooms = roomsFor(course);
  if (!rooms.some(room => room.key === state.room?.key && room.group_id === state.room?.group_id)) {
    state.room = rooms.find(room => room.task_id) ?? rooms[0] ?? null;
    state.feed = null;
  } else {
    state.room = rooms.find(room => room.key === state.room.key);
  }
  const room = state.room;
  const isAIPrivate = Boolean(room?.ai_peer_id);
  const aiRooms = rooms.filter(item => item.ai_peer_id);
  const peers = rooms.filter(item => item.peer_id);
  const roomButton = item => `<button type="button" class="btn room-button${item.key === room?.key ? " active" : ""}"
    data-room="${item.key}" aria-pressed="${item.key === room?.key}">${item.ai_peer_id ? '<span class="room-ai-mark">AI</span>' : ""}
    <span class="room-title">${h(item.title)}</span>${item.writable === false ? '<span class="meta">停用</span>' : ""}</button>`;
  const currentTask = course.tasks.find(task => task.id === room?.task_id);
  const mentionButtons = room?.group_id && course.models.length ? course.models.map(model =>
    `<button type="button" class="btn compact mention-model" data-model="${h(model.alias)}">@${h(model.name)}</button>`).join("") : "";
  const notice = isAIPrivate ? "AI 私聊 · 教师可导出此会话作为课堂研究记录"
    : room?.peer_id ? (course.export_dm ? "当前学生私聊正文可纳入课堂研究导出" : "当前学生私聊正文不纳入课堂研究导出")
    : "组内讨论用于课堂研究，可由教师导出";
  return `<header class="page-head panel greeting chat-greeting"><div><h1>课堂讨论</h1>
    <p class="muted">${h(course.group?.name ?? "未分组")} · 研究编号 ${h(course.research_id)}
    <button type="button" id="refresh-class" class="linkbtn">刷新课堂</button></p></div></header>
  <div class="chat">
    <aside class="room-list panel" aria-label="会话列表">
      <h2>会话</h2>
      ${aiRooms.length || course.dm_mode !== "off" ? `<p class="room-label">私聊</p>
        <div class="stack room-items">${aiRooms.map(roomButton).join("")}${peers.map(roomButton).join("")}
        ${!aiRooms.length && !peers.length ? '<p class="meta">暂无可私聊的同学</p>' : ""}</div>` : ""}
      <p class="room-label">小组讨论</p>
      <div class="stack room-items">${rooms.filter(item => item.group_id).map(roomButton).join("") || '<p class="meta">等待教师分组</p>'}</div>
    </aside>
    ${room ? `<section class="chat-panel panel" aria-label="${h(room.title)}">
      <header class="chat-heading between"><div><h2>${h(room.title)}</h2>
        <p class="meta">${notice}</p>
        ${currentTask ? `<details class="small"><summary>任务说明</summary><p class="pre">${h(currentTask.description)}</p>
          ${attachmentLinks(currentTask.attachments, coursePath(`/tasks/${currentTask.id}`))}</details>` : ""}</div>
        ${room.group_id && course.models.length ? badge("AI 已启用", true) : ""}</header>
      <div class="stream" id="stream" aria-label="聊天记录" tabindex="0"><p class="empty">正在读取消息…</p></div>
      ${room.writable === false ? `<div class="composer"><p class="meta">此 AI 已停用，可以继续查看历史消息。</p>
        <p id="chat-status" class="meta composer-status" role="status"></p></div>` : `<form id="composer" class="composer">
        <div id="reply-banner" class="between notice small" hidden><span></span><button type="button" id="clear-reply" class="btn compact">取消引用</button></div>
        <label class="field">消息<textarea name="content" id="message-text" maxlength="8000" rows="2" required placeholder="${isAIPrivate ? "输入想问 AI 的问题" : "输入讨论内容"}"></textarea></label>
        <div class="between"><div class="row">${mentionButtons}</div><button type="submit" class="btn primary">发送消息</button></div>
        ${mentionButtons || isAIPrivate ? '<p class="meta">调用时，本会话的近期消息和引用内容会发送给所选模型。</p>' : ""}
        <p id="chat-status" class="meta composer-status" role="status"></p>
      </form>`}
    </section>` : '<div class="panel empty">等待教师把你分入小组。</div>'}
  </div>`;
}

function studentTasks() {
  return `${heading("讨论任务", "查看教师发布的任务，提交个人或小组成果。")}
    <div class="cols student-task-grid">${state.course.tasks.map(task => {
      const due = task.due && Date.parse(task.due) < Date.now();
      const canSubmit = !due && (task.mode === "individual" || state.course.group);
      return `<details class="panel student-task" data-task="${task.id}">
        <summary>${h(task.title)} <span class="meta">· ${h(dateTime(task.due))}</span></summary>
        <div class="stack">
          <div class="row">${badge(task.mode === "group" ? "小组提交" : "个人提交", true)}${due ? badge("已截止") : ""}
            ${state.course.group ? `<button type="button" class="btn compact task-chat" data-task="${task.id}">进入讨论</button>` : ""}</div>
          <p class="pre">${h(task.description)}</p>
          ${attachmentLinks(task.attachments, coursePath(`/tasks/${task.id}`))}
          <form class="stack task-submit">
            <label class="field">提交内容<textarea name="content" maxlength="10000" required disabled></textarea></label>
            <p class="meta task-status">展开后读取提交状态。</p><p class="error" role="alert"></p>
            ${canSubmit ? '<div><button type="submit" class="btn primary" disabled>保存提交</button></div>' : ""}
          </form>
        </div>
      </details>`;
    }).join("") || '<div class="panel empty">还没有发布任务。</div>'}</div>`;
}

function wireStudent() {
  if (!state.course) return;
  if (state.page === "schedule") {
    wireSchedule(false);
    return;
  }
  if (state.page === "homework") {
    wireHomework(false);
    return;
  }
  if (state.page === "tasks") {
    wireStudentTasks();
    return;
  }
  root.querySelector("#refresh-class")?.addEventListener("click", () => safe(async () => {
    const draft = root.querySelector("#message-text")?.value;
    const prior = state.room?.key;
    await refresh();
    if (draft != null && prior === state.room?.key && root.querySelector("#message-text")) {
      root.querySelector("#message-text").value = draft;
    }
  }));
  root.querySelectorAll("[data-room]").forEach(button => button.addEventListener("click", () => selectRoom(button.dataset.room)));
  if (state.room) wireChat();
}

function wireStudentTasks() {
  root.querySelectorAll(".task-chat").forEach(button => button.addEventListener("click", () => selectRoom(`task-${button.dataset.task}`)));
  root.querySelectorAll(".student-task").forEach(details => {
    const path = () => coursePath(`/tasks/${details.dataset.task}/submissions`);
    const textarea = details.querySelector("textarea");
    const button = details.querySelector("button[type=submit]");
    const status = details.querySelector(".task-status");
    const readSubmission = async () => {
      const saved = (await api(path()))[0];
      if (!details.isConnected) return;
      textarea.value = saved?.content ?? "";
      textarea.disabled = !button;
      if (button) button.disabled = false;
      status.textContent = saved ? `最近提交 ${dateTime(saved.created)}` : "尚未提交";
    };
    details.addEventListener("toggle", () => { if (details.open) safe(readSubmission); });
    bindForm(".task-submit", async values => {
      await api(path(), values);
      await readSubmission();
      flash("任务成果已保存。");
    }, details);
  });
}

function selectRoom(key) {
  state.room = roomsFor(state.course).find(room => room.key === key) ?? null;
  state.feed = null;
  state.page = "chat";
  render();
}

function stopPolling() {
  clearTimeout(state.polling);
  state.polling = null;
}

function scopeOf(room) {
  if (room.ai_peer_id) return {ai_peer_id: room.ai_peer_id};
  return room.peer_id ? {peer_id: room.peer_id} : {group_id: room.group_id, task_id: room.task_id ?? ""};
}

function chatPath(room, query = {}) {
  return coursePath("/chat?") + new URLSearchParams({...scopeOf(room), ...query});
}

function wireChat() {
  const stream = root.querySelector("#stream");
  const input = root.querySelector("#message-text");
  const room = state.room;
  const feed = {messages: [], calls: new Map(), reply: null, clientId: null, hasOlder: false, busy: false, writable: room.writable !== false};
  state.feed = feed;
  let replyId = null;
  let lastContent = null;

  const setQuote = message => {
    const banner = root.querySelector("#reply-banner");
    feed.reply = message;
    banner.hidden = !message;
    if (message) {
      banner.querySelector("span").textContent = `引用 ${message.model_label ?? message.sender_name} · ${message.content.slice(0, 80)}`;
      input.focus();
    }
  };
  root.querySelector("#clear-reply")?.addEventListener("click", () => setQuote(null));
  root.querySelectorAll(".mention-model").forEach(button => button.addEventListener("click", () => {
    const prefix = input.value && !/\s$/.test(input.value) ? " " : "";
    input.value += `${prefix}@${button.dataset.model} `;
    input.focus();
  }));
  stream.addEventListener("click", event => {
    const button = event.target.closest("button");
    if (!button) return;
    if (button.dataset.reply) setQuote(feed.messages.find(item => item.id === Number(button.dataset.reply)));
    if (button.dataset.older) safe(async () => {
      button.disabled = true;
      try { await fetchMessages({before: feed.messages[0]?.id}); }
      finally { if (button.isConnected) button.disabled = false; }
    });
  });
  bindForm("#composer", async values => {
    const content = values.content;
    const quote = feed.reply?.id ?? null;
    if (content !== lastContent || quote !== replyId || !feed.clientId) {
      feed.clientId = Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, "0")).join("");
      lastContent = content;
      replyId = quote;
    }
    await api(coursePath("/chat"), {...scopeOf(room), content, reply_id: quote,
      client_id: feed.clientId, export_dm: Boolean(state.course.export_dm)});
    if (!stream.isConnected) return;
    if (input.value === content) input.value = "";
    if (feed.reply?.id === quote) setQuote(null);
    feed.clientId = null;
    await fetchMessages(feed.messages.length ? {after: feed.messages.at(-1).id} : {});
    stream.scrollTop = stream.scrollHeight;
  });

  async function fetchMessages(query = {}) {
    if (feed.busy || !stream.isConnected) return;
    feed.busy = true;
    try {
      const result = await api(chatPath(room, query));
      if (!stream.isConnected) return;
      const top = stream.scrollTop;
      const height = stream.scrollHeight;
      const stick = height - top - stream.clientHeight < 70;
      const statusKey = JSON.stringify(result.calls);
      const fresh = !query.after && !query.before;
      if (fresh || query.before) feed.hasOlder = result.has_more;
      if (result.messages.length || fresh || statusKey !== feed.statusKey) {
        const combined = new Map([...feed.messages, ...result.messages].map(message => [message.id, message]));
        feed.messages = [...combined.values()].sort((left, right) => left.id - right.id);
        feed.calls = new Map(result.calls.map(call => [call.trigger_id, call]));
        feed.statusKey = statusKey;
        const chatStatus = root.querySelector("#chat-status");
        chatStatus.textContent = result.calls.some(call => call.state === "pending") ? "AI 正在生成回复…" : "";
        renderStream(stream, feed);
        stream.scrollTop = query.before ? top + stream.scrollHeight - height : (fresh || stick ? stream.scrollHeight : top);
      }
    } finally {
      feed.busy = false;
    }
  }

  let ticks = 0;
  async function poll() {
    if (!stream.isConnected) return;
    try {
      if (++ticks % 6 === 0) {
        const latest = await api(coursePath());
        if (!stream.isConnected) return;
        if (JSON.stringify(state.course) !== JSON.stringify(latest)) {
          const draft = input?.value;
          const key = state.room?.key;
          state.course = latest;
          render();
          if (draft != null && state.room?.key === key && root.querySelector("#message-text")) root.querySelector("#message-text").value = draft;
          return;
        }
      }
      await fetchMessages(feed.messages.length ? {after: feed.messages.at(-1).id} : {});
      root.querySelector("#chat-status")?.classList.remove("error");
    } catch (error) {
      if (!stream.isConnected) return;
      if (error.status === 401) {
        await safe(loadSession);
        return;
      }
      if (error.status === 404) {
        await safe(refreshCourseList);
        return;
      }
      const status = root.querySelector("#chat-status");
      status.textContent = error.message;
      status.classList.add("error");
    }
    if (stream.isConnected) state.polling = setTimeout(poll, 1600);
  }
  poll();
}

function renderStream(stream, feed) {
  const older = feed.hasOlder ? '<div class="empty"><button class="btn compact" data-older="1">加载更早的消息</button></div>' : "";
  stream.innerHTML = older + (feed.messages.length ? feed.messages.map(message => {
    const author = message.model_label ?? message.sender_name ?? "学生";
    const call = feed.calls.get(message.id);
    const status = call?.state === "failed" ? `<p class="error">${h(call.model_label)} · ${h(call.error)}</p>` : "";
    return `<article class="message${message.sender_id === state.user.id ? " mine" : ""}${message.model_label ? " ai" : ""}">
      <span class="avatar" aria-hidden="true">${h(message.model_label ? "AI" : author.slice(0, 1))}</span>
      <div class="speech"><div class="speech-head"><strong>${h(author)}</strong><time class="meta" datetime="${h(message.created)}">${h(chatClock.format(new Date(message.created)))}</time></div>
      <div class="bubble">${message.reply_id ? `<div class="quote">${h(message.reply_author)} · ${h(message.reply_content?.slice(0, 100))}</div>` : ""}
        <p class="pre">${h(message.content)}</p></div>
      ${status}${feed.writable ? `<div class="message-tools"><button class="linkbtn" data-reply="${message.id}" aria-label="引用 ${h(author)} 的发言">引用</button></div>` : ""}</div>
    </article>`;
  }).join("") : '<p class="empty">还没有消息。发一条消息开始讨论。</p>');
}

loadSession().catch(error => {
  root.innerHTML = `<div class="content"><p class="error">${h(error.message)}</p></div>`;
});
