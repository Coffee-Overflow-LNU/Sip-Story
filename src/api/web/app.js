/* Sip-Story — клієнт прототипу. Без збирання: звичайний JavaScript, маршрути через #hash.
   У цільовій системі — React SPA (розділ 4 SRS). */
"use strict";

const API = "/api/v1";
const state = { token: null, user: null, dict: null };
const view = document.getElementById("view");

/* ---------- утиліти ---------- */
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const uuid = () => (crypto.randomUUID ? crypto.randomUUID() : String(Date.now()) + Math.random());
const stars = (n) => "★".repeat(n) + "☆".repeat(5 - n);
const coverClass = (genre) => `cover-${genre}`;

function toast(message, code) {
  const el = document.getElementById("toast");
  el.innerHTML = esc(message) + (code ? ` <code>${esc(code)}</code>` : "");
  el.classList.add("show");
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => el.classList.remove("show"), 4200);
}

class ApiError extends Error {
  constructor(problem) {
    super(problem.detail || problem.title || "Помилка");
    this.problem = problem;
  }
}

/* Обгортка fetch: додає токен, один раз пробує оновити його через refresh-cookie,
   перетворює application/problem+json на ApiError. */
async function api(path, { method = "GET", body, headers = {}, form, retry = true } = {}) {
  const opts = { method, headers: { ...headers }, credentials: "same-origin" };
  if (state.token) opts.headers.Authorization = `Bearer ${state.token}`;
  if (form) opts.body = form;
  else if (body !== undefined) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  const res = await fetch(API + path, opts);
  if (res.status === 401 && retry && state.token && !path.startsWith("/auth/")) {
    if (await refreshSession()) return api(path, { method, body, headers, form, retry: false });
  }
  if (res.status === 204) return { data: null, res };
  const isJson = (res.headers.get("content-type") || "").includes("json");
  const data = isJson ? await res.json() : null;
  if (!res.ok) throw new ApiError(data || { title: `HTTP ${res.status}`, status: res.status });
  return { data, res };
}

function showError(err) {
  if (err instanceof ApiError) {
    const p = err.problem;
    const fieldMsgs = (p.errors || []).map((e) => e.message).join("; ");
    toast(`${p.title}${p.detail ? ": " + p.detail : ""}${fieldMsgs ? " — " + fieldMsgs : ""}`, p.code);
  } else {
    console.error(err);
    toast("Не вдалося зв'язатися з сервером");
  }
}

/* ---------- сесія ---------- */
function setSession(data) {
  state.token = data ? data.accessToken : null;
  state.user = data ? data.user : null;
  renderUser();
}

async function refreshSession() {
  try {
    const res = await fetch(`${API}/auth/refresh`, { method: "POST", credentials: "same-origin" });
    if (!res.ok) { setSession(null); return false; }
    setSession(await res.json());
    return true;
  } catch { return false; }
}

function renderUser() {
  const chip = $("#user-chip");
  const link = $("#login-link");
  if (state.user) {
    chip.hidden = false;
    link.hidden = true;
    chip.innerHTML = `${esc(state.user.displayName)} <button id="logout">Вийти</button>`;
    $("#logout").onclick = async () => {
      await fetch(`${API}/auth/logout`, { method: "POST", credentials: "same-origin" });
      setSession(null);
      location.hash = "#/";
    };
  } else {
    chip.hidden = true;
    link.hidden = false;
  }
  $$("[data-auth]").forEach((a) => (a.hidden = !state.user));
  $$("[data-role]").forEach((a) => (a.hidden = !(state.user && state.user.roles.includes(a.dataset.role))));
}

function requireLogin() {
  if (state.user) return true;
  view.innerHTML = `<div class="card empty"><h2>Потрібно увійти</h2>
    <p>Ця сторінка доступна після входу.</p><a class="btn" href="#/login">Увійти</a></div>`;
  return false;
}

async function dict() {
  if (!state.dict) state.dict = (await api("/dictionaries")).data;
  return state.dict;
}
const nameOf = (list, id) => (list.find((x) => x.id === id) || { name: id }).name;

/* ---------- сторінки ---------- */
const routes = {
  "": pageCatalog,
  book: pageBook,
  search: pageSearch,
  map: pageMap,
  shelves: pageShelves,
  files: pageFiles,
  login: pageLogin,
  partner: pagePartner,
  admin: pageAdmin,
};

async function router() {
  const [pathPart, queryPart = ""] = location.hash.replace(/^#\/?/, "").split("?");
  const [name, ...params] = pathPart.split("/");
  const query = new URLSearchParams(queryPart);
  $$(".nav a").forEach((a) => a.classList.toggle("active", a.getAttribute("href") === `#/${name}`));
  $(".nav").classList.remove("open");
  const page = routes[name];
  if (!page) {
    view.innerHTML = `<div class="card empty"><h1>404</h1><p>Такої сторінки ще немає. Можливо, її тільки заварюють.</p>
      <a class="btn" href="#/">До каталогу</a></div>`;
    return;
  }
  view.innerHTML = `<p class="muted">Завантаження…</p>`;
  try {
    await page(params, query);
  } catch (err) {
    showError(err);
    view.innerHTML = `<div class="card empty"><h2>Не вдалося завантажити</h2>
      <p>${esc(err.problem ? err.problem.title : "Сервер недоступний")}</p></div>`;
  }
  view.focus({ preventScroll: true });
}

/* Каталог + фільтри (FR-08) */
async function pageCatalog(_, query) {
  const d = await dict();
  const genre = query.get("genre") || "";
  const mood = query.get("mood") || "";
  const qs = new URLSearchParams({ pageSize: "100" });
  if (genre) qs.set("genre", genre);
  if (mood) qs.set("mood", mood);
  const { data } = await api(`/books?${qs}`);
  const chip = (kind, item, active) => {
    const next = new URLSearchParams(query);
    if (active) next.delete(kind); else next.set(kind, item.id);
    return `<a class="chip" aria-pressed="${active}" href="#/?${next}">${esc(item.name)}</a>`;
  };
  view.innerHTML = `
    <section class="hero">
      <div>
        <h1>Кожна книжка заслуговує на свою каву</h1>
        <p>Ведіть свої полиці, знаходьте книжки за жанром або описом сюжету й дізнавайтеся, яку каву до них пити і де її замовити у Львові.</p>
        <div class="row" style="flex:0"><a class="btn" href="#/search">Знайти за сюжетом</a><a class="btn ghost" href="#/map">Кав'ярні на мапі</a></div>
      </div>
      <div class="hero-cup" aria-hidden="true"></div>
    </section>
    <h2>Жанр</h2><div class="chips">${d.genres.map((g) => chip("genre", g, g.id === genre)).join("")}</div>
    <h2>Настрій</h2><div class="chips">${d.moods.map((m) => chip("mood", m, m.id === mood)).join("")}</div>
    <p class="muted">Знайдено книжок: ${data.total}</p>
    <div class="grid">${data.items.map(bookCard).join("") || `<div class="empty">Нічого не знайшлося. Спробуйте інший настрій.</div>`}</div>`;
}

function bookCard(b) {
  return `<a class="card book-card" href="#/book/${b.id}">
    <div class="book-cover ${coverClass(b.genre)}">${esc(b.title)}</div>
    <div><strong>${esc(b.title)}</strong><div class="author">${esc(b.author)}, ${b.year}</div></div>
    <div>${[b.genreName, ...b.moodNames].map((t) => `<span class="tag">${esc(t)}</span>`).join("")}</div>
  </a>`;
}

/* Картка книжки: кавова пара (FR-05), полиця (FR-02), відгуки (FR-03, FR-04) */
async function pageBook([id]) {
  const [{ data: b }, { data: pairing }, { data: reviews }, d] = await Promise.all([
    api(`/books/${id}`), api(`/books/${id}/pairing`), api(`/books/${id}/reviews`), dict(),
  ]);
  let shelf = null;
  if (state.user) {
    const { data } = await api("/me/shelves");
    shelf = data.find((s) => s.bookId === id) || null;
  }
  const mine = state.user && reviews.find((r) => r.authorId === state.user.id);
  const statusName = { WANT_TO_READ: "Хочу прочитати", READING: "Читаю", READ: "Прочитано" };
  view.innerHTML = `
    <p><a href="#/">← Каталог</a></p>
    <div class="book-layout">
      <div class="stack">
        <div class="book-cover ${coverClass(b.genre)}" style="height:160px;font-size:1.5rem">${esc(b.title)}</div>
        <div>
          <h1>${esc(b.title)}</h1>
          <p class="muted">${esc(b.author)}, ${b.year} · ${b.averageRating ? `★ ${b.averageRating}` : "ще без оцінок"}</p>
          <div>${[b.genreName, ...b.moodNames].map((t) => `<span class="tag">${esc(t)}</span>`).join("")}</div>
        </div>
        <p>${esc(b.description)}</p>
        <section class="card">
          <h2>Відгуки</h2>
          ${state.user && !mine ? reviewForm(d) : ""}
          ${!state.user ? `<p class="muted"><a href="#/login">Увійдіть</a>, щоб залишити відгук.</p>` : ""}
          ${reviews.map((r) => `<div class="review">
              <strong>${esc(r.authorName)}</strong> <span class="stars" aria-label="${r.rating} з 5">${stars(r.rating)}</span>
              ${r.coffeeId ? `<span class="coffee-badge">☕ ${esc(nameOf(d.coffees, r.coffeeId))}</span>` : ""}
              ${r.moderation === "PENDING" ? `<span class="tag">на модерації</span>` : ""}
              <p>${esc(r.body)}</p></div>`).join("") || `<p class="muted">Поки що немає відгуків.</p>`}
        </section>
      </div>
      <aside class="stack">
        <section class="card pairing-card">
          <h2>☕ Ваша кава</h2>
          <div class="pairing-coffee">${esc(pairing.coffee.name)}</div>
          <p class="muted">${esc(pairing.reason)}</p>
          ${pairing.alternatives.length ? `<p>Також пасує: ${pairing.alternatives.map((c) => esc(c.name)).join(", ")}</p>` : ""}
          <a class="btn" href="#/map?coffee=${pairing.coffee.id}">Де випити у Львові</a>
        </section>
        <section class="card">
          <h2>Моя полиця</h2>
          ${state.user ? `
            <p class="muted">${shelf ? `Зараз: <strong>${statusName[shelf.status]}</strong>` : "Ще не на полиці"}</p>
            <div class="chips">${Object.entries(statusName).map(([k, v]) =>
              `<button class="chip" data-shelf="${k}" aria-pressed="${shelf && shelf.status === k}">${v}</button>`).join("")}</div>
            ${shelf ? `<button class="btn ghost small" id="shelf-remove">Прибрати з полиці</button>` : ""}`
            : `<p class="muted"><a href="#/login">Увійдіть</a>, щоб додати книжку на полицю.</p>`}
        </section>
      </aside>
    </div>`;

  $$("[data-shelf]").forEach((btn) => btn.addEventListener("click", async () => {
    try {
      const headers = shelf ? { "If-Match": `"v${shelf.version}"` } : {};
      await api(`/me/shelves/${id}`, { method: "PUT", body: { status: btn.dataset.shelf }, headers });
      toast("Полицю оновлено");
      router();
    } catch (err) { showError(err); }
  }));
  const remove = $("#shelf-remove");
  if (remove) remove.onclick = async () => {
    try {
      await api(`/me/shelves/${id}`, { method: "DELETE", headers: { "If-Match": `"v${shelf.version}"` } });
      toast("Прибрано з полиці");
      router();
    } catch (err) { showError(err); }
  };
  const form = $("#review-form");
  if (form) form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(form);
    const body = { rating: Number(fd.get("rating")), body: fd.get("body") || "", coffeeId: fd.get("coffeeId") || null };
    try {
      await api(`/books/${id}/reviews`, { method: "POST", body, headers: { "Idempotency-Key": form.dataset.key } });
      toast("Дякуємо! Відгук з'явиться після модерації");
      router();
    } catch (err) { showError(err); }
  });
}

function reviewForm(d) {
  return `<form id="review-form" data-key="${uuid()}" class="stack" style="margin-bottom:12px">
    <div class="row">
      <div><label for="rating">Оцінка</label><select id="rating" name="rating">
        ${[5, 4, 3, 2, 1].map((n) => `<option value="${n}">${stars(n)}</option>`).join("")}</select></div>
      <div><label for="coffeeId">Яку каву пили</label><select id="coffeeId" name="coffeeId"><option value="">—</option>
        ${d.coffees.map((c) => `<option value="${c.id}">${esc(c.name)}</option>`).join("")}</select></div>
    </div>
    <div><label for="body">Відгук</label><textarea id="body" name="body" maxlength="5000" placeholder="Що вас зачепило?"></textarea></div>
    <div><button class="btn" type="submit">Надіслати</button></div>
  </form>`;
}

/* Пошук за описом сюжету (FR-09) */
async function pageSearch(_, query) {
  const example = "щось про дівчину, яка переїжджає в маленьке містечко й розкриває давню таємницю";
  view.innerHTML = `
    <h1>Пошук за сюжетом</h1>
    <p class="muted">Опишіть своїми словами, про що хочете прочитати.</p>
    ${state.user ? "" : `<div class="notice">Пошук доступний після <a href="#/login">входу</a>.</div>`}
    <form id="plot-form" class="card stack">
      <div><label for="q">Опис сюжету</label><textarea id="q" name="q" minlength="10" maxlength="500" placeholder="${esc(example)}">${esc(query.get("q") || "")}</textarea></div>
      <div class="row" style="align-items:center"><button class="btn" type="submit">Знайти</button>
        <button class="btn ghost" type="button" id="example">Підставити приклад</button></div>
    </form>
    <div id="results" class="stack" style="margin-top:20px"></div>`;
  $("#example").onclick = () => { $("#q").value = example; };
  $("#plot-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const out = $("#results");
    try {
      const { data } = await api("/recommendations/plot-search", { method: "POST", body: { query: $("#q").value, limit: 10 } });
      out.innerHTML = (data.degraded ? `<div class="notice">Зараз працює пошук за ключовими словами. Семантичний AI-пошук у планах.</div>` : "") +
        (data.results.map((r) => `<a class="card result" href="#/book/${r.book.id}" style="text-decoration:none;color:inherit">
          <div><strong>${esc(r.book.title)}</strong> <span class="muted">— ${esc(r.book.author)}</span><div class="muted">${esc(r.book.description.slice(0, 160))}…</div></div>
          <div title="Схожість ${Math.round(r.similarity * 100)}%"><div class="meter"><span style="width:${Math.round(r.similarity * 100)}%"></span></div></div>
        </a>`).join("") || `<div class="card empty">Нічого схожого не знайшлося. Спробуйте описати інакше.</div>`);
    } catch (err) { showError(err); }
  });
  if (query.get("q") && state.user) $("#plot-form").requestSubmit();
}

/* Мапа кав'ярень (FR-06, FR-07) */
let mapInstance = null;
async function pageMap(_, query) {
  const d = await dict();
  const coffee = query.get("coffee") || "";
  const openNow = query.get("open") === "1";
  const qs = new URLSearchParams();
  if (coffee) qs.set("coffeeId", coffee);
  if (openNow) qs.set("openNow", "true");
  const { data: cafes } = await api(`/cafes?${qs}`);
  view.innerHTML = `
    <h1>Кав'ярні Львова</h1>
    <p class="muted">Демо-дані: заклади вигадані, вулиці справжні.</p>
    <div class="row" style="margin-bottom:16px">
      <div><label for="coffee">Кава</label><select id="coffee"><option value="">Будь-яка</option>
        ${d.coffees.map((c) => `<option value="${c.id}" ${c.id === coffee ? "selected" : ""}>${esc(c.name)}</option>`).join("")}</select></div>
      <div style="flex:0;min-width:auto"><label class="check"><input type="checkbox" id="open" ${openNow ? "checked" : ""}> Відчинено зараз</label></div>
    </div>
    <div class="map-layout">
      <div id="map" role="region" aria-label="Мапа кав'ярень"></div>
      <div class="cafe-list" id="cafe-list">
        ${cafes.map((c) => `<div class="card cafe-item" data-id="${c.id}" tabindex="0">
          <strong>${esc(c.name)}</strong><div class="${c.openNow ? "open" : "closed"}">${c.openNow ? "Відчинено" : "Зачинено"}</div></div>`).join("")
          || `<div class="card empty">Ніде немає цієї кави${openNow ? " у відчинених закладах" : ""}.</div>`}
      </div>
    </div>
    <div id="cafe-details" style="margin-top:20px"></div>`;

  const update = () => {
    const next = new URLSearchParams();
    if ($("#coffee").value) next.set("coffee", $("#coffee").value);
    if ($("#open").checked) next.set("open", "1");
    location.hash = `#/map?${next}`;
  };
  $("#coffee").onchange = update;
  $("#open").onchange = update;

  if (mapInstance) { mapInstance.remove(); mapInstance = null; }
  if (!window.L) { $("#map").innerHTML = `<div class="empty">Мапа не завантажилася (немає доступу до unpkg.com).</div>`; }
  else {
    mapInstance = L.map("map").setView([49.8417, 24.0315], 15);
    L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
      maxZoom: 19, attribution: "© OpenStreetMap",
    }).addTo(mapInstance);
    cafes.forEach((c) => {
      L.marker([c.lat, c.lon]).addTo(mapInstance)
        .bindPopup(`<strong>${esc(c.name)}</strong><br>${c.openNow ? "Відчинено" : "Зачинено"}`)
        .on("click", () => showCafe(c.id, coffee));
    });
    if (cafes.length) mapInstance.fitBounds(cafes.map((c) => [c.lat, c.lon]), { padding: [40, 40], maxZoom: 16 });
  }
  $$(".cafe-item").forEach((el) => {
    const open = () => showCafe(el.dataset.id, coffee);
    el.onclick = open;
    el.onkeydown = (e) => { if (e.key === "Enter") open(); };
  });
}

async function showCafe(id, highlight) {
  try {
    const { data: c } = await api(`/cafes/${id}`);
    $$(".cafe-item").forEach((el) => el.classList.toggle("selected", el.dataset.id === id));
    const days = { mon: "Пн", tue: "Вт", wed: "Ср", thu: "Чт", fri: "Пт", sat: "Сб", sun: "Нд" };
    $("#cafe-details").innerHTML = `<section class="card">
      <h2>${esc(c.name)}</h2><p class="muted">${esc(c.address)} · <span class="${c.openNow ? "open" : "closed"}">${c.openNow ? "відчинено" : "зачинено"}</span></p>
      <div class="row" style="align-items:start">
        <table class="menu-table"><thead><tr><th>Напій</th><th>Ціна</th></tr></thead><tbody>
          ${c.menu.map((m) => `<tr${m.coffee.id === highlight ? ` style="font-weight:700"` : ""}><td>${esc(m.coffee.name)}${m.available ? "" : ` <span class="tag">немає сьогодні</span>`}</td><td>${m.price} ₴</td></tr>`).join("")}
        </tbody></table>
        <table class="menu-table"><thead><tr><th>День</th><th>Години</th></tr></thead><tbody>
          ${Object.entries(days).map(([k, v]) => `<tr><td>${v}</td><td>${esc(c.openingHours[k] || "—")}</td></tr>`).join("")}
        </tbody></table>
      </div></section>`;
    $("#cafe-details").scrollIntoView({ behavior: "smooth", block: "nearest" });
  } catch (err) { showError(err); }
}

/* Мої полиці (FR-02) */
async function pageShelves() {
  if (!requireLogin()) return;
  const { data } = await api("/me/shelves");
  const cols = [["WANT_TO_READ", "Хочу прочитати"], ["READING", "Читаю"], ["READ", "Прочитано"]];
  view.innerHTML = `<h1>Мої полиці</h1>
    <div class="shelves">${cols.map(([k, title]) => {
      const items = data.filter((s) => s.status === k);
      return `<section class="card shelf"><h2>${title} <span class="muted">(${items.length})</span></h2>
        ${items.map((s) => `<div class="shelf-item"><a href="#/book/${s.bookId}"><strong>${esc(s.book.title)}</strong></a>
          <div class="muted">${esc(s.book.author)}${s.startedAt ? ` · з ${s.startedAt}` : ""}</div></div>`).join("")
          || `<p class="muted">Поки порожньо. <a href="#/">До каталогу</a></p>`}</section>`;
    }).join("")}</div>`;
}

/* Мої файли (FR-12) */
async function pageFiles() {
  if (!requireLogin()) return;
  const { data } = await api("/me/files");
  const statusName = { PENDING: "перевіряється", READY: "готово", REJECTED: "відхилено" };
  view.innerHTML = `<h1>Мої файли</h1>
    <p class="muted">Завантажуйте власні EPUB до 50 МБ. Файли бачите лише ви. Вбудована читалка — у планах.</p>
    <form id="upload" class="card row" data-key="${uuid()}">
      <div><label for="file">Файл EPUB</label><input id="file" name="file" type="file" accept=".epub,application/epub+zip" required></div>
      <div style="flex:0"><button class="btn" type="submit">Завантажити</button></div>
    </form>
    <div class="stack" style="margin-top:16px">${data.map((f) => `<div class="card"><strong>${esc(f.fileName)}</strong>
      <span class="muted">· ${(f.sizeBytes / 1024).toFixed(0)} КБ · ${statusName[f.scanStatus] || f.scanStatus}</span></div>`).join("")
      || `<p class="muted">Файлів ще немає.</p>`}</div>`;
  $("#upload").addEventListener("submit", async (e) => {
    e.preventDefault();
    const form = e.currentTarget;
    const fd = new FormData();
    fd.append("file", $("#file").files[0]);
    try {
      await api("/me/files", { method: "POST", form: fd, headers: { "Idempotency-Key": form.dataset.key } });
      toast("Файл прийнято");
      router();
    } catch (err) { showError(err); }
  });
}

/* Вхід і реєстрація (FR-01) */
async function pageLogin() {
  view.innerHTML = `
    <div class="row" style="align-items:start">
      <form id="login-form" class="card stack">
        <h2>Вхід</h2>
        <div><label for="le">Email</label><input id="le" name="email" type="email" required autocomplete="username"></div>
        <div><label for="lp">Пароль</label><input id="lp" name="password" type="password" required autocomplete="current-password"></div>
        <button class="btn" type="submit">Увійти</button>
        <p class="muted" style="font-size:.9rem">Демо-акаунти: <code>olya@sip-story.local</code> / <code>Reader12345</code>,
          <code>andrii@sip-story.local</code> / <code>Partner12345</code>, <code>maria@sip-story.local</code> / <code>Admin123456</code></p>
      </form>
      <form id="register-form" class="card stack">
        <h2>Реєстрація</h2>
        <div><label for="rn">Ім'я</label><input id="rn" name="displayName" required maxlength="50"></div>
        <div><label for="re">Email</label><input id="re" name="email" type="email" required></div>
        <div><label for="rp">Пароль</label><input id="rp" name="password" type="password" required autocomplete="new-password"></div>
        <p class="muted" style="font-size:.9rem">Мінімум 10 символів, літера і цифра.</p>
        <button class="btn" type="submit">Створити акаунт</button>
      </form>
    </div>`;
  const submit = (formId, path) => $(formId).addEventListener("submit", async (e) => {
    e.preventDefault();
    const body = Object.fromEntries(new FormData(e.currentTarget));
    try {
      const { data } = await api(path, { method: "POST", body });
      setSession(data);
      toast(`Вітаємо, ${data.user.displayName}!`);
      location.hash = "#/";
    } catch (err) { showError(err); }
  });
  submit("#login-form", "/auth/login");
  submit("#register-form", "/auth/register");
}

/* Партнер-кав'ярня (FR-13) */
async function pagePartner() {
  if (!requireLogin()) return;
  if (!state.user.cafeId) { view.innerHTML = `<div class="card empty">До вашого акаунта не прив'язано кав'ярню.</div>`; return; }
  const [{ data: cafe }, d] = await Promise.all([api(`/cafes/${state.user.cafeId}`), dict()]);
  view.innerHTML = `<h1>${esc(cafe.name)}</h1><p class="muted">Вимкніть напій, якщо він закінчився: заклад зникне з мапи для цієї кави.</p>
    <table class="menu-table card"><thead><tr><th>Напій</th><th>Ціна, ₴</th><th>Є сьогодні</th><th></th></tr></thead><tbody>
    ${cafe.menu.map((m) => `<tr data-coffee="${m.coffee.id}" data-version="${m.version}">
      <td>${esc(m.coffee.name)}</td><td><input type="number" min="1" step="1" value="${m.price}" style="max-width:110px"></td>
      <td><input type="checkbox" ${m.available ? "checked" : ""} style="width:auto"></td>
      <td><button class="btn small">Зберегти</button></td></tr>`).join("")}
    </tbody></table>`;
  $$("tr[data-coffee]").forEach((tr) => {
    $("button", tr).onclick = async () => {
      try {
        const body = { available: $("input[type=checkbox]", tr).checked, price: Number($("input[type=number]", tr).value) };
        await api(`/cafes/${cafe.id}/menu/${tr.dataset.coffee}`, { method: "PUT", body, headers: { "If-Match": `"v${tr.dataset.version}"` } });
        toast("Меню оновлено");
        router();
      } catch (err) { showError(err); }
    };
  });
}

/* Адміністратор (FR-14): правила підбору з OCC і модерація відгуків */
async function pageAdmin() {
  if (!requireLogin()) return;
  const [{ data: rules }, { data: pending }, d] = await Promise.all([
    api("/admin/pairing-rules"), api("/admin/reviews?status=PENDING"), dict(),
  ]);
  const opt = (list, sel, empty) => (empty ? `<option value="">${empty}</option>` : "") +
    list.map((x) => `<option value="${x.id}" ${x.id === sel ? "selected" : ""}>${esc(x.name)}</option>`).join("");
  view.innerHTML = `<h1>Адміністрування</h1>
    <section class="card" style="margin-bottom:20px"><h2>Правила «жанр / настрій → кава»</h2>
      <p class="muted">Кожне правило має версію. Якщо хтось змінив його раніше за вас, збереження поверне 409 і дані треба перечитати.</p>
      <table class="menu-table"><thead><tr><th>Жанр</th><th>Настрій</th><th>Кава</th><th>Пріоритет</th><th>Версія</th><th></th></tr></thead><tbody>
      ${rules.map((r) => `<tr data-id="${r.id}" data-version="${r.version}">
        <td><select name="genreId">${opt(d.genres, r.genreId, "будь-який")}</select></td>
        <td><select name="moodId">${opt(d.moods, r.moodId, "будь-який")}</select></td>
        <td><select name="coffeeId">${opt(d.coffees, r.coffeeId)}</select></td>
        <td><input name="priority" type="number" min="1" value="${r.priority}" style="max-width:80px"></td>
        <td>v${r.version}</td><td><button class="btn small">Зберегти</button></td></tr>`).join("")}
      </tbody></table></section>
    <section class="card"><h2>Відгуки на модерації (${pending.length})</h2>
      ${pending.map((r) => `<div class="review" data-id="${r.id}"><strong>${esc(r.authorName)}</strong> <span class="stars">${stars(r.rating)}</span>
        <p>${esc(r.body) || "<em class='muted'>без тексту</em>"}</p>
        <div class="row" style="align-items:center"><button class="btn small" data-decision="APPROVE">Схвалити</button>
          <input placeholder="Причина приховування" name="reason"><button class="btn ghost small" data-decision="HIDE">Приховати</button></div></div>`).join("")
        || `<p class="muted">Черга порожня.</p>`}</section>`;
  $$("tr[data-id]").forEach((tr) => {
    $("button", tr).onclick = async () => {
      const val = (n) => $(`[name=${n}]`, tr).value || null;
      const body = { genreId: val("genreId"), moodId: val("moodId"), coffeeId: val("coffeeId"), priority: Number(val("priority")) };
      try {
        await api(`/admin/pairing-rules/${tr.dataset.id}`, { method: "PUT", body, headers: { "If-Match": `"v${tr.dataset.version}"` } });
        toast("Правило збережено");
        router();
      } catch (err) { showError(err); }
    };
  });
  $$(".review[data-id] [data-decision]").forEach((btn) => {
    btn.onclick = async () => {
      const box = btn.closest(".review");
      const body = { decision: btn.dataset.decision, reason: $("[name=reason]", box).value || null };
      try {
        await api(`/admin/reviews/${box.dataset.id}/moderation`, { method: "POST", body });
        toast("Готово");
        router();
      } catch (err) { showError(err); }
    };
  });
}

/* ---------- старт ---------- */
function initTheme() {
  let theme = null;
  try { theme = localStorage.getItem("theme"); } catch { /* приватний режим */ }
  if (!theme) theme = matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  document.documentElement.dataset.theme = theme;
  $(".theme-toggle").onclick = () => {
    const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    try { localStorage.setItem("theme", next); } catch { /* ignore */ }
  };
  $(".menu-toggle").onclick = (e) => {
    const nav = $(".nav");
    nav.classList.toggle("open");
    e.currentTarget.setAttribute("aria-expanded", nav.classList.contains("open"));
  };
}

(async function start() {
  initTheme();
  renderUser();
  await refreshSession();   // відновлюємо сесію з HttpOnly refresh-cookie
  window.addEventListener("hashchange", router);
  router();
})();
