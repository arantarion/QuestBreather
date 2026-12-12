"use strict";
/* Weekend Game Picker – all ranking happens client-side so sliders react instantly. */

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const api = async (path, body) => {
  const r = await fetch(path, body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const j = await r.json();
  if (!r.ok) throw new Error(j.error || r.statusText);
  return j;
};

const STORE_LABEL = { steam: "Steam", gog: "GOG", epic: "Epic", amazon: "Amazon" };
const storeIcon = (store, size = 15) =>
  `<svg class="sicon" viewBox="0 0 24 24" width="${size}" height="${size}" aria-hidden="true"><path fill="currentColor" d="${STORE_ICON_PATHS[store]}"/></svg>`;
const STATUSES = [["backlog", "Backlog"], ["wishlist", "Want to play"], ["playing", "Playing"], ["finished", "Played"], ["dropped", "Dropped"], ["hidden", "Hidden"]];

// Tags that make a game fine to drop into for an hour and leave for a week.
const SESSION_TAGS = new Set(["Roguelike", "Roguelite", "Action Roguelike", "Roguelike Deckbuilder", "Arcade", "Puzzle", "Racing",
  "Fighting", "Card Game", "Deckbuilding", "Sports", "Party", "Score Attack", "Rhythm", "Pinball", "Shoot 'Em Up", "Bullet Hell",
  "Arena Shooter", "Twin Stick Shooter", "Golf", "Football (Soccer)", "Match 3", "Word Game", "Trivia", "Board Game"]);
// Tags for games that are hard to resume after a week away.
const MEMORY_TAGS = new Set(["Grand Strategy", "4X", "CRPG", "Open World", "Massively Multiplayer", "MMORPG", "Colony Sim",
  "Automation", "Management", "Space Sim", "Wargame", "Sandbox", "Immersive Sim", "Economy", "Political Sim", "Flight"]);

const DEFAULT_PREFS = {
  weekendHours: 10, weekdayHours: 2, weeks: 3, playstyle: "main", alpha: 50, friction: 15, sessionFits: true, remaining: true,
  search: "", stores: [], statusFilter: "open", maxHours: "", minQuality: "", yearFrom: "", installedOnly: false,
  unplayedOnly: false, hideUnknownLen: false, hideUnrated: false, showNonGames: false, genres: {}, tags: [], features: [], sort: "score",
};
let prefs = { ...DEFAULT_PREFS, ...JSON.parse(localStorage.getItem("prefs") || "{}") };
// Prefs live on the server (so the app window, any browser and any port see the same ones); localStorage is
// only a fast first paint / fallback.
let prefsTimer;
const savePrefs = () => {
  localStorage.setItem("prefs", JSON.stringify(prefs));
  clearTimeout(prefsTimer);
  prefsTimer = setTimeout(() => api("/api/prefs", { prefs }).catch(() => {}), 400);
};

let games = [];
let ranked = [];
let shown = 0;
let openGame = null;
const PAGE = 60;

// ------------------------------------------------------------------ scoring
function quality(g) {
  const parts = [];
  if (g.mc) parts.push([g.mc, 1, `Metacritic ${g.mc}`]);
  if (g.oc) parts.push([g.oc, 1, `OpenCritic ${g.oc}`]);
  const n = (g.steam_pos || 0) + (g.steam_neg || 0);
  if (n >= 10) {
    const m = 30; // Bayesian shrink toward 70% for games with few reviews
    const pct = ((g.steam_pos + m * 0.7) / (n + m)) * 100;
    const asCritic = 20 + 0.7 * pct; // Steam % runs high; map 95% → ~86, 80% → 76
    parts.push([asCritic, Math.min(1, 0.4 + Math.log10(n) / 5), `Steam users ${Math.round((g.steam_pos / n) * 100)}% of ${fmtNum(n)}`]);
  }
  if (g.hltb && g.hltb.rating) parts.push([g.hltb.rating, 0.5, `HLTB players ${g.hltb.rating}`]);
  if (!parts.length) return { q: null, parts };
  const w = parts.reduce((a, p) => a + p[1], 0);
  return { q: Math.round(parts.reduce((a, p) => a + p[0] * p[1], 0) / w), parts };
}

function hoursFor(g) {
  const h = g.hltb;
  if (!h) return null;
  if (prefs.playstyle === "comp") return h.comp || h.extra || (h.main && h.main * 2) || null;
  if (prefs.playstyle === "extra") return h.extra || (h.main && h.main * 1.4) || h.comp || null;
  return h.main || h.extra || null;
}

const budget = () => Math.max(1, (+prefs.weeks || 1) * ((+prefs.weekendHours || 0) + (+prefs.weekdayHours || 0)));

// Tags that mean "there's a plot/world to keep in your head" – they veto the session-based label.
const STORY_TAGS = new Set(["Story Rich", "Open World", "Action-Adventure", "Choices Matter", "Narrative", "Visual Novel",
  "CRPG", "JRPG", "RPG", "Metroidvania", "Exploration", "Third Person", "Mystery"]);
// Steam tags are sorted by votes; only the top few describe what the game really is.
function isSession(g) {
  return g.tags.slice(0, 5).some((t) => SESSION_TAGS.has(t)) && !g.tags.slice(0, 8).some((t) => STORY_TAGS.has(t));
}
function memoryTags(g) { return g.tags.slice(0, 12).filter((t) => MEMORY_TAGS.has(t)); }

function evaluate(g) {
  const { q, parts } = quality(g);
  let hours = hoursFor(g);
  let remainingNote = null;
  if (hours && prefs.remaining && g.status === "playing" && g.playtime > 0) {
    const left = Math.max(hours * 0.15, hours - g.playtime / 60);
    remainingNote = `${fmtH(hours)} total, ~${fmtH(left)} left`;
    hours = left;
  }
  const B = budget();
  let fit;
  const session = isSession(g);
  if (hours == null) fit = 0.5;
  else if (hours <= B) fit = 1;
  else fit = Math.exp(-(hours - B) / (0.6 * B));
  if (session && prefs.sessionFits) fit = Math.max(fit, 0.9);
  const mem = memoryTags(g);
  const friction = mem.length && !session ? 1 - prefs.friction / 100 : 1;
  const qn = Math.min(1, Math.max(0.02, ((q ?? 62) - 40) / 55));
  const a = prefs.alpha / 100; // 0 = quality only, 1 = time only
  const score = Math.round(100 * Math.pow(qn, 1 - a) * Math.pow(Math.max(fit, 0.02), a) * friction);
  const weekends = hours ? hours / Math.max(1, +prefs.weekendHours + +prefs.weekdayHours) : null;
  return { q, parts, hours, fit, score, session, mem, friction, weekends, remainingNote };
}

// ------------------------------------------------------------------ filtering
function passes(g, ev) {
  const p = prefs;
  if (!p.showNonGames && g.type && g.type !== "game") return false;
  if (p.statusFilter === "open") { if (!["backlog", "playing", "wishlist"].includes(g.status)) return false; }
  else if (p.statusFilter === "all") { if (g.status === "hidden") return false; }
  else if (g.status !== p.statusFilter) return false;
  if (p.stores.length && !g.stores.some((s) => p.stores.includes(s.store))) return false;
  if (p.installedOnly && !g.installed) return false;
  if (p.unplayedOnly && g.playtime >= 120) return false;
  if (p.hideUnknownLen && ev.hours == null) return false;
  if (p.hideUnrated && ev.q == null) return false;
  if (p.maxHours !== "" && (ev.hours == null || ev.hours > +p.maxHours) && !(ev.session && p.sessionFits && ev.hours == null)) return false;
  if (p.minQuality !== "" && (ev.q == null || ev.q < +p.minQuality)) return false;
  if (p.yearFrom !== "" && (!g.year || g.year < +p.yearFrom)) return false;
  for (const [genre, mode] of Object.entries(p.genres)) {
    const has = g.genres.includes(genre);
    if (mode === 1 && !has) return false;
    if (mode === -1 && has) return false;
  }
  for (const t of p.tags) {
    const neg = t.startsWith("-");
    const name = neg ? t.slice(1) : t;
    const has = g.tags.includes(name) || g.genres.includes(name);
    if (neg ? has : !has) return false;
  }
  for (const f of p.features) if (!g.features.includes(f)) return false;
  if (p.search) {
    const hay = (g.title + " " + g.tags.join(" ") + " " + g.genres.join(" ") + " " + (g.developer || "")).toLowerCase();
    if (!p.search.toLowerCase().split(/\s+/).every((w) => hay.includes(w))) return false;
  }
  return true;
}

function sortFn() {
  const by = {
    score: (a, b) => b.ev.score - a.ev.score,
    quality: (a, b) => (b.ev.q ?? -1) - (a.ev.q ?? -1),
    short: (a, b) => (a.ev.hours ?? 1e9) - (b.ev.hours ?? 1e9),
    long: (a, b) => (b.ev.hours ?? -1) - (a.ev.hours ?? -1),
    title: (a, b) => a.g.title.localeCompare(b.g.title),
    year: (a, b) => (b.g.year || 0) - (a.g.year || 0),
    played: (a, b) => (b.g.last_played || 0) - (a.g.last_played || 0),
  };
  return by[prefs.sort] || by.score;
}

function recompute() {
  ranked = games.map((g) => ({ g, ev: evaluate(g) })).filter((x) => passes(x.g, x.ev)).sort(sortFn());
  shown = 0;
  $("#grid").innerHTML = "";
  renderMore();
  $("#empty").classList.toggle("hidden", ranked.length > 0);
  $("#count").textContent = `${ranked.length} of ${games.filter((g) => g.type === "game" || !g.type).length} games`;
  const B = budget();
  $("#budget").innerHTML = `Budget: <b>${fmtH(B)}</b> over ${prefs.weeks} week${prefs.weeks == 1 ? "" : "s"} — ` +
    `${prefs.weekendHours}h/weekend + ${prefs.weekdayHours}h/weekdays`;
  $("#frictionVal").textContent = `${prefs.friction}%`;
  renderNowPlaying();
  renderFacetCounts();
}

// ------------------------------------------------------------------ rendering
const fmtH = (h) => (h == null ? "?" : h < 1 ? `${Math.round(h * 60)}m` : h < 10 ? `${h.toFixed(1).replace(/\.0$/, "")}h` : `${Math.round(h)}h`);
const fmtNum = (n) => (n >= 1e6 ? (n / 1e6).toFixed(1) + "M" : n >= 1e3 ? (n / 1e3).toFixed(n >= 1e4 ? 0 : 1) + "k" : String(n));
const qClass = (q) => (q == null ? "" : q >= 80 ? "q-good" : q >= 65 ? "q-mid" : "q-bad");
// One badge per store, even if you own several editions there (installed if any of them is).
const storeBadges = (g) => Object.values(g.stores.reduce((acc, s) => {
  acc[s.store] = { store: s.store, installed: s.installed || !!acc[s.store]?.installed };
  return acc;
}, {})).map((s) => `<span class="st ${s.store}${s.installed ? " inst" : ""}" title="${STORE_LABEL[s.store]}${s.installed ? " (installed)" : ""}">${storeIcon(s.store)}</span>`).join("");

function coverHtml(g) {
  return `<img loading="lazy" src="${esc(g.cover || "")}" alt="" onerror="this.replaceWith(Object.assign(document.createElement('div'),{className:'noimg',textContent:this.dataset.t}))" data-t="${esc(g.title)}">`;
}

function cardHtml({ g, ev }) {
  const st = g.status !== "backlog" ? `<span class="status-badge">${esc(STATUSES.find((s) => s[0] === g.status)?.[1] || g.status)}</span>` : "";
  const len = ev.hours != null ? `<span title="HowLongToBeat (${prefs.playstyle})">⏱ <b>${fmtH(ev.hours)}</b></span>` :
    ev.session ? `<span title="Session-based">⏱ <b>∞</b> sessions</span>` : g.hltb_checked ? `<span>⏱ ?</span>` : `<span title="still fetching">⏱ …</span>`;
  const q = ev.q != null ? `<span title="${esc(ev.parts.map((p) => p[2]).join(" · "))}">★ <b class="${qClass(ev.q)}">${ev.q}</b></span>` : `<span>★ –</span>`;
  const wk = ev.weekends != null && !ev.session ? `<span title="weeks at your pace">${ev.weekends <= 1 ? "1 weekend" : `${Math.ceil(ev.weekends)} wks`}</span>` : "";
  return `<div class="card" data-id="${esc(g.id)}">
    <div class="cover">${coverHtml(g)}<span class="score" title="Pick score">${ev.score}</span>${st}
      ${g.status === "finished"
        ? `<button class="card-act" data-unplay="${esc(g.id)}" title="Move back to your backlog">↺ Not played</button>`
        : `<button class="card-act" data-played="${esc(g.id)}" title="Mark as played through – hides it from your backlog">✓ Played</button>`}</div>
    <div class="card-body">
      <div class="card-title">${esc(g.title)}</div>
      <div class="meta">${q}${len}${wk}<span class="stores">${storeBadges(g)}</span></div>
      ${timeline(g, ev)}
      <div class="tagline">${esc([...g.genres.slice(0, 2), ...g.tags.filter((t) => !g.genres.includes(t)).slice(0, 4)].join(" · "))}</div>
    </div></div>`;
}

// One segment per week of your "finish within" window. The blue fill is the game's length at your pace,
// mint is what you've already played, an amber end cap means it doesn't fit in the window.
function timeline(g, ev, big = false) {
  const per = Math.max(0.5, (+prefs.weekendHours || 0) + (+prefs.weekdayHours || 0));
  const W = Math.max(1, Math.min(12, +prefs.weeks || 1));
  const full = hoursFor(g);
  const played = (g.playtime || 0) / 60;
  const segs = (lenFill, doneFill) => Array.from({ length: W }, (_, i) =>
    `<span class="seg">${lenFill ? `<i class="len" style="width:${lenFill(i)}%"></i>` : ""}${doneFill ? `<i class="done" style="width:${doneFill(i)}%"></i>` : ""}</span>`).join("");
  const labels = big ? `<div class="tl-labels">${Array.from({ length: W }, (_, i) => `<span>Week ${i + 1}</span>`).join("")}</div>` : "";
  const fill = (h) => (i) => Math.round(Math.max(0, Math.min(1, (h - i * per) / per)) * 100);
  let cls, tip;
  if (full == null) {
    cls = ev.session ? "session" : "unknown";
    tip = ev.session ? "Session-based: play a run whenever, there's no story to forget"
      : g.hltb_checked ? "Length unknown (no HowLongToBeat match)" : "Length still being fetched";
    return `<div class="tl ${big ? "big " : ""}${cls}" title="${tip}">${segs(null, played ? fill(played) : null)}</div>${labels}`;
  }
  const over = full > W * per + 0.5; // small grace so "36.2h" vs a 36h window isn't flagged
  const weeksNeeded = full / per;
  tip = `${fmtH(full)} ${prefs.playstyle === "main" ? "main story" : prefs.playstyle === "extra" ? "main + extras" : "completionist"}`
    + ` ≈ ${weeksNeeded <= 1 ? "1 weekend" : `${weeksNeeded.toFixed(1)} weeks`} at ${fmtH(per)}/week`;
  if (played > 0) tip += ` · ${fmtH(played)} played (${Math.min(100, Math.round((played / full) * 100))}%)`;
  if (over) tip += ` · doesn't fit your ${W}-week window`;
  return `<div class="tl ${big ? "big " : ""}${over ? "over" : ""}" title="${esc(tip)}">${segs(fill(full), played ? fill(Math.min(played, full)) : null)}</div>${labels}`;
}

function activeFilterCount() {
  const p = prefs;
  return [p.search, p.stores.length, p.statusFilter !== "open", p.maxHours !== "", p.minQuality !== "", p.yearFrom !== "",
    p.installedOnly, p.unplayedOnly, p.hideUnknownLen, p.hideUnrated, p.showNonGames].filter(Boolean).length
    + Object.keys(p.genres).length + p.tags.length + p.features.length;
}

function renderMore() {
  if (shown >= ranked.length) return;
  const slice = ranked.slice(shown, shown + PAGE);
  $("#grid").insertAdjacentHTML("beforeend", slice.map(cardHtml).join(""));
  shown += slice.length;
}

function renderNowPlaying() {
  const playing = games.filter((g) => g.status === "playing").sort((a, b) => (b.notes_updated || 0) - (a.notes_updated || 0));
  $("#nowPlaying").classList.toggle("hidden", !playing.length);
  $("#npList").innerHTML = playing.map((g) => {
    const s = g.stores.find((x) => x.installed) || g.stores[0];
    const ago = g.notes_updated ? timeAgo(g.notes_updated) : "";
    return `<div class="np" data-id="${esc(g.id)}">
      <img src="${esc(g.cover || "")}" alt="" data-open="${esc(g.id)}">
      <div><div class="np-title">${esc(g.title)}</div>
        <div class="np-notes ${g.notes ? "" : "empty-notes"}">${esc(g.notes || "No notes yet — jot down where you are and what's next before you stop playing.")}</div>
        <div class="np-actions">
          <a class="btn small primary" href="${esc(s.launch)}">▶ ${storeIcon(s.store, 13)} Play</a>
          <button class="btn small" data-open="${esc(g.id)}">Notes${ago ? ` · ${ago}` : ""}</button>
        </div></div></div>`;
  }).join("");
}

function timeAgo(ts) {
  const d = (Date.now() / 1000 - ts) / 86400;
  return d < 1 ? "today" : d < 2 ? "yesterday" : d < 30 ? `${Math.floor(d)} days ago` : d < 365 ? `${Math.floor(d / 30)} mo ago` : `${Math.floor(d / 365)} yr ago`;
}

// ------------------------------------------------------------------ facets
function renderFacetCounts() {
  const base = games.filter((g) => g.type === "game" || !g.type);
  const cnt = {};
  base.forEach((g) => g.genres.forEach((x) => (cnt[x] = (cnt[x] || 0) + 1)));
  const top = Object.entries(cnt).sort((a, b) => b[1] - a[1]).slice(0, 26);
  $("#genreChips").innerHTML = top.map(([name, n]) => {
    const m = prefs.genres[name];
    return `<span class="chip ${m === 1 ? "on" : m === -1 ? "off" : ""}" data-genre="${esc(name)}">${esc(name)}<span class="n">${n}</span></span>`;
  }).join("");
  const tcnt = {};
  base.forEach((g) => g.tags.forEach((x) => (tcnt[x] = (tcnt[x] || 0) + 1)));
  $("#tagList").innerHTML = Object.entries(tcnt).sort((a, b) => b[1] - a[1]).map(([t, n]) => `<option value="${esc(t)}">${n} games</option>`).join("");
  $("#tagChips").innerHTML = prefs.tags.map((t) => `<span class="chip ${t.startsWith("-") ? "off" : "on"} x" data-tag="${esc(t)}">${esc(t.replace(/^-/, ""))}</span>`).join("");
  const feats = ["Single-player", "Co-op", "Online co-op", "Couch co-op", "Multiplayer", "Controller"];
  $("#featureChips").innerHTML = feats.map((f) => `<span class="chip ${prefs.features.includes(f) ? "on" : ""}" data-feature="${esc(f)}">${f}</span>`).join("");
  const storeCnt = {};
  base.forEach((g) => g.stores.forEach((s) => (storeCnt[s.store] = (storeCnt[s.store] || 0) + 1)));
  $("#storeChips").innerHTML = Object.keys(STORE_LABEL).map((s) =>
    `<button type="button" class="store-tile ${s} ${prefs.stores.includes(s) ? "on" : ""}" data-store="${s}" aria-pressed="${prefs.stores.includes(s)}">
      ${storeIcon(s, 18)}<span class="name">${STORE_LABEL[s]}</span><span class="n">${storeCnt[s] || 0}</span></button>`).join("");
  const n = activeFilterCount();
  $("#filterCount").textContent = n;
  $("#btnReset").disabled = n === 0;
  $("#btnReset").title = n ? `${n} active filter${n === 1 ? "" : "s"}` : "No filters active";
}

// ------------------------------------------------------------------ drawer
function findGame(id) { return games.find((g) => g.id === id); }

function openDrawer(id) {
  const g = findGame(id);
  if (!g) return;
  openGame = g;
  const ev = evaluate(g);
  const h = g.hltb;
  const launch = g.stores.map((s) => `<a class="btn ${s.installed ? "primary" : ""}" href="${esc(s.launch)}" title="${esc(s.title)}">${storeIcon(s.store)} ${STORE_LABEL[s.store]}${s.installed ? " (installed)" : ""}${s.playtime ? ` · ${fmtH(s.playtime / 60)} played` : ""}</a>`).join("");
  const q = encodeURIComponent(g.title);
  const links = [
    g.appid && `<a href="https://store.steampowered.com/app/${g.appid}" target="_blank" rel="noopener">Steam store</a>`,
    h && `<a href="https://howlongtobeat.com/game/${h.id}" target="_blank" rel="noopener">HowLongToBeat</a>`,
    g.mc_url && `<a href="${esc(g.mc_url)}" target="_blank" rel="noopener">Metacritic</a>`,
    g.oc_url ? `<a href="${esc(g.oc_url)}" target="_blank" rel="noopener">OpenCritic</a>` : `<a href="https://opencritic.com/search?criteria=${q}" target="_blank" rel="noopener">OpenCritic</a>`,
    `<a href="https://www.youtube.com/results?search_query=${q}+story+so+far+recap" target="_blank" rel="noopener">YouTube recap</a>`,
    `<a href="https://www.pcgamingwiki.com/w/index.php?search=${q}" target="_blank" rel="noopener">PCGamingWiki</a>`,
  ].filter(Boolean).join("");
  const fitTxt = ev.hours == null ? (ev.session && prefs.sessionFits ? "session-based, fits any schedule" : "length unknown")
    : ev.hours <= budget() ? `fits in your ${fmtH(budget())} budget` : `exceeds your ${fmtH(budget())} budget`;

  $("#drawer").innerHTML = `
    <div class="hero">${coverHtml(g)}<button class="x" id="drawerClose">✕</button></div>
    <div class="content">
      <h2>${esc(g.title)}</h2>
      <div class="muted">${esc([g.developer, g.year, g.genres.join(", ")].filter(Boolean).join(" · "))}</div>
      <div class="launch-row">${launch}</div>

      <h4>Status</h4>
      <div class="seg" id="statusSeg">${STATUSES.map(([k, l]) => `<button data-status="${k}" class="${g.status === k ? "on" : ""}">${l}</button>`).join("")}</div>

      <h4>Where I left off / what's next</h4>
      <textarea id="notes" placeholder="e.g. Act 2, just reached the city. Next: find the blacksmith quest. Build: stealth archer. Controls: Q = dodge.">${esc(g.notes)}</textarea>
      <div class="savehint" id="saveHint">${g.notes_updated ? `Saved ${timeAgo(g.notes_updated)}` : "Saved automatically"}</div>

      <h4>Why this score: ${ev.score}</h4>
      <div class="breakdown">
        <span class="k">Quality</span><span><b class="${qClass(ev.q)}">${ev.q ?? "unrated"}</b> ${ev.parts.length ? "— " + esc(ev.parts.map((p) => p[2]).join(" · ")) : ""}</span>
        <span class="k">Length</span><span>${ev.hours != null ? `<b>${fmtH(ev.hours)}</b> (${prefs.playstyle === "main" ? "main story" : prefs.playstyle === "extra" ? "main + extras" : "completionist"}) — ${fitTxt}` : fitTxt}${ev.remainingNote ? ` <span class="muted">(${ev.remainingNote})</span>` : ""}</span>
        <span class="k">Time fit</span><span>${Math.round(ev.fit * 100)}%${ev.weekends != null && !ev.session ? ` · about ${ev.weekends <= 1 ? "one weekend" : Math.ceil(ev.weekends) + " weeks"} at your pace` : ""}</span>
        ${ev.mem.length ? `<span class="k">Re-entry</span><span>memory-heavy (${esc(ev.mem.join(", "))})${ev.friction < 1 ? ` · ×${ev.friction.toFixed(2)}` : ""}</span>` : ""}
        ${ev.session ? `<span class="k">Re-entry</span><span class="q-good">easy to pick up: session-based</span>` : ""}
        ${g.playtime ? `<span class="k">Played</span><span>${fmtH(g.playtime / 60)}${g.last_played ? `, last ${timeAgo(g.last_played)}` : ""}</span>` : ""}
      </div>

      <h4>Your ${prefs.weeks}-week window</h4>
      ${timeline(g, ev, true)}
      <div class="tl-legend"><span><i style="background:var(--accent)"></i>length at your pace</span><span><i style="background:var(--accent2)"></i>already played</span><span><i style="background:var(--warn)"></i>doesn't fit</span></div>

      <h4>How long to beat</h4>
      ${h ? `<div class="times"><div><b>${fmtH(h.main)}</b><small>Main story</small></div><div><b>${fmtH(h.extra)}</b><small>Main + extras</small></div><div><b>${fmtH(h.comp)}</b><small>Completionist</small></div></div>` : `<div class="muted">${g.hltb_checked ? "No match found." : "Not fetched yet."}</div>`}
      <div class="matchbox" id="hltbBox">
        HLTB match: <b>${h ? esc(h.name) : "none"}</b> ${h && h.similarity < 1 ? `<span class="muted">(${Math.round(h.similarity * 100)}% similar)</span>` : ""}
        <a href="#" data-fix="hltb">change</a>
      </div>
      <div class="matchbox" id="steamBox">
        Steam page: <b>${g.appid ? esc(g.steam_match || g.title) + ` (${g.appid})` : "none"}</b>
        ${g.stores.some((s) => s.store === "steam") ? "" : `<a href="#" data-fix="steam">change</a>`}
      </div>

      ${g.tags.length ? `<h4>Tags</h4><div class="chips">${g.tags.map((t) => `<span class="chip" data-addtag="${esc(t)}">${esc(t)}</span>`).join("")}</div>` : ""}
      ${g.features.length ? `<div class="muted" style="margin-top:6px">${esc(g.features.join(" · "))}</div>` : ""}
      ${g.description ? `<h4>About</h4><div class="desc">${esc(g.description)}</div>` : ""}
      <h4>Links</h4><div class="links">${links}</div>
    </div>`;
  $("#drawer").classList.add("open");
  $("#drawerBackdrop").classList.remove("hidden");
  $("#drawer").scrollTop = 0;
}

function closeDrawer() {
  $("#drawer").classList.remove("open");
  $("#drawerBackdrop").classList.add("hidden");
  openGame = null;
}

async function setState(g, fields) {
  Object.assign(g, fields, { notes_updated: Date.now() / 1000 });
  await api("/api/state", { norms: g.norms, ...fields });
}

function matchUI(kind) {
  const g = openGame;
  const box = kind === "hltb" ? $("#hltbBox") : $("#steamBox");
  box.insertAdjacentHTML("beforeend", `
    <div class="search-line"><input value="${esc(g.title)}" id="fixQ"><button class="btn small" id="fixGo">Search</button>
    <button class="btn small" id="fixNone" title="Mark as having no match">No match</button>
    ${(kind === "hltb" ? g.overrides.hltb : g.overrides.steam) != null ? `<button class="btn small" id="fixAuto">Auto</button>` : ""}</div>
    <div class="cands" id="fixCands"></div>`);
  const run = async () => {
    $("#fixCands").innerHTML = `<span class="muted">Searching…</span>`;
    try {
      const r = await api(`/api/${kind === "hltb" ? "hltb_search" : "steam_search"}?q=${encodeURIComponent($("#fixQ").value)}`);
      $("#fixCands").innerHTML = r.candidates.map((c) => kind === "hltb"
        ? `<div class="cand" data-pick="${c.id}"><span>${esc(c.name)} ${c.year ? `(${c.year})` : ""}</span><span class="muted">${fmtH(c.main)} / ${fmtH(c.extra)}</span></div>`
        : `<div class="cand" data-pick="${c.appid}"><span>${esc(c.name)}</span><span class="muted">${c.appid}</span></div>`).join("") || `<span class="muted">Nothing found.</span>`;
    } catch (e) { $("#fixCands").innerHTML = `<span class="q-bad">${esc(e.message)}</span>`; }
  };
  const apply = async (val) => {
    toast("Updating…");
    await api("/api/match", { norms: g.norms, [kind === "hltb" ? "hltb_id" : "steam_appid"]: val });
    await loadGames();
    const ng = games.find((x) => x.norms.some((n) => g.norms.includes(n)));
    if (ng) openDrawer(ng.id);
    toast("Updated");
  };
  $("#fixGo").onclick = run;
  $("#fixQ").onkeydown = (e) => e.key === "Enter" && run();
  $("#fixNone").onclick = () => apply(0);
  if ($("#fixAuto")) $("#fixAuto").onclick = () => apply(null);
  $("#fixCands").onclick = (e) => { const c = e.target.closest("[data-pick]"); if (c) apply(+c.dataset.pick); };
  run();
}

// ------------------------------------------------------------------ pick for me
function pickForMe() {
  const pool = ranked.filter((x) => x.g.status !== "playing" && x.g.status !== "finished").slice(0, 20);
  if (!pool.length) return toast("No candidates — loosen the filters.");
  const chosen = [];
  const bag = [...pool];
  while (chosen.length < 3 && bag.length) {
    const total = bag.reduce((a, x) => a + Math.pow(x.ev.score + 1, 2), 0);
    let r = Math.random() * total;
    const i = bag.findIndex((x) => (r -= Math.pow(x.ev.score + 1, 2)) <= 0);
    chosen.push(bag.splice(i < 0 ? 0 : i, 1)[0]);
  }
  $("#pickHint").textContent = `Weighted random from your top ${pool.length} with the current filters. Budget: ${fmtH(budget())}.`;
  $("#pickList").innerHTML = chosen.map(({ g, ev }) => {
    const why = [];
    if (ev.hours != null) why.push(ev.weekends <= 1 ? `~${fmtH(ev.hours)} — done in one weekend` : `~${fmtH(ev.hours)} — about ${Math.ceil(ev.weekends)} weeks at your pace`);
    else if (ev.session) why.push("Session-based: no story to forget between weekends");
    if (ev.q != null) why.push(`Quality ${ev.q}: ${ev.parts.map((p) => p[2]).join(", ")}`);
    if (g.installed) why.push("Already installed");
    if (g.playtime > 0) why.push(`You've played ${fmtH(g.playtime / 60)} before`);
    if (ev.mem.length) why.push(`Heads-up: ${ev.mem.join(", ")} — keep notes!`);
    const s = g.stores.find((x) => x.installed) || g.stores[0];
    return `<div class="pick"><img src="${esc(g.cover || "")}" alt=""><div class="pb">
      <b>${esc(g.title)}</b><span class="muted">${esc(g.genres.slice(0, 3).join(" · "))}</span>
      <ul>${why.map((w) => `<li>${esc(w)}</li>`).join("")}</ul>
      <div class="pa"><button class="btn primary small" data-start="${esc(g.id)}">Start playing</button>
      <a class="btn small" href="${esc(s.launch)}">${storeIcon(s.store, 13)} ${STORE_LABEL[s.store]}</a>
      <button class="btn small" data-open="${esc(g.id)}">Details</button></div></div></div>`;
  }).join("");
  $("#pickModal").classList.remove("hidden");
}

// ------------------------------------------------------------------ status / settings
let pollTimer = null;
let lastReload = 0;
async function pollStatus() {
  let s;
  try { s = await api("/api/status"); } catch { return; }
  const ws = Object.entries(s.workers || {});
  const pill = $("#progressPill");
  if (s.running) {
    const done = ws.reduce((a, [, w]) => a + (w.done || 0), 0);
    const total = ws.reduce((a, [, w]) => a + (w.total || 0), 0);
    pill.textContent = `Fetching metadata… ${done}/${total}`;
    pill.classList.add("busy");
    if (Date.now() - lastReload > 20000) { lastReload = Date.now(); loadGames(true); }
  } else {
    pill.textContent = ws.length ? "Metadata up to date ✓" : "Metadata idle";
    pill.classList.remove("busy");
    if (pollTimer && ws.length) { loadGames(true); }
  }
  $("#statusDetail").innerHTML = ws.map(([name, w]) => `<div class="w"><b>${esc(w.label || name)}</b> — ${esc(w.state)} ${w.done || 0}/${w.total || 0}
      ${w.current ? `<span class="muted">· ${esc(w.current)}</span>` : ""}<div class="bar"><i style="width:${w.total ? (100 * w.done) / w.total : 0}%"></i></div></div>`).join("")
    + (s.errors.length ? `<div class="errs">${esc(s.errors.join("\n"))}</div>` : "");
  clearTimeout(pollTimer);
  pollTimer = s.running ? setTimeout(pollStatus, 3000) : null;
}

async function openSettings() {
  const s = await api("/api/settings");
  $("#sSteamKey").value = "";
  $("#sSteamKey").placeholder = s.has_steam_api_key ? "•••••• (saved — leave empty to keep)" : "not set";
  $("#sSteamId").value = s.steam_id64 || "";
  $("#sSteamId").placeholder = s.detected_steam_id64 ? `auto: ${s.detected_steam_id64}` : "";
  $("#sOcKey").value = "";
  $("#sOcKey").placeholder = s.has_opencritic_key ? "•••••• (saved — leave empty to keep)" : "not set";
  $("#sOcLimit").value = s.opencritic_daily_limit;
  $("#sSteamPath").value = s.steam_path || "";
  $("#sSteamPath").placeholder = s.detected_steam_path ? `auto: ${s.detected_steam_path}` : "not found – enter your Steam folder";
  $("#sHeroicPath").value = s.heroic_path || "";
  $("#sHeroicPath").placeholder = s.detected_heroic_path ? `auto: ${s.detected_heroic_path}` : "not found – enter Heroic's config folder";
  renderAccounts(s);
  $("#settingsModal").classList.remove("hidden");
  pollStatus();
}

// ------------------------------------------------------------------ store accounts (GOG / Epic / Amazon)
const ACCOUNT_HELP = {
  gog: "Sign in on GOG in the tab that just opened. You'll end up on an almost empty page — copy its <b>full address</b> from the address bar and paste it here.",
  epic: "Sign in on Epic in the tab that just opened. You'll then see a short page of text containing <code>authorizationCode</code> — copy all of it (or just the code) and paste it here.",
  amazon: "Sign in on Amazon in the tab that just opened. You'll land on amazon.com (it may look like an error or the home page) — copy its <b>full address</b> from the address bar and paste it here.",
};
const accountUrls = {};

function renderAccounts(s) {
  const acc = s.accounts || {};
  $("#accounts").innerHTML = ["gog", "epic", "amazon"].map((st) => {
    const a = acc[st] || {};
    const state = a.connected ? `Connected${a.name ? ` as <b>${esc(a.name)}</b>` : ""}`
      : s.detected_heroic_path ? "Not connected · library comes from Heroic" : "Not connected";
    return `<div class="acct ${a.connected ? "on" : ""}" data-acct="${st}">
      <div class="acct-row">
        <span class="acct-logo ${st}">${storeIcon(st, 20)}</span>
        <div class="acct-main"><b>${STORE_LABEL[st]}</b><span class="muted">${state}</span>
          ${a.last_error ? `<span class="acct-err">Last import failed: ${esc(a.last_error)}</span>` : ""}</div>
        ${a.connected
          ? `<button type="button" class="btn small" data-acct-disconnect="${st}">Disconnect</button>`
          : `<button type="button" class="btn small primary" data-acct-connect="${st}">Connect</button>`}
      </div>
      <div class="acct-finish hidden">
        <p>${ACCOUNT_HELP[st]}</p>
        <div class="acct-paste"><input type="text" placeholder="Paste here…" autocomplete="off" spellcheck="false">
          <button type="button" class="btn small primary" data-acct-finish="${st}">Finish</button></div>
        <div class="acct-foot"><a href="#" data-acct-reopen="${st}">Open the sign-in page again</a>
          <a href="#" data-acct-cancel="${st}">Cancel</a></div>
        <div class="acct-msg"></div>
      </div>
    </div>`;
  }).join("");
}

// Spinner + label inside a button while a slow request runs; keeps the button's width so nothing jumps.
function setBusy(btn, label) {
  if (!btn) return;
  if (label) {
    if (!btn.classList.contains("busy")) { btn.dataset.idle = btn.innerHTML; btn.style.minWidth = btn.offsetWidth + "px"; }
    btn.innerHTML = `<span class="spinner" aria-hidden="true"></span>${esc(label)}`;
    btn.classList.add("busy");
    btn.disabled = true;
    btn.setAttribute("aria-busy", "true");
  } else {
    if (btn.dataset.idle != null) btn.innerHTML = btn.dataset.idle;
    btn.classList.remove("busy");
    btn.disabled = false;
    btn.style.minWidth = "";
    btn.removeAttribute("aria-busy");
  }
}

function bindAccounts() {
  let ticker;
  $("#accounts").addEventListener("click", async (e) => {
    const t = e.target.closest("[data-acct-connect],[data-acct-finish],[data-acct-disconnect],[data-acct-reopen],[data-acct-cancel]");
    if (!t || t.classList.contains("busy")) return;
    e.preventDefault();
    const box = t.closest(".acct");
    const msg = $(".acct-msg", box);
    const d = t.dataset;
    try {
      if (d.acctConnect) {
        setBusy(t, "Opening…");
        const r = await api("/api/accounts/start", { store: d.acctConnect });
        setBusy(t, null);
        accountUrls[d.acctConnect] = r.url;
        window.open(r.url, "_blank", "noopener");
        $(".acct-finish", box).classList.remove("hidden");
        t.classList.add("hidden");
        $(".acct-paste input", box).focus();
      } else if (d.acctReopen) {
        window.open(accountUrls[d.acctReopen], "_blank", "noopener");
      } else if (d.acctCancel) {
        $(".acct-finish", box).classList.add("hidden");
        $("[data-acct-connect]", box)?.classList.remove("hidden");
      } else if (d.acctFinish) {
        const text = $(".acct-paste input", box).value.trim();
        if (!text) { msg.textContent = "Paste the address or code first."; return; }
        setBusy(t, "Connecting…");
        $(".acct-paste input", box).disabled = true;
        $(".acct-foot", box).classList.add("hidden");
        msg.className = "acct-msg";
        const started = Date.now();
        const tick = () => {
          const sec = Math.round((Date.now() - started) / 1000);
          msg.textContent = `Signing in and reading your ${STORE_LABEL[d.acctFinish]} library…` +
            (sec >= 3 ? ` ${sec}s` : "") + (sec >= 10 ? " — big libraries take a while the first time" : "");
        };
        tick();
        clearInterval(ticker);
        ticker = setInterval(tick, 1000);
        const r = await api("/api/accounts/finish", { store: d.acctFinish, text });
        clearInterval(ticker);
        setBusy(t, "Loading games…");
        const res = (r.sync || []).find((x) => x.store === d.acctFinish) || {};
        renderAccounts({ accounts: r.accounts, detected_heroic_path: true });
        toast(`${STORE_LABEL[d.acctFinish]} connected${r.name ? ` as ${r.name}` : ""}: ${res.count ?? 0} games` +
          (res.warning ? ` — ${res.warning}` : ""), res.warning ? 9000 : 5000);
        await loadGames();
        await api("/api/enrich", {});
        pollStatus();
        openSettings();
      } else if (d.acctDisconnect) {
        if (!confirm(`Disconnect ${STORE_LABEL[d.acctDisconnect]}? The app forgets its sign-in. Your notes and statuses stay; ` +
          `its games will come from Heroic again, or disappear if you don't use Heroic.`)) return;
        setBusy(t, "Disconnecting…");
        await api("/api/accounts/disconnect", { store: d.acctDisconnect });
        toast(`${STORE_LABEL[d.acctDisconnect]} disconnected`);
        await loadGames();
        openSettings();
      }
    } catch (err) {
      clearInterval(ticker);
      if (msg) { msg.className = "acct-msg acct-err"; msg.textContent = err.message; }
      else toast(err.message, 8000);
      setBusy(t, null);
      const inp = $(".acct-paste input", box);
      if (inp) inp.disabled = false;
      $(".acct-foot", box)?.classList.remove("hidden");
    }
  });
  $("#accounts").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && e.target.matches(".acct-paste input")) $("[data-acct-finish]", e.target.closest(".acct")).click();
  });
}

async function saveSettings() {
  const body = { steam_id64: $("#sSteamId").value.trim(), opencritic_daily_limit: +$("#sOcLimit").value || 0,
    steam_path: $("#sSteamPath").value.trim(), heroic_path: $("#sHeroicPath").value.trim() };
  if ($("#sSteamKey").value.trim()) body.steam_api_key = $("#sSteamKey").value.trim();
  if ($("#sOcKey").value.trim()) body.opencritic_rapidapi_key = $("#sOcKey").value.trim();
  await api("/api/settings", body);
  $("#settingsModal").classList.add("hidden");
  await syncNow();
}

async function syncNow() {
  const btn = $("#btnSync");
  if (btn.classList.contains("busy")) return; // already syncing
  setBusy(btn, "Syncing…");
  try {
    const r = await api("/api/sync", {});
    const warn = r.results.filter((x) => x.warning).map((x) => x.warning);
    toast(r.results.map((x) => `${STORE_LABEL[x.store] || x.store}: ${x.count}`).join(" · ") + (warn.length ? " — " + warn.join(" ") : ""), warn.length ? 9000 : 4000);
    await loadGames();
    await api("/api/enrich", {});
    pollStatus();
  } catch (e) { toast("Sync failed: " + e.message, 8000); }
  finally { setBusy(btn, null); }
}

let toastTimer;
function toast(msg, ms = 3000, action = null) {
  const t = $("#toast");
  t.textContent = msg;
  if (action) {
    const b = Object.assign(document.createElement("button"), { className: "btn small", textContent: action.label });
    b.onclick = () => { t.classList.add("hidden"); action.fn(); };
    t.append(" ", b);
  }
  t.classList.remove("hidden");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.add("hidden"), ms);
}

async function loadGames(keepScroll = false) {
  const y = window.scrollY;
  const r = await api("/api/games");
  games = r.games;
  if (openGame) openGame = games.find((g) => g.norms.some((n) => openGame.norms.includes(n))) || openGame;
  const n = shown;
  recompute();
  if (keepScroll) { while (shown < n && shown < ranked.length) renderMore(); window.scrollTo(0, y); }
}

// ------------------------------------------------------------------ wiring
// Replace native number spinners with - / + buttons (hold to repeat). Inputs with a placeholder are
// optional: stepping below the minimum clears them back to "any", stepping up from empty jumps to data-start.
function makeSteppers() {
  const icon = (d) => `<svg viewBox="0 0 12 12" aria-hidden="true"><path d="${d}" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" fill="none"/></svg>`;
  for (const input of $$(".sidebar input[type=number]")) {
    const wrap = document.createElement("span");
    wrap.className = "stepper";
    input.replaceWith(wrap);
    const unit = `<span class="unit">${input.dataset.unit || ""}</span>`;
    wrap.innerHTML = `<button type="button" class="dec" aria-label="Decrease">${icon("M2.5 6h7")}</button>`;
    wrap.append(input);
    wrap.insertAdjacentHTML("beforeend", `${unit}<button type="button" class="inc" aria-label="Increase">${icon("M2.5 6h7M6 2.5v7")}</button>`);
    const optional = input.hasAttribute("placeholder");
    const min = input.min === "" ? -Infinity : +input.min;
    const max = input.max === "" ? Infinity : +input.max;
    const step = +input.step || 1;
    const dec = wrap.querySelector(".dec");
    const inc = wrap.querySelector(".inc");
    const sync = () => {
      const v = input.value === "" ? null : +input.value;
      dec.disabled = v == null || (!optional && v <= min);
      inc.disabled = v != null && v >= max;
      const u = wrap.querySelector(".unit");
      if (u) u.style.visibility = v == null ? "hidden" : "visible";
    };
    const bump = (dir) => {
      let v = input.value === "" ? null : +input.value;
      if (v == null) {
        if (dir < 0) return;
        v = +(input.dataset.start ?? (min === -Infinity ? 0 : min));
      } else {
        v = Math.round((v + dir * step) / step) * step;
      }
      if (v < min) input.value = optional ? "" : String(min);
      else input.value = String(Math.min(max, +v.toFixed(2)));
      input.dispatchEvent(new Event("input", { bubbles: true }));
      sync();
    };
    for (const [b, dir] of [[dec, -1], [inc, 1]]) {
      let hold, rep;
      const stop = () => { clearTimeout(hold); clearInterval(rep); };
      b.addEventListener("pointerdown", (e) => {
        if (b.disabled || e.button !== 0) return;
        e.preventDefault();
        bump(dir);
        hold = setTimeout(() => (rep = setInterval(() => (b.disabled ? stop() : bump(dir)), 70)), 400);
      });
      ["pointerup", "pointerleave", "pointercancel"].forEach((ev) => b.addEventListener(ev, stop));
      b.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); bump(dir); } });
    }
    input.addEventListener("input", sync);
    input.addEventListener("stepper-sync", sync);
  }
}
const syncSteppers = () => $$(".stepper input").forEach((i) => i.dispatchEvent(new Event("stepper-sync")));

function bindControls() {
  const num = ["weekendHours", "weekdayHours", "weeks"];
  const plain = ["playstyle", "statusFilter", "maxHours", "minQuality", "yearFrom", "sort", "search"];
  const ranges = ["alpha", "friction"];
  const checks = ["sessionFits", "remaining", "installedOnly", "unplayedOnly", "hideUnknownLen", "hideUnrated", "showNonGames"];
  let t;
  const changed = () => { savePrefs(); clearTimeout(t); t = setTimeout(recompute, 60); };
  for (const id of [...num, ...plain, ...ranges]) {
    const el = $("#" + id);
    el.value = prefs[id];
    el.addEventListener("input", () => { prefs[id] = num.includes(id) || ranges.includes(id) ? +el.value : el.value; changed(); });
  }
  for (const id of checks) {
    const el = $("#" + id);
    el.checked = !!prefs[id];
    el.addEventListener("change", () => { prefs[id] = el.checked; changed(); });
  }
  document.addEventListener("click", (e) => {
    const c = e.target.closest("[data-genre],[data-store],[data-feature],[data-tag],[data-addtag]");
    if (!c) return;
    if (c.dataset.genre) { const k = c.dataset.genre; const m = prefs.genres[k]; if (m === 1) prefs.genres[k] = -1; else if (m === -1) delete prefs.genres[k]; else prefs.genres[k] = 1; }
    if (c.dataset.store) { const s = c.dataset.store; prefs.stores = prefs.stores.includes(s) ? prefs.stores.filter((x) => x !== s) : [...prefs.stores, s]; }
    if (c.dataset.feature) { const f = c.dataset.feature; prefs.features = prefs.features.includes(f) ? prefs.features.filter((x) => x !== f) : [...prefs.features, f]; }
    if (c.dataset.tag) {
      const tg = c.dataset.tag;
      // click once: include → exclude → remove
      prefs.tags = tg.startsWith("-") ? prefs.tags.filter((x) => x !== tg) : prefs.tags.map((x) => (x === tg ? "-" + tg : x));
    }
    if (c.dataset.addtag) { if (!prefs.tags.includes(c.dataset.addtag)) prefs.tags.push(c.dataset.addtag); closeDrawer(); toast(`Filtering by tag “${c.dataset.addtag}”`); }
    savePrefs(); recompute();
  });
  $("#tagInput").addEventListener("change", (e) => {
    const v = e.target.value.trim();
    if (v && !prefs.tags.includes(v)) { prefs.tags.push(v); savePrefs(); recompute(); }
    e.target.value = "";
  });
  $("#btnReset").onclick = () => {
    const keep = ["weekendHours", "weekdayHours", "weeks", "playstyle", "alpha", "friction", "sessionFits", "remaining", "sort"];
    const k = Object.fromEntries(keep.map((x) => [x, prefs[x]]));
    prefs = { ...structuredClone(DEFAULT_PREFS), ...k };
    savePrefs();
    for (const id of ["statusFilter", "maxHours", "minQuality", "yearFrom", "search"]) $("#" + id).value = prefs[id];
    for (const id of ["installedOnly", "unplayedOnly", "hideUnknownLen", "hideUnrated", "showNonGames"]) $("#" + id).checked = prefs[id];
    syncSteppers();
    recompute();
  };

  $("#grid").addEventListener("click", (e) => {
    const pb = e.target.closest("[data-played],[data-unplay]");
    if (pb) {
      const g = findGame(pb.dataset.played || pb.dataset.unplay);
      const prev = g.status;
      const next = pb.dataset.played ? "finished" : "backlog";
      setState(g, { status: next }).then(() => {
        recompute();
        toast(next === "finished" ? `“${g.title}” marked as played` : `“${g.title}” back in your backlog`, 6000,
          { label: "Undo", fn: () => setState(g, { status: prev }).then(recompute) });
      });
      return;
    }
    const c = e.target.closest(".card");
    if (c) openDrawer(c.dataset.id);
  });
  document.addEventListener("click", (e) => {
    const o = e.target.closest("[data-open]");
    if (o) { $("#pickModal").classList.add("hidden"); openDrawer(o.dataset.open); }
    const s = e.target.closest("[data-start]");
    if (s) {
      const g = findGame(s.dataset.start);
      setState(g, { status: "playing" }).then(() => { $("#pickModal").classList.add("hidden"); recompute(); openDrawer(g.id); toast(`${g.title} → Playing. Add a note when you stop!`); });
    }
    if (e.target.closest("[data-close]")) e.target.closest(".modal").classList.add("hidden");
  });
  $("#drawerBackdrop").onclick = closeDrawer;
  $("#drawer").addEventListener("click", (e) => {
    if (e.target.id === "drawerClose") return closeDrawer();
    const sb = e.target.closest("[data-status]");
    if (sb && openGame) {
      const g = openGame;
      setState(g, { status: sb.dataset.status }).then(() => { $$("#statusSeg button").forEach((b) => b.classList.toggle("on", b === sb)); recompute(); });
    }
    const fx = e.target.closest("[data-fix]");
    if (fx) { e.preventDefault(); if (!$("#fixQ")) matchUI(fx.dataset.fix); }
  });
  let noteTimer;
  $("#drawer").addEventListener("input", (e) => {
    if (e.target.id !== "notes" || !openGame) return;
    const g = openGame;
    const val = e.target.value;
    $("#saveHint").textContent = "Saving…";
    clearTimeout(noteTimer);
    noteTimer = setTimeout(async () => { await setState(g, { notes: val }); $("#saveHint").textContent = "Saved just now"; renderNowPlaying(); }, 600);
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") { closeDrawer(); $$(".modal").forEach((m) => m.classList.add("hidden")); }
  });
  $("#btnPick").onclick = pickForMe;
  $("#btnReroll").onclick = pickForMe;
  $("#btnSync").onclick = syncNow;
  $("#btnSettings").onclick = openSettings;
  $("#progressPill").onclick = openSettings;
  $("#btnSaveSettings").onclick = saveSettings;
  bindAccounts();
  $("#btnRetry").onclick = async () => { await api("/api/enrich", { retry_missing: true }); toast("Retrying games that weren't found…"); pollStatus(); };
  new IntersectionObserver((es) => es[0].isIntersecting && renderMore(), { rootMargin: "800px" }).observe($("#sentinel"));
}

// Tell the server a page is open (it quits after the last tab closes when it has no app window).
const ping = () => fetch("/api/ping", { method: "POST" }).catch(() => {});
ping();
setInterval(ping, 20000);
addEventListener("pagehide", () => navigator.sendBeacon("/api/bye"));

(async () => {
  try {
    const sp = await api("/api/prefs");
    if (sp.prefs) prefs = { ...DEFAULT_PREFS, ...sp.prefs };
    else if (localStorage.getItem("prefs")) savePrefs();   // first start with server-side prefs: move them over
  } catch { /* server too old or unreachable: keep local prefs */ }
  makeSteppers();
  bindControls();
  syncSteppers();
  loadGames().then(() => {
    pollStatus();
    if (!games.length) toast("Reading your libraries… this takes a few seconds.", 5000);
    setTimeout(() => { if (!games.length) loadGames(); }, 4000);
  });
})();
