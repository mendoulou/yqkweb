/* Local web UI for yqk. All API data is treated as text, never as HTML. */
"use strict";

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

const PLACEHOLDER =
  "data:image/svg+xml;utf8," +
  encodeURIComponent(
    '<svg xmlns="http://www.w3.org/2000/svg" width="300" height="450">' +
      '<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">' +
      '<stop offset="0" stop-color="#232533"/><stop offset="1" stop-color="#121319"/>' +
      '</linearGradient></defs><rect width="300" height="450" fill="url(#g)"/>' +
      '<circle cx="150" cy="200" r="34" fill="none" stroke="#3a3d4d" stroke-width="6"/>' +
      '<path d="M140 186 L166 200 L140 214 Z" fill="#3a3d4d"/>' +
      "</svg>"
  );

const state = {
  home: null,
  detail: null,
  category: null,
  backTo: null,
  lastQuery: "",
  view: "home",
  playerIndex: 0,
  hls: null,
  playing: null,
  toastTimer: null,
  recovered: false,
};

const CATEGORIES = [
  { id: 2, name: "电影" },
  { id: 3, name: "电视剧" },
  { id: 8, name: "动漫" },
  { id: 65, name: "奈飞Netflix" },
  { id: 50, name: "短剧" },
  { id: 10, name: "综艺" },
  { id: 56, name: "高清韩剧" },
  { id: 5, name: "体育" },
];

/* ------------------------------------------------------------------ */
/* local storage: favorites / history / resume progress                */
/* ------------------------------------------------------------------ */
const LS_FAV = "yqk_favorites_v1";
const LS_HISTORY = "yqk_history_v1";
const LS_PROGRESS = "yqk_progress_v1";
const LS_FLOAT = "yqk_float_v1";

function readJSON(key, fallback) {
  try {
    const raw = localStorage.getItem(key);
    return raw ? JSON.parse(raw) : fallback;
  } catch {
    return fallback;
  }
}

function writeJSON(key, value) {
  try {
    localStorage.setItem(key, JSON.stringify(value));
  } catch {}
}

function getFavorites() {
  const x = readJSON(LS_FAV, []);
  return Array.isArray(x) ? x : [];
}

function saveFavorites(list) {
  writeJSON(LS_FAV, list.slice(0, 100));
}

function getHistory() {
  const x = readJSON(LS_HISTORY, []);
  return Array.isArray(x) ? x : [];
}

function saveHistory(list) {
  writeJSON(LS_HISTORY, list.slice(0, 80));
}

function getProgressMap() {
  const x = readJSON(LS_PROGRESS, {});
  return x && typeof x === "object" && !Array.isArray(x) ? x : {};
}

function saveProgressMap(map) {
  const keys = Object.keys(map);
  if (keys.length > 500) {
    keys.sort((a, b) => (map[a].updatedAt || 0) - (map[b].updatedAt || 0));
    for (const k of keys.slice(0, keys.length - 500)) delete map[k];
  }
  writeJSON(LS_PROGRESS, map);
}

function pkey(id, epId) {
  return `${id}:${epId == null ? 0 : epId}`;
}

function getProgress(id, epId) {
  return getProgressMap()[pkey(id, epId)] || null;
}

function savePlaybackProgress(entry, position, duration) {
  if (!entry || !entry.id) return;
  const pos = Math.max(0, Number(position) || 0);
  const dur = Math.max(0, Number(duration) || 0);
  const now = Date.now();
  const map = getProgressMap();
  map[pkey(entry.id, entry.epId)] = { position: pos, duration: dur, updatedAt: now };
  saveProgressMap(map);
  const hist = getHistory().filter((x) => x.id !== entry.id);
  hist.unshift({ ...entry, position: pos, duration: dur, updatedAt: now });
  saveHistory(hist);
}

function continueList() {
  return getHistory()
    .filter((e) => e.duration > 0 && e.position > 5 && e.position < e.duration - 10)
    .sort((a, b) => (b.updatedAt || 0) - (a.updatedAt || 0))
    .slice(0, 12);
}

function isFavorite(id) {
  return getFavorites().some((x) => x.id === id);
}

function favoriteOf(d) {
  return {
    id: d.id,
    name: d.name,
    cover: d.cover,
    score: d.score,
    remark: d.remark,
    flags: d.flags || [d.year, d.area].filter(Boolean).join(" / "),
    addedAt: Date.now(),
  };
}

function toggleFavorite(d) {
  let list = getFavorites();
  const exists = list.some((x) => x.id === d.id);
  if (exists) list = list.filter((x) => x.id !== d.id);
  else list.unshift(favoriteOf(d));
  saveFavorites(list);
  return !exists;
}

function fmtTime(seconds) {
  let s = Math.max(0, Math.floor(Number(seconds) || 0));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = s % 60;
  return (h ? `${h}:${String(m).padStart(2, "0")}` : String(m)) +
    ":" + String(sec).padStart(2, "0");
}

/* ------------------------------------------------------------------ */
/* helpers                                                             */
/* ------------------------------------------------------------------ */
function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "text") el.textContent = v;
    else if (k === "html") el.innerHTML = v; // never used with API data
    else if (k.startsWith("on") && typeof v === "function")
      el.addEventListener(k.slice(2).toLowerCase(), v);
    else if (k === "dataset") Object.assign(el.dataset, v);
    else el.setAttribute(k, v);
  }
  for (const c of children.flat()) {
    if (c === null || c === undefined || c === false) continue;
    el.append(typeof c === "string" ? document.createTextNode(c) : c);
  }
  return el;
}

function imgURL(url) {
  return url ? "/api/img?url=" + encodeURIComponent(url) : PLACEHOLDER;
}

const imgObserver =
  "IntersectionObserver" in window
    ? new IntersectionObserver(
        (entries) => {
          for (const e of entries) {
            if (!e.isIntersecting) continue;
            const img = e.target;
            const src = img.dataset.src;
            if (src) {
              img.src = src;
              delete img.dataset.src;
            }
            imgObserver.unobserve(img);
          }
        },
        { rootMargin: "400px" }
      )
    : null;

function lazyImg(url, alt = "") {
  const img = h("img", { loading: "lazy", alt });
  img.src = PLACEHOLDER;
  const real = imgURL(url);
  if (real && real !== PLACEHOLDER) {
    if (imgObserver) {
      img.dataset.src = real;
      imgObserver.observe(img);
    } else {
      img.src = real;
    }
  }
  img.addEventListener("error", () => img.classList.add("broken"));
  return img;
}

function showToast(msg, error = false) {
  const t = $("#toast");
  t.textContent = msg;
  t.classList.toggle("error", error);
  t.classList.remove("hidden");
  clearTimeout(state.toastTimer);
  state.toastTimer = setTimeout(() => t.classList.add("hidden"), 4200);
}

async function api(path, params) {
  const u = new URL(path, location.origin);
  if (params) {
    for (const [k, v] of Object.entries(params)) {
      if (v !== undefined && v !== null && v !== "") u.searchParams.set(k, String(v));
    }
  }
  const res = await fetch(u);
  let j;
  try {
    j = await res.json();
  } catch {
    throw new Error("服务器返回了非 JSON 数据");
  }
  if (j && j.error) throw new Error(j.error);
  if (!res.ok) throw new Error("HTTP " + res.status);
  return j;
}

function viewLoading(text = "加载中…") {
  return h(
    "div",
    { class: "loading" },
    h("div", { class: "spinner" }),
    h("div", { text })
  );
}

function viewError(msg) {
  return h(
    "div",
    { class: "empty" },
    h("strong", { text: "加载失败" }),
    h("div", { text: msg })
  );
}

function showView(name) {
  state.view = name;
  for (const id of ["homeView", "categoryView", "searchView", "favoritesView", "historyView", "detailView"]) {
    $("#" + id).classList.toggle("hidden", id !== name + "View");
  }
  window.scrollTo({ top: 0, behavior: "instant" });
}

/* Category nav is always visible; "首页" + one chip per category. */
function renderCategoryNav() {
  const nav = $("#categoryNav");
  nav.replaceChildren();
  const mk = (id, label) =>
    h("button", {
      class: "cat-btn",
      type: "button",
      text: label,
      dataset: { cat: id === null ? "home" : String(id) },
      onclick: () => {
        if (id === null) {
          setActiveCategory(null);
          showHome();
        } else {
          const c = CATEGORIES.find((x) => x.id === id);
          openCategory(id, c ? c.name : String(id));
        }
      },
    });
  nav.append(mk(null, "首页"));
  for (const c of CATEGORIES) nav.append(mk(c.id, c.name));
}

function setActiveCategory(id) {
  const key = id === null || id === undefined ? "home" : String(id);
  $$(".cat-btn", $("#categoryNav")).forEach((b) => {
    b.classList.toggle("active", b.dataset.cat === key);
  });
}

/* ------------------------------------------------------------------ */
/* cards                                                               */
/* ------------------------------------------------------------------ */
function card(v) {
  const img = lazyImg(v.cover, v.name);
  const poster = h(
    "div",
    { class: "poster" },
    img,
    v.score ? h("span", { class: "badge", text: v.score }) : null,
    v.remark ? h("span", { class: "remark", text: v.remark }) : null
  );
  const el = h(
    "button",
    { class: "card", type: "button", title: v.name },
    poster,
    h("div", { class: "card-title", text: v.name }),
    h("div", { class: "card-sub", text: v.flags || v.watching || "" })
  );
  el.addEventListener("click", () => openDetail(v.id));
  return el;
}

function row(title, vods, subtitle) {
  if (!vods || !vods.length) return null;
  return h(
    "section",
    { class: "row" },
    h(
      "div",
      { class: "row-head" },
      h("h2", { text: title }),
      subtitle ? h("span", { class: "row-sub", text: subtitle }) : null
    ),
    h("div", { class: "row-scroll" }, vods.map(card))
  );
}

function progressCard(e) {
  const pct = e.duration > 0 ? Math.min(100, Math.max(0, (e.position / e.duration) * 100)) : 0;
  const finished = e.duration > 0 && e.position >= e.duration - 10;
  const img = lazyImg(e.cover, e.name);
  const poster = h(
    "div",
    { class: "poster" },
    img,
    e.score ? h("span", { class: "badge", text: e.score }) : null,
    e.remark ? h("span", { class: "remark", text: e.remark }) : null,
    h("span", { class: "resume-tag", text: finished ? "已看完" : `继续 ${fmtTime(e.position)}` }),
    h("div", { class: "progress-track" }, h("span", { style: `width:${pct}%` }))
  );
  const el = h(
    "button",
    { class: "card", type: "button", title: e.name },
    poster,
    h("div", { class: "card-title", text: e.name }),
    h("div", {
      class: "card-sub",
      text: `${e.epName || ""}${e.duration ? ` · ${fmtTime(e.position)} / ${fmtTime(e.duration)}` : ""}`,
    })
  );
  el.addEventListener("click", () => openDetail(e.id, { resume: true, entry: e }));
  return el;
}

function continueRow(list) {
  return h(
    "section",
    { class: "row" },
    h(
      "div",
      { class: "row-head" },
      h("h2", { text: "继续观看" }),
      h("span", { class: "row-sub", text: "从上次看到的位置继续" })
    ),
    h("div", { class: "row-scroll" }, list.map(progressCard))
  );
}

/* ------------------------------------------------------------------ */
/* home                                                                */
/* ------------------------------------------------------------------ */
async function showHome() {
  showView("home");
  setActiveCategory(null);
  const view = $("#homeView");
  view.replaceChildren(viewLoading("正在加载首页…"));
  try {
    const data = await api("/api/home");
    state.home = data;
    renderHome(data);
  } catch (e) {
    view.replaceChildren(viewError(e.message));
  }
}

function renderHome(data) {
  const view = $("#homeView");
  view.replaceChildren();

  const hot = (data.hot || []).slice();
  const heroV = hot[0];
  if (heroV) {
    const bg = h("div", { class: "hero-bg" });
    bg.style.backgroundImage = `url("${imgURL(heroV.cover)}")`;
    const hero = h(
      "section",
      { class: "hero" },
      bg,
      h("div", { class: "hero-grad" }),
      h(
        "div",
        { class: "hero-info" },
        h("div", { class: "hero-kicker", text: "今日热门" }),
        h("h1", { text: heroV.name }),
        h("div", {
          class: "hero-meta",
          text: [heroV.flags, heroV.remark, heroV.watching].filter(Boolean).join(" · "),
        }),
        heroV.intro ? h("p", { class: "hero-intro", text: heroV.intro }) : null,
        h(
          "div",
          { class: "hero-actions" },
          h("button", {
            class: "primary-btn",
            type: "button",
            text: "查看详情",
            onclick: () => openDetail(heroV.id),
          })
        )
      )
    );
    view.append(hero);
  }

  if ((data.hotKeywords || []).length) {
    view.append(
      h(
        "div",
        { class: "section-head" },
        h("div", {}, h("h1", { text: "发现好片" }), h("p", { class: "muted", text: "点一下热门关键词，或者直接搜索" }))
      ),
      h(
        "div",
        { class: "chip-row" },
        data.hotKeywords.map((k) =>
          h("button", {
            class: "chip",
            type: "button",
            text: k,
            onclick: () => {
              $("#searchInput").value = k;
              doSearch(k);
            },
          })
        )
      )
    );
  }

  const cont = continueList();
  if (cont.length) view.append(continueRow(cont));

  const hotRow = row("热门推荐", hot);
  if (hotRow) view.append(hotRow);

  const topics = data.topics || [];
  const topicWrap = h("div", { class: "topic-rows" });
  const renderTopics = (list) => {
    for (const t of list) {
      const r = row(t.name, t.vods, t.intro);
      if (r) topicWrap.append(r);
    }
  };
  renderTopics(topics.slice(0, 8));
  view.append(topicWrap);
  if (topics.length > 8) {
    const more = h(
      "div",
      { class: "more-wrap" },
      h("button", {
        class: "ghost-btn",
        type: "button",
        text: `加载更多专题（剩余 ${topics.length - 8} 个）`,
        onclick: () => {
          renderTopics(topics.slice(8));
          more.remove();
        },
      })
    );
    view.append(more);
  }

  if (!view.children.length) {
    view.append(
      h("div", { class: "empty" }, h("strong", { text: "首页没有内容" }), h("div", { text: "试试搜索" }))
    );
  }
}

/* ------------------------------------------------------------------ */
/* search                                                              */
/* ------------------------------------------------------------------ */
async function doSearch(q) {
  q = (q || "").trim();
  if (!q) return showHome();
  showView("search");
  setActiveCategory("none");
  state.lastQuery = q;
  const view = $("#searchView");
  view.replaceChildren(viewLoading(`正在搜索「${q}」…`));
  $("#searchInput").value = q;
  try {
    const data = await api("/api/search", { q });
    renderSearch(q, data.items || []);
  } catch (e) {
    view.replaceChildren(viewError(e.message));
  }
}

function renderSearch(q, items) {
  const view = $("#searchView");
  view.replaceChildren();
  view.append(
    h(
      "div",
      { class: "section-head" },
      h("div", {}, h("h1", { text: "搜索结果" }), h("p", { class: "muted", text: `「${q}」 · ${items.length} 个结果` }))
    )
  );
  if (!items.length) {
    view.append(
      h("div", { class: "empty" }, h("strong", { text: "没有找到相关内容" }), h("div", { text: "换个关键词试试" }))
    );
    return;
  }
  view.append(h("div", { class: "results-grid" }, items.map(card)));
}

/* ------------------------------------------------------------------ */
/* history / favorites                                                 */
/* ------------------------------------------------------------------ */
function showHistory() {
  showView("history");
  setActiveCategory("none");
  const view = $("#historyView");
  const hist = getHistory();
  view.replaceChildren();
  view.append(
    h(
      "div",
      { class: "section-head" },
      h("div", {}, h("h1", { text: "历史记录" }), h("p", { class: "muted", text: `${hist.length} 条` })),
      hist.length
        ? h("button", {
            class: "ghost-btn",
            type: "button",
            text: "清除历史",
            onclick: () => {
              if (!confirm("确定清除所有历史和播放进度？")) return;
              localStorage.removeItem(LS_HISTORY);
              localStorage.removeItem(LS_PROGRESS);
              showHistory();
            },
          })
        : null
    )
  );
  if (!hist.length) {
    view.append(
      h("div", { class: "empty" }, h("strong", { text: "还没有观看记录" }), h("div", { text: "播放过的影片会出现在这里" }))
    );
    return;
  }
  view.append(h("div", { class: "results-grid" }, hist.map(progressCard)));
}

function showFavorites() {
  showView("favorites");
  setActiveCategory("none");
  const view = $("#favoritesView");
  const list = getFavorites();
  view.replaceChildren();
  view.append(
    h(
      "div",
      { class: "section-head" },
      h("div", {}, h("h1", { text: "收藏" }), h("p", { class: "muted", text: `${list.length} 部` })),
      list.length
        ? h("button", {
            class: "ghost-btn",
            type: "button",
            text: "清空收藏",
            onclick: () => {
              if (!confirm("确定清空所有收藏？")) return;
              saveFavorites([]);
              showFavorites();
            },
          })
        : null
    )
  );
  if (!list.length) {
    view.append(
      h("div", { class: "empty" }, h("strong", { text: "还没有收藏" }), h("div", { text: "在影片详情页点「收藏」" }))
    );
    return;
  }
  view.append(h("div", { class: "results-grid" }, list.map((v) => card(v))));
}

/* ------------------------------------------------------------------ */
/* category                                                            */
/* ------------------------------------------------------------------ */
async function openCategory(id, name) {
  setActiveCategory(id);
  state.category = { id, name, data: null, child: null };
  showView("category");
  const view = $("#categoryView");
  view.replaceChildren(viewLoading(`正在加载「${name}」…`));
  try {
    const data = await api("/api/category", { channelId: id });
    if (!state.category || state.category.id !== id) return;
    state.category.data = data;
    renderCategory();
  } catch (e) {
    view.replaceChildren(viewError(e.message));
  }
}

function renderCategory() {
  const cat = state.category;
  if (!cat || !cat.data) return;
  const view = $("#categoryView");
  view.replaceChildren();
  const topics = cat.data.topics || [];
  view.append(
    h(
      "div",
      { class: "section-head" },
      h("div", {}, h("h1", { text: cat.name }), h("p", { class: "muted", text: `${topics.length} 个专题` }))
    )
  );

  const children = cat.data.children || [];
  if (children.length) {
    const chips = h("div", { class: "chip-row child-chips" });
    const mk = (label, value) =>
      h("button", {
        class: "chip" + (cat.child === value ? " active" : ""),
        type: "button",
        text: label,
        onclick: () => {
          cat.child = value;
          renderCategory();
        },
      });
    chips.append(mk("全部", null), ...children.map((c) => mk(c.name, c.name)));
    view.append(chips);
  }

  const body = h("div", { id: "categoryBody" });
  view.append(body);
  renderCategoryBody();
}

function renderCategoryBody() {
  const body = $("#categoryBody");
  const cat = state.category;
  if (!body || !cat || !cat.data) return;
  const topics = cat.data.topics || [];
  body.replaceChildren();

  if (cat.child) {
    const seen = new Set();
    const vods = [];
    for (const t of topics) {
      for (const v of t.vods || []) {
        const hay = `${v.flags || ""} ${v.name || ""}`;
        if (hay.includes(cat.child) && !seen.has(v.id)) {
          seen.add(v.id);
          vods.push(v);
        }
      }
    }
    body.append(h("div", { class: "filter-summary", text: `「${cat.child}」匹配 ${vods.length} 部` }));
    if (vods.length) {
      body.append(h("div", { class: "results-grid" }, vods.map(card)));
    } else {
      body.append(
        h("div", { class: "empty" }, h("strong", { text: "暂无内容" }), h("div", { text: "试试其他子分类" }))
      );
    }
    return;
  }

  if (!topics.length) {
    body.append(
      h("div", { class: "empty" }, h("strong", { text: "该分类暂无内容" }), h("div", { text: "换个分类看看" }))
    );
    return;
  }

  const renderTopics = (list) => {
    for (const t of list) {
      const r = row(t.name, t.vods, t.intro);
      if (r) body.append(r);
    }
  };
  renderTopics(topics.slice(0, 8));
  if (topics.length > 8) {
    const more = h(
      "div",
      { class: "more-wrap" },
      h("button", {
        class: "ghost-btn",
        type: "button",
        text: `加载更多专题（剩余 ${topics.length - 8} 个）`,
        onclick: () => {
          renderTopics(topics.slice(8));
          more.remove();
        },
      })
    );
    body.append(more);
  }
}

function goBack() {
  const b = state.backTo;
  if (b && b.type === "category") openCategory(b.id, b.name);
  else if (b && b.type === "search") doSearch(b.q);
  else if (b && b.type === "history") showHistory();
  else if (b && b.type === "favorites") showFavorites();
  else showHome();
}

/* ------------------------------------------------------------------ */
/* detail                                                              */
/* ------------------------------------------------------------------ */
async function openDetail(vodId, opts = {}) {
  if (state.view === "category" && state.category) {
    state.backTo = { type: "category", id: state.category.id, name: state.category.name };
  } else if (state.view === "search") {
    state.backTo = { type: "search", q: state.lastQuery };
  } else if (state.view === "history") {
    state.backTo = { type: "history" };
  } else if (state.view === "favorites") {
    state.backTo = { type: "favorites" };
  } else {
    state.backTo = { type: "home" };
  }
  showView("detail");
  const view = $("#detailView");
  view.replaceChildren(viewLoading("正在加载详情…"));
  try {
    const d = await api("/api/detail", { vodId });
    state.detail = d;
    state.playerIndex = 0;
    renderDetail(d);
    if (opts.resume) {
      const e = opts.entry || {};
      let pi = d.players.findIndex((p) => String(p.kind) === String(e.kind));
      if (pi < 0) pi = 0;
      const p = d.players[pi];
      if (p) {
        let ep = null;
        if (e.epId != null) ep = p.episodes.find((x) => x.epId === e.epId) || null;
        if (!ep && p.episodes.length) ep = p.episodes[0];
        playEpisode(pi, ep, e.res, e.position != null ? e.position : undefined);
      }
    }
    return d;
  } catch (e) {
    view.replaceChildren(viewError(e.message));
    return null;
  }
}

function renderDetail(d) {
  const view = $("#detailView");
  view.replaceChildren();
  state.sourceButtons = [];

  view.append(
    h(
      "div",
      { class: "detail-head" },
      h("button", { class: "ghost-btn", type: "button", text: "← 返回", onclick: goBack })
    )
  );

  const img = lazyImg(d.cover, d.name);
  const poster = h("div", { class: "detail-poster" }, img);

  const meta = h(
    "div",
    { class: "meta-row" },
    d.score ? h("span", { class: "meta-pill score", text: `★ ${d.score}` }) : null,
    d.year ? h("span", { class: "meta-pill", text: String(d.year) }) : null,
    d.area ? h("span", { class: "meta-pill", text: d.area }) : null,
    d.remark ? h("span", { class: "meta-pill", text: d.remark }) : null
  );

  const faved = isFavorite(d.id);
  const favBtn = h("button", {
    class: "ghost-btn fav-btn" + (faved ? " active" : ""),
    type: "button",
    text: faved ? "★ 已收藏" : "☆ 收藏",
    onclick: () => {
      const on = toggleFavorite(d);
      favBtn.textContent = on ? "★ 已收藏" : "☆ 收藏";
      favBtn.classList.toggle("active", on);
      showToast(on ? "已加入收藏" : "已取消收藏");
    },
  });

  const info = h(
    "div",
    { class: "detail-info" },
    h("h1", { text: d.name }),
    meta,
    d.intro ? h("p", { class: "detail-intro", text: d.intro }) : null,
    h(
      "div",
      { class: "detail-section" },
      h("h2", {}, "播放源 ", h("span", { text: `${d.players.length} 个` })),
      h(
        "div",
        { class: "source-tabs" },
        d.players.map((p, i) => {
          const btn = h("button", {
            class: "source-tab" + (i === 0 ? " active" : ""),
            type: "button",
            text: `${p.name} (${p.count})`,
            title: p.remark || p.name,
            onclick: () => selectSource(i),
          });
          state.sourceButtons.push(btn);
          return btn;
        })
      )
    ),
    h(
      "div",
      { class: "detail-section" },
      h("h2", {}, "选集 ", h("span", { id: "epCount" })),
      h("div", { class: "episodes", id: "episodesWrap" }),
      h(
        "div",
        { class: "play-row" },
        h("button", {
          class: "primary-btn",
          type: "button",
          text: "播放",
          onclick: () => {
            const p = state.detail.players[state.playerIndex];
            if (!p) return;
            playEpisode(state.playerIndex, p.episodes[0] || null);
          },
        }),
        favBtn
      )
    )
  );

  view.append(h("div", { class: "detail-layout" }, poster, info));
  renderEpisodes();
}

function selectSource(i) {
  state.playerIndex = i;
  state.sourceButtons.forEach((b, n) => b.classList.toggle("active", n === i));
  renderEpisodes();
}

function renderEpisodes() {
  const d = state.detail;
  if (!d) return;
  const p = d.players[state.playerIndex];
  const wrap = $("#episodesWrap");
  if (!wrap) return;
  wrap.replaceChildren();
  $("#epCount").textContent = p ? `${p.episodes.length} 集` : "";
  if (!p || !p.episodes.length) {
    wrap.append(h("div", { class: "muted", text: "该源没有分集列表，可直接播放" }));
    return;
  }
  for (const ep of p.episodes) {
    wrap.append(
      h("button", {
        class: "episode-btn",
        type: "button",
        text: ep.name,
        title: ep.name,
        onclick: () => playEpisode(state.playerIndex, ep),
      })
    );
  }
}

/* ------------------------------------------------------------------ */
/* player                                                              */
/* ------------------------------------------------------------------ */
function openPlayerShell(title) {
  $("#playerTitle").textContent = title;
  $("#playerOverlay").classList.remove("hidden");
  $("#playerStatus").textContent = "";
}

function setPlayerStatus(msg, error = false) {
  const el = $("#playerStatus");
  el.textContent = msg || "";
  el.style.color = error ? "#ffb3ae" : "#dfe1e8";
}

async function playEpisode(playerIndex, ep, res, startAt) {
  const d = state.detail;
  if (!d) return;
  const p = d.players[playerIndex];
  if (!p) return;
  const title = `${d.name}${ep ? " · " + ep.name : ""}`;
  openPlayerShell(title);
  setPlayerStatus("正在解析播放地址…");
  try {
    const data = await api("/api/play", {
      vodId: d.id,
      epId: ep ? ep.epId : null,
      kind: p.kind,
      res,
    });
    let resume = startAt;
    if (resume == null) {
      const saved = getProgress(d.id, ep ? ep.epId : null);
      if (saved && saved.position > 5 &&
          (!saved.duration || saved.position < saved.duration - 10)) {
        resume = saved.position;
      }
    }
    const entry = {
      id: d.id,
      name: d.name,
      cover: d.cover,
      score: d.score,
      remark: d.remark,
      flags: d.flags || [d.year, d.area].filter(Boolean).join(" / "),
      kind: p.kind,
      player: p.name,
      epId: ep ? ep.epId : null,
      epName: ep ? ep.name : "正片",
      res: data.res,
      position: resume || 0,
      duration: 0,
      updatedAt: Date.now(),
    };
    state.playing = { playerIndex, ep, data, entry, resumeAt: resume || 0 };
    state.recovered = false;
    lastSaveAt = resume || 0;
    $("#playerTitle").textContent = `${d.name}${data.epName ? " · " + data.epName : ""} · ${data.player}`;
    renderQualities(data.qualities || [], data.res);
    updateEpisodeNav();
    loadStream(data.url);
  } catch (e) {
    setPlayerStatus("播放失败：" + e.message, true);
    $("#qualityRow").replaceChildren();
  }
}

function loadStream(url) {
  const video = $("#video");
  if (state.hls) {
    state.hls.destroy();
    state.hls = null;
  }
  video.pause();
  video.removeAttribute("src");
  video.load();
  setPlayerStatus("");

  if (!url || !window.Hls && !video.canPlayType("application/vnd.apple.mpegurl")) {
    if (!window.Hls && !video.canPlayType("application/vnd.apple.mpegurl")) {
      setPlayerStatus("当前浏览器不支持 HLS，请使用 Chrome/Firefox/Edge。", true);
      return;
    }
  }
  if (!url) {
    setPlayerStatus("没有播放地址", true);
    return;
  }

  const src = "/api/proxy?url=" + encodeURIComponent(url);
  if (window.Hls && Hls.isSupported()) {
    const hls = new Hls({
      enableWorker: true,
      lowLatencyMode: false,
      maxBufferLength: 30,
      backBufferLength: 30,
    });
    state.hls = hls;
    hls.loadSource(src);
    hls.attachMedia(video);
    hls.on(Hls.Events.MANIFEST_PARSED, () => {
      setPlayerStatus("");
      video.play().catch((e) => {
        if (e && e.name === "NotAllowedError") {
          setPlayerStatus("浏览器拦截了自动播放，点播放键继续");
        }
      });
    });
    hls.on(Hls.Events.ERROR, (_evt, data) => {
      if (!data || !data.fatal) return;
      if (data.type === Hls.ErrorTypes.MEDIA_ERROR && !state.recovered) {
        state.recovered = true;
        try {
          hls.recoverMediaError();
          return;
        } catch {}
      }
      setPlayerStatus("播放出错：" + (data.details || data.type || "未知错误"), true);
    });
  } else if (video.canPlayType("application/vnd.apple.mpegurl")) {
    video.src = src;
    video.play().catch((e) => {
      if (e && e.name === "NotAllowedError") {
        setPlayerStatus("浏览器拦截了自动播放，点播放键继续");
      }
    });
  } else {
    setPlayerStatus("当前浏览器不支持 HLS", true);
  }
}

function renderQualities(options, selected) {
  const row = $("#qualityRow");
  row.replaceChildren();
  for (const q of options || []) {
    const active = String(q.res) === String(selected);
    row.append(
      h("button", {
        class: "chip" + (active ? " active" : ""),
        type: "button",
        text: q.name,
        onclick: () => {
          if (!state.playing) return;
          const at = $("#video").currentTime;
          const start = Number.isFinite(at) && at > 0 ? at : undefined;
          playEpisode(state.playing.playerIndex, state.playing.ep, q.res, start);
        },
      })
    );
  }
}

function updateEpisodeNav() {
  const prev = $("#prevEp");
  const next = $("#nextEp");
  prev.disabled = true;
  next.disabled = true;
  prev.onclick = null;
  next.onclick = null;
  if (!state.playing) return;
  const d = state.detail;
  const p = d && d.players[state.playing.playerIndex];
  const ep = state.playing.ep;
  if (!p || !ep) return;
  const idx = p.episodes.findIndex((e) => e.epId === ep.epId);
  if (idx > 0) {
    prev.disabled = false;
    prev.onclick = () => playEpisode(state.playing.playerIndex, p.episodes[idx - 1]);
  }
  if (idx >= 0 && idx < p.episodes.length - 1) {
    next.disabled = false;
    next.onclick = () => playEpisode(state.playing.playerIndex, p.episodes[idx + 1]);
  }
}

function closePlayer() {
  const video = $("#video");
  if (state.playing) {
    const t = video.currentTime;
    const dur = video.duration;
    if (Number.isFinite(t) && Number.isFinite(dur) && dur > 0) {
      savePlaybackProgress({ ...state.playing.entry, position: t, duration: dur }, t, dur);
    }
  }
  if (state.hls) {
    state.hls.destroy();
    state.hls = null;
  }
  video.pause();
  video.removeAttribute("src");
  video.load();
  exitFloat(false);
  if (document.pictureInPictureElement && document.exitPictureInPicture) {
    document.exitPictureInPicture().catch(() => {});
  }
  $("#playerOverlay").classList.add("hidden");
  state.playing = null;
  setPlayerStatus("");
}

async function copyStream() {
  if (!state.playing || !state.playing.data || !state.playing.data.url) return;
  try {
    await navigator.clipboard.writeText(state.playing.data.url);
    showToast("播放地址已复制（有时效）");
  } catch {
    showToast("复制失败，请手动从控制台查看", true);
  }
}

/* ------------------------------------------------------------------ */
/* wiring                                                              */
/* ------------------------------------------------------------------ */
$("#searchForm").addEventListener("submit", (e) => {
  e.preventDefault();
  doSearch($("#searchInput").value);
});
$("#homeBtn").addEventListener("click", showHome);
$("#brand").addEventListener("click", showHome);
$("#historyBtn").addEventListener("click", showHistory);
$("#favBtn").addEventListener("click", showFavorites);
$("#playerClose").addEventListener("click", closePlayer);
$("#copyStream").addEventListener("click", copyStream);
$("#playerOverlay").addEventListener("click", (e) => {
  if (isFloating()) return;
  if (e.target === $("#playerOverlay")) closePlayer();
});
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && !$("#playerOverlay").classList.contains("hidden")) closePlayer();
});

/* Progress: save every ~5s, resume on loadedmetadata, clear on finish. */
const videoEl = $("#video");
let lastSaveAt = 0;

/* ------------------------------------------------------------------ */
/* floating player / picture-in-picture                                */
/* ------------------------------------------------------------------ */
const playerOverlay = $("#playerOverlay");
const playerShell = $("#playerShell");
const playerTop = $("#playerTop");
const floatBtn = $("#floatBtn");
const pipBtn = $("#pipBtn");
const resizeHandle = $("#resizeHandle");
const FLOAT_MARGIN = 12;
const FLOAT_BAR_HIDE_MS = 2500;
let floatGesture = null;
let floatHideTimer = null;

function isFloating() {
  return playerOverlay.classList.contains("floating");
}

function clampNumber(v, lo, hi) {
  return Math.max(lo, Math.min(hi, v));
}

function maxFloatWidth() {
  const byWidth = window.innerWidth - FLOAT_MARGIN * 2;
  // The title bar overlays the video, so only the video height matters.
  const byHeight = (window.innerHeight - FLOAT_MARGIN * 2 - 2) * (16 / 9);
  return Math.max(240, Math.min(byWidth, byHeight));
}

function clearFloatBarTimer() {
  if (floatHideTimer) {
    clearTimeout(floatHideTimer);
    floatHideTimer = null;
  }
}

function scheduleFloatBarHide() {
  clearFloatBarTimer();
  if (!isFloating() || !state.playing || videoEl.paused) return;
  floatHideTimer = setTimeout(() => {
    floatHideTimer = null;
    if (!isFloating() || !state.playing || videoEl.paused) return;
    if (floatGesture) return;
    if (playerTop.contains(document.activeElement)) {
      showFloatBar(true);
      return;
    }
    playerOverlay.classList.add("title-hidden");
  }, FLOAT_BAR_HIDE_MS);
}

function showFloatBar(autoHide = true) {
  if (!isFloating()) return;
  playerOverlay.classList.remove("title-hidden");
  clearFloatBarTimer();
  if (autoHide) scheduleFloatBarHide();
}

function placeFloat(width, x, y) {
  playerShell.style.width = Math.round(width) + "px";
  const h = playerShell.offsetHeight;
  const maxX = Math.max(FLOAT_MARGIN, window.innerWidth - width - FLOAT_MARGIN);
  const maxY = Math.max(FLOAT_MARGIN, window.innerHeight - h - FLOAT_MARGIN);
  const left = clampNumber(Number.isFinite(x) ? x : maxX, FLOAT_MARGIN, maxX);
  const top = clampNumber(Number.isFinite(y) ? y : maxY, FLOAT_MARGIN, maxY);
  playerShell.style.left = Math.round(left) + "px";
  playerShell.style.top = Math.round(top) + "px";
}

function saveFloatGeometry() {
  if (!isFloating()) return;
  const rect = playerShell.getBoundingClientRect();
  writeJSON(LS_FLOAT, {
    w: Math.round(rect.width),
    x: Math.round(rect.left),
    y: Math.round(rect.top),
  });
}

function enterFloat() {
  if (!state.playing || isFloating()) return;
  playerOverlay.classList.add("floating");
  floatBtn.textContent = "还原";
  const saved = readJSON(LS_FLOAT, null);
  const vw = window.innerWidth;
  const minW = Math.min(300, vw - FLOAT_MARGIN * 2);
  const width = clampNumber(
    saved && Number.isFinite(saved.w) ? saved.w : Math.min(480, Math.max(320, vw * 0.32)),
    minW,
    maxFloatWidth()
  );
  playerShell.style.width = Math.round(width) + "px";
  const h = playerShell.offsetHeight;
  const x = saved && Number.isFinite(saved.x) ? saved.x : vw - width - FLOAT_MARGIN;
  const y = saved && Number.isFinite(saved.y) ? saved.y : window.innerHeight - h - FLOAT_MARGIN;
  placeFloat(width, x, y);
  saveFloatGeometry();
  showFloatBar(true);
  showToast("已切换为浮窗：拖标题栏移动，拖右下角缩放");
}

function exitFloat(notify = false) {
  if (!isFloating()) return;
  clearFloatBarTimer();
  playerOverlay.classList.remove("floating", "dragging", "title-hidden");
  floatBtn.textContent = "浮窗";
  playerShell.style.width = "";
  playerShell.style.left = "";
  playerShell.style.top = "";
  floatGesture = null;
  if (notify) showToast("已还原播放器");
}

floatBtn.addEventListener("click", () => {
  if (isFloating()) exitFloat(true);
  else enterFloat();
});

/* In float mode the title bar behaves like the native controls: auto-hide
   while playing, reappear on pointer movement, stay visible when paused. */
playerShell.addEventListener("pointerenter", () => {
  if (isFloating()) showFloatBar(true);
});
playerShell.addEventListener("pointermove", (e) => {
  if (!isFloating()) return;
  showFloatBar(!e.target.closest("#playerTop"));
});
playerShell.addEventListener("pointerdown", () => {
  if (isFloating()) showFloatBar(true);
});
playerShell.addEventListener("pointerleave", () => {
  if (isFloating()) scheduleFloatBarHide();
});
playerTop.addEventListener("pointerenter", () => {
  if (isFloating()) showFloatBar(false);
});
playerTop.addEventListener("pointerleave", () => {
  if (isFloating()) scheduleFloatBarHide();
});
playerTop.addEventListener("focusin", () => {
  if (isFloating()) showFloatBar(false);
});
playerTop.addEventListener("focusout", () => {
  if (isFloating()) scheduleFloatBarHide();
});

videoEl.addEventListener("play", () => {
  if (isFloating()) showFloatBar(true);
});
videoEl.addEventListener("pause", () => {
  if (isFloating()) showFloatBar(false);
});
videoEl.addEventListener("ended", () => {
  if (isFloating()) showFloatBar(false);
});

playerTop.addEventListener("pointerdown", (e) => {
  if (!isFloating() || e.button !== 0 || e.target.closest("button")) return;
  e.preventDefault();
  showFloatBar(false);
  const rect = playerShell.getBoundingClientRect();
  floatGesture = {
    type: "move",
    id: e.pointerId,
    sx: e.clientX,
    sy: e.clientY,
    left: rect.left,
    top: rect.top,
  };
  try { playerTop.setPointerCapture(e.pointerId); } catch {}
  playerOverlay.classList.add("dragging");
});

playerTop.addEventListener("pointermove", (e) => {
  const g = floatGesture;
  if (!g || g.type !== "move" || e.pointerId !== g.id) return;
  e.preventDefault();
  const w = playerShell.offsetWidth;
  const h = playerShell.offsetHeight;
  const x = clampNumber(
    g.left + e.clientX - g.sx,
    FLOAT_MARGIN,
    Math.max(FLOAT_MARGIN, window.innerWidth - w - FLOAT_MARGIN)
  );
  const y = clampNumber(
    g.top + e.clientY - g.sy,
    FLOAT_MARGIN,
    Math.max(FLOAT_MARGIN, window.innerHeight - h - FLOAT_MARGIN)
  );
  playerShell.style.left = Math.round(x) + "px";
  playerShell.style.top = Math.round(y) + "px";
});

function endFloatMove(e) {
  const g = floatGesture;
  if (!g || g.type !== "move" || e.pointerId !== g.id) return;
  floatGesture = null;
  playerOverlay.classList.remove("dragging");
  try { playerTop.releasePointerCapture(e.pointerId); } catch {}
  saveFloatGeometry();
  showFloatBar(playerTop.matches(":hover") ? false : true);
}
playerTop.addEventListener("pointerup", endFloatMove);
playerTop.addEventListener("pointercancel", endFloatMove);

playerTop.addEventListener("dblclick", (e) => {
  if (isFloating() && !e.target.closest("button")) exitFloat(true);
});

resizeHandle.addEventListener("pointerdown", (e) => {
  if (!isFloating() || e.button !== 0) return;
  e.preventDefault();
  e.stopPropagation();
  showFloatBar(false);
  const rect = playerShell.getBoundingClientRect();
  floatGesture = {
    type: "resize",
    id: e.pointerId,
    sx: e.clientX,
    sy: e.clientY,
    w: rect.width,
    left: rect.left,
    top: rect.top,
  };
  try { resizeHandle.setPointerCapture(e.pointerId); } catch {}
  playerOverlay.classList.add("dragging");
});

resizeHandle.addEventListener("pointermove", (e) => {
  const g = floatGesture;
  if (!g || g.type !== "resize" || e.pointerId !== g.id) return;
  e.preventDefault();
  const dx = e.clientX - g.sx;
  const dy = e.clientY - g.sy;
  // Resize on the dominant axis, keeping the video at 16:9.
  const byX = dx;
  const byY = dy * (16 / 9);
  const delta = Math.abs(byX) >= Math.abs(byY) ? byX : byY;
  const minW = Math.min(280, window.innerWidth - FLOAT_MARGIN * 2);
  const maxByWidth = window.innerWidth - g.left - FLOAT_MARGIN;
  const maxByHeight = (window.innerHeight - g.top - FLOAT_MARGIN - 2) * (16 / 9);
  const maxW = Math.max(minW, Math.min(maxByWidth, maxByHeight));
  const w = clampNumber(g.w + delta, minW, maxW);
  playerShell.style.width = Math.round(w) + "px";
});

function endFloatResize(e) {
  const g = floatGesture;
  if (!g || g.type !== "resize" || e.pointerId !== g.id) return;
  floatGesture = null;
  playerOverlay.classList.remove("dragging");
  try { resizeHandle.releasePointerCapture(e.pointerId); } catch {}
  saveFloatGeometry();
  showFloatBar(true);
}
resizeHandle.addEventListener("pointerup", endFloatResize);
resizeHandle.addEventListener("pointercancel", endFloatResize);

window.addEventListener("resize", () => {
  if (!isFloating()) return;
  const w = Math.min(playerShell.offsetWidth, maxFloatWidth());
  playerShell.style.width = Math.round(w) + "px";
  const h = playerShell.offsetHeight;
  const left = clampNumber(
    parseFloat(playerShell.style.left) || 0,
    FLOAT_MARGIN,
    Math.max(FLOAT_MARGIN, window.innerWidth - w - FLOAT_MARGIN)
  );
  const top = clampNumber(
    parseFloat(playerShell.style.top) || 0,
    FLOAT_MARGIN,
    Math.max(FLOAT_MARGIN, window.innerHeight - h - FLOAT_MARGIN)
  );
  playerShell.style.left = Math.round(left) + "px";
  playerShell.style.top = Math.round(top) + "px";
  saveFloatGeometry();
});

/* Native picture-in-picture: an OS-level float that is resizable by the OS. */
function syncPipButton() {
  pipBtn.textContent = document.pictureInPictureElement ? "退出画中画" : "画中画";
}
if (!document.pictureInPictureEnabled || !videoEl.requestPictureInPicture) {
  pipBtn.classList.add("hidden");
} else {
  pipBtn.addEventListener("click", async () => {
    if (!state.playing) return;
    try {
      if (document.pictureInPictureElement) await document.exitPictureInPicture();
      else await videoEl.requestPictureInPicture();
    } catch (e) {
      showToast("画中画打开失败：" + (e.message || e.name || "未知错误"), true);
    }
  });
  videoEl.addEventListener("enterpictureinpicture", syncPipButton);
  videoEl.addEventListener("leavepictureinpicture", syncPipButton);
}

function tryResume() {
  if (!state.playing) return;
  const at = state.playing.resumeAt || 0;
  if (at <= 5) return;
  const dur = videoEl.duration;
  // hls.js can expose Infinity here until the manifest's duration arrives;
  // durationchange/canplay call this again.
  if (!Number.isFinite(dur) || dur <= 0) return;
  if (at < dur - 5) {
    try {
      videoEl.currentTime = at;
      showToast(`已从 ${fmtTime(at)} 继续播放`);
    } catch {
      // Not seekable yet; durationchange/canplay will retry.
      return;
    }
  }
  state.playing.resumeAt = 0;
  lastSaveAt = videoEl.currentTime || 0;
}

videoEl.addEventListener("loadedmetadata", tryResume);
videoEl.addEventListener("durationchange", tryResume);
videoEl.addEventListener("canplay", tryResume);

videoEl.addEventListener("timeupdate", () => {
  const p = state.playing;
  if (!p) return;
  const t = videoEl.currentTime;
  const dur = videoEl.duration;
  if (!Number.isFinite(t) || !Number.isFinite(dur) || dur <= 0) return;
  if (Math.abs(t - lastSaveAt) < 5) return;
  lastSaveAt = t;
  savePlaybackProgress({ ...p.entry, position: t, duration: dur }, t, dur);
});

videoEl.addEventListener("pause", () => {
  const p = state.playing;
  if (!p) return;
  const t = videoEl.currentTime;
  const dur = videoEl.duration;
  if (Number.isFinite(t) && Number.isFinite(dur) && dur > 0) {
    savePlaybackProgress({ ...p.entry, position: t, duration: dur }, t, dur);
  }
});

videoEl.addEventListener("ended", () => {
  const p = state.playing;
  if (!p) return;
  const dur = videoEl.duration;
  if (Number.isFinite(dur) && dur > 0) {
    savePlaybackProgress({ ...p.entry, position: dur, duration: dur }, dur, dur);
    const map = getProgressMap();
    delete map[pkey(p.entry.id, p.entry.epId)];
    saveProgressMap(map);
  }
});

$("#restartBtn").addEventListener("click", () => {
  if (!state.playing) return;
  state.playing.resumeAt = 0;
  lastSaveAt = 0;
  try {
    videoEl.currentTime = 0;
    videoEl.play().catch(() => {});
  } catch {}
  showToast("从头播放");
});

/* deep links for testing / sharing:
   ?category=2  ?vodId=488394&ep=9  ?q=走马上任 */
(async function boot() {
  renderCategoryNav();
  const params = new URLSearchParams(location.search);
  const view = params.get("view");
  const cat = params.get("category");
  const vod = params.get("vodId");
  const q = params.get("q");
  if (view === "history") {
    showHistory();
  } else if (view === "favorites") {
    showFavorites();
  } else if (cat) {
    const id = parseInt(cat, 10);
    const c = CATEGORIES.find((x) => x.id === id);
    await openCategory(id, c ? c.name : `分类 ${id}`);
  } else if (vod) {
    const d = await openDetail(vod);
    const epParam = params.get("ep");
    if (d && epParam) {
      const n = parseInt(epParam, 10);
      const p = d.players[0];
      if (p && p.episodes[n - 1]) playEpisode(0, p.episodes[n - 1]);
    }
  } else if (q) {
    $("#searchInput").value = q;
    await doSearch(q);
  } else {
    await showHome();
  }
})();
