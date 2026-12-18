/* watchlist2streaming – lightweight web client.
 * The server stores profiles and looks films up; everything you click here
 * (search, filters, paging) runs in the browser, so the Pi stays idle. */
"use strict";

const OFFER_TYPES = ["flatrate", "free", "ads", "rent", "buy"];
const GENRES = ["drama", "comedy", "horror", "thriller", "action", "romance", "scifi", "fantasy", "crime", "mystery",
  "animation", "documentary", "family", "history", "music", "christmas"];
const GENRE_ICONS = { christmas: "🎄 " };
const SHOW_MODES = ["matching", "all", "none"];
const SORTS = ["added_desc", "added_asc", "title", "year", "rating"];
const PAGE_SIZES = [12, 24, 48, 96, 0];

const state = {
  config: null,
  strings: {},
  lang: localStorage.getItem("w2s.lang") || (navigator.language || "en").slice(0, 2),
  profiles: [],
  profile: null, // server view of the open profile
  filters: null,
  showFilters: false,
  page: 1,
  tab: "films",
  pollTimer: null,
  swipe: null, // { keys, answers, done } while swiping; kept for this browser tab only
  listSel: null, // ids of the lists whose films are shown (null: the default ones)
  night: null, // movie night: { code, view, films, seen, results } while taking part
  nightTimer: null,
};

/* ------------------------------------------------------------------ helpers */
function t(key, values) {
  const table = state.strings[state.lang] || state.strings.en || {};
  let text = table[key] ?? (state.strings.en || {})[key] ?? key;
  if (values) text = text.replace(/\{(\w+)\}/g, (m, name) => (name in values ? String(values[name]) : m));
  return text;
}

/** Create an element. Text is always set with textContent, never as HTML. */
function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") el.className = value;
    else if (key.startsWith("on")) el.addEventListener(key.slice(2), value);
    else if (key === "href" || key === "src") {
      if (safeUrl(value)) el.setAttribute(key, value);
    } else if (value === true) el.setAttribute(key, "");
    else el.setAttribute(key, value);
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    el.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return el;
}

function safeUrl(url) {
  return typeof url === "string" && (/^https?:\/\//i.test(url) || url.startsWith("/"));
}

/** Tiny bold-markdown support for texts like "**Heads-up:** …". */
function rich(text) {
  return text.split(/\*\*(.+?)\*\*/g).map((part, i) => (i % 2 ? h("b", {}, part) : part));
}

function fold(text) {
  return (text || "").normalize("NFKD").replace(/[̀-ͯ]/g, "").toLowerCase();
}

function toast(message) {
  const el = h("div", { class: "toast", role: "status" }, message);
  document.body.append(el);
  setTimeout(() => el.remove(), 2500);
}

// Locale for dates and prices: English uses day-first dates and euro formatting like Ireland.
function intlLocale() {
  return { en: "en-GB", de: "de-DE" }[state.lang] || state.lang;
}

function formatDate(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  return isNaN(d) ? iso : d.toLocaleString(intlLocale(), {
    dateStyle: "medium", timeStyle: "short",
  });
}

function priceLabel(offer) {
  if (offer.price === null || offer.price === undefined) return "";
  return new Intl.NumberFormat(state.lang === "en" ? "en-IE" : intlLocale(), {
    style: "currency", currency: offer.currency || "EUR",
  }).format(offer.price);
}

async function api(method, path, body, raw = false) {
  const options = { method, headers: {}, credentials: "same-origin" };
  if (body !== undefined) {
    if (raw) {
      options.body = body;
      options.headers["Content-Type"] = body instanceof Blob ? "application/zip" : "text/csv";
    } else {
      options.body = JSON.stringify(body);
      options.headers["Content-Type"] = "application/json";
    }
  }
  const response = await fetch("/api" + path, options);
  const data = await response.json().catch(() => ({}));
  if (response.status === 401) {
    renderLogin();
    throw new Error("login required");
  }
  if (response.status === 403 && data.locked) {
    const id = (path.match(/^\/profiles\/([a-z0-9-]+)/) || [])[1];
    if (id) renderUnlock(id);
    throw new Error("profile locked");
  }
  if (!response.ok) throw new Error(data.error || response.statusText);
  return data;
}

/* ------------------------------------------------------------------ start */
async function init() {
  [state.config, state.strings] = await Promise.all([api("GET", "/config"), api("GET", "/i18n")]);
  setLanguage(state.strings[state.lang] ? state.lang : "en");
  if (state.config.auth_required && !state.config.authenticated) return renderLogin();
  await loadProfiles();
}

async function loadProfiles() {
  state.profiles = await api("GET", "/profiles");
  const last = localStorage.getItem("w2s.profile");
  if (last && state.profiles.some((p) => p.id === last)) return openProfile(last);
  renderProfileChooser();
}

function setLanguage(lang) {
  state.lang = lang;
  localStorage.setItem("w2s.lang", lang);
  document.documentElement.lang = lang;
  document.documentElement.dir = (state.config?.rtl_languages || []).includes(lang) ? "rtl" : "ltr";
}

/* ------------------------------------------------------------------ login + profiles */
function renderLogin() {
  const input = h("input", { type: "password", autocomplete: "current-password", placeholder: t("password") });
  const error = h("p", { class: "status error" });
  const submit = async (event) => {
    event.preventDefault();
    try {
      await api("POST", "/login", { password: input.value });
      state.config.authenticated = true;
      await loadProfiles();
    } catch (e) {
      error.textContent = t("login_failed");
    }
  };
  mount(h("form", { class: "center", onsubmit: submit },
    h("h1", {}, "🎬 " + t("app_name")), input, h("button", { class: "primary", type: "submit" }, t("login")), error));
  input.focus();
}

function renderProfileChooser() {
  stopPolling();
  stopNight();
  state.profile = null;
  const name = h("input", { type: "text", placeholder: t("new_profile_placeholder"), maxlength: "40", autocomplete: "username" });
  const password = h("input", { type: "password", placeholder: t("profile_password"), autocomplete: "new-password" });
  const error = h("p", { class: "status error" });
  const create = async (event) => {
    event.preventDefault();
    if (!name.value.trim()) return;
    if (password.value.length < 4) {
      error.textContent = t("password_too_short");
      return;
    }
    try {
      const profile = await api("POST", "/profiles", {
        name: name.value, password: password.value, language: state.lang,
      });
      await openProfile(profile.id);
    } catch (e) {
      error.textContent = e.message;
    }
  };
  mount(h("div", { class: "center" },
    h("h1", {}, "🎬 " + t("choose_profile")),
    h("div", { class: "profiles" },
      state.profiles.map((p) => h("button", { onclick: () => openProfile(p.id) }, (p.has_password ? "🔒 " : "") + p.name))),
    h("form", { class: "stack", onsubmit: create },
      h("h3", {}, t("new_profile")), name, password,
      h("button", { class: "primary", type: "submit" }, t("create"))),
    error));
}

function profileName(id) {
  return (state.profiles.find((p) => p.id === id) || {}).name || id;
}

function renderUnlock(id) {
  stopPolling();
  stopNight();
  state.profile = null;
  const password = h("input", { type: "password", placeholder: t("password"), autocomplete: "current-password" });
  const error = h("p", { class: "status error" });
  const submit = async (event) => {
    event.preventDefault();
    try {
      await api("POST", `/profiles/${id}/unlock`, { password: password.value });
      await openProfile(id);
    } catch (e) {
      error.textContent = e.message === "Wrong password" ? t("login_failed") : e.message;
      password.select();
    }
  };
  mount(h("form", { class: "center", onsubmit: submit },
    h("h1", {}, "🔒 " + profileName(id)),
    h("p", { class: "note" }, t("unlock_prompt")),
    password,
    h("button", { class: "primary", type: "submit" }, t("unlock")),
    error,
    h("button", { type: "button", onclick: switchProfile }, "‹ " + t("back"))));
  password.focus();
}

function renderSetPassword() {
  const p = state.profile;
  const first = h("input", { type: "password", placeholder: t("profile_password"), autocomplete: "new-password" });
  const second = h("input", { type: "password", placeholder: t("repeat_password"), autocomplete: "new-password" });
  const error = h("p", { class: "status error" });
  const submit = async (event) => {
    event.preventDefault();
    if (first.value.length < 4) return (error.textContent = t("password_too_short"));
    if (first.value !== second.value) return (error.textContent = t("passwords_dont_match"));
    try {
      await api("PUT", `/profiles/${p.id}/password`, { new: first.value });
      await openProfile(p.id);
    } catch (e) {
      error.textContent = e.message;
    }
  };
  mount(h("form", { class: "center", onsubmit: submit },
    h("h1", {}, "🔒 " + t("set_password_title")),
    h("p", { class: "note" }, t("set_password_note", { name: p.name })),
    first, second,
    h("button", { class: "primary", type: "submit" }, t("save")),
    error));
  first.focus();
}

// Language menu in the profile's header: a 🌐 button over an invisible native <select>,
// so phones show their own picker. The choice is saved to the profile.
function languagePicker() {
  const menu = h("select", {
    title: t("language"),
    "aria-label": t("language"),
    onchange: async (e) => {
      setLanguage(e.target.value);
      render();
      try {
        await saveSettings({ language: e.target.value });
      } catch (err) {
        toast(err.message);
      }
    },
  }, Object.entries(state.config.languages).map(([id, name]) =>
    h("option", { value: id, selected: id === state.lang }, name)));
  return h("label", { class: "icon-btn lang-btn" }, "🌐", menu);
}

function mount(node) {
  const app = document.getElementById("app");
  app.replaceChildren(node);
}

/* ------------------------------------------------------------------ profile */
async function switchProfile() {
  localStorage.removeItem("w2s.profile");
  stopNight();
  state.profile = null;
  stopPolling();
  await loadProfiles();
}

function defaultFilters() {
  return { query: "", types: [...OFFER_TYPES], providers: [], genres: [], audio: "", subsOnly: false, show: "matching", sort: "added_desc" };
}

async function openProfile(id) {
  const profile = await api("GET", "/profiles/" + id);
  state.profile = profile;
  localStorage.setItem("w2s.profile", id);
  setLanguage(profile.settings.language);
  if (!profile.has_password) return renderSetPassword();
  try {
    state.filters = { ...defaultFilters(), ...JSON.parse(localStorage.getItem("w2s.filters." + id) || "{}") };
  } catch {
    state.filters = defaultFilters();
  }
  state.page = 1;
  state.swipe = loadSwipe(id);
  try {
    state.listSel = JSON.parse(localStorage.getItem("w2s.lists." + id) || "null");
  } catch {
    state.listSel = null;
  }
  stopNight();
  render();
  watchStatus(profile.status);
  askSubscriptions();
  const lastNight = sessionStorage.getItem("w2s.night." + id);
  if (lastNight && (profile.nights || []).includes(lastNight)) nightOpen(lastNight).catch(() => {});
}

async function reloadProfile() {
  if (!state.profile) return;
  state.profile = await api("GET", "/profiles/" + state.profile.id);
  render();
}

function saveFilters() {
  localStorage.setItem("w2s.filters." + state.profile.id, JSON.stringify(state.filters));
}

async function saveSettings(values) {
  const settings = await api("PUT", `/profiles/${state.profile.id}/settings`, values);
  state.profile.settings = settings;
  const status = await api("GET", `/profiles/${state.profile.id}/status`);
  watchStatus(status);
  return settings;
}

/* ------------------------------------------------------------------ status polling */
function stopPolling() {
  clearTimeout(state.pollTimer);
  state.pollTimer = null;
}

function stopNight() {
  clearInterval(state.nightTimer);
  state.nightTimer = null;
  state.night = null;
}

function watchStatus(status) {
  stopPolling();
  if (!state.profile) return;
  const before = state.profile.status || {};
  const wasBusy = ["queued", "running"].includes(before.state);
  // a refresh can finish between two looks (e.g. all titles cached): notice it by its end time
  const finishedSince = status.finished_at && status.finished_at !== before.finished_at;
  state.profile.status = status;
  renderStatus();
  if (["queued", "running"].includes(status.state)) {
    state.pollTimer = setTimeout(async () => {
      try {
        watchStatus(await api("GET", `/profiles/${state.profile.id}/status`));
      } catch { /* keep the page usable if the Pi hiccups */ }
    }, 2000);
  } else if (wasBusy || finishedSince) {
    reloadProfile();
  }
}

function renderStatus() {
  const el = document.getElementById("status");
  if (!el || !state.profile) return;
  const s = state.profile.status || {};
  el.className = "status";
  let text;
  if (s.state === "queued") {
    text = t("status_queued") + (s.behind ? ` (${s.behind.profile}: ${s.behind.done}/${s.behind.total || "…"})` : "");
  }
  else if (s.state === "running" && s.phase === "sync") text = t("status_sync");
  else if (s.state === "running" && s.phase === "ratings") text = t("loading_ratings", { done: s.done || 0, total: s.total || "…" });
  else if (s.state === "running") text = t("status_running", { done: s.done || 0, total: s.total || "…" });
  else if (s.error) {
    text = t("status_error", { error: s.error });
    el.className = "status error";
  } else if (state.profile.refreshed_at) text = t("status_updated", { when: formatDate(state.profile.refreshed_at) });
  else text = state.profile.films.length ? t("status_never") : "";
  const children = [text];
  if (s.warning) children.push(h("div", { class: "status error" }, t("sync_failed", { error: s.warning })));
  if (s.ratings_error && !["queued", "running"].includes(s.state)) {
    children.push(h("div", { class: "note" }, t("ratings_failed", { error: s.ratings_error })));
  }
  const failed = state.profile.films.filter((f) => f.availability?.error).length;
  if (failed && !["queued", "running"].includes(s.state)) {
    // Failed lookups aren't cached, so a normal refresh retries just those films.
    children.push(h("div", { class: "status error" }, t("lookup_errors_lite", { count: failed }), " ",
      h("button", {
        class: "inline-btn",
        onclick: async () => watchStatus(await api("POST", `/profiles/${state.profile.id}/refresh`, {})),
      }, t("retry"))));
  }
  if (s.state === "running" && s.total) {
    children.push(h("div", { class: "progress" }, h("div", { style: `width:${(100 * (s.done || 0)) / s.total}%` })));
  }
  el.replaceChildren(...children);
}

/* ------------------------------------------------------------------ grouping (mirrors grouping.py) */
function groupOf(name) {
  return (state.profile.provider_groups || {})[name] || name;
}

function simplify() {
  return Boolean(state.profile.settings.simplify_services);
}

function groupOffers(offers) {
  const best = new Map();
  for (const offer of offers) {
    const grouped = { ...offer, provider: groupOf(offer.provider) };
    const key = grouped.provider + "\u0000" + grouped.type;
    const current = best.get(key);
    if (!current || (grouped.price != null && (current.price == null || grouped.price < current.price))) {
      best.set(key, grouped);
    }
  }
  return [...best.values()].sort((a, b) =>
    OFFER_TYPES.indexOf(a.type) - OFFER_TYPES.indexOf(b.type) || (a.price || 0) - (b.price || 0) ||
    a.provider.localeCompare(b.provider));
}

function showYoutube() {
  return state.profile.settings.show_youtube !== false;
}

function hasYoutube(film) {
  return (film.availability?.offers || []).some((o) => o.provider === YOUTUBE);
}

/** All films of the profile: without YouTube when it is switched off, with grouped services when "Simplify services" is on. */
let allFilmsCache = null;  // [inputs, result]: render() asks for the films many times, 2000 films add up

function allFilms() {
  const inputs = [state.profile.films, showYoutube(), simplify(), state.profile.provider_groups];
  if (allFilmsCache && allFilmsCache[0].every((v, i) => v === inputs[i])) return allFilmsCache[1];
  const all = buildAllFilms();
  allFilmsCache = [inputs, all];
  return all;
}

function buildAllFilms() {
  let all = state.profile.films;
  if (!showYoutube()) {  // the films keep everything else; a film only on YouTube then has no offer
    all = all.map((film) => (hasYoutube(film)
      ? { ...film, availability: { ...film.availability, offers: film.availability.offers.filter((o) => o.provider !== YOUTUBE) } }
      : film));
  }
  if (!simplify()) return all;
  return all.map((film) => (film.availability
    ? { ...film, availability: { ...film.availability, offers: groupOffers(film.availability.offers || []) } }
    : film));
}

/** The films of the lists chosen above the films. */
function films() {
  const all = allFilms();
  if ((state.profile.lists || []).length < 2) return all;
  const chosen = selectedLists();
  return all.filter((f) => (f.lists || []).some((id) => chosen.has(id)));
}

/* ------------------------------------------------------------------ lists */
const SOURCE_KINDS = ["watchlist", "letterboxd", "import"];

function listName(meta) {
  if (meta.kind === "watchlist") return t("list_watchlist");
  if (meta.kind === "swipe" || meta.kind === "night") return listLabel(meta);
  return meta.name || meta.url || meta.id;
}

function selectedLists() {
  const lists = state.profile.lists || [];
  const ids = new Set(lists.map((m) => m.id));
  const chosen = (state.listSel || []).filter((id) => ids.has(id));
  return new Set(chosen.length ? chosen : lists.filter((m) => SOURCE_KINDS.includes(m.kind)).map((m) => m.id));
}

function setSelectedLists(ids) {
  state.listSel = [...ids];
  localStorage.setItem("w2s.lists." + state.profile.id, JSON.stringify(state.listSel));
  state.page = 1;
  render();
}

function listChips() {
  const lists = state.profile.lists || [];
  if (lists.length < 2) return null;
  const chosen = selectedLists();
  const order = (m) => (SOURCE_KINDS.includes(m.kind) ? 0 : 1);
  return h("div", { class: "chips list-chips" },
    [...lists].sort((a, b) => order(a) - order(b)).map((m) => h("button", {
      class: "chip-toggle" + (chosen.has(m.id) ? " on" : ""),
      onclick: () => {
        const next = new Set(chosen);
        if (next.has(m.id)) next.delete(m.id);
        else next.add(m.id);
        if (next.size) setSelectedLists(next);
      },
    }, `${listName(m)} (${m.count})`)));
}

function listsCaption(film) {
  const lists = state.profile.lists || [];
  if (lists.length < 2 || !(film.lists || []).length) return null;
  const byId = new Map(lists.map((m) => [m.id, m]));
  const names = film.lists.map((id) => byId.get(id)).filter(Boolean).map(listName);
  return h("div", { class: "caption lists" }, t("list_on", { names: names.join(", ") }));
}

/** Subscriptions as shown (grouped names when simplifying). */
function mySubs() {
  const stored = state.profile.settings.subscriptions;
  return new Set(simplify() ? stored.map(groupOf) : stored);
}

function isSubscribed(provider, subs) {
  return subs.has(provider) || subs.has(groupOf(provider));
}

async function setSimplify(on) {
  state.filters.providers = []; // names change between grouped and single services
  saveFilters();
  await saveSettings({ simplify_services: on });
}

/* ------------------------------------------------------------------ filtering (mirrors filters.py) */
function displayTitle(film) {
  const a = film.availability;
  // the data source's title only when it is in the interface language (JustWatch: German only)
  // movie night cards carry their own: they may come from another profile's results
  const titlesLanguage = film.titles_language ?? state.profile?.titles_language;
  const localized = state.lang !== "en" && titlesLanguage === state.lang;
  return localized && a && a.found && a.title ? a.title : film.name;
}

function offerPasses(offer, f, subs) {
  if (!f.types.includes(offer.type)) return false;
  if (f.providers.length && !f.providers.includes(offer.provider)) return false;
  if (f.subsOnly && !isSubscribed(offer.provider, subs)) return false;
  if (f.audio && !(offer.audio || []).includes(f.audio)) return false;  // unknown audio does not count
  return true;
}

function filteredFilms() {
  const f = state.filters;
  const subs = mySubs();
  const q = fold(f.query.trim());
  const out = [];
  for (const film of films()) {
    const a = film.availability;
    if (q && ![film.name, a?.title, String(film.year || "")].some((s) => fold(s).includes(q))) continue;
    if (f.genres?.length && !(a?.genres || []).some((g) => f.genres.includes(g))) continue;  // any of the ticked genres
    const offers = (a?.offers || []).filter((o) => offerPasses(o, f, subs));
    if (f.show === "matching" && !offers.length) continue;
    if (f.show === "none" && offers.length) continue;
    out.push({ film, offers });
  }
  const added = (x) => x.film.added || "";
  const sorters = {
    added_desc: (x, y) => added(y).localeCompare(added(x)),
    added_asc: (x, y) => added(x).localeCompare(added(y)),
    title: (x, y) => displayTitle(x.film).localeCompare(displayTitle(y.film), state.lang),
    year: (x, y) => (y.film.year || 0) - (x.film.year || 0),
    rating: (x, y) => (y.film.rating ?? -1) - (x.film.rating ?? -1),
  };
  return out.sort(sorters[f.sort] || sorters.added_desc);
}

function includedIn(film, subs) {
  const names = new Set((film.availability?.offers || [])
    .filter((o) => o.type === "flatrate" && isSubscribed(o.provider, subs)).map((o) => o.provider));
  return [...names].sort();
}

function allProviders() {
  const names = new Set();
  for (const film of films()) for (const o of film.availability?.offers || []) names.add(o.provider);
  return [...names].sort((a, b) => a.localeCompare(b, undefined, { sensitivity: "base" }));
}

/* ------------------------------------------------------------------ main view */
function isSwiping() {
  return state.tab === "swipe" && (state.night
    ? !state.night.view.started || (!state.night.results && state.night.view.queue.length > 0)
    : state.swipe && !state.swipe.done && state.swipe.answers.length < state.swipe.keys.length);
}

function render() {
  const p = state.profile;
  const subs = mySubs();
  // while swiping (or in a movie night lobby) the swipe tab gets the whole screen: no counts, no filtering
  const swiping = isSwiping();
  const shown = swiping ? [] : films();
  const visible = swiping ? [] : filteredFilms();

  const header = h("header", {},
    h("h1", {}, "🎬 " + t("app_name")),
    languagePicker(),
    h("button", { class: "icon-btn", title: t("profile"), onclick: switchProfile }, "👤 " + p.name),
    h("button", { class: "icon-btn", title: t("settings"), "aria-label": t("settings"), onclick: openSettings }, "⚙️"));

  const available = shown.filter((f) => f.availability?.offers?.length).length;
  const mine = shown.filter((f) => includedIn(f, subs).length).length;
  const metrics = h("div", { class: "metrics" },
    metric((p.lists || []).length > 1 ? t("metric_total_lists") : t("metric_total"), shown.length),
    metric(t("metric_available"), available),
    metric(t("metric_mine"), subs.size ? mine : "–"),
    metric(t("metric_shown"), visible.length));

  const body = [header, h("div", { id: "status", class: "status" }),
    p.by_admin ? h("p", { class: "note" }, "🛡️ " + t("viewing_as_admin", { name: p.name })) : null];
  if (!p.films.length) {
    body.push(h("div", { class: "empty-state" }, t("get_started_lite"),
      h("p", {}, h("button", { class: "primary", onclick: openSettings }, "⚙️ " + t("settings")))));
  } else {
    if (!swiping) body.push(metrics, listChips(), searchBar(), state.showFilters ? filterPanel() : null);
    body.push(
      h("div", { class: "tabs" },
        tabButton("films", t("tab_films")), tabButton("swipe", t("tab_swipe")),
        tabButton("services", t("tab_services"))),
      state.tab === "films" ? filmsView(visible, subs)
        : state.tab === "swipe" ? (state.night ? nightView(subs) : swipeView(visible, subs))
          : servicesView(subs));
  }
  const youtube = allFilms().some((f) => (f.availability?.offers || []).some((o) => o.provider === YOUTUBE));
  body.push(h("footer", {}, youtube ? h("p", {}, "⚠️ " + t("yt_disclaimer")) : null, t("footer")));
  mount(h("div", { class: "wrap" }, body));
  renderStatus();
}

function metric(label, value) {
  return h("div", { class: "metric" }, h("b", {}, value), h("span", {}, label));
}

function tabButton(id, label) {
  return h("button", { class: state.tab === id ? "on" : "", onclick: () => { state.tab = id; render(); } }, label);
}

function searchBar() {
  const input = h("input", {
    type: "search", placeholder: t("search") + " – " + t("search_placeholder"), value: state.filters.query,
    "aria-label": t("search"),
  });
  input.addEventListener("input", () => {
    state.filters.query = input.value;
    state.page = 1;
    saveFilters();
    rerenderKeepingFocus(input);
  });
  const active = activeFilterCount();
  // its own switch, not a filter: it stays when the filters are cleared
  const on = showYoutube();
  const youtube = on && !state.profile.films.some(hasYoutube) ? null : h("button", {
    class: "yt-toggle" + (on ? " on" : ""), title: t("yt_toggle_title"), "aria-label": t("yt_toggle_title"),
    "aria-pressed": String(on),
    onclick: async () => {
      try {
        await saveSettings({ show_youtube: !on });
        state.filters.providers = state.filters.providers.filter((x) => x !== YOUTUBE);
        saveFilters();
        state.page = 1;
        render();
      } catch (e) {
        toast(e.message);
      }
    },
  }, (on ? "▶️" : "⏸️") + " YouTube");
  const check = h("button", { title: t("check_title"), "aria-label": t("check_title"), onclick: openCheck }, "🔎");
  return h("div", { class: "searchbar" }, input, check, youtube,
    h("button", { onclick: () => { state.showFilters = !state.showFilters; render(); } },
      t("filters_button") + (active ? ` (${active})` : "")));
}

function rerenderKeepingFocus(input) {
  const pos = input.selectionStart;
  render();
  const again = document.querySelector('input[type="search"]');
  if (again) {
    again.focus();
    again.setSelectionRange(pos, pos);
  }
}

/** Audio languages some offer of the profile's films has (none: the data source gives no languages). */
function allAudioLanguages() {
  const codes = new Set();
  for (const film of films()) for (const o of film.availability?.offers || []) for (const c of shownLanguages(o.audio)) codes.add(c);
  return [...codes].sort((a, b) => languageNames([a])[0].localeCompare(languageNames([b])[0], state.lang));
}

function activeFilterCount() {
  const f = state.filters;
  return (f.types.length !== OFFER_TYPES.length) + (f.providers.length > 0) + f.subsOnly + !!f.audio + !!f.genres?.length + (f.show !== "matching");
}

function update(change) {
  change(state.filters);
  state.page = 1;
  saveFilters();
  render();
}

/** Genres some film has (none: the data source gave no genres yet, so there is nothing to filter by). */
function allGenres() {
  const present = new Set();
  for (const film of films()) for (const g of film.availability?.genres || []) present.add(g);
  return GENRES.filter((g) => present.has(g));
}

function genreFilter(f, toggleIn) {
  const genres = allGenres();
  if (!genres.length) return null;
  return h("div", {}, h("label", { class: "title" }, t("genres") + (f.genres?.length ? "" : ` (${t("any_genre")})`)),
    h("div", { class: "chips" }, genres.map((g) =>
      h("button", {
        class: "chip-toggle" + (f.genres?.includes(g) ? " on" : ""),
        onclick: () => update((x) => { x.genres = toggleIn(x.genres || [], g); }),
      }, (GENRE_ICONS[g] || "") + t("genre_" + g)))));
}

function audioFilter(f) {
  const codes = allAudioLanguages();
  if (!codes.length) return null;
  if (f.audio && !codes.includes(f.audio)) codes.push(f.audio);
  return h("label", {}, h("span", { class: "title" }, "🔊 " + t("lang_audio")),
    select(["", ...codes], f.audio || "", (c) => (c ? languageNames([c])[0] : t("any_language")),
      (v) => update((x) => { x.audio = v; })));
}

function filterPanel() {
  const f = state.filters;
  const subs = state.profile.settings.subscriptions;
  const simplifySwitch = h("label", { class: "switch", title: t("simplify_services_help") },
    h("input", {
      type: "checkbox", checked: simplify(),
      onchange: async (e) => { await setSimplify(e.target.checked); state.page = 1; render(); },
    }), t("simplify_services"));
  const toggleIn = (list, value) => (list.includes(value) ? list.filter((v) => v !== value) : [...list, value]);
  return h("div", { class: "filters" },
    h("div", {}, h("label", { class: "title" }, t("offer_type")),
      h("div", { class: "chips" }, OFFER_TYPES.map((type) =>
        h("button", {
          class: "chip-toggle" + (f.types.includes(type) ? " on" : ""),
          onclick: () => update((x) => { x.types = toggleIn(x.types, type); }),
        }, t("offer_" + type))))),
    genreFilter(f, toggleIn),
    h("div", {}, h("label", { class: "title" }, t("services") + (f.providers.length ? "" : ` (${t("any_service")})`)),
      h("div", { class: "chips" }, allProviders().map((name) =>
        h("button", {
          class: "chip-toggle" + (f.providers.includes(name) ? " on" : ""),
          onclick: () => update((x) => { x.providers = toggleIn(x.providers, name); }),
        }, name))), simplifySwitch),
    audioFilter(f),
    h("label", { class: "switch" },
      h("input", {
        type: "checkbox", checked: f.subsOnly, disabled: !subs.length,
        onchange: (e) => update((x) => { x.subsOnly = e.target.checked; }),
      }), t("only_my_subscriptions")),
    h("div", { class: "row" },
      h("label", {}, h("span", { class: "title" }, t("show")),
        select(SHOW_MODES, f.show, (v) => t("show_" + v), (v) => update((x) => { x.show = v; }))),
      h("label", {}, h("span", { class: "title" }, t("sort_by")),
        select(SORTS, f.sort, (v) => t("sort_" + v), (v) => update((x) => { x.sort = v; })))),
    h("div", {}, h("button", { onclick: () => update((x) => Object.assign(x, defaultFilters(), { query: x.query })) },
      t("reset_filters"))));
}

/** A country's name in the page's language ("DE" -> "Deutschland"). */
function countryName(code) {
  try {
    return new Intl.DisplayNames([intlLocale(), "en"], { type: "region" }).of(code) || code;
  } catch {
    return code;
  }
}

function myCountry() {
  return state.profile?.settings?.country || "DE";
}

function select(options, value, label, onChange) {
  return h("select", { onchange: (e) => onChange(e.target.value) },
    options.map((o) => h("option", { value: o, selected: String(o) === String(value) }, label(o))));
}

/* ------------------------------------------------------------------ films */
function filmsView(films, subs) {
  if (!films.length) return h("div", { class: "empty-state" }, t("no_matches"));
  const size = state.profile.settings.page_size || films.length;
  const pages = Math.max(1, Math.ceil(films.length / size));
  state.page = Math.min(state.page, pages);
  const chunk = films.slice((state.page - 1) * size, state.page * size);
  return h("div", {},
    h("div", { class: "grid" }, chunk.map(({ film, offers }) => card(film, offers, subs))),
    pager(pages));
}

function card(film, offers, subs) {
  const a = film.availability;
  const title = displayTitle(film);
  const poster = a?.poster
    ? h("img", { class: "poster", src: a.poster, alt: "", loading: "lazy", referrerpolicy: "no-referrer" })
    : h("div", { class: "poster empty" }, "🎬");
  const body = [h("h3", {}, title, " ", yearLabel(film), ratingBadge(film))];
  if (title !== film.name) body.push(h("div", { class: "caption" }, film.name));
  body.push(listsCaption(film));
  const mine = includedIn(film, subs);
  if (mine.length) body.push(h("div", { class: "caption mine" }, t("included_in", { services: mine.join(", ") })));
  if (!a) body.push(h("div", { class: "caption" }, t("pending")));
  else if (a.error) body.push(h("div", { class: "caption" }, t("lookup_failed")));
  else if (!a.found) body.push(h("div", { class: "caption" }, t("not_found")));
  else if (!a.offers.length) body.push(h("div", { class: "caption" }, t("not_available", { country: countryName(myCountry()) })));

  body.push(languageLine(offers));
  body.push(...offerChips(offers, subs, film));
  const hidden = (a?.offers?.length || 0) - offers.length;
  if (hidden > 0) body.push(h("div", { class: "caption" }, t("hidden_offers", { count: hidden })));
  const links = [];
  if (film.uri) links.push(h("a", { href: film.uri, target: "_blank", rel: "noopener noreferrer" }, "Letterboxd"));
  if (a?.link) {
    links.push(" · ", h("a", { href: a.link, target: "_blank", rel: "noopener noreferrer" },
      a.link.includes("justwatch") ? "JustWatch" : "TMDB"));
  }
  if (links.length) body.push(h("div", { class: "links" }, links));
  return h("article", { class: "card" }, poster, h("div", { class: "body" }, body));
}

/** "(1995) · 2 h 50 min": the year, and the runtime when the data source knows it. */
function yearLabel(film) {
  const min = film.availability?.runtime;
  const length = min ? ` · ${Math.floor(min / 60) ? Math.floor(min / 60) + " h " : ""}${min % 60 ? (min % 60) + " min" : ""}`.trimEnd() : "";
  return h("small", {}, `(${film.year || "?"})` + length);
}

function ratingBadge(film) {
  if (film.rating === null || film.rating === undefined) return null;
  return h("span", { class: "rating", title: t("rating_title") }, " ★ " + film.rating.toFixed(1));
}

function offerChips(offers, subs, film) {
  const out = [];
  for (const type of OFFER_TYPES) {
    const group = offers.filter((o) => o.type === type);
    if (!group.length) continue;
    out.push(h("div", { class: "type" }, t("offer_" + type)),
      h("div", { class: "offers" }, group.map((o) => offerChip(o, type === "flatrate" && isSubscribed(o.provider, subs), film))));
  }
  return out;
}

const YOUTUBE = "YouTube";

/** The link of an offer: a TMDB/JustWatch page is swapped for the service's own film page, looked up on click. */
function offerUrl(offer, film) {
  const own = offer.url && safeUrl(offer.url);
  const generic = !own || /(^|\.)(justwatch|themoviedb)\.[a-z]+$/i.test(new URL(offer.url).hostname);
  if (!generic || !film || !state.profile) return offer.url;
  const q = new URLSearchParams({
    title: film.name, year: film.year || "", provider: offer.provider, type: offer.type,
    country: film.country || myCountry(),
  });
  return `/api/profiles/${encodeURIComponent(state.profile.id)}/go?${q}`;
}

/** The languages the profile wants to see (Settings); none chosen = all. */
function shownLanguages(codes) {
  const chosen = state.profile?.settings?.shown_languages || [];
  return chosen.length ? (codes || []).filter((c) => chosen.includes(c)) : codes || [];
}

/** Every audio and subtitle language any film's offer has. */
function allLanguageCodes() {
  const codes = new Set();
  for (const film of films()) {
    for (const o of film.availability?.offers || []) for (const c of [...(o.audio || []), ...(o.subtitles || [])]) codes.add(c);
  }
  return [...codes].sort((a, b) => languageNames([a])[0].localeCompare(languageNames([b])[0], state.lang));
}

function languageNames(codes) {
  let names = null;
  try { names = new Intl.DisplayNames([state.lang], { type: "language" }); } catch (e) { /* codes then */ }
  return [...new Set(codes || [])].map((c) => { try { return names?.of(c) || c; } catch (e) { return c; } });
}

/** "🔊 German, English · 💬 German": the languages of a film's offers (every service together). */
function languageLine(offers) {
  const pick = (key) => languageNames(shownLanguages((offers || []).flatMap((o) => o[key] || [])));
  const audio = pick("audio"), subs = pick("subtitles");
  if (!audio.length && !subs.length) return null;
  const parts = [];
  if (audio.length) parts.push("🔊 " + audio.join(", "));
  if (subs.length) parts.push("💬 " + subs.join(", "));
  return h("div", { class: "caption", title: t("lang_audio") + " / " + t("lang_subs") }, parts.join(" · "));
}

function offerChip(offer, mine, film) {
  const youtube = offer.provider === YOUTUBE;
  const label = offer.provider + (offer.price !== null && offer.price !== undefined ? " · " + priceLabel(offer) : "") +
    (youtube ? " ⚠️" : "") + (offer.check ? " ❔" : "");
  const tooltip = t("offer_on", { type: t("offer_" + offer.type), provider: offer.provider }) +
    (offer.quality ? ` (${offer.quality})` : "") + (youtube ? "\n" + t("yt_disclaimer") : "") +
    (offer.check ? "\n" + t("offer_" + offer.check) : "") +
    (shownLanguages(offer.audio).length ? "\n🔊 " + t("lang_audio") + ": " + languageNames(shownLanguages(offer.audio)).join(", ") : "") +
    (shownLanguages(offer.subtitles).length ? "\n💬 " + t("lang_subs") + ": " + languageNames(shownLanguages(offer.subtitles)).join(", ") : "");
  const children = [offer.logo ? h("img", { src: offer.logo, alt: "", loading: "lazy" }) : null, h("span", {}, label)];
  const cls = "offer" + (mine ? " mine" : "");
  const url = offerUrl(offer, film);
  const chip = url && safeUrl(url)
    ? h("a", { class: cls, href: url, target: "_blank", rel: "noopener noreferrer", title: tooltip }, children)
    : h("span", { class: cls, title: tooltip }, children);
  const videoId = youtube && state.profile ? youtubeVideoId(offer.url) : null;
  if (!videoId) return chip;
  const box = h("span", { class: "yt-offer" }, chip, h("button", {
    class: "fake-btn", title: t("yt_fake_title"),
    onclick: async (event) => {
      event.preventDefault();
      event.stopPropagation();  // e.g. a swipe card underneath
      if (!confirm(t("yt_fake_confirm"))) return;
      try {
        const done = await api("POST", `/profiles/${state.profile.id}/fake`, { video_id: videoId });
        box.remove();
        toast(done.blocked !== undefined ? t("yt_fake_blocked", { name: done.blocked }) : t("yt_fake_hidden"));
        if (done.status) watchStatus(done.status);  // the films come back without it
      } catch (e) {
        toast(e.message);
      }
    },
  }, "🚩 " + t("yt_fake")));
  return box;
}

function youtubeVideoId(url) {
  try {
    return new URL(url).searchParams.get("v");
  } catch {
    return null;
  }
}

/* ------------------------------------------------------------------ swipe */
function loadSwipe(id) {
  try {
    return JSON.parse(sessionStorage.getItem("w2s.swipe." + id)) || null;
  } catch {
    return null;
  }
}

function saveSwipe() {
  const key = "w2s.swipe." + state.profile.id;
  if (state.swipe) sessionStorage.setItem(key, JSON.stringify(state.swipe));
  else sessionStorage.removeItem(key);
}

function shuffled(list) {
  const a = [...list];
  for (let i = a.length - 1; i > 0; i--) {
    const j = Math.floor(Math.random() * (i + 1));
    [a[i], a[j]] = [a[j], a[i]];
  }
  return a;
}

function swipeAnswer(yes) {
  const d = state.swipe;
  if (!d || d.done || d.answers.length >= d.keys.length) return;
  d.answers.push(yes);
  saveSwipe();
  if (d.answers.length >= d.keys.length) swipeKeep();
  render();
}

function swipeFinish() {
  state.swipe.done = true;
  saveSwipe();
  swipeKeep();
  render();
}

/** Save the finished session's "yes" films in the profile (updates it after undo + finish). */
async function swipeKeep() {
  const d = state.swipe;
  const keys = d.keys.filter((k, i) => d.answers[i]);
  if (JSON.stringify(keys) === JSON.stringify(d.keptKeys || [])) return;
  const f = state.filters;
  try {
    const saved = await api("POST", `/profiles/${state.profile.id}/saved`, {
      id: d.savedId || null,
      keys,
      swiped: d.answers.length,
      filters: { types: f.types, providers: f.providers, subsOnly: f.subsOnly, query: f.query },
    });
    if (state.swipe !== d) return;
    d.savedId = saved.id;
    d.keptKeys = keys;
    saveSwipe();
    await reloadProfile();
  } catch (e) {
    toast(e.message);
  }
}

/* ------------------------------------------------------------------ saved results */
function savedLists() {
  return (state.profile.lists || []).filter((m) => m.kind === "swipe" || m.kind === "night")
    .sort((a, b) => (b.updated || "").localeCompare(a.updated || ""));
}

function listLabel(meta) {
  const when = formatDate(meta.created);
  if (meta.kind === "swipe" && meta.name) return "🃏 " + meta.name;
  if (meta.kind === "night" && meta.name) return "🍿 " + meta.name;
  if (meta.kind === "swipe") return "🃏 " + t("saved_swipe", { date: when });
  if (meta.kind === "night") return "🍿 " + t("saved_night", { date: when });
  return meta.name || meta.id;
}

function filterSummary(f) {
  if (!f) return "";
  const parts = [];
  if (f.types && f.types.length < OFFER_TYPES.length) parts.push(f.types.map((x) => t("offer_" + x)).join(", "));
  if (f.subsOnly) parts.push(t("only_my_subscriptions"));
  if (f.audio) parts.push("🔊 " + languageNames([f.audio])[0]);
  if (f.genres?.length) parts.push(f.genres.map((g) => t("genre_" + g)).join(", "));
  if (f.providers?.length) parts.push(f.providers.join(", "));
  if (f.query) parts.push(`"${f.query}"`);
  return parts.join(" · ");
}

async function deleteLists(path, confirmText) {
  if (confirmText && !confirm(confirmText)) return;
  try {
    await api("DELETE", `/profiles/${state.profile.id}/lists${path}`);
    if (state.swipe?.savedId && !(await api("GET", "/profiles/" + state.profile.id)).lists
      .some((m) => m.id === state.swipe.savedId)) {
      state.swipe.savedId = null;
      state.swipe.keptKeys = null;
      saveSwipe();
    }
    await reloadProfile();
  } catch (e) {
    toast(e.message);
  }
}

async function renameList(meta) {
  const name = prompt(t("saved_rename"), meta.name || "");
  if (name === null) return;
  try {
    await api("PUT", `/profiles/${state.profile.id}/lists/${meta.id}`, { name });
    await reloadProfile();
  } catch (e) {
    toast(e.message);
  }
}

function savedSection(subs) {
  const saved = savedLists();
  if (!saved.length) return null;
  const byList = (id) => allFilms().filter((f) => (f.lists || []).includes(id));
  return h("div", { class: "saved" },
    h("h3", {}, t("saved_title")),
    h("p", { class: "note" }, t("saved_note")),
    saved.map((meta) => {
      const details = [t("saved_count", { count: meta.count })];
      if (meta.kind === "night" && meta.people?.length) details.push(t("saved_with", { names: meta.people.join(", ") }));
      const summary = filterSummary(meta.filters);
      if (summary) details.push(summary);
      return h("details", { class: "saved-item" },
        h("summary", {},
          h("span", { class: "saved-label" }, listLabel(meta), h("small", {}, details.join(" · "))),
          h("button", {
            class: "inline-btn", title: t("saved_rename"), "aria-label": t("saved_rename"),
            onclick: (e) => { e.preventDefault(); renameList(meta); },
          }, "✏️"),
          h("button", {
            class: "inline-btn", title: t("saved_delete"), "aria-label": t("saved_delete"),
            onclick: (e) => { e.preventDefault(); deleteLists("/" + meta.id); },
          }, "🗑")),
        byList(meta.id).map((f) => resultRow(f, subs, null)));
    }),
    h("button", { onclick: () => deleteLists("?kind=saved", t("saved_delete_all_confirm")) }, t("saved_delete_all")));
}

function swipeUndo() {
  if (!state.swipe?.answers.length) return;
  state.swipe.answers.pop();
  state.swipe.done = false;
  saveSwipe();
  render();
}

function swipeReset() {
  state.swipe = null;
  saveSwipe();
  render();
}

function swipeView(visible, subs) {
  const byKey = new Map(allFilms().map((f) => [f.key, f]));
  const offersFor = (film) => {
    const passing = (film.availability?.offers || []).filter((o) => offerPasses(o, state.filters, subs));
    return passing.length ? passing : film.availability?.offers || [];
  };
  const d = state.swipe;
  if (!d) {
    return h("div", { class: "swipe-intro" },
      h("p", {}, t("swipe_intro")),
      h("p", { class: "note" }, t("swipe_hint")),
      visible.length
        ? h("button", {
          class: "primary",
          onclick: () => {
            state.swipe = { keys: shuffled(visible.map((x) => x.film.key)), answers: [], done: false };
            saveSwipe();
            render();
          },
        }, t("swipe_start", { count: visible.length }))
        : h("p", { class: "empty-state" }, t("swipe_empty")),
      savedSection(subs),
      nightIntro());
  }
  // films that left the watchlist since the deck was dealt count as "no"
  while (d.answers.length < d.keys.length && !byKey.has(d.keys[d.answers.length])) d.answers.push(false);

  if (d.done || d.answers.length >= d.keys.length) {
    const chosen = d.keys.filter((k, i) => d.answers[i] && byKey.has(k)).map((k) => byKey.get(k));
    const text = chosen.map((f) => {
      const names = [...new Set(offersFor(f).map((o) => o.provider))];
      return `${displayTitle(f)} (${f.year || "?"})` + (names.length ? " – " + names.join(", ") : "");
    }).join("\n");
    const area = h("textarea", { readonly: true, rows: Math.min(10, chosen.length + 1) });
    area.value = text;
    return h("div", { class: "swipe-result" },
      h("h2", {}, chosen.length ? t("swipe_result", { count: chosen.length }) : t("swipe_result_none")),
      chosen.map((f) => h("div", { class: "result-row" },
        f.availability?.poster
          ? h("img", { src: f.availability.poster, alt: "", loading: "lazy", referrerpolicy: "no-referrer" })
          : h("div", { class: "thumb" }, "🎬"),
        h("div", {}, h("h3", {}, displayTitle(f), " ", yearLabel(f), ratingBadge(f)),
          ...offerChips(offersFor(f), subs, f)))),
      chosen.length ? h("details", {}, h("summary", {}, t("swipe_copy")), area) : null,
      h("div", { class: "row-buttons" },
        h("button", { onclick: swipeUndo }, t("swipe_undo")),
        h("button", { class: "primary", onclick: swipeReset }, t("swipe_restart"))));
  }

  const film = byKey.get(d.keys[d.answers.length]);
  const cardEl = swipeCard(film, subs, offersFor(film), swipeAnswer);
  const done = d.answers.length;
  return h("div", { class: "swipe" },
    h("div", { class: "note" }, t("swipe_progress", { done: done + 1, total: d.keys.length })),
    h("div", { class: "progress" }, h("div", { style: `width:${(100 * done) / d.keys.length}%` })),
    cardEl,
    h("div", { class: "swipe-buttons" },
      h("button", { class: "no", onclick: () => fling(cardEl, false) }, t("swipe_no")),
      h("button", { onclick: swipeUndo, disabled: !done }, t("swipe_undo")),
      h("button", { class: "yes", onclick: () => fling(cardEl, true) }, t("swipe_yes"))),
    h("div", { class: "row-buttons" },
      h("button", { onclick: swipeFinish }, t("swipe_finish")),
      h("button", { onclick: swipeReset }, t("swipe_restart"))));
}

/** A film card you can drag; onAnswer(yes) is called once it has flown off. */
function swipeCard(film, subs, offers, onAnswer, extra = null) {
  const a = film.availability;
  const mine = includedIn(film, subs);
  const cardEl = h("article", { class: "swipe-card" },
    h("div", { class: "stamp yes" }, t("swipe_yes")),
    h("div", { class: "stamp no" }, t("swipe_no")),
    a?.poster
      ? h("img", { class: "poster", src: a.poster, alt: "", draggable: "false", referrerpolicy: "no-referrer" })
      : h("div", { class: "poster empty" }, "🎬"),
    h("div", { class: "body" },
      h("h3", {}, displayTitle(film), " ", yearLabel(film), ratingBadge(film)),
      mine.length ? h("div", { class: "caption mine" }, t("included_in", { services: mine.join(", ") })) : null,
      extra, languageLine(offers),
      ...offerChips(offers, subs, film)));
  cardEl.onAnswer = onAnswer;
  enableDrag(cardEl);
  return cardEl;
}

/** Throw the card off screen, then record the answer. */
function fling(cardEl, yes) {
  if (cardEl.dataset.flung) return;
  cardEl.dataset.flung = "1";
  cardEl.classList.add("flying", yes ? "show-yes" : "show-no");
  cardEl.style.transform = `translateX(${yes ? 120 : -120}vw) rotate(${yes ? 25 : -25}deg)`;
  setTimeout(() => cardEl.onAnswer(yes), 220);
}

/** Drag the card sideways with a finger or the mouse; far enough means yes/no. */
function enableDrag(cardEl) {
  let startX = null;
  let startY = 0;
  let dx = 0;
  let dragging = false;
  cardEl.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    startX = e.clientX;
    startY = e.clientY;
    dx = 0;
    dragging = false;
  });
  cardEl.addEventListener("pointermove", (e) => {
    if (startX === null) return;
    dx = e.clientX - startX;
    if (!dragging) {
      if (Math.abs(dx) < 10 || Math.abs(dx) < Math.abs(e.clientY - startY)) return; // a tap or a scroll
      dragging = true;
      cardEl.classList.add("dragging");
      cardEl.setPointerCapture(e.pointerId);
    }
    cardEl.style.transform = `translateX(${dx}px) rotate(${dx / 18}deg)`;
    cardEl.classList.toggle("show-yes", dx > 40);
    cardEl.classList.toggle("show-no", dx < -40);
  });
  const end = () => {
    if (startX === null) return;
    startX = null;
    cardEl.classList.remove("dragging");
    if (!dragging) return;
    const limit = Math.min(120, cardEl.offsetWidth / 3);
    if (Math.abs(dx) > limit) return fling(cardEl, dx > 0);
    cardEl.classList.remove("show-yes", "show-no");
    cardEl.style.transform = "";
  };
  cardEl.addEventListener("pointerup", end);
  cardEl.addEventListener("pointercancel", end);
  // a drag that ends on a link must not open it
  cardEl.addEventListener("click", (e) => { if (dragging) e.preventDefault(); }, true);
}

document.addEventListener("keydown", (e) => {
  if (state.tab !== "swipe" || !state.profile || !(state.night || state.swipe)) return;
  if (document.getElementById("dialog")?.open || document.querySelector(".match-overlay")) return;
  if (/^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName)) return;
  const cardEl = document.querySelector(".swipe-card");
  if (e.key === "ArrowRight" && cardEl) fling(cardEl, true);
  else if (e.key === "ArrowLeft" && cardEl) fling(cardEl, false);
  else if (e.key === "Backspace" || e.key === "z") state.night ? nightUndo() : swipeUndo();
  else return;
  e.preventDefault();
});

/* ------------------------------------------------------------------ movie night */
const nightPath = (code, action = "") => `/profiles/${state.profile.id}/night` + (code ? "/" + code : "") + action;

function nightIntro() {
  const code = h("input", {
    type: "text", placeholder: t("night_code_placeholder"), maxlength: "4", autocapitalize: "characters",
    autocomplete: "off", spellcheck: "false", class: "code-input",
  });
  const join = async (event) => {
    event.preventDefault();
    if (!code.value.trim()) return;
    try {
      const view = await api("POST", nightPath(), { code: code.value.trim() });
      await nightOpen(view.code);
    } catch (e) {
      toast(e.message);
    }
  };
  const running = (state.profile.nights || []);
  return h("div", { class: "night-intro" },
    h("h3", {}, t("night_title")),
    h("p", { class: "note" }, t("night_intro")),
    running.map((c) => h("button", { onclick: () => nightOpen(c).catch((e) => toast(e.message)) },
      t("night_continue", { code: c }))),
    h("button", {
      class: "primary",
      onclick: async () => {
        try {
          const view = await api("POST", nightPath(), {});
          await nightOpen(view.code);
        } catch (e) {
          toast(e.message);
        }
      },
    }, t("night_start")),
    h("form", { class: "join-row", onsubmit: join }, code, h("button", { type: "submit" }, t("night_join"))));
}

async function nightOpen(code) {
  const view = await api("GET", nightPath(code));
  let seen = null;
  try {
    seen = JSON.parse(sessionStorage.getItem("w2s.seen." + view.code));
  } catch { /* ignore */ }
  stopNight();
  state.night = { code: view.code, view, films: {}, seen: new Set(seen || view.matches), results: false };
  nightTakeFilms(view);
  sessionStorage.setItem("w2s.night." + state.profile.id, view.code);
  state.tab = "swipe";
  render();
  state.nightTimer = setInterval(nightPoll, 3000);
}

function nightTakeFilms(view) {
  if (!view.films) return;
  state.night.films = view.films;
  state.profile.provider_groups = { ...(view.provider_groups || {}), ...state.profile.provider_groups };
}

/** A new view from the server: update, celebrate new matches, re-render if needed. */
function nightApply(view, { rerender = true } = {}) {
  const n = state.night;
  if (!n || view.code !== n.code) return;
  const deckChanged = view.deck_version !== n.view.deck_version && !view.films;
  nightTakeFilms(view);
  const snap = (x) => JSON.stringify([x.participants, x.matches, x.queue[0], x.votes, x.started, x.lobby, x.total]);
  const before = snap(n.view);
  n.view = { ...view, films: undefined };
  const fresh = view.matches.filter((k) => !n.seen.has(k));
  fresh.forEach((k) => n.seen.add(k));
  sessionStorage.setItem("w2s.seen." + n.code, JSON.stringify([...n.seen]));
  if (deckChanged) {
    api("GET", nightPath(n.code)).then((full) => nightApply(full)).catch(() => {});
  }
  const after = snap(n.view);
  if (rerender && (before !== after || view.films) && state.tab === "swipe" && !document.querySelector(".swipe-card.dragging, .swipe-card.flying")) {
    render();
  }
  if (fresh.length) showMatch(fresh[fresh.length - 1]);
}

async function nightPoll() {
  const n = state.night;
  if (!n || document.hidden) return;
  try {
    nightApply(await api("GET", nightPath(n.code) + "?films=0"));
  } catch (e) {
    if (/not found|not part/.test(e.message)) {
      toast(e.message);
      sessionStorage.removeItem("w2s.night." + state.profile.id);
      stopNight();
      state.profile.nights = (state.profile.nights || []).filter((c) => c !== n.code);
      render();
    }
  }
}

async function nightAnswer(key, yes) {
  const n = state.night;
  n.view.queue = n.view.queue.filter((k) => k !== key); // show the next card right away
  n.view.can_undo = true;
  render();
  try {
    nightApply(await api("POST", nightPath(n.code, "/answer"), { key, yes }));
  } catch (e) {
    toast(e.message);
    nightPoll();
  }
}

async function nightUndo() {
  const n = state.night;
  if (!n?.view.can_undo) return;
  try {
    n.results = false;
    const view = await api("POST", nightPath(n.code, "/undo"), {});
    n.view.queue = [];
    nightApply(view);
    render();
  } catch (e) {
    toast(e.message);
  }
}

async function nightLeave() {
  const n = state.night;
  if (!confirm(t("night_leave_confirm"))) return;
  try {
    await api("POST", nightPath(n.code, "/leave"), {});
  } catch { /* already gone */ }
  sessionStorage.removeItem("w2s.night." + state.profile.id);
  state.profile.nights = (state.profile.nights || []).filter((c) => c !== n.code);
  stopNight();
  render();
}

function nightFilm(key) {
  const film = state.night.films[key];
  if (!film || !simplify()) return film;
  return { ...film, availability: { ...film.availability, offers: groupOffers(film.availability.offers || []) } };
}

function nightBar() {
  const v = state.night.view;
  return h("div", { class: "night-bar" },
    h("div", { class: "night-head" },
      h("span", {}, t("night_title")),
      h("span", { class: "code", title: t("night_share") }, v.code),
      h("button", { class: "inline-btn", onclick: nightLeave }, t("night_leave"))),
    h("div", { class: "people" }, v.participants.map((p) => (v.started
      ? h("span", { class: "person" + (p.me ? " me" : "") + (p.done >= v.total ? " done" : "") },
        `${p.done >= v.total ? "✓ " : ""}${p.name} ${p.done}/${v.total}`)
      : h("span", { class: "person" + (p.me ? " me" : "") }, p.name)))),
    v.participants.length < 2 ? h("p", { class: "note" }, t("night_share")) : null);
}

async function nightOption(changes) {
  const n = state.night;
  try {
    nightApply(await api("POST", nightPath(n.code, "/options"), changes));
  } catch (e) {
    toast(e.message);
    nightPoll();
  }
}

async function nightStart() {
  const n = state.night;
  try {
    const view = await api("POST", nightPath(n.code, "/start"), {});
    n.view = { ...n.view, deck_version: "" }; // take the films from this view
    nightApply(view);
    render();
  } catch (e) {
    toast(e.message);
    nightPoll();
  }
}

/** Before the start: the host picks lists and services, everyone sees the choice. */
function nightLobby() {
  const v = state.night.view;
  const lobby = v.lobby;
  const host = v.is_host;
  const toggle = (on, label, onclick) => h("button", {
    class: "chip-toggle" + (on ? " on" : ""), disabled: !host, onclick,
  }, label);
  const flip = (items, value) => items.filter((x) => x.on !== (x === value)).map((x) => x.id ?? x.name);
  const person = (p) => h("details", { class: "lobby-person", open: true },
    h("summary", {}, p.name),
    h("label", { class: "title" }, t("night_opt_lists")),
    h("div", { class: "chips" }, p.lists.map((m) =>
      toggle(m.on, `${listName(m)} (${m.count})`, () => nightOption({ person: p.id, lists: flip(p.lists, m) })))),
    h("label", { class: "title" }, t("night_opt_services")),
    p.services.length
      ? h("div", { class: "chips" }, p.services.map((x) =>
        toggle(x.on, x.name, () => nightOption({ person: p.id, services: flip(p.services, x) }))))
      : h("p", { class: "note" }, t("night_opt_no_services")));
  const flag = (key, label) => h("label", { class: "switch" },
    h("input", { type: "checkbox", checked: lobby[key], disabled: !host, onchange: (e) => nightOption({ [key]: e.target.checked }) }),
    label);
  return h("div", { class: "swipe lobby" },
    nightBar(),
    h("p", { class: "note" }, host ? t("night_lobby_host") : t("night_lobby_wait", { name: v.host })),
    lobby.people.map(person),
    lobby.any_service ? h("p", { class: "note" }, t("night_opt_any_service")) : null,
    flag("free", t("night_opt_free")),
    lobby.youtube_on ? flag("youtube", "⚠️ " + t("night_opt_youtube")) : null,
    flag("rent_buy", t("night_opt_rent_buy")),
    lobby.people.length > 1 ? flag("shared", "🤝 " + t("night_opt_shared")) : null,
    lobby.genres_available?.length ? h("div", {},
      h("label", { class: "title" }, t("genres") + (lobby.genres.length ? "" : ` (${t("any_genre")})`)),
      h("div", { class: "chips" }, lobby.genres_available.map((g) => {
        const on = lobby.genres.includes(g);
        return h("button", {
          class: "chip-toggle" + (on ? " on" : ""), disabled: !host,
          onclick: () => nightOption({ genres: on ? lobby.genres.filter((x) => x !== g) : [...lobby.genres, g] }),
        }, (GENRE_ICONS[g] || "") + t("genre_" + g));
      }))) : null,
    lobby.country ? h("p", { class: "note" }, "📍 " + t("night_country", { country: countryName(lobby.country) })) : null,
    h("p", { class: "lobby-count" }, t("night_deck_count", { count: v.total })),
    host ? h("button", { class: "primary", disabled: !v.total, onclick: nightStart }, t("night_begin")) : null);
}

function nightView(subs) {
  const n = state.night;
  const v = n.view;
  if (!v.started) return nightLobby();
  const film = v.queue.length ? nightFilm(v.queue[0]) : null;
  const top = [nightBar(),
    h("div", { class: "row-buttons" },
      h("button", {
        class: n.results ? "" : "primary",
        onclick: () => { n.results = !n.results && Boolean(film); render(); },
      }, n.results || !film ? t("night_back") : t("night_matches", { count: v.matches.length })))];
  if (!v.total) return h("div", { class: "swipe" }, ...top, h("p", { class: "empty-state" }, t("night_empty")));
  if (n.results || !film) {
    if (!film) top.pop();
    return h("div", { class: "swipe-result" }, ...top, nightResults(subs));
  }
  const others = (film.on_lists_of || []);
  const cardEl = swipeCard(film, subs, film.availability.offers || [], (yes) => nightAnswer(film.key, yes),
    others.length ? h("div", { class: "caption" }, t("night_on_lists", { names: others.join(", ") })) : null);
  const done = v.total - v.queue.length;
  return h("div", { class: "swipe" },
    ...top,
    h("div", { class: "progress" }, h("div", { style: `width:${(100 * done) / v.total}%` })),
    cardEl,
    h("div", { class: "swipe-buttons" },
      h("button", { class: "no", onclick: () => fling(cardEl, false) }, t("swipe_no")),
      h("button", { onclick: nightUndo, disabled: !v.can_undo }, t("swipe_undo")),
      h("button", { class: "yes", onclick: () => fling(cardEl, true) }, t("swipe_yes"))));
}

function resultRow(film, subs, extra) {
  return h("div", { class: "result-row" },
    film.availability?.poster
      ? h("img", { src: film.availability.poster, alt: "", loading: "lazy", referrerpolicy: "no-referrer" })
      : h("div", { class: "thumb" }, "🎬"),
    h("div", {}, h("h3", {}, displayTitle(film), " ", yearLabel(film), ratingBadge(film)),
      extra, ...offerChips(film.availability?.offers || [], subs, film)));
}

function nightResults(subs) {
  const v = state.night.view;
  const waiting = v.participants.filter((p) => p.done < v.total).map((p) => p.name);
  const matches = v.matches.map(nightFilm).filter(Boolean);
  const rest = v.votes.filter((x) => !v.matches.includes(x.key));
  return h("div", {},
    v.queue.length ? null : h("p", { class: "note" }, t("night_done_swiping")),
    h("p", { class: "note" }, waiting.length ? t("night_waiting", { names: waiting.join(", ") }) : t("night_all_done")),
    h("h2", {}, "🎉 " + t("night_matches", { count: matches.length })),
    matches.length ? matches.map((f) => resultRow(f, subs, null)) : h("p", { class: "note" }, t("night_no_matches")),
    rest.length ? h("h2", {}, t("night_votes")) : null,
    rest.map((x) => {
      const film = nightFilm(x.key);
      return film ? resultRow(film, subs, h("div", { class: "caption" }, t("night_yes_by", { names: x.yes.join(", ") }))) : null;
    }));
}

function showMatch(key) {
  const film = state.night && nightFilm(key);
  if (!film) return;
  document.querySelector(".match-overlay")?.remove();
  const close = () => overlay.remove();
  const overlay = h("div", { class: "match-overlay", onclick: (e) => { if (e.target === overlay) close(); } },
    h("div", { class: "match-box" },
      h("div", { class: "match-title" }, "🎉 " + t("night_match")),
      film.availability?.poster
        ? h("img", { src: film.availability.poster, alt: "", referrerpolicy: "no-referrer" })
        : h("div", { class: "thumb" }, "🎬"),
      h("h3", {}, displayTitle(film), " ", yearLabel(film)),
      h("p", { class: "note" }, t("night_match_note")),
      h("div", { class: "row-buttons" },
        h("button", { onclick: close }, t("night_keep_swiping")),
        h("button", {
          class: "primary",
          onclick: () => { close(); state.night.results = true; render(); },
        }, t("night_show_matches")))));
  document.body.append(overlay);
}

function pager(pages) {
  const go = (page) => { state.page = page; render(); window.scrollTo({ top: 0 }); };
  const size = state.profile.settings.page_size;
  return h("div", { class: "pager" },
    pages > 1 ? h("button", { disabled: state.page <= 1, onclick: () => go(state.page - 1) }, "‹ " + t("previous")) : null,
    pages > 1 ? h("span", {}, t("page_x_of_y", { page: state.page, pages })) : null,
    pages > 1 ? h("button", { disabled: state.page >= pages, onclick: () => go(state.page + 1) }, t("next") + " ›") : null,
    h("label", { class: "row" }, h("span", { class: "caption" }, t("per_page")),
      select(PAGE_SIZES, size, (n) => (Number(n) === 0 ? t("all") : n), async (v) => {
        state.page = 1;
        await saveSettings({ page_size: Number(v) });
        render();
      })));
}

/* ------------------------------------------------------------------ services tab */
function servicesView(subs) {
  if (!state.coverageType) state.coverageType = "flatrate";
  const counts = new Map();
  for (const film of films()) {
    const names = new Set((film.availability?.offers || []).filter((o) => o.type === state.coverageType).map((o) => o.provider));
    for (const name of names) counts.set(name, (counts.get(name) || 0) + 1);
  }
  const rows = [...counts.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
  const total = state.profile.films.length || 1;
  return h("div", {},
    h("p", { class: "note" }, t("services_caption")),
    h("div", { class: "chips", style: "margin-bottom:10px" }, OFFER_TYPES.map((type) =>
      h("button", {
        class: "chip-toggle" + (state.coverageType === type ? " on" : ""),
        onclick: () => { state.coverageType = type; render(); },
      }, t("offer_" + type)))),
    rows.length
      ? h("div", { class: "coverage" }, rows.map(([name, count]) =>
        h("div", { class: "item" },
          h("div", { class: "head" }, h("span", {}, (isSubscribed(name, subs) ? "✅ " : "") + name), h("b", {}, count)),
          h("div", { class: "bar" }, h("div", { style: `width:${(100 * count) / total}%` })))))
      : h("div", { class: "empty-state" }, t("no_offers_of_type")));
}

/* ------------------------------------------------------------------ settings dialog */
/* ------------------------------------------------------------------ first-time question: subscriptions */
// The services offered first (names as stored; the labels are what people call them).
const FIRST_SERVICES = [
  { name: "Netflix", label: "Netflix" },
  { name: "Disney Plus", label: "Disney+" },
  { name: "Amazon Prime Video", label: "Amazon Prime" },
  { name: "HBO Max", label: "HBO Max" },
];

/** Asks once per profile (also for profiles from before this question existed) which of the big services it has. */
function askSubscriptions() {
  const p = state.profile;
  const dialog = document.getElementById("dialog");
  if (!p || p.settings.subscriptions_asked || dialog.open) return;
  const covers = (name, stored) => stored.some((x) => x === name || groupOf(x) === name);
  const boxes = FIRST_SERVICES.map((service) => ({
    service,
    had: covers(service.name, p.settings.subscriptions),
    input: h("input", { type: "checkbox", checked: covers(service.name, p.settings.subscriptions) }),
  }));
  let answered = false;
  const choose = () => {
    answered = true;
    dialog.close();
  };
  dialog.replaceChildren(h("div", { class: "dialog-body" },
    h("h2", {}, "📺 " + t("subs_ask_title")),
    h("p", { class: "note" }, t("subs_ask_help")),
    h("div", { class: "checklist" }, boxes.map((b) => h("label", {}, b.input, b.service.label))),
    h("div", { class: "row-buttons" },
      h("button", { class: "primary", onclick: choose }, t("save")),
      h("button", { onclick: () => dialog.close() }, t("subs_ask_skip")))));
  // however it closes (save, "not now", Escape), it is not asked again
  dialog.addEventListener("close", async () => {
    dialog.replaceChildren();
    const values = { subscriptions_asked: true };
    if (answered) {
      let stored = [...p.settings.subscriptions];
      for (const b of boxes) {
        if (b.input.checked === b.had) continue; // untouched: keep what is stored, however it is spelled
        stored = stored.filter((x) => x !== b.service.name && groupOf(x) !== b.service.name);
        if (b.input.checked) stored.push(b.service.name);
      }
      values.subscriptions = stored;
    }
    try {
      await saveSettings(values);
    } catch (e) {
      toast(e.message);
    }
    if (state.profile === p) render();
  }, { once: true });
  dialog.showModal();
}

/** A one-off look at where a film or series streams. Kept in memory only: nothing is saved. */
function openCheck() {
  const dialog = document.getElementById("dialog");
  const input = h("input", { type: "search", placeholder: t("check_placeholder"), "aria-label": t("check_title"), autofocus: true });
  const out = h("div", { class: "check-results" });
  const subs = mySubs();
  const search = async () => {
    const q = input.value.trim();
    if (q.length < 2) return;
    out.replaceChildren(h("p", { class: "note" }, "…"));
    try {
      const { results } = await api("GET", `/profiles/${state.profile.id}/check?q=${encodeURIComponent(q)}`);
      out.replaceChildren(...(results.length ? results.map((r) => {
        const film = { key: "", name: r.name, year: r.year, availability: r.availability, country: myCountry() };
        const offers = r.availability.offers || [];
        return resultRow(film, subs, [
          r.kind === "show" ? h("div", { class: "caption" }, "📺 " + t("check_series")) : null,
          offers.length ? null : h("div", { class: "caption" }, t("not_available", { country: countryName(myCountry()) })),
        ]);
      }) : [h("p", { class: "note" }, t("check_none"))]));
    } catch (e) {
      out.replaceChildren(h("p", { class: "note" }, e.message));
    }
  };
  dialog.replaceChildren(h("div", {},
    h("div", { class: "dialog-head" }, h("h2", {}, "🔎 " + t("check_title")),
      h("button", { onclick: () => dialog.close(), "aria-label": t("close") }, "✕")),
    h("div", { class: "dialog-body" },
      h("form", { class: "searchbar", onsubmit: (e) => { e.preventDefault(); search(); } },
        input, h("button", { type: "submit", "aria-label": t("check_title") }, "🔎")),
      h("p", { class: "note" }, t("check_note")),
      out)));
  dialog.addEventListener("close", () => dialog.replaceChildren(), { once: true });
  dialog.showModal();
  input.focus();
}

function openSettings() {
  const dialog = document.getElementById("dialog");
  const draw = () => dialog.replaceChildren(settingsContent(draw, () => dialog.close()));
  draw();
  dialog.addEventListener("close", () => {
    dialog.replaceChildren(); // don't leave password fields behind
    if (state.profile) render();
  }, { once: true });
  dialog.showModal();
}

/* ------------------------------------------------------------------ admin */
function adminSection(p) {
  const list = h("div", { class: "admin-list" }, h("p", { class: "note" }, "…"));
  const base = `/profiles/${p.id}/admin`;
  const run = async (path, body, done) => {
    try {
      draw(await api("POST", base + path, body));
      if (done) toast(done);
    } catch (e) {
      toast(e.message);
    }
  };
  const draw = (profiles) => {
    state.profiles = profiles;
    list.replaceChildren(...profiles.map((x) => {
      const me = x.id === p.id;
      const name = h("input", { type: "text", value: x.name, maxlength: "40" });
      const pw = h("input", { type: "password", placeholder: t("new_password"), autocomplete: "new-password" });
      return h("details", { class: "admin-row" },
        h("summary", {}, (x.admin ? "👑 " : "") + x.name + (me ? ` (${t("admin_you")})` : "")),
        h("form", {
          class: "inline-form",
          onsubmit: (e) => { e.preventDefault(); run(`/${x.id}/rename`, { name: name.value }, t("admin_saved")).then(() => me && reloadProfile()); },
        }, name, h("button", { type: "submit" }, t("admin_rename"))),
        me ? null : h("form", {
          class: "inline-form",
          onsubmit: (e) => {
            e.preventDefault();
            if (pw.value.length < 4) return toast(t("password_too_short"));
            run(`/${x.id}/password`, { new: pw.value }, t("admin_password_set", { name: x.name }));
          },
        }, pw, h("button", { type: "submit" }, t("admin_set_password"))),
        h("div", { class: "row-buttons" },
          h("button", {
            onclick: () => run(`/${x.id}/admin`, { admin: !x.admin }).then(() => me && reloadProfile()),
          }, x.admin ? t("admin_remove") : t("admin_make")),
          me ? null : h("button", {
            class: "danger",
            onclick: () => confirm(t("delete_profile_confirm", { name: x.name })) &&
              run(`/${x.id}/delete`, {}, t("profile_deleted", { name: x.name })),
          }, t("delete_profile"))));
    }));
  };
  api("GET", base).then(draw).catch((e) => list.replaceChildren(h("p", { class: "status error" }, e.message)));
  return h("div", {},
    h("div", { class: "section" },
      h("h3", {}, "👑 " + t("admin_title")),
      h("p", { class: "note" }, t("admin_note")),
      list),
    youtubeAdmin(p));
}

/** What the YouTube search found on channels nobody trusted yet: trust or ignore them. */
function youtubeAdmin(p) {
  const box = h("div", { class: "section", hidden: true });
  const base = `/profiles/${p.id}/admin/YouTube`;
  const ui = { waitingOpen: false };  // kept open when the box is drawn again
  const searchFilm = async (film, button, s) => {
    // past the daily budget an admin may go on, into what's left of YouTube's own quota
    if (!s.searches_left && !confirm(t("yt_beyond_confirm", { budget: s.budget, left: s.extra_left }))) return;
    button.disabled = true;
    button.textContent = "…";
    try {
      const s = await api("POST", base + "/searchfilm", { key: film.key, country: film.country });
      toast(t(s.found ? "yt_film_found" : "yt_film_not_found", { title: film.title }));
      draw(s);
      if (s.found) watchStatus(await api("GET", `/profiles/${p.id}/status`));
    } catch (e) {
      toast(e.message);
      button.disabled = false;
      button.textContent = t("yt_search_film");
    }
  };
  const run = async (action, channelId, done, videoId) => {
    try {
      draw(await api("POST", base + action, videoId ? { video_id: videoId } : { channel_id: channelId }));
      if (done) toast(done);
      // the films are updated in the background: show them when that's done
      watchStatus(await api("GET", `/profiles/${p.id}/status`));
    } catch (e) {
      toast(e.message);
    }
  };
  const draw = (s) => {
    box.hidden = !s.enabled;
    if (!s.enabled) return;
    box.replaceChildren(
      h("h3", {}, "▶️ " + t("yt_title")),
      h("p", { class: "note" }, s.scanned
        ? t("yt_status", { films: s.films, sources: s.sources.length, date: formatDate(s.scanned) })
        : t("yt_not_scanned")),
      h("p", { class: "note" }, t("yt_searches", { left: s.searches_left, budget: s.budget, searched: s.searched })),
      s.quota_exhausted ? h("p", { class: "note" }, "⛔ " + t("yt_quota_exhausted"))
        : s.extra_searches ? h("p", { class: "note" }, t("yt_extra_status", { count: s.extra_searches, left: s.extra_left }))
          : "",
      h("p", { class: "note" }, s.searching ? t("yt_searching")
        : s.last_search ? t("yt_last_search", { date: formatDate(s.last_search.at), searched: s.last_search.searched,
          found: s.last_search.found, waiting: s.last_search.waiting })
          : t("yt_no_search_yet")),
      h("button", {
        disabled: !s.searches_left || s.searching,
        onclick: async () => {
          try {
            draw(await api("POST", base + "/search", {}));
            setTimeout(() => api("GET", base).then(draw).catch(() => {}), 15000);
          } catch (e) {
            toast(e.message);
          }
        },
      }, t("yt_search_now")),
      h("label", { class: "title" }, t("yt_sources")),
      h("div", { class: "yt-sources" }, s.sources.map((x) => h("div", { class: "list-row" },
        h("span", {}, x.name),
        x.removable ? h("button", {
          class: "inline-btn", title: t("yt_untrust"),
          onclick: () => confirm(t("yt_untrust_confirm", { name: x.name })) && run("/untrust", x.id),
        }, "🗑") : null))),
      h("label", { class: "title" }, t("yt_found_title")),
      h("p", { class: "note" }, "⚠️ " + t("yt_disclaimer") + " " + t("yt_found_note")),
      s.found_channels.length
        ? h("div", {}, s.found_channels.map((x) => h("details", { class: "yt-suggestion" },
          h("summary", {}, `${x.name} (${x.films.length})`),
          h("ul", {}, x.films.map((f) => h("li", {},
            h("a", { href: f.url, target: "_blank", rel: "noopener noreferrer" }, f.title || f.url),
            f.minutes ? h("small", {}, ` · ${Math.floor(f.minutes / 60)}:${String(f.minutes % 60).padStart(2, "0")} h`) : null))),
          h("div", { class: "row-buttons" },
            h("a", { href: x.url, target: "_blank", rel: "noopener noreferrer" }, t("yt_open_channel")),
            h("button", {
              class: "danger",
              onclick: () => confirm(t("yt_block_confirm", { name: x.name })) && run("/block", x.channel_id),
            }, t("yt_block"))))))
        : h("p", { class: "note" }, t("yt_nothing_found")),
      waitingList(s, searchFilm, ui),
      s.blocked.length ? h("label", { class: "title" }, t("yt_blocked_title")) : "",
      h("div", {}, s.blocked.map((x) => h("div", { class: "list-row" },
        h("span", {}, x.name + (x.by ? " · " + t("yt_by", { name: x.by }) : "")),
        h("button", { class: "inline-btn", onclick: () => run("/unblock", x.channel_id) }, t("yt_unblock"))))),
      (s.hidden || []).length ? h("label", { class: "title" }, t("yt_hidden_title")) : "",
      h("div", {}, (s.hidden || []).map((x) => h("div", { class: "list-row" },
        h("a", { href: "https://www.youtube.com/watch?v=" + encodeURIComponent(x.id), target: "_blank",
          rel: "noopener noreferrer" }, `${x.title || x.id} (${x.channel})` + (x.by ? " · " + t("yt_by", { name: x.by }) : "")),
        h("button", { class: "inline-btn", onclick: () => run("/unhide", null, null, x.id) }, t("yt_show_again"))))));
  };
  api("GET", base).then(draw).catch(() => {});
  return box;
}

/** Films the YouTube search hasn't looked for yet (only so many searches a day). */
function waitingList(s, searchFilm, ui) {
  const waiting = s.waiting || [];
  if (!waiting.length) return "";
  const shown = waiting.slice(0, 300);
  const box = h("details", { class: "yt-suggestion", ontoggle: () => { ui.waitingOpen = box.open; } },
    h("summary", {}, t("yt_waiting_title", { count: waiting.length })),
    h("p", { class: "note" }, t("yt_waiting_note", { budget: s.budget,
      // today's searches left first, then a full day's worth each day
      days: 1 + Math.max(0, Math.ceil((waiting.length - s.searches_left) / s.budget)) })),
    h("ol", {}, shown.map((f) => {
      const button = h("button", {
        class: "inline-btn", disabled: s.quota_exhausted || s.searching,
        onclick: () => searchFilm(f, button, s),
      }, t("yt_search_film"));
      return h("li", { class: "yt-waiting" },
        h("span", {}, f.title + (f.year ? ` (${f.year})` : ""),
          h("small", {}, " · " + (f.searched ? t("yt_searched_on", { date: formatDate(f.searched) }) : t("yt_never_searched")) +
            " · " + f.profiles.join(", ") + (f.country ? " · " + countryName(f.country) : ""))),
        button);
    })),
    waiting.length > shown.length ? h("p", { class: "note" }, t("yt_waiting_more", { count: waiting.length - shown.length })) : "");
  box.open = ui.waitingOpen;
  return box;
}

function deleteProfileForm(p, close) {
  const password = h("input", { type: "password", placeholder: t("password"), autocomplete: "current-password" });
  const form = h("form", {
    class: "stack danger-zone",
    onsubmit: async (event) => {
      event.preventDefault();
      if (!confirm(t("delete_profile_confirm", { name: p.name }))) return;
      try {
        await api("POST", `/profiles/${p.id}/delete`, { password: password.value });
      } catch (e) {
        password.select();
        return toast(e.message === "Wrong password" ? t("login_failed") : e.message);
      }
      for (const key of ["w2s.filters." + p.id, "w2s.swipe." + p.id, "w2s.night." + p.id, "w2s.lists." + p.id]) {
        localStorage.removeItem(key);
        sessionStorage.removeItem(key);
      }
      close();
      toast(t("profile_deleted", { name: p.name }));
      await switchProfile();
    },
  },
  h("span", { class: "note" }, t("delete_profile_note")),
  p.is_admin ? h("span", { class: "note" }, t("delete_profile_admin_note")) : null,
  p.has_password ? password : null,
  h("button", { type: "submit", class: "danger" }, t("delete_profile")));
  return h("details", { class: "danger-details" }, h("summary", {}, t("delete_profile")), form);
}

function listsSection(p, s, redraw) {
  const added = async (metas) => {
    const chosen = selectedLists();
    metas.forEach((m) => chosen.add(m.id));
    state.listSel = [...chosen];
    localStorage.setItem("w2s.lists." + p.id, JSON.stringify(state.listSel));
    await reloadProfile();
    watchStatus(await api("GET", `/profiles/${p.id}/status`));
    redraw();
  };
  const rows = (p.lists || []).filter((m) => m.kind === "letterboxd" || m.kind === "import").map((m) => {
    const details = [t("saved_count", { count: m.count })];
    if (m.kind === "letterboxd") {
      details.push(m.last_sync ? t("list_synced", { when: formatDate(m.last_sync) }) : t("list_syncing"));
    } else details.push(t("list_imported", { when: formatDate(m.updated || m.created) }));
    return h("div", { class: "list-row" },
      h("span", { class: "saved-label" },
        m.kind === "letterboxd" && safeUrl(m.url)
          ? h("a", { href: m.url, target: "_blank", rel: "noopener noreferrer" }, listName(m))
          : listName(m),
        h("small", {}, details.join(" · ")),
        m.error ? h("small", { class: "status error" }, m.error) : null),
      h("button", {
        class: "inline-btn", title: t("saved_delete"), "aria-label": t("saved_delete"),
        onclick: async () => {
          if (!confirm(t("list_delete_confirm", { name: listName(m) }))) return;
          await deleteLists("/" + m.id);
          redraw();
        },
      }, "🗑"));
  });

  const link = h("input", {
    type: "url", placeholder: t("list_link_placeholder"), disabled: !s.letterboxd_tos_ack,
    autocapitalize: "none", autocomplete: "off", spellcheck: "false",
  });
  const addForm = h("form", {
    class: "searchbar",
    onsubmit: async (e) => {
      e.preventDefault();
      if (!link.value.trim()) return;
      try {
        const meta = await api("POST", `/profiles/${p.id}/lists`, { url: link.value.trim() });
        toast(t("list_added"));
        await added([meta]);
      } catch (err) {
        toast(err.message);
      }
    },
  }, link, h("button", { type: "submit", disabled: !s.letterboxd_tos_ack }, t("list_add")));

  const picker = h("div", { class: "stack" });
  const file = h("input", { type: "file", accept: ".zip,application/zip" });
  file.addEventListener("change", async () => {
    picker.replaceChildren();
    if (!file.files.length) return;
    const zip = file.files[0];
    try {
      const preview = await api("POST", `/profiles/${p.id}/lists/import?preview=1`, zip, true);
      const boxes = preview.lists.map((x) => h("input", { type: "checkbox", value: String(x.index) }));
      picker.replaceChildren(
        h("div", { class: "checklist" }, preview.lists.map((x, i) =>
          h("label", {}, boxes[i], `${x.name} (${x.count})`))),
        h("button", {
          class: "primary",
          onclick: async () => {
            const pick = boxes.filter((b) => b.checked).map((b) => b.value);
            if (!pick.length) return;
            try {
              const result = await api("POST", `/profiles/${p.id}/lists/import?pick=${pick.join(",")}`, zip, true);
              toast(t("list_import_done", { count: result.lists.length }));
              file.value = "";
              picker.replaceChildren();
              await added(result.lists);
            } catch (err) {
              toast(err.message);
            }
          },
        }, t("list_import_button")));
    } catch (err) {
      toast(err.message);
    }
  });

  return h("div", { class: "section" },
    h("h3", {}, t("lists_title")),
    h("p", { class: "note" }, t("lists_help")),
    rows,
    h("span", { class: "note" }, t("list_add_link")),
    s.letterboxd_tos_ack ? null : h("p", { class: "note" }, t("list_need_ack")),
    addForm,
    h("span", { class: "note" }, t("list_import")),
    h("p", { class: "note" }, t("list_import_help")),
    file,
    picker);
}

function settingsContent(redraw, close) {
  const p = state.profile;
  const s = p.settings;
  const save = async (values) => {
    try {
      await saveSettings(values);
      redraw();
    } catch (e) {
      toast(e.message);
    }
  };

  // language + data source
  const general = h("div", { class: "section" },
    h("label", {}, h("span", { class: "note" }, t("language")),
      select(Object.keys(state.config.languages), s.language, (id) => state.config.languages[id], async (v) => {
        setLanguage(v);
        await save({ language: v });
      })),
    h("label", {}, h("span", { class: "note" }, t("availability_from")),
      h("select", { onchange: (e) => save({ backend: e.target.value }) },
        (state.config.all_backends || state.config.backends).map((b) => {
          const usable = state.config.backends.includes(b);
          return h("option", { value: b, selected: b === s.backend, disabled: !usable },
            t("backend_" + b) + (usable ? "" : " – " + t("backend_unavailable")));
        })),
      state.config.backends.includes("tmdb") ? null : h("p", { class: "note" }, t("tmdb_not_configured"))),
    h("label", {}, h("span", { class: "note" }, t("country")),
      select([...(state.config.countries || ["DE"])].sort((a, b) => countryName(a).localeCompare(countryName(b))),
        myCountry(), countryName, (v) => save({ country: v })),
      h("p", { class: "note" }, t("country_help"))));

  // subscriptions
  const subs = mySubs();
  const providers = [...new Set([...allProviders(), ...subs])].sort((a, b) => a.localeCompare(b));
  const toggleSubscription = (name, checked) => {
    const stored = new Set(s.subscriptions);
    if (checked) stored.add(name);
    else for (const x of [...stored]) if (x === name || (simplify() && groupOf(x) === name)) stored.delete(x);
    save({ subscriptions: [...stored] });
  };
  const extra = h("input", { type: "text", placeholder: t("add_service_placeholder") });
  const subscriptions = h("div", { class: "section" },
    h("h3", {}, t("my_subscriptions")),
    h("p", { class: "note" }, t("subscriptions_help_lite")),
    h("div", { class: "checklist" }, providers.map((name) =>
      h("label", {}, h("input", {
        type: "checkbox", checked: subs.has(name),
        onchange: (e) => toggleSubscription(name, e.target.checked),
      }), name))),
    h("form", {
      class: "searchbar",
      onsubmit: (e) => {
        e.preventDefault();
        if (extra.value.trim()) save({ subscriptions: [...s.subscriptions, extra.value.trim()] });
      },
    }, extra, h("button", { type: "submit" }, "+")),
    h("label", { class: "switch" },
      h("input", {
        type: "checkbox", checked: simplify(),
        onchange: async (e) => { await setSimplify(e.target.checked); redraw(); },
      }), t("simplify_services")),
    h("p", { class: "note" }, t("simplify_services_help")));

  // which audio/subtitle languages are shown (none ticked: all)
  const languages = allLanguageCodes();
  for (const c of s.shown_languages || []) if (!languages.includes(c)) languages.push(c);
  const languageSection = languages.length ? h("div", { class: "section" },
    h("h3", {}, t("languages_title")),
    h("p", { class: "note" }, t("languages_help")),
    h("div", { class: "chips" }, languages.map((code) => {
      const on = (s.shown_languages || []).includes(code);
      return h("button", {
        class: "chip-toggle" + (on ? " on" : ""),
        onclick: () => save({ shown_languages: on ? s.shown_languages.filter((c) => c !== code) : [...(s.shown_languages || []), code] }),
      }, languageNames([code])[0]);
    }))) : null;

  // profile: password + log out
  const current = h("input", { type: "password", placeholder: t("current_password"), autocomplete: "current-password" });
  const fresh = h("input", { type: "password", placeholder: t("new_password"), autocomplete: "new-password" });
  const repeat = h("input", { type: "password", placeholder: t("repeat_password"), autocomplete: "new-password" });
  const account = h("div", { class: "section" },
    h("h3", {}, t("profile_section")),
    h("form", {
      class: "stack",
      onsubmit: async (e) => {
        e.preventDefault();
        if (fresh.value.length < 4) return toast(t("password_too_short"));
        if (fresh.value !== repeat.value) return toast(t("passwords_dont_match"));
        try {
          await api("PUT", `/profiles/${p.id}/password`, { current: current.value, new: fresh.value });
          toast(t("password_changed"));
          redraw();
        } catch (err) {
          toast(err.message === "Wrong password" ? t("login_failed") : err.message);
        }
      },
    }, h("span", { class: "note" }, t("change_password")), current, fresh, repeat,
      h("button", { type: "submit" }, t("change_password"))),
    h("button", {
      onclick: async () => {
        await api("POST", `/profiles/${p.id}/lock`, {});
        close();
        await switchProfile();
      },
    }, t("log_out_profile")),
    deleteProfileForm(p, close));

  // Letterboxd sync
  const username = h("input", {
    type: "text", value: s.letterboxd_user, placeholder: t("lb_username_placeholder"),
    disabled: !s.letterboxd_tos_ack, autocapitalize: "none", autocomplete: "off", spellcheck: "false",
  });
  const sync = h("div", { class: "section" },
    h("h3", {}, t("watchlist")),
    s.letterboxd_tos_ack ? h("p", { class: "note" }, t("tos_reminder")) : h("div", { class: "warning" }, rich(t("tos_warning"))),
    s.letterboxd_tos_ack ? null : h("label", { class: "switch" },
      h("input", { type: "checkbox", onchange: (e) => e.target.checked && save({ letterboxd_tos_ack: true }) }),
      t("tos_ack")),
    h("label", {}, h("span", { class: "note" }, t("lb_username")), username),
    h("button", {
      class: "primary", disabled: !s.letterboxd_tos_ack,
      onclick: async () => {
        try {
          await saveSettings({ letterboxd_user: username.value });
          watchStatus(await api("POST", `/profiles/${p.id}/sync`, {}));
          toast(t("sync_started"));
          close();
        } catch (e) {
          toast(e.message);
        }
      },
    }, t("sync_button")),
    s.last_sync ? h("p", { class: "note" }, t("last_sync", { when: formatDate(s.last_sync), user: s.letterboxd_user })) : null,
    h("label", { class: "switch" },
      h("input", {
        type: "checkbox", checked: s.show_ratings && s.letterboxd_tos_ack, disabled: !s.letterboxd_tos_ack,
        onchange: async (e) => {
          await save({ show_ratings: e.target.checked });
          await reloadProfile(); // ratings come and go with the setting
          watchStatus(await api("GET", `/profiles/${p.id}/status`));
        },
      }), t("lb_ratings")),
    h("p", { class: "note" }, s.letterboxd_tos_ack ? t("lb_ratings_help") : t("lb_ratings_need_ack")));

  // CSV upload
  const file = h("input", { type: "file", accept: ".csv,text/csv" });
  file.addEventListener("change", async () => {
    if (!file.files.length) return;
    try {
      const result = await api("POST", `/profiles/${p.id}/watchlist`, await file.files[0].text(), true);
      toast(t("upload_done", { count: result.count }));
      close();
      await reloadProfile();
      watchStatus(await api("GET", `/profiles/${p.id}/status`));
    } catch (e) {
      toast(e.message);
    }
  });
  const upload = h("div", { class: "section" },
    h("h3", {}, t("upload_expander")),
    h("p", { class: "note" }, t("upload_help")),
    file);

  const lists = listsSection(p, s, redraw);

  const refresh = h("div", { class: "section" },
    h("button", {
      onclick: async () => {
        watchStatus(await api("POST", `/profiles/${p.id}/refresh`, { force: true }));
        close();
      },
    }, t("refresh")),
    h("p", { class: "note" }, t("refresh_help")));

  return h("div", {},
    h("div", { class: "dialog-head" }, h("h2", {}, `⚙️ ${t("settings")} · ${p.name}`),
      h("button", { onclick: close, "aria-label": t("close") }, "✕")),
    h("div", { class: "dialog-body" }, general, subscriptions, languageSection, sync, upload, lists, refresh, account,
      p.is_admin ? adminSection(p) : null));
}

// A locked profile or expired login already switched to the right screen.
const HANDLED = ["login required", "profile locked"];
window.addEventListener("unhandledrejection", (e) => {
  if (HANDLED.includes(e.reason?.message)) e.preventDefault();
});

init().catch((e) => {
  // the login / unlock screens are already shown for these
  if (!HANDLED.includes(e.message)) mount(h("p", { class: "loading" }, "⚠️ " + e.message));
});
