// Веб-интерфейс (D5-9, D5-10, D5-11, D5-12): студент и преподаватель. Без сборки и зависимостей.
// Весь текст от сервера (ответ студента, разбор модели, лекция) вставляется только через
// textContent — никогда через innerHTML: модель цитирует ответ студента, это защита от XSS.
"use strict";

const app = document.getElementById("app");

const VERDICT = {
  "полный": { cls: "good", icon: "✓", text: "Полный ответ" },
  "частичный": { cls: "warn", icon: "◐", text: "Частичный ответ" },
  "ошибочный": { cls: "bad", icon: "✕", text: "Ошибочный ответ" },
};
const CONCEPT_GROUPS = [
  ["covered", "✓ Раскрыто"],
  ["partial", "◐ Частично"],
  ["missing", "○ Не раскрыто"],
  ["wrong", "✕ Изложено неверно"],
];
const SOURCE = {
  lecture: { icon: "📄", text: "По вашей лекции" },
  wiki: { icon: "🌐", text: "По открытым источникам" },
  model: { icon: "🧠", text: "По общим знаниям модели" },
};

// ------------------------------------------------------------------ утилиты

/** Элемент: h("p", {class: "x"}, "текст", child). Строки — только как текст. */
function h(tag, props, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") node.className = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

async function api(path, options = {}) {
  const headers = typeof options.body === "string" ? { "Content-Type": "application/json" } : {};
  const response = await fetch(path, { headers, credentials: "same-origin", ...options });
  let data = null;
  try { data = await response.json(); } catch { /* пустой ответ */ }
  if (!response.ok) {
    let message = `Ошибка ${response.status}`;
    if (data && typeof data.detail === "string") message = data.detail;
    else if (response.status === 422) message = "Запрос не принят: проверьте введённые данные.";
    const error = new Error(message);
    error.status = response.status;
    throw error;
  }
  return data;
}

const fmt = (x, digits = 0) => Number(x).toFixed(digits);
const signed = (x, digits = 0) => (x > 0 ? "+" : x < 0 ? "−" : "±") + Math.abs(x).toFixed(digits);
const trendClass = (x) => (x > 0 ? "up" : x < 0 ? "down" : "");
const enc = encodeURIComponent;
const date = (iso) => new Date(iso).toLocaleDateString("ru-RU", { day: "numeric", month: "long" });

/** Ссылка наружу — только на известный открытый источник. */
function safeLink(url) {
  return /^https:\/\/ru\.wikipedia\.org\/wiki\//.test(url)
    ? h("a", { href: url, target: "_blank", rel: "noopener noreferrer" },
      decodeURIComponent(url.split("/wiki/")[1]).replaceAll("_", " "))
    : null;
}

function setNav(section) {
  for (const link of document.querySelectorAll(".nav a")) {
    link.setAttribute("aria-current", String(link.dataset.section === section));
  }
}

function progressBadge(progress) {
  if (!progress) return h("span", { class: "badge" }, "Не начат");
  if (progress.final) {
    const cls = progress.grade5 >= 4 ? "good" : progress.grade5 === 3 ? "warn" : "bad";
    return h("span", { class: `badge ${cls}` }, `Пройден · оценка ${progress.grade5}`);
  }
  return h("span", { class: "badge accent" },
    `Попытка ${progress.attempts} из ${progress.max_attempts} · оценка ${progress.grade5}`);
}

function questionCard(q, href, meta) {
  return h("a", { class: "qcard", href },
    h("div", { class: "meta" }, meta),
    h("h2", {}, q.title),
    h("p", { class: "preview" }, q.question),
    h("div", { class: "footer" }, progressBadge(q.progress)));
}

function sourceLine(set) {
  const s = SOURCE[set.source_kind];
  const links = set.links.map(safeLink).filter(Boolean);
  return h("div", { class: "source" },
    h("span", { class: `badge src-${set.source_kind}` }, `${s.icon} ${s.text}`),
    h("span", { class: "muted small" }, set.source_title),
    links.length ? h("span", { class: "small" }, "· ", links.flatMap((a, i) => (i ? [", ", a] : [a]))) : null);
}

/** Обложка раздела (D5-14): заголовок, пояснение и, если нужно, кнопка справа. */
function hero(title, intro, action = null) {
  return h("header", { class: "hero" },
    h("div", { class: "hero-text" },
      h("h1", {}, title),
      intro ? h("p", { class: "hero-intro" }, intro) : null),
    action);
}

// ------------------------------------------------------------------ вопросы курса

async function showCourse() {
  setNav("course");
  document.title = "Вопросы курса — формирующее оценивание";
  const questions = await api("/api/web/questions");
  // общий курс из data/questions идёт первым, дальше — курсы преподавателей (D5-12)
  const sections = [];
  for (const q of questions) {
    const key = q.course ? q.course.id : "common";
    let section = sections.find((x) => x.key === key);
    if (!section) sections.push(section = { key, course: q.course, items: [] });
    section.items.push(q);
  }
  app.replaceChildren(h("div", {},  // h() пропускает null; replaceChildren вывел бы «null»
    hero("Вопросы курса",
      "Ответьте своими словами. Система разберёт ответ по критериям, покажет, какие " +
      "понятия раскрыты, и подскажет, что перечитать. На каждый вопрос — несколько попыток; " +
      "эталонный ответ откроется, когда попытки закончатся или ответ будет полным."),
    me.role === "teacher" ? h("div", { class: "note info", style: "margin-top: 18px" },
      "Вы вошли как преподаватель: здесь общий курс и ваши опубликованные вопросы. Ваши ответы " +
      "не попадают в статистику и очередь проверки. Добавить вопрос — в разделе ",
      h("a", { href: "#/teach" }, "«Мои курсы»"), ".") : null,
    me.role === "student" && !me.group_id ? h("div", { class: "note warn", style: "margin-top: 18px" },
      h("b", {}, "Группа не выбрана"),
      "Сейчас видны только вопросы для всех студентов. Укажите группу в ",
      h("a", { href: "#/profile" }, "профиле"), " — появятся вопросы, которые преподаватель адресовал ей.") : null,
    sections.map((s) => h("section", { class: "course-section stack" },
      h("div", { class: "course-head" },
        h("h2", {}, s.course ? s.course.title : "Общий курс"),
        h("div", { class: "small muted" }, s.course
          ? (s.course.teacher ? `Преподаватель: ${s.course.teacher}` : "Курс преподавателя")
          : "Вопросы для всех студентов"),
        s.course && s.course.description ? h("p", { class: "muted small" }, s.course.description) : null),
      h("div", { class: "grid" }, s.items.map((q) =>
        questionCard(q, `#/q/${enc(q.id)}`, `${q.topic} · уровень: ${q.bloom_target}`))))),
    questions.length ? null : h("p", { class: "muted" }, "Вопросов пока нет.")));
}

// ------------------------------------------------------------------ самопроверка

const create = { topic: "", count: "5", file: null, busy: false, error: "", started: 0 };

async function showPractice() {
  setNav("practice");
  document.title = "Самопроверка — формирующее оценивание";
  const sets = await api("/api/web/practice");
  renderPractice(sets);
}

function renderPractice(sets) {
  app.replaceChildren(h("div", { class: "stack" },
    hero("Самопроверка",
      "Проверьте себя по любой теме. Приложите лекцию — модель изучит её и составит " +
      "вопросы только по ней: за то, чего в лекции нет, балл не снижается. Без файла " +
      "материал возьмётся из открытых источников (Википедия)."),
    createForm(sets),
    sets.length ? h("h2", { class: "section-title" }, "Мои наборы") : null,
    sets.length ? h("div", { class: "grid" }, sets.map(setCard)) : null,
  ));
}

function createForm(sets) {
  const fileInput = h("input", {
    id: "file", type: "file", accept: ".pdf,.docx,.txt", class: "visually-hidden",
    disabled: create.busy,
    onchange: (e) => { create.file = e.target.files[0] || null; renderPractice(sets); },
  });
  const timer = h("span", {}, "");
  if (create.busy) {
    const tick = () => {
      if (!create.busy || !timer.isConnected) return;
      timer.textContent = ` · ${Math.round((Date.now() - create.started) / 1000)} с`;
      setTimeout(tick, 1000);
    };
    setTimeout(tick, 0);
  }

  async function submit(event) {
    event.preventDefault();
    if (create.busy) return;
    if (!create.file && create.topic.trim().length < 2) {
      create.error = "Укажите тему или приложите файл лекции.";
      renderPractice(sets);
      return;
    }
    const form = new FormData();
    form.append("topic", create.topic.trim());
    form.append("count", create.count);
    if (create.file) form.append("file", create.file);
    create.busy = true;
    create.error = "";
    create.started = Date.now();
    renderPractice(sets);
    const page = location.hash;
    try {
      const set = await api("/api/web/practice", { method: "POST", body: form });
      create.topic = "";
      create.file = null;
      location.hash = `#/practice/${set.id}`;
    } catch (error) {
      create.error = error.message;
    } finally {
      create.busy = false;
      if (location.hash === page) renderPractice(sets);
    }
  }

  return h("form", { class: "panel form stack", onsubmit: submit },
    h("div", {},
      h("label", { for: "topic" }, "Тема"),
      h("input", {
        id: "topic", type: "text", maxlength: "120", value: create.topic,
        placeholder: "Например: двоичное дерево поиска", disabled: create.busy,
        oninput: (e) => { create.topic = e.target.value; },
      }),
      h("p", { class: "hint" }, "Если прикладываете лекцию, тему можно не писать — возьмём название файла.")),
    h("div", {},
      h("span", { class: "label" }, "Материал лекции (необязательно)"),
      h("div", { class: "file-row" },
        fileInput,
        h("label", { for: "file", class: "btn secondary", "aria-disabled": String(create.busy) },
          create.file ? "Выбрать другой файл" : "Приложить файл"),
        create.file
          ? h("span", { class: "file-name" }, `📄 ${create.file.name} · ${Math.max(1, Math.round(create.file.size / 1024))} КБ`,
            h("button", {
              type: "button", class: "link-btn", disabled: create.busy,
              onclick: () => { create.file = null; renderPractice(sets); },
            }, "убрать"))
          : h("span", { class: "muted small" }, "PDF, DOCX или TXT до 10 МБ")),
      h("p", { class: "hint" },
        "Без файла вопросы составятся по Википедии, а если она недоступна — по общим " +
        "знаниям модели (тогда сверяйтесь с учебником).")),
    h("div", { class: "form-foot" },
      h("label", { class: "inline" }, "Вопросов: ",
        h("select", {
          disabled: create.busy, onchange: (e) => { create.count = e.target.value; },
        }, ["3", "4", "5", "6", "7"].map((n) =>
          h("option", { value: n, selected: n === create.count }, n)))),
      create.busy
        ? h("div", { class: "loading", role: "status" }, h("span", { class: "spinner" }),
          h("span", { class: "muted small" },
            create.file ? "Изучаю лекцию и составляю вопросы — обычно 20–60 секунд"
              : "Ищу материал и составляю вопросы — обычно 20–60 секунд", timer))
        : null,
      h("button", { class: "btn", type: "submit", disabled: create.busy },
        create.busy ? "Составляю…" : "Составить вопросы")),
    create.error ? h("p", { class: "error", role: "alert" }, create.error) : null,
  );
}

function setCard(set) {
  const s = SOURCE[set.source_kind];
  return h("a", { class: "qcard", href: `#/practice/${set.id}` },
    h("div", { class: "meta" }, `${s.icon} ${s.text} · ${date(set.created_at)}`),
    h("h2", {}, set.topic),
    h("p", { class: "preview" }, set.source_title),
    h("div", { class: "footer" },
      h("span", { class: `badge ${set.done === set.questions ? "good" : set.started ? "accent" : ""}` },
        `Пройдено ${set.done} из ${set.questions}`)));
}

async function showSet(setId) {
  setNav("practice");
  const set = await api(`/api/web/practice/${enc(setId)}`);
  document.title = `${set.topic} — самопроверка`;
  app.replaceChildren(h("div", { class: "stack" },
    h("a", { class: "back", href: "#/practice" }, "← Самопроверка"),
    h("div", { class: "qhead" },
      h("h1", {}, set.topic),
      h("div", { class: "meta" }, `${set.questions} вопросов · составлено ${date(set.created_at)}`)),
    sourceLine(set),
    set.source_kind === "model" ? h("div", { class: "note warn" },
      h("b", {}, "Открытые источники не нашлись"),
      "Вопросы и эталоны составлены по общим знаниям модели. Модель может ошибаться — " +
      "важное сверяйте с учебником или лекцией.") : null,
    h("div", { class: "grid" }, set.items.map((q) =>
      questionCard(q, `#/practice/${set.id}/q/${q.id}`, `Вопрос ${q.id} · уровень: ${q.bloom_target}`))),
    h("div", { class: "actions" },
      h("button", {
        class: "btn danger", type: "button",
        onclick: async () => {
          if (!confirm(`Удалить набор «${set.topic}» вместе с ответами?`)) return;
          await api(`/api/web/practice/${set.id}`, { method: "DELETE" });
          location.hash = "#/practice";
        },
      }, "Удалить набор")),
  ));
}

// ------------------------------------------------------------------ вопрос (общий экран)

const view = { state: null, base: "", back: null, source: null, selected: 0, draft: "", busy: false, error: "" };

async function showQuestion(base, back, set = null) {
  view.state = await api(base);
  view.base = base;
  view.back = back;
  view.source = set;
  view.selected = view.state.attempts.length;
  view.draft = lastAnswer();
  view.error = "";
  renderQuestion();
}

function lastAnswer() {
  const attempts = view.state.attempts;
  return !view.state.final && attempts.length ? attempts[attempts.length - 1].answer : "";
}

function renderQuestion() {
  const s = view.state;
  const q = s.question;
  document.title = `${q.title} — формирующее оценивание`;
  const attempt = s.attempts[view.selected - 1];
  app.replaceChildren(h("div", { class: "stack" },
    h("a", { class: "back", href: view.back.href }, `← ${view.back.label}`),
    h("div", { class: "qhead" },
      h("h1", {}, q.title),
      h("div", { class: "meta" }, `${q.topic} · ожидаемый уровень по Блуму: ${q.bloom_target}`)),
    view.source ? sourceLine(view.source) : null,
    h("section", { class: "panel stack" },
      h("p", { class: "question-text" }, q.question),
      q.requirements.length ? h("div", { class: "task" },
        h("h3", {}, "Что нужно написать в ответе"),
        h("ul", {}, q.requirements.map((r) => h("li", {}, r)))) : null),
    s.attempts.length ? stepper(s) : null,
    attempt ? resultCard(attempt) : null,
    s.final ? referenceBlock(s) : answerForm(s),
  ));
}

function stepper(s) {
  const steps = [];
  for (let i = 1; i <= s.max_attempts; i++) {
    const a = s.attempts[i - 1];
    steps.push(a
      ? h("button", {
        class: "step", type: "button", "aria-pressed": String(view.selected === i),
        onclick: () => { view.selected = i; renderQuestion(); },
      }, `Попытка ${i} · ${a.grade5}`)
      : h("button", { class: "step", type: "button", disabled: true }, `Попытка ${i}`));
  }
  return h("div", { class: "steps", role: "group", "aria-label": "Попытки" }, steps);
}

function resultCard(a) {
  const v = VERDICT[a.verdict];
  return h("section", { class: "panel stack", "aria-label": `Результат попытки ${a.attempt}` },
    h("div", { class: "result-head" },
      h("div", { class: `grade ${v.cls}`, "aria-label": `Оценка ${a.grade5} из 5` }, String(a.grade5)),
      h("div", {},
        h("div", { class: "verdict" }, `${v.icon} ${v.text}`),
        h("div", { class: "muted" }, `Оценка ${a.grade5} из 5 · S = ${fmt(a.score)} из 100`),
        a.previous_score !== null ? h("div", { class: "trend" },
          "Было → стало: ",
          h("span", { class: trendClass(a.score - a.previous_score) },
            `${fmt(a.previous_score)} → ${fmt(a.score)} (${signed(a.score - a.previous_score)})`),
          `, оценка ${a.previous_grade5} → ${a.grade5}`) : null)),
    reviewNote(a.review),
    h("div", { class: "two-col" },
      h("div", { class: "stack" },
        h("h2", {}, "Критерии"),
        h("div", { class: "criteria" }, a.criteria.map(criterionRow)),
        a.penalty_m > 0
          ? h("p", { class: "penalty" }, `Штраф за заблуждения: −${fmt(a.penalty_m, 2)}`) : null),
      h("figure", {},
        h("img", {
          src: a.radar_url, loading: "lazy", width: "600", height: "600",
          alt: "Радар критериев ответа" + (a.attempt > 1 ? " в сравнении с прошлой попыткой" : ""),
        }),
        h("figcaption", {}, a.attempt > 1 ? "Профиль ответа: серым — прошлая попытка"
          : "Профиль ответа по критериям"))),
    conceptsBlock(a),
    a.misconceptions.length ? h("div", { class: "note warn" },
      h("b", {}, "⚠ Заблуждения в ответе"),
      h("ul", { class: "list" }, a.misconceptions.map((m) =>
        h("li", {}, h("blockquote", {}, `«${m.quote}»`), h("p", { class: "small" }, m.explanation))))) : null,
    h("div", { class: "stack" }, h("h2", {}, "Разбор"), h("p", {}, a.feedback)),
    a.reread.length ? h("div", { class: "stack" },
      h("h2", {}, "Перечитайте в материале"),
      h("ul", { class: "list" }, a.reread.map((r) =>
        h("li", {},
          h("div", { class: "small muted" },
            (r.about.length > 1 ? "Понятия: " : "Понятие: ") + r.about.join(", ") +
            (r.source ? ` · ${r.source}` : "")),
          h("blockquote", {}, r.text))))) : null,
  );
}

function criterionRow(c) {
  const pct = Math.round(Math.max(0, Math.min(1, c.value)) * 100);
  return h("div", { class: "crit-row" },
    h("span", {}, c.name),
    h("div", { class: "crit-bar", role: "img", "aria-label": `${c.name}: ${fmt(c.value, 2)} из 1` },
      h("span", { style: `width: ${pct}%` })),
    h("span", { class: "crit-val" }, fmt(c.value, 2),
      c.delta !== null && c.delta !== 0
        ? h("span", { class: `d ${trendClass(c.delta)}` }, signed(c.delta, 2)) : null));
}

function conceptsBlock(a) {
  const groups = CONCEPT_GROUPS
    .map(([status, title]) => [status, title, a.concepts.filter((c) => c.status === status)])
    .filter(([, , items]) => items.length);
  return h("div", { class: "stack" },
    h("h2", {}, "Понятия"),
    h("div", { class: "concepts" }, groups.map(([status, title, items]) =>
      h("div", { class: "concept-group" },
        h("h3", {}, title),
        h("div", { class: "chips" }, items.map((c) => h("span", { class: `chip ${status}` }, c.name)))))),
    h("details", {},
      h("summary", {}, "Карта понятий и связей"),
      h("figure", {},
        h("img", { src: a.graph_url, loading: "lazy", alt: "Граф понятий рубрики с отметками раскрытия" }),
        h("figcaption", {}, "Узлы — понятия рубрики, цвет — насколько раскрыто; стрелки — связи между ними"))),
  );
}

function reviewNote(review) {
  if (!review) return null;
  if (review.status === "pending") {
    return h("div", { class: "note info" },
      h("b", {}, "Ответ отправлен преподавателю"),
      "Система не уверена в оценке, её проверит преподаватель. Итог появится здесь.");
  }
  const title = {
    agreed: "Преподаватель подтвердил оценку",
    changed: `Преподаватель изменил оценку: ${review.grade5} из 5`,
    commented: "Комментарий преподавателя",
  }[review.status] || "Проверено преподавателем";
  return h("div", { class: "note good" }, h("b", {}, title), review.comment || null);
}

function answerForm(s) {
  const n = s.attempts.length + 1;
  const last = s.attempts[s.attempts.length - 1];
  const counter = h("span", {}, `${view.draft.length} симв.`);
  const textarea = h("textarea", {
    id: "answer", name: "answer", maxlength: "20000", required: true,
    placeholder: "Объясните своими словами…",
    oninput: (e) => { view.draft = e.target.value; counter.textContent = `${view.draft.length} симв.`; },
    onkeydown: (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) submit(); },
  });
  textarea.value = view.draft;
  const button = h("button", { class: "btn", type: "submit", disabled: view.busy },
    view.busy ? "Проверяю…" : "Отправить на проверку");

  async function submit(event) {
    if (event) event.preventDefault();
    if (view.busy) return;
    if (view.draft.trim().length < 3) {
      view.error = "Напишите ответ — хотя бы пару предложений.";
      renderQuestion();
      return;
    }
    view.busy = true;
    view.error = "";
    renderQuestion();
    const page = location.hash;
    try {
      view.state = await api(`${view.base}/answer`, {
        method: "POST", body: JSON.stringify({ answer: view.draft, cycle: s.cycle }),
      });
      view.selected = view.state.attempts.length;
      view.draft = lastAnswer();
    } catch (error) {
      view.error = error.message;
      if (error.status === 409) {  // страница устарела — подтянем актуальное состояние
        view.state = await api(view.base);
        view.selected = view.state.attempts.length;
      }
    } finally {
      view.busy = false;
      if (location.hash === page) {  // студент мог уйти на другую страницу, пока шла проверка
        renderQuestion();
        window.scrollTo({ top: 0, behavior: "smooth" });
      }
    }
  }

  const form = h("form", { class: "panel form", onsubmit: submit },
    last && last.hint_question ? h("div", { class: "note info", style: "margin-bottom: 16px" },
      h("b", {}, "Подумайте перед следующей попыткой"), last.hint_question) : null,
    h("label", { for: "answer" }, n === 1 ? "Ваш ответ" : `Попытка ${n} из ${s.max_attempts}: дополните ответ`),
    textarea,
    h("div", { class: "form-foot" },
      view.busy
        ? h("div", { class: "loading", role: "status" }, h("span", { class: "spinner" }),
          h("span", { class: "muted small" }, "Анализирую ответ — обычно 10–20 секунд"))
        : h("span", { class: "small muted" }, counter, " · Ctrl+Enter — отправить"),
      button),
    view.error ? h("p", { class: "error", role: "alert" }, view.error) : null,
  );
  if (!view.busy) queueMicrotask(() => { if (n === 1 && !view.draft) textarea.focus(); });
  return form;
}

function referenceBlock(s) {
  const last = s.attempts[s.attempts.length - 1];
  const intro = last.verdict === "полный"
    ? "Ответ полный! Сравните его с эталоном — может, что-то можно сказать короче."
    : `Попытки закончились (${s.attempts.length} из ${s.max_attempts}). Сравните свой ответ ` +
      "с эталоном и обратите внимание на то, что отмечено выше.";
  return h("section", { class: "panel stack" },
    h("h2", {}, "Эталонный ответ"),
    h("p", { class: "muted" }, intro),
    h("blockquote", { class: "reference" }, s.reference_answer),
    h("div", { class: "actions" },
      h("button", {
        class: "btn", type: "button",
        onclick: () => {
          view.state = { ...s, cycle: s.next_cycle, attempts: [], final: false, reference_answer: null };
          view.selected = 0;
          view.draft = "";
          view.error = "";
          renderQuestion();
        },
      }, "Пройти вопрос заново"),
      h("a", { class: "btn secondary", href: view.back.href }, `← ${view.back.label}`)),
  );
}

// ------------------------------------------------------------------ вход (D5-11), профиль (D5-12)

let me = null;  // { login, role, full_name, group_id, group } вошедшего пользователя
const auth = {
  mode: "login", login: "", password: "", full_name: "", group_id: "", groups: null,
  role: "student", code: "", busy: false, error: "",
};

function renderUser() {
  const nav = document.querySelector(".nav");
  nav.hidden = !me;
  for (const link of nav.querySelectorAll("[data-role]")) {
    link.hidden = !me || me.role !== link.dataset.role;
  }
  const teacher = me && me.role === "teacher";
  document.getElementById("user").replaceChildren(me
    ? h("span", { class: "user-box" },
      h("a", { class: "user-name", href: "#/profile", title: "Профиль" }, me.full_name || me.login),
      h("span", { class: `badge ${teacher ? "accent" : ""}` },
        teacher ? "Преподаватель" : me.group || "Студент"),
      h("button", { class: "link-btn", type: "button", onclick: logout }, "Выйти"))
    : "");
}

async function logout() {
  try { await api("/api/web/auth/logout", { method: "POST" }); } catch { /* всё равно выходим */ }
  me = null;
  renderUser();
  if (location.hash && location.hash !== "#/") location.hash = "#/";
  else showLogin();
}

/** Выбор группы студента: при регистрации и в профиле. */
function groupSelect(groups, value, onchange, disabled) {
  return h("select", { id: "group", required: true, disabled, onchange: (e) => onchange(e.target.value) },
    h("option", { value: "", disabled: true, selected: !value }, "— выберите группу —"),
    groups.map((g) => h("option", { value: String(g.id), selected: String(g.id) === value }, g.name)));
}

function showLogin() {
  setNav(null);
  const register = auth.mode === "register";
  document.title = `${register ? "Регистрация" : "Вход"} — формирующее оценивание`;
  if (register && auth.groups === null) {  // список групп нужен только для регистрации
    auth.groups = [];
    api("/api/web/auth/groups").then((groups) => {
      auth.groups = groups;
      if (!me && auth.mode === "register") showLogin();
    }).catch(() => { /* без списка студент выберет группу позже в профиле */ });
  }

  async function submit(event) {
    event.preventDefault();
    if (auth.busy) return;
    auth.busy = true;
    auth.error = "";
    showLogin();
    try {
      const body = { login: auth.login.trim(), password: auth.password };
      if (register) {
        Object.assign(body, {
          role: auth.role, teacher_code: auth.code, full_name: auth.full_name.trim(),
          group_id: auth.role === "student" && auth.group_id ? Number(auth.group_id) : null,
        });
      }
      me = await api(`/api/web/auth/${register ? "register" : "login"}`,
        { method: "POST", body: JSON.stringify(body) });
      // следующий, кто откроет страницу после «Выйти», увидит обычную форму входа
      Object.assign(auth, {
        mode: "login", role: "student", password: "", code: "", full_name: "", group_id: "",
        groups: null, busy: false,
      });
      renderUser();
      route();
      return;
    } catch (error) {
      auth.error = error.message;
    }
    auth.busy = false;
    showLogin();
  }

  const input = (id, type, key, attrs = {}) => h("input", {
    id, type, value: auth[key], required: true, disabled: auth.busy,
    oninput: (e) => { auth[key] = e.target.value; }, ...attrs,
  });
  const roleOption = (value, label) => h("label", { class: "radio" },
    h("input", {
      type: "radio", name: "role", value, checked: auth.role === value, disabled: auth.busy,
      onchange: () => { auth.role = value; auth.error = ""; showLogin(); },
    }), label);
  const student = auth.role === "student";

  app.replaceChildren(h("div", { class: "auth-wrap" },
    h("aside", { class: "auth-hero", "aria-hidden": "true" },
      h("h2", {}, "Проверьте, насколько поняли тему"),
      h("ul", { class: "auth-points" },
        h("li", {}, "Ответ своими словами — разбор по критериям за секунды"),
        h("li", {}, "Какие понятия раскрыты и что перечитать"),
        h("li", {}, "Несколько попыток с подсказками вместо готового ответа"))),
    h("div", { class: "auth" }, h("form", { class: "panel form stack", onsubmit: submit },
      h("h1", {}, register ? "Регистрация" : "Вход"),
      h("p", { class: "muted" }, register
        ? "Студент выбирает свою группу и видит вопросы, адресованные ей. Преподавателю нужен код приглашения."
        : "Войдите, чтобы отвечать на вопросы и видеть свой прогресс."),
      register ? h("fieldset", { class: "roles" },
        h("legend", {}, "Кто вы"),
        roleOption("student", "Студент"),
        roleOption("teacher", "Преподаватель")) : null,
      register ? h("div", {},
        h("label", { for: "full_name" }, "Имя и фамилия"),
        input("full_name", "text", "full_name", { autocomplete: "name", maxlength: "100", placeholder: student ? "Анна Смирнова" : "Иванова Анна Петровна" }),
        h("p", { class: "hint" }, student ? "Так вас увидит преподаватель в списке группы."
          : "Так вас увидят студенты в названии курса.")) : null,
      register && student ? h("div", {},
        h("label", { for: "group" }, "Группа"),
        auth.groups && auth.groups.length
          ? groupSelect(auth.groups, auth.group_id, (v) => { auth.group_id = v; }, auth.busy)
          : h("p", { class: "small muted" }, "Группы ещё не созданы — выберете позже в профиле.")) : null,
      h("div", {},
        h("label", { for: "login" }, "Логин"),
        input("login", "text", "login", { autocomplete: "username", maxlength: "32", autocapitalize: "none", spellcheck: "false" }),
        register ? h("p", { class: "hint" }, "3–32 символа: латинские буквы, цифры, точка, дефис, «_».") : null),
      h("div", {},
        h("label", { for: "password" }, "Пароль"),
        input("password", "password", "password", {
          autocomplete: register ? "new-password" : "current-password", maxlength: "128",
          minlength: register ? "8" : null,
        }),
        register ? h("p", { class: "hint" }, "Не короче 8 символов.") : null),
      register && !student ? h("div", {},
        h("label", { for: "code" }, "Код преподавателя"),
        input("code", "password", "code", { autocomplete: "off", maxlength: "128" }),
        h("p", { class: "hint" }, "Код выдаёт администратор системы (TEACHER_CODE в настройках).")) : null,
      h("button", { class: "btn wide", type: "submit", disabled: auth.busy },
        auth.busy ? "Подождите…" : register ? "Зарегистрироваться" : "Войти"),
      auth.error ? h("p", { class: "error", role: "alert" }, auth.error) : null,
      h("p", { class: "small muted" }, register ? "Уже есть учётная запись? " : "Нет учётной записи? ",
        h("button", {
          type: "button", class: "link-btn", disabled: auth.busy,
          onclick: () => { auth.mode = register ? "login" : "register"; auth.error = ""; showLogin(); },
        }, register ? "Войти" : "Зарегистрироваться")),
    ))));
  if (!auth.busy && !register) {
    queueMicrotask(() => document.getElementById(auth.login ? "password" : "login")?.focus());
  }
}

const prof = { full_name: "", group_id: "", groups: [], busy: false, error: "", notice: "" };

async function showProfile() {
  setNav(null);
  document.title = "Профиль — формирующее оценивание";
  const groups = me.role === "student" ? await api("/api/web/auth/groups") : [];
  Object.assign(prof, {
    full_name: me.full_name, group_id: me.group_id ? String(me.group_id) : "", groups,
    busy: false, error: "", notice: "",
  });
  renderProfile();
}

function renderProfile() {
  const student = me.role === "student";

  async function submit(event) {
    event.preventDefault();
    if (prof.busy) return;
    Object.assign(prof, { busy: true, error: "", notice: "" });
    renderProfile();
    try {
      me = await api("/api/web/auth/me", {
        method: "PUT",
        body: JSON.stringify({ full_name: prof.full_name.trim(), group_id: prof.group_id ? Number(prof.group_id) : null }),
      });
      prof.full_name = me.full_name;
      prof.notice = student ? "Сохранено. Вопросы курса теперь подобраны для вашей группы." : "Сохранено.";
      renderUser();
    } catch (error) {
      prof.error = error.message;
    }
    prof.busy = false;
    renderProfile();
  }

  app.replaceChildren(h("div", { class: "auth" },
    h("form", { class: "panel form stack", onsubmit: submit },
      h("h1", {}, "Профиль"),
      h("p", { class: "muted" }, `Логин: ${me.login} · ${student ? "студент" : "преподаватель"}`),
      h("div", {},
        h("label", { for: "full_name" }, "Имя и фамилия"),
        h("input", {
          id: "full_name", type: "text", value: prof.full_name, required: true, maxlength: "100",
          autocomplete: "name", disabled: prof.busy, oninput: (e) => { prof.full_name = e.target.value; },
        })),
      student ? h("div", {},
        h("label", { for: "group" }, "Группа"),
        prof.groups.length
          ? groupSelect(prof.groups, prof.group_id, (v) => { prof.group_id = v; }, prof.busy)
          : h("p", { class: "small muted" }, "Группы ещё не созданы — их заводит преподаватель."),
        h("p", { class: "hint" }, "По группе вам показываются вопросы, которые преподаватель адресовал ей.")) : null,
      h("button", { class: "btn wide", type: "submit", disabled: prof.busy }, prof.busy ? "Сохраняю…" : "Сохранить"),
      prof.notice ? h("p", { class: "note good", role: "status" }, prof.notice) : null,
      prof.error ? h("p", { class: "error", role: "alert" }, prof.error) : null,
      h("a", { class: "small", href: "#/" }, "← К вопросам курса"))));
}

// ------------------------------------------------------------------ преподаватель: курсы (D5-11, D5-12)

const STATUS = {
  draft: { cls: "warn", text: "Черновик" },
  published: { cls: "good", text: "Опубликован" },
  file: { cls: "", text: "Файл курса" },
};
const ORIGIN = {
  file: "из data/questions", manual: "вручную", lecture: "по лекции",
  wiki: "по Википедии", model: "по знаниям модели",
};
const BLOOM = ["запоминание", "понимание", "применение", "анализ", "оценка", "создание"];
const SEVERITY = [
  ["0.2", "0,2 — мелкое"], ["0.3", "0,3 — мелкое"], ["0.4", "0,4 — заметное"],
  ["0.5", "0,5 — грубое"], ["0.6", "0,6 — грубое"], ["0.7", "0,7 — грубое"], ["0.8", "0,8 — очень грубое"],
];

const tc = { courses: [], groups: [] };  // курсы преподавателя и все группы — для страниц раздела
let flash = "";  // сообщение для следующей страницы раздела («Курс удалён»)

async function loadTeach() {
  [tc.courses, tc.groups] = await Promise.all([
    api("/api/web/teacher/courses"), api("/api/web/teacher/groups")]);
}

function takeFlash() {
  const text = flash;
  flash = "";
  return text ? h("div", { class: "note good", role: "status" }, text) : null;
}

const groupName = (id) => (tc.groups.find((g) => g.id === id) || { name: `группа ${id}` }).name;
const groupsText = (ids) => `${ids.length > 1 ? "группы" : "группа"} ${ids.map(groupName).join(", ")}`;
const courseAudience = (c) => (c && c.group_ids.length
  ? groupsText(c.group_ids) : "все студенты, в том числе в Telegram-боте");

async function showTeach() {
  setNav("teach");
  document.title = "Мои курсы — формирующее оценивание";
  await loadTeach();
  const files = (await api("/api/web/teacher/questions")).filter((r) => r.status === "file");
  const courseRow = (href, title, sub, stat, badge) => h("a", { class: "trow", href },
    h("div", { class: "trow-main" }, h("div", { class: "trow-title" }, title), h("div", { class: "small muted" }, sub)),
    h("div", { class: "small muted trow-stat" }, stat), badge);
  app.replaceChildren(h("div", { class: "stack" },
    hero("Мои курсы",
      "Вопросы живут в курсах; ваши курсы видите только вы. Выберите для курса группы — его " +
      "вопросы увидят только они, а отдельный вопрос можно адресовать другим группам. Курс без " +
      "групп открыт всем студентам, в том числе в Telegram-боте. Статистика, проверка спорных " +
      "ответов и выгрузка оценок — в Telegram-боте.",
      h("a", { class: "btn", href: "#/teach/c/new" }, "+ Новый курс")),
    takeFlash(),
    tc.courses.length ? null : h("div", { class: "note info" }, h("b", {}, "Курсов пока нет"),
      "Создайте курс и выберите группы, затем добавьте вопросы вручную или попросите модель составить черновики."),
    h("div", { class: "table" },
      tc.courses.map((c) => courseRow(`#/teach/c/${c.id}`, c.title, `Видят: ${courseAudience(c)}`,
        `Вопросов: ${c.questions}`,
        h("span", { class: `badge ${c.published ? "good" : ""}` },
          c.published ? `Опубликовано: ${c.published}` : "Нет опубликованных"))),
      courseRow("#/teach/c/file", "Общий курс", "Вопросы из data/questions/ · видят все студенты",
        `Вопросов: ${files.length}`, h("span", { class: "badge" }, "Только просмотр")))));
}

async function showCourseAdmin(id) {
  setNav("teach");
  await loadTeach();
  const course = id === "file" ? null : tc.courses.find((c) => String(c.id) === id);
  if (id !== "file" && !course) throw Object.assign(new Error("Такого курса нет среди ваших."), { status: 404 });
  renderCourseAdmin(course, await api("/api/web/teacher/questions"));
}

function renderCourseAdmin(course, rows) {
  const current = document.querySelector("details.gen");  // перерисовка не закрывает блок
  if (current) gen.open = current.open;
  const items = rows.filter((r) => (course ? r.course_id === course.id : r.status === "file"));
  document.title = `${course ? course.title : "Общий курс"} — мои курсы`;
  const sections = course ? [
    ["draft", "Черновики", "Студенты их не видят, пока вы не опубликуете."],
    ["published", "Опубликованные", `Видны студентам: ${courseAudience(course)} — если у вопроса не выбраны свои группы.`],
  ] : [["file", "Вопросы из файлов курса", "Лежат в data/questions/ — здесь только просмотр и копирование в свой курс."]];
  app.replaceChildren(h("div", { class: "stack" },
    h("a", { class: "back", href: "#/teach" }, "← Мои курсы"),
    h("div", { class: "page-head" },
      h("div", { class: "qhead" },
        h("h1", {}, course ? course.title : "Общий курс"),
        h("div", { class: "meta" }, course ? `Видят: ${courseAudience(course)}` : "Видят все студенты")),
      course ? h("div", { class: "actions" },
        h("a", { class: "btn secondary", href: `#/teach/c/${course.id}/edit` }, "Изменить курс"),
        h("a", { class: "btn", href: `#/teach/c/${course.id}/new` }, "+ Новый вопрос")) : null),
    course && course.description ? h("p", { class: "muted" }, course.description) : null,
    takeFlash(),
    course ? genForm(course, rows) : null,
    gen.notice ? h("div", { class: "note good", role: "status" }, gen.notice) : null,
    course && !items.length ? h("p", { class: "muted" },
      "В курсе пока нет вопросов — добавьте вопрос вручную или составьте черновики с помощью модели.") : null,
    sections.map(([status, title, hint]) => {
      const list = items.filter((r) => r.status === status);
      return list.length ? h("section", { class: "stack" },
        h("div", {},
          h("h2", { class: "section-title" }, `${title} · ${list.length}`),
          h("p", { class: "hint" }, hint)),
        h("div", { class: "table" }, list.map(questionRow))) : null;
    }),
  ));
}

function questionRow(r) {
  const s = STATUS[r.status];
  return h("a", { class: "trow", href: `#/teach/q/${enc(r.id)}` },
    h("div", { class: "trow-main" },
      h("div", { class: "trow-title" }, r.title),
      h("div", { class: "small muted" }, `${r.topic} · ${r.bloom_target} · ${ORIGIN[r.source] || r.source}`,
        r.group_ids.length ? ` · только ${r.group_ids.map(groupName).join(", ")}` : "")),
    h("div", { class: "small muted trow-stat" },
      r.students ? `Отвечали: ${r.students} · попыток ${r.attempts}` : "Ответов пока нет"),
    h("span", { class: `badge ${s.cls}` }, s.text));
}

const gen = { topic: "", count: "3", file: null, busy: false, error: "", started: 0, notice: "", open: false };

function genForm(course, rows) {
  const rerender = () => renderCourseAdmin(course, rows);
  const timer = h("span", {}, "");
  if (gen.busy) {
    const tick = () => {
      if (!gen.busy || !timer.isConnected) return;
      timer.textContent = ` · ${Math.round((Date.now() - gen.started) / 1000)} с`;
      setTimeout(tick, 1000);
    };
    setTimeout(tick, 0);
  }

  async function submit(event) {
    event.preventDefault();
    if (gen.busy) return;
    if (!gen.file && gen.topic.trim().length < 2) {
      gen.error = "Укажите тему или приложите файл лекции.";
      rerender();
      return;
    }
    const form = new FormData();
    form.append("course_id", String(course.id));
    form.append("topic", gen.topic.trim());
    form.append("count", gen.count);
    if (gen.file) form.append("file", gen.file);
    Object.assign(gen, { busy: true, error: "", notice: "", started: Date.now() });
    rerender();
    const page = location.hash;
    try {
      const made = await api("/api/web/teacher/generate", { method: "POST", body: form });
      Object.assign(gen, { topic: "", file: null });
      gen.notice = `Составлено черновиков: ${made.length}. Откройте каждый, проверьте эталон и ` +
        "рубрику и опубликуйте.";
      rows = await api("/api/web/teacher/questions");
    } catch (error) {
      gen.error = error.message;
    } finally {
      gen.busy = false;
      if (location.hash === page) rerender();
    }
  }

  // открыт ли блок — помним сами: перерисовка (выбор файла) не должна его закрывать
  return h("details", {
    class: "panel gen", open: gen.open || gen.busy || gen.error ? true : null,
    ontoggle: (e) => { gen.open = e.target.open; },
  },
    h("summary", {}, "Составить черновики с помощью модели"),
    h("form", { class: "form stack", onsubmit: submit },
      h("div", {},
        h("label", { for: "gen-topic" }, "Тема"),
        h("input", {
          id: "gen-topic", type: "text", maxlength: "120", value: gen.topic, disabled: gen.busy,
          placeholder: "Например: Хеш-таблицы", list: "topics",
          oninput: (e) => { gen.topic = e.target.value; },
        }),
        h("datalist", { id: "topics" }, [...new Set(rows.map((r) => r.topic))].map((t) => h("option", { value: t }))),
        h("p", { class: "hint" }, "Выберите тему курса, чтобы к вопросам подмешивались лекции, загруженные в боте (/lectures).")),
      h("div", {},
        h("span", { class: "label" }, "Лекция (необязательно)"),
        h("div", { class: "file-row" },
          h("input", {
            id: "gen-file", type: "file", accept: ".pdf,.docx,.txt", class: "visually-hidden",
            disabled: gen.busy, onchange: (e) => { gen.file = e.target.files[0] || null; rerender(); },
          }),
          h("label", { for: "gen-file", class: "btn secondary", "aria-disabled": String(gen.busy) },
            gen.file ? "Выбрать другой файл" : "Приложить файл"),
          gen.file
            ? h("span", { class: "file-name" }, `📄 ${gen.file.name}`,
              h("button", { type: "button", class: "link-btn", disabled: gen.busy, onclick: () => { gen.file = null; rerender(); } }, "убрать"))
            : h("span", { class: "muted small" }, "PDF, DOCX или TXT до 10 МБ. Без файла — по Википедии.")),
      ),
      h("div", { class: "form-foot" },
        h("label", { class: "inline" }, "Вопросов: ",
          h("select", { disabled: gen.busy, onchange: (e) => { gen.count = e.target.value; } },
            ["3", "4", "5", "6", "7"].map((n) => h("option", { value: n, selected: n === gen.count }, n)))),
        gen.busy ? h("div", { class: "loading", role: "status" }, h("span", { class: "spinner" }),
          h("span", { class: "muted small" }, "Составляю вопросы — обычно 20–60 секунд", timer)) : null,
        h("button", { class: "btn", type: "submit", disabled: gen.busy }, gen.busy ? "Составляю…" : "Составить черновики")),
      gen.error ? h("p", { class: "error", role: "alert" }, gen.error) : null));
}

/** Флажки групп (selected — массив id, меняется на месте) и добавление новой группы. */
function groupPicker(selected, rerender, ro = false, checks = true) {
  let name = "";
  const error = h("p", { class: "error", role: "alert", hidden: true });
  async function add() {
    if (!name.trim()) return;
    try {
      const g = await api("/api/web/teacher/groups", { method: "POST", body: JSON.stringify({ name: name.trim() }) });
      tc.groups = [...tc.groups, g].sort((a, b) => a.name.localeCompare(b.name, "ru"));
      selected.push(g.id);
      rerender();
    } catch (err) {
      error.textContent = err.message;
      error.hidden = false;
    }
  }
  return h("div", { class: "group-picker" },
    !checks ? null : tc.groups.length
      ? h("div", { class: "checks" }, tc.groups.map((g) => h("label", { class: "check" },
        h("input", {
          type: "checkbox", value: String(g.id), checked: selected.includes(g.id), disabled: ro,
          onchange: (e) => {
            const at = selected.indexOf(g.id);
            if (e.target.checked && at < 0) selected.push(g.id);
            if (!e.target.checked && at >= 0) selected.splice(at, 1);
          },
        }),
        g.name, h("span", { class: "muted small" }, `${g.students} студ.`))))
      : h("p", { class: "small muted" }, "Групп пока нет — добавьте первую."),
    ro ? null : h("div", { class: "add-group" },
      h("input", {
        type: "text", maxlength: "40", placeholder: "Новая группа, например ПС-21", "aria-label": "Название новой группы",
        oninput: (e) => { name = e.target.value; },
        onkeydown: (e) => { if (e.key === "Enter") { e.preventDefault(); add(); } },
      }),
      h("button", { type: "button", class: "btn secondary small-btn", onclick: add }, "+ Группа")),
    error);
}

const cf = { id: null, title: "", description: "", group_ids: [], questions: 0, busy: false, error: "" };

async function showCourseForm(id) {
  setNav("teach");
  await loadTeach();
  const c = id ? tc.courses.find((x) => String(x.id) === id) : null;
  if (id && !c) throw Object.assign(new Error("Такого курса нет среди ваших."), { status: 404 });
  Object.assign(cf, {
    id: c ? c.id : null, title: c ? c.title : "", description: c ? c.description : "",
    group_ids: c ? [...c.group_ids] : [], questions: c ? c.questions : 0, busy: false, error: "",
  });
  renderCourseForm();
}

function renderCourseForm() {
  document.title = `${cf.id ? cf.title : "Новый курс"} — мои курсы`;
  const back = cf.id ? `#/teach/c/${cf.id}` : "#/teach";

  async function submit(event) {
    event.preventDefault();
    if (cf.busy) return;
    Object.assign(cf, { busy: true, error: "" });
    renderCourseForm();
    try {
      const body = JSON.stringify({ title: cf.title, description: cf.description, group_ids: cf.group_ids });
      const saved = cf.id
        ? await api(`/api/web/teacher/courses/${cf.id}`, { method: "PUT", body })
        : await api("/api/web/teacher/courses", { method: "POST", body });
      flash = cf.id ? "Курс сохранён." : "Курс создан — добавьте в него вопросы.";
      location.hash = `#/teach/c/${saved.id}`;
      return;
    } catch (error) {
      cf.error = error.message;
    }
    cf.busy = false;
    renderCourseForm();
  }

  async function remove() {
    if (!confirm(`Удалить курс «${cf.title}»?`)) return;
    try {
      await api(`/api/web/teacher/courses/${cf.id}`, { method: "DELETE" });
      flash = `Курс «${cf.title}» удалён.`;
      location.hash = "#/teach";
    } catch (error) {
      cf.error = error.message;
      renderCourseForm();
    }
  }

  app.replaceChildren(h("div", { class: "stack" },
    h("a", { class: "back", href: back }, cf.id ? `← ${cf.title}` : "← Мои курсы"),
    h("h1", {}, cf.id ? "Настройки курса" : "Новый курс"),
    h("form", { class: "panel form stack", onsubmit: submit },
      h("div", {},
        h("label", { for: "c-title" }, "Название"),
        h("input", {
          id: "c-title", type: "text", value: cf.title, required: true, maxlength: "120", disabled: cf.busy,
          placeholder: "Например: Алгоритмы и структуры данных, весна", oninput: (e) => { cf.title = e.target.value; },
        })),
      h("div", {},
        h("label", { for: "c-desc" }, "Описание (необязательно)"),
        (() => {
          const area = h("textarea", {
            id: "c-desc", class: "short", maxlength: "2000", disabled: cf.busy,
            placeholder: "Что изучаем, сроки — студенты увидят это над вопросами курса",
            oninput: (e) => { cf.description = e.target.value; },
          });
          area.value = cf.description;
          return area;
        })()),
      h("div", {},
        h("span", { class: "label" }, "Кому видны вопросы курса"),
        groupPicker(cf.group_ids, renderCourseForm, cf.busy),
        h("p", { class: "hint" },
          "Не отмечено ни одной группы — вопросы видят все студенты, в том числе в Telegram-боте. " +
          "Отдельному вопросу можно выбрать свои группы в его редакторе.")),
      h("div", { class: "actions" },
        h("button", { class: "btn", type: "submit", disabled: cf.busy },
          cf.busy ? "Сохраняю…" : cf.id ? "Сохранить" : "Создать курс"),
        h("a", { class: "btn secondary", href: back }, "Отмена"),
        cf.id && !cf.questions ? h("button", { class: "btn danger", type: "button", disabled: cf.busy, onclick: remove }, "Удалить курс") : null),
      cf.id && cf.questions ? h("p", { class: "hint" }, "Курс с вопросами удалить нельзя.") : null,
      cf.error ? h("p", { class: "error", role: "alert" }, cf.error) : null)));
  if (!cf.id && !cf.busy) queueMicrotask(() => document.getElementById("c-title")?.focus());
}

// ------------------------------------------------------------------ преподаватель: группы (D5-12)

async function showGroups() {
  setNav("groups");
  document.title = "Учебные группы — формирующее оценивание";
  await loadTeach();
  app.replaceChildren(h("div", { class: "stack" },
    hero("Учебные группы",
      "Список групп общий для всех преподавателей. Студент выбирает свою группу при регистрации " +
      "или в профиле. Курсы и отдельные вопросы можно адресовать группам."),
    takeFlash(),
    h("section", { class: "panel form stack" },
      h("h2", {}, "Добавить группу"),
      groupPicker([], showGroups, false, false)),
    tc.groups.length ? h("div", { class: "table" }, tc.groups.map((g) => h("a", { class: "trow", href: `#/groups/${g.id}` },
      h("div", { class: "trow-main" }, h("div", { class: "trow-title" }, g.name)),
      h("div", { class: "small muted trow-stat" }, ""),
      h("span", { class: `badge ${g.students ? "accent" : ""}` }, `Студентов: ${g.students}`)))) : null));
}

async function showGroup(id) {
  setNav("groups");
  const g = await api(`/api/web/teacher/groups/${enc(id)}`);
  document.title = `${g.name} — учебные группы`;
  const error = h("p", { class: "error", role: "alert", hidden: true });
  const day = (iso) => (iso ? new Date(iso).toLocaleDateString("ru-RU", { day: "numeric", month: "short" }) : "—");
  app.replaceChildren(h("div", { class: "stack" },
    h("a", { class: "back", href: "#/groups" }, "← Учебные группы"),
    h("div", { class: "qhead" },
      h("h1", {}, g.name),
      h("div", { class: "meta" }, `Студентов: ${g.students} · ответы на общий курс и ваши курсы`)),
    g.students_list.length ? h("div", { class: "table-wrap" }, h("table", { class: "roster" },
      h("thead", {}, h("tr", {},
        h("th", { scope: "col" }, "Студент"), h("th", { scope: "col" }, "Вопросов"),
        h("th", { scope: "col" }, "Попыток"), h("th", { scope: "col" }, "Средний балл"),
        h("th", { scope: "col" }, "Последний ответ"))),
      h("tbody", {}, g.students_list.map((s) => h("tr", {},
        h("td", {}, h("div", { class: "trow-title" }, s.full_name || "Без имени"), h("div", { class: "small muted" }, s.login)),
        h("td", {}, String(s.questions)), h("td", {}, String(s.attempts)),
        h("td", {}, s.avg_score === null ? "—" : fmt(s.avg_score)),
        h("td", {}, day(s.last_at)))))))
      : h("div", { class: "note info" }, h("b", {}, "В группе пока нет студентов"),
        "Студенты выбирают группу при регистрации или в профиле."),
    g.students ? null : h("div", { class: "actions" },
      h("button", {
        class: "btn danger", type: "button",
        onclick: async () => {
          if (!confirm(`Удалить группу «${g.name}»?`)) return;
          try {
            await api(`/api/web/teacher/groups/${g.id}`, { method: "DELETE" });
            flash = `Группа «${g.name}» удалена.`;
            location.hash = "#/groups";
          } catch (err) {
            error.textContent = err.message;
            error.hidden = false;
          }
        },
      }, "Удалить группу")),
    error));
}

// ------------------------------------------------------------------ преподаватель: редактор вопроса

const ed = { id: null, row: null, d: null, audience: "course", topics: [], busy: false, error: "", notice: "" };
let pendingCopy = null;  // «Сделать копию» → редактор нового вопроса с этими данными

function emptyQuestion() {
  return {
    course_id: null, group_ids: [], title: "", topic: "", question: "", requirements: [], bloom_target: "понимание",
    material: "", reference_answer: "", concepts: [{ id: "c1", name: "", description: "" }],
    relations: [], misconceptions: [],
  };
}

/** Форма редактора из ответа сервера (вопрос + курс и группы). */
function toForm(detail) {
  const q = detail.data;
  return {
    course_id: detail.course_id, group_ids: [...detail.group_ids], title: q.title, topic: q.topic, question: q.question, requirements: [...q.requirements],
    bloom_target: q.bloom_target, material: q.material, reference_answer: q.reference_answer,
    concepts: q.concepts.map((c) => ({ id: c.id, name: c.name, description: c.description })),
    relations: q.relations.map((r) => ({ source: r.source, label: r.label, target: r.target })),
    misconceptions: q.misconceptions.map((m) => ({ id: m.id, text: m.text, severity: String(m.severity) })),
  };
}

function nextId(prefix, items) {
  let n = 1;
  while (items.some((x) => x.id === `${prefix}${n}`)) n++;
  return `${prefix}${n}`;
}

async function showEditor(id, courseId = null) {
  setNav("teach");
  await loadTeach();
  const rows = await api("/api/web/teacher/questions");
  Object.assign(ed, { topics: [...new Set(rows.map((r) => r.topic))], busy: false, error: "", notice: "" });
  if (id) {
    const q = await api(`/api/web/teacher/questions/${enc(id)}`);
    Object.assign(ed, { id, row: q, d: toForm(q) });
  } else {
    Object.assign(ed, { id: null, row: null, d: pendingCopy || emptyQuestion() });
    if (pendingCopy) ed.notice = "Это копия — выберите курс, измените, что нужно, и сохраните как новый черновик.";
    pendingCopy = null;
    const own = tc.courses.some((c) => c.id === ed.d.course_id);
    ed.d.course_id = courseId ? Number(courseId) : own ? ed.d.course_id : (tc.courses[0] || {}).id || null;
  }
  ed.audience = ed.d.group_ids.length ? "groups" : "course";
  renderEditor();
}

function courseBack() {
  const course = tc.courses.find((c) => c.id === (ed.row ? ed.row.course_id : ed.d.course_id));
  return course ? { href: `#/teach/c/${course.id}`, label: course.title }
    : ed.row && ed.row.status === "file" ? { href: "#/teach/c/file", label: "Общий курс" }
      : { href: "#/teach", label: "Мои курсы" };
}

/** Курс вопроса и кому его показывать (D5-12). Адресатов можно менять и у вопроса с ответами. */
function audienceBlock(row, locked) {
  const d = ed.d;
  if (row && row.status === "file") {
    return h("section", { class: "panel form stack" },
      h("h2", {}, "Курс"),
      h("p", { class: "muted" }, "Вопрос общего курса из data/questions/ — его видят все студенты. " +
        "Чтобы адресовать его группам, сделайте копию в свой курс."));
  }
  const course = tc.courses.find((c) => c.id === d.course_id);
  const radio = (value, label) => h("label", { class: "radio" },
    h("input", {
      type: "radio", name: "audience", value, checked: ed.audience === value, disabled: ed.busy,
      onchange: () => { ed.audience = value; renderEditor(); },
    }), label);
  return h("section", { class: "panel form stack" },
    h("h2", {}, "Курс и кому показывать"),
    h("div", {},
      h("label", { for: "f-course" }, "Курс"),
      h("select", {
        id: "f-course", disabled: locked || ed.busy,
        onchange: (e) => { d.course_id = Number(e.target.value); renderEditor(); },
      }, tc.courses.map((c) => h("option", { value: String(c.id), selected: c.id === d.course_id }, c.title)))),
    h("fieldset", { class: "roles audience" },
      h("legend", {}, "Кому показывать"),
      radio("course", `Как у курса: ${courseAudience(course)}`),
      radio("groups", "Только выбранным группам")),
    ed.audience === "groups" ? groupPicker(d.group_ids, () => renderEditor(), ed.busy) : null,
    h("p", { class: "hint" }, "Адресатов можно менять и после ответов студентов — рубрика от этого не меняется. " +
      "Вопрос не для всех в Telegram-боте не показывается: там группа студента неизвестна."),
    locked ? h("div", { class: "actions" },
      h("button", { class: "btn secondary", type: "button", disabled: ed.busy, onclick: () => act("audience") },
        "Сохранить, кому показывать")) : null);
}

function renderEditor(focus = null) {
  const d = ed.d;
  const row = ed.row;
  const ro = Boolean(row && !row.editable) || ed.busy;
  const locked = Boolean(row && !row.editable);
  document.title = `${ed.id ? d.title || "Вопрос" : "Новый вопрос"} — мои курсы`;

  const field = (label, key, { area = false, hint = null, cls = "", ...attrs } = {}) => {
    const id = `f-${key}`;
    const value = key === "requirements" ? d.requirements.join("\n") : d[key];
    const control = area
      ? h("textarea", { id, class: cls, disabled: ro, oninput: (e) => setField(key, e.target.value), ...attrs })
      : h("input", { id, type: "text", value, disabled: ro, oninput: (e) => setField(key, e.target.value), ...attrs });
    if (area) control.value = value;
    return h("div", {}, h("label", { for: id }, label), control, hint ? h("p", { class: "hint" }, hint) : null);
  };

  if (!ed.row && !tc.courses.length) {
    app.replaceChildren(h("div", { class: "stack" },
      h("a", { class: "back", href: "#/teach" }, "← Мои курсы"),
      h("h1", {}, "Новый вопрос"),
      h("div", { class: "note info" }, h("b", {}, "Сначала создайте курс"),
        "Вопросы живут в курсах: курс определяет, каким группам они видны. ",
        h("a", { href: "#/teach/c/new" }, "Создать курс"))));
    return;
  }
  const back = courseBack();
  app.replaceChildren(h("div", { class: "stack" },
    h("a", { class: "back", href: back.href }, `← ${back.label}`),
    h("div", { class: "page-head" },
      h("div", { class: "qhead" },
        h("h1", {}, ed.id ? d.title || "Без названия" : "Новый вопрос"),
        row ? h("div", { class: "meta" },
          h("span", { class: `badge ${STATUS[row.status].cls}` }, STATUS[row.status].text),
          ` · ${ORIGIN[row.source] || row.source}`,
          row.students ? ` · отвечали ${row.students} студ., попыток ${row.attempts}` : "") : null)),
    locked ? h("div", { class: "note info" },
      h("b", {}, row.status === "file" ? "Вопрос из файла курса" : "На вопрос уже отвечали студенты"),
      row.status === "file"
        ? "Он хранится в data/questions/ и правится в YAML. Можно сделать копию и изменить её."
        : "Их попытки оценены по этой рубрике, поэтому менять, снимать и удалять вопрос нельзя. " +
          "Сделайте копию, исправьте её и опубликуйте.") : null,
    ed.notice ? h("div", { class: "note good", role: "status" }, ed.notice) : null,

    h("form", { class: "stack", onsubmit: (e) => { e.preventDefault(); act("save"); } },
      audienceBlock(row, locked),
      h("section", { class: "panel form stack" },
        h("h2", {}, "Вопрос"),
        h("div", { class: "cols" },
          field("Название", "title", { maxlength: "40", required: true, hint: "Коротко, до 40 символов — так вопрос выглядит в списке и на кнопке в боте." }),
          field("Тема", "topic", { maxlength: "120", required: true, list: "ed-topics", hint: "Тема курса: по ней к проверке подмешиваются лекции из бота." })),
        h("datalist", { id: "ed-topics" }, ed.topics.map((t) => h("option", { value: t }))),
        h("div", {},
          h("label", { for: "f-bloom" }, "Ожидаемый уровень по Блуму"),
          h("select", { id: "f-bloom", disabled: ro, onchange: (e) => setField("bloom_target", e.target.value) },
            BLOOM.map((b) => h("option", { value: b, selected: b === d.bloom_target }, b))),
          h("p", { class: "hint" }, "Ниже «применения» критерий «Применение» не учитывается.")),
        field("Текст вопроса", "question", { area: true, cls: "short", required: true }),
        field("Что нужно написать в ответе", "requirements", {
          area: true, cls: "short", hint: "Каждый пункт с новой строки. Студент видит эти пункты, оценщик проверяет ответ по ним.",
        })),
      h("section", { class: "panel form stack" },
        h("h2", {}, "Эталон и материал"),
        field("Эталонный ответ", "reference_answer", { area: true, cls: "short", required: true, hint: "Студент увидит его, когда закончит вопрос." }),
        field("Материал", "material", { area: true, hint: "Фрагмент лекции, на который опирается проверка: за то, чего здесь нет, балл не снижается. Пусто — опора на эталон." })),
      h("section", { class: "panel form stack" },
        h("h2", {}, "Рубрика"),
        conceptsEditor(ro),
        relationsEditor(ro),
        misconceptionsEditor(ro)),
      editorActions(row, locked),
      ed.error ? h("p", { class: "error", role: "alert" }, ed.error) : null,
    ),
  ));
  if (focus) queueMicrotask(() => document.querySelector(focus)?.focus());
}

function setField(key, value) {
  if (key === "requirements") ed.d.requirements = value.split("\n");
  else ed.d[key] = value;
}

function rubricBlock(title, hint, rows, addLabel, onAdd, ro) {
  return h("div", { class: "rubric" },
    h("h3", {}, title),
    h("p", { class: "hint" }, hint),
    rows.length ? h("div", { class: "rows" }, rows) : h("p", { class: "small muted" }, "Пока пусто."),
    ro ? null : h("button", { type: "button", class: "btn secondary small-btn", onclick: onAdd }, addLabel));
}

function removeButton(label, onclick, ro) {
  return ro ? null : h("button", { type: "button", class: "icon-btn", "aria-label": label, title: label, onclick }, "✕");
}

function conceptsEditor(ro) {
  const d = ed.d;
  return rubricBlock("Понятия",
    "Что должно быть раскрыто в ответе — обычно 3–6 понятий. По ним считается полнота и строится карта понятий.",
    d.concepts.map((c, i) => h("div", { class: "row row-concept" },
      h("input", {
        type: "text", value: c.name, placeholder: "Понятие", maxlength: "200", disabled: ro,
        "aria-label": `Понятие ${i + 1}: название`, "data-concept-name": c.id,
        oninput: (e) => {
          c.name = e.target.value;  // подписи в связях — без перерисовки, чтобы не терять фокус
          for (const o of document.querySelectorAll(`option[data-concept="${c.id}"]`)) o.textContent = c.name || c.id;
        },
      }),
      h("input", {
        type: "text", value: c.description, placeholder: "Что именно студент должен объяснить", maxlength: "2000",
        disabled: ro, "aria-label": `Понятие ${i + 1}: описание`, oninput: (e) => { c.description = e.target.value; },
      }),
      removeButton(`Удалить понятие ${c.name || i + 1}`, () => {
        d.concepts.splice(i, 1);
        d.relations = d.relations.filter((r) => r.source !== c.id && r.target !== c.id);
        renderEditor();
      }, ro))),
    "+ Понятие",
    () => {
      const id = nextId("c", d.concepts);
      d.concepts.push({ id, name: "", description: "" });
      renderEditor(`[data-concept-name="${id}"]`);
    }, ro);
}

function conceptSelect(value, label, onchange, ro) {
  return h("select", { "aria-label": label, disabled: ro, onchange: (e) => onchange(e.target.value) },
    ed.d.concepts.map((c) => h("option", { value: c.id, selected: c.id === value, "data-concept": c.id }, c.name || c.id)));
}

function relationsEditor(ro) {
  const d = ed.d;
  return rubricBlock("Связи между понятиями",
    "Причинно-следственные связи, которые студент должен объяснить: «хеш-функция → определяет → индекс». По ним считается логичность.",
    d.relations.map((r, i) => h("div", { class: "row row-relation" },
      conceptSelect(r.source, `Связь ${i + 1}: от какого понятия`, (v) => { r.source = v; }, ro),
      h("input", {
        type: "text", value: r.label, placeholder: "как связаны", maxlength: "200", disabled: ro,
        "aria-label": `Связь ${i + 1}: подпись`, "data-relation": i, oninput: (e) => { r.label = e.target.value; },
      }),
      conceptSelect(r.target, `Связь ${i + 1}: к какому понятию`, (v) => { r.target = v; }, ro),
      removeButton(`Удалить связь ${i + 1}`, () => { d.relations.splice(i, 1); renderEditor(); }, ro))),
    "+ Связь",
    () => {
      if (d.concepts.length < 2) { ed.error = "Для связи нужны хотя бы два понятия."; renderEditor(); return; }
      d.relations.push({ source: d.concepts[0].id, label: "", target: d.concepts[1].id });
      renderEditor(`[data-relation="${d.relations.length - 1}"]`);
    }, ro);
}

function misconceptionsEditor(ro) {
  const d = ed.d;
  return rubricBlock("Типичные заблуждения",
    "Ошибки, которые часто встречаются в ответах. Найденное заблуждение снижает балл; грубое (от 0,5) отправляет ответ вам на проверку.",
    d.misconceptions.map((m, i) => h("div", { class: "row row-misconception" },
      h("input", {
        type: "text", value: m.text, placeholder: "Например: поиск в хеш-таблице всегда O(1)", maxlength: "2000",
        disabled: ro, "aria-label": `Заблуждение ${i + 1}`, "data-misconception": m.id,
        oninput: (e) => { m.text = e.target.value; },
      }),
      h("select", { "aria-label": `Заблуждение ${i + 1}: тяжесть`, disabled: ro, onchange: (e) => { m.severity = e.target.value; } },
        SEVERITY.map(([v, label]) => h("option", { value: v, selected: Number(v) === Number(m.severity) }, label))),
      removeButton(`Удалить заблуждение ${i + 1}`, () => { d.misconceptions.splice(i, 1); renderEditor(); }, ro))),
    "+ Заблуждение",
    () => {
      const id = nextId("m", d.misconceptions);
      d.misconceptions.push({ id, text: "", severity: "0.5" });
      renderEditor(`[data-misconception="${id}"]`);
    }, ro);
}

function editorActions(row, locked) {
  const busy = ed.busy;
  const buttons = [];
  if (!locked) {
    buttons.push(h("button", { class: "btn", type: "submit", disabled: busy },
      busy ? "Сохраняю…" : row ? "Сохранить" : "Сохранить черновик"));
    if (!row || row.status === "draft") {
      buttons.push(h("button", { class: "btn secondary", type: "button", disabled: busy, onclick: () => act("publish") },
        "Сохранить и опубликовать"));
    } else if (row.status === "published") {
      buttons.push(h("button", { class: "btn secondary", type: "button", disabled: busy, onclick: () => act("unpublish") },
        "Снять с публикации"));
    }
  }
  if (row && row.status === "published") {
    buttons.push(h("a", { class: "btn secondary", href: `#/q/${enc(row.id)}` }, "Пройти как студент"));
  }
  if (row) {
    buttons.push(h("button", {
      class: "btn secondary", type: "button", disabled: busy,
      onclick: () => {
        pendingCopy = JSON.parse(JSON.stringify(ed.d));
        pendingCopy.title = `${pendingCopy.title} (копия)`.slice(0, 40);
        if (ed.audience === "course") pendingCopy.group_ids = [];
        location.hash = "#/teach/new";
      },
    }, "Сделать копию"));
  }
  if (row && !locked) {
    buttons.push(h("button", { class: "btn danger", type: "button", disabled: busy, onclick: removeQuestion }, "Удалить"));
  }
  return h("div", { class: "actions sticky-actions" }, buttons);
}

function audienceIds() {
  if (ed.audience === "course") return [];
  if (!ed.d.group_ids.length) {
    throw new Error("Отметьте хотя бы одну группу или выберите «Как у курса».");
  }
  return ed.d.group_ids;
}

function payload() {
  const d = ed.d;
  return JSON.stringify({
    ...d,
    group_ids: audienceIds(),
    misconceptions: d.misconceptions.map((m) => ({ ...m, severity: Number(m.severity) })),
  });
}

function audienceNotice() {
  const ids = ed.row.group_ids;
  return ids.length ? groupsText(ids)
    : courseAudience(tc.courses.find((c) => c.id === ed.row.course_id));
}

async function saveQuestion() {
  const q = ed.id
    ? await api(`/api/web/teacher/questions/${enc(ed.id)}`, { method: "PUT", body: payload() })
    : await api("/api/web/teacher/questions", { method: "POST", body: payload() });
  Object.assign(ed, { id: q.id, row: q, d: toForm(q) });
  history.replaceState(null, "", `#/teach/q/${enc(q.id)}`);  // без hashchange — остаёмся в редакторе
}

async function act(kind) {
  if (ed.busy) return;
  Object.assign(ed, { busy: true, error: "", notice: "" });
  renderEditor();
  try {
    if (kind === "save") {
      await saveQuestion();
      ed.notice = ed.row.status === "published" ? `Сохранено. Вопрос видят: ${audienceNotice()}.`
        : "Черновик сохранён. Студенты увидят вопрос после публикации.";
    } else if (kind === "publish") {
      await saveQuestion();
      ed.row = await api(`/api/web/teacher/questions/${enc(ed.id)}/publish`, { method: "POST" });
      ed.notice = `Опубликовано. Вопрос видят: ${audienceNotice()}.`;
    } else if (kind === "unpublish") {
      ed.row = await api(`/api/web/teacher/questions/${enc(ed.id)}/unpublish`, { method: "POST" });
      ed.notice = "Снято с публикации — вопрос снова черновик.";
    } else if (kind === "audience") {
      const body = JSON.stringify({ group_ids: audienceIds() });
      ed.row = await api(`/api/web/teacher/questions/${enc(ed.id)}/groups`, { method: "PUT", body });
      ed.d.group_ids = [...ed.row.group_ids];
      ed.notice = `Сохранено. Вопрос видят: ${audienceNotice()}.`;
    }
  } catch (error) {
    ed.error = error.message;
  } finally {
    ed.busy = false;
    renderEditor();
  }
}

async function removeQuestion() {
  if (!confirm(`Удалить вопрос «${ed.d.title}»? Это нельзя отменить.`)) return;
  try {
    await api(`/api/web/teacher/questions/${enc(ed.id)}`, { method: "DELETE" });
    flash = `Вопрос «${ed.d.title}» удалён.`;
    location.hash = courseBack().href;
  } catch (error) {
    ed.error = error.message;
    renderEditor();
  }
}

// ------------------------------------------------------------------ маршрутизация

// Переходы нумеруются: страница, которая загрузилась позже следующей, не должна остаться
// на экране (быстрый клик по разделам, пока грузится прошлый).
let routeSeq = 0;
let routeDone = 0;

async function route() {
  const hash = location.hash || "#/";
  const seq = ++routeSeq;
  let m;
  if (!me) { showLogin(); return; }
  try {
    if (hash === "#/profile") {
      await showProfile();
    } else if (hash === "#/teach") {
      await showTeach();
    } else if (hash === "#/teach/new") {
      await showEditor(null);
    } else if (hash === "#/teach/c/new") {
      await showCourseForm(null);
    } else if ((m = hash.match(/^#\/teach\/c\/(\d+|file)$/))) {
      await showCourseAdmin(m[1]);
    } else if ((m = hash.match(/^#\/teach\/c\/(\d+)\/edit$/))) {
      await showCourseForm(m[1]);
    } else if ((m = hash.match(/^#\/teach\/c\/(\d+)\/new$/))) {
      await showEditor(null, m[1]);
    } else if ((m = hash.match(/^#\/teach\/q\/([^/]+)$/))) {
      await showEditor(decodeURIComponent(m[1]));
    } else if (hash === "#/groups") {
      await showGroups();
    } else if ((m = hash.match(/^#\/groups\/(\d+)$/))) {
      await showGroup(m[1]);
    } else if ((m = hash.match(/^#\/q\/([^/]+)$/))) {
      setNav("course");
      await showQuestion(`/api/web/questions/${enc(decodeURIComponent(m[1]))}`,
        { href: "#/", label: "Вопросы курса" });
    } else if ((m = hash.match(/^#\/practice\/(\d+)\/q\/(\d+)$/))) {
      setNav("practice");
      const set = await api(`/api/web/practice/${m[1]}`);
      await showQuestion(`/api/web/practice/${m[1]}/questions/${m[2]}`,
        { href: `#/practice/${m[1]}`, label: set.topic }, set);
    } else if ((m = hash.match(/^#\/practice\/(\d+)$/))) {
      await showSet(m[1]);
    } else if (hash === "#/practice") {
      await showPractice();
    } else {
      await showCourse();
    }
  } catch (error) {
    if (error.status === 401) {  // сессия истекла или выход в другой вкладке
      me = null;
      renderUser();
      showLogin();
      return;
    }
    errorPage(error);
  }
  if (seq < routeDone) { route(); return; }  // устаревший переход дорисовался поверх нового
  routeDone = seq;
  window.scrollTo(0, 0);
}

function errorPage(error) {
  app.replaceChildren(h("div", { class: "panel stack" },
    h("h2", {}, error.status === 404 ? "Не нашёл такую страницу"
      : error.status === 403 ? "Нет доступа" : "Не удалось загрузить страницу"),
    h("p", { class: "muted" }, error.message),
    h("a", { href: "#/" }, "← На главную")));
}

async function boot() {
  try {
    me = await api("/api/web/auth/me");
  } catch (error) {
    me = null;
    if (error.status !== 401) {  // например, 503 — нет базы
      renderUser();
      errorPage(error);
      return;
    }
  }
  renderUser();
  route();
}

window.addEventListener("hashchange", route);
boot();
