"""Fine-grained champion mechanic decomposition from Meraki kits, CDragon ratings & Arena telemetry.

Combines two strictly separated layers so CV benchmarks remain 100% leak-free:
1. Layer A — Static Kit Mechanics (19 pre-game features per champion for all 173/173 champions):
   Extracted deterministically from Meraki `abilities[P/Q/W/E/R]` + `stats` + CDragon
   `playstyleInfo` + DDragon stats fallback for newest champions missing from Meraki.
2. Layer B — Realized Arena Telemetry Mechanics (12 behavioral challenge rates per champion):
   Row-wise parsed from `fact_arena_participants.challenges_json` once, then aggregated
   per champion strictly inside training folds (with Empirical Bayes shrinkage) during CV,
   and across the full dataset for the offline Champion Mechanic Atlas.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl

from lol_analysis.config import Settings
from lol_analysis.research.clustering import _normalized_entropy

STATIC_MECHANIC_FEATURES: list[str] = [
    "playstyle_damage",
    "playstyle_durability",
    "playstyle_cc",
    "playstyle_mobility",
    "playstyle_utility",
    "style_spell_ratio",
    "attack_range_norm",
    "kit_hard_cc_spells",
    "kit_knockup_displace",
    "kit_ally_heal_shield",
    "kit_ally_buff_save",
    "kit_self_sustain",
    "kit_mobility_spells",
    "kit_invuln_untargetable",
    "kit_percent_hp_or_true",
    "kit_execute_reset",
    "kit_aoe_spell_count",
    "kit_max_spell_range_norm",
    "kit_base_ehp_lvl18_norm",
]

TELEMETRY_MECHANIC_FEATURES: list[str] = [
    "tel_immob_per_min",
    "tel_pick_cc_per_min",
    "tel_displace_per_min",
    "tel_skillshot_hit_per_min",
    "tel_dodge_agility_per_min",
    "tel_frontline_survive",
    "tel_ally_save_rate",
    "tel_solo_kill_rate",
    "tel_phys_ratio",
    "tel_magic_ratio",
    "tel_true_ratio",
    "tel_mate_hs_ratio",
]

SQUAD_MECHANIC_FEATURE_NAMES: list[str] = [
    "sq_hard_cc_sum",
    "sq_hard_cc_max",
    "sq_knockup_count",
    "sq_ally_hs_count",
    "sq_double_ally_hs",
    "sq_ally_buff_save_count",
    "sq_self_sustain_sum",
    "sq_invuln_count",
    "sq_anti_tank_count",
    "sq_anti_tank_has",
    "sq_execute_reset_count",
    "sq_aoe_sum",
    "sq_aoe_max",
    "sq_mobility_sum",
    "sq_mobility_min",
    "sq_durability_sum",
    "sq_durability_max",
    "sq_durability_min",
    "sq_durability_std",
    "sq_ehp_max",
    "sq_ehp_mean",
    "sq_range_mean",
    "sq_range_max",
    "sq_range_min",
    "sq_range_spread",
    "sq_max_spell_range_max",
    "sq_max_spell_range_mean",
    "sq_style_spell_mean",
    "sq_style_spell_std",
    "sq_playstyle_dmg_sum",
    "sq_playstyle_cc_sum",
    "sq_playstyle_util_sum",
    "sq_phys_mean",
    "sq_magic_mean",
    "sq_true_mean",
    "sq_dmg_type_entropy",
    "sq_tel_immob_sum",
    "sq_tel_immob_max",
    "sq_tel_pick_cc_sum",
    "sq_tel_displace_max",
    "sq_tel_skillshot_sum",
    "sq_tel_dodge_mean",
    "sq_tel_frontline_max",
    "sq_tel_frontline_sum",
    "sq_tel_ally_save_max",
    "sq_tel_mate_hs_max",
    "sq_tel_mate_hs_second",
    "sq_tel_solo_kill_max",
]

SQUAD_MECHANIC_LABELS_ZH: dict[str, str] = {
    "sq_hard_cc_sum": "全队硬控技能总数",
    "sq_hard_cc_max": "队内最高单卡硬控数",
    "sq_knockup_count": "击飞/位移强开英雄数",
    "sq_ally_hs_count": "技能含队友奶盾人数",
    "sq_double_ally_hs": "双奶盾冗余标记",
    "sq_ally_buff_save_count": "队友保命/增益技能人数",
    "sq_self_sustain_sum": "队内自回血/吸血人数",
    "sq_invuln_count": "无敌/不可选中/隐身人数",
    "sq_anti_tank_count": "百分比/真伤/破抗反坦人数",
    "sq_anti_tank_has": "是否具备反坦核心",
    "sq_execute_reset_count": "斩杀/刷新收割英雄数",
    "sq_aoe_sum": "全队 AOE 技能总数",
    "sq_aoe_max": "队内最高 AOE 技能数",
    "sq_mobility_sum": "全队位移技能总数",
    "sq_mobility_min": "队内最低机动性（短腿风险）",
    "sq_durability_sum": "全队官方耐久总和",
    "sq_durability_max": "队内最高前排耐久",
    "sq_durability_min": "队内最低脆皮耐久",
    "sq_durability_std": "前排/后排坦度分化度",
    "sq_ehp_max": "队内最高 18 级基础有效血量",
    "sq_ehp_mean": "全队平均 18 级基础有效血量",
    "sq_range_mean": "全队平均普攻射程",
    "sq_range_max": "队内最长普攻射程",
    "sq_range_min": "队内最短普攻射程",
    "sq_range_spread": "前排-后排射程跨度",
    "sq_max_spell_range_max": "队内最远技能射程",
    "sq_max_spell_range_mean": "全队平均最远技能射程",
    "sq_style_spell_mean": "技能型/普攻型倾向均值",
    "sq_style_spell_std": "普攻与技能输出结构分化",
    "sq_playstyle_dmg_sum": "全队官方伤害评分总和",
    "sq_playstyle_cc_sum": "全队官方控制评分总和",
    "sq_playstyle_util_sum": "全队官方功能评分总和",
    "sq_phys_mean": "全队实测物理伤害占比",
    "sq_magic_mean": "全队实测魔法伤害占比",
    "sq_true_mean": "全队实测真实伤害占比",
    "sq_dmg_type_entropy": "全队物法混伤均衡熵",
    "sq_tel_immob_sum": "全队实测分均硬控总和",
    "sq_tel_immob_max": "队内最强实测控场核心",
    "sq_tel_pick_cc_sum": "全队实测配合控杀能力",
    "sq_tel_displace_max": "队内最强实测位移开团",
    "sq_tel_skillshot_sum": "全队实测非指向性消耗频次",
    "sq_tel_dodge_mean": "全队实测高机动躲技能均值",
    "sq_tel_frontline_max": "队内最强实测抗集火前排",
    "sq_tel_frontline_sum": "全队实测抗集火前排总和",
    "sq_tel_ally_save_max": "队内最强实测救队友保排",
    "sq_tel_mate_hs_max": "队内主奶盾强度",
    "sq_tel_mate_hs_second": "队内次奶盾强度（检测双软辅）",
    "sq_tel_solo_kill_max": "队内最强单挑/刺杀核心",
}

# Deterministic wiki-language mechanic matchers for Meraki ability descriptions
_RE_HARD_CC = re.compile(
    r"\b(stuns?|stunned|roots?|rooted|snares?|snared|airborne|knocks?\s+(?:them\s+)?(?:up|back|aside|away)|"
    r"pulls?|taunts?|taunted|fears?|feared|flee(?:s|ing)?|charms?|charmed|suppress(?:es|ed)?|"
    r"asleep|drowsy|polymorphs?|stasis|berserk|disarms?|suspends?|suspended)\b",
    re.IGNORECASE,
)
_RE_KNOCKUP_DISPLACE = re.compile(
    r"\b(airborne|knocks?\s+(?:them\s+|nearby\s+enemies\s+|enemies\s+)?(?:up|back|aside|away)|"
    r"knockup|knockback|pulls?\s+(?:them|enemies|targets)|drags?|flings?|displac(?:es|ed|ing))\b",
    re.IGNORECASE,
)
_RE_HEAL_SHIELD = re.compile(
    r"\b(heals?|healed|healing|shields?|shielded|shielding|restores?\s+health)\b", re.IGNORECASE
)
_RE_ALLY_SAVE_BUFF = re.compile(
    r"\b(invulnerab\w*|reviv\w*|resurrect\w*|untargetable|cleans(?:es|ing)|bonus\s+movement\s+speed|"
    r"bonus\s+attack\s+speed|damage\s+reduction)\b",
    re.IGNORECASE,
)
_RE_SELF_SUSTAIN = re.compile(
    r"\b(heals?\s+(?:himself|herself|itself|themselves|for)|life\s*steal|omnivamp|spell\s*vamp|"
    r"drains?\s+health|restores?\s+(?:his|her|its|their)?\s*health|grants?\s+(?:himself|herself|itself)\s+a\s+shield|"
    r"gains?\s+a\s+shield)\b",
    re.IGNORECASE,
)
_RE_MOBILITY = re.compile(
    r"\b(dashes?|blinks?|leaps?|lunges?|vaults?|teleports?|tumbles?|warps?|hops?\s+to|jumps?\s+to)\b",
    re.IGNORECASE,
)
_RE_INVULN_UNTARGET = re.compile(
    r"\b(invulnerab\w*|untargetable|stasis|resurrect\w*|reviv\w*|invisib\w*|camouflage|stealth)\b",
    re.IGNORECASE,
)
_RE_ANTI_TANK = re.compile(
    r"(%\s*(?:of\s+)?(?:the\s+)?(?:target'?s?\s+)?(?:maximum|current)\s+health|"
    r"true\s+damage|reduces?\s+(?:the\s+)?(?:target'?s?\s+)?(?:armor|magic\s+resistance)|"
    r"armor\s+reduction|magic\s+resistance\s+reduction|armor\s+penetration)",
    re.IGNORECASE,
)
_RE_EXECUTE_RESET = re.compile(
    r"\b(missing\s+health|executes?\s+(?:enemies|champions|targets|them)|"
    r"resets?\s+(?:the\s+)?cooldown|cooldown\s+(?:is\s+)?reset|takedown\w*)\b",
    re.IGNORECASE,
)

_AOE_SPELL_EFFECTS = {"spellaoe", "area of effect", "aoe", "aoedot"}


def _parse_numeric_range(raw_range: Any) -> float:
    if raw_range is None:
        return 0.0
    if isinstance(raw_range, (int, float)):
        return float(raw_range)
    s = str(raw_range)
    nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", s)]
    return max(nums) if nums else 0.0


def _compute_lvl18_ehp_from_meraki(stats_dict: dict[str, Any]) -> float:
    def _val(key: str, default_flat: float, default_lvl: float) -> float:
        entry = stats_dict.get(key)
        if not isinstance(entry, dict):
            return default_flat + 17.0 * default_lvl
        return float(entry.get("flat", default_flat) or default_flat) + 17.0 * float(
            entry.get("perLevel", default_lvl) or default_lvl
        )

    hp18 = _val("health", 600.0, 100.0)
    ar18 = _val("armor", 30.0, 4.0)
    mr18 = _val("magicResistance", 30.0, 1.5)
    avg_res = 0.5 * (ar18 + mr18)
    return hp18 * (1.0 + avg_res / 100.0)


def _compute_lvl18_ehp_from_ddragon(stats_dict: dict[str, Any]) -> float:
    hp18 = float(stats_dict.get("hp", 600.0) or 600.0) + 17.0 * float(
        stats_dict.get("hpperlevel", 100.0) or 100.0
    )
    ar18 = float(stats_dict.get("armor", 30.0) or 30.0) + 17.0 * float(
        stats_dict.get("armorperlevel", 4.0) or 4.0
    )
    mr18 = float(stats_dict.get("spellblock", 30.0) or 30.0) + 17.0 * float(
        stats_dict.get("spellblockperlevel", 1.5) or 1.5
    )
    avg_res = 0.5 * (ar18 + mr18)
    return hp18 * (1.0 + avg_res / 100.0)


def _extract_meraki_kit_traits(entry: dict[str, Any], base_attack_range: float) -> dict[str, float]:
    abilities = entry.get("abilities") or {}
    hard_cc_slots: set[str] = set()
    mobility_slots: set[str] = set()
    aoe_slots: set[str] = set()

    has_knockup = 0.0
    has_ally_hs = 0.0
    has_ally_save_buff = 0.0
    has_self_sustain = 0.0
    has_invuln = 0.0
    has_anti_tank = 0.0
    has_execute_reset = 0.0
    max_range = float(base_attack_range)

    for slot in ("P", "Q", "W", "E", "R"):
        for ab in abilities.get(slot, []) or []:
            affects = str(ab.get("affects") or "")
            dmg_type = str(ab.get("damageType") or "")
            se = str(ab.get("spellEffects") or "").strip().lower()
            # Parse strictly `effects[].description` (exclude wiki `notes`, which describe
            # edge-case interactions with enemy untargetability/resurrection/displacement immunity).
            desc_parts = [
                str(e.get("description") or "") for e in (ab.get("effects") or []) if isinstance(e, dict)
            ]
            text = " ".join(desc_parts)

            if se in _AOE_SPELL_EFFECTS or "aoe" in se:
                aoe_slots.add(slot)

            rng = _parse_numeric_range(ab.get("targetRange"))
            if rng > max_range and rng <= 2500.0:
                max_range = rng

            if _RE_HARD_CC.search(text):
                hard_cc_slots.add(slot)
            if _RE_KNOCKUP_DISPLACE.search(text):
                has_knockup = 1.0
            if "allies" in affects.lower():
                if _RE_HEAL_SHIELD.search(text):
                    has_ally_hs = 1.0
                if _RE_ALLY_SAVE_BUFF.search(text):
                    has_ally_save_buff = 1.0
            if _RE_SELF_SUSTAIN.search(text):
                has_self_sustain = 1.0
            if _RE_MOBILITY.search(text):
                mobility_slots.add(slot)
            if _RE_INVULN_UNTARGET.search(text):
                has_invuln = 1.0
            if dmg_type == "TRUE_DAMAGE" or _RE_ANTI_TANK.search(text):
                has_anti_tank = 1.0
            if _RE_EXECUTE_RESET.search(text):
                has_execute_reset = 1.0

    ehp18 = _compute_lvl18_ehp_from_meraki(entry.get("stats") or {})
    return {
        "kit_hard_cc_spells": float(len(hard_cc_slots)),
        "kit_knockup_displace": has_knockup,
        "kit_ally_heal_shield": has_ally_hs,
        "kit_ally_buff_save": has_ally_save_buff,
        "kit_self_sustain": has_self_sustain,
        "kit_mobility_spells": float(len(mobility_slots)),
        "kit_invuln_untargetable": has_invuln,
        "kit_percent_hp_or_true": has_anti_tank,
        "kit_execute_reset": has_execute_reset,
        "kit_aoe_spell_count": float(len(aoe_slots)),
        "kit_max_spell_range_norm": min(max(max_range, base_attack_range), 1600.0) / 1600.0,
        "kit_base_ehp_lvl18_norm": min(max(ehp18, 2500.0), 6500.0) / 6500.0,
    }


def build_static_champion_mechanics(
    taxonomy_df: pl.DataFrame,
    *,
    meraki_json_path: Path | None = None,
    ddragon_en_json_path: Path | None = None,
) -> pl.DataFrame:
    """Build deterministic static mechanic table for every champion in `taxonomy_df`."""
    meraki_by_id: dict[int, dict[str, Any]] = {}
    if meraki_json_path and meraki_json_path.exists():
        raw_m = json.loads(meraki_json_path.read_text(encoding="utf-8"))
        for entry in raw_m.values():
            cid = entry.get("id")
            if cid is not None:
                meraki_by_id[int(cid)] = entry

    ddragon_by_id: dict[int, dict[str, Any]] = {}
    if ddragon_en_json_path and ddragon_en_json_path.exists():
        raw_dd = json.loads(ddragon_en_json_path.read_text(encoding="utf-8")).get("data", {})
        for entry in raw_dd.values():
            key = entry.get("key")
            if key is not None and str(key).isdigit():
                ddragon_by_id[int(key)] = entry

    rows: list[dict[str, Any]] = []
    for trow in taxonomy_df.iter_rows(named=True):
        cid = int(trow["champion_id"])
        atk_range = float(trow.get("attack_range") or 175.0)
        p_dmg = float(trow.get("playstyle_damage") or 2.0)
        p_dur = float(trow.get("playstyle_durability") or 2.0)
        p_cc = float(trow.get("playstyle_cc") or 1.0)
        p_mob = float(trow.get("playstyle_mobility") or 1.0)
        p_util = float(trow.get("playstyle_utility") or 1.0)
        style_val = float(trow.get("style") if trow.get("style") is not None else 50.0)

        m_entry = meraki_by_id.get(cid)
        if m_entry is not None:
            kit = _extract_meraki_kit_traits(m_entry, atk_range)
            has_meraki = True
        else:
            # Clean auditable fallback for brand-new champions not yet in Meraki
            dd_stats = (ddragon_by_id.get(cid) or {}).get("stats") or {}
            ehp18 = _compute_lvl18_ehp_from_ddragon(dd_stats)
            kit = {
                "kit_hard_cc_spells": float(max(0.0, p_cc - 0.5)),
                "kit_knockup_displace": 1.0 if p_cc >= 2.5 else 0.0,
                "kit_ally_heal_shield": 1.0 if p_util >= 2.5 else 0.0,
                "kit_ally_buff_save": 1.0 if p_util >= 2.5 else 0.0,
                "kit_self_sustain": 1.0 if p_dur >= 2.0 else 0.0,
                "kit_mobility_spells": float(max(0.0, p_mob - 0.5)),
                "kit_invuln_untargetable": 0.0,
                "kit_percent_hp_or_true": 0.0,
                "kit_execute_reset": 0.0,
                "kit_aoe_spell_count": 2.0,
                "kit_max_spell_range_norm": min(max(atk_range + 400.0, 550.0), 1600.0) / 1600.0,
                "kit_base_ehp_lvl18_norm": min(max(ehp18, 2500.0), 6500.0) / 6500.0,
            }
            has_meraki = False

        rows.append(
            {
                "champion_id": cid,
                "name_zh": str(trow.get("name_zh") or trow.get("name_en") or cid),
                "name_en": str(trow.get("name_en") or ""),
                "official_subclass": str(trow.get("subclass_primary") or ""),
                "attack_type": str(trow.get("attack_type") or ""),
                "damage_type": str(trow.get("damage_type") or ""),
                "has_meraki_kit": has_meraki,
                "playstyle_damage": p_dmg,
                "playstyle_durability": p_dur,
                "playstyle_cc": p_cc,
                "playstyle_mobility": p_mob,
                "playstyle_utility": p_util,
                "style_spell_ratio": min(max(style_val, 0.0), 100.0) / 100.0,
                "attack_range_norm": min(max(atk_range, 125.0), 650.0) / 650.0,
                **kit,
            }
        )

    return pl.DataFrame(rows).sort("champion_id")


def load_static_champion_mechanics(
    settings: Settings,
    taxonomy_df: pl.DataFrame,
    *,
    patch: str = "16.23",
) -> pl.DataFrame:
    """Resolve static cache paths from settings and build the 173-champion mechanic table."""
    raw_dir = settings.static_dir_path / "raw" / patch
    meraki_path = raw_dir / "meraki_champions.json"
    dd_en_path = raw_dir / "ddragon_champion_en_US.json"
    return build_static_champion_mechanics(
        taxonomy_df,
        meraki_json_path=meraki_path if meraki_path.exists() else None,
        ddragon_en_json_path=dd_en_path if dd_en_path.exists() else None,
    )


def parse_participant_challenge_telemetry(participants_df: pl.DataFrame) -> pl.DataFrame:
    """Row-wise parse key Arena telemetry counts from `challenges_json` (zero cross-row leakage)."""
    if participants_df.is_empty():
        return participants_df

    n = participants_df.height
    immob = np.zeros(n, dtype=np.float64)
    pick_cc = np.zeros(n, dtype=np.float64)
    displace = np.zeros(n, dtype=np.float64)
    skillshot = np.zeros(n, dtype=np.float64)
    dodge = np.zeros(n, dtype=np.float64)
    surv_cc = np.zeros(n, dtype=np.float64)
    surv_dmg = np.zeros(n, dtype=np.float64)
    ally_save = np.zeros(n, dtype=np.float64)
    solo_kill = np.zeros(n, dtype=np.float64)

    if "challenges_json" in participants_df.columns:
        raw_list = participants_df["challenges_json"].to_list()
        for idx, raw in enumerate(raw_list):
            if not raw or raw == "{}":
                continue
            try:
                d = json.loads(raw)
            except Exception:
                continue
            if not isinstance(d, dict):
                continue
            immob[idx] = float(d.get("enemyChampionImmobilizations", 0.0) or 0.0)
            pick_cc[idx] = float(d.get("immobilizeAndKillWithAlly", 0.0) or 0.0)
            displace[idx] = float(d.get("knockEnemyIntoTeamAndKill", 0.0) or 0.0)
            skillshot[idx] = float(d.get("skillshotsHit", 0.0) or 0.0)
            dodge[idx] = float(d.get("dodgeSkillShotsSmallWindow", 0.0) or 0.0)
            surv_cc[idx] = float(d.get("survivedThreeImmobilizesInFight", 0.0) or 0.0)
            surv_dmg[idx] = float(d.get("tookLargeDamageSurvived", 0.0) or 0.0)
            ally_save[idx] = float(d.get("saveAllyFromDeath", 0.0) or 0.0)
            solo_kill[idx] = float(d.get("soloKills", 0.0) or 0.0)

    mins = np.clip(
        participants_df["time_played_sec"].fill_null(600).cast(pl.Float64).to_numpy() / 60.0,
        1.0,
        60.0,
    )
    deaths = (
        participants_df["deaths"].fill_null(1).cast(pl.Float64).to_numpy()
        if "deaths" in participants_df.columns
        else np.ones(n, dtype=np.float64)
    )

    phys = participants_df["phys_dmg_ratio"].fill_null(0.33).cast(pl.Float64).to_numpy()
    magic = participants_df["magic_dmg_ratio"].fill_null(0.33).cast(pl.Float64).to_numpy()
    true_r = participants_df["true_dmg_ratio"].fill_null(0.05).cast(pl.Float64).to_numpy()
    mate_hs = (
        participants_df["mate_hs_ratio_log"].fill_null(0.0).cast(pl.Float64).to_numpy()
        if "mate_hs_ratio_log" in participants_df.columns
        else np.zeros(n, dtype=np.float64)
    )

    return participants_df.with_columns(
        [
            pl.Series("tel_immob_per_min", np.log1p(np.clip(immob / mins, 0.0, 20.0))),
            pl.Series("tel_pick_cc_per_min", np.log1p(np.clip(pick_cc / mins, 0.0, 10.0))),
            pl.Series("tel_displace_per_min", np.log1p(np.clip(displace / mins, 0.0, 10.0))),
            pl.Series("tel_skillshot_hit_per_min", np.log1p(np.clip(skillshot / mins, 0.0, 40.0))),
            pl.Series("tel_dodge_agility_per_min", np.log1p(np.clip(dodge / mins, 0.0, 25.0))),
            pl.Series(
                "tel_frontline_survive",
                np.log1p(np.clip((surv_cc + surv_dmg) / np.maximum(deaths + 1.0, 1.0), 0.0, 10.0)),
            ),
            pl.Series("tel_ally_save_rate", np.clip(ally_save, 0.0, 3.0)),
            pl.Series("tel_solo_kill_rate", np.clip(solo_kill, 0.0, 5.0)),
            pl.Series("tel_phys_ratio", np.clip(phys, 0.0, 1.0)),
            pl.Series("tel_magic_ratio", np.clip(magic, 0.0, 1.0)),
            pl.Series("tel_true_ratio", np.clip(true_r, 0.0, 1.0)),
            pl.Series("tel_mate_hs_ratio", mate_hs),
        ]
    )


def aggregate_champion_telemetry_lookup(
    train_parts: pl.DataFrame,
    *,
    prior_weight: float = 10.0,
) -> tuple[dict[int, np.ndarray], np.ndarray]:
    """Compute Empirical-Bayes-shrunk per-champion telemetry mechanic vectors strictly from `train_parts`."""
    n_feat = len(TELEMETRY_MECHANIC_FEATURES)
    if train_parts.is_empty():
        return {}, np.zeros(n_feat, dtype=np.float64)

    mat = np.column_stack(
        [
            train_parts[c].fill_null(0.0).fill_nan(0.0).cast(pl.Float64).to_numpy()
            for c in TELEMETRY_MECHANIC_FEATURES
        ]
    )
    global_vec = mat.mean(axis=0)
    cids = train_parts["champion_id"].to_numpy()

    idxs_by_champ: dict[int, list[int]] = {}
    for idx, cid in enumerate(cids):
        idxs_by_champ.setdefault(int(cid), []).append(idx)

    lookup: dict[int, np.ndarray] = {}
    for cid, idxs in idxs_by_champ.items():
        cnt = float(len(idxs))
        lookup[cid] = (mat[idxs].sum(axis=0) + prior_weight * global_vec) / (cnt + prior_weight)
    return lookup, global_vec


def build_static_mechanic_lookup(
    static_mechanics_df: pl.DataFrame,
) -> tuple[dict[int, np.ndarray], np.ndarray]:
    """Return champion_id -> static mechanic vector (len=19) and global fallback vector."""
    n_feat = len(STATIC_MECHANIC_FEATURES)
    if static_mechanics_df.is_empty():
        return {}, np.zeros(n_feat, dtype=np.float64)
    mat = np.column_stack(
        [
            static_mechanics_df[c].fill_null(0.0).cast(pl.Float64).to_numpy()
            for c in STATIC_MECHANIC_FEATURES
        ]
    )
    global_vec = mat.mean(axis=0)
    cids = static_mechanics_df["champion_id"].to_numpy()
    lookup = {int(cid): mat[i] for i, cid in enumerate(cids)}
    return lookup, global_vec


def build_squad_mechanic_features(
    squad_champs: list[list[int]],
    static_lookup: dict[int, np.ndarray],
    static_fallback: np.ndarray,
    tel_lookup: dict[int, np.ndarray],
    tel_fallback: np.ndarray,
) -> np.ndarray:
    """Build permutation-invariant 3-man squad mechanic coverage & complementarity feature matrix."""
    s_idx = {name: i for i, name in enumerate(STATIC_MECHANIC_FEATURES)}
    t_idx = {name: i for i, name in enumerate(TELEMETRY_MECHANIC_FEATURES)}

    i_pdmg = s_idx["playstyle_damage"]
    i_pdur = s_idx["playstyle_durability"]
    i_pcc = s_idx["playstyle_cc"]
    i_putil = s_idx["playstyle_utility"]
    i_style = s_idx["style_spell_ratio"]
    i_rng = s_idx["attack_range_norm"]
    i_hcc = s_idx["kit_hard_cc_spells"]
    i_ku = s_idx["kit_knockup_displace"]
    i_ahs = s_idx["kit_ally_heal_shield"]
    i_abs = s_idx["kit_ally_buff_save"]
    i_sus = s_idx["kit_self_sustain"]
    i_mob = s_idx["kit_mobility_spells"]
    i_inv = s_idx["kit_invuln_untargetable"]
    i_at = s_idx["kit_percent_hp_or_true"]
    i_exe = s_idx["kit_execute_reset"]
    i_aoe = s_idx["kit_aoe_spell_count"]
    i_mrng = s_idx["kit_max_spell_range_norm"]
    i_ehp = s_idx["kit_base_ehp_lvl18_norm"]

    j_imm = t_idx["tel_immob_per_min"]
    j_pcc = t_idx["tel_pick_cc_per_min"]
    j_dsp = t_idx["tel_displace_per_min"]
    j_skl = t_idx["tel_skillshot_hit_per_min"]
    j_ddg = t_idx["tel_dodge_agility_per_min"]
    j_frt = t_idx["tel_frontline_survive"]
    j_asv = t_idx["tel_ally_save_rate"]
    j_sol = t_idx["tel_solo_kill_rate"]
    j_phy = t_idx["tel_phys_ratio"]
    j_mag = t_idx["tel_magic_ratio"]
    j_tru = t_idx["tel_true_ratio"]
    j_mhs = t_idx["tel_mate_hs_ratio"]

    out = np.zeros((len(squad_champs), len(SQUAD_MECHANIC_FEATURE_NAMES)), dtype=np.float64)
    for row_i, cids in enumerate(squad_champs):
        if not cids:
            s_mat = static_fallback[None, :]
            t_mat = tel_fallback[None, :]
        else:
            s_mat = np.vstack([static_lookup.get(c, static_fallback) for c in cids])
            t_mat = np.vstack([tel_lookup.get(c, tel_fallback) for c in cids])

        ally_hs_cnt = float(s_mat[:, i_ahs].sum())
        anti_tank_cnt = float(s_mat[:, i_at].sum())
        dur = s_mat[:, i_pdur]
        rng = s_mat[:, i_rng]
        style = s_mat[:, i_style]

        phys_m = float(t_mat[:, j_phy].mean())
        mag_m = float(t_mat[:, j_mag].mean())
        true_m = float(t_mat[:, j_tru].mean())
        dmg_ent = _normalized_entropy(np.array([phys_m, mag_m, true_m], dtype=np.float64))

        mhs_sorted = np.sort(t_mat[:, j_mhs])[::-1]
        mhs_max = float(mhs_sorted[0])
        mhs_second = float(mhs_sorted[1]) if len(mhs_sorted) > 1 else 0.0

        out[row_i] = [
            float(s_mat[:, i_hcc].sum()),
            float(s_mat[:, i_hcc].max()),
            float(s_mat[:, i_ku].sum()),
            ally_hs_cnt,
            1.0 if ally_hs_cnt >= 2.0 else 0.0,
            float(s_mat[:, i_abs].sum()),
            float(s_mat[:, i_sus].sum()),
            float(s_mat[:, i_inv].sum()),
            anti_tank_cnt,
            1.0 if anti_tank_cnt >= 1.0 else 0.0,
            float(s_mat[:, i_exe].sum()),
            float(s_mat[:, i_aoe].sum()),
            float(s_mat[:, i_aoe].max()),
            float(s_mat[:, i_mob].sum()),
            float(s_mat[:, i_mob].min()),
            float(dur.sum()),
            float(dur.max()),
            float(dur.min()),
            float(dur.std()),
            float(s_mat[:, i_ehp].max()),
            float(s_mat[:, i_ehp].mean()),
            float(rng.mean()),
            float(rng.max()),
            float(rng.min()),
            float(rng.max() - rng.min()),
            float(s_mat[:, i_mrng].max()),
            float(s_mat[:, i_mrng].mean()),
            float(style.mean()),
            float(style.std()),
            float(s_mat[:, i_pdmg].sum()),
            float(s_mat[:, i_pcc].sum()),
            float(s_mat[:, i_putil].sum()),
            phys_m,
            mag_m,
            true_m,
            dmg_ent,
            float(t_mat[:, j_imm].sum()),
            float(t_mat[:, j_imm].max()),
            float(t_mat[:, j_pcc].sum()),
            float(t_mat[:, j_dsp].max()),
            float(t_mat[:, j_skl].sum()),
            float(t_mat[:, j_ddg].mean()),
            float(t_mat[:, j_frt].max()),
            float(t_mat[:, j_frt].sum()),
            float(t_mat[:, j_asv].max()),
            mhs_max,
            mhs_second,
            float(t_mat[:, j_sol].max()),
        ]
    return out


def build_champion_mechanic_atlas(
    static_mechanics_df: pl.DataFrame,
    participants_with_tel: pl.DataFrame,
    *,
    champion_profiles: pl.DataFrame | None = None,
) -> pl.DataFrame:
    """Produce full 173-champion Mechanic Atlas joining static kits, Arena telemetry, and Phase 1 archetypes."""
    tel_lookup, tel_global = aggregate_champion_telemetry_lookup(participants_with_tel, prior_weight=10.0)
    games_by_champ: dict[int, int] = {}
    if not participants_with_tel.is_empty():
        for cid, cnt in participants_with_tel.group_by("champion_id").len().iter_rows():
            games_by_champ[int(cid)] = int(cnt)

    tel_rows: list[dict[str, Any]] = []
    for cid in static_mechanics_df["champion_id"].to_list():
        cid_i = int(cid)
        vec = tel_lookup.get(cid_i, tel_global)
        row: dict[str, Any] = {"champion_id": cid_i, "arena_games": games_by_champ.get(cid_i, 0)}
        for col, val in zip(TELEMETRY_MECHANIC_FEATURES, vec, strict=False):
            row[col] = round(float(val), 4)
        tel_rows.append(row)

    atlas = static_mechanics_df.join(pl.DataFrame(tel_rows), on="champion_id", how="left")

    if champion_profiles is not None and not champion_profiles.is_empty():
        keep_cols = [
            c
            for c in (
                "champion_id",
                "top1_archetype",
                "top1_prob",
                "top2_archetype",
                "top2_prob",
                "polymorphism_entropy",
                "avg_placement",
                "win_rate",
                "anvil_total_rate",
            )
            if c in champion_profiles.columns
        ]
        atlas = atlas.join(champion_profiles.select(keep_cols), on="champion_id", how="left")
    return atlas.sort("champion_id")
