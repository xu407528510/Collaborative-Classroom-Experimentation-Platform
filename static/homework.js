"use strict";

function attachmentInput() {
  return '<label class="field">附件<input type="file" name="files" multiple><small>可上传 Word 等资料。最多 3 个文件，每个不超过 5 MB。</small></label>';
}

function attachmentLinks(files, path) {
  if (!files?.length) return "";
  return `<div class="attachment-list row" aria-label="附件">${files.map(file =>
    `<a class="btn compact attachment-link" href="${path}/attachments/${file.id}">${h(file.name)} <span class="meta">${Math.max(1, Math.ceil(file.size / 1024))} KB</span></a>`).join("")}</div>`;
}

function uploadPayload(details, form) {
  const files = [...(form.elements.files?.files ?? [])];
  if (!files.length) return details;
  if (files.length > 3 || files.some(file => file.size > 5 * 1024 * 1024 || !file.size)) {
    throw new Error("最多上传 3 个非空附件，每个不超过 5 MB。");
  }
  const body = new FormData();
  body.append("payload", JSON.stringify(details));
  files.forEach(file => body.append("files", file));
  return body;
}

const assignmentPath = suffix => coursePath("/assignments" + (suffix ?? ""));
const gradeNames = {correct: "正确", incorrect: "错误", partial: "部分得分", pending: "待批改", unanswered: "未作答"};
const observedScore = number => Number((Number(number) || 0).toFixed(4));
const closed = assignment => assignment.due && Date.parse(assignment.due) < Date.now();
const recordTime = new Intl.DateTimeFormat("zh-CN", {month: "2-digit", day: "2-digit", hour: "2-digit",
  minute: "2-digit", second: "2-digit", timeZone: "Asia/Shanghai"});

function renderHomework(teacher) {
  return `${heading("题库作业", teacher ? "导入题库、发布个人作业，查看并导出逐题答题记录。"
    : "逐题作答，全部完成后提交。每题保存后可在下次登录继续。")}
    <div class="stack" id="homework-workspace">
      ${teacher ? `<details class="panel" id="homework-create">
        <summary>新建题库作业</summary>
        <div class="stack">
          <form id="bank-import" class="bank-import stack">
            <div class="inline-form">
              <label class="field">题库文件<input type="file" name="bank" accept=".docx,.html,.htm,.json,.csv" required></label>
              <button type="submit" class="btn">识别题目</button>
            </div>
            <p class="meta">支持 Word（.docx）、包含 questions 数组的 HTML、JSON 和结构化 CSV。</p>
            <p class="error" role="alert"></p>
          </form>
          <form id="assignment-publish" class="desk-split">
            <div class="stack">
              ${field("作业名称", "title", {placeholder: "例如 信息技术基础测验"})}
              <label class="field">作业说明<textarea name="description" maxlength="5000" rows="2"></textarea></label>
              <div class="cols">
                <label class="field">发布范围<select name="group_id">${options(state.course.groups, "全班")}</select></label>
                <label class="field">截止时间<input name="due" type="datetime-local"><small>北京时间，可留空。</small></label>
              </div>
              ${attachmentInput()}
              <p class="meta">这里的附件供学生下载。含答案的题库请通过上方导入。</p>
            </div>
            <div class="stack">
              <div class="between"><h3 id="bank-count">题目预览</h3><button id="add-question" type="button" class="btn compact">手动加题</button></div>
              <div id="bank-editor" class="stack bank-preview"><p class="muted small">先识别题库或添加一道题。</p></div>
              <p class="error" role="alert"></p><div><button type="submit" class="btn primary">发布作业</button></div>
            </div>
          </form>
        </div>
      </details>` : ""}
      <div class="homework-board">
        <section class="homework-library stack" aria-label="作业列表">
          <div class="between"><h2>已发布作业</h2>${teacher ?
            `<a class="btn compact" href="${assignmentPath("/export")}">导出班级答题数据</a>` : ""}</div>
          <div id="assignment-list" class="stack bounded-list"><p class="muted">正在读取作业…</p></div>
        </section>
        <section id="homework-detail" class="stack" aria-label="${teacher ? "作答情况" : "作答区"}" hidden></section>
      </div>
    </div>`;
}

function wireHomework(teacher) {
  const list = root.querySelector("#assignment-list");
  if (!list) return;
  if (teacher) wireBankEditor();
  safe(async () => {
    try { await loadAssignments(teacher, list); }
    catch (error) { if (list.isConnected) list.textContent = error.message; }
  });
}

async function loadAssignments(teacher, list) {
  const assignments = await api(assignmentPath());
  if (!list.isConnected) return;
  list.innerHTML = assignments.map(assignment => {
    const active = list.dataset.active === String(assignment.id);
    const action = teacher ? "查看作答情况" : assignment.submitted_at ? "" : assignment.attempt_id ? "继续作答" : "开始作答";
    const status = teacher ? `已提交 ${assignment.submitted_count} 人`
      : assignment.submitted_at ? "已提交" : `已作答 ${assignment.answered_count}/${assignment.question_count}`;
    const url = assignmentPath(`/${assignment.id}`);
    return `<article class="panel stack assignment-card${active ? " active-assignment" : ""}" data-assignment-card="${assignment.id}">
      <div class="between"><div><h3>${h(assignment.title)}</h3>
      <p class="meta">${assignment.question_count} 题 · 满分 ${observedScore(assignment.total_points)} · ${h(dateTime(assignment.due))}</p></div>
      <span class="pill assignment-status${(teacher ? assignment.submitted_count : assignment.submitted_at) ? " ready" : ""}">${h(status)}</span>
    </div>
    ${teacher ? "" : `<progress value="${assignment.answered_count}" max="${assignment.question_count}" aria-label="作业答题进度"${active ? "" : " hidden"}></progress>`}
    ${assignment.description || assignment.attachments.length ? `<details class="assignment-notes">
      <summary>作业说明与附件</summary>${assignment.description ? `<p class="pre small">${h(assignment.description)}</p>` : ""}
      ${attachmentLinks(assignment.attachments, url)}</details>` : ""}
    ${action || teacher ? `<div class="row">${action ? `<button type="button" class="btn compact ${teacher ? "" : "primary"} open-assignment" data-assignment="${assignment.id}"
      ${!teacher && closed(assignment) ? "disabled" : ""}${!teacher && active ? " hidden" : ""}>${!teacher && closed(assignment) ? "已截止" : action}</button>` : ""}
      ${teacher ? `<a class="btn quiet compact" href="${url}/export">导出这份作业</a>` : ""}</div>` : ""}</article>`;
  }).join("") || '<p class="panel empty">还没有发布题库作业。</p>';
  list.querySelectorAll(".open-assignment").forEach(button => button.addEventListener("click", () => safe(async () => {
    const assignment = assignments.find(item => item.id === Number(button.dataset.assignment));
    const detail = root.querySelector("#homework-detail");
    if (list.getAttribute("aria-busy") === "true" || (!teacher && list.dataset.active === button.dataset.assignment)) return;
    list.setAttribute("aria-busy", "true");
    button.disabled = true;
    try {
      if (teacher) {
        await showResults(assignment, detail);
        if (!detail.isConnected) return;
        root.querySelector("#homework-create").open = false;
        openHomeworkPane(detail, list, assignment.id);
      } else {
        await showNextQuestion(assignment, detail, list);
      }
      if (detail.isConnected) detail.closest(".content").scrollTop = 0;
    } finally {
      list.removeAttribute("aria-busy");
      button.disabled = false;
    }
  })));
}

function openHomeworkPane(detail, list, assignmentId, answered = null) {
  detail.hidden = false;
  detail.closest(".homework-board").classList.add("has-assignment");
  list.dataset.active = assignmentId;
  list.querySelectorAll("[data-assignment-card]").forEach(card => {
    const active = Number(card.dataset.assignmentCard) === assignmentId;
    card.classList.toggle("active-assignment", active);
    const progress = card.querySelector("progress");
    if (progress) {
      progress.hidden = !active;
      const button = card.querySelector(".open-assignment");
      if (button) {
        button.hidden = active;
        if (active) button.textContent = "继续作答";
      }
      if (active && answered !== null) {
        progress.value = answered;
        card.querySelector(".assignment-status").textContent = `已作答 ${answered}/${progress.max}`;
      }
    }
  });
}

function questionEditor(question, index, open) {
  const defaults = ["未标注", "简单", "中等", "困难"];
  const language = question.language || "";
  const code = question.type === "code";
  return `<details class="question-editor" data-question="${index}"${open ? " open" : ""}>
    <summary><span class="question-summary">${h(question.source_id)} · ${code ? "代码题" : "选择题"} · ${h(question.stem.slice(0, 45) || "填写题干")}</span>
      ${question.issue ? badge("需核对") : ""}</summary>
    <div class="question-editor-fields stack">
      <div class="cols">
        ${field("题目 ID", "source_id", {value: question.source_id, max: 60})}
        <label class="field">题型<select name="type"><option value="choice"${selected(!code)}>单选题</option><option value="code"${selected(code)}>代码题</option></select></label>
      </div>
      <label class="field">题干<textarea name="stem" rows="3" maxlength="5000" required>${h(question.stem)}</textarea></label>
      <div class="cols choice-fields"${code ? " hidden" : ""}>
        <label class="field">选项 <small>每行一个</small><textarea name="options" rows="4">${h(question.options.join("\n"))}</textarea></label>
        <label class="field">正确选项序号 <small>从 1 开始</small><input type="number" name="correct_index" min="1" max="12" step="1"
          value="${question.correct_index == null ? "" : question.correct_index + 1}"></label>
      </div>
      <div class="stack code-fields"${code ? "" : " hidden"}>
        ${field("编程语言", "language", {value: language, required: false, max: 40})}
        <label class="field">起始代码 <small>可留空，学生可见</small><textarea name="starter_code" maxlength="8000" spellcheck="false">${h(question.starter_code)}</textarea></label>
        <label class="field">参考答案或评阅说明 <small>可留空，仅教师可见</small><textarea name="reference" maxlength="8000" spellcheck="false">${h(question.answer)}</textarea></label>
      </div>
      <div class="cols">
        ${field("知识点", "concept", {value: question.concept, required: false, max: 150})}
        <label class="field">难度<select name="difficulty">${defaults.map(option =>
          `<option${selected(question.difficulty === option)}>${h(option)}</option>`).join("")}</select></label>
        <label class="field">分值<input type="number" name="points" min="0.01" max="1000" step="any" value="${h(question.points ?? "")}" required></label>
      </div>
      ${question.issue ? `<p class="error">${h(question.issue)}</p>` : ""}
      <div><button type="button" class="btn compact remove-question">移除这道题</button></div>
    </div>
  </details>`;
}

function readQuestion(editor) {
  const get = name => editor.querySelector(`[name="${name}"]`).value;
  return {
    source_id: get("source_id"), type: get("type"), stem: get("stem"),
    options: get("options").split(/\r?\n/).map(item => item.trim()).filter(Boolean),
    correct_index: get("correct_index") ? Number(get("correct_index")) - 1 : null,
    concept: get("concept"), difficulty: get("difficulty"), points: get("points"),
    language: get("language"), starter_code: get("starter_code"), answer: get("reference"),
  };
}

function wireBankEditor() {
  const editor = root.querySelector("#bank-editor");
  let revision = 0;
  function updateCount() {
    const all = [...editor.querySelectorAll(".question-editor")].map(readQuestion);
    const codeCount = all.filter(item => item.type === "code").length;
    root.querySelector("#bank-count").textContent = all.length
      ? `已识别或添加 ${all.length} 题 · 选择题 ${all.length - codeCount} · 代码题 ${codeCount}` : "题目预览";
  }
  function appendQuestion(question, open) {
    editor.insertAdjacentHTML("beforeend", questionEditor(question, ++revision, open));
    const entry = editor.lastElementChild;
    const summary = entry.querySelector(".question-summary");
    for (const name of ["type", "source_id", "stem"]) entry.querySelector(`[name="${name}"]`).addEventListener("change", () => {
      const current = readQuestion(entry);
      const code = current.type === "code";
      entry.querySelector(".code-fields").hidden = !code;
      entry.querySelector(".choice-fields").hidden = code;
      summary.textContent = `${current.source_id} · ${code ? "代码题" : "选择题"} · ${current.stem.slice(0, 45) || "填写题干"}`;
      updateCount();
    });
    entry.querySelector(".remove-question").addEventListener("click", () => { entry.remove(); updateCount(); });
  }
  bindForm("#bank-import", async (_values, form) => {
    const upload = new FormData(form);
    const result = await api(assignmentPath("/preview"), upload);
    if (!editor.isConnected) return;
    editor.replaceChildren();
    result.questions.forEach(item => appendQuestion(item, Boolean(item.issue)));
    updateCount();
    flash(`已识别 ${result.questions.length} 道题，请核对后发布。`);
  });
  root.querySelector("#add-question").addEventListener("click", () => {
    const count = editor.querySelectorAll(".question-editor").length;
    if (count >= 200) { flash("每份作业最多 200 道题。"); return; }
    if (!count) editor.replaceChildren();
    const ids = new Set([...editor.querySelectorAll('[name="source_id"]')].map(field => field.value));
    let number = count + 1;
    while (ids.has(`Q${String(number).padStart(2, "0")}`)) number++;
    appendQuestion({source_id: `Q${String(number).padStart(2, "0")}`, type: "choice", stem: "", options: [],
      concept: "", difficulty: "未标注", points: 1}, true);
    updateCount();
    editor.lastElementChild.querySelector('[name="stem"]').focus();
  });
  bindForm("#assignment-publish", async (values, form) => {
    const questions = [...editor.querySelectorAll(".question-editor")].map(readQuestion);
    if (!questions.length) throw new Error("请先导入题库或添加题目。");
    await api(assignmentPath(), uploadPayload({
      title: values.title, group_id: values.group_id, description: values.description, due: beijingDate(values.due),
      questions,
    }, form));
    if (editor.isConnected) render();
    flash("作业已发布。");
  });
}

async function showNextQuestion(assignment, detail, list) {
  const path = assignmentPath(`/${assignment.id}`);
  const progress = await api(path + "/next", {});
  if (!detail.isConnected) return;
  const answered = progress.ready_to_submit ? assignment.question_count : (progress.question?.position ?? 1) - 1;
  openHomeworkPane(detail, list, assignment.id, progress.submitted_at ? null : answered);
  if (progress.submitted_at) {
    detail.innerHTML = `<section class="panel notice"><h2>作业已提交</h2><p>${h(dateTime(progress.submitted_at))}</p></section>`;
    return;
  }
  if (progress.ready_to_submit) {
    detail.innerHTML = `<section class="panel stack"><h2>${h(assignment.title)}</h2><p>所有题目都已保存。</p>
      <form id="finish-homework" class="stack"><div><button class="btn primary" type="submit">提交整份作业</button></div><p class="error" role="alert"></p></form></section>`;
    bindForm("#finish-homework", async () => {
      const result = await api(path + "/submit", {});
      if (!detail.isConnected) return;
      detail.innerHTML = `<section class="panel notice"><h2>作业已提交</h2><p>${h(dateTime(result.submitted_at))}</p></section>`;
      await loadAssignments(false, list);
    }, detail);
    return;
  }
  const question = progress.question;
  detail.innerHTML = `<section class="panel stack exercise">
    <header class="exercise-header between"><h2 tabindex="-1">${h(assignment.title)}</h2>
      <div class="row">${badge(`${observedScore(question.points)} 分`)}
      ${question.language ? badge(question.language) : ""}${badge(`第 ${question.position} / ${assignment.question_count} 题`, true)}</div></header>
    <div class="exercise-stem pre">${h(question.stem)}</div>
    <form id="answer-item" class="stack">
      ${question.type === "choice" ? `<fieldset class="choice-list"><legend>选择一个答案</legend><div class="choice-options${question.options.every(option => option.length <= 52) ? " short-options" : ""}">${question.options.map((option, index) =>
        `<label><input type="radio" name="option_index" value="${index}" required><span>${h(option)}</span></label>`).join("")}</div></fieldset>` :
        `<label class="field">代码答案<textarea name="response" class="code-input" rows="10" maxlength="16000" spellcheck="false" required>${h(question.starter_code)}</textarea></label>`}
      <div class="exercise-actions row"><button class="btn primary" type="submit">下一题</button>
        <p class="meta">进入下一题后，当前答案会锁定。</p></div><p class="error" role="alert"></p>
    </form></section>`;
  bindForm("#answer-item", async values => {
    const payload = question.type === "choice" ? {option_index: Number(values.option_index)} : {response: values.response};
    await api(path + `/questions/${question.id}/answer`, payload);
    await showNextQuestion(assignment, detail, list);
    if (detail.isConnected) detail.closest(".content").scrollTop = 0;
  }, detail);
  detail.querySelector(".exercise-header h2").focus({preventScroll: true});
}

async function showResults(assignment, detail) {
  const path = assignmentPath(`/${assignment.id}`);
  const results = await api(path + "/results");
  if (!detail.isConnected) return;
  detail.innerHTML = `<section class="panel stack"><div class="between"><h2>${h(assignment.title)} · 作答情况</h2>
    <a class="btn" href="${path}/export">导出答题数据</a></div>
    <div class="row">${badge(`已提交 ${results.students.filter(student => student.submitted_at).length} / ${results.students.length} 人`, true)}</div>
    ${results.students.length ? `<div class="table-wrap bounded-table"><table><thead><tr><th>学生</th><th>进度</th><th>得分</th><th>状态</th><th>详情</th></tr></thead>
      <tbody>${results.students.map(student => `<tr><td>${h(student.name)} <span class="meta">${h(student.research_id)}</span></td>
      <td>${student.answered_count} / ${student.question_count}</td><td>${student.attempt_id ? observedScore(student.score) + " / " + observedScore(student.max_score) : "—"}</td>
      <td>${student.submitted_at ? "已提交" : student.attempt_id ? "进行中" : "未开始"}${student.pending_count ? ` · ${student.pending_count} 题待批改` : ""}</td>
      <td>${student.attempt_id ? `<button class="btn compact inspect-attempt" data-attempt="${student.attempt_id}">查看答卷</button>` : ""}</td></tr>`).join("")}
      </tbody></table></div>` : '<p class="muted">发布范围内还没有学生。</p>'}
    </section><section id="attempt-detail" class="stack" aria-label="学生答卷"></section>`;
  detail.querySelectorAll(".inspect-attempt").forEach(button => button.addEventListener("click", () => safe(async () => {
    const student = results.students.find(item => item.attempt_id === Number(button.dataset.attempt));
    const target = detail.querySelector("#attempt-detail");
    await renderAttempt(assignment, student, detail, target);
    if (target.isConnected) target.scrollIntoView({block: "nearest"});
  })));
}

async function renderAttempt(assignment, student, detail, target) {
  const path = assignmentPath(`/${assignment.id}`);
  const result = await api(path + `/attempts/${student.attempt_id}`);
  if (!target.isConnected) return;
  target.innerHTML = `<section class="panel stack"><h2>${h(student.name)} · ${h(student.research_id)}</h2>
    ${result.answers.map(item => `<details class="question-editor" ${item.grade_state === "pending" ? "open" : ""}>
      <summary>${h(item.source_id)} · ${h(gradeNames[item.grade_state])} · ${item.score == null ? "—" : observedScore(item.score)} / ${observedScore(item.max_score)} 分</summary>
      <div class="question-editor-fields stack">
        <p class="pre">${h(item.stem)}</p>
        <p class="meta">${h(item.concept || "未标注知识点")} · ${h(item.difficulty)}${item.response_time_ms == null ? "" : ` · 用时 ${observedScore(item.response_time_ms / 1000)} 秒`}</p>
        <p class="meta">${h("出题 " + recordTime.format(new Date(item.shown_at)))}
          ${item.answered_at ? h(" · 答题 " + recordTime.format(new Date(item.answered_at))) : ""}</p>
        <div class="stack"><h3>学生答案</h3><div class="answer-block pre ${item.type === "code" ? "code-input" : ""}">${h(item.student_answer ?? "尚未作答")}</div></div>
        ${item.correct_answer ? `<div class="stack"><h3>参考答案</h3><div class="answer-block pre">${h(item.correct_answer)}</div></div>` : ""}
        ${item.type === "code" && item.answered_at && result.attempt.submitted_at ? `<form class="grade-form inline-form" data-response="${item.response_id}">
          <label class="field">评阅结果<select name="grade_state"><option value="correct"${selected(item.grade_state === "correct")}>正确</option>
            <option value="incorrect"${selected(item.grade_state === "incorrect")}>错误</option><option value="partial"${selected(item.grade_state === "partial")}>部分得分</option></select></label>
          <label class="field">部分得分<input name="score" type="number" step="any" min="0" max="${item.max_score}" value="${item.grade_state === "partial" ? item.score : ""}"></label>
          <button type="submit" class="btn primary">保存批改</button></form>` : ""}
      </div></details>`).join("") || '<p class="muted">还没有显示题目。</p>'}</section>`;
  target.querySelectorAll(".grade-form").forEach(form => bindForm(`.grade-form[data-response="${form.dataset.response}"]`, async values => {
    await api(path + `/responses/${form.dataset.response}/grade`, values);
    if (!target.isConnected) return;
    await showResults(assignment, detail);
    await renderAttempt(assignment, student, detail, detail.querySelector("#attempt-detail"));
    flash("批改结果已保存。");
  }, target));
}
