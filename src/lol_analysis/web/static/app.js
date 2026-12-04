/* Subpath-safe frontend client (works identically at `/` and `/lol-arena/`) */

const state = {
  overview: null,
  activeTab: "review",
  codexMode: "augments",
  codexRarity: "",
  codexItemCat: "prismatic",
  metaLoaded: false,
  codexLoaded: false,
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
}

function renderOverview(ov) {
  const t = ov.totals || {};
  document.getElementById("kpi-matches").textContent = t.total_matches ?? 0;
  document.getElementById("kpi-players").textContent = t.unique_players ?? 0;
  document.getElementById("kpi-champions").textContent = t.champions_cataloged ?? 0;
  document.getElementById("kpi-codex").textContent = `${t.augments_cataloged ?? 0} / ${t.arena_items_cataloged ?? 0}`;

  // Populate queue & patch selectors
  const queueSel = document.getElementById("meta-queue-select");
  const queues = ov.available_queues || [];
  const queueOptions = queues.map(
    (q) => `<option value="${q.queue_id}">${esc(q.label)} (${q.total_matches}局)</option>`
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

  // Populate 1-click sample players from local index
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

  document.getElementById("player-search-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const rid = document.getElementById("riot-id-input").value.trim();
    const plat = document.getElementById("platform-select").value;
    if (rid) runPlayerSearch(rid, plat, "auto");
  });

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

/* --- TAB 1: Personal Match Review --- */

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
    const matesText = (p.teammates && p.teammates.length)
      ? p.teammates.map((t) => t.name_zh).join(" + ")
      : (p.partner_name_zh || "—");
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
      `${detail.queue_label || ("Queue " + detail.queue_id)} · ${String(detail.platform).toUpperCase()} · Patch ${detail.patch} · 时长 ${fmtDuration(detail.game_duration_sec)} · ${detail.participant_count} 人 (${detail.subteam_count || 6} 队)`;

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

/* --- TAB 2: Champions, Duo Cores & 3-Man Comps --- */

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
      tbody.innerHTML = `<tr><td colspan="9" class="muted">当前筛选条件下暂无英雄数据。</td></tr>`;
      return;
    }
    const goodPlace = cutoff === 3 ? 3.2 : 3.8;
    const badPlace = cutoff === 3 ? 4.2 : 5.0;
    tbody.innerHTML = items
      .map(
        (c, idx) => `
      <tr>
        <td class="muted">${idx + 1}</td>
        <td>
          <div class="entity-cell">
            <img class="champ-icon sm" src="${esc(c.icon_url)}" alt="${esc(c.name_zh)}" />
            <div>
              <div style="font-weight:600;color:var(--gold-bright);">${esc(c.name_zh)}</div>
              <div class="entity-sub">${esc(c.name_en)}</div>
            </div>
          </div>
        </td>
        <td class="num">${c.games}</td>
        <td class="num ${c.avg_placement <= goodPlace ? "good" : c.avg_placement >= badPlace ? "bad" : ""}">#${Number(c.avg_placement).toFixed(2)}</td>
        <td class="num ${(c.win_rate ?? c.top4_rate) >= 0.55 ? "good" : ""}">${fmtPct(c.win_rate ?? c.top4_rate)}</td>
        <td class="num ${c.top1_rate >= 0.2 ? "warn" : ""}">${fmtPct(c.top1_rate)}</td>
        <td class="num">${fmtPct(c.ban_rate)}</td>
        <td class="num">${c.avg_kills} / ${c.avg_deaths} / ${c.avg_assists}</td>
        <td class="num">${Number(c.avg_dpm ?? c.avg_damage).toLocaleString()}</td>
      </tr>
    `
      )
      .join("");
  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="9" class="bad">加载失败：${esc(err.message)}</td></tr>`;
  }
}

async function loadDuos() {
  const tbody = document.getElementById("duos-tbody");
  const patch = document.getElementById("meta-patch-select").value;
  const queueId = document.getElementById("meta-queue-select").value;
  const search = document.getElementById("duo-search").value.trim();
  const qs = new URLSearchParams({ patch, min_games: "1", search, limit: "50" });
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
            <img class="champ-icon sm" src="${esc(d.icon_1_url)}" alt="" />
            <img class="champ-icon sm" src="${esc(d.icon_2_url)}" alt="" />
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
  const qs = new URLSearchParams({ patch, min_games: "1", search, limit: "50" });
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
          .map((m) => `<img class="champ-icon sm" src="${esc(m.icon_url)}" alt="${esc(m.name_zh)}" title="${esc(m.name_zh)}" />`)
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

/* --- TAB 3: Arena Codex (Strictly Encyclopedia Only) --- */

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
