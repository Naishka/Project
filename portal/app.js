"use strict";

const byId = (id) => document.getElementById(id);
const content = byId("content");
const state = { profile: {}, page: "schedule", day: "", epoch: 0, pending: 0, journal: null, draft: null };
const moneyFormat = new Intl.NumberFormat("ru-RU", { style: "currency", currency: "RUB" });
const longDate = new Intl.DateTimeFormat("ru-RU", { weekday: "long", day: "numeric", month: "long", year: "numeric" });
const shortDate = new Intl.DateTimeFormat("ru-RU", { day: "2-digit", month: "2-digit", year: "numeric" });
const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (char) => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[char]));
const money = (value) => esc(moneyFormat.format(value));
const date = (value) => value ? esc(shortDate.format(new Date(value + "T12:00:00"))) : "—";
const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const admin = () => state.profile.role === "admin";
const badge = (text, color="") => '<span class="badge dot ' + color + '">' + esc(text) + '</span>';
const empty = (text) => '<div class="empty">' + esc(text) + '</div>';

async function http(path, body) {
  const options = body === undefined ? {} : {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body)
  };
  const response = await fetch(path, options);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "Не удалось выполнить операцию.");
  return data;
}

async function job(action, args = {}) {
  state.pending += 1;
  updateConnection();
  try {
    let request = await http("/api/jobs", { action, args });
    const expires = Date.now() + 150000;
    while (request.state !== "done" && Date.now() < expires) {
      await wait(350);
      request = await http("/api/jobs/" + encodeURIComponent(request.id));
    }
    if (request.state !== "done") throw new Error("1С еще обрабатывает запрос. Обновите экран, чтобы сверить результат.");
    if (!request.outcome.ok) throw new Error(request.outcome.error);
    return request.outcome.data;
  } finally {
    state.pending -= 1;
    updateConnection();
  }
}

function updateConnection() {
  const status = byId("connection");
  status.className = "connection " + (state.profile.connected ? "online" : state.pending ? "" : "offline");
  status.innerHTML = "<i aria-hidden=\"true\"></i>" +
    (state.profile.connected ? "1С на связи" : state.pending ? "Ожидаем ответ 1С" : "1С не на связи");
}

function updateProfile(profile) {
  state.profile = profile;
  updateConnection();
  byId("profile").value = profile.role || "admin";
  byId("profile-name").textContent = profile.role === "teacher" ? profile.teacher || "" : "Демонстрационная база";
  document.querySelectorAll("[data-admin]").forEach((item) => { item.hidden = !admin(); });
}

function page(name, section = name) {
  state.page = name;
  byId("context").textContent = {
    schedule: "Занятия и группы", journal: "Журнал занятия",
    students: "Справочник учеников", student: "Карточка ученика",
    refunds: "Оплата услуг", refund: "Пересчёт средств"
  }[name];
  document.querySelectorAll("[data-nav]").forEach((item) => {
    if (item.dataset.nav === section) item.setAttribute("aria-current", "page");
    else item.removeAttribute("aria-current");
  });
}

async function view(name, section, label, load, render) {
  const epoch = ++state.epoch;
  page(name, section);
  content.innerHTML = '<div class="notice loading" role="status">' + esc(label) + '</div>';
  try {
    const data = await load();
    if (epoch === state.epoch) content.innerHTML = render(data);
  } catch (error) {
    if (epoch === state.epoch) {
      content.innerHTML = '<div class="notice error" role="alert">' + esc(error.message) +
        '</div><div class="actions"><button class="button secondary" type="button" data-action="schedule">К расписанию</button></div>';
    }
  }
}

async function showSchedule(day) {
  if (!state.profile.lesson_day) updateProfile(await http("/api/session"));
  state.day = day || state.day || state.profile.lesson_day || "";
  const requested = state.day;
  await view("schedule", "schedule", "Получаем расписание из 1С…",
    () => {
      if (!requested) throw new Error("Запустите учебную базу 1С в режиме веб-кабинета и обновите расписание.");
      return job("schedule", { day: requested });
    }, renderSchedule);
}

function renderSchedule({day, lessons}) {
  const metrics = [
    ["Занятия в расписании", lessons.length],
    ["Проведённые журналы", lessons.filter((lesson) => lesson.posted).length],
    ["Отмены", lessons.filter((lesson) => lesson.cancelled).length]
  ];
  const rows = lessons.map((lesson) => {
    let status = badge("По расписанию");
    if (lesson.cancelled) status = badge("Отменено", "red");
    else if (lesson.posted) status = badge("Журнал проведён", "green");
    else if (lesson.available) status = badge("Ждёт отметок", "amber");
    const action = lesson.cancelled || !lesson.available ? '<span class="muted">—</span>' :
      '<button class="button compact secondary" type="button" data-action="journal" data-schedule="' + esc(lesson.schedule) +
        '" data-lesson="' + esc(lesson.lesson) + '">' + (lesson.posted ? "Открыть журнал" : "Отметить") + '</button>';
    return '<tr><td class="time">' + esc(lesson.time) + '</td><td><strong>' + esc(lesson.subject) +
      '</strong><span class="muted">' + esc(lesson.group) + '</span></td><td>' + esc(lesson.room) +
      '</td><td>' + esc(lesson.teacher) + '</td><td><div class="status-cell">' + status +
      (lesson.substitute ? badge("Замена", "blue") : "") + '</div>' +
      (lesson.cancelled ? '<span class="muted">' + esc(lesson.cause) + '</span>' : "") +
      '</td><td>' + action + '</td></tr>';
  }).join("");
  return '<header class="page-head"><div><h1>Расписание</h1><p>' + esc(longDate.format(new Date(day + "T12:00:00"))) +
    '</p></div><div class="date-tools">' +
    '<button type="button" class="button secondary" data-action="previous-day" aria-label="Предыдущий день">‹</button>' +
    '<input type="date" id="schedule-date" aria-label="Дата расписания" value="' + esc(day) + '">' +
    '<button type="button" class="button secondary" data-action="next-day" aria-label="Следующий день">›</button>' +
    '<button type="button" class="button secondary" data-action="refresh">Обновить</button></div></header>' +
    '<div class="stats">' + metrics.map(([label, count]) => '<div class="metric"><strong>' + count +
      '</strong><span>' + esc(label) + '</span></div>').join("") + '</div>' +
    '<section class="panel"><div class="panel-head"><h2>Занятия</h2></div>' +
    (rows ? '<div class="table-scroll"><table><thead><tr><th>Время</th><th>Предмет и группа</th><th>Кабинет</th>' +
      '<th>Преподаватель</th><th>Состояние</th><th>Действие</th></tr></thead><tbody>' + rows +
      '</tbody></table></div>' : empty("На эту дату занятий в 1С нет.")) + '</section>';
}

async function showJournal(schedule, lesson) {
  await view("journal", "schedule", "Открываем журнал занятия…", () => job("journal", {schedule, lesson}), renderJournal);
}

function option(value, label, selected) {
  return '<option value="' + esc(value) + '"' + (value === selected ? " selected" : "") + '>' + esc(label) + '</option>';
}

function renderJournal(journal, message = "") {
  state.journal = journal;
  const {lesson, rows, reasons, posted, number} = journal;
  const lines = rows.map((row) => {
    const person = admin()
      ? '<button type="button" class="link-button" data-action="student" data-id="' + esc(row.id) + '">' + esc(row.name) + '</button>'
      : esc(row.name);
    const reason = '<select class="select-reason" data-field="reason" aria-label="Причина для ' + esc(row.name) + '"' +
      (row.status !== "absent" || (!admin() && row.confirmed) ? " disabled" : "") + '>' +
      option("", "Выбрать причину", row.reason) + reasons.map((item) => option(item.id, item.name, row.reason)).join("") + '</select>';
    const confirmed = admin()
      ? '<input type="checkbox" data-field="confirmed" aria-label="Подтверждение для ' + esc(row.name) + '"' +
        (row.confirmed ? " checked" : "") + (row.status !== "absent" || !row.reason ? " disabled" : "") + '>'
      : (row.confirmed ? badge("Подтверждён", "green") : '<span class="muted">—</span>');
    const paid = '<select class="select-pass" data-field="purchase" aria-label="Разовая оплата для ' + esc(row.name) + '">' +
      option("", "Без разовой покупки", row.purchase) + (row.passes || []).map((pass) =>
        option(pass.id, "№ " + pass.number + " · остаток " + pass.remaining, row.purchase)).join("") + '</select>';
    return '<tr data-student="' + esc(row.id) + '" data-confirmed="' + row.confirmed +
      '" data-purchase="' + esc(row.purchase) + '"><td><strong>' + person + '</strong></td><td><select class="select-status" data-field="status" required aria-label="Отметка для ' +
      esc(row.name) + '"' + (!admin() && row.confirmed ? " disabled" : "") + '>' +
      option("", "Без отметки", row.status) + option("present", "Присутствовал", row.status) +
      option("absent", "Отсутствовал", row.status) + '</select></td><td>' + reason + '</td><td>' +
      confirmed + '</td>' + (admin() ? '<td>' + paid + '</td>' : '') + '</tr>';
  }).join("");
  return '<button class="back" data-action="schedule" type="button">‹ К расписанию</button>' +
    '<header class="page-head"><div><h1>' + esc(lesson.subject) + '</h1><p>' + esc(lesson.group) + ' · ' +
      date(lesson.day) + ', ' + esc(lesson.time) + ' · кабинет ' + esc(lesson.room) + '</p></div>' +
    (posted ? badge("Документ 1С № " + number, "green") : badge("Черновик")) + '</header>' +
    '<div id="feedback" class="feedback" aria-live="polite">' +
    (message ? '<div class="notice success">' + esc(message) + '</div>' : '') + '</div>' +
    '<form id="journal-form"><section class="panel"><div class="panel-head"><h2>Отметки учеников</h2>' +
    (rows.length ? '<button type="button" class="button secondary" data-action="all-present">Отметить присутствие</button>' : '') +
    '</div>' + (lines ? '<div class="table-scroll"><table><thead><tr><th>Ученик</th><th>Отметка</th><th>Причина пропуска</th>' +
      '<th>Подтверждение</th>' + (admin() ? '<th>Разовая оплата</th>' : '') +
      '</tr></thead><tbody>' + lines + '</tbody></table></div>' : empty("В составе группы на дату занятия нет учеников.")) +
    '</section><div class="actions"><button type="submit" class="button primary"' +
    (!rows.length || !lesson.available ? ' disabled' : '') + '>Провести журнал в 1С</button></div></form>';
}

function syncRow(row) {
  const absent = row.querySelector('[data-field=status]').value === "absent";
  const reason = row.querySelector('[data-field=reason]');
  const check = row.querySelector('[data-field=confirmed]');
  if (!absent) reason.value = "";
  reason.disabled = !absent || (!admin() && row.dataset.confirmed === "true");
  if (check) {
    check.disabled = !absent || !reason.value;
    if (check.disabled) check.checked = false;
  }
}

async function submitJournal(form) {
  const button = form.querySelector('button[type="submit"]');
  const feedback = byId("feedback");
  const journal = state.journal;
  const epoch = state.epoch;
  const rows = Array.from(form.querySelectorAll("[data-student]"), (row) => ({
    id: row.dataset.student,
    status: row.querySelector('[data-field=status]').value,
    reason: row.querySelector('[data-field=reason]').value,
    confirmed: row.querySelector('[data-field=confirmed]')?.checked ?? row.dataset.confirmed === "true",
    purchase: row.querySelector('[data-field=purchase]')?.value ?? row.dataset.purchase
  }));
  button.disabled = true;
  feedback.innerHTML = '<div class="notice loading">Отправлено в 1С. Ожидаем проведения…</div>';
  try {
    const saved = await job("save_journal", {
      schedule: journal.lesson.schedule, lesson: journal.lesson.lesson, revision: journal.revision, rows
    });
    if (epoch === state.epoch) content.innerHTML = renderJournal(saved, "Журнал проведён в 1С под номером " + saved.number + ".");
  } catch (error) {
    if (epoch === state.epoch) {
      feedback.innerHTML = '<div role="alert" class="notice error">' + esc(error.message) + '</div>';
      button.disabled = false;
    }
  }
}

async function showStudents(search = "") {
  await view("students", "students", "Читаем справочник учеников…", () => job("students", { search }),
    (students) => '<header class="page-head"><div><h1>Ученики</h1></div><form id="student-search" class="actions">' +
      '<input class="search" aria-label="Поиск по имени ученика" name="search" placeholder="Имя ученика" value="' + esc(search) +
      '"><button class="button secondary" type="submit">Найти</button></form></header>' +
      '<section class="panel">' + (students.length ? '<div class="table-scroll"><table><thead><tr><th>Имя ученика</th>' +
      '<th>Карточка</th></tr></thead><tbody>' + students.map((student) => '<tr><td><strong>' + esc(student.name) +
        '</strong></td><td><button class="button secondary compact" type="button" data-action="student" data-id="' +
        esc(student.id) + '">Открыть</button></td></tr>').join("") + '</tbody></table></div>' : empty("Ученики не найдены.")) + '</section>');
}

function panel(title, headers, rows, emptyText) {
  return '<section class="panel"><div class="panel-head"><h2>' + esc(title) + '</h2></div>' +
    (rows.length ? '<div class="table-scroll"><table><thead><tr>' + headers.map((head) => '<th>' + esc(head) + '</th>').join("") +
      '</tr></thead><tbody>' + rows.join("") + '</tbody></table></div>' : empty(emptyText)) + '</section>';
}

function draftButton(purchase, type) {
  if (purchase.closed) return badge("Пересчитан", "green");
  if (type === "pass" && purchase.remaining === 0) return '<span class="muted">—</span>';
  return '<button type="button" class="button secondary compact" data-action="draft" data-type="' + type +
    '" data-id="' + esc(purchase.id) + '" data-number="' + esc(purchase.number) + '" data-end="' + esc(purchase.to || "") +
    '">К перерасчёту</button>';
}

async function showStudent(id) {
  await view("student", "students", "Открываем карточку ученика…", () => job("student", {id}), (student) => {
    const profiles = student.groups.map((group) => '<tr><td>' + esc(group.name) + '</td><td>' +
      date(group.from) + '</td><td>' + date(group.to) + '</td></tr>');
    const plans = student.subscriptions.map((plan) => '<tr><td><strong>' + esc(plan.group) + '</strong><span class="muted">№ ' +
      esc(plan.number) + '</span></td><td class="nowrap">' + date(plan.from) + ' – ' + date(plan.to) +
      '</td><td>' + money(plan.amount) + '</td><td>' + draftButton(plan, "subscription") + '</td></tr>');
    const passes = student.passes.map((pass) => '<tr><td><strong>' + esc(pass.group) + '</strong><span class="muted">№ ' +
      esc(pass.number) + '</span></td><td>' + esc(pass.remaining) + ' из ' + esc(pass.quantity) + '</td><td>' +
      money(pass.amount) + '</td><td>' + draftButton(pass, "pass") + '</td></tr>');
    const absences = student.absences.map((absence) => '<tr><td>' + date(absence.day) + '</td><td>' + esc(absence.group) +
      '</td><td>' + esc(absence.reason || "Причина не указана") + '</td><td>' +
      (absence.eligible ? badge("Уважительный", "green") : absence.confirmed ? badge("Подтверждён", "blue") : badge("Без подтверждения")) +
      '</td><td><button class="button secondary compact" type="button" data-action="journal" data-schedule="' +
      esc(absence.schedule) + '" data-lesson="' + esc(absence.lesson) + '">Открыть журнал</button></td></tr>');
    return '<button type="button" class="back" data-action="students">‹ К списку учеников</button>' +
      '<header class="page-head"><div><h1>' + esc(student.name) + '</h1></div></header>' +
      panel("Группы", ["Группа", "Дата вступления", "Дата выбытия"], profiles, "В 1С нет записей о группах.") +
      panel("Абонементы", ["Группа и документ", "Срок", "Цена покупки", "Действие"], plans, "Абонементов пока нет.") +
      panel("Разовые занятия", ["Группа и документ", "Остаток", "Сумма покупки", "Действие"], passes, "Разовых покупок пока нет.") +
      panel("Пропуски", ["Дата", "Группа", "Причина", "Состояние", "Действие"], absences, "Проведённых отметок о пропусках нет.");
  });
}

async function showRefunds() {
  await view("refunds", "refunds", "Читаем документы перерасчёта из 1С…", () => job("refunds"), (refunds) =>
    '<header class="page-head"><div><h1>Перерасчёты</h1></div></header>' +
    panel("Документы 1С", ["Документ", "Дата", "Ученик", "Сумма", "Состояние", "Действие"], refunds.map((item) =>
      '<tr><td><strong>' + esc(item.number) + '</strong></td><td>' + date(item.day) + '</td><td>' + esc(item.student) +
      '</td><td class="nowrap">' + money(item.amount) + '</td><td>' +
      (item.posted ? badge("Проведён", "green") : badge("Черновик", "amber")) +
      '</td><td><button type="button" class="button compact secondary" data-action="refund" data-id="' + esc(item.id) +
      '">Открыть</button></td></tr>'), "Документов перерасчёта пока нет."));
}

async function showRefund(id) {
  await view("refund", "refunds", "Открываем перерасчёт…", () => job("refund", {id}), (refund) =>
    '<button type="button" class="back" data-action="refunds">‹ К перерасчётам</button>' +
    '<header class="page-head"><div><h1>Перерасчёт № ' + esc(refund.number) + '</h1><p>' + esc(refund.student) +
      ' · ' + date(refund.day) + '</p></div><div class="amount-summary"><span>' +
      (refund.posted ? "Возврат по документу" : "Предварительная сумма") + '</span><strong>' + money(refund.amount) +
      '</strong></div></header><div class="feedback">' + (refund.posted ? badge("Проведён в 1С", "green") :
      '<div class="notice">Черновик создан в 1С. Проверить и провести его можно в разделе «Оплата услуг».</div>') + '</div>' +
    panel("Детализация", ["Основание", "Дата", "Сумма"], refund.lines.map((line) => '<tr><td>' + esc(line.reason) +
      '</td><td>' + date(line.day) + '</td><td class="nowrap">' + money(line.amount) + '</td></tr>'), "Оснований для возврата нет.") +
    (refund.posted ? '<section class="panel"><div class="panel-head"><h2>Пояснение к сумме</h2>' +
      '<button type="button" class="button primary" data-action="explain" data-id="' + esc(refund.id) +
      '">Объяснить сумму</button></div><div id="explanation" class="panel-body explanation muted" aria-live="polite">Пояснение строится по правилам проведённого документа 1С.</div></section>' : ""));
}

async function explain(button) {
  const epoch = state.epoch;
  const target = byId("explanation");
  button.disabled = true;
  target.textContent = "1С готовит пояснение. Первый ответ локальной модели может занять больше времени.";
  try {
    const result = await job("explain", {id: button.dataset.id});
    if (epoch === state.epoch) target.textContent = result.text;
  } catch (error) {
    if (epoch === state.epoch) target.textContent = error.message;
  } finally {
    button.disabled = false;
  }
}

function openDraft(button) {
  state.draft = {type: button.dataset.type, purchase: button.dataset.id};
  byId("draft-purchase").textContent = "Покупка № " + button.dataset.number;
  byId("close-field").hidden = state.draft.type === "pass";
  byId("close-date").value = button.dataset.end >= state.profile.today ? state.profile.today : "";
  byId("draft-error").hidden = true;
  byId("draft-dialog").showModal();
}

async function submitDraft(form) {
  const button = form.querySelector('button[type="submit"]');
  button.disabled = true;
  byId("draft-error").hidden = true;
  try {
    const result = await job("draft_refund", {
      ...state.draft,
      close_date: state.draft.type === "subscription" ? byId("close-date").value : ""
    });
    byId("draft-dialog").close();
    await showRefund(result.id);
  } catch (error) {
    byId("draft-error").textContent = error.message;
    byId("draft-error").hidden = false;
  } finally {
    button.disabled = false;
  }
}

function offsetDay(days) {
  const value = new Date(state.day + "T12:00:00Z");
  value.setUTCDate(value.getUTCDate() + days);
  return value.toISOString().slice(0, 10);
}

function report(error) {
  const element = document.createElement("div");
  element.className = "notice error";
  element.role = "alert";
  element.textContent = error.message;
  content.prepend(element);
}

document.addEventListener("click", async (event) => {
  const control = event.target.closest("[data-action]");
  if (!control) return;
  event.preventDefault();
  try {
    const {action, id, schedule, lesson} = control.dataset;
    if (action === "schedule" || action === "refresh") await showSchedule();
    else if (action === "previous-day") await showSchedule(offsetDay(-1));
    else if (action === "next-day") await showSchedule(offsetDay(1));
    else if (action === "journal") await showJournal(schedule, lesson);
    else if (action === "student") await showStudent(id);
    else if (action === "students") await showStudents();
    else if (action === "refunds") await showRefunds();
    else if (action === "refund") await showRefund(id);
    else if (action === "explain") await explain(control);
    else if (action === "draft") openDraft(control);
    else if (action === "close-draft") byId("draft-dialog").close();
    else if (action === "all-present") {
      for (const row of document.querySelectorAll("#journal-form [data-student]")) {
        const status = row.querySelector('[data-field=status]');
        if (!status.value) status.value = "present";
        syncRow(row);
      }
    }
  } catch (error) { report(error); }
});

document.addEventListener("change", async (event) => {
  const input = event.target;
  try {
    if (input.id === "profile") {
      updateProfile(await http("/api/login", {role:input.value}));
      await showSchedule();
    } else if (input.id === "schedule-date" && input.value) {
      await showSchedule(input.value);
    } else if (input.dataset.field === "status" || input.dataset.field === "reason") {
      syncRow(input.closest("[data-student]"));
    }
  } catch (error) { report(error); }
});

document.addEventListener("submit", (event) => {
  event.preventDefault();
  const form = event.target;
  if (form.id === "journal-form") submitJournal(form).catch(report);
  else if (form.id === "student-search") showStudents(form.elements.search.value).catch(report);
  else if (form.id === "draft-form") submitDraft(form).catch(report);
});

async function start() {
  const profile = await http("/api/session");
  updateProfile(profile.role ? profile : await http("/api/login", {role: "admin"}));
  await showSchedule();
  setInterval(async () => {
    try { updateProfile(await http("/api/session")); }
    catch { state.profile.connected = false; updateConnection(); }
  }, 3000);
}

start().catch(report);
