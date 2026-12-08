/* Hierarchical Trilingual i18n Dictionary (EN default / ZH / KO) for LoL Arena 3×6 Analytics.
 *
 * Structure:
 *   I18N.ui         - Static & dynamic UI strings per language (en / zh / ko)
 *   I18N.enums      - Canonical code/enum lookup tables:
 *                     subclasses, attackTypes, damageTypes, partypes,
 *                     itemCategories, rarities, queues
 *   I18N.archetypes - 8 realized 3×6 behavioral archetypes (+ legacy aliases)
 *   I18N.mechanics  - Kit mechanic badge keys (+ Chinese label fallbacks)
 *   I18N.axes       - 9 tactical synergy attribution axes
 *   I18N.anvilTiers - Stat Anvil ITT tier badges
 */

const SUPPORTED_LANGS = new Set(["en", "zh", "ko"]);

function _loadInitialLang() {
  try {
    const saved = typeof localStorage !== "undefined" ? localStorage.getItem("arena_lang") : null;
    if (saved && SUPPORTED_LANGS.has(saved)) return saved;
  } catch (_) {}
  return "en";
}

const I18N = {
  lang: _loadInitialLang(),

  ui: {
    en: {
      // Document & Global Chrome
      page_title: "LoL Arena 3×6 Analytics · Squad Advisor & Mechanics Atlas",
      brand_title: "LoL Arena 3×6 Analytics",
      brand_home_title: "Home",
      brand_sub: "3×6 Empirical Analytics · Patch 16.23 · 10,555+ Matches",
      lang_switcher_aria: "Language",
      kpi_matches: "Indexed Matches",
      kpi_players: "Unique Players",
      kpi_champions: "Champions",
      kpi_codex: "Augments / Items",

      // Navigation Tabs
      tab_advisor: "3-Man Squad Advisor",
      tab_taxonomy: "Taxonomy & Mechanics",
      tab_meta: "Champions & Comps",
      tab_review: "Match Review",
      tab_codex: "Arena Codex",
      tab_anvil: "Stat Anvil Lab (Local)",

      // Common Units, Formatting & Placeholders
      loading: "Loading...",
      patch_label: "Patch {patch}",
      queue_fallback: "Queue {id}",
      unit_games_short: "{n}g",
      unit_squads: "{n} squads",
      unit_duration: "{m}m {s}s",
      unit_gold_short: "{g}G",
      tt_gold: "{g} Gold",
      tt_id: "ID #{id}",
      top3_label: "Top-3",
      top1_label: "Top-1",
      place_first: "#1 First",
      place_top_half: "#{place} Top-{cutoff}",
      place_other: "#{place}",
      fallback_augment_name: "Augment #{id}",
      fallback_item_name: "Item #{id}",

      // Tab 1: 3-Man Squad Advisor
      adv_title: "Interactive 3-Man Squad Advisor",
      adv_subtitle_loading: "Loading Patch 16.23 M3c mechanics & 8×8 archetype interaction model...",
      adv_subtitle_fmt:
        "Patch {patch} · Trained on {matches} matches / {squads} 3-man squads (M3c 48-dim mechanics + 8×8 archetype model). Pick 1 for blueprints, 2 to fill slot #3, or 3 for full 9-axis attribution.",
      adv_unavailable: "Squad Advisor model (advisor_model.json) is not available yet.",
      adv_role_all: "Role Filter: Any",
      adv_sort_total: "Sort: Predicted Top-3",
      adv_sort_synergy: "Sort: Excess Synergy",
      adv_ban_mode_off: "Switch to Ban Mode",
      adv_ban_mode_on: "Ban Mode Active (Click to Ban)",
      adv_clear: "Reset",
      adv_bans_label: "Excluded / Banned:",
      adv_bans_empty: "No banned champions",
      adv_presets_label: "Quick Scenarios:",
      preset_sett_jinx: "Sett + Jinx (Fill #3)",
      preset_yasuo: "Yasuo Solo (Blueprints)",
      preset_enchanters: "Lulu + Sona + Nami (Double-Enchanter Trap)",
      preset_bruisers: "Sett + Lee Sin (Fill #3)",
      preset_ideal: "Ornn + Jinx + Milio (Ideal Comp)",
      adv_search_ph: "Search champion (EN / ZH / KO)...",
      adv_slot_empty: "Slot #{n}",
      adv_slot_hint: "Click champion below",
      adv_slot_remove: "Click to remove {name}",
      adv_solo_wr: "Solo {wr}",
      adv_cleared: "Squad cleared. Pick 1–3 champions above or choose a quick scenario.",
      adv_need_one: "Pick at least 1 champion to generate recommendations or squad diagnosis.",
      adv_diag_title: "2-Man Core Gap Diagnosis",
      adv_diag_sub: "Automatically derived from 48 fine-grained mechanics & 8×8 realized archetype interactions",
      adv_rec3_title: "Recommended 3rd Pick · Top {n}",
      adv_rec3_sub: "Click any column header to sort, click champion name for full dossier, or add to 3-man diagnosis",
      adv_avoid_title: "Anti-Synergy Warnings",
      adv_avoid_sub: "Candidates with strongest structural penalties (double enchanter, redundant marksmen, zero frontline)",
      adv_bp_title: "Complete 3-Man Blueprints for {name}",
      adv_bp_sub: "Spanning distinct macro archetype triplets; click any card to load full 3-man diagnosis",
      adv_partner_title: "Best 2nd Partners · Top {n}",
      adv_partner_sub: "Evaluates 3-man flexibility across representative 3rd-role anchors & archetype synergy",
      adv_eval_axes_title: "9-Axis Tactical Synergy Attribution (vs M0 Solo Baseline)",
      adv_eval_axes_sub: "Green right = positive structural synergy; red left = structural gap or overlap penalty",
      adv_eval_pairs_title: "In-Squad Historical Co-op Pair Evidence (n ≥ 10)",
      adv_eval_swaps_title: "1-Click Swap Upgrades",
      adv_eval_swaps_sub: "Click Apply Swap to immediately upgrade your squad and recalculate attribution",

      // Action Buttons
      btn_add_diag: "Diagnose",
      btn_pick_2nd: "Pick 2nd",
      btn_apply_swap: "Apply Swap",
      btn_view_detail: "Dossier",
      btn_load_advisor: "Open in Squad Advisor",
      btn_back: "← Back",

      // Shared Table Columns
      col_rank: "#",
      col_grade: "Grade",
      col_champion: "Champion",
      col_archetype: "Realized Archetype",
      col_subclass: "Official Subclass",
      col_solo_wr: "Solo Top-3",
      col_pred_wr: "Pred Top-3",
      col_synergy: "Synergy Δ",
      col_pred_place: "Pred Place",
      col_reasons: "Key Reasons",
      col_warnings: "Conflict Warnings",
      col_action: "Action",
      col_exp_3man: "Exp 3-Man Top-3",
      col_exp_syn: "Exp Synergy Δ",
      col_arch_pair: "Archetype Pair Δ",
      col_swap_out: "Swap Out",
      col_swap_in: "Swap In",
      col_new_wr: "New Top-3",
      col_delta_wr: "Win Δ",
      col_pair: "Duo Pair",
      col_games: "Games",
      col_actual_wr: "Actual Top-3",
      col_m0_wr: "M0 Expected",
      col_eb_delta: "EB Excess Δ",
      col_entropy: "Entropy H",
      col_avg_place: "Avg Place",
      col_win_rate: "Top-3 Rate",
      col_top1_rate: "Top-1 (1st)",
      col_ban_rate: "Ban %",
      col_kda: "K / D / A",
      col_dpm: "DPM",
      col_mech_badges: "Kit Mechanic Badges",
      col_team_size: "Format",
      col_team_dmg: "Avg Team Dmg",
      col_duo_core: "Teammate Core",
      col_full_comp: "3-Man Composition",

      // Tab 2: Taxonomy & Mechanics
      tax_arch_title: "8 Realized 3×6 Arena Behavioral Archetypes",
      tax_arch_sub: "Discovered via soft GMM clustering (cross-region cosine 0.9982 across KR/EUW1/NA1). Click any card to filter.",
      tax_pairs_title: "8×8 Archetype Pair Excess Synergy",
      tax_pairs_sub: "Controlling for M0 solo strength via Match-Grouped OOF",
      tax_triplets_title: "3-Man Macro Archetype Triplets",
      tax_triplets_sub: "Highest & lowest excess Top-3 win rate macro structures",
      tax_table_title: "173-Champion Empirical Taxonomy & Decomposed Kit Mechanics",
      tax_count_fmt: "Patch {patch} · {n} Champions",
      tax_all_arch: "All Archetypes",
      tax_search_ph: "Search champion or subclass...",
      tax_pos_pairs: "Top Positive Complements (Top 8)",
      tax_neg_pairs: "Top Overlap Penalties (Bottom 6)",
      tax_pos_triplets: "Strongest Macro Triplets (Top 8)",
      tax_neg_triplets: "Weakest Macro Triplets (Bottom 6)",
      tax_sec_build: "Secondary: {arch} ({pct}%)",
      tax_reps: "Examples: {reps}",

      // Tab 3: Champions & Comps
      meta_title: "Patch Champions Overview",
      meta_sub: "Click any column header to sort ascending/descending · Click a champion for full dossier",
      meta_all_queues: "All Queues",
      meta_min_games: "Min Games",
      meta_search_ph: "Search champion...",
      meta_duos_title: "Teammate Synergy Cores (Top Pairs)",
      meta_comps_title: "Full 3-Man Squad Compositions",

      // Tab 4: Personal Match Review & Modal
      review_title: "Personal Arena Match Review",
      review_sub: "Search Riot ID (Name#Tag) to inspect recent Arena games, augments, and items (hover for full formulas)",
      review_ph: "Riot ID, e.g. Faker#KR1",
      review_btn: "Search",
      review_samples: "Quick local sample players:",
      review_loading: "Fetching Arena matches for {rid} ({plat})...",
      review_empty: "No Arena matches found.",
      review_games: "Recent Arena",
      review_avg_p: "Avg Place",
      review_wr: "Top-3 / Win",
      review_top1: "1st Places",
      review_mates: "Teammates: {mates}",
      review_dmg: "Dmg {v}",
      review_taken: "Taken {v}",
      source_riot_live: "Riot Live API",
      source_local_cache: "Local Index",
      source_fallback: "Fallback",
      modal_default_title: "Match Detail",
      modal_close_aria: "Close",
      modal_match_title: "Match · {id}",
      modal_bans_label: "Bans ({n}):",
      modal_ban_title: "Ban: {name}",
      modal_team_label: "Team #{id}",

      // Tab 5: Arena Codex
      codex_title: "Arena Augments & Items Codex (Pure Encyclopedia)",
      codex_sub: "Compact icon + name grid. Hover any augment or item to view full formula-resolved details with official Riot stat colors.",
      codex_augments: "Arena Augments",
      codex_items: "Arena & Prismatic Items",
      codex_all: "All",
      codex_prismatic: "Prismatic",
      codex_gold: "Gold",
      codex_silver: "Silver",
      codex_special: "Special",
      codex_anvil_items: "Stat Anvils",
      codex_arena_var: "Arena Tuned",
      codex_guardian: "Guardian",
      codex_all_arena: "All Arena",
      codex_search_aug: "Search augment name or effect (EN / ZH / KO)...",
      codex_search_item: "Search item name or effect (EN / ZH / KO)...",
      codex_count_aug: "Patch {patch} · {n} Arena Augments (hover for full tooltip)",
      codex_count_item: "Patch {patch} · {n} Items (hover for full tooltip)",

      // Dedicated Champion Detail Page
      detail_loading: "Loading champion dossier...",
      detail_rank: "Rank #{rank} / {total}",
      detail_base_stats: "Base Stats & Kit Profile",
      detail_arch_dist: "8-Archetype Soft Behavioral Distribution",
      detail_mech_card: "Decomposed Kit Mechanics",
      detail_best_partners: "Top Synergy Partners (M3c 3-Man Flexibility)",
      detail_blueprints: "Recommended 3-Man Blueprints",
      detail_hist_best: "Best Historical Teammates (EB Excess Win)",
      detail_hist_worst: "Worst Historical Teammates (Anti-Synergy)",
      detail_anvil_card: "Local Private Stat Anvil ITT Profile",
      detail_spell_style: "Auto-Attack vs Spell Ratio",
      detail_spell_ratio_fmt: "AA {aa}% / Spell {spell}%",
      detail_base_stats_fmt:
        "HP {hp} (+{hpLvl}/lvl) · AD {ad} · Armor {armor} · MR {mr} · Range {range} · MS {ms}",
      detail_cos_fmt: "cos {v}",
      detail_cc_spells: "Hard CC Spells",
      detail_aoe_spells: "AoE Spells",
      detail_mob_spells: "Mobility Spells",

      // Tab 6: Local Private Stat Anvil Lab
      anvil_banner_title: "Local Private Stat Anvil Lab (ITT Causal Guardrails)",
      anvil_banner_sub:
        "Local-only offline research tool (strictly excluded from public deployment). All main ratings use Intent-to-Treat (ITT) samples to eliminate Shardblade survivorship bias.",
      anvil_unavailable: "Stat Anvil model (anvil_model.json) is not available yet.",
      anvil_regime_title: "Squad Risk-Reward by Anvil Count (X = 0 / 1 / 2 / 3)",
      anvil_regime_x0: "X = 0 (Standard)",
      anvil_regime_xn: "X = {x} Anvil",
      anvil_pill_x: "X = {x}",
      anvil_sb_short: "SB%",
      anvil_advisor_title: "Anchored X ∈ {1, 2, 3} Stat Anvil Squad Advisor",
      anvil_advisor_sub:
        "Anchor how many teammates will commit to Stat Anvils (X = 1, 2, or 3), toggle each picked champion's Anvil/Escort slot, and see exact rank shifts vs Normal X=0!",
      anvil_slots_label: "Target Anvil Players (X):",
      anvil_goal_top3: "Goal: Top-3 Consistency",
      anvil_goal_top1: "Goal: Top-1 (1st Place) Ceiling",
      anvil_role_carrier: "Anvil Carrier",
      anvil_role_escort: "Standard Escort",
      anvil_toggle_hint: "Click role badge to toggle Anvil / Escort",
      anvil_risers: "Biggest Priority Risers vs X=0",
      anvil_fallers: "Biggest Priority Fallers vs X=0",
      anvil_assign_title: "Optimal Who-Goes-Anvil Role Assignments (All C(3, X) Splits)",
      anvil_assign_heading: "Optimal Who-Goes-Anvil Role Assignments · All C(3, {x}) Splits (X = {x})",
      anvil_rec_heading: "X = {x} · {role} Top {n}",
      anvil_shift_meta: "{arch} · Top-3 {wr}",
      anvil_vs_x0: "Normal X=0 Baseline: Grade {grade} · Pred Top-3 {wr} · Place #{place}",
      anvil_table_title: "173-Champion Single-Champion Stat Anvil ITT Differential Leaderboard",
      anvil_table_sub: "Click any column header to sort · *Cond. Top-1 is survival-conditioned P(Top1 | Shardblade 220012)",
      anvil_tier_all: "All Anvil Tiers",
      anvil_min_games: "Min Anvil Games",
      col_anvil_tier: "Anvil Tier",
      col_anvil_games: "Anvil Games",
      col_anvil_rate: "Anvil %",
      col_sb_rate: "Shardblade %",
      col_itt_top3: "ITT Top-3",
      col_std_top3: "Std Top-3",
      col_lift_top3: "Lift Top-3",
      col_itt_top1: "ITT Top-1",
      col_lift_top1: "Lift Top-1",
      col_cond_top1: "Cond Top-1*",
      col_escort_x1: "X=1 Escort",
      col_escort_x2: "X=2 Escort",
      col_rank_shift: "Shift vs X=0",
      col_pred_top1: "Pred Top-1",
      col_carrier_sb: "Carrier SB %",
      col_slot_role: "Assigned Role",

      // Riot Games Legal Jibber Jabber (mandatory English text)
      disclaimer_footer:
        "LoL Arena Analytics isn't endorsed by Riot Games and doesn't reflect the views or opinions of Riot Games or anyone officially involved in producing or managing Riot Games properties. Riot Games, and all associated properties are trademarks or registered trademarks of Riot Games, Inc.",
    },

    zh: {
      // Document & Global Chrome
      page_title: "LoL 3×6 斗魂竞技场分析 · 阵容顾问与机制图谱",
      brand_title: "LoL 3×6 斗魂竞技场分析",
      brand_home_title: "返回首页",
      brand_sub: "3×6 斗魂竞技场实证研究 · 版本 16.23 · 10,555+ 局",
      lang_switcher_aria: "切换语言",
      kpi_matches: "已索引对局",
      kpi_players: "收录玩家",
      kpi_champions: "英雄库",
      kpi_codex: "海克斯 / 装备",

      // Navigation Tabs
      tab_advisor: "3人阵容顾问",
      tab_taxonomy: "定位与机制图谱",
      tab_meta: "英雄与阵容榜",
      tab_review: "个人战绩复盘",
      tab_codex: "海克斯与装备图鉴",
      tab_anvil: "锻体实验室（本地私用）",

      // Common Units, Formatting & Placeholders
      loading: "加载中...",
      patch_label: "版本 {patch}",
      queue_fallback: "队列 {id}",
      unit_games_short: "{n}局",
      unit_squads: "{n} 队",
      unit_duration: "{m}分{s}秒",
      unit_gold_short: "{g}金",
      tt_gold: "{g} 金币",
      tt_id: "编号 #{id}",
      top3_label: "前3",
      top1_label: "吃鸡",
      place_first: "#1 吃鸡",
      place_top_half: "#{place} 前{cutoff}",
      place_other: "第{place}名",
      fallback_augment_name: "强化 #{id}",
      fallback_item_name: "装备 #{id}",

      // Tab 1: 3-Man Squad Advisor
      adv_title: "3人阵容交互补位顾问",
      adv_subtitle_loading: "正在加载版本 16.23 M3c 细粒度机制与 8×8 原型交互模型...",
      adv_subtitle_fmt:
        "版本 {patch} · 基于 {matches} 局 / {squads} 支 3 人小队训练（M3c 48维细粒度机制 + 8×8 原型交互）。选 1 人查蓝图、选 2 人补第 3 人、选 3 人看 9 维归因诊断与单换优化。",
      adv_unavailable: "阵容顾问模型（advisor_model.json）尚未生成。",
      adv_role_all: "补位原型：不限",
      adv_sort_total: "排序：预测总前3胜率",
      adv_sort_synergy: "排序：纯机制/原型协同",
      adv_ban_mode_off: "切换到 Ban 选模式",
      adv_ban_mode_on: "当前：Ban 选模式（点英雄加入禁用）",
      adv_clear: "清空",
      adv_bans_label: "排除 / 禁用：",
      adv_bans_empty: "未添加排除英雄",
      adv_presets_label: "一键体验场景：",
      preset_sett_jinx: "腕豪 + 金克丝（补第3人）",
      preset_yasuo: "单选亚索（查蓝图）",
      preset_enchanters: "璐璐+琴女+娜美（双软辅陷阱）",
      preset_bruisers: "腕豪 + 盲僧（补第3人）",
      preset_ideal: "奥恩+金克丝+米利欧（均衡模范队）",
      adv_search_ph: "搜索英雄（支持 中 / 英 / 韩）...",
      adv_slot_empty: "位置 #{n}",
      adv_slot_hint: "点击下方英雄添加",
      adv_slot_remove: "点击移除 {name}",
      adv_solo_wr: "单卡 {wr}",
      adv_cleared: "已清空阵容。请在上方点击 1–3 名英雄或使用一键体验场景。",
      adv_need_one: "请至少选择 1 名英雄以生成补位推荐或阵容诊断。",
      adv_diag_title: "当前 2 人核心缺口诊断",
      adv_diag_sub: "基于 48 维细粒度机制特征与 8×8 实证原型矩阵自动生成补位方向",
      adv_rec3_title: "推荐第 3 人补位 · Top {n}",
      adv_rec3_sub: "点击任意表头即可按指标排序 · 点击英雄查看独立详情页 · 点击右侧加入 3 人诊断",
      adv_avoid_title: "避坑警示 · 负协同候选",
      adv_avoid_sub: "机制与原型负协同最明显的候选第 3 人（如双软辅惩罚、双射核重叠或全脆皮无前排）",
      adv_bp_title: "以 {name} 为核心的 3 人成型蓝图",
      adv_bp_sub: "涵盖多种不同宏观原型组合；点击任意蓝图卡片即可载入完整 3 人诊断面板",
      adv_partner_title: "最佳 2 号位搭档 · Top {n}",
      adv_partner_sub: "综合评估该搭档在不同第 3 人补位下的 3 人期望胜率与原型配对超额增益",
      adv_eval_axes_title: "9 维战术协同归因拆解（相对 M0 单卡基线）",
      adv_eval_axes_sub: "绿色向右表示正向协同加分，红色向左表示结构短板或冲突扣分",
      adv_eval_pairs_title: "队内历史双人协同证据（万局样本 ≥ 10 局）",
      adv_eval_swaps_title: "单人替换优化建议",
      adv_eval_swaps_sub: "点击「一键替换」可直接升级阵容并实时重算 9 维归因",

      // Action Buttons
      btn_add_diag: "加入诊断",
      btn_pick_2nd: "选为2号位",
      btn_apply_swap: "一键替换",
      btn_view_detail: "详情",
      btn_load_advisor: "载入 3 人阵容顾问",
      btn_back: "← 返回",

      // Shared Table Columns
      col_rank: "#",
      col_grade: "评级",
      col_champion: "英雄",
      col_archetype: "实证原型",
      col_subclass: "官方子类",
      col_solo_wr: "单卡前3",
      col_pred_wr: "预测总前3",
      col_synergy: "协同超额",
      col_pred_place: "预测名次",
      col_reasons: "核心补齐理由",
      col_warnings: "冲突警示原因",
      col_action: "操作",
      col_exp_3man: "3人期望前3",
      col_exp_syn: "期望协同Δ",
      col_arch_pair: "原型配对Δ",
      col_swap_out: "换下",
      col_swap_in: "换上",
      col_new_wr: "新预测前3",
      col_delta_wr: "胜率净增",
      col_pair: "双人组合",
      col_games: "场次",
      col_actual_wr: "实际前3",
      col_m0_wr: "M0 期望",
      col_eb_delta: "EB 超额Δ",
      col_entropy: "多态熵 H",
      col_avg_place: "均名次",
      col_win_rate: "前3胜率",
      col_top1_rate: "吃鸡率 #1",
      col_ban_rate: "禁用率",
      col_kda: "K / D / A",
      col_dpm: "分均伤害",
      col_mech_badges: "技能机制标签",
      col_team_size: "赛制",
      col_team_dmg: "小队均伤",
      col_duo_core: "同队双人核",
      col_full_comp: "3人完整阵容",

      // Tab 2: Taxonomy & Mechanics
      tax_arch_title: "3×6 实证行为原型（8 大流派）",
      tax_arch_sub: "由软聚类 GMM 自动发现（KR/EUW1/NA1 跨服余弦相似度 0.9982），点击卡片筛选对应英雄。",
      tax_pairs_title: "8×8 原型配对超额协同",
      tax_pairs_sub: "基于 Match-Grouped OOF 剥离单卡强度后的净交互效应",
      tax_triplets_title: "3 人宏观原型三元组排行",
      tax_triplets_sub: "最强正向互补与最差负协同的 3 人宏观结构",
      tax_table_title: "173 英雄实证定位与技能机制拆解总表",
      tax_count_fmt: "版本 {patch} · 共 {n} 名英雄",
      tax_all_arch: "全部实证原型",
      tax_search_ph: "搜索英雄或官方子类...",
      tax_pos_pairs: "正向互补 Top 8",
      tax_neg_pairs: "冲突/重复惩罚 Top 6",
      tax_pos_triplets: "最强正向宏观结构 Top 8",
      tax_neg_triplets: "最差负协同宏观结构 Top 6",
      tax_sec_build: "次流派: {arch} ({pct}%)",
      tax_reps: "代表：{reps}",

      // Tab 3: Champions & Comps
      meta_title: "版本英雄表现总览",
      meta_sub: "点击表头任意指标即可切换升/降序排列 · 点击英雄名称进入专属详情页",
      meta_all_queues: "全部队列",
      meta_min_games: "最少场次",
      meta_search_ph: "搜索英雄...",
      meta_duos_title: "同队双人协同核心榜",
      meta_comps_title: "3 人完整阵容榜",

      // Tab 4: Personal Match Review & Modal
      review_title: "个人斗魂战绩复盘",
      review_sub: "输入 Riot ID（玩家名#标签）查询近期斗魂对局，鼠标移入海克斯/装备可查看公式展开详情",
      review_ph: "例如 Faker#KR1",
      review_btn: "查询复盘",
      review_samples: "本地索引样例玩家：",
      review_loading: "正在查询 {rid} ({plat}) 的斗魂对局...",
      review_empty: "暂无可展示的斗魂对局记录。",
      review_games: "近期场次",
      review_avg_p: "平均名次",
      review_wr: "前3胜率",
      review_top1: "吃鸡次数",
      review_mates: "队友：{mates}",
      review_dmg: "伤害 {v}",
      review_taken: "承伤 {v}",
      source_riot_live: "Riot 实时接口",
      source_local_cache: "本地索引库",
      source_fallback: "回退缓存",
      modal_default_title: "对局详情",
      modal_close_aria: "关闭",
      modal_match_title: "对局详情 · {id}",
      modal_bans_label: "禁用 ({n})：",
      modal_ban_title: "禁用：{name}",
      modal_team_label: "小队 #{id}",

      // Tab 5: Arena Codex
      codex_title: "海克斯强化与装备图鉴（纯百科模式）",
      codex_sub: "参照 LoLalytics / OP.GG 紧凑展示图标与名称，鼠标移入即弹出官方色标与完整动态数值公式详情。",
      codex_augments: "斗魂海克斯强化",
      codex_items: "斗魂与棱彩装备",
      codex_all: "全部",
      codex_prismatic: "棱彩",
      codex_gold: "黄金",
      codex_silver: "白银",
      codex_special: "特殊",
      codex_anvil_items: "属性锻体",
      codex_arena_var: "竞技场特调",
      codex_guardian: "守护者起步",
      codex_all_arena: "全部竞技场",
      codex_search_aug: "搜索海克斯名称或效果（支持 中/英/韩）...",
      codex_search_item: "搜索装备名称或效果（支持 中/英/韩）...",
      codex_count_aug: "版本 {patch} · 共 {n} 条海克斯强化（鼠标移入查看详细数值）",
      codex_count_item: "版本 {patch} · 共 {n} 件装备（鼠标移入查看详细数值）",

      // Dedicated Champion Detail Page
      detail_loading: "正在加载英雄专属详情页...",
      detail_rank: "版本第 #{rank} / {total} 名",
      detail_base_stats: "基础属性与定位档案",
      detail_arch_dist: "8 大实证行为原型软概率分布",
      detail_mech_card: "拆解技能机制指标",
      detail_best_partners: "最佳协同搭档（M3c 3人灵活动态评估）",
      detail_blueprints: "推荐 3 人成型蓝图",
      detail_hist_best: "万局历史最佳同队搭档（EB 超额胜率）",
      detail_hist_worst: "万局历史负协同避坑搭档",
      detail_anvil_card: "本地私用：单英雄锻体（Stat Anvil）ITT 表现档案",
      detail_spell_style: "普攻 vs 技能输出倾向",
      detail_spell_ratio_fmt: "普攻 {aa}% / 技能 {spell}%",
      detail_base_stats_fmt:
        "生命 {hp} (+{hpLvl}/级) · 攻击 {ad} · 护甲 {armor} · 魔抗 {mr} · 射程 {range} · 移速 {ms}",
      detail_cos_fmt: "跨服一致性 {v}",
      detail_cc_spells: "硬控技能数",
      detail_aoe_spells: "范围伤害技能数",
      detail_mob_spells: "位移/机动技能数",

      // Tab 6: Local Private Stat Anvil Lab
      anvil_banner_title: "本地私用 · 锻体实验室（ITT 防幸存者偏差口径）",
      anvil_banner_sub:
        "仅本地私用展示（公网部署默认彻底关闭并禁止访问）。所有主指标均采用 ITT 意向锻体全样本，严防仅看碎片之刃导致的幸存者偏差。",
      anvil_unavailable: "锻体模型（anvil_model.json）尚未生成。",
      anvil_regime_title: "不同锻体人数（X = 0 / 1 / 2 / 3）小队风险-收益结构",
      anvil_regime_x0: "0 锻（常规）",
      anvil_regime_xn: "{x} 人锻体",
      anvil_pill_x: "{x} 人锻体",
      anvil_sb_short: "成型率",
      anvil_advisor_title: "锚定 X ∈ {1, 2, 3} 人锻体阵容顾问",
      anvil_advisor_sub:
        "设定队伍中计划锻体的人数 X，点选每位已选英雄的「锻体位 / 护航位」角色，即时对比相对常规 0 锻的位次飙升与暴跌！",
      anvil_slots_label: "目标锻体人数 X：",
      anvil_goal_top3: "优化目标：稳健前 3 率",
      anvil_goal_top1: "优化目标：搏吃鸡 #1 上限",
      anvil_role_carrier: "锻体位",
      anvil_role_escort: "常规护航位",
      anvil_toggle_hint: "点击下方角色标签可切换「锻体位 / 护航位」",
      anvil_risers: "相对 0 锻优先级飙升 Top 5",
      anvil_fallers: "相对 0 锻优先级暴跌 Top 5",
      anvil_assign_title: "最优「谁去锻体」角色分配方案（枚举全部 C(3, X) 组合）",
      anvil_assign_heading: "最优「谁去锻体」角色分配方案（{x} 人锻体 · 枚举全部 C(3, {x}) 组合）",
      anvil_rec_heading: "{x} 人锻体 · {role} 推荐 Top {n}",
      anvil_shift_meta: "{arch} · 前3 {wr}",
      anvil_vs_x0: "常规 0 锻对照：评级 {grade} · 预测前 3 率 {wr} · 均名次 #{place}",
      anvil_table_title: "173 英雄单卡锻体 ITT 表现差异榜",
      anvil_table_sub: "点击任意表头排序 · *成型后吃鸡上限为条件概率 P(Top1 | 220012)，仅作天花板对照",
      anvil_tier_all: "全部锻体评级",
      anvil_min_games: "最少锻体场次",
      col_anvil_tier: "锻体评级",
      col_anvil_games: "锻体场次",
      col_anvil_rate: "锻体率",
      col_sb_rate: "成型率",
      col_itt_top3: "ITT前3",
      col_std_top3: "常规前3",
      col_lift_top3: "前3净增",
      col_itt_top1: "ITT吃鸡",
      col_lift_top1: "吃鸡净增",
      col_cond_top1: "成型吃鸡*",
      col_escort_x1: "1锻护航",
      col_escort_x2: "2锻兜底",
      col_rank_shift: "较0锻位次",
      col_pred_top1: "预测吃鸡",
      col_carrier_sb: "锻体成型率",
      col_slot_role: "分配定位",

      // Riot Games Legal Jibber Jabber (mandatory English text)
      disclaimer_footer:
        "LoL Arena Analytics isn't endorsed by Riot Games and doesn't reflect the views or opinions of Riot Games or anyone officially involved in producing or managing Riot Games properties. Riot Games, and all associated properties are trademarks or registered trademarks of Riot Games, Inc.",
    },

    ko: {
      // Document & Global Chrome
      page_title: "LoL 아레나 3×6 데이터 분석 · 조합 추천 & 메커니즘 도감",
      brand_title: "LoL 아레나 3×6 데이터 분석",
      brand_home_title: "홈으로",
      brand_sub: "3×6 아레나 실증 데이터 분석 · 패치 16.23 · 10,555+ 경기",
      lang_switcher_aria: "언어 선택",
      kpi_matches: "인덱스 매치",
      kpi_players: "고유 플레이어",
      kpi_champions: "챔피언 수",
      kpi_codex: "증강 / 아이템",

      // Navigation Tabs
      tab_advisor: "3인 조합 추천",
      tab_taxonomy: "포지션 & 메커니즘",
      tab_meta: "챔피언 & 조합 티어",
      tab_review: "전적 복기",
      tab_codex: "증강 & 아이템 도감",
      tab_anvil: "모루 연구실 (로컬 전용)",

      // Common Units, Formatting & Placeholders
      loading: "불러오는 중...",
      patch_label: "패치 {patch}",
      queue_fallback: "큐 {id}",
      unit_games_short: "{n}경기",
      unit_squads: "{n} 스쿼드",
      unit_duration: "{m}분 {s}초",
      unit_gold_short: "{g}골드",
      tt_gold: "{g} 골드",
      tt_id: "ID #{id}",
      top3_label: "Top 3",
      top1_label: "1등",
      place_first: "#1 우승",
      place_top_half: "#{place} Top {cutoff}",
      place_other: "#{place}위",
      fallback_augment_name: "증강 #{id}",
      fallback_item_name: "아이템 #{id}",

      // Tab 1: 3-Man Squad Advisor
      adv_title: "3인 아레나 조합 추천 & 시너지 진단",
      adv_subtitle_loading: "패치 16.23 M3c 메커니즘 및 8×8 아키타입 상호작용 모델 로딩 중...",
      adv_subtitle_fmt:
        "패치 {patch} · {matches}경기 / {squads}개 3인 스쿼드 기반 학습 (M3c 48개 메커니즘 + 8×8 아키타입). 1명 선택 시 블루프린트, 2명 선택 시 3번째 픽 추천, 3명 선택 시 9축 시너지 진단.",
      adv_unavailable: "조합 추천 모델(advisor_model.json)을 아직 사용할 수 없습니다.",
      adv_role_all: "포지션 필터: 전체",
      adv_sort_total: "정렬: 예상 Top 3 승률",
      adv_sort_synergy: "정렬: 순수 시너지 증분",
      adv_ban_mode_off: "밴 모드로 전환",
      adv_ban_mode_on: "밴 모드 활성 (클릭하여 제외)",
      adv_clear: "초기화",
      adv_bans_label: "제외 / 밴:",
      adv_bans_empty: "제외된 챔피언 없음",
      adv_presets_label: "빠른 시나리오:",
      preset_sett_jinx: "세트 + 징크스 (3픽 추천)",
      preset_yasuo: "야스오 단독 (블루프린트)",
      preset_enchanters: "룰루+소나+나미 (더블 유틸 함정)",
      preset_bruisers: "세트 + 리 신 (3픽 추천)",
      preset_ideal: "오른+징크스+밀리오 (황금 밸런스)",
      adv_search_ph: "챔피언 검색 (한국어 / 영어 / 중국어)...",
      adv_slot_empty: "슬롯 #{n}",
      adv_slot_hint: "아래에서 챔피언 선택",
      adv_slot_remove: "클릭하여 {name} 제거",
      adv_solo_wr: "단독 {wr}",
      adv_cleared: "초기화되었습니다. 위에서 챔피언 1~3명을 선택하거나 시나리오를 클릭하세요.",
      adv_need_one: "추천 또는 진단을 위해 최소 1명의 챔피언을 선택하세요.",
      adv_diag_title: "2인 핵심 공백 진단",
      adv_diag_sub: "48개 세부 메커니즘과 8×8 실증 아키타입 상호작용 행렬 기반 자동 분석",
      adv_rec3_title: "추천 3번째 픽 · Top {n}",
      adv_rec3_sub: "컬럼 헤더를 클릭해 정렬 · 챔피언 이름 클릭 시 상세 페이지 이동",
      adv_avoid_title: "비추천 / 역상성 경고",
      adv_avoid_sub: "구조적 패널티가 가장 큰 후보 (더블 강화형 서포터, 원딜 중복, 전방 부재 등)",
      adv_bp_title: "{name} 중심 완성형 3인 조합 블루프린트",
      adv_bp_sub: "서로 다른 매크로 조합 구조 포함 · 카드 클릭 시 3인 진단으로 이동",
      adv_partner_title: "최고의 2번 파트너 · Top {n}",
      adv_partner_sub: "다양한 3픽 조합에서의 기대 승률과 아키타입 페어 시너지 종합 평가",
      adv_eval_axes_title: "9축 전술 시너지 기여도 (M0 단독 기준선 대비)",
      adv_eval_axes_sub: "초록 우측 = 긍정적 시너지 보너스 · 빨강 좌측 = 구조적 결함 또는 중복 패널티",
      adv_eval_pairs_title: "스쿼드 내 실전 듀오 시너지 증거 (표본 ≥ 10경기)",
      adv_eval_swaps_title: "원클릭 교체 업그레이드 제안",
      adv_eval_swaps_sub: "교체 적용을 클릭하면 즉시 조합이 업그레이드되고 재계산됩니다",

      // Action Buttons
      btn_add_diag: "진단 추가",
      btn_pick_2nd: "2픽 선택",
      btn_apply_swap: "교체 적용",
      btn_view_detail: "상세",
      btn_load_advisor: "조합 추천기에서 열기",
      btn_back: "← 돌아가기",

      // Shared Table Columns
      col_rank: "#",
      col_grade: "등급",
      col_champion: "챔피언",
      col_archetype: "실증 아키타입",
      col_subclass: "공식 세부 역할",
      col_solo_wr: "단독 Top 3",
      col_pred_wr: "예상 Top 3",
      col_synergy: "시너지 Δ",
      col_pred_place: "예상 순위",
      col_reasons: "핵심 추천 이유",
      col_warnings: "충돌 / 경고 사유",
      col_action: "작업",
      col_exp_3man: "3인 기대 Top 3",
      col_exp_syn: "기대 시너지 Δ",
      col_arch_pair: "아키타입 페어 Δ",
      col_swap_out: "교체 대상",
      col_swap_in: "추천 영입",
      col_new_wr: "신규 Top 3",
      col_delta_wr: "승률 증분",
      col_pair: "듀오 페어",
      col_games: "게임 수",
      col_actual_wr: "실제 Top 3",
      col_m0_wr: "M0 기대치",
      col_eb_delta: "EB 초과 Δ",
      col_entropy: "다양성 엔트로피 H",
      col_avg_place: "평균 순위",
      col_win_rate: "Top 3 승률",
      col_top1_rate: "1등 비율",
      col_ban_rate: "밴률",
      col_kda: "K / D / A",
      col_dpm: "분당 피해량",
      col_mech_badges: "스킬 메커니즘 태그",
      col_team_size: "모드",
      col_team_dmg: "팀 평균 피해",
      col_duo_core: "팀 내 듀오 코어",
      col_full_comp: "3인 완성 조합",

      // Tab 2: Taxonomy & Mechanics
      tax_arch_title: "3×6 아레나 8대 실증 행동 아키타입",
      tax_arch_sub: "소프트 GMM 클러스터링으로 도출 (KR/EUW1/NA1 서버 간 코사인 유사도 0.9982). 카드 클릭 시 필터링.",
      tax_pairs_title: "8×8 아키타입 페어 초과 시너지",
      tax_pairs_sub: "Match-Grouped OOF로 M0 단독 체급을 통제한 순수 시너지",
      tax_triplets_title: "3인 매크로 아키타입 조합 순위",
      tax_triplets_sub: "최고의 상호보완 구조 및 최악의 역상성 구조",
      tax_table_title: "173 챔피언 실증 포지션 & 메커니즘 분해 도감",
      tax_count_fmt: "패치 {patch} · 챔피언 {n}명",
      tax_all_arch: "전체 아키타입",
      tax_search_ph: "챔피언 또는 역할군 검색...",
      tax_pos_pairs: "최고 시너지 페어 Top 8",
      tax_neg_pairs: "중복/역상성 패널티 Top 6",
      tax_pos_triplets: "최강 매크로 3인 구조 Top 8",
      tax_neg_triplets: "최약 매크로 3인 구조 Top 6",
      tax_sec_build: "보조 성향: {arch} ({pct}%)",
      tax_reps: "대표: {reps}",

      // Tab 3: Champions & Comps
      meta_title: "패치 챔피언 티어표",
      meta_sub: "표 헤더를 클릭해 원하는 지표로 오름/내림차순 정렬 · 챔피언 클릭 시 상세 페이지 이동",
      meta_all_queues: "전체 큐",
      meta_min_games: "최소 경기",
      meta_search_ph: "챔피언 검색...",
      meta_duos_title: "아군 듀오 시너지 코어",
      meta_comps_title: "3인 완성 조합 통계",

      // Tab 4: Personal Match Review & Modal
      review_title: "개인 아레나 전적 복기",
      review_sub: "Riot ID(닉네임#태그)를 입력해 최근 아레나 기록과 증강/아이템을 확인하세요 (마우스 오버 시 상세 공식 표시)",
      review_ph: "예: Faker#KR1",
      review_btn: "전적 검색",
      review_samples: "로컬 샘플 플레이어:",
      review_loading: "{rid} ({plat}) 아레나 전적 조회 중...",
      review_empty: "표시할 아레나 매치가 없습니다.",
      review_games: "최근 경기",
      review_avg_p: "평균 순위",
      review_wr: "Top 3 승률",
      review_top1: "1등 횟수",
      review_mates: "팀원: {mates}",
      review_dmg: "피해량 {v}",
      review_taken: "받은 피해 {v}",
      source_riot_live: "Riot 실시간 API",
      source_local_cache: "로컬 인덱스",
      source_fallback: "대체 캐시",
      modal_default_title: "매치 상세",
      modal_close_aria: "닫기",
      modal_match_title: "매치 · {id}",
      modal_bans_label: "밴 ({n}):",
      modal_ban_title: "밴: {name}",
      modal_team_label: "팀 #{id}",

      // Tab 5: Arena Codex
      codex_title: "아레나 증강 & 아이템 도감 (순수 백과사전)",
      codex_sub: "LoLalytics / OP.GG 스타일의 간결한 아이콘+이름 보기. 마우스를 올리면 공식 수치와 능력치 색상이 포함된 상세 툴팁이 표시됩니다.",
      codex_augments: "아레나 증강",
      codex_items: "아레나 & 프리즘 아이템",
      codex_all: "전체",
      codex_prismatic: "프리즘",
      codex_gold: "골드",
      codex_silver: "실버",
      codex_special: "특수",
      codex_anvil_items: "능력치 모루",
      codex_arena_var: "아레나 전용",
      codex_guardian: "수호자 시작템",
      codex_all_arena: "아레나 전체",
      codex_search_aug: "증강 이름 또는 효과 검색 (한국어 / 영어 / 중국어)...",
      codex_search_item: "아이템 이름 또는 효과 검색 (한국어 / 영어 / 중국어)...",
      codex_count_aug: "패치 {patch} · 총 {n}개 증강 (마우스 오버로 상세 확인)",
      codex_count_item: "패치 {patch} · 총 {n}개 아이템 (마우스 오버로 상세 확인)",

      // Dedicated Champion Detail Page
      detail_loading: "챔피언 상세 정보 로딩 중...",
      detail_rank: "패치 #{rank} / {total}위",
      detail_base_stats: "기본 능력치 & 역할군 프로필",
      detail_arch_dist: "8대 실증 아키타입 소프트 확률 분포",
      detail_mech_card: "분해된 스킬 메커니즘 지표",
      detail_best_partners: "최적 시너지 파트너 (M3c 3인 유연성)",
      detail_blueprints: "추천 3인 완성 블루프린트",
      detail_hist_best: "실전 최고 아군 페어 (EB 초과 승률)",
      detail_hist_worst: "실전 역상성 비추천 페어",
      detail_anvil_card: "로컬 전용: 능력치 모루(Stat Anvil) ITT 프로필",
      detail_spell_style: "기본 공격 vs 스킬 비중",
      detail_spell_ratio_fmt: "기본 공격 {aa}% / 스킬 {spell}%",
      detail_base_stats_fmt:
        "체력 {hp} (+{hpLvl}/레벨) · 공격력 {ad} · 방어력 {armor} · 마법 저항력 {mr} · 사거리 {range} · 이동 속도 {ms}",
      detail_cos_fmt: "코사인 {v}",
      detail_cc_spells: "하드 CC 스킬",
      detail_aoe_spells: "광역(AoE) 스킬",
      detail_mob_spells: "이동/기동 스킬",

      // Tab 6: Local Private Stat Anvil Lab
      anvil_banner_title: "로컬 전용 · 능력치 모루 연구실 (ITT 생존자 편향 통제)",
      anvil_banner_sub:
        "로컬 전용 연구 도구입니다 (공개 사이트에서는 완전히 비활성화됨). 모든 핵심 지표는 조각의 검 생존자 편향을 배제한 ITT 전체 표본 기준입니다.",
      anvil_unavailable: "모루 모델(anvil_model.json)을 아직 사용할 수 없습니다.",
      anvil_regime_title: "모루 인원수(X = 0 / 1 / 2 / 3)별 스쿼드 리스크-리턴",
      anvil_regime_x0: "X = 0 (일반)",
      anvil_regime_xn: "X = {x} 모루",
      anvil_pill_x: "모루 {x}명",
      anvil_sb_short: "완성률",
      anvil_advisor_title: "X ∈ {1, 2, 3}명 모루 고정 조합 추천기",
      anvil_advisor_sub:
        "팀 내 모루 빌드 인원 X를 지정하고 각 챔피언의 모루/호위 역할을 전환하여 일반 0모루 대비 순위 급등락을 확인하세요!",
      anvil_slots_label: "목표 모루 인원 X:",
      anvil_goal_top3: "목표: Top 3 안정성",
      anvil_goal_top1: "목표: 1등(우승) 고점",
      anvil_role_carrier: "모루 담당",
      anvil_role_escort: "일반 호위",
      anvil_toggle_hint: "역할 배지를 클릭하여 모루 / 호위를 전환할 수 있습니다",
      anvil_risers: "0모루 대비 우선순위 급상승 Top 5",
      anvil_fallers: "0모루 대비 우선순위 급하락 Top 5",
      anvil_assign_title: "최적 모루 담당자 배정 시뮬레이션 (전체 C(3, X) 조합)",
      anvil_assign_heading: "최적 모루 담당자 배정 시뮬레이션 (모루 {x}명 · 전체 C(3, {x}) 조합)",
      anvil_rec_heading: "모루 {x}명 · {role} 추천 Top {n}",
      anvil_shift_meta: "{arch} · Top 3 {wr}",
      anvil_vs_x0: "일반 0모루 기준: 등급 {grade} · 예상 Top 3 {wr} · 평균 순위 #{place}",
      anvil_table_title: "173 챔피언 모루(Stat Anvil) ITT 성능 차이 순위표",
      anvil_table_sub: "컬럼 헤더를 클릭해 정렬 · *조건부 1등률은 조각의 검(220012) 완성 후 생존 조건부 확률입니다",
      anvil_tier_all: "전체 모루 티어",
      anvil_min_games: "최소 모루 경기",
      col_anvil_tier: "모루 티어",
      col_anvil_games: "모루 경기",
      col_anvil_rate: "모루 비율",
      col_sb_rate: "조각의검 완성률",
      col_itt_top3: "ITT Top 3",
      col_std_top3: "일반 Top 3",
      col_lift_top3: "Top 3 증분",
      col_itt_top1: "ITT 1등",
      col_lift_top1: "1등 증분",
      col_cond_top1: "완성 후 1등*",
      col_escort_x1: "1모루 호위",
      col_escort_x2: "2모루 버팀목",
      col_rank_shift: "0모루 대비",
      col_pred_top1: "예상 1등",
      col_carrier_sb: "모루 완성률",
      col_slot_role: "배정 역할",

      // Riot Games Legal Jibber Jabber (mandatory English text)
      disclaimer_footer:
        "LoL Arena Analytics isn't endorsed by Riot Games and doesn't reflect the views or opinions of Riot Games or anyone officially involved in producing or managing Riot Games properties. Riot Games, and all associated properties are trademarks or registered trademarks of Riot Games, Inc.",
    },
  },

  // Backwards-compatible alias for any caller accessing I18N.strings
  get strings() {
    return this.ui;
  },

  enums: {
    classes: {
      FIGHTER: { en: "Fighter", zh: "战士", ko: "전사" },
      TANK: { en: "Tank", zh: "坦克", ko: "탱커" },
      MAGE: { en: "Mage", zh: "法师", ko: "마법사" },
      MARKSMAN: { en: "Marksman", zh: "射手", ko: "원거리 딜러" },
      SLAYER: { en: "Slayer", zh: "杀手", ko: "암살/척후" },
      CONTROLLER: { en: "Controller", zh: "控场辅助", ko: "보조술사" },
      SPECIALIST: { en: "Specialist", zh: "特化英雄", ko: "특수 역할군" },
      SUPPORT: { en: "Support", zh: "辅助", ko: "서포터" },
    },

    subclasses: {
      JUGGERNAUT: { en: "Juggernaut", zh: "重装战士", ko: "돌격형 전사" },
      DIVER: { en: "Diver", zh: "冲阵战士", ko: "기동형 전사" },
      VANGUARD: { en: "Vanguard", zh: "先锋坦克", ko: "선봉대" },
      WARDEN: { en: "Warden", zh: "护卫坦克", ko: "수호자" },
      ASSASSIN: { en: "Assassin", zh: "刺客", ko: "암살자" },
      SKIRMISHER: { en: "Skirmisher", zh: "游斗战士", ko: "척후병" },
      BURST: { en: "Burst Mage", zh: "爆发法师", ko: "폭딜 마법사" },
      BATTLEMAGE: { en: "Battlemage", zh: "战斗法师", ko: "전투 마법사" },
      ARTILLERY: { en: "Artillery Mage", zh: "炮台法师", ko: "포킹 마법사" },
      MARKSMAN: { en: "Marksman", zh: "射手", ko: "원거리 딜러" },
      ENCHANTER: { en: "Enchanter", zh: "护阵软辅", ko: "강화형 보조술사" },
      CATCHER: { en: "Catcher", zh: "开团辅控", ko: "포착형 보조술사" },
      SPECIALIST: { en: "Specialist", zh: "特化英雄", ko: "특수 역할군" },
    },

    attackTypes: {
      melee: { en: "Melee", zh: "近战", ko: "근접" },
      ranged: { en: "Ranged", zh: "远程", ko: "원거리" },
    },

    damageTypes: {
      kphysical: { en: "Physical", zh: "物理伤害", ko: "물리 피해" },
      physical: { en: "Physical", zh: "物理伤害", ko: "물리 피해" },
      ad: { en: "Physical", zh: "物理伤害", ko: "물리 피해" },
      kmagic: { en: "Magic", zh: "魔法伤害", ko: "마법 피해" },
      magic: { en: "Magic", zh: "魔法伤害", ko: "마법 피해" },
      ap: { en: "Magic", zh: "魔法伤害", ko: "마법 피해" },
      kmixed: { en: "Mixed", zh: "混合伤害", ko: "혼합 피해" },
      mixed: { en: "Mixed", zh: "混合伤害", ko: "혼합 피해" },
      ktrue: { en: "True", zh: "真实伤害", ko: "고정 피해" },
      true: { en: "True", zh: "真实伤害", ko: "고정 피해" },
    },

    partypes: {
      mana: { en: "Mana", zh: "法力", ko: "마나" },
      "法力": { en: "Mana", zh: "法力", ko: "마나" },
      energy: { en: "Energy", zh: "能量", ko: "기력" },
      "能量": { en: "Energy", zh: "能量", ko: "기력" },
      none: { en: "No Resource", zh: "无消耗", ko: "소모값 없음" },
      "无": { en: "No Resource", zh: "无消耗", ko: "소모값 없음" },
      fury: { en: "Fury", zh: "怒气", ko: "분노" },
      rage: { en: "Rage", zh: "怒气", ko: "분노" },
      "怒气": { en: "Fury", zh: "怒气", ko: "분노" },
      courage: { en: "Courage", zh: "勇气", ko: "용기" },
      "勇气": { en: "Courage", zh: "勇气", ko: "용기" },
      grit: { en: "Grit", zh: "豪意", ko: "투지" },
      "豪意": { en: "Grit", zh: "豪意", ko: "투지" },
      "blood well": { en: "Blood Well", zh: "鲜血魔井", ko: "피의 샘" },
      "鲜血魔井": { en: "Blood Well", zh: "鲜血魔井", ko: "피의 샘" },
      ferocity: { en: "Ferocity", zh: "残暴", ko: "야성" },
      "残暴": { en: "Ferocity", zh: "残暴", ko: "야성" },
      shield: { en: "Shield", zh: "护盾", ko: "보호막" },
      "护盾": { en: "Shield", zh: "护盾", ko: "보호막" },
      flow: { en: "Flow", zh: "剑意", ko: "기류" },
      "剑意": { en: "Flow", zh: "剑意", ko: "기류" },
      heat: { en: "Heat", zh: "热量", ko: "열기" },
      "热量": { en: "Heat", zh: "热量", ko: "열기" },
      "crimson rush": { en: "Crimson Rush", zh: "猩红冲刺", ko: "핏빛 격노" },
      "猩红冲刺": { en: "Crimson Rush", zh: "猩红冲刺", ko: "핏빛 격노" },
    },

    itemCategories: {
      prismatic: { en: "Prismatic", zh: "棱彩装备", ko: "프리즘" },
      anvil: { en: "Stat Anvil", zh: "属性锻体", ko: "능력치 모루" },
      arena_variant: { en: "Arena Tuned", zh: "竞技场特调", ko: "아레나 전용" },
      guardian_starter: { en: "Guardian Starter", zh: "守护者起步", ko: "수호자 시작템" },
      standard: { en: "Standard", zh: "常规装备", ko: "일반 아이템" },
      all_arena: { en: "All Arena", zh: "全部竞技场", ko: "아레나 전체" },
    },

    rarities: {
      kPrismatic: { en: "Prismatic", zh: "棱彩", ko: "프리즘" },
      kGold: { en: "Gold", zh: "黄金", ko: "골드" },
      kSilver: { en: "Silver", zh: "白银", ko: "실버" },
      kBronze: { en: "Bronze", zh: "青铜", ko: "브론즈" },
      kEventChoice: { en: "Special", zh: "事件/特殊", ko: "특수" },
      unknown: { en: "Unknown", zh: "未知", ko: "알 수 없음" },
    },

    queues: {
      "1750": { en: "Arena 3×6 (18p / 6 Teams)", zh: "斗魂竞技场 3×6 (18人6队)", ko: "아레나 3×6 (18인 6팀)" },
      "1740": { en: "Bravery Arena 3×6 (18p / 6 Teams)", zh: "勇敢斗魂 3×6 (18人6队)", ko: "용감한 아레나 3×6 (18인 6팀)" },
      "1700": { en: "Classic Arena 2×8 (16p / 8 Teams)", zh: "经典斗魂 2×8 (16人8队)", ko: "클래식 아레나 2×8 (16인 8팀)" },
      "1710": { en: "Arena (1710)", zh: "斗魂竞技场 (1710)", ko: "아레나 (1710)" },
    },
  },

  archetypes: {
    "抗性承伤前排": { en: "Heavy Resist Tank", zh: "抗性承伤前排", ko: "탱킹 전방 탱커" },
    "远程物理核心": { en: "AD Carry Core", zh: "远程物理核心", ko: "원거리 AD 핵심 딜러" },
    "远程法系/功能控场": { en: "AP Control / Utility Mage", zh: "远程法系/功能控场", ko: "원거리 AP/CC 메이지" },
    "法坦/抗性前排": { en: "AP Bruiser / Tank", zh: "法坦/抗性前排", ko: "AP 브루저/탱커" },
    "团队奶盾软辅": { en: "Enchanter Support", zh: "团队奶盾软辅", ko: "강화형 서포터" },
    "近战物理冲阵战士": { en: "AD Diver / Fighter", zh: "近战物理冲阵战士", ko: "근접 AD 돌진 전사" },
    "远程物理射手": { en: "AD Marksman / Poke", zh: "远程物理射手", ko: "원거리 AD 사수" },
    "护盾治疗保排软辅": { en: "Enchanter Support", zh: "护盾治疗保排软辅", ko: "강화형 서포터" },
    "远程物理持续射核": { en: "AD Marksman", zh: "远程物理持续射核", ko: "원거리 AD 캐리" },
    "远程法系爆发/消耗": { en: "AP Burst / Poke Mage", zh: "远程法系爆发/消耗", ko: "원거리 AP 메이지" },
    "游走消耗/混伤刺客": { en: "Hybrid Assassin / Skirmisher", zh: "游走消耗/混伤刺客", ko: "혼합 암살자/교전형" },
    "物法混伤功能辅助": { en: "Utility Hybrid", zh: "物法混伤功能辅助", ko: "유틸 하이브리드" },
    "重装坦控前排": { en: "Heavy Vanguard Tank", zh: "重装坦控前排", ko: "중장갑 탱커" },
    "肉控坦克前排": { en: "CC Vanguard Tank", zh: "肉控坦克前排", ko: "CC 탱커" },
    "高机动刺客/收割": { en: "Assassin / Finisher", zh: "高机动刺客/收割", ko: "암살자/마무리" },
    "全能战士/重装斗士": { en: "Juggernaut / Bruiser", zh: "全能战士/重装斗士", ko: "돌격형 전사" },
    "保排护卫坦克": { en: "Peel Warden Tank", zh: "保排护卫坦克", ko: "호위 수호 탱커" },
    "功能增益辅助": { en: "Utility Buff Support", zh: "功能增益辅助", ko: "유틸 버프 서포터" },
    "强控开团主坦": { en: "Hard-Engage Main Tank", zh: "强控开团主坦", ko: "강제 이니시 메인 탱커" },
    "续航吸血重装": { en: "Drain-Tank Bruiser", zh: "续航吸血重装", ko: "흡혈 유지력 전사" },
    "远程法系炮台/爆发": { en: "Artillery / Burst Mage", zh: "远程法系炮台/爆发", ko: "포킹/폭딜 원거리 메이지" },
    "近战真伤单挑手": { en: "True-Damage Duelist", zh: "近战真伤单挑手", ko: "고정피해 근접 결투가" },
    "近战法系刺客/战士": { en: "AP Melee Assassin / Fighter", zh: "近战法系刺客/战士", ko: "근접 AP 암살자/전사" },
    "近战物理收割核心": { en: "Melee AD Finisher Core", zh: "近战物理收割核心", ko: "근접 AD 마무리 핵심" },
    "未分类": { en: "Unclassified", zh: "未分类", ko: "미분류" },
  },

  mechanics: {
    knockup: { en: "Knockup / Engage", zh: "击飞/强开", ko: "에어본/이니시" },
    "击飞/强开": { en: "Knockup / Engage", zh: "击飞/强开", ko: "에어본/이니시" },
    ally_hs: { en: "Ally Heal / Shield", zh: "队友奶盾", ko: "아군 회복/보호막" },
    "队友奶盾": { en: "Ally Heal / Shield", zh: "队友奶盾", ko: "아군 회복/보호막" },
    ally_save: { en: "Ally Save / Peel", zh: "保命/增速", ko: "아군 세이브/버프" },
    "保命/增速": { en: "Ally Save / Peel", zh: "保命/增速", ko: "아군 세이브/버프" },
    self_sustain: { en: "Self Sustain", zh: "自我续航", ko: "자가 회복" },
    "自我续航": { en: "Self Sustain", zh: "自我续航", ko: "자가 회복" },
    invuln: { en: "Invuln / Untargetable", zh: "无敌/隐身", ko: "무적/지정불가" },
    "无敌/隐身": { en: "Invuln / Untargetable", zh: "无敌/隐身", ko: "무적/지정불가" },
    anti_tank: { en: "Anti-Tank / %HP", zh: "反坦/真伤", ko: "안티탱커/고정피해" },
    "反坦/真伤": { en: "Anti-Tank / %HP", zh: "反坦/真伤", ko: "안티탱커/고정피해" },
    execute: { en: "Execute / Reset", zh: "斩杀/刷新", ko: "처형/초기화" },
    "斩杀/刷新": { en: "Execute / Reset", zh: "斩杀/刷新", ko: "처형/초기화" },
    polymorphic: { en: "Polymorphic", zh: "多态变形", ko: "다형성" },
    "多态变形": { en: "Polymorphic", zh: "多态变形", ko: "다형성" },
  },

  axes: {
    "前排-后排射程纵深": { en: "Front-to-Back Range Depth", zh: "前排-后排射程纵深", ko: "전후방 사거리 깊이" },
    "普攻与技能输出分化": { en: "Auto-Attack vs Spell Split", zh: "普攻与技能输出分化", ko: "평타/스킬 딜 분화" },
    "物法真伤混伤均衡": { en: "AD / AP / True Damage Mix", zh: "物法真伤混伤均衡", ko: "물리/마법/고정피해 균형" },
    "单奶盾保排 / 避双软辅": { en: "Single Enchanter / Anti-Double-Support", zh: "单奶盾保排 / 避双软辅", ko: "단일 유틸 / 더블 서폿 회피" },
    "救队友与保命机制": { en: "Ally Save & Survival Tools", zh: "救队友与保命机制", ko: "아군 세이브 & 생존기" },
    "抗集火前排支撑": { en: "Frontline Tanking Endurance", zh: "抗集火前排支撑", ko: "전방 탱킹 유지력" },
    "控场开团与机动性": { en: "Hard CC Engage & Mobility", zh: "控场开团与机动性", ko: "CC 이니시 & 기동성" },
    "AOE 消耗与收割压迫": { en: "AoE Poke & Finisher Pressure", zh: "AOE 消耗与收割压迫", ko: "광역 견제 & 마무리 압박" },
    "爆发收割与击杀压制": { en: "Burst & Solo-Kill Pressure", zh: "爆发收割与击杀压制", ko: "폭딜 & 마무리 압박" },
    "原型两两互补协同": { en: "8×8 Realized Archetype Pair Synergy", zh: "原型两两互补协同", ko: "8×8 실증 아키타입 페어 시너지" },
    "8×8 实证原型配对协同": { en: "8×8 Realized Archetype Pair Synergy", zh: "8×8 实证原型配对协同", ko: "8×8 실증 아키타입 페어 시너지" },
  },

  anvilTiers: {
    "S-锻体天选": { en: "S · Anvil Chosen", zh: "S-锻体天选", ko: "S · 모루 특화" },
    "A-搏鸡利器": { en: "A · Top-1 Gamble", zh: "A-搏鸡利器", ko: "A · 1등 승부수" },
    "B-可玩过渡": { en: "B · Playable", zh: "B-可玩过渡", ko: "B · 무난함" },
    "C-常规更稳": { en: "C · Standard Better", zh: "C-常规更稳", ko: "C · 일반 빌드 권장" },
  },
};

function getLang() {
  return SUPPORTED_LANGS.has(I18N.lang) ? I18N.lang : "en";
}

function t(key, params = {}) {
  const lang = getLang();
  const dict = I18N.ui[lang] || I18N.ui.en;
  let str = dict[key] ?? I18N.ui.en[key] ?? key;
  for (const [k, v] of Object.entries(params)) {
    str = str.replaceAll(`{${k}}`, String(v));
  }
  return str;
}

/* --- Enum & Domain Formatters --- */

function subclassLabel(raw) {
  if (!raw) return "—";
  const lang = getLang();
  const key = String(raw).trim().toUpperCase();
  const entry = I18N.enums.subclasses[key] || I18N.enums.classes[key];
  return (entry && entry[lang]) || String(raw);
}

function attackTypeLabel(raw) {
  if (!raw) return "";
  const lang = getLang();
  const key = String(raw).trim().toLowerCase();
  const entry = I18N.enums.attackTypes[key];
  return (entry && entry[lang]) || String(raw);
}

function damageTypeLabel(raw) {
  if (!raw) return "";
  const lang = getLang();
  const key = String(raw).trim().toLowerCase();
  const entry = I18N.enums.damageTypes[key];
  return (entry && entry[lang]) || String(raw);
}

function partypeLabel(raw) {
  if (!raw) return "";
  const lang = getLang();
  const str = String(raw).trim();
  const entry = I18N.enums.partypes[str] || I18N.enums.partypes[str.toLowerCase()];
  return (entry && entry[lang]) || str;
}

function itemCatLabel(raw) {
  if (!raw) return "";
  const lang = getLang();
  const key = String(raw).trim().toLowerCase();
  const entry = I18N.enums.itemCategories[key];
  return (entry && entry[lang]) || String(raw);
}

function queueLabel(qObj) {
  if (!qObj) return "";
  const lang = getLang();
  const langField = qObj[`label_${lang}`] || qObj[`queue_label_${lang}`];
  if (langField) return String(langField);
  const qid = qObj.queue_id != null ? String(qObj.queue_id) : "";
  if (qid && I18N.enums.queues[qid]) {
    return I18N.enums.queues[qid][lang] || I18N.enums.queues[qid].en;
  }
  if (qObj.label) return String(qObj.label);
  if (qObj.queue_label) return String(qObj.queue_label);
  return qid ? t("queue_fallback", { id: qid }) : "";
}

/* --- Champion, Archetype, Mechanic, Axis, Anvil, Codex Formatters --- */

function champName(obj) {
  if (!obj) return "";
  const lang = getLang();
  if (lang === "zh") return obj.name_zh || obj.champion_name_zh || obj.name_en || obj.champion_name_en || "";
  if (lang === "ko") {
    return obj.name_ko || obj.champion_name_ko || obj.name_en || obj.champion_name_en || obj.name_zh || "";
  }
  return obj.name_en || obj.champion_name_en || obj.name_zh || obj.champion_name_zh || "";
}

function champTitle(obj) {
  if (!obj) return "";
  const lang = getLang();
  if (lang === "zh") return obj.title_zh || "";
  if (lang === "ko") return obj.title_ko || obj.title_en || "";
  return obj.title_en || "";
}

function champSubLabel(obj) {
  if (!obj) return "";
  const ttl = champTitle(obj);
  if (ttl) return ttl;
  if (obj.official_subclass || obj.official_class) {
    return subclassLabel(obj.official_subclass || obj.official_class);
  }
  return "";
}

function archLabel(rawName) {
  if (!rawName) return "—";
  const lang = getLang();
  const raw = String(rawName).trim();
  if (I18N.archetypes[raw]) return I18N.archetypes[raw][lang] || raw;
  const m = raw.match(/^(.+?)\s*(#\d+)$/);
  if (m && I18N.archetypes[m[1]]) {
    return `${I18N.archetypes[m[1]][lang]} ${m[2]}`;
  }
  if (raw.includes(" + ")) {
    return raw
      .split(" + ")
      .map((part) => archLabel(part.trim()))
      .join(" + ");
  }
  return raw;
}

function mechLabel(key) {
  if (!key) return "";
  const lang = getLang();
  if (I18N.mechanics[key]) return I18N.mechanics[key][lang] || key;
  return key;
}

function axisLabel(rawAxis, fallbackLabel = "") {
  const lang = getLang();
  if (rawAxis && I18N.axes[rawAxis]) {
    return I18N.axes[rawAxis][lang] || rawAxis;
  }
  return fallbackLabel || rawAxis || "";
}

function anvilTierLabel(rawTier) {
  if (!rawTier) return "—";
  const lang = getLang();
  return (I18N.anvilTiers[rawTier] && I18N.anvilTiers[rawTier][lang]) || rawTier;
}

function augName(a) {
  if (!a) return "";
  const lang = getLang();
  if (lang === "zh") return a.name_zh || a.name_en || (a.augment_id ? t("fallback_augment_name", { id: a.augment_id }) : "");
  if (lang === "ko") {
    return a.name_ko || a.name_en || (a.augment_id ? t("fallback_augment_name", { id: a.augment_id }) : a.name_zh || "");
  }
  if (a.name_en) return a.name_en;
  if (a.augment_id && (!a.name_zh || String(a.name_zh).startsWith("强化 #"))) {
    return t("fallback_augment_name", { id: a.augment_id });
  }
  return a.name_zh || "";
}

function augRarityLabel(a) {
  if (!a) return "";
  const lang = getLang();
  const raw = String(a.rarity || "");
  if (raw && I18N.enums.rarities[raw]) {
    return I18N.enums.rarities[raw][lang] || raw;
  }
  if (lang === "zh") return a.rarity_zh || raw;
  if (lang === "ko") return a.rarity_ko || a.rarity_en || raw;
  return a.rarity_en || raw;
}

function itemName(it) {
  if (!it) return "";
  const lang = getLang();
  if (lang === "zh") return it.name_zh || it.name_en || (it.item_id ? t("fallback_item_name", { id: it.item_id }) : "");
  if (lang === "ko") {
    return it.name_ko || it.name_en || (it.item_id ? t("fallback_item_name", { id: it.item_id }) : it.name_zh || "");
  }
  if (it.name_en) return it.name_en;
  if (it.item_id && (!it.name_zh || String(it.name_zh).startsWith("装备 #"))) {
    return t("fallback_item_name", { id: it.item_id });
  }
  return it.name_zh || "";
}

function richTooltipHtml(obj) {
  if (!obj) return "";
  const lang = getLang();
  if (lang === "zh") return obj.rich_zh || obj.desc_zh || obj.description_plain || "";
  if (lang === "ko") return obj.rich_ko || obj.desc_ko || obj.rich_en || obj.desc_en || "";
  return obj.rich_en || obj.desc_en || obj.rich_zh || obj.description_plain || "";
}

function applyStaticI18n() {
  const lang = getLang();
  document.documentElement.lang = lang === "zh" ? "zh-CN" : lang === "ko" ? "ko" : "en";
  document.title = t("page_title");

  document.querySelectorAll("[data-i18n]").forEach((el) => {
    const key = el.dataset.i18n;
    if (key) el.textContent = t(key);
  });
  document.querySelectorAll("[data-i18n-ph]").forEach((el) => {
    const key = el.dataset.i18nPh;
    if (key) el.placeholder = t(key);
  });
  document.querySelectorAll("[data-i18n-title]").forEach((el) => {
    const key = el.dataset.i18nTitle;
    if (key) el.title = t(key);
  });
  document.querySelectorAll("[data-i18n-aria]").forEach((el) => {
    const key = el.dataset.i18nAria;
    if (key) el.setAttribute("aria-label", t(key));
  });
  document.querySelectorAll("[data-anvil-tier]").forEach((el) => {
    const rawTier = el.dataset.anvilTier;
    if (rawTier) el.textContent = anvilTierLabel(rawTier);
  });
  document.querySelectorAll("#lang-switcher .lang-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.lang === lang);
  });
}
