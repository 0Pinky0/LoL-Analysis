/* LoLalytics / OP.GG style Rich Floating Tooltip Engine & Tier-Tinted Augment Icon Renderer */

const STAT_SVGS = {
  // Orange Battle-Axe (Attack Damage)
  ad: `<svg class="tt-ico ico-ad" viewBox="0 0 16 16" aria-hidden="true"><path fill="currentColor" d="M12.6 1.8c1.1 1.4 1.3 3.4.4 5-.5.9-1.4 1.5-2.4 1.7l-1.1.2-5.4 5.4c-.4.4-1 .4-1.4 0s-.4-1 0-1.4l5.4-5.4.2-1.1c.2-1 .8-1.9 1.7-2.4.8-.5 1.9-.6 2.6-2zM4.2 3.2L6.8 5.8 5.5 7.1 2.9 4.5c-.5-.5-.5-1.1 0-1.5.4-.3 1-.2 1.3.2z"/></svg>`,
  // Blue/Indigo Arcane Spark (Ability Power)
  ap: `<svg class="tt-ico ico-ap" viewBox="0 0 16 16" aria-hidden="true"><path fill="currentColor" d="M8 1l1.7 4.3L14 7l-4.3 1.7L8 13l-1.7-4.3L2 7l4.3-1.7L8 1zm4.5 9.2l.8 2 2 .8-2 .8-.8 2-.8-2-2-.8 2-.8.8-2z"/></svg>`,
  // Green Heart (Health)
  hp: `<svg class="tt-ico ico-hp" viewBox="0 0 16 16" aria-hidden="true"><path fill="currentColor" d="M8 14s-5.5-3.4-6.7-6.7C.5 5 1.8 2.5 4.3 2.5c1.5 0 2.8.8 3.7 2 .9-1.2 2.2-2 3.7-2 2.5 0 3.8 2.5 3 4.8C13.5 10.6 8 14 8 14z"/></svg>`,
  // Amber Shield (Armor)
  armor: `<svg class="tt-ico ico-armor" viewBox="0 0 16 16" aria-hidden="true"><path fill="currentColor" d="M8 1.5L2.5 3.7v4.2c0 3.3 2.3 5.9 5.5 6.8 3.2-.9 5.5-3.5 5.5-6.8V3.7L8 1.5z"/></svg>`,
  // Violet Ward Shield (Magic Resist)
  mr: `<svg class="tt-ico ico-mr" viewBox="0 0 16 16" aria-hidden="true"><path fill="currentColor" d="M8 1.5a6.5 6.5 0 100 13 6.5 6.5 0 000-13zm0 2.1l3.6 2.1v4.6L8 12.4 4.4 10.3V5.7L8 3.6z"/></svg>`,
  // Gold Crossed Blades / Bolt (Attack Speed)
  as: `<svg class="tt-ico ico-as" viewBox="0 0 16 16" aria-hidden="true"><path fill="currentColor" d="M9.6 1L3 9h4.4l-1 6L13 7H8.6l1-6z"/></svg>`,
  // Crimson Starburst (Critical Strike)
  crit: `<svg class="tt-ico ico-crit" viewBox="0 0 16 16" aria-hidden="true"><path fill="currentColor" d="M8 1l1.9 3.6 4.1-.6-2.4 3.4L14 11l-4-.3L8 15l-2-4.3-4 .3 2.4-3.6L2 4l4.1.6L8 1z"/></svg>`,
  // Sky Wing (Movement Speed)
  ms: `<svg class="tt-ico ico-ms" viewBox="0 0 16 16" aria-hidden="true"><path fill="currentColor" d="M14.5 3.5c-3.8.2-7.1 2-9.5 4.8H2.2l1.8 2h2.2l-1.5 2.2c3.8-.5 7.4-2.8 9.8-6.6.3-.8.3-1.7 0-2.4z"/></svg>`,
  // Teal Hourglass (Ability Haste)
  ah: `<svg class="tt-ico ico-ah" viewBox="0 0 16 16" aria-hidden="true"><path fill="currentColor" d="M3.5 2h9v1.6L9.4 7.5v1l3.1 3.9V14h-9v-1.6l3.1-3.9v-1L3.5 3.6V2z"/></svg>`,
  // Dark Red Fang Blade (Lethality / Armor Pen)
  lethality: `<svg class="tt-ico ico-lethality" viewBox="0 0 16 16" aria-hidden="true"><path fill="currentColor" d="M13.5 2.5l-4.2 1.2-6 6 2 2 6-6 2.2-3.2zM2.3 11.7l2 2-1.8 1.2-1.4-1.4 1.2-1.8z"/></svg>`,
  // Azure Droplet (Mana)
  mana: `<svg class="tt-ico ico-mana" viewBox="0 0 16 16" aria-hidden="true"><path fill="currentColor" d="M8 1.5S3 7.2 3 10.4A5 5 0 008 15a5 5 0 005-4.6C13 7.2 8 1.5 8 1.5z"/></svg>`,
  // Emerald Cross (Healing / Heal & Shield Power)
  heal: `<svg class="tt-ico ico-heal" viewBox="0 0 16 16" aria-hidden="true"><path fill="currentColor" d="M6.3 2h3.4v4.3H14v3.4H9.7V14H6.3V9.7H2V6.3h4.3V2z"/></svg>`,
  // Ice-Blue Barrier (Shield)
  shield: `<svg class="tt-ico ico-shield" viewBox="0 0 16 16" aria-hidden="true"><path fill="currentColor" d="M8 1.5l5.5 2.2v4.1c0 3.2-2.2 5.8-5.5 6.8-3.3-1-5.5-3.6-5.5-6.8V3.7L8 1.5zm0 2.1L4.5 5v2.8c0 2.2 1.4 4.1 3.5 4.9V3.6z"/></svg>`,
  // Ruby Fang (Lifesteal / Omnivamp)
  lifesteal: `<svg class="tt-ico ico-lifesteal" viewBox="0 0 16 16" aria-hidden="true"><path fill="currentColor" d="M8 1.5C5.2 5.4 3.5 7.9 3.5 10.2a4.5 4.5 0 009 0C12.5 7.9 10.8 5.4 8 1.5zm-1.1 8.8c0 .9.5 1.7 1.3 2-1.6.1-2.8-1-2.8-2.5 0-1 .6-2.1 1.5-3.4-.1 1.4 0 2.8 0 3.9z"/></svg>`,
  // Adaptive Force Diamond
  af: `<svg class="tt-ico ico-af" viewBox="0 0 16 16" aria-hidden="true"><path fill="currentColor" d="M8 1.2L14 8l-6 6.8L2 8l6-6.8zm0 2.5L4.5 8 8 12.3 11.5 8 8 3.7z"/></svg>`,
  // Gold Coin
  gold: `<svg class="tt-ico ico-gold" viewBox="0 0 16 16" aria-hidden="true"><circle cx="8" cy="8" r="6.2" fill="currentColor"/><circle cx="8" cy="8" r="3.4" fill="#1b1408" opacity="0.35"/></svg>`,
  // On-Hit Impact
  onhit: `<svg class="tt-ico ico-onhit" viewBox="0 0 16 16" aria-hidden="true"><path fill="currentColor" d="M8 1.5l1.6 4.4 4.4-1.2-2.6 3.8 3.1 3.3-4.5-.6L8 15l-1.5-4.2-4.5.6 3.1-3.3-2.6-3.8 4.4 1.2L8 1.5z"/></svg>`,
  // Tenacity
  tenacity: `<svg class="tt-ico ico-tenacity" viewBox="0 0 16 16" aria-hidden="true"><path fill="currentColor" d="M3 7.5a5 5 0 0110 0v5.5H3V7.5zm2 0v3.5h6V7.5a3 3 0 00-6 0z"/></svg>`,
  // Stat Anvil / Augment
  anvil: `<svg class="tt-ico ico-gold" viewBox="0 0 16 16" aria-hidden="true"><path fill="currentColor" d="M2 5h12l-1.5 3H10v3l2 2H4l2-2V8H3.5L2 5z"/></svg>`,
  augment: `<svg class="tt-ico ico-ap" viewBox="0 0 16 16" aria-hidden="true"><path fill="currentColor" d="M8 1.5L13.5 4.7v6.6L8 14.5 2.5 11.3V4.7L8 1.5z"/></svg>`,
};

const SPAN_CLASS_TO_ICON = {
  "tt-scaleAD": "ad",
  "tt-scaleAP": "ap",
  "tt-scaleHealth": "hp",
  "tt-scaleArmor": "armor",
  "tt-scaleMR": "mr",
  "tt-attackSpeed": "as",
  "tt-crit": "crit",
  "tt-speed": "ms",
  "tt-scaleAbilityHaste": "ah",
  "tt-scaleLethality": "lethality",
  "tt-scaleMana": "mana",
  "tt-healing": "heal",
  "tt-shield": "shield",
  "tt-lifeSteal": "lifesteal",
  "tt-scaleAF": "af",
  "tt-scaleTenacity": "tenacity",
  "tt-gold": "gold",
};

function enhanceRichTooltipHtml(rawHtml) {
  if (!rawHtml) return "";
  // 1. Replace explicit Riot %i:...% placeholders converted into <i class="stat-ico stat-ico-KEY"></i>
  let out = String(rawHtml).replace(
    /<i class="stat-ico stat-ico-([a-z0-9]+)"[^>]*><\/i>/g,
    (_, key) => STAT_SVGS[key] || ""
  );

  // 2. Automatically prepend tiny official stat SVG inside scaling spans (matching League UI & LoLalytics)
  //    unless an inline SVG icon already sits right at the start of the span
  out = out.replace(/<span class="(tt-[A-Za-z]+)">(?!<svg)/g, (full, cls) => {
    const ikey = SPAN_CLASS_TO_ICON[cls];
    if (!ikey || !STAT_SVGS[ikey]) return full;
    return `<span class="${cls}">${STAT_SVGS[ikey]}`;
  });
  return out;
}

/**
 * Render a tier-tinted Arena Augment icon (Silver / Gold / Prismatic / EventChoice).
 * CDragon augment PNGs are white-on-transparent alpha silhouettes with CORS `*`,
 * so CSS mask-image renders authentic metallic Silver, molten Gold, and iridescent Prismatic icons!
 */
function renderAugmentIcon(iconUrl, rarity, size = "md") {
  const tier = rarity || "kSilver";
  const safeUrl = String(iconUrl || "").replace(/['"\\()]/g, "");
  if (!safeUrl) {
    return `<span class="aug-badge aug-badge-${size} ${esc(tier)}"><span class="aug-glyph-fallback">✦</span></span>`;
  }
  return `
    <span class="aug-badge aug-badge-${size} ${esc(tier)}">
      <span class="aug-glyph" style="--aug-mask:url('${safeUrl}')"></span>
    </span>
  `;
}

const TooltipManager = (() => {
  const registry = {
    augment: new Map(),
    item: new Map(),
  };
  let el = null;
  let activeKey = null;

  function ensureEl() {
    if (!el) {
      el = document.getElementById("rich-tooltip");
      if (!el) {
        el = document.createElement("div");
        el.id = "rich-tooltip";
        el.className = "rich-tooltip hidden";
        el.setAttribute("role", "tooltip");
        document.body.appendChild(el);
      }
    }
    return el;
  }

  function registerAugment(a) {
    if (a && a.augment_id != null) {
      registry.augment.set(String(a.augment_id), a);
    }
  }

  function registerItem(it) {
    if (it && it.item_id != null) {
      registry.item.set(String(it.item_id), it);
    }
  }

  function buildHtml(kind, id) {
    const obj = registry[kind]?.get(String(id));
    if (!obj) return "";
    if (kind === "augment") {
      const name = augName(obj);
      const rarityLbl = augRarityLabel(obj);
      const body = enhanceRichTooltipHtml(richTooltipHtml(obj)) || `<span class="muted">—</span>`;
      return `
        <div class="rtt-header ${esc(obj.rarity || "kSilver")}">
          ${renderAugmentIcon(obj.icon_url, obj.rarity, "md")}
          <div class="rtt-title-wrap">
            <div class="rtt-title">${esc(name)}</div>
            <div class="rtt-meta">
              <span class="rtt-tier-pill ${esc(obj.rarity || "kSilver")}">${esc(rarityLbl)}</span>
              <span class="muted">${esc(t("tt_id", { id: obj.augment_id }))}</span>
            </div>
          </div>
        </div>
        <div class="rtt-body">${body}</div>
      `;
    }
    if (kind === "item") {
      const name = itemName(obj);
      const price = Number(obj.price_total || 0);
      const cat = String(obj.item_category || "standard");
      const catPill =
        cat === "prismatic"
          ? `<span class="rtt-tier-pill kPrismatic">${esc(itemCatLabel(cat))}</span>`
          : cat !== "standard"
            ? `<span class="rtt-cat-pill">${esc(itemCatLabel(cat))}</span>`
            : "";
      const body = enhanceRichTooltipHtml(richTooltipHtml(obj)) || `<span class="muted">—</span>`;
      return `
        <div class="rtt-header item-${esc(cat)}">
          <img class="rtt-item-img ${cat === "prismatic" ? "prismatic" : ""}" src="${esc(obj.icon_url)}" alt="" />
          <div class="rtt-title-wrap">
            <div class="rtt-title">${esc(name)}</div>
            <div class="rtt-meta">
              ${price > 0 ? `<span class="rtt-gold">${STAT_SVGS.gold}${esc(t("tt_gold", { g: price.toLocaleString() }))}</span>` : ""}
              ${catPill}
              <span class="muted">${esc(t("tt_id", { id: obj.item_id }))}</span>
            </div>
          </div>
        </div>
        <div class="rtt-body">${body}</div>
      `;
    }
    return "";
  }

  function positionAt(clientX, clientY, anchorRect = null) {
    const box = ensureEl();
    const pad = 14;
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    const rect = box.getBoundingClientRect();

    let x = clientX + 16;
    let y = clientY + 16;

    if (anchorRect && clientX === 0 && clientY === 0) {
      x = anchorRect.right + 10;
      y = anchorRect.top;
    }

    if (x + rect.width + pad > vw) {
      x = Math.max(pad, (anchorRect ? anchorRect.left - rect.width - 10 : clientX - rect.width - 16));
    }
    if (y + rect.height + pad > vh) {
      y = Math.max(pad, vh - rect.height - pad);
    }
    box.style.left = `${Math.round(x)}px`;
    box.style.top = `${Math.round(y)}px`;
  }

  function show(target, clientX = 0, clientY = 0) {
    const kind = target.dataset.ttKind;
    const id = target.dataset.ttId;
    if (!kind || !id) return;
    const key = `${kind}:${id}:${getLang()}`;
    const box = ensureEl();
    if (activeKey !== key) {
      const html = buildHtml(kind, id);
      if (!html) return;
      box.innerHTML = html;
      activeKey = key;
    }
    box.classList.remove("hidden");
    positionAt(clientX, clientY, target.getBoundingClientRect());
  }

  function hide() {
    if (el) el.classList.add("hidden");
    activeKey = null;
  }

  function init() {
    document.addEventListener("pointerover", (e) => {
      const target = e.target.closest?.("[data-tt-kind][data-tt-id]");
      if (target) show(target, e.clientX, e.clientY);
    });
    document.addEventListener("pointermove", (e) => {
      if (el && !el.classList.contains("hidden")) {
        const target = e.target.closest?.("[data-tt-kind][data-tt-id]");
        if (target) {
          positionAt(e.clientX, e.clientY, target.getBoundingClientRect());
        } else {
          hide();
        }
      }
    });
    document.addEventListener("pointerout", (e) => {
      const target = e.target.closest?.("[data-tt-kind][data-tt-id]");
      if (target && !target.contains(e.relatedTarget)) {
        hide();
      }
    });
    document.addEventListener("focusin", (e) => {
      const target = e.target.closest?.("[data-tt-kind][data-tt-id]");
      if (target) show(target, 0, 0);
    });
    document.addEventListener("focusout", (e) => {
      const target = e.target.closest?.("[data-tt-kind][data-tt-id]");
      if (target) hide();
    });
    window.addEventListener("scroll", hide, { passive: true });
  }

  return { init, registerAugment, registerItem, show, hide };
})();
