// Веб-интерфейс студента (D5-9). Без сборки и зависимостей.
// Весь текст от сервера (ответ студента, разбор модели) вставляется только через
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
  const response = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    credentials: "same-origin",
    ...options,
  });
  let data = null;
  try { data = await response.json(); } catch { /* пустой ответ */ }
  if (!response.ok) {
    let message = `Ошибка ${response.status}`;
    if (data && typeof data.detail === "string") message = data.detail;
    else if (response.status === 422) message = "Ответ не принят: проверьте длину текста.";
    const error = new Error(message);
    error.status = response.status;
    throw error;
  }
  return data;
}

const fmt = (x, digits = 0) => Number(x).toFixed(digits);
const signed = (x, digits = 0) => (x > 0 ? "+" : x < 0 ? "−" : "±") + Math.abs(x).toFixed(digits);
const trendClass = (x) => (x > 0 ? "up" : x < 0 ? "down" : "");

function progressBadge(progress) {
  if (!progress) return h("span", { class: "badge" }, "Не начат");
  if (progress.final) {
    const cls = progress.grade5 >= 4 ? "good" : progress.grade5 === 3 ? "warn" : "bad";
    return h("span", { class: `badge ${cls}` }, `Пройден · оценка ${progress.grade5}`);
  }
  return h("span", { class: "badge accent" },
    `Попытка ${progress.attempts} из ${progress.max_attempts} · оценка ${progress.grade5}`);
}

// ------------------------------------------------------------------ список вопросов

async function showList() {
  document.title = "Формирующее оценивание";
  const questions = await api("/api/web/questions");
  app.replaceChildren(
    h("h1", {}, "Вопросы"),
    h("p", { class: "intro muted" },
      "Ответьте своими словами. Система разберёт ответ по критериям, покажет, какие " +
      "понятия раскрыты, и подскажет, что перечитать. На вопрос — до трёх попыток; " +
      "эталонный ответ откроется, когда попытки закончатся или ответ будет полным."),
    h("div", { class: "grid" }, questions.map((q) =>
      h("a", { class: "qcard", href: `#/q/${encodeURIComponent(q.id)}` },
        h("div", { class: "meta" }, `${q.topic} · уровень: ${q.bloom_target}`),
        h("h2", {}, q.title),
        h("p", { class: "preview" }, q.question),
        h("div", { class: "footer" }, progressBadge(q.progress)),
      ))),
  );
}

// ------------------------------------------------------------------ вопрос

const view = { state: null, selected: 0, draft: "", busy: false, error: "" };

async function showQuestion(id) {
  view.state = await api(`/api/web/questions/${encodeURIComponent(id)}`);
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
    h("a", { class: "back", href: "#/" }, "← Все вопросы"),
    h("div", { class: "qhead" },
      h("h1", {}, q.title),
      h("div", { class: "meta" }, `${q.topic} · ожидаемый уровень по Блуму: ${q.bloom_target}`)),
    h("section", { class: "panel" }, h("p", { class: "question-text" }, q.question)),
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
      h("h2", {}, "Перечитайте в лекции"),
      h("ul", { class: "list" }, a.reread.map((r) =>
        h("li", {},
          h("div", { class: "small muted" },
            (r.about.length > 1 ? "Понятия: " : "Понятие: ") + r.about.join(", ") +
              (r.source ? ` · из лекции «${r.source}»` : "")),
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
  const textarea = h("textarea", {
    id: "answer", name: "answer", maxlength: "20000", required: true,
    placeholder: "Объясните своими словами…",
    oninput: (e) => { view.draft = e.target.value; counter.textContent = `${view.draft.length} симв.`; },
    onkeydown: (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) submit(); },
  });
  textarea.value = view.draft;
  const counter = h("span", { class: "small muted" }, `${view.draft.length} симв.`);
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
      view.state = await api(`/api/web/questions/${encodeURIComponent(s.question.id)}/answer`, {
        method: "POST", body: JSON.stringify({ answer: view.draft, cycle: s.cycle }),
      });
      view.selected = view.state.attempts.length;
      view.draft = lastAnswer();
    } catch (error) {
      view.error = error.message;
      if (error.status === 409) {  // страница устарела — подтянем актуальное состояние
        view.state = await api(`/api/web/questions/${encodeURIComponent(s.question.id)}`);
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
      h("a", { class: "btn secondary", href: "#/" }, "К другим вопросам")),
  );
}

// ------------------------------------------------------------------ маршрутизация

async function route() {
  const match = location.hash.match(/^#\/q\/(.+)$/);
  try {
    if (match) await showQuestion(decodeURIComponent(match[1]));
    else await showList();
  } catch (error) {
    app.replaceChildren(h("div", { class: "panel stack" },
      h("h2", {}, error.status === 404 ? "Не нашёл такой вопрос" : "Не удалось загрузить страницу"),
      h("p", { class: "muted" }, error.message),
      h("a", { href: "#/" }, "← К списку вопросов")));
  }
  window.scrollTo(0, 0);
}

window.addEventListener("hashchange", route);
route();
