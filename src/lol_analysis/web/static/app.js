/* Subpath-safe frontend client (works identically at `/` and `/lol-arena/`) */

const state = {
  overview: null,
  activeTab: "advisor",
  codexMode: "augments",
  codexRarity: "",
  codexItemCat: "prismatic",
  advisorLoaded: false,
  taxonomyLoaded: false,
  metaLoaded: false,
  codexLoaded: false,
  // Advisor state
  advCatalog: [],
  advById: {},
  advArchetypes: [],
  advPicks: [],
  advBans: [],
  advBanMode: false,
  advPickerArch: "",
  // Taxonomy state
  taxMechFilter: "",
};

function apiUrl(path) {
  return `./api/${path.replace(/^\/+/, "")}`;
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
  return `${m}m ${String(r).padStart(2, "0")}s`;
}

function fmtDate(iso) {
  if (!iso) return "";
  try {
    const d = new Date(iso);
    return d.toLocaleDateString("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" });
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
  if (place === 1) return "#1 吃鸡";
  if (place > 0 && place <= cutoff) return `#${place} 胜出`;
  return place > 0 ? `#${place}` : "—";
}

function gradeBadge(grade) {
  const g = String(grade || "B").toUpperCase();
  return `<span class="grade-badge grade-${g.toLowerCase()}">${esc(g)}</span>`;
}

/* --- Initialization --- */

async function init() {
  bindEvents();
  try {
    const ov = await fetchJson("overview");
    state.overview = ov;
    renderOverview(ov);
  } catch (err) {
    console.error("Failed loading overview:", err);
  }
  await initAdvisor();
}

function renderOverview(ov) {
  const t = ov.totals || {};
  document.getElementById("kpi-matches").textContent = Number(t.valid_matches ?? t.total_matches ?? 0).toLocaleString();
  document.getElementById("kpi-players").textContent = Number(t.unique_players ?? 0).toLocaleString();
  document.getElementById("kpi-champions").textContent = t.champions_cataloged ?? 0;
  document.getElementById("kpi-codex").textContent = `${t.augments_cataloged ?? 0} / ${t.arena_items_cataloged ?? 0}`;

  // Set smart default min_games when large dataset is indexed
  const minGamesInput = document.getElementById("meta-min-games");
  if (minGamesInput && (t.valid_matches || 0) >= 1000) {
    minGamesInput.value = "30";
  }

  // Populate queue & patch selectors
  const queueSel = document.getElementById("meta-queue-select");
  const queues = ov.available_queues || [];
  const queueOptions = queues.map(
    (q) => `<option value="${q.queue_id}">${esc(q.label)} (${Number(q.total_matches).toLocaleString()}局)</option>`
  );
  queueOptions.push(`<option value="">全部队列 · All Queues</option>`);
  queueSel.innerHTML = queueOptions.join("");

  const metaSel = document.getElementById("meta-patch-select");
  const matchPatches = ov.match_patches || [];
  metaSel.innerHTML = matchPatches.length
    ? matchPatches.map((p) => `<option value="${esc(p)}">Patch ${esc(p)}</option>`).join("")
    : `<option value="">暂无对局版本</option>`;

  const codexSel = document.getElementById("codex-patch-select");
  const staticPatches = ov.static_patches || [];
  codexSel.innerHTML = staticPatches.length
    ? staticPatches.map((p) => `<option value="${esc(p)}">Patch ${esc(p)}</option>`).join("")
    : `<option value="">未同步静态数据</option>`;

  // Populate 1-click sample players
  const listEl = document.getElementById("sample-players-list");
  const samples = ov.sample_players || [];
  if (samples.length) {
    listEl.innerHTML = samples
      .map(
        (s) => `
      <button type="button" class="chip" data-rid="${esc(s.riot_id)}" data-plat="${esc(s.platform)}">
        ${esc(s.riot_id)} <span class="muted">(${esc(String(s.platform).toUpperCase())} · ${s.games}局)</span>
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
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  // Advisor controls
  document.getElementById("adv-picker-search").addEventListener("input", () => renderAdvisorPickerGrid());
  document.getElementById("adv-role-filter").addEventListener("change", () => runAdvisorQuery());
  document.getElementById("adv-sort-select").addEventListener("change", () => runAdvisorQuery());
  document.getElementById("adv-clear-btn").addEventListener("click", () => {
    state.advPicks = [];
    state.advBans = [];
    renderAdvisorDock();
    renderAdvisorPickerGrid();
    document.getElementById("advisor-result").innerHTML =
      `<div class="panel-card"><p class="muted">已清空阵容。请在上方点击 1–3 名英雄（或使用一键体验场景）。</p></div>`;
  });
  document.getElementById("adv-ban-mode-btn").addEventListener("click", (e) => {
    state.advBanMode = !state.advBanMode;
    e.currentTarget.classList.toggle("active", state.advBanMode);
    e.currentTarget.textContent = state.advBanMode ? "当前：Ban 选模式（点英雄加入禁用）" : "切换到 Ban 选模式";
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
  document.getElementById("tax-sort-select").addEventListener("change", () => loadTaxonomy(false));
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
  ["meta-queue-select", "meta-patch-select", "meta-sort-select", "meta-min-games", "meta-search"].forEach((id) => {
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

  // Modal close
  document.getElementById("modal-close").addEventListener("click", closeModal);
  document.getElementById("match-modal").addEventListener("click", (e) => {
    if (e.target.id === "match-modal") closeModal();
  });
}

function switchTab(tab) {
  state.activeTab = tab;
  document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
  document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${tab}`));

  if (tab === "advisor" && !state.advisorLoaded) {
    initAdvisor();
  }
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
}

/* --- TAB 1: Interactive 3-Man Squad Advisor --- */

async function initAdvisor() {
  if (state.advisorLoaded) return;
  state.advisorLoaded = true;
  try {
    const data = await fetchJson("advisor/champions");
    if (!data.available) {
      document.getElementById("advisor-result").innerHTML =
        `<div class="notice-box">当前环境尚未部署 <code>advisor_model.json</code>，请先运行离线研究流水线同步模型。</div>`;
      return;
    }
    state.advCatalog = data.champions || [];
    state.advById = {};
    for (const c of state.advCatalog) {
      state.advById[c.champion_id] = c;
    }
    state.advArchetypes = data.archetypes || [];

    const sub = document.getElementById("advisor-subtitle");
    if (sub) {
      sub.textContent = `Patch ${data.patch} · 基于 ${Number(data.n_matches).toLocaleString()} 局 / ${Number(data.n_squads).toLocaleString()} 支 3 人小队训练（M3c 细粒度机制 + 8×8 原型交互模型）。选择 1 人查蓝图、2 人补第 3 人、3 人做完整阵容诊断与单换优化。`;
    }

    // Populate role filter dropdown & picker pills
    const roleSel = document.getElementById("adv-role-filter");
    roleSel.innerHTML =
      `<option value="">补位原型：不限</option>` +
      state.advArchetypes
        .map((a) => `<option value="${esc(a.archetype_name)}">${esc(a.archetype_name)}</option>`)
        .join("");

    const pillsWrap = document.getElementById("adv-picker-arch-pills");
    pillsWrap.innerHTML =
      `<button type="button" class="filter-pill active" data-arch="">全部(${state.advCatalog.length})</button>` +
      state.advArchetypes
        .map(
          (a) =>
            `<button type="button" class="filter-pill" data-arch="${esc(a.archetype_name)}">${esc(a.archetype_name)}</button>`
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

    // Default showcase: pre-load Sett (875) + Jinx (222) if present so first visit is immediately rich!
    if (state.advById[875] && state.advById[222]) {
      state.advPicks = [875, 222];
    } else if (state.advCatalog.length >= 2) {
      state.advPicks = [state.advCatalog[0].champion_id, state.advCatalog[1].champion_id];
    }
    renderAdvisorDock();
    renderAdvisorPickerGrid();
    if (state.advPicks.length) {
      runAdvisorQuery();
    }
  } catch (err) {
    document.getElementById("advisor-result").innerHTML =
      `<div class="notice-box">阵容顾问初始化失败：${esc(err.message)}</div>`;
  }
}

function renderAdvisorDock() {
  const slotsEl = document.getElementById("adv-slots");
  let slotsHtml = "";
  for (let i = 0; i < 3; i++) {
    const cid = state.advPicks[i];
    if (cid && state.advById[cid]) {
      const c = state.advById[cid];
      slotsHtml += `
        <div class="squad-slot filled" data-slot-idx="${i}" title="点击移除 ${esc(c.name_zh)}">
          <img class="champ-icon" src="${esc(c.icon_url)}" alt="${esc(c.name_zh)}" />
          <div class="slot-info">
            <div class="slot-name">${esc(c.name_zh)} <span class="muted">(${esc(c.title_zh || c.name_en)})</span></div>
            <div class="slot-role">${esc(c.top1_archetype)} · 单卡 ${fmtPct(c.eb_win_rate)}</div>
          </div>
          <span class="slot-remove">×</span>
        </div>
      `;
    } else {
      slotsHtml += `
        <div class="squad-slot empty">
          <div class="slot-plus">+</div>
          <div class="slot-info">
            <div class="slot-name muted">位置 #${i + 1}</div>
            <div class="slot-role">点击下方英雄添加</div>
          </div>
        </div>
      `;
    }
  }
  slotsEl.innerHTML = slotsHtml;
  slotsEl.querySelectorAll(".squad-slot.filled").forEach((el) => {
    el.addEventListener("click", () => {
      const idx = Number(el.dataset.slotIdx);
      state.advPicks.splice(idx, 1);
      renderAdvisorDock();
      renderAdvisorPickerGrid();
      if (state.advPicks.length) runAdvisorQuery();
      else {
        document.getElementById("advisor-result").innerHTML =
          `<div class="panel-card"><p class="muted">请至少选择 1 名英雄以生成补位推荐或诊断。</p></div>`;
      }
    });
  });

  const bansEl = document.getElementById("adv-bans-list");
  if (!state.advBans.length) {
    bansEl.innerHTML = `<span class="muted" style="font-size:12px;">未添加排除英雄</span>`;
  } else {
    bansEl.innerHTML = state.advBans
      .map((cid) => {
        const c = state.advById[cid];
        return `<button type="button" class="chip ban-chip" data-ban-id="${cid}">✕ ${esc(c ? c.name_zh : cid)}</button>`;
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
      const hay = `${c.name_zh} ${c.title_zh} ${c.name_en} ${c.champion_key} ${c.top1_archetype}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  grid.innerHTML = filtered
    .map((c) => {
      const isPick = pickSet.has(c.champion_id);
      const isBan = banSet.has(c.champion_id);
      const cls = isPick ? "picked" : isBan ? "banned" : "";
      return `
        <button type="button" class="picker-item ${cls}" data-cid="${c.champion_id}" title="${esc(c.name_zh)} (${esc(c.title_zh)}) · ${esc(c.top1_archetype)}">
          <img src="${esc(c.icon_url)}" alt="${esc(c.name_zh)}" loading="lazy" />
          <span>${esc(c.name_zh)}</span>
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
          // Replace 3rd slot when already 3 picked for fast exploration
          state.advBans = state.advBans.filter((x) => x !== cid);
          state.advPicks[2] = cid;
        }
      }
      renderAdvisorDock();
      renderAdvisorPickerGrid();
      if (state.advPicks.length) runAdvisorQuery();
      else {
        document.getElementById("advisor-result").innerHTML =
          `<div class="panel-card"><p class="muted">请至少选择 1 名英雄以生成补位推荐或诊断。</p></div>`;
      }
    });
  });
}

async function runAdvisorQuery() {
  if (!state.advPicks.length) return;
  const container = document.getElementById("advisor-result");
  const role = document.getElementById("adv-role-filter").value;
  const sort = document.getElementById("adv-sort-select").value;
  const qs = new URLSearchParams({
    picks: state.advPicks.join(","),
    sort,
    top: "15",
  });
  if (state.advBans.length) qs.set("bans", state.advBans.join(","));
  if (role) qs.set("role", role);

  try {
    const data = await fetchJson(`advisor/recommend?${qs.toString()}`);
    if (data.mode === "two_pick") renderTwoPickResult(data, container);
    else if (data.mode === "single") renderSinglePickResult(data, container);
    else if (data.mode === "three_pick") renderThreePickResult(data, container);
  } catch (err) {
    container.innerHTML = `<div class="notice-box">推荐计算失败：${esc(err.message)}</div>`;
  }
}

function renderTwoPickResult(data, container) {
  const diagHtml = (data.core_diagnosis || [])
    .map((d) => `<div class="diag-item"><span>•</span> ${esc(d)}</div>`)
    .join("");

  const recRows = (data.recommendations || [])
    .map((r, idx) => {
      const reasonsHtml = (r.reasons || []).map((x) => `<span class="reason-tag">${esc(x)}</span>`).join("");
      const evHtml = (r.pair_evidence || [])
        .slice(0, 1)
        .map(
          (e) =>
            `<span class="reason-tag ev">史证 ${esc(e.pair)} (${e.games}局 ${fmtSignedPct(e.eb_delta_win, 1)})</span>`
        )
        .join("");
      return `
        <tr>
          <td class="muted">${idx + 1}</td>
          <td>${gradeBadge(r.grade)}</td>
          <td>
            <div class="entity-cell">
              <img class="champ-icon sm" src="${esc(r.icon_url)}" alt="${esc(r.name_zh)}" />
              <div>
                <div style="font-weight:600;color:var(--gold-bright);">${esc(r.name_zh)}</div>
                <div class="entity-sub">${esc(r.title_zh || r.name_en)} · ${esc(r.top1_archetype)}</div>
              </div>
            </div>
          </td>
          <td class="num">${fmtPct(r.solo_win_rate)}</td>
          <td class="num good">${fmtPct(r.predicted_win_rate)}</td>
          <td class="num ${r.excess_synergy_win >= 0 ? "good" : "bad"}">${fmtSignedPct(r.excess_synergy_win)}</td>
          <td class="num">#${Number(r.predicted_placement).toFixed(2)}</td>
          <td><div class="tag-wrap">${reasonsHtml}${evHtml}</div></td>
          <td class="num"><button type="button" class="chip add-third-btn" data-cid="${r.champion_id}">加入诊断</button></td>
        </tr>
      `;
    })
    .join("");

  const avoidRows = (data.avoid_candidates || [])
    .map(
      (a) => `
      <tr>
        <td>
          <div class="entity-cell">
            <img class="champ-icon sm" src="${esc(a.icon_url)}" alt="" />
            <div>
              <div style="font-weight:600;">${esc(a.name_zh)}</div>
              <div class="entity-sub">${esc(a.top1_archetype)}</div>
            </div>
          </div>
        </td>
        <td class="num">${fmtPct(a.predicted_win_rate)}</td>
        <td class="num bad">${fmtSignedPct(a.excess_synergy_win)}</td>
        <td class="bad" style="font-size:12px;">${esc((a.warnings || []).join("；") || "阵容结构重叠或短板明显")}</td>
      </tr>
    `
    )
    .join("");

  container.innerHTML = `
    <div class="panel-card">
      <div class="panel-header">
        <div>
          <h2>当前 2 人核心缺口诊断 · Tactical Gap Diagnosis</h2>
          <p class="muted">基于 48 维细粒度机制特征与 8×8 实证原型矩阵自动生成补位方向</p>
        </div>
      </div>
      <div class="diag-box">${diagHtml}</div>
    </div>

    <div class="panel-card">
      <div class="panel-header">
        <div>
          <h2>推荐第 3 人补位 Top ${data.recommendations.length}</h2>
          <p class="muted">点击任意推荐英雄右侧「加入诊断」可立即查看完整 3 人阵容 9 维战术归因</p>
        </div>
      </div>
      <div class="table-wrap">
        <table class="data-table">
          <thead>
            <tr>
              <th>#</th>
              <th>评级</th>
              <th>推荐英雄 / 实证原型</th>
              <th class="num">单卡 Top3</th>
              <th class="num">预测总 Top3</th>
              <th class="num">机制/原型超额</th>
              <th class="num">预测均名次</th>
              <th>核心补齐理由</th>
              <th class="num">操作</th>
            </tr>
          </thead>
          <tbody>${recRows}</tbody>
        </table>
      </div>
    </div>

    <div class="panel-card">
      <div class="panel-header">
        <div>
          <h2>避坑警示 · Anti-Synergy Warnings</h2>
          <p class="muted">机制与原型负协同最明显的候选第 3 人（例如双软辅惩罚、双射核重叠或全脆皮无前排）</p>
        </div>
      </div>
      <div class="table-wrap">
        <table class="data-table">
          <thead>
            <tr>
              <th>英雄 / 原型</th>
              <th class="num">预测总 Top3</th>
              <th class="num">机制/原型超额</th>
              <th>冲突警示原因</th>
            </tr>
          </thead>
          <tbody>${avoidRows}</tbody>
        </table>
      </div>
    </div>
  `;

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
  const bpHtml = (data.blueprints || [])
    .map((bp) => {
      const memIds = bp.members.map((m) => m.champion_id).join(",");
      const memHtml = bp.members
        .map(
          (m) => `
        <div class="bp-member">
          <img class="champ-icon sm" src="${esc(m.icon_url)}" alt="${esc(m.name_zh)}" />
          <div>
            <div style="font-weight:600;font-size:13px;">${esc(m.name_zh)}</div>
            <div class="entity-sub">${esc(m.top1_archetype)}</div>
          </div>
        </div>
      `
        )
        .join("");
      const reasons = (bp.summary_reasons || []).map((x) => `<span class="reason-tag">${esc(x)}</span>`).join("");
      return `
        <div class="blueprint-card" data-bp-ids="${memIds}" title="点击载入完整 3 人阵容诊断">
          <div class="bp-top">
            ${gradeBadge(bp.grade)}
            <div class="bp-metrics">
              <strong class="good">${fmtPct(bp.predicted_win_rate)}</strong>
              <span class="muted">Top3</span>
              <span class="${bp.excess_synergy_win >= 0 ? "good" : "bad"}">(${fmtSignedPct(bp.excess_synergy_win)})</span>
              <span class="muted">· 均名次 #${Number(bp.predicted_placement).toFixed(2)}</span>
            </div>
          </div>
          <div class="bp-members">${memHtml}</div>
          <div class="tag-wrap" style="margin-top:8px;">${reasons}</div>
        </div>
      `;
    })
    .join("");

  const pRows = (data.best_partners || [])
    .map(
      (pr, idx) => `
      <tr>
        <td class="muted">${idx + 1}</td>
        <td>
          <div class="entity-cell">
            <img class="champ-icon sm" src="${esc(pr.icon_url)}" alt="" />
            <div>
              <div style="font-weight:600;color:var(--gold-bright);">${esc(pr.name_zh)}</div>
              <div class="entity-sub">${esc(pr.title_zh || "")} · ${esc(pr.top1_archetype)}</div>
            </div>
          </div>
        </td>
        <td class="num">${fmtPct(pr.solo_win_rate)}</td>
        <td class="num good">${fmtPct(pr.expected_3man_win_rate)}</td>
        <td class="num ${pr.expected_synergy_win >= 0 ? "good" : "bad"}">${fmtSignedPct(pr.expected_synergy_win)}</td>
        <td class="num ${pr.archetype_pair_excess >= 0 ? "good" : "bad"}">${fmtSignedPct(pr.archetype_pair_excess)}</td>
        <td class="num"><button type="button" class="chip add-partner-btn" data-cid="${pr.champion_id}">选为 2 号位</button></td>
      </tr>
    `
    )
    .join("");

  container.innerHTML = `
    <div class="panel-card">
      <div class="panel-header">
        <div>
          <h2>以 ${esc(data.anchor.name_zh)} 为核心的 3 人成型蓝图 · Complete 3-Man Blueprints</h2>
          <p class="muted">涵盖多种不同宏观原型组合；点击任意蓝图卡片即可直接载入 3 人完整诊断面板</p>
        </div>
      </div>
      <div class="blueprint-grid">${bpHtml}</div>
    </div>

    <div class="panel-card">
      <div class="panel-header">
        <div>
          <h2>最佳 2 号位搭档 Top ${(data.best_partners || []).length}</h2>
          <p class="muted">综合评估该搭档在不同第 3 人补位下的 3 人期望胜率与原型配对超额增益</p>
        </div>
      </div>
      <div class="table-wrap">
        <table class="data-table">
          <thead>
            <tr>
              <th>#</th>
              <th>搭档英雄 / 原型</th>
              <th class="num">单卡 Top3</th>
              <th class="num">3人期望 Top3</th>
              <th class="num">期望协同增量</th>
              <th class="num">原型配对历史超额</th>
              <th class="num">操作</th>
            </tr>
          </thead>
          <tbody>${pRows}</tbody>
        </table>
      </div>
    </div>
  `;

  container.querySelectorAll(".blueprint-card").forEach((card) => {
    card.addEventListener("click", () => {
      const ids = card.dataset.bpIds.split(",").map(Number);
      state.advPicks = ids;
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
          <div class="axis-label">${esc(a.axis)}</div>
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
            <h2>单人替换优化建议 · 1-Swap Upgrades</h2>
            <p class="muted">点击「一键替换」可直接将阵容升级并实时重算 9 维归因</p>
          </div>
        </div>
        <div class="table-wrap">
          <table class="data-table">
            <thead>
              <tr>
                <th>换下</th>
                <th>换上</th>
                <th class="num">新预测 Top3</th>
                <th class="num">胜率净增</th>
                <th>主要改善维度</th>
                <th class="num">操作</th>
              </tr>
            </thead>
            <tbody>
              ${data.swaps
                .map(
                  (sw) => `
                <tr>
                  <td>
                    <div class="entity-cell">
                      <img class="champ-icon sm" src="${esc(sw.replace_out.icon_url)}" alt="" />
                      <span>${esc(sw.replace_out.name_zh)}</span>
                    </div>
                  </td>
                  <td>
                    <div class="entity-cell">
                      <img class="champ-icon sm" src="${esc(sw.replace_in.icon_url)}" alt="" />
                      <div>
                        <div style="font-weight:600;color:var(--gold-bright);">${esc(sw.replace_in.name_zh)}</div>
                        <div class="entity-sub">${esc(sw.replace_in.top1_archetype)}</div>
                      </div>
                    </div>
                  </td>
                  <td class="num good">${fmtPct(sw.new_predicted_win_rate)}</td>
                  <td class="num good">${fmtSignedPct(sw.delta_win_rate)}</td>
                  <td><div class="tag-wrap">${(sw.reasons || []).map((x) => `<span class="reason-tag">${esc(x)}</span>`).join("")}</div></td>
                  <td class="num"><button type="button" class="chip apply-swap-btn" data-out="${sw.replace_out.champion_id}" data-in="${sw.replace_in.champion_id}">一键替换</button></td>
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
        <div class="panel-header">
          <div>
            <h2>队内历史双人协同证据（万局样本 ≥ 10 局）</h2>
          </div>
        </div>
        <div class="table-wrap">
          <table class="data-table">
            <thead>
              <tr>
                <th>双人组合</th>
                <th class="num">同队场次</th>
                <th class="num">实际 Top3</th>
                <th class="num">M0 期望 Top3</th>
                <th class="num">EB 超额胜率</th>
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
            <h2 style="margin:0;color:var(--gold-bright);">${data.picked.map((p) => esc(p.name_zh)).join(" + ")}</h2>
            <p class="muted" style="margin-top:3px;">${data.picked.map((p) => esc(p.top1_archetype)).join(" / ")}</p>
          </div>
        </div>
        <div class="summary-stats">
          <div class="summary-stat"><strong class="good">${fmtPct(ev.predicted_win_rate)}</strong><span>预测 Top3 胜率</span></div>
          <div class="summary-stat"><strong>${fmtPct(ev.m0_expected_win_rate)}</strong><span>M0 单卡期望</span></div>
          <div class="summary-stat"><strong class="${ev.excess_synergy_win >= 0 ? "good" : "bad"}">${fmtSignedPct(ev.excess_synergy_win)}</strong><span>机制+原型超额</span></div>
          <div class="summary-stat"><strong>#${Number(ev.predicted_placement).toFixed(2)}</strong><span>预测平均名次</span></div>
        </div>
      </div>
      <div class="tag-wrap" style="margin-top:12px;">${strHtml}${warnHtml}</div>
    </div>

    <div class="panel-card">
      <div class="panel-header">
        <div>
          <h2>9 维战术协同归因拆解 · Tactical Attribution (相对 M0 单卡基线)</h2>
          <p class="muted">绿色向右表示该维度带来正向协同加分，红色向左表示结构短板或冲突扣分</p>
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
  const sort = document.getElementById("tax-sort-select").value;
  const search = document.getElementById("tax-search").value.trim();
  const qs = new URLSearchParams({ sort });
  if (arch) qs.set("archetype", arch);
  if (state.taxMechFilter) qs.set("mechanic", state.taxMechFilter);
  if (search) qs.set("search", search);

  try {
    const data = await fetchJson(`taxonomy?${qs.toString()}`);
    if (!data.available) {
      document.getElementById("tax-tbody").innerHTML =
        `<tr><td colspan="8" class="muted">尚未加载实证定位图谱数据。</td></tr>`;
      return;
    }

    if (initial) {
      // Render 8 archetype cards
      const grid = document.getElementById("tax-archetypes-grid");
      const sel = document.getElementById("tax-arch-select");
      sel.innerHTML =
        `<option value="">全部实证原型</option>` +
        (data.archetypes || [])
          .map((a) => `<option value="${esc(a.archetype_name)}">${esc(a.archetype_name)}</option>`)
          .join("");

      grid.innerHTML = (data.archetypes || [])
        .map(
          (a) => `
        <div class="arch-card" data-arch="${esc(a.archetype_name)}" title="点击筛选该原型英雄">
          <div class="arch-card-top">
            <strong>${esc(a.archetype_name)}</strong>
            <span class="arch-share">${fmtPct(a.soft_weight_share)}</span>
          </div>
          <div class="arch-card-stats">
            <span>Top3 <strong>${fmtPct(a.win_rate)}</strong></span>
            <span>均名次 <strong>#${Number(a.avg_placement).toFixed(2)}</strong></span>
          </div>
          <div class="arch-card-meta">${esc(a.top_features)}</div>
          <div class="arch-card-reps">代表：${esc(a.representative_champions)}</div>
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

      // Render 8x8 archetype pairs highlights
      const pairEl = document.getElementById("tax-pair-matrix");
      const renderPairList = (list, isGood) =>
        (list || [])
          .map(
            (p) => `
          <div class="mini-row">
            <span>${esc(p.archetype_1_name)} + ${esc(p.archetype_2_name)}</span>
            <strong class="${isGood ? "good" : "bad"}">${fmtSignedPct(p.eb_excess_win)} <span class="muted" style="font-weight:400;">(Z=${Number(p.z_score_excess_win).toFixed(1)})</span></strong>
          </div>
        `
          )
          .join("");
      pairEl.innerHTML = `
        <div class="mini-section-title good">正向互补 Top 8</div>
        ${renderPairList(data.top_archetype_pairs, true)}
        <div class="mini-section-title bad" style="margin-top:12px;">冲突/重复惩罚 Top 6</div>
        ${renderPairList(data.worst_archetype_pairs, false)}
      `;

      // Render 3-man macro triplets
      const tripEl = document.getElementById("tax-triplets-box");
      const renderTripList = (list, isGood) =>
        (list || [])
          .map(
            (t) => `
          <div class="mini-row">
            <div>
              <div>${esc(t.triplet_label)}</div>
              <div class="entity-sub">${t.squads}队 · 示例: ${esc(t.example_comps)}</div>
            </div>
            <strong class="${isGood ? "good" : "bad"}">${fmtSignedPct(t.eb_excess_win)}</strong>
          </div>
        `
          )
          .join("");
      tripEl.innerHTML = `
        <div class="mini-section-title good">最强正向宏观结构 Top 8</div>
        ${renderTripList(data.top_triplets, true)}
        <div class="mini-section-title bad" style="margin-top:12px;">最差负协同宏观结构 Top 6</div>
        ${renderTripList(data.worst_triplets, false)}
      `;
    }

    const champs = data.champions || [];
    document.getElementById("tax-count").textContent = `Patch ${data.patch} · 匹配 ${champs.length} 名英雄`;
    const tbody = document.getElementById("tax-tbody");
    if (!champs.length) {
      tbody.innerHTML = `<tr><td colspan="8" class="muted">当前筛选条件下无匹配英雄。</td></tr>`;
      return;
    }

    tbody.innerHTML = champs
      .map((c) => {
        const badges = (c.mechanic_badges || [])
          .map((b) => `<span class="mech-badge">${esc(b)}</span>`)
          .join("");
        const entPct = Math.min(100, Math.round(Number(c.polymorphism_entropy || 0) * 100));
        return `
          <tr>
            <td>
              <div class="entity-cell">
                <img class="champ-icon sm" src="${esc(c.icon_url)}" alt="${esc(c.name_zh)}" loading="lazy" />
                <div>
                  <div style="font-weight:600;color:var(--gold-bright);">${esc(c.name_zh)} ${c.title_zh ? `<span class="muted" style="font-weight:400;">(${esc(c.title_zh)})</span>` : ""}</div>
                  <div class="entity-sub">${esc(c.name_en)} · ${esc(c.attack_type)} / ${esc(c.damage_type)}</div>
                </div>
              </div>
            </td>
            <td><span class="sub-pill">${esc(c.official_subclass)}</span></td>
            <td>
              <div style="font-weight:600;">${esc(c.top1_archetype)} <span class="muted">(${Math.round(c.top1_prob * 100)}%)</span></div>
              ${c.top2_prob >= 0.15 ? `<div class="entity-sub">次流派: ${esc(c.top2_archetype)} (${Math.round(c.top2_prob * 100)}%)</div>` : ""}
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
  } catch (err) {
    document.getElementById("tax-tbody").innerHTML =
      `<tr><td colspan="8" class="bad">图谱加载失败：${esc(err.message)}</td></tr>`;
  }
}

/* --- TAB 3: Champions, Duo Cores & 3-Man Comps --- */

async function loadChampions() {
  const tbody = document.getElementById("champions-tbody");
  const patch = document.getElementById("meta-patch-select").value;
  const queueId = document.getElementById("meta-queue-select").value;
  const sort = document.getElementById("meta-sort-select").value;
  const minGames = document.getElementById("meta-min-games").value || "1";
  const search = document.getElementById("meta-search").value.trim();

  const qs = new URLSearchParams({ patch, sort, min_games: minGames, search });
  if (queueId) qs.set("queue_id", queueId);

  try {
    const data = await fetchJson(`champions?${qs.toString()}`);
    const cutoff = data.top_half_cutoff || (data.team_size === 3 ? 3 : 4);
    const thWin = document.getElementById("th-win-rate");
    if (thWin) thWin.textContent = `胜率 (前${cutoff})`;
    const items = data.items || [];
    if (!items.length) {
      tbody.innerHTML = `<tr><td colspan="10" class="muted">当前筛选条件下暂无英雄数据。</td></tr>`;
      return;
    }
    const goodPlace = cutoff === 3 ? 3.3 : 3.8;
    const badPlace = cutoff === 3 ? 3.8 : 5.0;
    tbody.innerHTML = items
      .map(
        (c, idx) => `
      <tr>
        <td class="muted">${idx + 1}</td>
        <td>
          <div class="entity-cell">
            <img class="champ-icon sm" src="${esc(c.icon_url)}" alt="${esc(c.name_zh)}" loading="lazy" />
            <div>
              <div style="font-weight:600;color:var(--gold-bright);">${esc(c.name_zh)}</div>
              <div class="entity-sub">${esc(c.title_zh || c.name_en)}</div>
            </div>
          </div>
        </td>
        <td><span class="sub-pill">${esc(c.top1_archetype || c.official_subclass || "—")}</span></td>
        <td class="num">${c.games}</td>
        <td class="num ${c.avg_placement <= goodPlace ? "good" : c.avg_placement >= badPlace ? "bad" : ""}">#${Number(c.avg_placement).toFixed(2)}</td>
        <td class="num ${(c.win_rate ?? c.top4_rate) >= 0.53 ? "good" : ""}">${fmtPct(c.win_rate ?? c.top4_rate)}</td>
        <td class="num ${c.top1_rate >= 0.19 ? "warn" : ""}">${fmtPct(c.top1_rate)}</td>
        <td class="num">${fmtPct(c.ban_rate)}</td>
        <td class="num">${c.avg_kills} / ${c.avg_deaths} / ${c.avg_assists}</td>
        <td class="num">${Number(c.avg_dpm ?? c.avg_damage).toLocaleString()}</td>
      </tr>
    `
      )
      .join("");
  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="10" class="bad">加载失败：${esc(err.message)}</td></tr>`;
  }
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
      tbody.innerHTML = `<tr><td colspan="7" class="muted">暂无双人协同核心数据。</td></tr>`;
      return;
    }
    tbody.innerHTML = items
      .map(
        (d, idx) => `
      <tr>
        <td class="muted">${idx + 1}</td>
        <td>
          <div class="entity-cell">
            <img class="champ-icon sm" src="${esc(d.icon_1_url)}" alt="" loading="lazy" />
            <img class="champ-icon sm" src="${esc(d.icon_2_url)}" alt="" loading="lazy" />
            <div style="font-weight:600;color:var(--gold-bright);">${esc(d.champ_1_zh)} + ${esc(d.champ_2_zh)}</div>
          </div>
        </td>
        <td class="num">${d.games}</td>
        <td class="num ${d.avg_placement <= 3.2 ? "good" : ""}">#${Number(d.avg_placement).toFixed(2)}</td>
        <td class="num">${fmtPct(d.win_rate ?? d.top4_rate)}</td>
        <td class="num">${fmtPct(d.top1_rate)}</td>
        <td class="num">${Number(d.avg_team_damage).toLocaleString()}</td>
      </tr>
    `
      )
      .join("");
  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="7" class="bad">加载失败：${esc(err.message)}</td></tr>`;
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
      tbody.innerHTML = `<tr><td colspan="8" class="muted">暂无完整阵容数据。</td></tr>`;
      return;
    }
    tbody.innerHTML = items
      .map((c, idx) => {
        const imgs = (c.members || [])
          .map((m) => `<img class="champ-icon sm" src="${esc(m.icon_url)}" alt="${esc(m.name_zh)}" title="${esc(m.name_zh)}" loading="lazy" />`)
          .join("");
        const names = (c.members || []).map((m) => m.name_zh).join(" + ");
        return `
      <tr>
        <td class="muted">${idx + 1}</td>
        <td>
          <div class="entity-cell">
            ${imgs}
            <div style="font-weight:600;color:var(--gold-bright);">${esc(names)}</div>
          </div>
        </td>
        <td class="num">${c.team_size}人队</td>
        <td class="num">${c.games}</td>
        <td class="num ${c.avg_placement <= 3.2 ? "good" : ""}">#${Number(c.avg_placement).toFixed(2)}</td>
        <td class="num">${fmtPct(c.win_rate)}</td>
        <td class="num">${fmtPct(c.top1_rate)}</td>
        <td class="num">${Number(c.avg_team_damage).toLocaleString()}</td>
      </tr>
    `;
      })
      .join("");
  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="8" class="bad">加载失败：${esc(err.message)}</td></tr>`;
  }
}

/* --- TAB 4: Personal Match Review --- */

async function runPlayerSearch(riotId, platform, mode = "auto") {
  const container = document.getElementById("player-result");
  const btn = document.getElementById("search-submit-btn");
  container.classList.remove("hidden");
  container.innerHTML = `<div class="panel-card"><p class="muted">正在查询 ${esc(riotId)} (${esc(platform.toUpperCase())}) 的斗魂竞技场对局记录...</p></div>`;
  btn.disabled = true;

  try {
    const qs = new URLSearchParams({ riot_id: riotId, platform, mode });
    const data = await fetchJson(`players/search?${qs.toString()}`);
    renderPlayerResult(data);
  } catch (err) {
    container.innerHTML = `<div class="notice-box">查询失败：${esc(err.message)}</div>`;
  } finally {
    btn.disabled = false;
  }
}

function renderPlayerResult(data) {
  const container = document.getElementById("player-result");
  const sum = data.summary || {};
  const sourceLabel =
    data.source === "riot_live"
      ? "Riot Live API"
      : data.source === "local_cache"
      ? "本地索引库 · Local Index"
      : "回退模式";

  let html = `
    <div class="player-summary">
      <div>
        <h2 style="margin:0;color:var(--gold-bright);">
          ${esc(data.riot_id)}
          <span class="source-badge">${esc(data.platform.toUpperCase())} · ${esc(sourceLabel)}</span>
        </h2>
        <p class="muted" style="margin-top:4px;">点击下方任意对局卡片查看完整小队与全员复盘面板</p>
      </div>
      <div class="summary-stats">
        <div class="summary-stat"><strong>${sum.games ?? 0}</strong><span>近期斗魂场次</span></div>
        <div class="summary-stat"><strong>${sum.avg_placement ? "#" + sum.avg_placement : "—"}</strong><span>平均名次</span></div>
        <div class="summary-stat"><strong>${fmtPct(sum.win_rate ?? sum.top4_rate)}</strong><span>胜率 (${sum.win_count ?? sum.top4_count ?? 0}/${sum.games ?? 0})</span></div>
        <div class="summary-stat"><strong>${sum.top1_count ?? 0}</strong><span>吃鸡次数 (#1)</span></div>
      </div>
    </div>
  `;

  if (data.notice) {
    html += `<div class="notice-box">${esc(data.notice)}</div>`;
  }

  const matches = data.matches || [];
  if (!matches.length) {
    html += `<div class="panel-card"><p class="muted">暂无可展示的斗魂竞技场对局。</p></div>`;
    container.innerHTML = html;
    return;
  }

  for (const m of matches) {
    const p = m.player;
    const cutoff = m.top_half_cutoff || (p.team_size === 3 ? 3 : 4);
    const pCls = placementClass(p.placement, cutoff);
    const modeTag = p.team_size === 3 ? "3×6" : "2×8";
    const matesText =
      p.teammates && p.teammates.length
        ? p.teammates.map((t) => t.name_zh).join(" + ")
        : p.partner_name_zh || "—";
    const augHtml = (p.augments || [])
      .map(
        (a) => `
      <span class="aug-chip ${esc(a.rarity)}" title="${esc(a.name_zh)} (${esc(a.rarity_zh)}): ${esc(a.desc_zh)}">
        ${a.icon_url ? `<img src="${esc(a.icon_url)}" alt="" onerror="this.style.display='none'" />` : ""}
        ${esc(a.name_zh)}
      </span>`
      )
      .join("");

    const itemHtml = (p.items || [])
      .map(
        (it) => `
      <img
        class="item-icon ${it.item_category === "prismatic" ? "prismatic" : ""}"
        src="${esc(it.icon_url)}"
        alt="${esc(it.name_zh)}"
        title="${esc(it.name_zh)} (${it.price_total}G): ${esc(it.description_plain)}"
        onerror="this.style.opacity='0.25'"
      />`
      )
      .join("");

    html += `
      <div class="match-card ${pCls}" data-match-id="${esc(m.match_id)}">
        <div>
          <div class="place-badge">${esc(placementLabel(p.placement, cutoff))}</div>
          <div class="place-sub">${modeTag} · Patch ${esc(m.patch)} · ${fmtDuration(m.game_duration_sec)}</div>
          <div class="place-sub">${esc(fmtDate(m.game_start_utc))}</div>
        </div>

        <div class="entity-cell">
          <img class="champ-icon" src="${esc(p.champion_icon_url)}" alt="${esc(p.champion_name_zh)}" />
          <div>
            <div style="font-weight:700;color:var(--gold-bright);">${esc(p.champion_name_zh)}</div>
            <div class="entity-sub">队友: ${esc(matesText)}</div>
          </div>
        </div>

        <div class="loadout-row">
          <div class="aug-strip">${augHtml || '<span class="muted">无海克斯记录</span>'}</div>
          <div class="item-strip">${itemHtml}</div>
        </div>

        <div class="match-kda">
          <strong>${p.kills} / ${p.deaths} / ${p.assists}</strong>
          <div class="entity-sub">伤害 ${Number(p.damage_to_champions).toLocaleString()}</div>
          <div class="entity-sub">承伤 ${Number(p.damage_taken).toLocaleString()}</div>
        </div>
      </div>
    `;
  }

  container.innerHTML = html;
  container.querySelectorAll(".match-card").forEach((card) => {
    card.addEventListener("click", () => openMatchModal(card.dataset.matchId));
  });
}

async function openMatchModal(matchId) {
  const modal = document.getElementById("match-modal");
  const body = document.getElementById("modal-body");
  document.getElementById("modal-title").textContent = `对局复盘 · ${matchId}`;
  document.getElementById("modal-subtitle").textContent = "加载完整全员对局数据...";
  body.innerHTML = `<p class="muted">加载中...</p>`;
  modal.classList.remove("hidden");

  try {
    const detail = await fetchJson(`matches/${encodeURIComponent(matchId)}`);
    const cutoff = detail.top_half_cutoff || (detail.team_size === 3 ? 3 : 4);
    document.getElementById("modal-subtitle").textContent =
      `${detail.queue_label || "Queue " + detail.queue_id} · ${String(detail.platform).toUpperCase()} · Patch ${detail.patch} · 时长 ${fmtDuration(detail.game_duration_sec)} · ${detail.participant_count} 人 (${detail.subteam_count || 6} 队)`;

    let html = "";
    if (detail.bans && detail.bans.length) {
      const banImgs = detail.bans
        .map((b) => `<img src="${esc(b.icon_url)}" title="Ban: ${esc(b.name_zh)}" alt="${esc(b.name_zh)}" />`)
        .join("");
      html += `<div class="ban-strip"><span>本局禁用 (${detail.bans.length}):</span> ${banImgs}</div>`;
    }

    for (const st of detail.subteams || []) {
      const membersHtml = (st.members || [])
        .map((m) => {
          const augs = (m.augments || [])
            .map(
              (a) =>
                `<span class="aug-chip ${esc(a.rarity)}" title="${esc(a.desc_zh)}">${esc(a.name_zh)}</span>`
            )
            .join("");
          const items = (m.items || [])
            .map(
              (it) =>
                `<img class="item-icon ${it.item_category === "prismatic" ? "prismatic" : ""}" src="${esc(it.icon_url)}" title="${esc(it.name_zh)}" alt="" />`
            )
            .join("");
          return `
            <div class="subteam-member">
              <div class="entity-cell">
                <img class="champ-icon sm" src="${esc(m.champion_icon_url)}" alt="" />
                <div>
                  <div style="font-weight:600;">${esc(m.champion_name_zh)}</div>
                  <div class="entity-sub">${esc(m.riot_id)}</div>
                </div>
              </div>
              <div class="loadout-row">
                <div class="aug-strip">${augs}</div>
                <div class="item-strip">${items}</div>
              </div>
              <div class="match-kda">
                <strong>${m.kills}/${m.deaths}/${m.assists}</strong>
                <div class="entity-sub">伤害 ${Number(m.damage_to_champions).toLocaleString()}</div>
              </div>
            </div>
          `;
        })
        .join("");

      html += `
        <div class="subteam-box ${st.is_top1 ? "top1" : ""}">
          <div class="subteam-header">${esc(placementLabel(st.placement, cutoff))} · 小队 #${st.subteam_id} (${(st.members || []).length}人)</div>
          ${membersHtml}
        </div>
      `;
    }

    body.innerHTML = html;
  } catch (err) {
    body.innerHTML = `<div class="notice-box">无法加载对局详情：${esc(err.message)}</div>`;
  }
}

function closeModal() {
  document.getElementById("match-modal").classList.add("hidden");
}

/* --- TAB 5: Arena Codex (Strictly Encyclopedia Only) --- */

async function loadCodex() {
  const grid = document.getElementById("codex-grid");
  const countEl = document.getElementById("codex-count");
  const patch = document.getElementById("codex-patch-select").value;

  try {
    if (state.codexMode === "augments") {
      const search = document.getElementById("codex-aug-search").value.trim();
      const qs = new URLSearchParams({
        patch,
        rarity: state.codexRarity,
        arena_only: "true",
        search,
      });
      const data = await fetchJson(`codex/augments?${qs.toString()}`);
      const items = data.items || [];
      countEl.textContent = `Patch ${data.patch} · 共 ${items.length} 条斗魂海克斯强化`;
      grid.innerHTML = items
        .map(
          (a) => `
        <div class="codex-card ${esc(a.rarity)}">
          <img class="codex-icon" src="${esc(a.icon_url)}" alt="" onerror="this.style.opacity='0.2'" />
          <div>
            <div class="codex-title">${esc(a.name_zh)}</div>
            <div class="codex-meta">${esc(a.rarity_zh)} · ${esc(a.name_en)} · #${a.augment_id}</div>
            <div class="codex-desc" title="${esc(a.desc_zh)}">${esc(a.desc_zh || "暂无详细描述")}</div>
          </div>
        </div>
      `
        )
        .join("");
    } else {
      const search = document.getElementById("codex-item-search").value.trim();
      const qs = new URLSearchParams({
        patch,
        category: state.codexItemCat,
        search,
      });
      const data = await fetchJson(`codex/items?${qs.toString()}`);
      const items = data.items || [];
      countEl.textContent = `Patch ${data.patch} · 共 ${items.length} 件装备`;
      grid.innerHTML = items
        .map(
          (it) => `
        <div class="codex-card ${esc(it.item_category)}">
          <img class="codex-icon" src="${esc(it.icon_url)}" alt="" onerror="this.style.opacity='0.2'" />
          <div>
            <div class="codex-title">${esc(it.name_zh)}</div>
            <div class="codex-meta">${it.price_total}G · ${esc(it.name_en)} · #${it.item_id}</div>
            <div class="codex-desc" title="${esc(it.description_plain)}">${esc(it.description_plain || "暂无详细描述")}</div>
          </div>
        </div>
      `
        )
        .join("");
    }
  } catch (err) {
    grid.innerHTML = `<div class="notice-box">图鉴加载失败：${esc(err.message)}</div>`;
  }
}

document.addEventListener("DOMContentLoaded", init);
