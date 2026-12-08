/* Subpath-safe trilingual frontend client (EN default / ZH / KO) with clickable sorting,
 * dedicated #champion/<id> dossier pages, LoLalytics-style hover tooltips, and opt-in Local Anvil Lab.
 */

const state = {
  overview: null,
  activeTab: "advisor",
  detailChampionId: null,
  localAnvilEnabled: false,
  codexMode: "augments",
  codexRarity: "",
  codexItemCat: "prismatic",
  advisorLoaded: false,
  taxonomyLoaded: false,
  metaLoaded: false,
  codexLoaded: false,
  anvilLoaded: false,
  // Advisor state
  advCatalog: [],
  advById: {},
  advArchetypes: [],
  advPicks: [],
  advBans: [],
  advBanMode: false,
  advPickerArch: "",
  advLastData: null,
  // Taxonomy state
  taxRawData: null,
  taxMechFilter: "",
  // Meta table cached rows for instant client-side header sorting
  metaChampRows: [],
  metaCutoff: 3,
  // Codex cached items
  codexItems: [],
  // Player review cached last payload & modal state
  reviewLastData: null,
  reviewLastQuery: null,
  openMatchId: null,
  // Local Stat Anvil Lab state
  anvilData: null,
  anvilX: 1,
  anvilGoal: "top3",
  anvilPicks: [],
  anvilRoles: {}, // champion_id -> "anvil" | "escort"
  anvilRecData: null,
  // Per-table client-side sort state
  sorts: {
    champions: { key: "avg_placement", dir: "asc" },
    taxonomy: { key: "polymorphism_entropy", dir: "desc" },
    anvil: { key: "eb_itt_lift_top1", dir: "desc" },
    adv_rec3: { key: "predicted_win_rate", dir: "desc" },
  },
};

function apiUrl(path) {
  const clean = String(path || "").replace(/^\/+/, "");
  const qIdx = clean.indexOf("?");
  const base = qIdx >= 0 ? clean.slice(0, qIdx) : clean;
  const params = new URLSearchParams(qIdx >= 0 ? clean.slice(qIdx + 1) : "");
  if (!params.has("lang")) {
    params.set("lang", getLang());
  }
  return `./api/${base}?${params.toString()}`;
}

async function fetchJson(path) {
  const resp = await fetch(apiUrl(path));
  if (!resp.ok) {
    let msg = `HTTP ${resp.status}`;
    try {
      const err = await resp.json();
      if (err && err.detail) msg = err.detail;
    } catch (_) {}
    throw new Error(msg);
  }
  return resp.json();
}

function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function fmtPct(val) {
  return `${(Number(val || 0) * 100).toFixed(1)}%`;
}

function fmtSignedPct(val, digits = 2) {
  const n = Number(val || 0) * 100;
  return `${n >= 0 ? "+" : ""}${n.toFixed(digits)}%`;
}

function fmtDuration(sec) {
  const s = Number(sec || 0);
  const m = Math.floor(s / 60);
  const r = s % 60;
  return t("unit_duration", { m, s: String(r).padStart(2, "0") });
}

function fmtDate(iso) {
  if (!iso) return "";
  try {
    const d = new Date(iso);
    const locale = getLang() === "zh" ? "zh-CN" : getLang() === "ko" ? "ko-KR" : "en-US";
    return d.toLocaleDateString(locale, { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" });
  } catch (_) {
    return iso.slice(0, 10);
  }
}

function placementClass(place, cutoff = 3) {
  if (place === 1) return "top1";
  if (place >= 1 && place <= cutoff) return "top4";
  return "bot4";
}

function placementLabel(place, cutoff = 3) {
  if (place === 1) return t("place_first");
  if (place > 0 && place <= cutoff) return t("place_top_half", { place, cutoff });
  return place > 0 ? t("place_other", { place }) : "—";
}

function resolveChampObj(obj) {
  if (!obj) return obj;
  if (obj.name_en && obj.name_ko) return obj;
  const cached = obj.champion_id != null ? state.advById[obj.champion_id] : null;
  if (!cached) return obj;
  return {
    ...cached,
    ...obj,
    name_en: obj.name_en || cached.name_en,
    name_zh: obj.name_zh || cached.name_zh,
    name_ko: obj.name_ko || cached.name_ko,
  };
}

function gradeBadge(grade) {
  const g = String(grade || "B").toUpperCase();
  return `<span class="grade-badge grade-${g.toLowerCase()}">${esc(g)}</span>`;
}

function anvilTierBadge(rawTier) {
  const s = String(rawTier || "");
  const cls = s.startsWith("S") ? "tier-s" : s.startsWith("A") ? "tier-a" : s.startsWith("B") ? "tier-b" : "tier-c";
  return `<span class="anvil-tier-pill ${cls}">${esc(anvilTierLabel(s))}</span>`;
}

function shiftBadgeHtml(shift) {
  if (shift === null || shift === undefined) return `<span class="shift-badge flat">—</span>`;
  const n = Number(shift);
  if (n > 0) return `<span class="shift-badge up">▲ +${n}</span>`;
  if (n < 0) return `<span class="shift-badge down">▼ ${n}</span>`;
  return `<span class="shift-badge flat">0</span>`;
}

/* --- Generic Clickable Column Sorting --- */

const ASC_DEFAULT_KEYS = new Set([
  "name",
  "official_subclass",
  "top1_archetype",
  "anvil_tier",
  "avg_placement",
  "predicted_placement",
  "predicted_place",
  "eb_anvil_place",
  "eb_std_place",
]);

function sortRows(rows, key, dir) {
  const mult = dir === "asc" ? 1 : -1;
  return [...rows].sort((a, b) => {
    let va;
    let vb;
    if (key === "name") {
      va = champName(a).toLowerCase();
      vb = champName(b).toLowerCase();
    } else if (key === "official_subclass") {
      va = subclassLabel(a.official_subclass || a.official_class).toLowerCase();
      vb = subclassLabel(b.official_subclass || b.official_class).toLowerCase();
    } else if (key === "top1_archetype") {
      va = archLabel(a.top1_archetype).toLowerCase();
      vb = archLabel(b.top1_archetype).toLowerCase();
    } else if (key === "anvil_tier") {
      const tierOrd = (v) => {
        const s = String(v || "");
        return s.startsWith("S") ? 1 : s.startsWith("A") ? 2 : s.startsWith("B") ? 3 : s.startsWith("C") ? 4 : 5;
      };
      va = tierOrd(a.anvil_tier);
      vb = tierOrd(b.anvil_tier);
    } else if (key === "kda_val") {
      va = (Number(a.avg_kills || 0) + Number(a.avg_assists || 0)) / Math.max(0.5, Number(a.avg_deaths || 1));
      vb = (Number(b.avg_kills || 0) + Number(b.avg_assists || 0)) / Math.max(0.5, Number(b.avg_deaths || 1));
    } else if (key === "grade") {
      const ord = { S: 5, A: 4, B: 3, C: 2, D: 1 };
      va = ord[String(a.grade || "C")] || 0;
      vb = ord[String(b.grade || "C")] || 0;
    } else {
      va = a[key];
      vb = b[key];
    }

    if (va == null && vb == null) return 0;
    if (va == null) return 1;
    if (vb == null) return -1;

    if (typeof va === "string" || typeof vb === "string") {
      return String(va).localeCompare(String(vb)) * mult;
    }
    return (Number(va) - Number(vb)) * mult;
  });
}

function updateSortHeaders(tableKey) {
  const cfg = state.sorts[tableKey];
  if (!cfg) return;
  document.querySelectorAll(`th.sortable[data-table="${tableKey}"]`).forEach((th) => {
    const ind = th.querySelector(".sort-ind");
    if (th.dataset.key === cfg.key) {
      th.classList.add("active-sort");
      if (ind) ind.textContent = cfg.dir === "asc" ? "▲" : "▼";
    } else {
      th.classList.remove("active-sort");
      if (ind) ind.textContent = "";
    }
  });
}

function handleTableHeaderSort(tableKey, colKey) {
  const cur = state.sorts[tableKey] || { key: colKey, dir: "desc" };
  if (cur.key === colKey) {
    cur.dir = cur.dir === "asc" ? "desc" : "asc";
  } else {
    cur.key = colKey;
    cur.dir = ASC_DEFAULT_KEYS.has(colKey) ? "asc" : "desc";
  }
  state.sorts[tableKey] = cur;
  updateSortHeaders(tableKey);

  if (tableKey === "champions") renderChampionsTable();
  else if (tableKey === "taxonomy") renderTaxonomyTable();
  else if (tableKey === "anvil") renderAnvilLeaderboard();
  else if (tableKey === "adv_rec3" && state.advLastData) {
    renderTwoPickResult(state.advLastData, document.getElementById("advisor-result"));
  }
}

/* --- Initialization & Routing --- */

async function init() {
  TooltipManager.init();
  applyStaticI18n();
  updateLocalizedMechPills();
  updateLocalizedAnvilControls();
  bindEvents();

  try {
    const ov = await fetchJson("overview");
    state.overview = ov;
    state.localAnvilEnabled = Boolean(ov.local_anvil_enabled);
    renderOverview(ov);
    if (state.localAnvilEnabled) {
      document.getElementById("tab-btn-anvil")?.classList.remove("hidden");
    }
  } catch (err) {
    console.error("Failed loading overview:", err);
  }

  await initAdvisor();
  handleHashRoute();
}

function handleHashRoute() {
  const hash = window.location.hash || "";
  const m = hash.match(/^#champion\/(\d+)$/);
  if (m) {
    openChampionDetail(Number(m[1]), false);
  } else if (state.detailChampionId !== null) {
    closeChampionDetail(false);
  }
}

function navigateToChampion(cid) {
  if (!cid) return;
  const targetHash = `#champion/${cid}`;
  if (window.location.hash !== targetHash) {
    window.location.hash = targetHash;
  } else {
    openChampionDetail(Number(cid), false);
  }
}

function closeChampionDetail(updateHash = true) {
  state.detailChampionId = null;
  document.getElementById("champion-detail-view").classList.add("hidden");
  document.getElementById("main-tabs-container").classList.remove("hidden");
  document.title = t("page_title");
  if (updateHash && window.location.hash.startsWith("#champion/")) {
    history.replaceState(null, "", window.location.pathname + window.location.search);
  }
}

function setLanguage(lang) {
  if (!["en", "zh", "ko"].includes(lang)) return;
  I18N.lang = lang;
  try {
    localStorage.setItem("arena_lang", lang);
  } catch (_) {}
  TooltipManager.hide();
  applyStaticI18n();
  updateLocalizedMechPills();
  updateLocalizedAnvilControls();

  // Refresh overview dropdowns immediately, then re-fetch localized labels from backend
  if (state.overview) {
    renderOverview(state.overview, true);
    refreshOverviewForLang();
  }

  // Re-render & re-fetch dynamic components in the new language
  if (state.advisorLoaded) {
    refreshAdvisorStaticLabels();
    renderAdvisorDock();
    renderAdvisorPickerGrid();
    if (state.advMeta && !state.advMeta.available) {
      document.getElementById("advisor-result").innerHTML =
        `<div class="notice-box">${esc(t("adv_unavailable"))}</div>`;
    } else if (state.advPicks.length) {
      if (state.advLastData) renderAdvisorResponse(state.advLastData);
      runAdvisorQuery();
    } else {
      document.getElementById("advisor-result").innerHTML =
        `<div class="panel-card"><p class="muted">${esc(t("adv_need_one"))}</p></div>`;
    }
  }
  if (state.taxonomyLoaded) {
    if (state.taxRawData) {
      renderTaxonomyOverview(state.taxRawData);
      renderTaxonomyTable();
    }
    loadTaxonomy(true);
  }
  if (state.metaLoaded) {
    renderChampionsTable();
    loadDuos();
    loadComps();
  }
  if (state.codexLoaded) {
    renderCodexGrid();
  }
  if (state.reviewLastData) {
    renderPlayerResult(state.reviewLastData);
  }
  if (state.reviewLastQuery) {
    const q = state.reviewLastQuery;
    runPlayerSearch(q.riotId, q.platform, q.mode, true);
  }
  if (state.openMatchId && !document.getElementById("match-modal")?.classList.contains("hidden")) {
    openMatchModal(state.openMatchId);
  }
  if (state.anvilLoaded) {
    if (state.anvilData) {
      renderAnvilRegimeCards(state.anvilData);
      renderAnvilDock();
      renderAnvilPickerGrid();
      renderAnvilLeaderboard();
      if (state.anvilRecData) renderAnvilRecResult(state.anvilRecData);
    }
    if (state.anvilPicks.length >= 2) {
      runAnvilQuery();
    }
  }
  if (state.detailChampionId !== null) {
    openChampionDetail(state.detailChampionId, false);
  }
}

async function refreshOverviewForLang() {
  const reqLang = getLang();
  try {
    const ov = await fetchJson("overview");
    if (getLang() !== reqLang) return;
    state.overview = ov;
    renderOverview(ov, true);
  } catch (_) {}
}

function updateLocalizedMechPills() {
  document.querySelectorAll("#tax-mech-filters .filter-pill").forEach((btn) => {
    const m = btn.dataset.mech;
    btn.textContent = m ? mechLabel(m) : t("codex_all");
  });
}

function updateLocalizedAnvilControls() {
  document.querySelectorAll("#anvil-x-pills .filter-pill").forEach((btn) => {
    const x = btn.dataset.x;
    if (x) btn.textContent = t("anvil_pill_x", { x });
  });
}

function renderOverview(ov, preserveSelection = false) {
  const tData = ov.totals || {};
  document.getElementById("kpi-matches").textContent = Number(tData.valid_matches ?? tData.total_matches ?? 0).toLocaleString();
  document.getElementById("kpi-players").textContent = Number(tData.unique_players ?? 0).toLocaleString();
  document.getElementById("kpi-champions").textContent = tData.champions_cataloged ?? 0;
  document.getElementById("kpi-codex").textContent = `${tData.augments_cataloged ?? 0} / ${tData.arena_items_cataloged ?? 0}`;

  if (!preserveSelection) {
    const minGamesInput = document.getElementById("meta-min-games");
    if (minGamesInput && (tData.valid_matches || 0) >= 1000) {
      minGamesInput.value = "30";
    }
  }

  const queueSel = document.getElementById("meta-queue-select");
  const prevQueue = preserveSelection ? queueSel.value : null;
  const queues = ov.available_queues || [];
  const queueOptions = queues.map(
    (q) => `<option value="${q.queue_id}">${esc(queueLabel(q))} (${Number(q.total_matches).toLocaleString()})</option>`
  );
  queueOptions.push(`<option value="">${esc(t("meta_all_queues"))}</option>`);
  queueSel.innerHTML = queueOptions.join("");
  if (preserveSelection && prevQueue !== null) {
    queueSel.value = prevQueue;
  }

  const metaSel = document.getElementById("meta-patch-select");
  const prevMetaPatch = preserveSelection ? metaSel.value : null;
  const matchPatches = ov.match_patches || [];
  metaSel.innerHTML = matchPatches.length
    ? matchPatches.map((p) => `<option value="${esc(p)}">${esc(t("patch_label", { patch: p }))}</option>`).join("")
    : `<option value="">—</option>`;
  if (preserveSelection && prevMetaPatch) {
    metaSel.value = prevMetaPatch;
  }

  const codexSel = document.getElementById("codex-patch-select");
  const prevCodexPatch = preserveSelection ? codexSel.value : null;
  const staticPatches = ov.static_patches || [];
  codexSel.innerHTML = staticPatches.length
    ? staticPatches.map((p) => `<option value="${esc(p)}">${esc(t("patch_label", { patch: p }))}</option>`).join("")
    : `<option value="">—</option>`;
  if (preserveSelection && prevCodexPatch) {
    codexSel.value = prevCodexPatch;
  }

  const listEl = document.getElementById("sample-players-list");
  const samples = ov.sample_players || [];
  if (samples.length) {
    listEl.innerHTML = samples
      .map(
        (s) => `
      <button type="button" class="chip" data-rid="${esc(s.riot_id)}" data-plat="${esc(s.platform)}">
        ${esc(s.riot_id)} <span class="muted">(${esc(String(s.platform).toUpperCase())} · ${esc(t("unit_games_short", { n: s.games }))})</span>
      </button>
    `
      )
      .join("");
    listEl.querySelectorAll(".chip").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.getElementById("riot-id-input").value = btn.dataset.rid;
        document.getElementById("platform-select").value = btn.dataset.plat;
        runPlayerSearch(btn.dataset.rid, btn.dataset.plat, "local");
      });
    });
  } else {
    document.getElementById("sample-players-wrap").classList.add("hidden");
  }
}

/* --- Events --- */

function bindEvents() {
  window.addEventListener("hashchange", handleHashRoute);

  // Language switcher
  document.querySelectorAll("#lang-switcher .lang-btn").forEach((btn) => {
    btn.addEventListener("click", () => setLanguage(btn.dataset.lang));
  });

  // Brand home
  document.getElementById("brand-home").addEventListener("click", () => {
    closeChampionDetail(true);
    switchTab("advisor");
  });

  // Main navigation tabs
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      closeChampionDetail(true);
      switchTab(btn.dataset.tab);
    });
  });

  // Global delegated click for champion detail links & sortable table headers
  document.addEventListener("click", (e) => {
    const sortTh = e.target.closest?.("th.sortable[data-table][data-key]");
    if (sortTh) {
      handleTableHeaderSort(sortTh.dataset.table, sortTh.dataset.key);
      return;
    }
    const champLink = e.target.closest?.("[data-champ-detail]");
    if (champLink) {
      e.preventDefault();
      e.stopPropagation();
      navigateToChampion(Number(champLink.dataset.champDetail));
    }
  });

  // Advisor controls
  document.getElementById("adv-picker-search").addEventListener("input", () => renderAdvisorPickerGrid());
  document.getElementById("adv-role-filter").addEventListener("change", () => runAdvisorQuery());
  document.getElementById("adv-sort-select").addEventListener("change", () => runAdvisorQuery());
  document.getElementById("adv-clear-btn").addEventListener("click", () => {
    state.advPicks = [];
    state.advBans = [];
    state.advLastData = null;
    renderAdvisorDock();
    renderAdvisorPickerGrid();
    document.getElementById("advisor-result").innerHTML =
      `<div class="panel-card"><p class="muted">${esc(t("adv_cleared"))}</p></div>`;
  });
  document.getElementById("adv-ban-mode-btn").addEventListener("click", (e) => {
    state.advBanMode = !state.advBanMode;
    e.currentTarget.classList.toggle("active", state.advBanMode);
    e.currentTarget.textContent = state.advBanMode ? t("adv_ban_mode_on") : t("adv_ban_mode_off");
  });
  document.querySelectorAll("#adv-presets .chip").forEach((btn) => {
    btn.addEventListener("click", () => {
      const ids = btn.dataset.preset.split(",").map((x) => Number(x)).filter((x) => state.advById[x]);
      if (ids.length) {
        state.advPicks = ids;
        renderAdvisorDock();
        renderAdvisorPickerGrid();
        runAdvisorQuery();
      }
    });
  });

  // Taxonomy controls
  document.getElementById("tax-arch-select").addEventListener("change", () => loadTaxonomy(false));
  document.getElementById("tax-search").addEventListener("input", () => loadTaxonomy(false));
  document.querySelectorAll("#tax-mech-filters .filter-pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#tax-mech-filters .filter-pill").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.taxMechFilter = btn.dataset.mech;
      loadTaxonomy(false);
    });
  });

  // Player review
  document.getElementById("player-search-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const rid = document.getElementById("riot-id-input").value.trim();
    const plat = document.getElementById("platform-select").value;
    if (rid) runPlayerSearch(rid, plat, "auto");
  });

  // Meta tables
  ["meta-queue-select", "meta-patch-select", "meta-min-games", "meta-search"].forEach((id) => {
    document.getElementById(id).addEventListener("input", () => loadChampions());
  });
  ["meta-queue-select", "meta-patch-select"].forEach((id) => {
    document.getElementById(id).addEventListener("change", () => {
      loadChampions();
      loadDuos();
      loadComps();
    });
  });
  document.getElementById("duo-search").addEventListener("input", () => loadDuos());
  document.getElementById("comp-search").addEventListener("input", () => loadComps());

  // Codex controls
  document.querySelectorAll(".subtab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".subtab-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.codexMode = btn.dataset.codex;
      document
        .getElementById("codex-augment-filters")
        .classList.toggle("hidden", state.codexMode !== "augments");
      document
        .getElementById("codex-item-filters")
        .classList.toggle("hidden", state.codexMode !== "items");
      loadCodex();
    });
  });
  document.getElementById("codex-patch-select").addEventListener("change", () => loadCodex());
  document.getElementById("codex-aug-search").addEventListener("input", () => loadCodex());
  document.getElementById("codex-item-search").addEventListener("input", () => loadCodex());

  document.querySelectorAll("#codex-augment-filters .filter-pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#codex-augment-filters .filter-pill").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.codexRarity = btn.dataset.rarity;
      loadCodex();
    });
  });
  document.querySelectorAll("#codex-item-filters .filter-pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#codex-item-filters .filter-pill").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.codexItemCat = btn.dataset.cat;
      loadCodex();
    });
  });

  // Stat Anvil Lab controls
  document.querySelectorAll("#anvil-x-pills .filter-pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#anvil-x-pills .filter-pill").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.anvilX = Number(btn.dataset.x);
      normalizeAnvilRoles();
      renderAnvilRegimeCards(state.anvilData);
      renderAnvilDock();
      runAnvilQuery();
    });
  });
  document.getElementById("anvil-goal-select").addEventListener("change", (e) => {
    state.anvilGoal = e.target.value;
    runAnvilQuery();
  });
  document.getElementById("anvil-clear-btn").addEventListener("click", () => {
    state.anvilPicks = [];
    state.anvilRoles = {};
    state.anvilRecData = null;
    renderAnvilDock();
    renderAnvilPickerGrid();
    document.getElementById("anvil-rec-result").innerHTML = "";
  });
  document.getElementById("anvil-picker-search").addEventListener("input", () => renderAnvilPickerGrid());
  ["anvil-tier-filter", "anvil-min-games", "anvil-table-search"].forEach((id) => {
    document.getElementById(id).addEventListener("input", () => renderAnvilLeaderboard());
  });

  // Match modal close
  document.getElementById("modal-close").addEventListener("click", closeModal);
  document.getElementById("match-modal").addEventListener("click", (e) => {
    if (e.target.id === "match-modal") closeModal();
  });
}

function switchTab(tab) {
  state.activeTab = tab;
  document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
  document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${tab}`));

  if (tab === "advisor" && !state.advisorLoaded) initAdvisor();
  if (tab === "taxonomy" && !state.taxonomyLoaded) {
    state.taxonomyLoaded = true;
    loadTaxonomy(true);
  }
  if (tab === "meta" && !state.metaLoaded) {
    state.metaLoaded = true;
    loadChampions();
    loadDuos();
    loadComps();
  }
  if (tab === "codex" && !state.codexLoaded) {
    state.codexLoaded = true;
    loadCodex();
  }
  if (tab === "anvil" && state.localAnvilEnabled && !state.anvilLoaded) {
    state.anvilLoaded = true;
    initAnvilLab();
  }
}

/* --- TAB 1: Interactive 3-Man Squad Advisor --- */

async function initAdvisor() {
  if (state.advisorLoaded) return;
  state.advisorLoaded = true;
  try {
    const data = await fetchJson("advisor/champions");
    state.advMeta = data;
    if (!data.available) {
      document.getElementById("advisor-result").innerHTML =
        `<div class="notice-box">${esc(t("adv_unavailable"))}</div>`;
      return;
    }
    state.advCatalog = data.champions || [];
    state.advById = {};
    for (const c of state.advCatalog) {
      state.advById[c.champion_id] = c;
    }
    state.advArchetypes = data.archetypes || [];
    refreshAdvisorStaticLabels();

    if (state.advById[875] && state.advById[222]) {
      state.advPicks = [875, 222];
    } else if (state.advCatalog.length >= 2) {
      state.advPicks = [state.advCatalog[0].champion_id, state.advCatalog[1].champion_id];
    }
    renderAdvisorDock();
    renderAdvisorPickerGrid();
    if (state.advPicks.length) runAdvisorQuery();
  } catch (err) {
    document.getElementById("advisor-result").innerHTML =
      `<div class="notice-box">${esc(err.message)}</div>`;
  }
}

function refreshAdvisorStaticLabels() {
  const data = state.advMeta;
  const sub = document.getElementById("advisor-subtitle");
  if (sub && data) {
    sub.textContent = t("adv_subtitle_fmt", {
      patch: data.patch,
      matches: Number(data.n_matches).toLocaleString(),
      squads: Number(data.n_squads).toLocaleString(),
    });
  }
  const banBtn = document.getElementById("adv-ban-mode-btn");
  if (banBtn) banBtn.textContent = state.advBanMode ? t("adv_ban_mode_on") : t("adv_ban_mode_off");

  const roleSel = document.getElementById("adv-role-filter");
  const curRole = roleSel.value;
  roleSel.innerHTML =
    `<option value="">${esc(t("adv_role_all"))}</option>` +
    state.advArchetypes
      .map((a) => `<option value="${esc(a.archetype_name)}">${esc(archLabel(a.archetype_name))}</option>`)
      .join("");
  roleSel.value = curRole;

  const pillsWrap = document.getElementById("adv-picker-arch-pills");
  pillsWrap.innerHTML =
    `<button type="button" class="filter-pill ${state.advPickerArch === "" ? "active" : ""}" data-arch="">${esc(t("codex_all"))} (${state.advCatalog.length})</button>` +
    state.advArchetypes
      .map(
        (a) =>
          `<button type="button" class="filter-pill ${state.advPickerArch === a.archetype_name ? "active" : ""}" data-arch="${esc(a.archetype_name)}">${esc(archLabel(a.archetype_name))}</button>`
      )
      .join("");
  pillsWrap.querySelectorAll(".filter-pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      pillsWrap.querySelectorAll(".filter-pill").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.advPickerArch = btn.dataset.arch;
      renderAdvisorPickerGrid();
    });
  });
}

function renderAdvisorDock() {
  const slotsEl = document.getElementById("adv-slots");
  let slotsHtml = "";
  for (let i = 0; i < 3; i++) {
    const cid = state.advPicks[i];
    if (cid && state.advById[cid]) {
      const c = state.advById[cid];
      const cname = champName(c);
      slotsHtml += `
        <div class="squad-slot filled" data-slot-idx="${i}" title="${esc(t("adv_slot_remove", { name: cname }))}">
          <img class="champ-icon" src="${esc(c.icon_url)}" alt="${esc(cname)}" />
          <div class="slot-info">
            <div class="slot-name">
              <span class="champ-link" data-champ-detail="${cid}">${esc(cname)}</span>
            </div>
            <div class="slot-role">${esc(archLabel(c.top1_archetype))} · ${esc(t("adv_solo_wr", { wr: fmtPct(c.eb_win_rate) }))}</div>
          </div>
          <span class="slot-remove">×</span>
        </div>
      `;
    } else {
      slotsHtml += `
        <div class="squad-slot empty">
          <div class="slot-plus">+</div>
          <div class="slot-info">
            <div class="slot-name muted">${esc(t("adv_slot_empty", { n: i + 1 }))}</div>
            <div class="slot-role">${esc(t("adv_slot_hint"))}</div>
          </div>
        </div>
      `;
    }
  }
  slotsEl.innerHTML = slotsHtml;
  slotsEl.querySelectorAll(".squad-slot.filled").forEach((el) => {
    el.addEventListener("click", (e) => {
      if (e.target.closest?.("[data-champ-detail]")) return;
      const idx = Number(el.dataset.slotIdx);
      state.advPicks.splice(idx, 1);
      renderAdvisorDock();
      renderAdvisorPickerGrid();
      if (state.advPicks.length) runAdvisorQuery();
      else {
        state.advLastData = null;
        document.getElementById("advisor-result").innerHTML =
          `<div class="panel-card"><p class="muted">${esc(t("adv_need_one"))}</p></div>`;
      }
    });
  });

  const bansEl = document.getElementById("adv-bans-list");
  if (!state.advBans.length) {
    bansEl.innerHTML = `<span class="muted" style="font-size:12px;">${esc(t("adv_bans_empty"))}</span>`;
  } else {
    bansEl.innerHTML = state.advBans
      .map((cid) => {
        const c = state.advById[cid];
        return `<button type="button" class="chip ban-chip" data-ban-id="${cid}">✕ ${esc(c ? champName(c) : cid)}</button>`;
      })
      .join("");
    bansEl.querySelectorAll(".ban-chip").forEach((btn) => {
      btn.addEventListener("click", () => {
        const bid = Number(btn.dataset.banId);
        state.advBans = state.advBans.filter((x) => x !== bid);
        renderAdvisorDock();
        renderAdvisorPickerGrid();
        if (state.advPicks.length) runAdvisorQuery();
      });
    });
  }
}

function renderAdvisorPickerGrid() {
  const grid = document.getElementById("adv-picker-grid");
  const q = document.getElementById("adv-picker-search").value.trim().toLowerCase();
  const arch = state.advPickerArch;
  const pickSet = new Set(state.advPicks);
  const banSet = new Set(state.advBans);

  const filtered = state.advCatalog.filter((c) => {
    if (arch && c.top1_archetype !== arch) return false;
    if (q) {
      const hay = `${c.name_en} ${c.title_en} ${c.name_zh} ${c.title_zh} ${c.name_ko} ${c.title_ko} ${c.champion_key} ${archLabel(c.top1_archetype)} ${c.top1_archetype} ${subclassLabel(c.official_subclass)} ${c.official_subclass}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  grid.innerHTML = filtered
    .map((c) => {
      const cname = champName(c);
      const cls = pickSet.has(c.champion_id) ? "picked" : banSet.has(c.champion_id) ? "banned" : "";
      return `
        <button type="button" class="picker-item ${cls}" data-cid="${c.champion_id}" title="${esc(cname)} · ${esc(archLabel(c.top1_archetype))}">
          <img src="${esc(c.icon_url)}" alt="${esc(cname)}" loading="lazy" />
          <span>${esc(cname)}</span>
        </button>
      `;
    })
    .join("");

  grid.querySelectorAll(".picker-item").forEach((btn) => {
    btn.addEventListener("click", () => {
      const cid = Number(btn.dataset.cid);
      if (state.advBanMode) {
        if (state.advPicks.includes(cid)) return;
        if (state.advBans.includes(cid)) state.advBans = state.advBans.filter((x) => x !== cid);
        else state.advBans.push(cid);
      } else {
        if (state.advPicks.includes(cid)) {
          state.advPicks = state.advPicks.filter((x) => x !== cid);
        } else if (state.advPicks.length < 3) {
          state.advBans = state.advBans.filter((x) => x !== cid);
          state.advPicks.push(cid);
        } else {
          state.advBans = state.advBans.filter((x) => x !== cid);
          state.advPicks[2] = cid;
        }
      }
      renderAdvisorDock();
      renderAdvisorPickerGrid();
      if (state.advPicks.length) runAdvisorQuery();
      else {
        state.advLastData = null;
        document.getElementById("advisor-result").innerHTML =
          `<div class="panel-card"><p class="muted">${esc(t("adv_need_one"))}</p></div>`;
      }
    });
  });
}

async function runAdvisorQuery() {
  if (!state.advPicks.length) return;
  const container = document.getElementById("advisor-result");
  const role = document.getElementById("adv-role-filter").value;
  const sort = document.getElementById("adv-sort-select").value;
  const qs = new URLSearchParams({ picks: state.advPicks.join(","), sort, top: "20" });
  if (state.advBans.length) qs.set("bans", state.advBans.join(","));
  if (role) qs.set("role", role);

  const reqLang = getLang();
  try {
    const data = await fetchJson(`advisor/recommend?${qs.toString()}`);
    if (getLang() !== reqLang) return;
    state.advLastData = data;
    state.sorts.adv_rec3 = {
      key: sort === "synergy" ? "excess_synergy_win" : "predicted_win_rate",
      dir: "desc",
    };
    renderAdvisorResponse(data);
  } catch (err) {
    container.innerHTML = `<div class="notice-box">${esc(err.message)}</div>`;
  }
}

function renderAdvisorResponse(data) {
  const container = document.getElementById("advisor-result");
  if (data.mode === "two_pick") renderTwoPickResult(data, container);
  else if (data.mode === "single") renderSinglePickResult(data, container);
  else if (data.mode === "three_pick") renderThreePickResult(data, container);
}

function renderTwoPickResult(data, container) {
  const diagHtml = (data.core_diagnosis || [])
    .map((d) => `<div class="diag-item"><span>•</span> ${esc(d)}</div>`)
    .join("");

  const sortCfg = state.sorts.adv_rec3 || { key: "predicted_win_rate", dir: "desc" };
  const sortedRecs = sortRows(data.recommendations || [], sortCfg.key, sortCfg.dir);

  const recRows = sortedRecs
    .map((r, idx) => {
      const cname = champName(r);
      const reasonsHtml = (r.reasons || []).map((x) => `<span class="reason-tag">${esc(x)}</span>`).join("");
      const evHtml = (r.pair_evidence || [])
        .slice(0, 1)
        .map(
          (e) =>
            `<span class="reason-tag ev">${esc(e.pair)} (${esc(t("unit_games_short", { n: e.games }))} ${fmtSignedPct(e.eb_delta_win, 1)})</span>`
        )
        .join("");
      return `
        <tr>
          <td class="muted">${idx + 1}</td>
          <td>${gradeBadge(r.grade)}</td>
          <td>
            <div class="entity-cell champ-link" data-champ-detail="${r.champion_id}">
              <img class="champ-icon sm" src="${esc(r.icon_url)}" alt="${esc(cname)}" />
              <div>
                <div class="champ-name-main" style="font-weight:600;color:var(--gold-bright);">${esc(cname)}</div>
                <div class="entity-sub">${esc(archLabel(r.top1_archetype))}</div>
              </div>
            </div>
          </td>
          <td class="num">${fmtPct(r.solo_win_rate)}</td>
          <td class="num good">${fmtPct(r.predicted_win_rate)}</td>
          <td class="num ${r.excess_synergy_win >= 0 ? "good" : "bad"}">${fmtSignedPct(r.excess_synergy_win)}</td>
          <td class="num">#${Number(r.predicted_placement).toFixed(2)}</td>
          <td><div class="tag-wrap">${reasonsHtml}${evHtml}</div></td>
          <td class="num"><button type="button" class="chip add-third-btn" data-cid="${r.champion_id}">${esc(t("btn_add_diag"))}</button></td>
        </tr>
      `;
    })
    .join("");

  const avoidRows = (data.avoid_candidates || [])
    .map((a) => {
      const cname = champName(a);
      return `
      <tr>
        <td>
          <div class="entity-cell champ-link" data-champ-detail="${a.champion_id}">
            <img class="champ-icon sm" src="${esc(a.icon_url)}" alt="" />
            <div>
              <div class="champ-name-main" style="font-weight:600;">${esc(cname)}</div>
              <div class="entity-sub">${esc(archLabel(a.top1_archetype))}</div>
            </div>
          </div>
        </td>
        <td class="num">${fmtPct(a.predicted_win_rate)}</td>
        <td class="num bad">${fmtSignedPct(a.excess_synergy_win)}</td>
        <td class="bad" style="font-size:12px;">${esc((a.warnings || []).join(" · ") || "—")}</td>
      </tr>
    `;
    })
    .join("");

  container.innerHTML = `
    <div class="panel-card">
      <div class="panel-header">
        <div>
          <h2>${esc(t("adv_diag_title"))}</h2>
          <p class="muted">${esc(t("adv_diag_sub"))}</p>
        </div>
      </div>
      <div class="diag-box">${diagHtml}</div>
    </div>

    <div class="panel-card">
      <div class="panel-header">
        <div>
          <h2>${esc(t("adv_rec3_title", { n: sortedRecs.length }))}</h2>
          <p class="muted">${esc(t("adv_rec3_sub"))}</p>
        </div>
      </div>
      <div class="table-wrap">
        <table class="data-table sortable-table">
          <thead>
            <tr>
              <th>${esc(t("col_rank"))}</th>
              <th class="sortable" data-table="adv_rec3" data-key="grade">${esc(t("col_grade"))} <span class="sort-ind"></span></th>
              <th class="sortable" data-table="adv_rec3" data-key="name">${esc(t("col_champion"))} <span class="sort-ind"></span></th>
              <th class="num sortable" data-table="adv_rec3" data-key="solo_win_rate">${esc(t("col_solo_wr"))} <span class="sort-ind"></span></th>
              <th class="num sortable" data-table="adv_rec3" data-key="predicted_win_rate">${esc(t("col_pred_wr"))} <span class="sort-ind"></span></th>
              <th class="num sortable" data-table="adv_rec3" data-key="excess_synergy_win">${esc(t("col_synergy"))} <span class="sort-ind"></span></th>
              <th class="num sortable" data-table="adv_rec3" data-key="predicted_placement">${esc(t("col_pred_place"))} <span class="sort-ind"></span></th>
              <th>${esc(t("col_reasons"))}</th>
              <th class="num">${esc(t("col_action"))}</th>
            </tr>
          </thead>
          <tbody>${recRows}</tbody>
        </table>
      </div>
    </div>

    <div class="panel-card">
      <div class="panel-header">
        <div>
          <h2>${esc(t("adv_avoid_title"))}</h2>
          <p class="muted">${esc(t("adv_avoid_sub"))}</p>
        </div>
      </div>
      <div class="table-wrap">
        <table class="data-table">
          <thead>
            <tr>
              <th>${esc(t("col_champion"))}</th>
              <th class="num">${esc(t("col_pred_wr"))}</th>
              <th class="num">${esc(t("col_synergy"))}</th>
              <th>${esc(t("col_warnings"))}</th>
            </tr>
          </thead>
          <tbody>${avoidRows}</tbody>
        </table>
      </div>
    </div>
  `;

  updateSortHeaders("adv_rec3");
  container.querySelectorAll(".add-third-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const cid = Number(btn.dataset.cid);
      if (state.advPicks.length === 2) {
        state.advPicks.push(cid);
        renderAdvisorDock();
        renderAdvisorPickerGrid();
        runAdvisorQuery();
      }
    });
  });
}

function renderSinglePickResult(data, container) {
  const anchorName = champName(data.anchor);
  const bpHtml = (data.blueprints || [])
    .map((bp) => {
      const memIds = bp.members.map((m) => m.champion_id).join(",");
      const memHtml = bp.members
        .map(
          (m) => `
        <div class="bp-member">
          <img class="champ-icon sm" src="${esc(m.icon_url)}" alt="${esc(champName(m))}" />
          <div>
            <div style="font-weight:600;font-size:13px;">${esc(champName(m))}</div>
            <div class="entity-sub">${esc(archLabel(m.top1_archetype))}</div>
          </div>
        </div>
      `
        )
        .join("");
      const reasons = (bp.summary_reasons || []).map((x) => `<span class="reason-tag">${esc(x)}</span>`).join("");
      return `
        <div class="blueprint-card" data-bp-ids="${memIds}">
          <div class="bp-top">
            ${gradeBadge(bp.grade)}
            <div class="bp-metrics">
              <strong class="good">${fmtPct(bp.predicted_win_rate)}</strong>
              <span class="muted">${esc(t("top3_label"))}</span>
              <span class="${bp.excess_synergy_win >= 0 ? "good" : "bad"}">(${fmtSignedPct(bp.excess_synergy_win)})</span>
              <span class="muted">· #${Number(bp.predicted_placement).toFixed(2)}</span>
            </div>
          </div>
          <div class="bp-members">${memHtml}</div>
          <div class="tag-wrap" style="margin-top:8px;">${reasons}</div>
        </div>
      `;
    })
    .join("");

  const pRows = (data.best_partners || [])
    .map((pr, idx) => {
      const cname = champName(pr);
      return `
      <tr>
        <td class="muted">${idx + 1}</td>
        <td>
          <div class="entity-cell champ-link" data-champ-detail="${pr.champion_id}">
            <img class="champ-icon sm" src="${esc(pr.icon_url)}" alt="" />
            <div>
              <div class="champ-name-main" style="font-weight:600;color:var(--gold-bright);">${esc(cname)}</div>
              <div class="entity-sub">${esc(archLabel(pr.top1_archetype))}</div>
            </div>
          </div>
        </td>
        <td class="num">${fmtPct(pr.solo_win_rate)}</td>
        <td class="num good">${fmtPct(pr.expected_3man_win_rate)}</td>
        <td class="num ${pr.expected_synergy_win >= 0 ? "good" : "bad"}">${fmtSignedPct(pr.expected_synergy_win)}</td>
        <td class="num ${pr.archetype_pair_excess >= 0 ? "good" : "bad"}">${fmtSignedPct(pr.archetype_pair_excess)}</td>
        <td class="num"><button type="button" class="chip add-partner-btn" data-cid="${pr.champion_id}">${esc(t("btn_pick_2nd"))}</button></td>
      </tr>
    `;
    })
    .join("");

  container.innerHTML = `
    <div class="panel-card">
      <div class="panel-header">
        <div>
          <h2>${esc(t("adv_bp_title", { name: anchorName }))}</h2>
          <p class="muted">${esc(t("adv_bp_sub"))}</p>
        </div>
      </div>
      <div class="blueprint-grid">${bpHtml}</div>
    </div>

    <div class="panel-card">
      <div class="panel-header">
        <div>
          <h2>${esc(t("adv_partner_title", { n: (data.best_partners || []).length }))}</h2>
          <p class="muted">${esc(t("adv_partner_sub"))}</p>
        </div>
      </div>
      <div class="table-wrap">
        <table class="data-table">
          <thead>
            <tr>
              <th>${esc(t("col_rank"))}</th>
              <th>${esc(t("col_champion"))}</th>
              <th class="num">${esc(t("col_solo_wr"))}</th>
              <th class="num">${esc(t("col_exp_3man"))}</th>
              <th class="num">${esc(t("col_exp_syn"))}</th>
              <th class="num">${esc(t("col_arch_pair"))}</th>
              <th class="num">${esc(t("col_action"))}</th>
            </tr>
          </thead>
          <tbody>${pRows}</tbody>
        </table>
      </div>
    </div>
  `;

  container.querySelectorAll(".blueprint-card").forEach((card) => {
    card.addEventListener("click", () => {
      state.advPicks = card.dataset.bpIds.split(",").map(Number);
      renderAdvisorDock();
      renderAdvisorPickerGrid();
      runAdvisorQuery();
    });
  });
  container.querySelectorAll(".add-partner-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const cid = Number(btn.dataset.cid);
      if (state.advPicks.length === 1) {
        state.advPicks.push(cid);
        renderAdvisorDock();
        renderAdvisorPickerGrid();
        runAdvisorQuery();
      }
    });
  });
}

function renderThreePickResult(data, container) {
  const ev = data.evaluation;
  const maxAbs = Math.max(0.015, ...ev.axes.map((a) => Math.abs(a.delta_win)));
  const axesHtml = ev.axes
    .map((a) => {
      const pctWidth = Math.min(100, (Math.abs(a.delta_win) / maxAbs) * 100).toFixed(1);
      const isPos = a.delta_win >= 0;
      return `
        <div class="axis-row">
          <div class="axis-label">${esc(axisLabel(a.axis, a.axis_label || a.label))}</div>
          <div class="axis-bar-track">
            <div class="axis-half left">${!isPos ? `<div class="axis-fill neg" style="width:${pctWidth}%"></div>` : ""}</div>
            <div class="axis-zero"></div>
            <div class="axis-half right">${isPos ? `<div class="axis-fill pos" style="width:${pctWidth}%"></div>` : ""}</div>
          </div>
          <div class="axis-val ${isPos ? "good" : "bad"}">${fmtSignedPct(a.delta_win)}</div>
        </div>
      `;
    })
    .join("");

  const strHtml = (ev.strengths || []).map((s) => `<span class="reason-tag">${esc(s)}</span>`).join("");
  const warnHtml = (ev.warnings || []).map((w) => `<span class="reason-tag warn-tag">⚠ ${esc(w)}</span>`).join("");

  const swapsHtml = (data.swaps || []).length
    ? `
      <div class="panel-card">
        <div class="panel-header">
          <div>
            <h2>${esc(t("adv_eval_swaps_title"))}</h2>
            <p class="muted">${esc(t("adv_eval_swaps_sub"))}</p>
          </div>
        </div>
        <div class="table-wrap">
          <table class="data-table">
            <thead>
              <tr>
                <th>${esc(t("col_swap_out"))}</th>
                <th>${esc(t("col_swap_in"))}</th>
                <th class="num">${esc(t("col_new_wr"))}</th>
                <th class="num">${esc(t("col_delta_wr"))}</th>
                <th>${esc(t("col_reasons"))}</th>
                <th class="num">${esc(t("col_action"))}</th>
              </tr>
            </thead>
            <tbody>
              ${data.swaps
                .map(
                  (sw) => `
                <tr>
                  <td>
                    <div class="entity-cell champ-link" data-champ-detail="${sw.replace_out.champion_id}">
                      <img class="champ-icon sm" src="${esc(sw.replace_out.icon_url)}" alt="" />
                      <span>${esc(champName(sw.replace_out))}</span>
                    </div>
                  </td>
                  <td>
                    <div class="entity-cell champ-link" data-champ-detail="${sw.replace_in.champion_id}">
                      <img class="champ-icon sm" src="${esc(sw.replace_in.icon_url)}" alt="" />
                      <div>
                        <div class="champ-name-main" style="font-weight:600;color:var(--gold-bright);">${esc(champName(sw.replace_in))}</div>
                        <div class="entity-sub">${esc(archLabel(sw.replace_in.top1_archetype))}</div>
                      </div>
                    </div>
                  </td>
                  <td class="num good">${fmtPct(sw.new_predicted_win_rate)}</td>
                  <td class="num good">${fmtSignedPct(sw.delta_win_rate)}</td>
                  <td><div class="tag-wrap">${(sw.reasons || []).map((x) => `<span class="reason-tag">${esc(x)}</span>`).join("")}</div></td>
                  <td class="num"><button type="button" class="chip apply-swap-btn" data-out="${sw.replace_out.champion_id}" data-in="${sw.replace_in.champion_id}">${esc(t("btn_apply_swap"))}</button></td>
                </tr>
              `
                )
                .join("")}
            </tbody>
          </table>
        </div>
      </div>
    `
    : "";

  const pairEvHtml = (ev.pair_evidence || []).length
    ? `
      <div class="panel-card">
        <div class="panel-header"><h2>${esc(t("adv_eval_pairs_title"))}</h2></div>
        <div class="table-wrap">
          <table class="data-table">
            <thead>
              <tr>
                <th>${esc(t("col_pair"))}</th>
                <th class="num">${esc(t("col_games"))}</th>
                <th class="num">${esc(t("col_actual_wr"))}</th>
                <th class="num">${esc(t("col_m0_wr"))}</th>
                <th class="num">${esc(t("col_eb_delta"))}</th>
              </tr>
            </thead>
            <tbody>
              ${ev.pair_evidence
                .map(
                  (p) => `
                <tr>
                  <td style="font-weight:600;color:var(--gold-bright);">${esc(p.pair)}</td>
                  <td class="num">${p.games}</td>
                  <td class="num">${fmtPct(p.raw_win_rate)}</td>
                  <td class="num muted">${fmtPct(p.expected_win_rate)}</td>
                  <td class="num ${p.eb_delta_win >= 0 ? "good" : "bad"}">${fmtSignedPct(p.eb_delta_win)}</td>
                </tr>
              `
                )
                .join("")}
            </tbody>
          </table>
        </div>
      </div>
    `
    : "";

  container.innerHTML = `
    <div class="panel-card eval-hero">
      <div class="eval-hero-top">
        <div style="display:flex;align-items:center;gap:14px;">
          ${gradeBadge(ev.grade)}
          <div>
            <h2 style="margin:0;color:var(--gold-bright);">${data.picked.map((p) => `<span class="champ-link" data-champ-detail="${p.champion_id}">${esc(champName(p))}</span>`).join(" + ")}</h2>
            <p class="muted" style="margin-top:3px;">${data.picked.map((p) => esc(archLabel(p.top1_archetype))).join(" / ")}</p>
          </div>
        </div>
        <div class="summary-stats">
          <div class="summary-stat"><strong class="good">${fmtPct(ev.predicted_win_rate)}</strong><span>${esc(t("col_pred_wr"))}</span></div>
          <div class="summary-stat"><strong>${fmtPct(ev.m0_expected_win_rate)}</strong><span>${esc(t("col_m0_wr"))}</span></div>
          <div class="summary-stat"><strong class="${ev.excess_synergy_win >= 0 ? "good" : "bad"}">${fmtSignedPct(ev.excess_synergy_win)}</strong><span>${esc(t("col_synergy"))}</span></div>
          <div class="summary-stat"><strong>#${Number(ev.predicted_placement).toFixed(2)}</strong><span>${esc(t("col_pred_place"))}</span></div>
        </div>
      </div>
      <div class="tag-wrap" style="margin-top:12px;">${strHtml}${warnHtml}</div>
    </div>

    <div class="panel-card">
      <div class="panel-header">
        <div>
          <h2>${esc(t("adv_eval_axes_title"))}</h2>
          <p class="muted">${esc(t("adv_eval_axes_sub"))}</p>
        </div>
      </div>
      <div class="axis-chart">${axesHtml}</div>
    </div>

    ${pairEvHtml}
    ${swapsHtml}
  `;

  container.querySelectorAll(".apply-swap-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const outId = Number(btn.dataset.out);
      const inId = Number(btn.dataset.in);
      state.advPicks = state.advPicks.map((id) => (id === outId ? inId : id));
      renderAdvisorDock();
      renderAdvisorPickerGrid();
      runAdvisorQuery();
    });
  });
}

/* --- TAB 2: 173-Champion Taxonomy & Mechanism Atlas --- */

async function loadTaxonomy(initial = false) {
  const arch = document.getElementById("tax-arch-select").value;
  const search = document.getElementById("tax-search").value.trim();
  const qs = new URLSearchParams();
  if (arch) qs.set("archetype", arch);
  if (state.taxMechFilter) qs.set("mechanic", state.taxMechFilter);
  if (search) qs.set("search", search);

  const reqLang = getLang();
  try {
    const data = await fetchJson(`taxonomy?${qs.toString()}`);
    if (getLang() !== reqLang) return;
    if (!data.available) {
      document.getElementById("tax-tbody").innerHTML = `<tr><td colspan="8" class="muted">—</td></tr>`;
      return;
    }
    state.taxRawData = data;
    if (initial) renderTaxonomyOverview(data);
    renderTaxonomyTable();
  } catch (err) {
    document.getElementById("tax-tbody").innerHTML = `<tr><td colspan="8" class="bad">${esc(err.message)}</td></tr>`;
  }
}

function renderTaxonomyOverview(data) {
  const grid = document.getElementById("tax-archetypes-grid");
  const sel = document.getElementById("tax-arch-select");
  const prevSel = sel.value;
  sel.innerHTML =
    `<option value="">${esc(t("tax_all_arch"))}</option>` +
    (data.archetypes || [])
      .map((a) => `<option value="${esc(a.archetype_name)}">${esc(archLabel(a.archetype_name))}</option>`)
      .join("");
  sel.value = prevSel;

  grid.innerHTML = (data.archetypes || [])
    .map(
      (a) => `
    <div class="arch-card ${prevSel === a.archetype_name ? "active" : ""}" data-arch="${esc(a.archetype_name)}">
      <div class="arch-card-top">
        <strong>${esc(archLabel(a.archetype_name))}</strong>
        <span class="arch-share">${fmtPct(a.soft_weight_share)}</span>
      </div>
      <div class="arch-card-stats">
        <span>${esc(t("top3_label"))} <strong>${fmtPct(a.win_rate)}</strong></span>
        <span>${esc(t("col_avg_place"))} <strong>#${Number(a.avg_placement).toFixed(2)}</strong></span>
      </div>
      <div class="arch-card-meta">${esc(a.top_features)}</div>
      <div class="arch-card-reps">${esc(t("tax_reps", { reps: a.representative_champions }))}</div>
    </div>
  `
    )
    .join("");

  grid.querySelectorAll(".arch-card").forEach((card) => {
    card.addEventListener("click", () => {
      const val = card.dataset.arch;
      sel.value = sel.value === val ? "" : val;
      grid.querySelectorAll(".arch-card").forEach((c) => c.classList.toggle("active", c.dataset.arch === sel.value));
      loadTaxonomy(false);
    });
  });

  const pairEl = document.getElementById("tax-pair-matrix");
  const renderPairList = (list, isGood) =>
    (list || [])
      .map(
        (p) => `
      <div class="mini-row">
        <span>${esc(archLabel(p.archetype_1_name))} + ${esc(archLabel(p.archetype_2_name))}</span>
        <strong class="${isGood ? "good" : "bad"}">${fmtSignedPct(p.eb_excess_win)} <span class="muted" style="font-weight:400;">(Z=${Number(p.z_score_excess_win).toFixed(1)})</span></strong>
      </div>
    `
      )
      .join("");
  pairEl.innerHTML = `
    <div class="mini-section-title good">${esc(t("tax_pos_pairs"))}</div>
    ${renderPairList(data.top_archetype_pairs, true)}
    <div class="mini-section-title bad" style="margin-top:12px;">${esc(t("tax_neg_pairs"))}</div>
    ${renderPairList(data.worst_archetype_pairs, false)}
  `;

  const tripEl = document.getElementById("tax-triplets-box");
  const renderTripList = (list, isGood) =>
    (list || [])
      .map(
        (tr) => `
      <div class="mini-row">
        <div>
          <div>${esc(archLabel(tr.triplet_label))}</div>
          <div class="entity-sub">${esc(t("unit_squads", { n: Number(tr.squads).toLocaleString() }))} · ${esc(tr.example_comps)}</div>
        </div>
        <strong class="${isGood ? "good" : "bad"}">${fmtSignedPct(tr.eb_excess_win)}</strong>
      </div>
    `
      )
      .join("");
  tripEl.innerHTML = `
    <div class="mini-section-title good">${esc(t("tax_pos_triplets"))}</div>
    ${renderTripList(data.top_triplets, true)}
    <div class="mini-section-title bad" style="margin-top:12px;">${esc(t("tax_neg_triplets"))}</div>
    ${renderTripList(data.worst_triplets, false)}
  `;
}

function renderTaxonomyTable() {
  const data = state.taxRawData;
  if (!data) return;
  const sortCfg = state.sorts.taxonomy;
  const champs = sortRows(data.champions || [], sortCfg.key, sortCfg.dir);
  updateSortHeaders("taxonomy");
  document.getElementById("tax-count").textContent = t("tax_count_fmt", { patch: data.patch, n: champs.length });
  const tbody = document.getElementById("tax-tbody");
  if (!champs.length) {
    tbody.innerHTML = `<tr><td colspan="8" class="muted">—</td></tr>`;
    return;
  }

  tbody.innerHTML = champs
    .map((c) => {
      const cname = champName(c);
      const keys = c.mechanic_badge_keys || [];
      const badges = keys.length
        ? keys.map((k) => `<span class="mech-badge">${esc(mechLabel(k))}</span>`).join("")
        : (c.mechanic_badges || []).map((b) => `<span class="mech-badge">${esc(mechLabel(b))}</span>`).join("");
      const entPct = Math.min(100, Math.round(Number(c.polymorphism_entropy || 0) * 100));
      const atkDmgText = [attackTypeLabel(c.attack_type), damageTypeLabel(c.damage_type)].filter(Boolean).join(" / ");
      const subParts = [champSubLabel(c), atkDmgText].filter(Boolean).join(" · ");
      return `
        <tr>
          <td>
            <div class="entity-cell champ-link" data-champ-detail="${c.champion_id}">
              <img class="champ-icon sm" src="${esc(c.icon_url)}" alt="${esc(cname)}" loading="lazy" />
              <div>
                <div class="champ-name-main" style="font-weight:600;color:var(--gold-bright);">${esc(cname)}</div>
                <div class="entity-sub">${esc(subParts)}</div>
              </div>
            </div>
          </td>
          <td><span class="sub-pill">${esc(subclassLabel(c.official_subclass || c.official_class))}</span></td>
          <td>
            <div style="font-weight:600;">${esc(archLabel(c.top1_archetype))} <span class="muted">(${Math.round(c.top1_prob * 100)}%)</span></div>
            ${c.top2_prob >= 0.15 ? `<div class="entity-sub">${esc(t("tax_sec_build", { arch: archLabel(c.top2_archetype), pct: Math.round(c.top2_prob * 100) }))}</div>` : ""}
          </td>
          <td class="num">
            <div class="ent-cell">
              <span>${Number(c.polymorphism_entropy).toFixed(3)}</span>
              <div class="ent-bar"><div style="width:${entPct}%"></div></div>
            </div>
          </td>
          <td class="num">${c.games}</td>
          <td class="num">#${Number(c.avg_placement).toFixed(2)}</td>
          <td class="num ${c.win_rate >= 0.53 ? "good" : ""}">${fmtPct(c.win_rate)}</td>
          <td><div class="tag-wrap">${badges || '<span class="muted">—</span>'}</div></td>
        </tr>
      `;
    })
    .join("");
}

/* --- TAB 3: Champions, Duo Cores & 3-Man Comps --- */

async function loadChampions() {
  const tbody = document.getElementById("champions-tbody");
  const patch = document.getElementById("meta-patch-select").value;
  const queueId = document.getElementById("meta-queue-select").value;
  const minGames = document.getElementById("meta-min-games").value || "1";
  const search = document.getElementById("meta-search").value.trim();

  const qs = new URLSearchParams({ patch, sort: "avg_placement", min_games: minGames, search, limit: "250" });
  if (queueId) qs.set("queue_id", queueId);

  try {
    const data = await fetchJson(`champions?${qs.toString()}`);
    state.metaChampRows = data.items || [];
    state.metaCutoff = data.top_half_cutoff || (data.team_size === 3 ? 3 : 4);
    renderChampionsTable();
  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="10" class="bad">${esc(err.message)}</td></tr>`;
  }
}

function renderChampionsTable() {
  const tbody = document.getElementById("champions-tbody");
  const cutoff = state.metaCutoff || 3;
  const sortCfg = state.sorts.champions;
  const items = sortRows(state.metaChampRows, sortCfg.key, sortCfg.dir);
  updateSortHeaders("champions");

  if (!items.length) {
    tbody.innerHTML = `<tr><td colspan="10" class="muted">—</td></tr>`;
    return;
  }
  const goodPlace = cutoff === 3 ? 3.3 : 3.8;
  const badPlace = cutoff === 3 ? 3.8 : 5.0;

  tbody.innerHTML = items
    .map((c, idx) => {
      const cname = champName(c);
      const rolePill = c.top1_archetype
        ? archLabel(c.top1_archetype)
        : subclassLabel(c.official_subclass || c.official_class);
      return `
      <tr>
        <td class="muted">${idx + 1}</td>
        <td>
          <div class="entity-cell champ-link" data-champ-detail="${c.champion_id}">
            <img class="champ-icon sm" src="${esc(c.icon_url)}" alt="${esc(cname)}" loading="lazy" />
            <div>
              <div class="champ-name-main" style="font-weight:600;color:var(--gold-bright);">${esc(cname)}</div>
              <div class="entity-sub">${esc(champSubLabel(c))}</div>
            </div>
          </div>
        </td>
        <td><span class="sub-pill">${esc(rolePill)}</span></td>
        <td class="num">${c.games}</td>
        <td class="num ${c.avg_placement <= goodPlace ? "good" : c.avg_placement >= badPlace ? "bad" : ""}">#${Number(c.avg_placement).toFixed(2)}</td>
        <td class="num ${(c.win_rate ?? c.top4_rate) >= 0.53 ? "good" : ""}">${fmtPct(c.win_rate ?? c.top4_rate)}</td>
        <td class="num ${c.top1_rate >= 0.19 ? "warn" : ""}">${fmtPct(c.top1_rate)}</td>
        <td class="num">${fmtPct(c.ban_rate)}</td>
        <td class="num">${c.avg_kills} / ${c.avg_deaths} / ${c.avg_assists}</td>
        <td class="num">${Number(c.avg_dpm ?? c.avg_damage).toLocaleString()}</td>
      </tr>
    `;
    })
    .join("");
}

async function loadDuos() {
  const tbody = document.getElementById("duos-tbody");
  const patch = document.getElementById("meta-patch-select").value;
  const queueId = document.getElementById("meta-queue-select").value;
  const search = document.getElementById("duo-search").value.trim();
  const minG = (state.overview?.totals?.valid_matches || 0) >= 1000 ? "10" : "1";
  const qs = new URLSearchParams({ patch, min_games: minG, search, limit: "50" });
  if (queueId) qs.set("queue_id", queueId);

  try {
    const data = await fetchJson(`duos?${qs.toString()}`);
    const items = data.items || [];
    if (!items.length) {
      tbody.innerHTML = `<tr><td colspan="6" class="muted">—</td></tr>`;
      return;
    }
    const n1 = (d) => (getLang() === "zh" ? d.champ_1_zh : getLang() === "ko" ? d.champ_1_ko || d.champ_1_en : d.champ_1_en || d.champ_1_zh);
    const n2 = (d) => (getLang() === "zh" ? d.champ_2_zh : getLang() === "ko" ? d.champ_2_ko || d.champ_2_en : d.champ_2_en || d.champ_2_zh);
    tbody.innerHTML = items
      .map(
        (d, idx) => `
      <tr>
        <td class="muted">${idx + 1}</td>
        <td>
          <div class="entity-cell">
            <img class="champ-icon sm champ-link" data-champ-detail="${d.champion_id_1}" src="${esc(d.icon_1_url)}" alt="" loading="lazy" />
            <img class="champ-icon sm champ-link" data-champ-detail="${d.champion_id_2}" src="${esc(d.icon_2_url)}" alt="" loading="lazy" />
            <div style="font-weight:600;color:var(--gold-bright);">
              <span class="champ-link" data-champ-detail="${d.champion_id_1}">${esc(n1(d))}</span> +
              <span class="champ-link" data-champ-detail="${d.champion_id_2}">${esc(n2(d))}</span>
            </div>
          </div>
        </td>
        <td class="num">${d.games}</td>
        <td class="num ${d.avg_placement <= 3.2 ? "good" : ""}">#${Number(d.avg_placement).toFixed(2)}</td>
        <td class="num">${fmtPct(d.win_rate ?? d.top4_rate)}</td>
        <td class="num">${fmtPct(d.top1_rate)}</td>
      </tr>
    `
      )
      .join("");
  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="6" class="bad">${esc(err.message)}</td></tr>`;
  }
}

async function loadComps() {
  const tbody = document.getElementById("comps-tbody");
  if (!tbody) return;
  const patch = document.getElementById("meta-patch-select").value;
  const queueId = document.getElementById("meta-queue-select").value;
  const search = document.getElementById("comp-search").value.trim();
  const minG = (state.overview?.totals?.valid_matches || 0) >= 1000 ? "3" : "1";
  const qs = new URLSearchParams({ patch, min_games: minG, search, limit: "50" });
  if (queueId) qs.set("queue_id", queueId);

  try {
    const data = await fetchJson(`comps?${qs.toString()}`);
    const items = data.items || [];
    if (!items.length) {
      tbody.innerHTML = `<tr><td colspan="6" class="muted">—</td></tr>`;
      return;
    }
    tbody.innerHTML = items
      .map((c, idx) => {
        const imgs = (c.members || [])
          .map(
            (m) =>
              `<img class="champ-icon sm champ-link" data-champ-detail="${m.champion_id}" src="${esc(m.icon_url)}" alt="${esc(champName(m))}" title="${esc(champName(m))}" loading="lazy" />`
          )
          .join("");
        const names = (c.members || [])
          .map((m) => `<span class="champ-link" data-champ-detail="${m.champion_id}">${esc(champName(m))}</span>`)
          .join(" + ");
        return `
      <tr>
        <td class="muted">${idx + 1}</td>
        <td>
          <div class="entity-cell">
            ${imgs}
            <div style="font-weight:600;color:var(--gold-bright);">${names}</div>
          </div>
        </td>
        <td class="num">${c.games}</td>
        <td class="num ${c.avg_placement <= 3.2 ? "good" : ""}">#${Number(c.avg_placement).toFixed(2)}</td>
        <td class="num">${fmtPct(c.win_rate)}</td>
        <td class="num">${fmtPct(c.top1_rate)}</td>
      </tr>
    `;
      })
      .join("");
  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="6" class="bad">${esc(err.message)}</td></tr>`;
  }
}

/* --- TAB 4: Personal Match Review (with Rich Hover Tooltips & Tier-Tinted Augments) --- */

async function runPlayerSearch(riotId, platform, mode = "auto", silent = false) {
  const container = document.getElementById("player-result");
  const btn = document.getElementById("search-submit-btn");
  state.reviewLastQuery = { riotId, platform, mode };
  container.classList.remove("hidden");
  if (!silent) {
    container.innerHTML = `<div class="panel-card"><p class="muted">${esc(t("review_loading", { rid: riotId, plat: platform.toUpperCase() }))}</p></div>`;
    btn.disabled = true;
  }

  const reqLang = getLang();
  try {
    const qs = new URLSearchParams({ riot_id: riotId, platform, mode });
    const data = await fetchJson(`players/search?${qs.toString()}`);
    if (getLang() !== reqLang) return;
    state.reviewLastData = data;
    renderPlayerResult(data);
  } catch (err) {
    if (getLang() !== reqLang) return;
    container.innerHTML = `<div class="notice-box">${esc(err.message)}</div>`;
  } finally {
    if (!silent) btn.disabled = false;
  }
}

function renderAugChip(a) {
  TooltipManager.registerAugment(a);
  return `
    <span class="aug-chip ${esc(a.rarity)}" data-tt-kind="augment" data-tt-id="${a.augment_id}" tabindex="0">
      ${renderAugmentIcon(a.icon_url, a.rarity, "sm")}
      <span>${esc(augName(a))}</span>
    </span>
  `;
}

function renderItemImg(it) {
  TooltipManager.registerItem(it);
  return `
    <img
      class="item-icon ${it.item_category === "prismatic" ? "prismatic" : ""}"
      src="${esc(it.icon_url)}"
      alt="${esc(itemName(it))}"
      data-tt-kind="item"
      data-tt-id="${it.item_id}"
      tabindex="0"
      onerror="this.style.opacity='0.25'"
    />
  `;
}

function renderPlayerResult(data) {
  const container = document.getElementById("player-result");
  const sum = data.summary || {};
  const sourceLabel =
    data.source === "riot_live"
      ? t("source_riot_live")
      : data.source === "local_cache"
        ? t("source_local_cache")
        : t("source_fallback");

  let html = `
    <div class="player-summary">
      <div>
        <h2 style="margin:0;color:var(--gold-bright);">
          ${esc(data.riot_id)}
          <span class="source-badge">${esc(data.platform.toUpperCase())} · ${esc(sourceLabel)}</span>
        </h2>
      </div>
      <div class="summary-stats">
        <div class="summary-stat"><strong>${sum.games ?? 0}</strong><span>${esc(t("review_games"))}</span></div>
        <div class="summary-stat"><strong>${sum.avg_placement ? "#" + sum.avg_placement : "—"}</strong><span>${esc(t("review_avg_p"))}</span></div>
        <div class="summary-stat"><strong>${fmtPct(sum.win_rate ?? sum.top4_rate)}</strong><span>${esc(t("review_wr"))}</span></div>
        <div class="summary-stat"><strong>${sum.top1_count ?? 0}</strong><span>${esc(t("review_top1"))}</span></div>
      </div>
    </div>
  `;

  if (data.notice) html += `<div class="notice-box">${esc(data.notice)}</div>`;
  const matches = data.matches || [];
  if (!matches.length) {
    html += `<div class="panel-card"><p class="muted">${esc(t("review_empty"))}</p></div>`;
    container.innerHTML = html;
    return;
  }

  for (const m of matches) {
    const p = m.player;
    const cutoff = m.top_half_cutoff || (p.team_size === 3 ? 3 : 4);
    const pCls = placementClass(p.placement, cutoff);
    const modeTag = p.team_size === 3 ? "3×6" : "2×8";
    const fallbackPartner =
      getLang() === "zh"
        ? p.partner_name_zh || p.partner_name_en
        : getLang() === "ko"
          ? p.partner_name_ko || p.partner_name_en
          : p.partner_name_en;
    const matesText =
      p.teammates && p.teammates.length
        ? p.teammates.map((tm) => champName(resolveChampObj(tm))).join(" + ")
        : fallbackPartner || "—";
    const augHtml = (p.augments || []).map(renderAugChip).join("");
    const itemHtml = (p.items || []).map(renderItemImg).join("");

    html += `
      <div class="match-card ${pCls}" data-match-id="${esc(m.match_id)}">
        <div>
          <div class="place-badge">${esc(placementLabel(p.placement, cutoff))}</div>
          <div class="place-sub">${modeTag} · ${esc(t("patch_label", { patch: m.patch }))} · ${esc(fmtDuration(m.game_duration_sec))}</div>
          <div class="place-sub">${esc(fmtDate(m.game_start_utc))}</div>
        </div>

        <div class="entity-cell">
          <img class="champ-icon champ-link" data-champ-detail="${p.champion_id}" src="${esc(p.champion_icon_url)}" alt="" />
          <div>
            <div class="champ-link" data-champ-detail="${p.champion_id}" style="font-weight:700;color:var(--gold-bright);">${esc(champName(p))}</div>
            <div class="entity-sub">${esc(t("review_mates", { mates: matesText }))}</div>
          </div>
        </div>

        <div class="loadout-row">
          <div class="aug-strip">${augHtml || '<span class="muted">—</span>'}</div>
          <div class="item-strip">${itemHtml}</div>
        </div>

        <div class="match-kda">
          <strong>${p.kills} / ${p.deaths} / ${p.assists}</strong>
          <div class="entity-sub">${esc(t("review_dmg", { v: Number(p.damage_to_champions).toLocaleString() }))}</div>
          <div class="entity-sub">${esc(t("review_taken", { v: Number(p.damage_taken).toLocaleString() }))}</div>
        </div>
      </div>
    `;
  }

  container.innerHTML = html;
  container.querySelectorAll(".match-card").forEach((card) => {
    card.addEventListener("click", (e) => {
      if (e.target.closest?.("[data-champ-detail]")) return;
      openMatchModal(card.dataset.matchId);
    });
  });
}

async function openMatchModal(matchId) {
  const modal = document.getElementById("match-modal");
  const body = document.getElementById("modal-body");
  state.openMatchId = matchId;
  document.getElementById("modal-title").textContent = t("modal_match_title", { id: matchId });
  document.getElementById("modal-subtitle").textContent = "...";
  body.innerHTML = `<p class="muted">${esc(t("loading"))}</p>`;
  modal.classList.remove("hidden");

  const reqLang = getLang();
  try {
    const detail = await fetchJson(`matches/${encodeURIComponent(matchId)}`);
    if (getLang() !== reqLang || state.openMatchId !== matchId) return;
    const cutoff = detail.top_half_cutoff || (detail.team_size === 3 ? 3 : 4);
    const qLbl = queueLabel({
      queue_id: detail.queue_id,
      label: detail.queue_label,
      label_en: detail.queue_label_en,
      label_zh: detail.queue_label_zh,
      label_ko: detail.queue_label_ko,
    });
    document.getElementById("modal-subtitle").textContent =
      `${qLbl} · ${String(detail.platform).toUpperCase()} · ${t("patch_label", { patch: detail.patch })} · ${fmtDuration(detail.game_duration_sec)}`;

    let html = "";
    if (detail.bans && detail.bans.length) {
      const banImgs = detail.bans
        .map((b) => {
          const bName = champName(resolveChampObj(b));
          return `<img src="${esc(b.icon_url)}" title="${esc(t("modal_ban_title", { name: bName }))}" alt="${esc(bName)}" />`;
        })
        .join("");
      html += `<div class="ban-strip"><span>${esc(t("modal_bans_label", { n: detail.bans.length }))}</span> ${banImgs}</div>`;
    }

    for (const st of detail.subteams || []) {
      const membersHtml = (st.members || [])
        .map(
          (m) => `
          <div class="subteam-member">
            <div class="entity-cell">
              <img class="champ-icon sm" src="${esc(m.champion_icon_url)}" alt="" />
              <div>
                <div style="font-weight:600;">${esc(champName(resolveChampObj(m)))}</div>
                <div class="entity-sub">${esc(m.riot_id)}</div>
              </div>
            </div>
            <div class="loadout-row">
              <div class="aug-strip">${(m.augments || []).map(renderAugChip).join("")}</div>
              <div class="item-strip">${(m.items || []).map(renderItemImg).join("")}</div>
            </div>
            <div class="match-kda">
              <strong>${m.kills}/${m.deaths}/${m.assists}</strong>
              <div class="entity-sub">${esc(t("review_dmg", { v: Number(m.damage_to_champions).toLocaleString() }))}</div>
            </div>
          </div>
        `
        )
        .join("");

      html += `
        <div class="subteam-box ${st.is_top1 ? "top1" : ""}">
          <div class="subteam-header">${esc(placementLabel(st.placement, cutoff))} · ${esc(t("modal_team_label", { id: st.subteam_id }))}</div>
          ${membersHtml}
        </div>
      `;
    }
    body.innerHTML = html;
  } catch (err) {
    if (getLang() !== reqLang) return;
    body.innerHTML = `<div class="notice-box">${esc(err.message)}</div>`;
  }
}

function closeModal() {
  state.openMatchId = null;
  document.getElementById("match-modal").classList.add("hidden");
  TooltipManager.hide();
}

/* --- TAB 5: Arena Codex (Compact Icon + Name Grid with Rich Floating Hover Tooltip) --- */

async function loadCodex() {
  const patch = document.getElementById("codex-patch-select").value;
  try {
    if (state.codexMode === "augments") {
      const search = document.getElementById("codex-aug-search").value.trim();
      const qs = new URLSearchParams({ patch, rarity: state.codexRarity, arena_only: "true", search });
      const data = await fetchJson(`codex/augments?${qs.toString()}`);
      state.codexPatch = data.patch;
      state.codexItems = data.items || [];
    } else {
      const search = document.getElementById("codex-item-search").value.trim();
      const qs = new URLSearchParams({ patch, category: state.codexItemCat, search });
      const data = await fetchJson(`codex/items?${qs.toString()}`);
      state.codexPatch = data.patch;
      state.codexItems = data.items || [];
    }
    renderCodexGrid();
  } catch (err) {
    document.getElementById("codex-grid").innerHTML = `<div class="notice-box">${esc(err.message)}</div>`;
  }
}

function renderCodexGrid() {
  const grid = document.getElementById("codex-grid");
  const countEl = document.getElementById("codex-count");
  const items = state.codexItems || [];

  if (state.codexMode === "augments") {
    countEl.textContent = t("codex_count_aug", { patch: state.codexPatch || "16.23", n: items.length });
    grid.innerHTML = items
      .map((a) => {
        TooltipManager.registerAugment(a);
        const name = augName(a);
        return `
          <div class="codex-tile ${esc(a.rarity)}" data-tt-kind="augment" data-tt-id="${a.augment_id}" tabindex="0">
            ${renderAugmentIcon(a.icon_url, a.rarity, "md")}
            <div class="codex-tile-info">
              <div class="codex-tile-name">${esc(name)}</div>
              <div class="codex-tile-sub">
                <span class="rtt-tier-pill ${esc(a.rarity)}">${esc(augRarityLabel(a))}</span>
              </div>
            </div>
          </div>
        `;
      })
      .join("");
  } else {
    countEl.textContent = t("codex_count_item", { patch: state.codexPatch || "16.23", n: items.length });
    grid.innerHTML = items
      .map((it) => {
        TooltipManager.registerItem(it);
        const name = itemName(it);
        const price = Number(it.price_total || 0);
        return `
          <div class="codex-tile ${esc(it.item_category)}" data-tt-kind="item" data-tt-id="${it.item_id}" tabindex="0">
            <img class="codex-item-icon ${it.item_category === "prismatic" ? "prismatic" : ""}" src="${esc(it.icon_url)}" alt="${esc(name)}" loading="lazy" onerror="this.style.opacity='0.2'" />
            <div class="codex-tile-info">
              <div class="codex-tile-name">${esc(name)}</div>
              <div class="codex-tile-sub">
                ${price > 0 ? `<span style="color:#fbbf24;font-weight:600;">${esc(t("unit_gold_short", { g: price.toLocaleString() }))}</span>` : `<span>${esc(itemCatLabel(it.item_category))}</span>`}
              </div>
            </div>
          </div>
        `;
      })
      .join("");
  }
}

/* --- DEDICATED CHAMPION DETAIL PAGE (#champion/<id>) --- */

async function openChampionDetail(championId, pushHash = true) {
  state.detailChampionId = championId;
  if (pushHash) window.location.hash = `#champion/${championId}`;

  const view = document.getElementById("champion-detail-view");
  document.getElementById("main-tabs-container").classList.add("hidden");
  view.classList.remove("hidden");
  view.innerHTML = `<div class="panel-card"><p class="muted">${esc(t("detail_loading"))}</p></div>`;
  window.scrollTo({ top: 0, behavior: "smooth" });

  const reqLang = getLang();
  try {
    const d = await fetchJson(`champions/${championId}`);
    if (getLang() !== reqLang || state.detailChampionId !== championId) return;
    renderChampionDetail(d, view);
  } catch (err) {
    if (getLang() !== reqLang) return;
    view.innerHTML = `
      <div class="detail-back-bar">
        <button type="button" class="chip" id="detail-back-btn">${esc(t("btn_back"))}</button>
      </div>
      <div class="notice-box">${esc(err.message)}</div>
    `;
    document.getElementById("detail-back-btn")?.addEventListener("click", () => closeChampionDetail(true));
  }
}

function renderChampionDetail(d, view) {
  const c = d.champion;
  const perf = d.performance || {};
  const ap = d.archetype_profile || {};
  const mech = d.mechanics || {};
  const syn = d.synergy || {};
  const bs = c.base_stats || {};
  const cname = champName(c);
  const ctitle = champTitle(c);
  document.title = `${cname} · ${t("page_title")}`;

  const distBars = (ap.distribution || [])
    .map(
      (row) => `
      <div class="dist-bar-row">
        <div>${esc(archLabel(row.archetype_name))}</div>
        <div class="dist-track"><div class="dist-fill" style="width:${Math.round(row.probability * 100)}%"></div></div>
        <div class="num" style="font-weight:600;">${(row.probability * 100).toFixed(1)}%</div>
      </div>
    `
    )
    .join("");

  const badgeHtml = (mech.mechanic_badge_keys || [])
    .map((k) => `<span class="mech-badge">${esc(mechLabel(k))}</span>`)
    .join("");

  const bpHtml = (syn.blueprints || [])
    .slice(0, 6)
    .map((bp) => {
      const memIds = bp.members.map((m) => m.champion_id).join(",");
      return `
        <div class="blueprint-card detail-bp-card" data-bp-ids="${memIds}">
          <div class="bp-top">
            ${gradeBadge(bp.grade)}
            <div class="bp-metrics">
              <strong class="good">${fmtPct(bp.predicted_win_rate)}</strong>
              <span class="${bp.excess_synergy_win >= 0 ? "good" : "bad"}">(${fmtSignedPct(bp.excess_synergy_win)})</span>
              <span class="muted">· #${Number(bp.predicted_placement).toFixed(2)}</span>
            </div>
          </div>
          <div class="bp-members">
            ${bp.members
              .map(
                (m) => `
              <div class="bp-member">
                <img class="champ-icon sm" src="${esc(m.icon_url)}" alt="" />
                <div>
                  <div style="font-weight:600;font-size:12.5px;">${esc(champName(m))}</div>
                  <div class="entity-sub">${esc(archLabel(m.top1_archetype))}</div>
                </div>
              </div>
            `
              )
              .join("")}
          </div>
        </div>
      `;
    })
    .join("");

  const renderHistPairRows = (rows, isGood) =>
    (rows || [])
      .map((p) => {
        const pname =
          getLang() === "zh"
            ? p.partner_name_zh || p.partner_name_en
            : getLang() === "ko"
              ? p.partner_name_ko || p.partner_name_en
              : p.partner_name_en || p.partner_name_zh;
        return `
        <div class="mini-row">
          <div class="entity-cell champ-link" data-champ-detail="${p.partner_id}">
            <img class="champ-icon sm" src="${esc(p.partner_icon_url)}" alt="" />
            <div>
              <div class="champ-name-main" style="font-weight:600;">${esc(pname)}</div>
              <div class="entity-sub">${esc(archLabel(p.partner_archetype))} · ${esc(t("unit_games_short", { n: p.games }))} (${fmtPct(p.raw_win_rate)})</div>
            </div>
          </div>
          <strong class="${isGood ? "good" : "bad"}">${fmtSignedPct(p.eb_delta_win)}</strong>
        </div>
      `;
      })
      .join("") || `<p class="muted">—</p>`;

  let anvilHtml = "";
  if (d.local_anvil_profile) {
    const a = d.local_anvil_profile;
    anvilHtml = `
      <div class="panel-card anvil-banner">
        <div class="panel-header">
          <div>
            <h2>${esc(t("detail_anvil_card"))}</h2>
          </div>
          <div>${anvilTierBadge(a.anvil_tier)}</div>
        </div>
        <div class="stat-grid-4">
          <div class="stat-box"><div class="lbl">${esc(t("col_anvil_games"))}</div><div class="val">${a.anvil_itt_games} <span class="muted" style="font-size:12px;">(${fmtPct(a.anvil_pick_rate)})</span></div></div>
          <div class="stat-box"><div class="lbl">${esc(t("col_sb_rate"))}</div><div class="val">${fmtPct(a.eb_sb_completion_rate)}</div></div>
          <div class="stat-box"><div class="lbl">${esc(t("col_itt_top3"))} (${esc(t("col_lift_top3"))})</div><div class="val ${a.eb_itt_lift_top3 >= 0 ? "good" : "bad"}">${fmtPct(a.eb_anvil_top3)} <span style="font-size:13px;">(${fmtSignedPct(a.eb_itt_lift_top3, 1)})</span></div></div>
          <div class="stat-box"><div class="lbl">${esc(t("col_itt_top1"))} (${esc(t("col_lift_top1"))})</div><div class="val ${a.eb_itt_lift_top1 >= 0 ? "good" : "bad"}">${fmtPct(a.eb_anvil_top1)} <span style="font-size:13px;">(${fmtSignedPct(a.eb_itt_lift_top1, 1)})</span></div></div>
        </div>
      </div>
    `;
  }

  const spellPct = Math.round(Number(mech.style_spell_ratio ?? 0.5) * 100);
  const heroTraits = [attackTypeLabel(c.attack_type), damageTypeLabel(c.damage_type), partypeLabel(c.partype)]
    .filter(Boolean)
    .join(" · ");

  view.innerHTML = `
    <div class="detail-back-bar">
      <button type="button" class="chip" id="detail-back-btn">${esc(t("btn_back"))}</button>
      <div class="toolbar">
        <button type="button" class="primary-btn" id="detail-open-advisor">${esc(t("btn_load_advisor"))}</button>
      </div>
    </div>

    <div class="champ-hero-banner" style="background-image:url('${esc(c.splash_url)}')">
      <div class="champ-hero-overlay">
        <div class="champ-hero-left">
          <img class="champ-hero-avatar" src="${esc(c.icon_url)}" alt="${esc(cname)}" />
          <div>
            <h1 class="champ-hero-title">${esc(cname)} ${ctitle ? `<span class="muted" style="font-size:15px;font-weight:400;">— ${esc(ctitle)}</span>` : ""}</h1>
            <div class="champ-hero-sub">
              <span class="sub-pill">${esc(subclassLabel(c.official_subclass || c.official_class))}</span>
              <span class="sub-pill" style="color:var(--gold-bright);">${esc(archLabel(ap.top1_archetype))} (${Math.round((ap.top1_prob || 0) * 100)}%)</span>
              ${heroTraits ? `<span>${esc(heroTraits)}</span>` : ""}
              ${perf.rank ? `<span>· ${esc(t("detail_rank", { rank: perf.rank, total: perf.total_ranked }))}</span>` : ""}
            </div>
          </div>
        </div>

        <div class="summary-stats">
          <div class="summary-stat"><strong class="good">${perf.win_rate != null ? fmtPct(perf.win_rate) : "—"}</strong><span>${esc(t("col_win_rate"))}</span></div>
          <div class="summary-stat"><strong>${perf.avg_placement ? "#" + Number(perf.avg_placement).toFixed(2) : "—"}</strong><span>${esc(t("col_avg_place"))}</span></div>
          <div class="summary-stat"><strong class="warn">${perf.top1_rate != null ? fmtPct(perf.top1_rate) : "—"}</strong><span>${esc(t("col_top1_rate"))}</span></div>
          <div class="summary-stat"><strong>${perf.games ?? "—"}</strong><span>${esc(t("col_games"))}</span></div>
        </div>
      </div>
    </div>

    <div class="panel-card">
      <div class="stat-grid-4">
        <div class="stat-box"><div class="lbl">${esc(t("col_ban_rate"))}</div><div class="val">${perf.ban_rate != null ? fmtPct(perf.ban_rate) : "—"}</div></div>
        <div class="stat-box"><div class="lbl">${esc(t("col_kda"))}</div><div class="val">${perf.avg_kills ?? "—"} / ${perf.avg_deaths ?? "—"} / ${perf.avg_assists ?? "—"}</div></div>
        <div class="stat-box"><div class="lbl">${esc(t("col_dpm"))}</div><div class="val">${perf.avg_dpm != null ? Number(perf.avg_dpm).toLocaleString() : "—"}</div></div>
        <div class="stat-box"><div class="lbl">${esc(t("col_entropy"))}</div><div class="val">${Number(ap.polymorphism_entropy || 0).toFixed(3)} ${ap.cross_region_cosine ? `<span class="muted" style="font-size:11px;">(${esc(t("detail_cos_fmt", { v: Number(ap.cross_region_cosine).toFixed(3) }))})</span>` : ""}</div></div>
      </div>
    </div>

    ${anvilHtml}

    <div class="two-col-grid">
      <div class="panel-card">
        <div class="panel-header"><h2>${esc(t("detail_arch_dist"))}</h2></div>
        <div>${distBars || '<p class="muted">—</p>'}</div>
      </div>

      <div class="panel-card">
        <div class="panel-header"><h2>${esc(t("detail_mech_card"))}</h2></div>
        <div class="tag-wrap" style="margin-bottom:12px;">${badgeHtml || '<span class="muted">—</span>'}</div>
        <div class="stat-grid-4" style="grid-template-columns:repeat(3, minmax(0, 1fr));margin-bottom:12px;">
          <div class="stat-box"><div class="lbl">${esc(t("detail_cc_spells"))}</div><div class="val">${mech.hard_cc_spells ?? 0}</div></div>
          <div class="stat-box"><div class="lbl">${esc(t("detail_aoe_spells"))}</div><div class="val">${mech.aoe_spells ?? 0}</div></div>
          <div class="stat-box"><div class="lbl">${esc(t("detail_mob_spells"))}</div><div class="val">${mech.mobility_spells ?? 0}</div></div>
        </div>
        <div style="font-size:12px;color:var(--muted);margin-bottom:4px;">${esc(t("detail_spell_style"))}: ${esc(t("detail_spell_ratio_fmt", { aa: 100 - spellPct, spell: spellPct }))}</div>
        <div class="dist-track" style="margin-bottom:12px;"><div class="dist-fill" style="width:${spellPct}%"></div></div>
        <div class="muted" style="font-size:12px;">
          ${esc(
            t("detail_base_stats_fmt", {
              hp: Math.round(bs.hp || 0),
              hpLvl: Math.round(bs.hp_per_level || 0),
              ad: Math.round(bs.attack_damage || 0),
              armor: Math.round(bs.armor || 0),
              mr: Math.round(bs.spellblock || 0),
              range: Math.round(bs.attack_range || 0),
              ms: Math.round(bs.move_speed || 0),
            })
          )}
        </div>
      </div>
    </div>

    <div class="panel-card">
      <div class="panel-header"><h2>${esc(t("detail_blueprints"))}</h2></div>
      <div class="blueprint-grid">${bpHtml || '<p class="muted">—</p>'}</div>
    </div>

    <div class="two-col-grid">
      <div class="panel-card">
        <div class="panel-header"><h2>${esc(t("detail_hist_best"))}</h2></div>
        <div>${renderHistPairRows(syn.historical_best_pairs, true)}</div>
      </div>
      <div class="panel-card">
        <div class="panel-header"><h2>${esc(t("detail_hist_worst"))}</h2></div>
        <div>${renderHistPairRows(syn.historical_worst_pairs, false)}</div>
      </div>
    </div>
  `;

  document.getElementById("detail-back-btn")?.addEventListener("click", () => closeChampionDetail(true));
  document.getElementById("detail-open-advisor")?.addEventListener("click", () => {
    closeChampionDetail(true);
    switchTab("advisor");
    state.advPicks = [c.champion_id];
    renderAdvisorDock();
    renderAdvisorPickerGrid();
    runAdvisorQuery();
  });
  view.querySelectorAll(".detail-bp-card").forEach((card) => {
    card.addEventListener("click", () => {
      closeChampionDetail(true);
      switchTab("advisor");
      state.advPicks = card.dataset.bpIds.split(",").map(Number);
      renderAdvisorDock();
      renderAdvisorPickerGrid();
      runAdvisorQuery();
    });
  });
}

/* --- TAB 6: Local Private Stat Anvil Lab --- */

async function initAnvilLab() {
  try {
    const data = await fetchJson("anvil/overview");
    if (!data.available) {
      document.getElementById("anvil-rec-result").innerHTML =
        `<div class="notice-box">${esc(t("anvil_unavailable"))}</div>`;
      return;
    }
    state.anvilData = data;
    state.anvilById = {};
    for (const c of data.champions || []) {
      state.anvilById[c.champion_id] = c;
    }

    renderAnvilRegimeCards(data);
    renderAnvilLeaderboard();

    // Default demo: Sett + Jinx with X=1 Anvil
    if (state.anvilById[875] && state.anvilById[222]) {
      state.anvilPicks = [875, 222];
      state.anvilRoles = { 875: "escort", 222: "escort" };
    }
    renderAnvilDock();
    renderAnvilPickerGrid();
    if (state.anvilPicks.length >= 2) runAnvilQuery();
  } catch (err) {
    document.getElementById("anvil-rec-result").innerHTML = `<div class="notice-box">${esc(err.message)}</div>`;
  }
}

function renderAnvilRegimeCards(data) {
  if (!data) return;
  const wrap = document.getElementById("anvil-regime-cards");
  const rows = data.regime_summary || [];
  wrap.innerHTML = rows
    .map((r) => {
      const x = Number(r.sq_anvil_cnt);
      const isActive = x === state.anvilX;
      const xTitle = x === 0 ? t("anvil_regime_x0") : t("anvil_regime_xn", { x });
      return `
        <div class="regime-card ${isActive ? "active-x" : ""}">
          <div style="display:flex;justify-content:space-between;align-items:center;">
            <strong style="color:var(--gold-bright);">${esc(xTitle)}</strong>
            <span class="muted" style="font-size:11.5px;">${esc(t("unit_squads", { n: Number(r.squads).toLocaleString() }))}</span>
          </div>
          <div style="display:flex;gap:12px;margin-top:8px;font-size:12.5px;">
            <div><span class="muted">${esc(t("top3_label"))}</span><br><strong>${fmtPct(r.top3_rate)}</strong></div>
            <div><span class="muted">${esc(t("top1_label"))}</span><br><strong class="${x > 0 ? "good" : ""}">${fmtPct(r.top1_rate)}</strong></div>
            <div><span class="muted">${esc(t("col_avg_place"))}</span><br><strong>#${Number(r.avg_placement).toFixed(2)}</strong></div>
            ${x > 0 ? `<div><span class="muted">${esc(t("anvil_sb_short"))}</span><br><strong>${fmtPct(r.carrier_sb_completion_rate)}</strong></div>` : ""}
          </div>
        </div>
      `;
    })
    .join("");
}

function normalizeAnvilRoles() {
  const x = state.anvilX;
  const picks = state.anvilPicks;
  if (picks.length === 2) {
    if (x === 3) {
      picks.forEach((cid) => (state.anvilRoles[cid] = "anvil"));
    } else if (x === 1) {
      let anvCnt = picks.filter((cid) => state.anvilRoles[cid] === "anvil").length;
      if (anvCnt > 1) {
        state.anvilRoles[picks[0]] = "anvil";
        state.anvilRoles[picks[1]] = "escort";
      }
      picks.forEach((cid) => {
        if (!state.anvilRoles[cid]) state.anvilRoles[cid] = "escort";
      });
    } else if (x === 2) {
      let escCnt = picks.filter((cid) => state.anvilRoles[cid] === "escort").length;
      if (escCnt > 1) {
        state.anvilRoles[picks[0]] = "anvil";
        state.anvilRoles[picks[1]] = "escort";
      }
      picks.forEach((cid) => {
        if (!state.anvilRoles[cid]) state.anvilRoles[cid] = "anvil";
      });
    }
  }
}

function renderAnvilDock() {
  const slotsEl = document.getElementById("anvil-slots");
  let html = "";
  for (let i = 0; i < 3; i++) {
    const cid = state.anvilPicks[i];
    if (cid && state.anvilById?.[cid]) {
      const c = state.anvilById[cid];
      const cname = champName(c);
      const role = state.anvilRoles[cid] || (state.anvilX === 3 ? "anvil" : "escort");
      const showToggle = state.anvilPicks.length === 2 && state.anvilX < 3;
      html += `
        <div class="squad-slot filled" data-anvil-slot="${i}">
          <img class="champ-icon" src="${esc(c.icon_url)}" alt="${esc(cname)}" />
          <div class="slot-info">
            <div class="slot-name"><span class="champ-link" data-champ-detail="${cid}">${esc(cname)}</span></div>
            <div class="slot-role">${anvilTierBadge(c.anvil_tier)}</div>
            ${
              showToggle
                ? `<button type="button" class="role-toggle-btn ${role}" data-toggle-cid="${cid}">${esc(role === "anvil" ? t("anvil_role_carrier") : t("anvil_role_escort"))}</button>`
                : ""
            }
          </div>
          <span class="slot-remove">×</span>
        </div>
      `;
    } else {
      html += `
        <div class="squad-slot empty">
          <div class="slot-plus">+</div>
          <div class="slot-info">
            <div class="slot-name muted">${esc(t("adv_slot_empty", { n: i + 1 }))}</div>
            <div class="slot-role">${esc(t("adv_slot_hint"))}</div>
          </div>
        </div>
      `;
    }
  }
  slotsEl.innerHTML = html;

  slotsEl.querySelectorAll(".role-toggle-btn").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const cid = Number(btn.dataset.toggleCid);
      const cur = state.anvilRoles[cid] || "escort";
      const next = cur === "anvil" ? "escort" : "anvil";
      state.anvilRoles[cid] = next;
      // Maintain valid X feasibility for 2-pick
      const other = state.anvilPicks.find((id) => id !== cid);
      if (other !== undefined) {
        if (state.anvilX === 1 && next === "anvil") state.anvilRoles[other] = "escort";
        if (state.anvilX === 2 && next === "escort") state.anvilRoles[other] = "anvil";
      }
      renderAnvilDock();
      runAnvilQuery();
    });
  });

  slotsEl.querySelectorAll(".squad-slot.filled").forEach((el) => {
    el.addEventListener("click", (e) => {
      if (e.target.closest?.(".role-toggle-btn") || e.target.closest?.("[data-champ-detail]")) return;
      const idx = Number(el.dataset.anvilSlot);
      const removed = state.anvilPicks.splice(idx, 1)[0];
      delete state.anvilRoles[removed];
      renderAnvilDock();
      renderAnvilPickerGrid();
      if (state.anvilPicks.length >= 2) runAnvilQuery();
      else document.getElementById("anvil-rec-result").innerHTML = "";
    });
  });
}

function renderAnvilPickerGrid() {
  const grid = document.getElementById("anvil-picker-grid");
  const q = document.getElementById("anvil-picker-search").value.trim().toLowerCase();
  const pickSet = new Set(state.anvilPicks);
  const rows = (state.anvilData?.champions || []).filter((c) => {
    if (!q) return true;
    return `${c.name_en} ${c.title_en} ${c.name_zh} ${c.title_zh} ${c.name_ko} ${c.title_ko} ${c.champion_key} ${anvilTierLabel(c.anvil_tier)}`.toLowerCase().includes(q);
  });

  grid.innerHTML = rows
    .map((c) => {
      const cname = champName(c);
      return `
        <button type="button" class="picker-item ${pickSet.has(c.champion_id) ? "picked" : ""}" data-acid="${c.champion_id}" title="${esc(cname)} · ${esc(anvilTierLabel(c.anvil_tier))}">
          <img src="${esc(c.icon_url)}" alt="${esc(cname)}" loading="lazy" />
          <span>${esc(cname)}</span>
        </button>
      `;
    })
    .join("");

  grid.querySelectorAll(".picker-item").forEach((btn) => {
    btn.addEventListener("click", () => {
      const cid = Number(btn.dataset.acid);
      if (state.anvilPicks.includes(cid)) {
        state.anvilPicks = state.anvilPicks.filter((x) => x !== cid);
        delete state.anvilRoles[cid];
      } else if (state.anvilPicks.length < 3) {
        state.anvilPicks.push(cid);
      } else {
        const old = state.anvilPicks[2];
        delete state.anvilRoles[old];
        state.anvilPicks[2] = cid;
      }
      normalizeAnvilRoles();
      renderAnvilDock();
      renderAnvilPickerGrid();
      if (state.anvilPicks.length >= 2) runAnvilQuery();
      else document.getElementById("anvil-rec-result").innerHTML = "";
    });
  });
}

async function runAnvilQuery() {
  const container = document.getElementById("anvil-rec-result");
  if (state.anvilPicks.length < 2) {
    container.innerHTML = "";
    return;
  }
  const qs = new URLSearchParams({
    picks: state.anvilPicks.join(","),
    anvil_slots: String(state.anvilX),
    goal: state.anvilGoal,
    top: "15",
  });
  if (state.anvilPicks.length === 2) {
    const fa = state.anvilPicks.filter((cid) => state.anvilRoles[cid] === "anvil");
    const fe = state.anvilPicks.filter((cid) => state.anvilRoles[cid] !== "anvil");
    if (fa.length) qs.set("fixed_anvils", fa.join(","));
    if (fe.length) qs.set("fixed_escorts", fe.join(","));
  }
  const reqLang = getLang();
  try {
    const data = await fetchJson(`anvil/recommend?${qs.toString()}`);
    if (getLang() !== reqLang) return;
    state.anvilRecData = data;
    renderAnvilRecResult(data);
  } catch (err) {
    if (getLang() !== reqLang) return;
    container.innerHTML = `<div class="notice-box">${esc(err.message)}</div>`;
  }
}

function renderAnvilRecResult(data) {
  const container = document.getElementById("anvil-rec-result");
  if (data.mode === "three_pick") {
    const x0 = data.x0_baseline;
    const x0Bar = x0
      ? `<div class="diag-box" style="margin-bottom:12px;">${esc(t("anvil_vs_x0", { grade: x0.grade, wr: fmtPct(x0.predicted_win_rate), place: Number(x0.predicted_placement).toFixed(2) }))}</div>`
      : "";
    const rows = (data.assignments || [])
      .map(
        (a, idx) => `
      <tr>
        <td class="muted">${idx + 1}</td>
        <td>${(a.anvil_members || []).map((m) => `<span class="anvil-tier-pill tier-s" style="margin-right:4px;">${esc(champName(m))}</span>`).join("")}</td>
        <td>${(a.escort_members || []).map((m) => `<span class="sub-pill" style="margin-right:4px;">${esc(champName(m))}</span>`).join("") || '<span class="muted">—</span>'}</td>
        <td class="num good">${fmtPct(a.predicted_top3)}</td>
        <td class="num warn">${fmtPct(a.predicted_top1)}</td>
        <td class="num">#${Number(a.predicted_place).toFixed(2)}</td>
        <td class="num">${fmtPct(a.predicted_carrier_sb_rate)}</td>
        <td style="font-size:12px;">${(a.notes || []).map((n) => `<div>${esc(n)}</div>`).join("")}</td>
      </tr>
    `
      )
      .join("");
    container.innerHTML = `
      <div class="panel-card">
        <div class="panel-header"><h2>${esc(t("anvil_assign_heading", { x: data.anvil_slots }))}</h2></div>
        ${x0Bar}
        <div class="table-wrap">
          <table class="data-table">
            <thead>
              <tr>
                <th>${esc(t("col_rank"))}</th>
                <th>${esc(t("anvil_role_carrier"))}</th>
                <th>${esc(t("anvil_role_escort"))}</th>
                <th class="num">${esc(t("col_pred_wr"))}</th>
                <th class="num">${esc(t("col_pred_top1"))}</th>
                <th class="num">${esc(t("col_pred_place"))}</th>
                <th class="num">${esc(t("col_carrier_sb"))}</th>
                <th>${esc(t("col_reasons"))}</th>
              </tr>
            </thead>
            <tbody>${rows}</tbody>
          </table>
        </div>
      </div>
    `;
    return;
  }

  // 2-pick anchored result
  const insightsHtml = (data.shift_insights || []).map((s) => `<div class="diag-item"><span>•</span> ${esc(s)}</div>`).join("");
  const miniShiftList = (list) =>
    (list || [])
      .map(
        (r) => `
      <div class="mini-row">
        <div class="entity-cell champ-link" data-champ-detail="${r.champion_id}">
          <img class="champ-icon sm" src="${esc(r.icon_url)}" alt="" />
          <div>
            <div class="champ-name-main" style="font-weight:600;">${esc(champName(r))}</div>
            <div class="entity-sub">${esc(t("anvil_shift_meta", { arch: archLabel(r.top1_archetype), wr: fmtPct(r.predicted_top3) }))}</div>
          </div>
        </div>
        ${shiftBadgeHtml(r.rank_shift_vs_x0)}
      </div>
    `
      )
      .join("");

  const recRows = (data.recommendations || [])
    .map(
      (r, idx) => `
      <tr>
        <td class="muted">${idx + 1}</td>
        <td>
          <div class="entity-cell champ-link" data-champ-detail="${r.champion_id}">
            <img class="champ-icon sm" src="${esc(r.icon_url)}" alt="" />
            <div>
              <div class="champ-name-main" style="font-weight:600;color:var(--gold-bright);">${esc(champName(r))}</div>
              <div class="entity-sub">${esc(archLabel(r.top1_archetype))}</div>
            </div>
          </div>
        </td>
        <td>${anvilTierBadge(r.anvil_tier)}</td>
        <td class="num">${shiftBadgeHtml(r.rank_shift_vs_x0)}</td>
        <td class="num good">${fmtPct(r.predicted_top3)}</td>
        <td class="num warn">${fmtPct(r.predicted_top1)}</td>
        <td class="num">#${Number(r.predicted_place).toFixed(2)}</td>
        <td class="num">${fmtPct(r.predicted_carrier_sb_rate)}</td>
        <td><div class="tag-wrap">${(r.reasons || []).map((x) => `<span class="reason-tag">${esc(x)}</span>`).join("")}</div></td>
      </tr>
    `
    )
    .join("");

  const slotLabel = data.target_slot_role === "anvil" ? t("anvil_role_carrier") : t("anvil_role_escort");
  container.innerHTML = `
    <div class="panel-card">
      <div class="diag-box">${insightsHtml}</div>
    </div>

    <div class="two-col-grid">
      <div class="panel-card">
        <div class="panel-header"><h2>${esc(t("anvil_risers"))}</h2></div>
        ${miniShiftList(data.biggest_risers_vs_x0)}
      </div>
      <div class="panel-card">
        <div class="panel-header"><h2>${esc(t("anvil_fallers"))}</h2></div>
        ${miniShiftList(data.biggest_fallers_vs_x0)}
      </div>
    </div>

    <div class="panel-card">
      <div class="panel-header">
        <h2>${esc(t("anvil_rec_heading", { x: data.anvil_slots, role: slotLabel, n: (data.recommendations || []).length }))}</h2>
      </div>
      <div class="table-wrap">
        <table class="data-table">
          <thead>
            <tr>
              <th>${esc(t("col_rank"))}</th>
              <th>${esc(t("col_champion"))}</th>
              <th>${esc(t("col_anvil_tier"))}</th>
              <th class="num">${esc(t("col_rank_shift"))}</th>
              <th class="num">${esc(t("col_pred_wr"))}</th>
              <th class="num">${esc(t("col_pred_top1"))}</th>
              <th class="num">${esc(t("col_pred_place"))}</th>
              <th class="num">${esc(t("col_carrier_sb"))}</th>
              <th>${esc(t("col_reasons"))}</th>
            </tr>
          </thead>
          <tbody>${recRows}</tbody>
        </table>
      </div>
    </div>
  `;
}

function renderAnvilLeaderboard() {
  const data = state.anvilData;
  if (!data) return;
  const tbody = document.getElementById("anvil-tbody");
  const tierF = document.getElementById("anvil-tier-filter").value;
  const minG = Number(document.getElementById("anvil-min-games").value || 0);
  const q = document.getElementById("anvil-table-search").value.trim().toLowerCase();

  let rows = (data.champions || []).filter((c) => {
    if (tierF && c.anvil_tier !== tierF) return false;
    if (Number(c.anvil_itt_games || 0) < minG) return false;
    if (q) {
      const hay = `${c.name_en} ${c.title_en} ${c.name_zh} ${c.title_zh} ${c.name_ko} ${c.title_ko} ${archLabel(c.top1_archetype)} ${anvilTierLabel(c.anvil_tier)}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  const sortCfg = state.sorts.anvil;
  rows = sortRows(rows, sortCfg.key, sortCfg.dir);
  updateSortHeaders("anvil");

  if (!rows.length) {
    tbody.innerHTML = `<tr><td colspan="13" class="muted">—</td></tr>`;
    return;
  }

  tbody.innerHTML = rows
    .map(
      (c, idx) => `
      <tr>
        <td class="muted">${idx + 1}</td>
        <td>
          <div class="entity-cell champ-link" data-champ-detail="${c.champion_id}">
            <img class="champ-icon sm" src="${esc(c.icon_url)}" alt="" loading="lazy" />
            <div>
              <div class="champ-name-main" style="font-weight:600;color:var(--gold-bright);">${esc(champName(c))}</div>
              <div class="entity-sub">${fmtPct(c.anvil_pick_rate)}</div>
            </div>
          </div>
        </td>
        <td>${anvilTierBadge(c.anvil_tier)}</td>
        <td><span class="sub-pill">${esc(archLabel(c.top1_archetype))}</span></td>
        <td class="num">${c.anvil_itt_games}</td>
        <td class="num">${fmtPct(c.eb_sb_completion_rate)}</td>
        <td class="num">${fmtPct(c.eb_anvil_top3)}</td>
        <td class="num ${c.eb_itt_lift_top3 >= 0 ? "good" : "bad"}">${fmtSignedPct(c.eb_itt_lift_top3, 1)}</td>
        <td class="num">${fmtPct(c.eb_anvil_top1)}</td>
        <td class="num ${c.eb_itt_lift_top1 >= 0 ? "good" : "bad"}">${fmtSignedPct(c.eb_itt_lift_top1, 1)}</td>
        <td class="num muted">${c.cond_sb_top1 != null ? fmtPct(c.cond_sb_top1) : "—"}</td>
        <td class="num">${fmtPct(c.eb_escort_x1_top3)}</td>
        <td class="num">${fmtPct(c.eb_escort_x2_top3)}</td>
      </tr>
    `
    )
    .join("");
}

document.addEventListener("DOMContentLoaded", init);
