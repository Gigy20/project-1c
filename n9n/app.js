"use strict";
const $ = (id) => document.getElementById(id);
const form = $("company"),
  field = (name) => form.elements.namedItem(name);
const rub = (n) => n.toLocaleString("ru-RU", { maximumFractionDigits: 2 }) + " ₽";
const when = (t) => (t ? new Date(t * 1000).toLocaleString("ru-RU") : "нет данных");
const day = (d) => d.split("-").reverse().join(".");
const make = (tag, value, parent, cls = "") => {
  const el = document.createElement(tag);
  el.className = cls;
  el.textContent = value;
  parent.append(el);
  return el;
};
let key = "",
  data,
  selected,
  revision,
  timer;
function tell(text) {
  const n = $("notice");
  (document.querySelector("dialog[open]") || document.body).append(n);
  n.textContent = text;
  n.hidden = false;
  clearTimeout(timer);
  timer = setTimeout(() => (n.hidden = true), 5500);
}
async function request(path, body, download = false) {
  const headers = { Authorization: "Bearer " + key };
  const options = { headers, redirect: "error" };
  if (body) {
    options.method = "POST";
    headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  const res = await fetch("/api/" + path, options);
  if (!res.ok)
    throw Error((await res.json().catch(() => ({}))).detail || "Ошибка сервера " + res.status);
  return download ? res.blob() : res.json();
}
function run(fn) {
  return async (e) => {
    e.preventDefault();
    const button = e.submitter || e.currentTarget;
    button.disabled = true;
    try {
      await fn();
    } catch (err) {
      tell(err.message);
    } finally {
      button.disabled = false;
    }
  };
}
$("login").onsubmit = run(async () => {
  key = $("token").value.trim();
  $("token").value = "";
  await reload();
  $("login").hidden = true;
  $("home").hidden = $("logout").hidden = false;
});
$("logout").onclick = () => location.reload();
$("refresh").onclick = run(reload);
async function reload() {
  data = await request("overview");
  $("stats").replaceChildren();
  for (const [name, value] of [
    ["Активные тарифы / мес.", rub(data.monthly)],
    ["Просрочки", data.overdue],
    ["С предупреждениями", data.faults],
    ["ИИ за месяц, оценка", rub(data.ai)],
  ]) {
    const box = make("div", "", $("stats"));
    make("span", name, box);
    make("b", value, box);
  }
  render();
  for (const id of ["events", "payments"]) {
    const box = $(id);
    box.replaceChildren();
    if (!data[id].length) make("p", "Записей пока нет", box);
    for (const entry of data[id]) {
      make(
        "p",
        id === "events"
          ? when(entry.created) + " · " + entry.message
          : entry.code + " · " + rub(entry.rub) + " · " + entry.ref + " · до " + day(entry.next),
        box,
      );
    }
  }
}
function render() {
  const q = $("search").value.toLowerCase(),
    filter = $("filter").value;
  const list = $("list");
  list.replaceChildren();
  for (const c of data.clients) {
    if (!(c.name + " " + c.code).toLowerCase().includes(q)) continue;
    if (
      (filter === "off" && c.active) ||
      (filter === "late" && (!c.active || c.days >= 0)) ||
      (filter === "warn" && !c.issues.length)
    )
      continue;
    const row = make("tr", "", list),
      cell = (v, cls) => make("td", v, row, cls);
    make("span", c.code, cell(c.name));
    const state = !c.active
      ? "На паузе"
      : c.issues.length
        ? "Проверить · " + c.issues.length
        : c.seen
          ? "На связи"
          : "Ждём отчёт";
    make("span", c.seen ? when(c.seen) : "—", cell(state, c.issues.length ? "warn" : "ok"));
    make("span", c.plan, cell(rub(c.fee)));
    cell(day(c.due), c.active && c.days < 0 ? "warn" : "");
    cell(c.pulse.month === data.day.slice(0, 7) ? "$" + (c.pulse.cost_micro / 1e6).toFixed(4) : "—");
    make("button", "Открыть", cell(""), "light").onclick = () => show(c);
  }
  $("empty").hidden = !!list.children.length;
}
$("search").oninput = $("filter").onchange = render;
function show(c) {
  selected = c;
  $("name").textContent = c.name + " · " + c.code;
  $("secret").hidden = true;
  $("secret").textContent = "";
  $("ref").value = "";
  $("period").textContent = day(c.due) + " · " + rub(c.fee) + " · " + c.plan;
  $("payment").querySelector("button").disabled = !c.active;
  const h = $("health"),
    p = c.pulse;
  h.replaceChildren();
  make("p", c.manager + " · " + c.warehouse + " · " + c.source + " · " + c.hub, h);
  make(
    "p",
    "Последний отчёт " + when(c.seen) + " · " + (c.paired ? "Ключ выпущен" : "Ключ не выпущен"),
    h,
  );
  for (const issue of c.issues) make("p", issue, h, "warn");
  if (c.seen) {
    make(
      "p",
      "Каталог · " +
        p.products +
        " поз. · Выгрузка " +
        when(p.synced) +
        " · Копия " +
        when(p.backup) +
        " · Свободно " +
        p.disk_free_mb +
        " МБ",
      h,
    );
    make(
      "p",
      "Писем отправлено " + p.sent + " · В очереди " + p.pending + " · На проверке " + p.review,
      h,
    );
    make(
      "p",
      p.month +
        " · Вызовов ИИ " +
        p.calls +
        " · $" +
        (p.cost_micro / 1e6).toFixed(4) +
        " из $" +
        c.budget_cents / 100 +
        " · Без цены " +
        p.unpriced,
      h,
    );
  }
  $("info").showModal();
}
$("info").onclose = () => {
  $("secret").textContent = "";
  $("secret").hidden = true;
};
$("months").onclick = run(async () => {
  const blob = await request("months", null, true);
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = "metrazh-months.csv";
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 30000);
});
$("zip").onclick = run(async () => {
  const code = selected.code,
    blob = await request("companies/" + code + "/package", null, true);
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = "metrazh-" + code + ".zip";
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 30000);
});
$("rotate").onclick = run(async () => {
  const c = selected;
  if (c.paired && !confirm("Заменить ключ? Прежний ключ сразу перестанет работать.")) return;
  const res = await request("companies/" + c.code + "/rotate", {});
  c.paired = true;
  if (selected === c && $("info").open) {
    $("secret").textContent = res.key;
    $("secret").hidden = false;
  }
  await reload();
});
$("payment").onsubmit = run(async () => {
  const c = selected;
  if (!confirm("Подтверждаете поступление " + rub(c.fee) + " от " + c.name + "?")) return;
  await request("payment", { code: c.code, ref: $("ref").value.trim(), period: c.due, rub: c.fee });
  $("info").close();
  await reload();
  tell("Оплата учтена");
});
function edit(c, copy = false) {
  $("info").close();
  form.reset();
  revision = copy ? null : c?.revision;
  $("heading").textContent = revision
    ? "Изменить компанию"
    : copy
      ? "Новая компания по образцу"
      : "Подключить компанию";
  if (c) {
    for (const k of [
      "name",
      "code",
      "manager",
      "hub",
      "warehouse",
      "source",
      "fee",
      "vps",
      "plan",
      "usd_rub",
      "due",
    ]) {
      field(k).value = copy && ["name", "code", "manager"].includes(k) ? "" : c[k];
    }
    field("ai").checked = c.ai;
    field("active").checked = copy || c.active;
    field("budget").value = c.budget_cents / 100;
  }
  if (!revision) field("due").value = data.day;
  for (const k of ["code", "warehouse", "source", "due"]) field(k).disabled = !!revision;
  calc();
  $("edit").showModal();
}
function calc() {
  const margin =
    +field("fee").value -
    field("vps").value -
    (field("ai").checked ? field("budget").value * field("usd_rub").value : 0);
  $("calc").textContent =
    "После VPS и бюджета ИИ останется " + rub(margin) + " в месяц до налогов, труда и других расходов.";
}
form.oninput = calc;
field("plan").onchange = () => {
  const price = { Старт: 5900, Бизнес: 9900, Про: 19900 }[field("plan").value];
  if (price) field("fee").value = price;
  calc();
};
$("new").onclick = () => edit();
$("copy").onclick = () => edit(selected, true);
$("modify").onclick = () => edit(selected);
document.querySelectorAll(".close").forEach((el) => (el.onclick = () => el.closest("dialog").close()));
form.onsubmit = run(async () => {
  const item = {};
  for (const el of form.elements)
    if (el.name)
      item[el.name] =
        el.type === "checkbox" ? el.checked : el.type === "number" ? el.valueAsNumber : el.value.trim();
  item.budget_cents = Math.round(item.budget * 100);
  delete item.budget;
  await request("companies" + (revision ? "?revision=" + revision : ""), item);
  $("edit").close();
  await reload();
  show(data.clients.find((c) => c.code === item.code));
});
