"""Interactive 3-man Arena Squad Recommender & Comp Diagnostics (Phase 2B Part 1).

Backed directly by the validated Phase 1 + Phase 2A empirical engine:
- Individual champion solo strength (M0 Empirical Bayes baseline)
- 48 fine-grained squad mechanic complementarity features (M3b)
- K*(K+1)/2 realized archetype pairwise interactions (M3a)
- Fitted strictly on OOF M0 residuals (`y - pred_M0`) so every recommendation has an exact,
  transparent, additive attribution in Top-3 win-rate and placement units across tactical axes.
- Persists to a lightweight (~350 KB) pure-JSON `advisor_model.json` that loads in milliseconds
  for both CLI (`lol-arena advise`) and future Riot-compliant Web UI integration.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from itertools import combinations
from typing import TYPE_CHECKING, Any

import numpy as np

from lol_analysis.config import Settings

if TYPE_CHECKING:
    import polars as pl

    from lol_analysis.research.features import ResearchDataset

# Keep inference-time constants & pure-NumPy feature builders local so serving `advisor_model.json`
# in memory-constrained environments (e.g. 961 MiB web server) requires ONLY `numpy` (no sklearn/scipy!).
_STATIC_MECHANIC_FEATURES: list[str] = [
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

_TELEMETRY_MECHANIC_FEATURES: list[str] = [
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

_SQUAD_MECHANIC_FEATURE_NAMES: list[str] = [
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


def _norm_entropy_np(probs: np.ndarray) -> float:
    k = len(probs)
    if k <= 1:
        return 0.0
    p = np.clip(probs, 1e-12, 1.0)
    p = p / p.sum()
    return float(-np.sum(p * np.log(p)) / np.log(k))


def _m0_features_np(
    squad_champs: list[list[int]],
    eb_lookup: dict[int, tuple[float, float]],
    global_place: float,
    global_win: float,
) -> np.ndarray:
    rows: list[list[float]] = []
    for cids in squad_champs:
        vals = [eb_lookup.get(c, (global_place, global_win)) for c in cids] or [
            (global_place, global_win)
        ]
        places = np.array([v[0] for v in vals], dtype=np.float64)
        wins = np.array([v[1] for v in vals], dtype=np.float64)
        rows.append(
            [
                float(places.mean()),
                float(places.min()),
                float(places.max()),
                float(places.std()),
                float(wins.mean()),
                float(wins.min()),
                float(wins.max()),
                float(wins.std()),
            ]
        )
    return np.asarray(rows, dtype=np.float64)


def _arch_pairwise_np(
    squad_champs: list[list[int]],
    arch_lookup: dict[int, tuple[np.ndarray, float]],
    global_vec: np.ndarray,
) -> np.ndarray:
    k = len(global_vec)
    pairs = [(a, b) for a in range(k) for b in range(a, k)]
    out = np.zeros((len(squad_champs), len(pairs)), dtype=np.float64)
    for row_i, cids in enumerate(squad_champs):
        vecs = [arch_lookup.get(c, (global_vec, 0.0))[0] for c in cids]
        if len(vecs) < 2:
            continue
        mat = np.zeros((k, k), dtype=np.float64)
        for u in range(len(vecs)):
            for v in range(u + 1, len(vecs)):
                mat += np.outer(vecs[u], vecs[v])
        for col_i, (a, b) in enumerate(pairs):
            out[row_i, col_i] = mat[a, a] if a == b else mat[a, b] + mat[b, a]
    return out


def _squad_mech_features_np(
    squad_champs: list[list[int]],
    static_lookup: dict[int, np.ndarray],
    static_fallback: np.ndarray,
    tel_lookup: dict[int, np.ndarray],
    tel_fallback: np.ndarray,
) -> np.ndarray:
    s_idx = {name: i for i, name in enumerate(_STATIC_MECHANIC_FEATURES)}
    t_idx = {name: i for i, name in enumerate(_TELEMETRY_MECHANIC_FEATURES)}
    out = np.zeros((len(squad_champs), len(_SQUAD_MECHANIC_FEATURE_NAMES)), dtype=np.float64)
    for row_i, cids in enumerate(squad_champs):
        if not cids:
            s_mat = static_fallback[None, :]
            t_mat = tel_fallback[None, :]
        else:
            s_mat = np.vstack([static_lookup.get(c, static_fallback) for c in cids])
            t_mat = np.vstack([tel_lookup.get(c, tel_fallback) for c in cids])

        ally_hs_cnt = float(s_mat[:, s_idx["kit_ally_heal_shield"]].sum())
        anti_tank_cnt = float(s_mat[:, s_idx["kit_percent_hp_or_true"]].sum())
        dur = s_mat[:, s_idx["playstyle_durability"]]
        rng = s_mat[:, s_idx["attack_range_norm"]]
        style = s_mat[:, s_idx["style_spell_ratio"]]

        phys_m = float(t_mat[:, t_idx["tel_phys_ratio"]].mean())
        mag_m = float(t_mat[:, t_idx["tel_magic_ratio"]].mean())
        true_m = float(t_mat[:, t_idx["tel_true_ratio"]].mean())
        dmg_ent = _norm_entropy_np(np.array([phys_m, mag_m, true_m], dtype=np.float64))

        mhs_sorted = np.sort(t_mat[:, t_idx["tel_mate_hs_ratio"]])[::-1]
        mhs_max = float(mhs_sorted[0])
        mhs_second = float(mhs_sorted[1]) if len(mhs_sorted) > 1 else 0.0

        out[row_i] = [
            float(s_mat[:, s_idx["kit_hard_cc_spells"]].sum()),
            float(s_mat[:, s_idx["kit_hard_cc_spells"]].max()),
            float(s_mat[:, s_idx["kit_knockup_displace"]].sum()),
            ally_hs_cnt,
            1.0 if ally_hs_cnt >= 2.0 else 0.0,
            float(s_mat[:, s_idx["kit_ally_buff_save"]].sum()),
            float(s_mat[:, s_idx["kit_self_sustain"]].sum()),
            float(s_mat[:, s_idx["kit_invuln_untargetable"]].sum()),
            anti_tank_cnt,
            1.0 if anti_tank_cnt >= 1.0 else 0.0,
            float(s_mat[:, s_idx["kit_execute_reset"]].sum()),
            float(s_mat[:, s_idx["kit_aoe_spell_count"]].sum()),
            float(s_mat[:, s_idx["kit_aoe_spell_count"]].max()),
            float(s_mat[:, s_idx["kit_mobility_spells"]].sum()),
            float(s_mat[:, s_idx["kit_mobility_spells"]].min()),
            float(dur.sum()),
            float(dur.max()),
            float(dur.min()),
            float(dur.std()),
            float(s_mat[:, s_idx["kit_base_ehp_lvl18_norm"]].max()),
            float(s_mat[:, s_idx["kit_base_ehp_lvl18_norm"]].mean()),
            float(rng.mean()),
            float(rng.max()),
            float(rng.min()),
            float(rng.max() - rng.min()),
            float(s_mat[:, s_idx["kit_max_spell_range_norm"]].max()),
            float(s_mat[:, s_idx["kit_max_spell_range_norm"]].mean()),
            float(style.mean()),
            float(style.std()),
            float(s_mat[:, s_idx["playstyle_damage"]].sum()),
            float(s_mat[:, s_idx["playstyle_cc"]].sum()),
            float(s_mat[:, s_idx["playstyle_utility"]].sum()),
            phys_m,
            mag_m,
            true_m,
            dmg_ent,
            float(t_mat[:, t_idx["tel_immob_per_min"]].sum()),
            float(t_mat[:, t_idx["tel_immob_per_min"]].max()),
            float(t_mat[:, t_idx["tel_pick_cc_per_min"]].sum()),
            float(t_mat[:, t_idx["tel_displace_per_min"]].max()),
            float(t_mat[:, t_idx["tel_skillshot_hit_per_min"]].sum()),
            float(t_mat[:, t_idx["tel_dodge_agility_per_min"]].mean()),
            float(t_mat[:, t_idx["tel_frontline_survive"]].max()),
            float(t_mat[:, t_idx["tel_frontline_survive"]].sum()),
            float(t_mat[:, t_idx["tel_ally_save_rate"]].max()),
            mhs_max,
            mhs_second,
            float(t_mat[:, t_idx["tel_solo_kill_rate"]].max()),
        ]
    return out

# Group the 48 fine-grained squad mechanic features into intuitive tactical axes for explanation
TACTICAL_AXIS_GROUPS: dict[str, list[str]] = {
    "前排-后排射程纵深": [
        "sq_range_spread",
        "sq_range_max",
        "sq_range_min",
        "sq_range_mean",
        "sq_max_spell_range_max",
        "sq_max_spell_range_mean",
    ],
    "普攻与技能输出分化": [
        "sq_style_spell_std",
        "sq_style_spell_mean",
    ],
    "物法真伤混伤均衡": [
        "sq_dmg_type_entropy",
        "sq_phys_mean",
        "sq_magic_mean",
        "sq_true_mean",
        "sq_anti_tank_count",
        "sq_anti_tank_has",
    ],
    "单奶盾保排 / 避双软辅": [
        "sq_tel_mate_hs_max",
        "sq_tel_mate_hs_second",
        "sq_ally_hs_count",
        "sq_double_ally_hs",
    ],
    "救队友与保命机制": [
        "sq_tel_ally_save_max",
        "sq_ally_buff_save_count",
        "sq_invuln_count",
        "sq_self_sustain_sum",
    ],
    "抗集火前排支撑": [
        "sq_tel_frontline_sum",
        "sq_tel_frontline_max",
        "sq_durability_sum",
        "sq_durability_max",
        "sq_durability_min",
        "sq_durability_std",
        "sq_ehp_max",
        "sq_ehp_mean",
    ],
    "控场开团与机动性": [
        "sq_hard_cc_sum",
        "sq_hard_cc_max",
        "sq_knockup_count",
        "sq_tel_immob_sum",
        "sq_tel_immob_max",
        "sq_tel_pick_cc_sum",
        "sq_tel_displace_max",
        "sq_mobility_sum",
        "sq_mobility_min",
        "sq_tel_dodge_mean",
    ],
    "AOE 消耗与收割压迫": [
        "sq_aoe_sum",
        "sq_aoe_max",
        "sq_execute_reset_count",
        "sq_tel_skillshot_sum",
        "sq_tel_solo_kill_max",
        "sq_playstyle_dmg_sum",
        "sq_playstyle_cc_sum",
        "sq_playstyle_util_sum",
    ],
}

ARCHETYPE_PAIR_AXIS_ZH = "原型两两互补协同"

TACTICAL_AXIS_I18N: dict[str, dict[str, str]] = {
    "前排-后排射程纵深": {
        "key": "range_depth",
        "en": "Front-to-Back Range Depth",
        "zh": "前排-后排射程纵深",
        "ko": "전후방 사거리 깊이",
    },
    "普攻与技能输出分化": {
        "key": "style_split",
        "en": "Auto-Attack vs Spell Split",
        "zh": "普攻与技能输出分化",
        "ko": "평타/스킬 딜 분화",
    },
    "物法真伤混伤均衡": {
        "key": "damage_mix",
        "en": "AD / AP / True Damage Mix",
        "zh": "物法真伤混伤均衡",
        "ko": "물리/마법/고정피해 균형",
    },
    "单奶盾保排 / 避双软辅": {
        "key": "enchanter_balance",
        "en": "Single Enchanter / Anti-Double-Support",
        "zh": "单奶盾保排 / 避双软辅",
        "ko": "단일 유틸 / 더블 서폿 회피",
    },
    "救队友与保命机制": {
        "key": "ally_save",
        "en": "Ally Save & Survival Tools",
        "zh": "救队友与保命机制",
        "ko": "아군 세이브 & 생존기",
    },
    "抗集火前排支撑": {
        "key": "frontline",
        "en": "Frontline Tanking Endurance",
        "zh": "抗集火前排支撑",
        "ko": "전방 탱킹 유지력",
    },
    "控场开团与机动性": {
        "key": "cc_mobility",
        "en": "Hard CC Engage & Mobility",
        "zh": "控场开团与机动性",
        "ko": "CC 이니시 & 기동성",
    },
    "AOE 消耗与收割压迫": {
        "key": "aoe_execute",
        "en": "AoE Poke & Execute Pressure",
        "zh": "AOE 消耗与收割压迫",
        "ko": "광역 포킹 & 마무리 압박",
    },
    ARCHETYPE_PAIR_AXIS_ZH: {
        "key": "archetype_pair",
        "en": "8×8 Realized Archetype Pair Synergy",
        "zh": ARCHETYPE_PAIR_AXIS_ZH,
        "ko": "8×8 실증 아키타입 페어 시너지",
    },
}

BEHAVIOR_FEATURE_LABELS_I18N: dict[str, dict[str, str]] = {
    "物理伤害占比": {"en": "Physical Dmg Share", "zh": "物理伤害占比", "ko": "물리 피해 비중"},
    "魔法伤害占比": {"en": "Magic Dmg Share", "zh": "魔法伤害占比", "ko": "마법 피해 비중"},
    "真实伤害占比": {"en": "True Dmg Share", "zh": "真实伤害占比", "ko": "고정 피해 비중"},
    "队内输出占比": {"en": "Team Dmg Share", "zh": "队内输出占比", "ko": "팀 내 피해 비중"},
    "队内承伤占比": {"en": "Team Tank Share", "zh": "队内承伤占比", "ko": "팀 내 탱킹 비중"},
    "分均控制时长": {"en": "CC / Min", "zh": "分均控制时长", "ko": "분당 CC 시간"},
    "队友奶盾承伤比": {"en": "Ally Heal/Shield", "zh": "队友奶盾承伤比", "ko": "아군 회복/보호막"},
    "减伤抗性效率": {"en": "Dmg Mitigation", "zh": "减伤抗性效率", "ko": "피해 감소 효율"},
    "自我续航效率": {"en": "Self-Sustain", "zh": "自我续航效率", "ko": "자가 회복 효율"},
    "击杀收割倾向": {"en": "Kill Finisher Rate", "zh": "击杀收割倾向", "ko": "킬 마무리 성향"},
    "技能施放频次": {"en": "Ability Cast Rate", "zh": "技能施放频次", "ko": "스킬 시전 빈도"},
    "基础攻击射程": {"en": "Attack Range", "zh": "基础攻击射程", "ko": "기본 사거리"},
    "分均伤害": {"en": "DPM", "zh": "分均伤害", "ko": "분당 피해량"},
    "承伤占比": {"en": "Tank Share", "zh": "承伤占比", "ko": "탱킹 비중"},
}

ARCHETYPE_LABELS_I18N: dict[str, dict[str, str]] = {
    "抗性承伤前排": {"en": "Heavy Resist Tank", "zh": "抗性承伤前排", "ko": "탱킹 전방 탱커"},
    "远程物理核心": {"en": "AD Carry Core", "zh": "远程物理核心", "ko": "원거리 AD 핵심 딜러"},
    "远程法系/功能控场": {"en": "AP Control / Utility Mage", "zh": "远程法系/功能控场", "ko": "원거리 AP/CC 메이지"},
    "法坦/抗性前排": {"en": "AP Bruiser / Tank", "zh": "法坦/抗性前排", "ko": "AP 브루저/탱커"},
    "团队奶盾软辅": {"en": "Enchanter Support", "zh": "团队奶盾软辅", "ko": "강화형 서포터"},
    "近战物理冲阵战士": {"en": "AD Diver / Fighter", "zh": "近战物理冲阵战士", "ko": "근접 AD 돌진 전사"},
    "远程物理射手": {"en": "AD Marksman / Poke", "zh": "远程物理射手", "ko": "원거리 AD 사수"},
    "保排护卫坦克": {"en": "Warden Peel Tank", "zh": "保排护卫坦克", "ko": "수호/보호 탱커"},
    "功能增益辅助": {"en": "Utility Support", "zh": "功能增益辅助", "ko": "유틸리티 서포터"},
    "强控开团主坦": {"en": "Hard-CC Engage Tank", "zh": "强控开团主坦", "ko": "강력 CC 이니시 탱커"},
    "续航吸血重装": {"en": "Sustain Drain Juggernaut", "zh": "续航吸血重装", "ko": "흡혈 유지력 전사"},
    "远程法系炮台/爆发": {"en": "AP Burst / Artillery Mage", "zh": "远程法系炮台/爆发", "ko": "원거리 AP 폭딜/포킹 메이지"},
    "近战真伤单挑手": {"en": "Melee True-Dmg Duelist", "zh": "近战真伤单挑手", "ko": "근접 고정피해 결투가"},
    "近战法系刺客/战士": {"en": "Melee AP Assassin / Fighter", "zh": "近战法系刺客/战士", "ko": "근접 AP 암살자/전사"},
    "近战物理收割核心": {"en": "Melee AD Carry / Finisher", "zh": "近战物理收割核心", "ko": "근접 AD 마무리 핵심"},
    "护盾治疗保排软辅": {"en": "Enchanter Support", "zh": "护盾治疗保排软辅", "ko": "강화형 서포터"},
    "远程物理持续射核": {"en": "AD Marksman", "zh": "远程物理持续射核", "ko": "원거리 AD 캐리"},
    "远程法系爆发/消耗": {"en": "AP Burst / Poke Mage", "zh": "远程法系爆发/消耗", "ko": "원거리 AP 메이지"},
    "游走消耗/混伤刺客": {"en": "Hybrid Assassin / Skirmisher", "zh": "游走消耗/混伤刺客", "ko": "혼합 암살자/교전형"},
    "物法混伤功能辅助": {"en": "Utility Hybrid", "zh": "物法混伤功能辅助", "ko": "유틸 하이브리드"},
    "重装坦控前排": {"en": "Heavy Vanguard Tank", "zh": "重装坦控前排", "ko": "중장갑 탱커"},
    "肉控坦克前排": {"en": "CC Vanguard Tank", "zh": "肉控坦克前排", "ko": "CC 탱커"},
    "高机动刺客/收割": {"en": "Assassin / Finisher", "zh": "高机动刺客/收割", "ko": "암살자/마무리"},
    "全能战士/重装斗士": {"en": "Juggernaut / Bruiser", "zh": "全能战士/重装斗士", "ko": "돌격형 전사"},
    "未分类": {"en": "Unclassified", "zh": "未分类", "ko": "미분류"},
}

_ARCH_SUFFIX_RE = re.compile(r"^(.+?)\s*(#\d+)$")


def _norm_lang(lang: str | None, default: str = "zh") -> str:
    if lang in ("en", "zh", "ko"):
        return lang
    return default


def localize_axis_name(raw_axis: str, lang: str = "zh") -> str:
    lcode = _norm_lang(lang)
    entry = TACTICAL_AXIS_I18N.get(raw_axis)
    if entry:
        return entry.get(lcode, raw_axis)
    return raw_axis


def axis_canonical_key(raw_axis: str) -> str:
    entry = TACTICAL_AXIS_I18N.get(raw_axis)
    if entry:
        return entry["key"]
    for info in TACTICAL_AXIS_I18N.values():
        if raw_axis in (info["en"], info["zh"], info["ko"], info["key"]):
            return info["key"]
    return raw_axis


def localize_archetype_name(raw_name: str, lang: str = "zh") -> str:
    if not raw_name:
        return ""
    lcode = _norm_lang(lang)
    text = str(raw_name).strip()
    if text in ARCHETYPE_LABELS_I18N:
        return ARCHETYPE_LABELS_I18N[text].get(lcode, text)
    if " + " in text:
        return " + ".join(localize_archetype_name(p.strip(), lcode) for p in text.split(" + "))
    m = _ARCH_SUFFIX_RE.match(text)
    if m:
        base, suffix = m.group(1).strip(), m.group(2)
        return f"{localize_archetype_name(base, lcode)} {suffix}"
    if " · " in text:
        return " · ".join(
            BEHAVIOR_FEATURE_LABELS_I18N.get(p.strip(), {}).get(lcode, p.strip())
            for p in text.split(" · ")
        )
    if text in BEHAVIOR_FEATURE_LABELS_I18N:
        return BEHAVIOR_FEATURE_LABELS_I18N[text].get(lcode, text)
    return text


@dataclass
class SquadEvaluation:
    champion_ids: list[int]
    champion_names_zh: list[str]
    archetype_names: list[str]
    grade: str
    m0_expected_win_rate: float
    predicted_win_rate: float
    excess_synergy_win: float
    m0_expected_placement: float
    predicted_placement: float
    excess_synergy_placement: float
    mechanic_synergy_win: float
    archetype_synergy_win: float
    axis_contributions_win: dict[str, float]
    strengths: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    pair_evidence: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class CandidateRecommendation:
    champion_id: int
    name_zh: str
    title_zh: str
    name_en: str
    top1_archetype: str
    official_subclass: str
    solo_win_rate: float
    predicted_win_rate: float
    excess_synergy_win: float
    predicted_placement: float
    excess_synergy_placement: float
    grade: str
    reasons: list[str]
    warnings: list[str]
    pair_evidence: list[dict[str, Any]]


@dataclass
class RecommendationResult:
    picked_ids: list[int]
    picked_names_zh: list[str]
    picked_archetypes: list[str]
    core_diagnosis: list[str]
    sort_by: str
    recommendations: list[CandidateRecommendation]
    avoid_candidates: list[CandidateRecommendation]


@dataclass
class BlueprintSuggestion:
    champion_ids: list[int]
    champion_names_zh: list[str]
    archetype_names: list[str]
    predicted_win_rate: float
    excess_synergy_win: float
    predicted_placement: float
    grade: str
    summary_reasons: list[str]


@dataclass
class SinglePickRecommendation:
    picked_id: int
    picked_name_zh: str
    picked_archetype: str
    picked_secondary_archetype: str
    polymorphism_entropy: float
    solo_win_rate: float
    best_partners: list[dict[str, Any]]
    blueprints: list[BlueprintSuggestion]


@dataclass
class SwapSuggestion:
    replace_out_id: int
    replace_out_name_zh: str
    replace_in_id: int
    replace_in_name_zh: str
    replace_in_archetype: str
    new_predicted_win_rate: float
    delta_win_rate: float
    new_excess_synergy_win: float
    delta_excess_synergy_win: float
    reasons: list[str]


def _grade_squad(pred_win: float, excess_win: float) -> str:
    score = pred_win + 0.6 * excess_win
    if score >= 0.545:
        return "S"
    if score >= 0.520:
        return "A"
    if score >= 0.492:
        return "B"
    if score >= 0.465:
        return "C"
    return "D"


def train_advisor_payload(
    ds: ResearchDataset,
    static_mechanics_df: pl.DataFrame,
    *,
    k: int = 8,
    method: str = "gmm",
    n_splits: int = 5,
    prior_weight_champ: float = 15.0,
    prior_weight_tel: float = 10.0,
    min_pair_evidence_games: int = 10,
    random_state: int = 42,
) -> dict[str, Any]:
    """Fit M0 + residualized M3c (mechanics + archetype interactions) and serialize to JSON-safe dict."""
    import polars as pl
    from sklearn.linear_model import RidgeCV
    from sklearn.model_selection import GroupKFold
    from sklearn.preprocessing import StandardScaler

    from lol_analysis.research.benchmark import (
        _compute_eb_champ_strength,
        _extract_squad_champs,
        _m0_features,
        _m0_nested_oof_train_features,
        compute_excess_synergy_pairs,
    )
    from lol_analysis.research.clustering import run_soft_clustering_study
    from lol_analysis.research.mechanics import (
        SQUAD_MECHANIC_FEATURE_NAMES,
        STATIC_MECHANIC_FEATURES,
        TELEMETRY_MECHANIC_FEATURES,
        aggregate_champion_telemetry_lookup,
        build_squad_mechanic_features,
        build_static_mechanic_lookup,
        parse_participant_challenge_telemetry,
    )
    from lol_analysis.research.phase2a import (
        _archetype_pairwise_interactions,
        compute_archetype_interaction_matrix,
    )

    subteams = ds.subteams.filter(pl.col("placement") > 0)
    if subteams.is_empty():
        raise ValueError("Cannot train advisor on empty subteams.")

    parts_tel = parse_participant_challenge_telemetry(ds.participants)
    clustering = run_soft_clustering_study(
        ds.participants,
        method=method,
        k=k,
        min_champ_games=1,
        random_state=random_state,
    )

    eb_lookup, g_place, g_win = _compute_eb_champ_strength(
        ds.participants, prior_weight=prior_weight_champ
    )
    g_top1 = float(ds.participants["is_top1"].cast(pl.Float64).mean() or (1.0 / 6.0))

    # Full-dataset per-champion raw & EB stats
    raw_stats: dict[int, dict[str, Any]] = {}
    agg_c = ds.participants.group_by("champion_id").agg(
        [
            pl.len().alias("games"),
            pl.col("placement").mean().alias("raw_place"),
            pl.col("is_top_half").cast(pl.Float64).mean().alias("raw_win"),
            pl.col("is_top1").cast(pl.Float64).mean().alias("raw_top1"),
            pl.col("is_top1").cast(pl.Float64).sum().alias("sum_top1"),
        ]
    )
    for cid, games, rp, rw, rt1, st1 in agg_c.iter_rows():
        cid_i, g_i = int(cid), int(games)
        eb_p, eb_w = eb_lookup.get(cid_i, (g_place, g_win))
        eb_t1 = (float(st1) + prior_weight_champ * g_top1) / (float(g_i) + prior_weight_champ)
        raw_stats[cid_i] = {
            "games": g_i,
            "raw_avg_placement": round(float(rp), 2),
            "raw_win_rate": round(float(rw), 4),
            "raw_top1_rate": round(float(rt1), 4),
            "eb_placement": round(eb_p, 4),
            "eb_win_rate": round(eb_w, 4),
            "eb_top1_rate": round(eb_t1, 4),
        }

    # Build champion archetype vectors & metadata
    p_cols = [f"prob_a{i}" for i in range(clustering.k)]
    cp_map: dict[int, dict[str, Any]] = {}
    for row in clustering.champion_profiles.iter_rows(named=True):
        cid = int(row["champion_id"])
        vec = np.array([float(row.get(c, 0.0) or 0.0) for c in p_cols], dtype=np.float64)
        s = float(vec.sum())
        vec = vec / s if s > 1e-12 else np.full(clustering.k, 1.0 / clustering.k)
        cp_map[cid] = {
            "top1_archetype_id": int(row["top1_archetype_id"]),
            "top1_archetype": str(row["top1_archetype"]),
            "top2_archetype": str(row["top2_archetype"]),
            "polymorphism_entropy": float(row["polymorphism_entropy"]),
            "arch_probs": vec,
        }

    static_lookup, static_fallback = build_static_mechanic_lookup(static_mechanics_df)
    tel_lookup, tel_fallback = aggregate_champion_telemetry_lookup(
        parts_tel, prior_weight=prior_weight_tel
    )
    arch_fallback = np.full(clustering.k, 1.0 / clustering.k, dtype=np.float64)
    arch_lookup_full = {
        cid: (info["arch_probs"], info["polymorphism_entropy"]) for cid, info in cp_map.items()
    }

    # Step 1: Compute out-of-fold M0 predictions via Match-Grouped CV so residual fitting has zero M0 leakage
    squad_champs = _extract_squad_champs(subteams)
    match_ids = subteams["match_id"].to_numpy()
    y_place = subteams["placement"].cast(pl.Float64).to_numpy()
    y_win = subteams["is_top_half"].cast(pl.Float64).to_numpy()
    n_squads = subteams.height
    unique_matches = int(subteams["match_id"].n_unique())
    splits_eff = max(2, min(n_splits, unique_matches))

    oof_m0_place = np.zeros(n_squads, dtype=np.float64)
    oof_m0_win = np.zeros(n_squads, dtype=np.float64)

    gkf = GroupKFold(n_splits=splits_eff)
    for tr_idx, te_idx in gkf.split(np.zeros(n_squads), y_win.astype(np.int32), groups=match_ids):
        tr_mids = set(match_ids[tr_idx].tolist())
        tr_parts = ds.participants.filter(pl.col("match_id").is_in(list(tr_mids)))
        eb_tr, gp_tr, gw_tr = _compute_eb_champ_strength(tr_parts, prior_weight=prior_weight_champ)

        x0_tr = _m0_nested_oof_train_features(
            tr_idx, match_ids, squad_champs, tr_parts, prior_weight=prior_weight_champ
        )
        x0_te = _m0_features([squad_champs[i] for i in te_idx], eb_tr, gp_tr, gw_tr)

        sc = StandardScaler()
        x0_tr_s = sc.fit_transform(x0_tr)
        x0_te_s = sc.transform(x0_te)

        reg_p = RidgeCV(alphas=(50.0, 200.0, 1000.0, 5000.0, 20000.0))
        reg_p.fit(x0_tr_s, y_place[tr_idx])
        oof_m0_place[te_idx] = np.clip(reg_p.predict(x0_te_s), 1.0, 6.0)

        reg_w = RidgeCV(alphas=(50.0, 200.0, 1000.0, 5000.0, 20000.0))
        reg_w.fit(x0_tr_s, y_win[tr_idx])
        oof_m0_win[te_idx] = np.clip(reg_w.predict(x0_te_s), 0.05, 0.95)

    # Fit final M0 calibrator on nested-OOF features so inference M0 predictions are well-calibrated
    x0_all_nested = _m0_nested_oof_train_features(
        np.arange(n_squads), match_ids, squad_champs, ds.participants, prior_weight=prior_weight_champ
    )
    m0_scaler = StandardScaler()
    x0_all_s = m0_scaler.fit_transform(x0_all_nested)
    m0_reg_place = RidgeCV(alphas=(50.0, 200.0, 1000.0, 5000.0, 20000.0)).fit(x0_all_s, y_place)
    m0_reg_win = RidgeCV(alphas=(50.0, 200.0, 1000.0, 5000.0, 20000.0)).fit(x0_all_s, y_win)

    # Step 2: Fit residualized M3c (48 mechanics + K*(K+1)/2 archetype interactions) on (y - oof_M0)
    x_mech = build_squad_mechanic_features(
        squad_champs, static_lookup, static_fallback, tel_lookup, tel_fallback
    )
    x_arch_inter = _archetype_pairwise_interactions(squad_champs, arch_lookup_full, arch_fallback)
    x_syn = np.hstack([x_mech, x_arch_inter])

    syn_scaler = StandardScaler()
    x_syn_s = syn_scaler.fit_transform(x_syn)

    excess_win = y_win - oof_m0_win
    excess_place = y_place - oof_m0_place

    syn_reg_win = RidgeCV(alphas=(200.0, 1000.0, 5000.0, 20000.0, 50000.0)).fit(x_syn_s, excess_win)
    syn_reg_place = RidgeCV(alphas=(200.0, 1000.0, 5000.0, 20000.0, 50000.0)).fit(x_syn_s, excess_place)

    # Archetype pairwise excess table & historical champion pair evidence
    arch_inter_df = compute_archetype_interaction_matrix(
        subteams, clustering, oof_m0_place, oof_m0_win
    )
    arch_pair_map: dict[str, dict[str, Any]] = {}
    for row in arch_inter_df.iter_rows(named=True):
        a1, a2 = int(row["archetype_1_id"]), int(row["archetype_2_id"])
        lo, hi = (a1, a2) if a1 <= a2 else (a2, a1)
        arch_pair_map[f"{lo}_{hi}"] = {
            "archetype_1_name": str(row["archetype_1_name"]),
            "archetype_2_name": str(row["archetype_2_name"]),
            "eb_excess_win": float(row["eb_excess_win"]),
            "eb_excess_placement": float(row["eb_excess_placement"]),
            "z_score_excess_win": float(row["z_score_excess_win"]),
            "effective_pair_weight": float(row["effective_pair_weight"]),
        }

    pair_df = compute_excess_synergy_pairs(
        ds,
        champion_profiles=clustering.champion_profiles,
        min_pair_games=min_pair_evidence_games,
    )
    pair_evidence_map: dict[str, dict[str, Any]] = {}
    for row in pair_df.iter_rows(named=True):
        c1, c2 = int(row["champion_id_1"]), int(row["champion_id_2"])
        lo, hi = (c1, c2) if c1 <= c2 else (c2, c1)
        pair_evidence_map[f"{lo}_{hi}"] = {
            "games": int(row["games"]),
            "raw_win_rate": float(row["raw_win_rate"]),
            "expected_win_rate": float(row["expected_win_rate"]),
            "eb_delta_win": float(row["eb_delta_win"]),
            "eb_delta_placement": float(row["eb_delta_placement"]),
            "z_score_win": float(row["z_score_win"]),
        }

    # Assemble 173-champion catalog
    champions_dict: dict[str, dict[str, Any]] = {}
    for trow in ds.taxonomy.iter_rows(named=True):
        cid = int(trow["champion_id"])
        st = raw_stats.get(
            cid,
            {
                "games": 0,
                "raw_avg_placement": round(g_place, 2),
                "raw_win_rate": round(g_win, 4),
                "raw_top1_rate": round(g_top1, 4),
                "eb_placement": round(g_place, 4),
                "eb_win_rate": round(g_win, 4),
                "eb_top1_rate": round(g_top1, 4),
            },
        )
        cinfo = cp_map.get(cid)
        arch_probs = cinfo["arch_probs"] if cinfo else arch_fallback
        champions_dict[str(cid)] = {
            "champion_id": cid,
            "champion_key": str(trow.get("champion_key") or ""),
            "name_zh": str(trow.get("name_zh") or trow.get("name_en") or cid),
            "title_zh": str(trow.get("title_zh") or ""),
            "name_en": str(trow.get("name_en") or ""),
            "official_class": str(trow.get("new_class_primary") or ""),
            "official_subclass": str(trow.get("subclass_primary") or ""),
            "attack_type": str(trow.get("attack_type") or ""),
            "damage_type": str(trow.get("damage_type") or ""),
            "top1_archetype_id": cinfo["top1_archetype_id"] if cinfo else 0,
            "top1_archetype": cinfo["top1_archetype"] if cinfo else "未分类",
            "top2_archetype": cinfo["top2_archetype"] if cinfo else "",
            "polymorphism_entropy": round(cinfo["polymorphism_entropy"], 4) if cinfo else 0.0,
            **st,
            "arch_probs": [round(float(x), 6) for x in arch_probs],
            "static_mech": [round(float(x), 6) for x in static_lookup.get(cid, static_fallback)],
            "tel_mech": [round(float(x), 6) for x in tel_lookup.get(cid, tel_fallback)],
        }

    archetypes_list = [
        {
            "archetype_id": int(r["archetype_id"]),
            "archetype_name": str(r["archetype_name"]),
            "soft_weight_share": float(r["soft_weight_share"]),
            "avg_placement": float(r["avg_placement"]),
            "win_rate": float(r["win_rate"]),
        }
        for r in clustering.archetype_summary.iter_rows(named=True)
    ]
    pair_names = [f"pair_a{a}_a{b}" for a in range(clustering.k) for b in range(a, clustering.k)]

    return {
        "schema_version": 1,
        "patch": ds.patch,
        "queue_id": ds.queue_id,
        "k": clustering.k,
        "n_matches": unique_matches,
        "n_squads": n_squads,
        "global_place": round(g_place, 5),
        "global_win": round(g_win, 5),
        "global_top1": round(g_top1, 5),
        "static_mech_names": STATIC_MECHANIC_FEATURES,
        "tel_mech_names": TELEMETRY_MECHANIC_FEATURES,
        "squad_mech_names": SQUAD_MECHANIC_FEATURE_NAMES,
        "arch_pair_names": pair_names,
        "archetypes": archetypes_list,
        "archetype_pair_excess": arch_pair_map,
        "m0_model": {
            "scaler_mean": [float(x) for x in m0_scaler.mean_],
            "scaler_scale": [float(x) for x in m0_scaler.scale_],
            "coef_place": [float(x) for x in m0_reg_place.coef_],
            "intercept_place": float(m0_reg_place.intercept_),
            "coef_win": [float(x) for x in m0_reg_win.coef_],
            "intercept_win": float(m0_reg_win.intercept_),
        },
        "synergy_model": {
            "scaler_mean": [float(x) for x in syn_scaler.mean_],
            "scaler_scale": [float(x) for x in syn_scaler.scale_],
            "coef_excess_win": [float(x) for x in syn_reg_win.coef_],
            "intercept_excess_win": float(syn_reg_win.intercept_),
            "coef_excess_place": [float(x) for x in syn_reg_place.coef_],
            "intercept_excess_place": float(syn_reg_place.intercept_),
            "alpha_win": float(syn_reg_win.alpha_),
            "alpha_place": float(syn_reg_place.alpha_),
        },
        "eb_pair_evidence": pair_evidence_map,
        "champions": champions_dict,
    }


class ArenaSquadAdvisor:
    """Fast, explainable 3-man Arena Squad Recommender & Diagnostics loaded from JSON model."""

    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload
        self.patch = str(payload["patch"])
        self.queue_id = int(payload["queue_id"])
        self.k = int(payload["k"])
        self.n_matches = int(payload["n_matches"])
        self.n_squads = int(payload["n_squads"])
        self.global_place = float(payload["global_place"])
        self.global_win = float(payload["global_win"])

        self.champions: dict[int, dict[str, Any]] = {
            int(k): v for k, v in payload["champions"].items()
        }
        self.all_champ_ids: list[int] = sorted(self.champions.keys())

        # Vectorized lookup maps
        self.eb_lookup: dict[int, tuple[float, float]] = {
            cid: (float(c["eb_placement"]), float(c["eb_win_rate"]))
            for cid, c in self.champions.items()
        }
        self.arch_lookup: dict[int, tuple[np.ndarray, float]] = {
            cid: (np.asarray(c["arch_probs"], dtype=np.float64), float(c["polymorphism_entropy"]))
            for cid, c in self.champions.items()
        }
        self.arch_fallback = np.full(self.k, 1.0 / self.k, dtype=np.float64)
        self.static_lookup: dict[int, np.ndarray] = {
            cid: np.asarray(c["static_mech"], dtype=np.float64)
            for cid, c in self.champions.items()
        }
        self.tel_lookup: dict[int, np.ndarray] = {
            cid: np.asarray(c["tel_mech"], dtype=np.float64)
            for cid, c in self.champions.items()
        }
        self.static_fallback = np.mean(list(self.static_lookup.values()), axis=0)
        self.tel_fallback = np.mean(list(self.tel_lookup.values()), axis=0)

        m0 = payload["m0_model"]
        self.m0_mean = np.asarray(m0["scaler_mean"], dtype=np.float64)
        self.m0_scale = np.where(
            np.asarray(m0["scaler_scale"], dtype=np.float64) > 1e-12,
            np.asarray(m0["scaler_scale"], dtype=np.float64),
            1.0,
        )
        self.m0_coef_p = np.asarray(m0["coef_place"], dtype=np.float64)
        self.m0_int_p = float(m0["intercept_place"])
        self.m0_coef_w = np.asarray(m0["coef_win"], dtype=np.float64)
        self.m0_int_w = float(m0["intercept_win"])

        syn = payload["synergy_model"]
        self.syn_mean = np.asarray(syn["scaler_mean"], dtype=np.float64)
        self.syn_scale = np.where(
            np.asarray(syn["scaler_scale"], dtype=np.float64) > 1e-12,
            np.asarray(syn["scaler_scale"], dtype=np.float64),
            1.0,
        )
        self.syn_coef_w = np.asarray(syn["coef_excess_win"], dtype=np.float64)
        self.syn_int_w = float(syn["intercept_excess_win"])
        self.syn_coef_p = np.asarray(syn["coef_excess_place"], dtype=np.float64)
        self.syn_int_p = float(syn["intercept_excess_place"])

        self.n_mech = len(_SQUAD_MECHANIC_FEATURE_NAMES)
        self.mech_idx = {name: i for i, name in enumerate(_SQUAD_MECHANIC_FEATURE_NAMES)}
        self.arch_pair_excess: dict[str, dict[str, Any]] = payload.get("archetype_pair_excess", {})
        self.eb_pair_evidence: dict[str, dict[str, Any]] = payload.get("eb_pair_evidence", {})

        # Precompute axis column indices for fast exact additive attribution
        self._axis_indices: dict[str, list[int]] = {
            axis: [self.mech_idx[f] for f in feats if f in self.mech_idx]
            for axis, feats in TACTICAL_AXIS_GROUPS.items()
        }

    @classmethod
    def load_or_build(
        cls,
        settings: Settings,
        *,
        patch: str = "16.23",
        queue_id: int = 1750,
        k: int = 8,
        force_rebuild: bool = False,
    ) -> ArenaSquadAdvisor:
        """Load cached `advisor_model.json` in ms, or train and cache it if absent/forced."""
        out_dir = settings.gold_dir_path / "research" / f"patch={patch}"
        model_path = out_dir / "advisor_model.json"
        if model_path.exists() and not force_rebuild:
            payload = json.loads(model_path.read_text(encoding="utf-8"))
            if int(payload.get("schema_version", 0)) == 1 and int(payload.get("k", 0)) == k:
                return cls(payload)

        from lol_analysis.research.features import load_research_dataset
        from lol_analysis.research.mechanics import load_static_champion_mechanics

        ds = load_research_dataset(settings, patch=patch, queue_id=queue_id)
        if ds.participants.is_empty():
            raise ValueError(
                f"No Silver data found for patch={patch}, queue_id={queue_id}. "
                "Run `lol-arena build-silver` first."
            )
        static_mech = load_static_champion_mechanics(settings, ds.taxonomy, patch=patch)
        payload = train_advisor_payload(ds, static_mech, k=k)
        out_dir.mkdir(parents=True, exist_ok=True)
        model_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return cls(payload)

    def enrich_champion_i18n(self, i18n_map: dict[int, dict[str, Any]]) -> None:
        """Inject localized EN/KO/ZH champion names and titles for runtime formatting & resolution."""
        for cid, info in i18n_map.items():
            c = self.champions.get(cid)
            if c is None:
                continue
            if info.get("name_en"):
                c["name_en"] = str(info["name_en"])
            if info.get("title_en"):
                c["title_en"] = str(info["title_en"])
            if info.get("name_ko"):
                c["name_ko"] = str(info["name_ko"])
            if info.get("title_ko"):
                c["title_ko"] = str(info["title_ko"])
            if info.get("name_zh") and not c.get("name_zh"):
                c["name_zh"] = str(info["name_zh"])
            if info.get("title_zh") and not c.get("title_zh"):
                c["title_zh"] = str(info["title_zh"])

    def _champ_name(self, cid: int, lang: str = "zh") -> str:
        lcode = _norm_lang(lang)
        c = self.champions.get(cid, {})
        if lcode == "en":
            return str(c.get("name_en") or c.get("champion_key") or c.get("name_zh") or cid)
        if lcode == "ko":
            return str(
                c.get("name_ko") or c.get("name_en") or c.get("champion_key") or c.get("name_zh") or cid
            )
        return str(c.get("name_zh") or c.get("name_en") or cid)

    def resolve_champion(self, query: str | int, *, lang: str = "zh") -> int:
        """Resolve champion ID, Chinese name/title, English name/title, Korean name/title, or key."""
        lcode = _norm_lang(lang)
        if isinstance(query, int):
            if query in self.champions:
                return query
            if lcode == "en":
                raise ValueError(f"Unknown champion_id: {query}")
            if lcode == "ko":
                raise ValueError(f"알 수 없는 챔피언 ID: {query}")
            raise ValueError(f"未知的英雄 ID: {query}")

        q = str(query).strip()
        if not q:
            if lcode == "en":
                raise ValueError("Empty champion query.")
            if lcode == "ko":
                raise ValueError("챔피언 검색어가 비어 있습니다.")
            raise ValueError("英雄查询不能为空。")
        if q.isdigit():
            cid = int(q)
            if cid in self.champions:
                return cid
            if lcode == "en":
                raise ValueError(f"Unknown champion_id: {cid}")
            if lcode == "ko":
                raise ValueError(f"알 수 없는 챔피언 ID: {cid}")
            raise ValueError(f"未知的英雄 ID: {cid}")

        ql = q.lower().replace(" ", "").replace("'", "")
        lookup_fields = (
            "name_zh",
            "title_zh",
            "name_en",
            "title_en",
            "name_ko",
            "title_ko",
            "champion_key",
        )
        # 1. Exact match on all localized names, titles, and champion key
        for cid, c in self.champions.items():
            for field_name in lookup_fields:
                val = str(c.get(field_name, "")).strip().lower().replace(" ", "").replace("'", "")
                if val and val == ql:
                    return cid

        # 2. Substring match
        matches: list[int] = []
        for cid, c in self.champions.items():
            hay = (
                " ".join(str(c.get(f, "")) for f in lookup_fields)
                .lower()
                .replace(" ", "")
                .replace("'", "")
            )
            if ql in hay:
                matches.append(cid)

        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            if lcode == "en":
                names = ", ".join(self._champ_name(m, "en") for m in matches[:6])
                raise ValueError(
                    f"Champion query '{query}' matched multiple candidates; please be more specific: {names}"
                )
            if lcode == "ko":
                names = ", ".join(self._champ_name(m, "ko") for m in matches[:6])
                raise ValueError(
                    f"챔피언 '{query}'에 일치하는 후보가 여러 명입니다. 더 정확히 입력해 주세요: {names}"
                )
            names = ", ".join(
                f"{self.champions[m]['name_zh']}({self.champions[m]['title_zh']}/{self.champions[m]['name_en']})"
                for m in matches[:6]
            )
            raise ValueError(f"英雄名 '{query}' 匹配到多个候选，请更精确指定：{names}")
        if lcode == "en":
            raise ValueError(
                f"Champion '{query}' not found (supports English, Chinese, Korean names, or champion ID)."
            )
        if lcode == "ko":
            raise ValueError(
                f"챔피언 '{query}'을(를) 찾을 수 없습니다 (한국어/영어/중국어 이름 또는 챔피언 ID 지원)."
            )
        raise ValueError(
            f"未找到英雄 '{query}'（支持中文称号/本名如 腕豪/瑟提、英文名 Sett、韩文名或英雄 ID）。"
        )

    def _score_squads_batch(
        self, squad_list: list[list[int]]
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """Vectorized batch scoring returning (m0_w, m0_p, syn_w, syn_p, x_syn_std, x_mech_raw)."""
        x0 = _m0_features_np(squad_list, self.eb_lookup, self.global_place, self.global_win)
        x0_s = (x0 - self.m0_mean) / self.m0_scale
        m0_p = np.clip(x0_s @ self.m0_coef_p + self.m0_int_p, 1.0, 6.0)
        m0_w = np.clip(x0_s @ self.m0_coef_w + self.m0_int_w, 0.05, 0.95)

        x_mech = _squad_mech_features_np(
            squad_list, self.static_lookup, self.static_fallback, self.tel_lookup, self.tel_fallback
        )
        x_arch = _arch_pairwise_np(squad_list, self.arch_lookup, self.arch_fallback)
        x_syn = np.hstack([x_mech, x_arch])
        x_syn_s = (x_syn - self.syn_mean) / self.syn_scale

        syn_w = x_syn_s @ self.syn_coef_w + self.syn_int_w
        syn_p = x_syn_s @ self.syn_coef_p + self.syn_int_p
        return m0_w, m0_p, syn_w, syn_p, x_syn_s, x_mech

    def _collect_pair_evidence(self, cids: list[int], *, lang: str = "zh") -> list[dict[str, Any]]:
        lcode = _norm_lang(lang)
        out: list[dict[str, Any]] = []
        for a, b in combinations(sorted(cids), 2):
            ev = self.eb_pair_evidence.get(f"{a}_{b}")
            if ev:
                out.append(
                    {
                        "pair": f"{self._champ_name(a, lcode)} + {self._champ_name(b, lcode)}",
                        **ev,
                    }
                )
        return out

    def _axis_breakdown_from_row(
        self, x_syn_std_row: np.ndarray, *, lang: str = "zh"
    ) -> tuple[dict[str, float], float, float]:
        lcode = _norm_lang(lang)
        contrib_vec = x_syn_std_row * self.syn_coef_w
        axes: dict[str, float] = {}
        mech_total = 0.0
        for axis_name, idxs in self._axis_indices.items():
            val = float(contrib_vec[idxs].sum())
            axes[localize_axis_name(axis_name, lcode)] = round(val, 4)
            mech_total += val
        arch_total = float(contrib_vec[self.n_mech :].sum())
        axes[localize_axis_name(ARCHETYPE_PAIR_AXIS_ZH, lcode)] = round(arch_total, 4)
        return axes, mech_total, arch_total

    def _build_strengths_and_warnings(
        self,
        cids: list[int],
        x_mech_row: np.ndarray,
        axes: dict[str, float],
        *,
        lang: str = "zh",
    ) -> tuple[list[str], list[str]]:
        lcode = _norm_lang(lang)
        strengths: list[str] = []
        warnings: list[str] = []

        # Positive axis highlights
        for axis, val in sorted(axes.items(), key=lambda kv: kv[1], reverse=True):
            if val >= 0.004:
                if lcode == "zh":
                    strengths.append(f"{axis}（{val * 100:+.2f}%）")
                else:
                    strengths.append(f"{axis} ({val * 100:+.2f}%)")
            if len(strengths) >= 3:
                break

        # Structural red-flag checks grounded in Phase 2A empirical findings
        mhs_second = float(x_mech_row[self.mech_idx["sq_tel_mate_hs_second"]])
        double_hs = float(x_mech_row[self.mech_idx["sq_double_ally_hs"]])
        if mhs_second >= 0.25 or double_hs >= 1.0:
            if lcode == "en":
                warnings.append(
                    "Double enchanter / redundant heal-shield risk (#1 negative synergy trap in 3×6)"
                )
            elif lcode == "ko":
                warnings.append(
                    "더블 유틸/중복 회복·보호막 위험 (3×6 실증 최대 역상성 함정)"
                )
            else:
                warnings.append("双软辅/多奶盾冗余风险（3×6 实证头号负协同陷阱）")

        rng_spread = float(x_mech_row[self.mech_idx["sq_range_spread"]])
        rng_min = float(x_mech_row[self.mech_idx["sq_range_min"]])
        rng_max = float(x_mech_row[self.mech_idx["sq_range_max"]])
        if rng_min >= 0.65:
            if lcode == "en":
                warnings.append(
                    "Triple ranged squishy comp (lacks melee frontline and front-to-back depth)"
                )
            elif lcode == "ko":
                warnings.append("3원거리 물몸 조합 (근접 전방 탱킹 및 사거리 깊이 부족)")
            else:
                warnings.append("三远程脆皮阵型（缺乏近战前排承伤与射程纵深）")
        elif rng_max <= 0.35 and rng_spread < 0.15:
            if lcode == "en":
                warnings.append(
                    "Triple melee with no ranged pressure (low range spread, vulnerable to kiting)"
                )
            elif lcode == "ko":
                warnings.append("3근접 원거리 견제 부재 (사거리 폭 부족으로 카이팅 취약)")
            else:
                warnings.append("三近战无远程压制（射程跨度不足，易被风筝）")

        dmg_ent = float(x_mech_row[self.mech_idx["sq_dmg_type_entropy"]])
        if dmg_ent < 0.52:
            phys = float(x_mech_row[self.mech_idx["sq_phys_mean"]])
            if lcode == "en":
                dom = "heavy AD" if phys >= 0.65 else "heavy AP"
                warnings.append(
                    f"Skewed damage profile ({dom}; mix entropy {dmg_ent:.2f}, vulnerable to single-resist stacking)"
                )
            elif lcode == "ko":
                dom = "물리 편중" if phys >= 0.65 else "마법 편중"
                warnings.append(
                    f"피해 유형 {dom} (혼합 엔트로피 {dmg_ent:.2f}, 단일 방어/마저 아이템에 취약)"
                )
            else:
                dom = "纯物理" if phys >= 0.65 else "纯魔法"
                warnings.append(f"伤害结构偏向{dom}（混伤熵仅 {dmg_ent:.2f}，易被对手单抗针对）")

        # Archetype pair negative check
        aids = [int(self.champions[c]["top1_archetype_id"]) for c in cids]
        for a, b in combinations(sorted(aids), 2):
            ap = self.arch_pair_excess.get(f"{a}_{b}")
            if ap and float(ap["eb_excess_win"]) <= -0.018 and float(ap["z_score_excess_win"]) <= -2.0:
                a1 = localize_archetype_name(str(ap["archetype_1_name"]), lcode)
                a2 = localize_archetype_name(str(ap["archetype_2_name"]), lcode)
                if lcode == "en":
                    msg = (
                        f"Archetype clash: {a1} + {a2} "
                        f"(historical excess {ap['eb_excess_win'] * 100:+.1f}%)"
                    )
                elif lcode == "ko":
                    msg = (
                        f"아키타입 충돌: {a1} + {a2} "
                        f"(실전 초과 {ap['eb_excess_win'] * 100:+.1f}%)"
                    )
                else:
                    msg = (
                        f"原型冲突：{a1} + {a2} "
                        f"（历史超额 {ap['eb_excess_win'] * 100:+.1f}%）"
                    )
                if msg not in warnings:
                    warnings.append(msg)

        # Negative axis fallback
        for axis, val in sorted(axes.items(), key=lambda kv: kv[1]):
            if val <= -0.005 and len(warnings) < 3:
                if lcode == "en":
                    warnings.append(f"Weak {axis} ({val * 100:+.2f}%)")
                elif lcode == "ko":
                    warnings.append(f"{axis} 취약 ({val * 100:+.2f}%)")
                else:
                    warnings.append(f"{axis}偏弱（{val * 100:+.2f}%）")
        return strengths, warnings

    def evaluate_squad(self, champ_ids: list[int], *, lang: str = "zh") -> SquadEvaluation:
        """Full 3-man squad diagnostic evaluation with exact tactical axis breakdown."""
        lcode = _norm_lang(lang)
        if len(champ_ids) != 3 or len(set(champ_ids)) != 3:
            if lcode == "en":
                raise ValueError("evaluate_squad requires exactly 3 distinct champion IDs.")
            if lcode == "ko":
                raise ValueError("3인 스쿼드 진단은 서로 다른 챔피언 3명이 필요합니다.")
            raise ValueError("3 人阵容诊断需要提供恰好 3 名互不相同的英雄。")
        m0_w, m0_p, syn_w, syn_p, x_syn_s, x_mech = self._score_squads_batch([champ_ids])
        mw, mp = float(m0_w[0]), float(m0_p[0])
        sw, sp = float(syn_w[0]), float(syn_p[0])
        pred_w = float(np.clip(mw + sw, 0.05, 0.95))
        pred_p = float(np.clip(mp + sp, 1.0, 6.0))

        axes, mech_tot, arch_tot = self._axis_breakdown_from_row(x_syn_s[0], lang=lcode)
        strengths, warnings = self._build_strengths_and_warnings(
            champ_ids, x_mech[0], axes, lang=lcode
        )

        return SquadEvaluation(
            champion_ids=list(champ_ids),
            champion_names_zh=[self.champions[c]["name_zh"] for c in champ_ids],
            archetype_names=[self.champions[c]["top1_archetype"] for c in champ_ids],
            grade=_grade_squad(pred_w, sw),
            m0_expected_win_rate=round(mw, 4),
            predicted_win_rate=round(pred_w, 4),
            excess_synergy_win=round(sw, 4),
            m0_expected_placement=round(mp, 3),
            predicted_placement=round(pred_p, 3),
            excess_synergy_placement=round(sp, 3),
            mechanic_synergy_win=round(mech_tot, 4),
            archetype_synergy_win=round(arch_tot, 4),
            axis_contributions_win=axes,
            strengths=strengths,
            warnings=warnings,
            pair_evidence=self._collect_pair_evidence(champ_ids, lang=lcode),
        )

    def _diagnose_two_man_core(self, picked: list[int], *, lang: str = "zh") -> list[str]:
        """Explain what tactical gaps a 2-man core has so players understand why #3 is recommended."""
        lcode = _norm_lang(lang)
        s_mat = np.vstack([self.static_lookup[c] for c in picked])
        t_mat = np.vstack([self.tel_lookup[c] for c in picked])
        s_idx = {n: i for i, n in enumerate(_STATIC_MECHANIC_FEATURES)}
        t_idx = {n: i for i, n in enumerate(_TELEMETRY_MECHANIC_FEATURES)}

        notes: list[str] = []
        ranges = s_mat[:, s_idx["attack_range_norm"]]
        if float(ranges.min()) >= 0.65:
            if lcode == "en":
                notes.append(
                    "Both picks are ranged: strongly prioritize a melee frontline/bruiser for Slot #3 to establish range depth"
                )
            elif lcode == "ko":
                notes.append(
                    "현재 2명 모두 원거리: 3픽은 전후방 사거리 깊이를 위해 근접 전방 탱커/브루저를 강력 권장합니다"
                )
            else:
                notes.append("当前 2 人均为远程：第 3 人强烈优先补近战前排/冲阵战士以拉开射程纵深")
        elif float(ranges.max()) <= 0.35:
            if lcode == "en":
                notes.append(
                    "Both picks are melee: prioritize a ranged carry or ranged enchanter for Slot #3 to add range depth"
                )
            elif lcode == "ko":
                notes.append(
                    "현재 2명 모두 근접: 3픽은 사거리 확보를 위해 원거리 딜러 또는 원거리 강화형 서포터를 우선 고려하세요"
                )
            else:
                notes.append("当前 2 人均为近战：第 3 人优先补远程核心或远程奶盾软辅以拉开纵深")
        else:
            if lcode == "en":
                notes.append(
                    "Good front-to-back range depth already established; Slot #3 can flexibly add peel/enchanter or mixed damage"
                )
            elif lcode == "ko":
                notes.append(
                    "이미 전방·후방 사거리 깊이를 갖췄습니다. 3픽은 유틸 보호 또는 혼합 딜러로 유연하게 보완할 수 있습니다"
                )
            else:
                notes.append("当前 2 人已具备前排+后排射程纵深，第 3 人可灵活补足保排或混伤核")

        mhs = t_mat[:, t_idx["tel_mate_hs_ratio"]]
        if float(mhs.max()) >= 0.35:
            if lcode == "en":
                notes.append(
                    "Already have 1 high heal/shield enchanter: avoid picking a second enchanter (strong double-enchanter penalty)"
                )
            elif lcode == "ko":
                notes.append(
                    "이미 높은 회복/보호막 유틸 서포터 1명이 있습니다: 3픽에서 두 번째 유틸 서포터는 반드시 피하세요 (더블 유틸 역상성)"
                )
            else:
                notes.append("当前已有 1 名高奶盾/软辅位：第 3 人务必规避第二名软辅（避免双软辅负协同）")
        else:
            if lcode == "en":
                notes.append(
                    "No dedicated heal/shield support yet: adding exactly 1 team enchanter or ally-save champion yields strong synergy"
                )
            elif lcode == "ko":
                notes.append(
                    "전담 회복/보호막 서포터가 없습니다: 3픽에 팀 유틸 서포터나 아군 세이브 챔피언 1명을 추가하면 시너지가 크게 상승합니다"
                )
            else:
                notes.append("当前尚无专职奶盾保排位：第 3 人补恰好 1 名团队奶盾软辅或救队友保排收益显著")

        phys = float(t_mat[:, t_idx["tel_phys_ratio"]].mean())
        magic = float(t_mat[:, t_idx["tel_magic_ratio"]].mean())
        if phys >= 0.68:
            if lcode == "en":
                notes.append(
                    "Heavy physical damage bias (>68%): recommend adding magic or hybrid damage in Slot #3"
                )
            elif lcode == "ko":
                notes.append(
                    "물리 피해 비중이 높습니다 (>68%): 3픽으로 마법 또는 혼합 피해 딜러 보완을 권장합니다"
                )
            else:
                notes.append("当前物理伤害占比偏高（>68%）：建议第 3 人补足魔法/混合输出")
        elif magic >= 0.68:
            if lcode == "en":
                notes.append(
                    "Heavy magic damage bias (>68%): recommend adding a physical/auto-attack carry in Slot #3"
                )
            elif lcode == "ko":
                notes.append(
                    "마법 피해 비중이 높습니다 (>68%): 3픽으로 물리/평타 기반 핵심 딜러 보완을 권장합니다"
                )
            else:
                notes.append("当前魔法伤害占比偏高（>68%）：建议第 3 人补足物理/普攻输出核心")

        style = s_mat[:, s_idx["style_spell_ratio"]]
        if float(style.min()) >= 0.70:
            if lcode == "en":
                notes.append(
                    "Spell-burst heavy core: adding 1 sustained auto-attack carry (ADC / attack-speed fighter) improves output split"
                )
            elif lcode == "ko":
                notes.append(
                    "스킬 폭딜 편중 조합: 지속 평타 딜러(원딜/공속 전사) 1명을 보강하면 딜 구조 분화 효과가 큽니다"
                )
            else:
                notes.append("当前偏纯技能爆发型：补 1 名普攻持续输出核（ADC/攻速战士）可显著提升输出结构分化")
        elif float(style.max()) <= 0.35:
            if lcode == "en":
                notes.append(
                    "Auto-attack heavy core: adding 1 spell-based mage or utility enchanter improves tactical complementarity"
                )
            elif lcode == "ko":
                notes.append(
                    "평타 딜 편중 조합: 스킬형 메이지나 유틸 서포터 1명을 추가하면 전술적 상호보완이 높아집니다"
                )
            else:
                notes.append("当前偏纯普攻型：补 1 名技能型法核或功能软辅可提升结构互补")

        return notes

    def _matches_role_filter(self, cid: int, role_filter: str | None) -> bool:
        if not role_filter:
            return True
        rf = role_filter.strip().lower()
        c = self.champions[cid]
        t1 = str(c.get("top1_archetype", ""))
        t2 = str(c.get("top2_archetype", ""))
        parts = [
            t1,
            t2,
            localize_archetype_name(t1, "en"),
            localize_archetype_name(t1, "ko"),
            localize_archetype_name(t2, "en"),
            localize_archetype_name(t2, "ko"),
            str(c.get("official_class", "")),
            str(c.get("official_subclass", "")),
            str(c.get("attack_type", "")),
        ]
        hay = " ".join(parts).lower()
        return rf in hay

    def recommend_third(
        self,
        picked: list[int],
        *,
        exclude: list[int] | None = None,
        role_filter: str | None = None,
        sort_by: str = "total",
        top_n: int = 15,
        bottom_n: int = 5,
        lang: str = "zh",
    ) -> RecommendationResult:
        """Given 2 picked teammates, rank all remaining champions for slot #3 with exact reasons."""
        lcode = _norm_lang(lang)
        if len(picked) != 2 or picked[0] == picked[1]:
            if lcode == "en":
                raise ValueError("recommend_third requires exactly 2 distinct picked champion IDs.")
            if lcode == "ko":
                raise ValueError("3픽 추천은 서로 다른 챔피언 2명이 필요합니다.")
            raise ValueError("补第 3 人推荐需要提供恰好 2 名互不相同的已选英雄。")
        excluded = set(picked) | set(exclude or [])
        candidates = [
            cid
            for cid in self.all_champ_ids
            if cid not in excluded and self._matches_role_filter(cid, role_filter)
        ]
        if not candidates:
            if lcode == "en":
                raise ValueError("No eligible candidate champions left after applying filters/exclusions.")
            if lcode == "ko":
                raise ValueError("필터/제외 조건을 적용한 결과 남은 후보 챔피언이 없습니다.")
            raise ValueError("应用筛选或排除条件后没有符合条件的候选英雄。")

        squads = [[picked[0], picked[1], c] for c in candidates]
        m0_w, m0_p, syn_w, syn_p, x_syn_s, x_mech = self._score_squads_batch(squads)

        pred_w = np.clip(m0_w + syn_w, 0.05, 0.95)
        pred_p = np.clip(m0_p + syn_p, 1.0, 6.0)

        # Compute average axis contributions across ALL candidates so we highlight why a candidate stands out
        all_contribs = x_syn_s * self.syn_coef_w[None, :]
        axis_means: dict[str, float] = {
            localize_axis_name(axis, lcode): float(all_contribs[:, idxs].sum(axis=1).mean())
            for axis, idxs in self._axis_indices.items()
        }
        axis_means[localize_axis_name(ARCHETYPE_PAIR_AXIS_ZH, lcode)] = float(
            all_contribs[:, self.n_mech :].sum(axis=1).mean()
        )

        scored: list[CandidateRecommendation] = []
        for idx, cid in enumerate(candidates):
            c = self.champions[cid]
            axes, _mt, _at = self._axis_breakdown_from_row(x_syn_s[idx], lang=lcode)
            _str, warns = self._build_strengths_and_warnings(
                squads[idx], x_mech[idx], axes, lang=lcode
            )

            # Marginal reasons: top axes where this candidate beats the average 3rd pick
            rel_axes = sorted(
                ((axis, axes[axis] - axis_means[axis], axes[axis]) for axis in axes),
                key=lambda x: x[1],
                reverse=True,
            )
            if lcode == "zh":
                reasons = [
                    f"{axis}({abs_val * 100:+.2f}%)"
                    for axis, delta, abs_val in rel_axes[:3]
                    if delta > 0.0015 and abs_val > 0.0
                ]
            else:
                reasons = [
                    f"{axis} ({abs_val * 100:+.2f}%)"
                    for axis, delta, abs_val in rel_axes[:3]
                    if delta > 0.0015 and abs_val > 0.0
                ]
            if not reasons:
                if lcode == "en":
                    reasons = [f"Solid solo baseline (Solo Top-3 {c['eb_win_rate'] * 100:.1f}%)"]
                elif lcode == "ko":
                    reasons = [f"안정적인 단독 체급 (단독 Top 3 {c['eb_win_rate'] * 100:.1f}%)"]
                else:
                    reasons = [f"综合单卡稳健（单卡 Top3 {c['eb_win_rate'] * 100:.1f}%）"]

            # Pair evidence specifically involving candidate `cid` with `picked[0]` or `picked[1]`
            p_ev: list[dict[str, Any]] = []
            for p_cid in picked:
                lo, hi = (p_cid, cid) if p_cid < cid else (cid, p_cid)
                ev = self.eb_pair_evidence.get(f"{lo}_{hi}")
                if ev:
                    p_ev.append(
                        {
                            "pair": f"{self._champ_name(p_cid, lcode)} + {self._champ_name(cid, lcode)}",
                            **ev,
                        }
                    )

            scored.append(
                CandidateRecommendation(
                    champion_id=cid,
                    name_zh=str(c["name_zh"]),
                    title_zh=str(c["title_zh"]),
                    name_en=str(c["name_en"]),
                    top1_archetype=str(c["top1_archetype"]),
                    official_subclass=str(c["official_subclass"]),
                    solo_win_rate=round(float(c["eb_win_rate"]), 4),
                    predicted_win_rate=round(float(pred_w[idx]), 4),
                    excess_synergy_win=round(float(syn_w[idx]), 4),
                    predicted_placement=round(float(pred_p[idx]), 3),
                    excess_synergy_placement=round(float(syn_p[idx]), 3),
                    grade=_grade_squad(float(pred_w[idx]), float(syn_w[idx])),
                    reasons=reasons,
                    warnings=warns[:2],
                    pair_evidence=p_ev,
                )
            )

        if sort_by == "synergy":
            ranked = sorted(scored, key=lambda r: (r.excess_synergy_win, r.predicted_win_rate), reverse=True)
        else:
            ranked = sorted(scored, key=lambda r: (r.predicted_win_rate, r.excess_synergy_win), reverse=True)

        avoid = sorted(scored, key=lambda r: (r.excess_synergy_win, r.predicted_win_rate))[:bottom_n]

        return RecommendationResult(
            picked_ids=list(picked),
            picked_names_zh=[self.champions[p]["name_zh"] for p in picked],
            picked_archetypes=[self.champions[p]["top1_archetype"] for p in picked],
            core_diagnosis=self._diagnose_two_man_core(picked, lang=lcode),
            sort_by=sort_by,
            recommendations=ranked[:top_n],
            avoid_candidates=avoid,
        )

    def recommend_from_one(
        self,
        picked_id: int,
        *,
        exclude: list[int] | None = None,
        role_filter: str | None = None,
        top_n: int = 12,
        n_blueprints: int = 6,
        lang: str = "zh",
    ) -> SinglePickRecommendation:
        """Given 1 anchor champion, recommend top 2nd partners and complete 3-man blueprints."""
        lcode = _norm_lang(lang)
        excluded = {picked_id} | set(exclude or [])
        c0 = self.champions[picked_id]
        a0 = int(c0["top1_archetype_id"])

        # Pick 1 representative high-pick anchor per archetype (excluding picked/excluded) as virtual 3rd slots
        anchors_by_arch: dict[int, int] = {}
        for cid in sorted(self.all_champ_ids, key=lambda x: self.champions[x]["games"], reverse=True):
            if cid in excluded:
                continue
            aid = int(self.champions[cid]["top1_archetype_id"])
            if aid not in anchors_by_arch:
                anchors_by_arch[aid] = cid
        anchor_list = list(anchors_by_arch.values())

        candidates = [
            cid
            for cid in self.all_champ_ids
            if cid not in excluded and self._matches_role_filter(cid, role_filter)
        ]

        # Evaluate each partner candidate across representative 3rd-role anchors to capture true 3-man flexibility
        partner_rows: list[dict[str, Any]] = []
        for cand in candidates:
            trial_squads = [[picked_id, cand, anc] for anc in anchor_list if anc != cand]
            if not trial_squads:
                continue
            m0_w, _m0_p, syn_w, _syn_p, _xs, _xm = self._score_squads_batch(trial_squads)
            pred_w = np.clip(m0_w + syn_w, 0.05, 0.95)
            # Top-3 anchor average reflects best achievable 3-man synergy when choosing a sensible 3rd pick
            top_k_idx = np.argsort(pred_w)[::-1][: min(3, len(pred_w))]
            best_pred_w = float(pred_w[top_k_idx].mean())
            best_syn_w = float(syn_w[top_k_idx].mean())

            c_cand = self.champions[cand]
            ac = int(c_cand["top1_archetype_id"])
            lo_a, hi_a = (a0, ac) if a0 <= ac else (ac, a0)
            ap = self.arch_pair_excess.get(f"{lo_a}_{hi_a}", {})
            lo_c, hi_c = (picked_id, cand) if picked_id < cand else (cand, picked_id)
            pev = self.eb_pair_evidence.get(f"{lo_c}_{hi_c}")

            partner_rows.append(
                {
                    "champion_id": cand,
                    "name_zh": str(c_cand["name_zh"]),
                    "title_zh": str(c_cand["title_zh"]),
                    "top1_archetype": str(c_cand["top1_archetype"]),
                    "solo_win_rate": round(float(c_cand["eb_win_rate"]), 4),
                    "expected_3man_win_rate": round(best_pred_w, 4),
                    "expected_synergy_win": round(best_syn_w, 4),
                    "archetype_pair_excess": round(float(ap.get("eb_excess_win", 0.0)), 4),
                    "historical_pair": pev,
                }
            )

        partner_rows.sort(
            key=lambda r: (r["expected_3man_win_rate"], r["expected_synergy_win"]), reverse=True
        )

        # Build diverse complete 3-man blueprints using top partners + their best 3rd picks
        blueprints: list[BlueprintSuggestion] = []
        seen_archetype_triplets: set[tuple[int, int, int]] = set()
        for prow in partner_rows[:18]:
            p2 = int(prow["champion_id"])
            res3 = self.recommend_third(
                [picked_id, p2], exclude=list(excluded), top_n=4, bottom_n=0, lang=lcode
            )
            for rec3 in res3.recommendations:
                p3 = rec3.champion_id
                t_key = tuple(
                    sorted(
                        [
                            int(self.champions[picked_id]["top1_archetype_id"]),
                            int(self.champions[p2]["top1_archetype_id"]),
                            int(self.champions[p3]["top1_archetype_id"]),
                        ]
                    )
                )
                if t_key in seen_archetype_triplets:
                    continue
                seen_archetype_triplets.add(t_key)
                blueprints.append(
                    BlueprintSuggestion(
                        champion_ids=[picked_id, p2, p3],
                        champion_names_zh=[
                            str(c0["name_zh"]),
                            str(self.champions[p2]["name_zh"]),
                            rec3.name_zh,
                        ],
                        archetype_names=[
                            str(c0["top1_archetype"]),
                            str(self.champions[p2]["top1_archetype"]),
                            rec3.top1_archetype,
                        ],
                        predicted_win_rate=rec3.predicted_win_rate,
                        excess_synergy_win=rec3.excess_synergy_win,
                        predicted_placement=rec3.predicted_placement,
                        grade=rec3.grade,
                        summary_reasons=rec3.reasons,
                    )
                )
                break
            if len(blueprints) >= n_blueprints:
                break

        blueprints.sort(key=lambda b: (b.predicted_win_rate, b.excess_synergy_win), reverse=True)

        return SinglePickRecommendation(
            picked_id=picked_id,
            picked_name_zh=str(c0["name_zh"]),
            picked_archetype=str(c0["top1_archetype"]),
            picked_secondary_archetype=str(c0["top2_archetype"]),
            polymorphism_entropy=float(c0["polymorphism_entropy"]),
            solo_win_rate=round(float(c0["eb_win_rate"]), 4),
            best_partners=partner_rows[:top_n],
            blueprints=blueprints[:n_blueprints],
        )

    def suggest_swaps(
        self,
        champ_ids: list[int],
        *,
        exclude: list[int] | None = None,
        top_n: int = 5,
        lang: str = "zh",
    ) -> list[SwapSuggestion]:
        """Given a 3-man squad, find the highest-impact single-champion swaps."""
        lcode = _norm_lang(lang)
        base = self.evaluate_squad(champ_ids, lang=lcode)
        suggestions: list[SwapSuggestion] = []
        base_exc = set(exclude or []) | set(champ_ids)

        for drop_idx in range(3):
            kept = [champ_ids[i] for i in range(3) if i != drop_idx]
            dropped = champ_ids[drop_idx]
            res = self.recommend_third(
                kept, exclude=list(base_exc), top_n=3, bottom_n=0, lang=lcode
            )
            for rec in res.recommendations:
                dw = rec.predicted_win_rate - base.predicted_win_rate
                dsyn = rec.excess_synergy_win - base.excess_synergy_win
                if dw > 0.002:
                    suggestions.append(
                        SwapSuggestion(
                            replace_out_id=dropped,
                            replace_out_name_zh=str(self.champions[dropped]["name_zh"]),
                            replace_in_id=rec.champion_id,
                            replace_in_name_zh=rec.name_zh,
                            replace_in_archetype=rec.top1_archetype,
                            new_predicted_win_rate=rec.predicted_win_rate,
                            delta_win_rate=round(dw, 4),
                            new_excess_synergy_win=rec.excess_synergy_win,
                            delta_excess_synergy_win=round(dsyn, 4),
                            reasons=rec.reasons,
                        )
                    )

        suggestions.sort(key=lambda s: (s.delta_win_rate, s.delta_excess_synergy_win), reverse=True)
        return suggestions[:top_n]
