"use strict";

const roles = { client: "Клиент", support: "Сотрудник", admin: "Администратор" };
const priorities = { low: "Низкий", medium: "Средний", high: "Высокий" };
const statuses = {
    auto: "Классифицировано автоматически",
    needs_review: "Требует проверки",
    reviewed: "Проверено сотрудником",
};
const impacts = {
    none: "Работа не нарушена",
    partial: "Часть функций недоступна",
    blocked: "Основная работа невозможна",
};
const routing = {
    automatic: "Автоматическое распределение",
    low_confidence: "Низкая уверенность",
    inactive_category: "Категория неактивна",
    unknown_category: "Код категории отсутствует в справочнике",
    model_error: "Модель не выдала прогноз",
};
const actions = {
    registered: "Регистрация",
    confirmed: "Подтверждение категории",
    corrected: "Исправление категории",
    priority_changed: "Изменение приоритета",
};

const byId = id => document.getElementById(id);
const filters = byId("filter-form");
const review = byId("review-form");
const priorityForm = byId("priority-form");
const date = value => new Date(value).toLocaleString("ru-RU", { dateStyle: "short", timeStyle: "short" });
const percent = new Intl.NumberFormat("ru-RU", { style: "percent", maximumFractionDigits: 2 });
let session, openedTicket;
let categories = [];
let working = false;

function notice(message = "", error = false) {
    const box = byId("notice");
    box.textContent = message;
    box.hidden = !message;
    box.classList.toggle("error", error);
    if (error) box.scrollIntoView({ block: "nearest" });
}

async function api(path, method = "GET", body) {
    const headers = {};
    if (body) headers["Content-Type"] = "application/json";
    if (session && method !== "GET") headers["X-CSRF-Token"] = session.csrf_token;
    const response = await fetch("/api/" + path, { method, headers, body: JSON.stringify(body), cache: "no-store" });
    if (response.status === 204 || (response.status === 401 && path === "auth/me")) return;
    if (response.ok) return response.json();
    const { detail } = await response.json().catch(() => ({}));

    // Если сеанс закончился или изменились права, заново открываем кабинет.
    if (session && response.status === 401) location.reload();
    if (session && response.status === 403 && path !== "auth/me") {
        const current = await api("auth/me").catch(() => null);
        if (current && current.user.role !== session.user.role) location.reload();
    }
    const fallback = response.status === 422 ? "Проверьте заполнение полей формы." : "Не удалось выполнить запрос.";
    throw new Error(typeof detail === "string" ? detail : fallback);
}

async function run(button, action) {
    if (working) return;
    working = true;
    button.disabled = true;
    notice();
    try {
        await action();
    } catch (error) {
        notice(error instanceof TypeError ? "Нет связи с сервером." : error.message, true);
    } finally {
        button.disabled = false;
        working = false;
    }
}

function onSubmit(form, action) {
    form.onsubmit = event => {
        event.preventDefault();
        const body = {};
        for (const field of form.elements) {
            if (!field.name) continue;
            if (field.type === "checkbox") body[field.name] = field.checked;
            else if (field.type === "number" || field.name.endsWith("_id")) body[field.name] = Number(field.value);
            else body[field.name] = field.value;
        }
        run(form.querySelector("button"), () => action(body, form));
    };
}

function node(tag, text = "") {
    const element = document.createElement(tag);
    element.textContent = text;
    return element;
}

function button(text, action) {
    const element = node("button", text);
    element.className = "secondary";
    element.onclick = () => run(element, action);
    return element;
}

function table(id, headings, rows, empty = "Записей пока нет.") {
    const container = byId(id);
    if (!rows.length) {
        container.textContent = empty;
        return;
    }
    const grid = node("table");
    const header = grid.createTHead().insertRow();
    for (const title of headings) header.append(node("th", title));
    const body = grid.createTBody();
    for (const row of rows) {
        const line = body.insertRow();
        for (const value of row) line.insertCell().append(value);
    }
    container.replaceChildren(grid);
}

function details(rows) {
    const list = node("dl");
    for (const [label, value] of rows) list.append(node("dt", label), node("dd", value));
    return list;
}

function choices(select, entries, placeholder, selected = select.value) {
    select.replaceChildren();
    if (placeholder) select.add(new Option(placeholder, ""));
    for (const [value, label] of entries) select.add(new Option(label, value));
    if (selected) select.value = selected;
    if (select.selectedIndex < 0) select.selectedIndex = 0;
}

async function showCabinet(data) {
    if (!data) return;
    session = data;
    const { role, display_name } = data.user;
    byId("login").hidden = true;
    byId("session-name").textContent = `${display_name} · ${roles[role]}`;
    byId("session").hidden = false;
    if (role === "client") byId("ticket-list-title").textContent = "Мои обращения";
    try {
        if (role === "admin") await loadAdmin();
        else await loadTickets();
    } finally {
        byId(role).hidden = false;
    }
}

async function loadOptions() {
    const data = await api("tickets/options");
    categories = data.categories;
    choices(filters.elements.category_id, categories.map(c => [c.id, c.name]), "Все");
    choices(filters.elements.queue_id, data.queues.map(q => [q.id, q.name]), "Все");
}

async function loadTickets() {
    if (session.user.role === "support") await loadOptions();
    const query = new URLSearchParams();
    for (const [key, value] of new FormData(filters)) {
        if (value) query.set(key, value);
    }
    const tickets = await api("tickets?" + query);
    byId("ticket-list").hidden = false;
    table("ticket-rows", ["Номер", "Дата", "Категория", "Приоритет", "Очередь", "Статус"],
        tickets.map(ticket => [
            button("№" + ticket.id, async () => {
                if (session.user.role === "support") await loadOptions();
                renderTicket(await api("tickets/" + ticket.id));
                byId("ticket-title").focus();
            }),
            date(ticket.created_at), ticket.category?.name ?? "—",
            priorities[ticket.priority], ticket.queue.name, statuses[ticket.status],
        ]), "Обращений нет.");
}

function stateText(state) {
    if (!state) return "—";
    return [state.category_name ?? "Без категории", priorities[state.priority],
        state.queue_name, statuses[state.status]].join(" · ");
}

function renderTicket(ticket) {
    openedTicket = ticket;
    byId("ticket-title").textContent = "Обращение №" + ticket.id;
    byId("ticket-text").textContent = ticket.text;
    byId("ticket-info").replaceChildren(details([
        ["Дата", date(ticket.created_at)], ["Влияние", impacts[ticket.impact]],
        ["Категория", ticket.category?.name ?? "Ожидает проверки"],
        ["Приоритет", priorities[ticket.priority]], ["Очередь", ticket.queue.name],
        ["Статус", statuses[ticket.status]],
    ]));
    byId("ticket-card").hidden = false;
    if (session.user.role !== "support") return;

    byId("staff-detail").hidden = false;
    const prediction = ticket.prediction;
    byId("prediction").replaceChildren(prediction ? details([
        ["Категория", prediction.predicted_name ?? prediction.predicted_code ?? "—"],
        ["Уверенность", prediction.confidence === null ? "—" : percent.format(prediction.confidence)],
        ["Порог", percent.format(prediction.threshold_used)],
        ["Распределение", routing[prediction.routing_reason]],
    ]) : "Прогноз отсутствует.");

    review.reset();
    priorityForm.reset();
    const active = categories.filter(c => c.is_active);
    choices(review.elements.category_id, active.map(c => [c.id, c.name]), "Выберите категорию",
        ticket.category?.id ?? prediction?.predicted_category_id ?? "");
    priorityForm.elements.priority.value = ticket.priority;
    table("ticket-history", ["Дата", "Автор", "Действие", "Причина", "Было", "Стало"],
        ticket.history.map(event => [
            date(event.created_at), event.actor?.display_name ?? "Система", actions[event.action],
            event.reason ?? "—", stateText(event.before_state), stateText(event.after_state),
        ]));
}

function editRecord(id, record, title) {
    const form = byId(id);
    form.dataset.id = record.id;
    form.querySelector("h3").textContent = title;
    for (const field of form.elements) {
        if (field.type === "checkbox") field.checked = record[field.name];
        else if (field.name) field.value = record[field.name];
    }
    form.hidden = false;
    form.elements[0].focus();
}

async function loadAdmin() {
    const data = await api("admin");
    byId("threshold-form").elements.confidence_threshold.value = data.confidence_threshold;
    const queues = new Map(data.queues.map(q => [q.id, q.name]));
    choices(byId("new-category").elements.queue_id, queues);
    choices(byId("edit-category").elements.queue_id, queues);
    byId("edit-category").hidden = true;
    byId("edit-user").hidden = true;
    table("category-rows", ["Код", "Название", "Очередь", "Активна", "Действие"],
        data.categories.map(c => [
            c.code, c.name, queues.get(c.queue_id) ?? "—", c.is_active ? "Да" : "Нет",
            button("Изменить", () => editRecord("edit-category", c, "Категория " + c.code)),
        ]));
    table("user-rows", ["Логин", "Имя", "Роль", "Состояние", "Действие"],
        data.users.map(user => [
            user.login, user.display_name, roles[user.role], user.is_blocked ? "Заблокирована" : "Активна",
            user.id === session.user.id ? "Текущая запись" :
                button("Изменить", () => editRecord("edit-user", user, "Учётная запись " + user.login)),
        ]));
    table("by-category", ["Категория", "Количество"], data.by_category.map(row => [row.label, row.count]));
    table("by-status", ["Статус", "Количество"], data.by_status.map(row => [statuses[row.label], row.count]));
    table("event-rows", ["Дата", "Автор", "Тип", "Событие"], data.events.map(event => [
        date(event.created_at), event.actor?.display_name ?? "Система",
        event.kind === "error" ? "Ошибка" : "Действие", event.message,
    ]));
}

onSubmit(byId("login-form"), async (body, form) => {
    const data = await api("auth/login", "POST", body);
    form.reset();
    await showCabinet(data);
});
byId("logout").onclick = event => run(event.target, async () => {
    await api("auth/logout", "POST");
    location.reload();
});

onSubmit(byId("ticket-form"), async (body, form) => {
    const length = Array.from(body.text.trim()).length;
    if (length < 10 || length > 5000) throw new Error(byId("ticket-hint").textContent);
    const ticket = await api("tickets", "POST", body);
    form.reset();
    renderTicket(ticket);
    notice(`Обращение №${ticket.id} зарегистрировано.`);
    await loadTickets();
});
byId("close-ticket").onclick = () => { byId("ticket-card").hidden = true; };
filters.onsubmit = event => {
    event.preventDefault();
    const button = event.submitter || filters.querySelector("button");
    if (button.id === "reset-filters") filters.reset();
    run(button, loadTickets);
};

for (const form of [review, priorityForm]) {
    onSubmit(form, async body => {
        body.version = openedTicket.version;
        const path = `tickets/${openedTicket.id}/${form.dataset.action}`;
        renderTicket(await api(path, "POST", body));
        notice(form === review ? "Категория сохранена." : "Приоритет сохранён.");
        await loadTickets();
    });
}

for (const form of byId("admin").querySelectorAll("form")) {
    onSubmit(form, async body => {
        const { resource, id } = form.dataset;
        const path = "admin/" + resource;
        const method = id || resource === "settings" ? "PATCH" : "POST";
        await api(id ? path + "/" + id : path, method, body);
        if (method === "POST") form.reset();
        await loadAdmin();
        notice("Изменения сохранены.");
    });
}

choices(byId("ticket-form").elements.impact, Object.entries(impacts));
choices(filters.elements.priority, Object.entries(priorities), "Все");
choices(filters.elements.status, Object.entries(statuses), "Все");
choices(priorityForm.elements.priority, Object.entries(priorities));
choices(byId("new-user").elements.role, Object.entries(roles));
choices(byId("edit-user").elements.role, Object.entries(roles));
run(byId("login-form").querySelector("button"), async () => showCabinet(await api("auth/me")));
