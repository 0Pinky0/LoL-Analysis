"""Riot / CommunityDragon dynamic tooltip formula evaluator & official UI tag formatter.

Solves two core issues in raw LCU / CommunityDragon exports:
1. Unresolved dynamic placeholders in Arena augments (`@ADRatio*100@`, `@TotalDamage@`,
   `{{ Cherry_* }}`, `{{ Item_Keyword_OnHit }}`, live `@f1@` trackers).
2. Zeroed-out dynamic calculations in `v1/items.json` (e.g. Lightning Rod `0 magic damage`,
   Black Hole Gauntlet `0 seconds`, Demon King's Crown `0%`) by evaluating `items.cdtb.bin.json`
   `mDataValues` & `mItemCalculations` against localized `lol.stringtable.json` templates.

Outputs both:
- `rich_html`: XSS-safe semantic HTML preserving official Riot color & stat icon classes
  (`tt-scaleAD`, `tt-scaleAP`, `tt-scaleHealth`, `tt-physicalDamage`, `tt-magicDamage`, etc.).
- `plain_text`: Clean formula-resolved plain text for search indexing & fallback display.
"""

from __future__ import annotations

import html
import re
from typing import Any

# Riot GameCalculation mStat IDs -> (css_tag, {lang: (base_label, bonus_label)})
STAT_META: dict[int, tuple[str, dict[str, tuple[str, str]]]] = {
    0: (
        "scaleAP",
        {
            "en": ("AP", "AP"),
            "zh": ("法术强度", "法术强度"),
            "ko": ("주문력", "주문력"),
        },
    ),
    1: (
        "scaleArmor",
        {
            "en": ("Armor", "Bonus Armor"),
            "zh": ("护甲", "额外护甲"),
            "ko": ("방어력", "추가 방어력"),
        },
    ),
    2: (
        "scaleAD",
        {
            "en": ("AD", "Bonus AD"),
            "zh": ("攻击力", "额外攻击力"),
            "ko": ("공격력", "추가 공격력"),
        },
    ),
    3: (
        "attackSpeed",
        {
            "en": ("Attack Speed", "Bonus Attack Speed"),
            "zh": ("攻击速度", "额外攻击速度"),
            "ko": ("공격 속도", "추가 공격 속도"),
        },
    ),
    4: (
        "attackSpeed",
        {
            "en": ("Attack Speed", "Bonus Attack Speed"),
            "zh": ("攻击速度", "额外攻击速度"),
            "ko": ("공격 속도", "추가 공격 속도"),
        },
    ),
    5: (
        "crit",
        {
            "en": ("Crit Damage", "Crit Damage"),
            "zh": ("暴击伤害", "暴击伤害"),
            "ko": ("치명타 피해량", "치명타 피해량"),
        },
    ),
    6: (
        "scaleMR",
        {
            "en": ("Magic Resist", "Bonus Magic Resist"),
            "zh": ("魔法抗性", "额外魔法抗性"),
            "ko": ("마법 저항력", "추가 마법 저항력"),
        },
    ),
    7: (
        "speed",
        {
            "en": ("Move Speed", "Bonus Move Speed"),
            "zh": ("移动速度", "额外移动速度"),
            "ko": ("이동 속도", "추가 이동 속도"),
        },
    ),
    8: (
        "crit",
        {
            "en": ("Crit Chance", "Crit Chance"),
            "zh": ("暴击几率", "暴击几率"),
            "ko": ("치명타 확률", "치명타 확률"),
        },
    ),
    9: (
        "crit",
        {
            "en": ("Crit Chance", "Crit Chance"),
            "zh": ("暴击几率", "暴击几率"),
            "ko": ("치명타 확률", "치명타 확률"),
        },
    ),
    11: (
        "scaleAbilityHaste",
        {
            "en": ("Ability Haste", "Ability Haste"),
            "zh": ("技能急速", "技能急速"),
            "ko": ("스킬 가속", "스킬 가속"),
        },
    ),
    12: (
        "scaleHealth",
        {
            "en": ("Max Health", "Bonus Health"),
            "zh": ("最大生命值", "额外生命值"),
            "ko": ("최대 체력", "추가 체력"),
        },
    ),
    14: (
        "lifeSteal",
        {
            "en": ("Omnivamp", "Omnivamp"),
            "zh": ("全能吸血", "全能吸血"),
            "ko": ("모든 피해 흡혈", "모든 피해 흡혈"),
        },
    ),
    28: (
        "scaleLethality",
        {
            "en": ("Lethality", "Lethality"),
            "zh": ("穿甲", "穿甲"),
            "ko": ("물리 관통력", "물리 관통력"),
        },
    ),
    34: (
        "healing",
        {
            "en": ("Heal & Shield Power", "Heal & Shield Power"),
            "zh": ("治疗和护盾强度", "治疗和护盾强度"),
            "ko": ("회복 및 보호막 효과", "회복 및 보호막 효과"),
        },
    ),
}

MANA_LABEL = {
    "en": "Max Mana",
    "zh": "最大法力值",
    "ko": "최대 마나",
}

PER_STACK_LABEL = {
    "en": "per stack",
    "zh": "每层",
    "ko": "중첩당",
}

ONHIT_FALLBACK = {
    "en": "<OnHit>On-Hit</OnHit>",
    "zh": "<OnHit>攻击特效</OnHit>",
    "ko": "<OnHit>적중 시 효과</OnHit>",
}

GRIEVOUS_FALLBACK = {
    "en": "<keyword>Grievous Wounds</keyword>",
    "zh": "<keyword>重伤</keyword>",
    "ko": "<keyword>고통스러운 상처</keyword>",
}

CURSE_SHARED_FALLBACK = {
    "en": "<rules>Cursed Power stacks are shared across all Curse augments.</rules>",
    "zh": "<rules>诅咒层数会在所有诅咒类强化之间共享。</rules>",
    "ko": "<rules>저주 중첩은 모든 저주 증강 간에 공유됩니다.</rules>",
}

# Fallback templates for 3x6 Arena teamsize-keyed augments whose stringtable index varies across patches
CHERRY_3X6_FALLBACKS: dict[str, dict[str, str]] = {
    "cherry_vengeance": {
        "en": "Gain @3x6DamageAmp*100@% increased damage and <lifeSteal>@3x6Omnivamp*100@% Omnivamp</lifeSteal> for each ally that has died this round.",
        "zh": "本回合中每有一名友军阵亡，你就获得@3x6DamageAmp*100@%额外伤害提升与<lifeSteal>@3x6Omnivamp*100@%全能吸血</lifeSteal>。",
        "ko": "이번 라운드에서 아군이 처치될 때마다 피해량이 @3x6DamageAmp*100@% 증가하고 <lifeSteal>모든 피해 흡혈을 @3x6Omnivamp*100@%</lifeSteal> 얻습니다.",
    },
    "cherry_spiritlink": {
        "en": "Link to your allies: @3x6DamageRedirectPercentage*100@% of damage they take is redirected to you, and you receive <healing>@3x6HealCopyPercentage*100@% of all healing</healing> they receive.",
        "zh": "与你的友军连接：他们所受伤害的@3x6DamageRedirectPercentage*100@%会转移给你，同时你获得他们所受<healing>治疗量的@3x6HealCopyPercentage*100@%</healing>。",
        "ko": "아군과 연결됩니다. 아군이 받는 피해의 @3x6DamageRedirectPercentage*100@%를 대신 받으며, 아군이 받는 <healing>회복량의 @3x6HealCopyPercentage*100@%</healing>를 함께 얻습니다.",
    },
    "cherry_parasiticrelationship": {
        "en": "You leech <healing>@3x6HealPercent*100@% of the healing</healing> your allies receive.",
        "zh": "你的友军受到治疗时，你会汲取相当于其<healing>@3x6HealPercent*100@%的治疗量</healing>。",
        "ko": "아군이 체력을 회복할 때 그 회복량의 <healing>@3x6HealPercent*100@%</healing>를 흡수합니다.",
    },
    "cherry_chauffeur": {
        "en": "You are attached to your ally and cannot move on your own. Your <speed>bonus Move Speed</speed> is also granted to your ally, and you gain <scaleAbilityHaste>@Haste@ Ability Haste</scaleAbilityHaste> and <attackSpeed>@AttackSpeed*100@% Attack Speed</attackSpeed>.",
        "zh": "你附身于你的友军且无法自行移动。你的<speed>额外移动速度</speed>同时提供给友军，并且你获得<scaleAbilityHaste>@Haste@技能急速</scaleAbilityHaste>与<attackSpeed>@AttackSpeed*100@%攻击速度</attackSpeed>。",
        "ko": "아군에게 밀착하여 스스로 이동할 수 없습니다. 자신의 <speed>추가 이동 속도</speed>를 아군에게도 부여하며, <scaleAbilityHaste>스킬 가속 @Haste@</scaleAbilityHaste> 및 <attackSpeed>공격 속도 @AttackSpeed*100@%</attackSpeed>를 얻습니다.",
    },
}

SPELL_KEYBIND_MAP: dict[str, str] = {
    "spell1keybind": "Q",
    "spell2keybind": "W",
    "spell3keybind": "E",
    "spell4keybind": "R",
}

# Normalize Riot XML tag names -> canonical frontend CSS class suffix
TAG_CLASS_MAP: dict[str, str] = {
    "scalead": "scaleAD",
    "scaleap": "scaleAP",
    "scalehealth": "scaleHealth",
    "health": "scaleHealth",
    "scalearmor": "scaleArmor",
    "armor": "scaleArmor",
    "scalemr": "scaleMR",
    "magicresistance": "scaleMR",
    "scaleas": "attackSpeed",
    "attackspeed": "attackSpeed",
    "scalecrit": "crit",
    "crit": "crit",
    "speed": "speed",
    "ms": "speed",
    "scaleabilityhaste": "scaleAbilityHaste",
    "scalelethality": "scaleLethality",
    "armorpen": "scaleLethality",
    "magicpen": "scaleAP",
    "scalemana": "scaleMana",
    "energy": "scaleMana",
    "scaleaf": "scaleAF",
    "adaptiveforce": "scaleAF",
    "scaletenacity": "scaleTenacity",
    "scalelevel": "scaleLevel",
    "scalebonus": "attention",
    "physicaldamage": "physicalDamage",
    "magicdamage": "magicDamage",
    "truedamage": "trueDamage",
    "damage": "physicalDamage",
    "healing": "healing",
    "shield": "shield",
    "lifesteal": "lifeSteal",
    "omnivamp": "lifeSteal",
    "onhit": "OnHit",
    "passive": "passive",
    "active": "active",
    "unique": "passive",
    "stats": "stats",
    "attention": "attention",
    "buffedstat": "attention",
    "status": "status",
    "keyword": "keyword",
    "keywordmajor": "keywordMajor",
    "keywordstealth": "keywordStealth",
    "stealth": "keywordStealth",
    "rules": "rules",
    "flavortext": "flavorText",
    "spellname": "spellName",
    "spell": "spellName",
    "abilityname": "spellName",
    "gold": "gold",
    "raritymythic": "prismatic",
    "prismatic": "prismatic",
    "raritylegendary": "gold",
    "ornnbonus": "attention",
    "danger": "physicalDamage",
    "b": "attention",
}

# Map Riot %i:...% inline icon tokens -> canonical icon key for frontend SVG rendering
INLINE_ICON_MAP: dict[str, str] = {
    "scalead": "ad",
    "scaleap": "ap",
    "scalehealth": "hp",
    "scalearmor": "armor",
    "scalemr": "mr",
    "scaleas": "as",
    "scalecrit": "crit",
    "scalecritmult": "crit",
    "scalems": "ms",
    "scaleapen": "lethality",
    "scalempen": "ap",
    "scalecooldown": "ah",
    "cooldown": "ah",
    "scalehealshield": "heal",
    "scalesv": "lifesteal",
    "scaletenacity": "tenacity",
    "miniadaptiveforce": "af",
    "goldcoins": "gold",
    "onhit": "onhit",
    "statanvil": "anvil",
    "augment": "augment",
    "augmentlevel": "augment",
}

_BRACE_RE = re.compile(r"\{\{\s*([^{}]+?)\s*\}\}")
_AT_TOKEN_RE = re.compile(r"@([^@\s][^@]*)@")
_INLINE_ICON_RE = re.compile(r"%i:([A-Za-z0-9_]+)%")
_XML_TOKEN_RE = re.compile(r"<(/?)([A-Za-z0-9_]+)(?:\s[^>]*)?/?>")
_HTML_TAG_STRIP_RE = re.compile(r"<[^>]+>")
_WHITESPACE_RE = re.compile(r"\s+")
_STATS_BLOCK_RE = re.compile(r"<stats>.*?</stats>", re.IGNORECASE | re.DOTALL)
_TRACKER_TOKEN_RE = re.compile(r"@f[1-9]\b|@SpellModifierDescriptionAppend@|@tooltiponly", re.IGNORECASE)


def fmt_num(val: float, decimals: int = 2) -> str:
    """Format Riot floats cleanly (e.g. 0.40000000596 * 100 -> '40', 1.20000004 -> '1.2')."""
    if abs(val) < 1e-9:
        return "0"
    rounded = round(float(val), decimals)
    if abs(rounded - round(rounded)) < 1e-6:
        return str(int(round(rounded)))
    return f"{rounded:.{decimals}f}".rstrip("0").rstrip(".")


def normalize_data_values(raw_dv: Any) -> dict[str, float]:
    """Convert either Arena dict-of-lists or items.cdtb list-of-dicts into lowercase->float map.

    Arena `dataValues` uses Riot SpellData rank-indexed lists where index 0 is rank-0 linear
    extrapolation and index 1 is Rank 1 (e.g. `BaseDamage: [-25, 75, 175, ...]`).
    """
    out: dict[str, float] = {}
    if isinstance(raw_dv, dict):
        for k, v in raw_dv.items():
            val: float | None = None
            if isinstance(v, (int, float)):
                val = float(v)
            elif isinstance(v, list) and v:
                # Index 1 is Arena Rank 1 (index 0 is rank-0 math extrapolation)
                chosen = v[1] if len(v) >= 2 and isinstance(v[1], (int, float)) else v[0]
                if isinstance(chosen, (int, float)):
                    val = float(chosen)
            if val is not None:
                out[str(k).lower()] = val
    elif isinstance(raw_dv, list):
        for entry in raw_dv:
            if not isinstance(entry, dict):
                continue
            name = entry.get("mName")
            val_raw = entry.get("mValue")
            if name and isinstance(val_raw, (int, float)):
                out[str(name).lower()] = float(val_raw)
    return out


def _lookup_dv(dv_map: dict[str, float], key: str) -> float | None:
    low = key.lower()
    if low in dv_map:
        return dv_map[low]
    # Arena 3x6 variant data values (e.g. 3x6DamageAmp when looking up DamageAmp)
    if f"3x6{low}" in dv_map:
        return dv_map[f"3x6{low}"]
    return None


def _eval_numeric_subpart(part: dict[str, Any], dv_map: dict[str, float]) -> float | None:
    ptype = str(part.get("__type") or "")
    if ptype == "NumberCalculationPart":
        num = part.get("mNumber")
        return float(num) if isinstance(num, (int, float)) else None
    if ptype == "NamedDataValueCalculationPart":
        key = str(part.get("mDataValue") or "")
        return _lookup_dv(dv_map, key) if key else None
    if ptype == "SumOfSubPartsCalculationPart":
        vals = [_eval_numeric_subpart(sp, dv_map) for sp in (part.get("mSubparts") or []) if isinstance(sp, dict)]
        if vals and all(v is not None for v in vals):
            return sum(v for v in vals if v is not None)
    if ptype == "ProductOfSubPartsCalculationPart":
        p1 = part.get("mPart1")
        p2 = part.get("mPart2")
        if isinstance(p1, dict) and isinstance(p2, dict):
            v1 = _eval_numeric_subpart(p1, dv_map)
            v2 = _eval_numeric_subpart(p2, dv_map)
            if v1 is not None and v2 is not None:
                return v1 * v2
    return None


def _format_stat_term(
    coeff: float,
    m_stat: int,
    m_stat_formula: int,
    lang: str,
    as_percent: bool = True,
) -> str:
    tag, labels_by_lang = STAT_META.get(m_stat, STAT_META[0])
    base_lbl, bonus_lbl = labels_by_lang.get(lang, labels_by_lang["en"])
    lbl = bonus_lbl if m_stat_formula == 2 else base_lbl
    if as_percent:
        pct = fmt_num(coeff * 100.0, 1)
        return f"<{tag}>{pct}% {lbl}</{tag}>" if lang != "zh" else f"<{tag}>{pct}%{lbl}</{tag}>"
    num = fmt_num(coeff, 2)
    return f"<{tag}>{num} {lbl}</{tag}>" if lang != "zh" else f"<{tag}>{num}{lbl}</{tag}>"


def _eval_formula_part(
    part: dict[str, Any],
    dv_map: dict[str, float],
    lang: str,
    mult: float = 1.0,
) -> tuple[str | None, bool]:
    """Return (formatted_fragment, is_scaling_term)."""
    ptype = str(part.get("__type") or "")

    if ptype == "NumberCalculationPart":
        v = part.get("mNumber")
        if isinstance(v, (int, float)):
            return fmt_num(float(v) * mult), False
        return None, False

    if ptype == "NamedDataValueCalculationPart":
        v = _lookup_dv(dv_map, str(part.get("mDataValue") or ""))
        if v is not None:
            return fmt_num(v * mult), False
        return None, False

    if ptype == "ByCharLevelInterpolationCalculationPart":
        s = part.get("mStartValue")
        e = part.get("mEndValue")
        if isinstance(s, (int, float)) and isinstance(e, (int, float)):
            sv, ev = float(s) * mult, float(e) * mult
            if abs(sv - ev) < 1e-6:
                return fmt_num(sv), False
            return f"{fmt_num(sv)}–{fmt_num(ev)}", False
        return None, False

    if ptype == "ByCharLevelBreakpointsCalculationPart":
        lvl1 = float(part.get("mLevel1Value") or 0.0)
        bonus = float(part.get("mInitialBonusPerLevel") or 0.0)
        lvl18 = lvl1 + 17.0 * bonus
        return f"{fmt_num(lvl1 * mult)}–{fmt_num(lvl18 * mult)}", False

    if ptype == "{b22609db}":
        base = _lookup_dv(dv_map, str(part.get("{91d404a5}") or "BaseDamage")) or 0.0
        per_lvl = _lookup_dv(dv_map, str(part.get("{b2cd0eb0}") or "PerLevelDamage")) or 0.0
        end = base + 17.0 * per_lvl
        if abs(per_lvl) < 1e-6:
            return fmt_num(base * mult), False
        return f"{fmt_num(base * mult)}–{fmt_num(end * mult)}", False

    if ptype == "{ee18a47b}":
        s = _lookup_dv(dv_map, str(part.get("StartDataValue") or ""))
        e = _lookup_dv(dv_map, str(part.get("EndDataValue") or ""))
        if s is not None and e is not None:
            return f"{fmt_num(s * mult)}–{fmt_num(e * mult)}", False
        return None, False

    if ptype == "StatByCoefficientCalculationPart":
        coeff = float(part.get("mCoefficient") or 0.0) * mult
        if abs(coeff) < 1e-9:
            return None, True
        m_stat = int(part.get("mStat") or 0)
        m_sf = int(part.get("mStatFormula") or 0)
        # When Riot multiplies a decimal stat (like Attack Speed = 0.40) by 100 in HealthFromASTooltip,
        # display cleanly as flat per-unit scaling (e.g. '500 × Bonus Attack Speed') instead of '50000%'
        if abs(coeff) >= 20.0:
            return _format_stat_term(coeff, m_stat, m_sf, lang, as_percent=False), True
        return _format_stat_term(coeff, m_stat, m_sf, lang), True

    if ptype == "StatByNamedDataValueCalculationPart":
        raw_v = _lookup_dv(dv_map, str(part.get("mDataValue") or ""))
        if raw_v is None or abs(raw_v * mult) < 1e-9:
            return None, True
        m_stat = int(part.get("mStat") or 0)
        m_sf = int(part.get("mStatFormula") or 0)
        # Note: some conversion augments store flat multipliers (e.g. AbilityHasteToMSConversion = 1.5 -> 150% AH)
        return _format_stat_term(raw_v * mult, m_stat, m_sf, lang), True

    if ptype == "StatBySubPartCalculationPart":
        sub = part.get("mSubpart")
        raw_v = _eval_numeric_subpart(sub, dv_map) if isinstance(sub, dict) else None
        if raw_v is None or abs(raw_v * mult) < 1e-9:
            return None, True
        m_stat = int(part.get("mStat") or 0)
        m_sf = int(part.get("mStatFormula") or 0)
        return _format_stat_term(raw_v * mult, m_stat, m_sf, lang), True

    if ptype == "AbilityResourceByCoefficientCalculationPart":
        coeff = float(part.get("mCoefficient") or 0.0) * mult
        if abs(coeff) < 1e-9:
            return None, True
        lbl = MANA_LABEL.get(lang, MANA_LABEL["en"])
        pct = fmt_num(coeff * 100.0, 2)
        return (
            f"<scaleMana>{pct}% {lbl}</scaleMana>"
            if lang != "zh"
            else f"<scaleMana>{pct}%{lbl}</scaleMana>"
        ), True

    if ptype == "ProductOfSubPartsCalculationPart":
        num = _eval_numeric_subpart(part, dv_map)
        if num is not None:
            return fmt_num(num * mult), False
        # Handle Stat * NamedDataValue (e.g. Reverberation HealthFromASTooltip: bonus AS * 5 * 100)
        p1 = part.get("mPart1")
        p2 = part.get("mPart2")
        if isinstance(p1, dict) and isinstance(p2, dict):
            n1 = _eval_numeric_subpart(p1, dv_map)
            n2 = _eval_numeric_subpart(p2, dv_map)
            if n2 is not None and str(p1.get("__type", "")).startswith("StatBy"):
                return _eval_formula_part(p1, dv_map, lang, mult=mult * n2)
            if n1 is not None and str(p2.get("__type", "")).startswith("StatBy"):
                return _eval_formula_part(p2, dv_map, lang, mult=mult * n1)
        return None, False

    if ptype == "SumOfSubPartsCalculationPart":
        num = _eval_numeric_subpart(part, dv_map)
        if num is not None:
            return fmt_num(num * mult), False
        frags = []
        for sp in part.get("mSubparts") or []:
            if isinstance(sp, dict):
                f, _ = _eval_formula_part(sp, dv_map, lang, mult=mult)
                if f:
                    frags.append(f)
        return (" + ".join(frags) if frags else None), False

    if ptype == "BuffCounterByCoefficientCalculationPart":
        coeff = float(part.get("mCoefficient") or 1.0) * mult
        if abs(coeff) < 1e-9:
            return None, False
        lbl = PER_STACK_LABEL.get(lang, PER_STACK_LABEL["en"])
        return f"{fmt_num(coeff)} {lbl}", True

    return None, False


def evaluate_calculation(
    calc_obj: dict[str, Any],
    dv_map: dict[str, float],
    calcs_by_low: dict[str, dict[str, Any]],
    lang: str,
    outer_mult: float = 1.0,
    depth: int = 0,
) -> str | None:
    """Evaluate a Riot GameCalculation / GameCalculationModified / GameCalculationConditional."""
    if depth > 4 or not isinstance(calc_obj, dict):
        return None

    ctype = str(calc_obj.get("__type") or "")
    mult = outer_mult
    if isinstance(calc_obj.get("mMultiplier"), dict):
        m_val = _eval_numeric_subpart(calc_obj["mMultiplier"], dv_map)
        if m_val is not None:
            mult *= m_val

    if ctype == "GameCalculationModified":
        ref_key = str(calc_obj.get("mModifiedGameCalculation") or "").lower()
        ref_obj = calcs_by_low.get(ref_key)
        if ref_obj is not None:
            return evaluate_calculation(ref_obj, dv_map, calcs_by_low, lang, outer_mult=mult, depth=depth + 1)
        return None

    if ctype == "GameCalculationConditional":
        c_key = str(calc_obj.get("mConditionalGameCalculation") or "").lower()
        d_key = str(calc_obj.get("mDefaultGameCalculation") or "").lower()
        c_res = (
            evaluate_calculation(calcs_by_low[c_key], dv_map, calcs_by_low, lang, outer_mult=mult, depth=depth + 1)
            if c_key in calcs_by_low
            else None
        )
        d_res = (
            evaluate_calculation(calcs_by_low[d_key], dv_map, calcs_by_low, lang, outer_mult=mult, depth=depth + 1)
            if d_key in calcs_by_low
            else None
        )
        if c_res and d_res and c_res != d_res:
            return f"{d_res} / {c_res}"
        return d_res or c_res

    parts = calc_obj.get("mFormulaParts") or []
    as_pct = bool(calc_obj.get("mDisplayAsPercent"))
    base_terms: list[str] = []
    scale_terms: list[str] = []

    for p in parts:
        if not isinstance(p, dict):
            continue
        frag, is_scale = _eval_formula_part(p, dv_map, lang, mult=mult * (100.0 if as_pct and not str(p.get("__type", "")).startswith("StatBy") else 1.0))
        if not frag:
            continue
        if is_scale:
            scale_terms.append(frag)
        else:
            if as_pct and not frag.endswith("%"):
                frag = f"{frag}%"
            base_terms.append(frag)

    if base_terms and scale_terms:
        base_str = " + ".join(base_terms)
        scales_str = " ".join(f"(+{s})" for s in scale_terms)
        return f"{base_str} {scales_str}"
    if base_terms:
        return " + ".join(base_terms)
    if scale_terms:
        return " + ".join(scale_terms)
    return None


def _expand_braces(
    text: str,
    stringtable: dict[str, str],
    lang: str,
    depth: int = 0,
) -> str:
    if depth > 4 or "{{" not in text:
        return text

    def _repl(match: re.Match[str]) -> str:
        raw_key = match.group(1).strip()
        low = raw_key.lower()
        if low == "item_keyword_onhit":
            return stringtable.get(low) or ONHIT_FALLBACK.get(lang, ONHIT_FALLBACK["en"])
        if low == "item_grievous_wounds":
            return stringtable.get(low) or GRIEVOUS_FALLBACK.get(lang, GRIEVOUS_FALLBACK["en"])
        if low == "cherry_curseshared":
            return stringtable.get(low) or CURSE_SHARED_FALLBACK.get(lang, CURSE_SHARED_FALLBACK["en"])
        if low == "item_onactivation":
            return {"en": "<active>Active</active>", "zh": "<active>主动</active>", "ko": "<active>사용 시</active>"}.get(lang, "<active>Active</active>")
        if low == "item_cooldown":
            return "(@Cooldown@s)" if lang == "en" else ("(@Cooldown@秒)" if lang == "zh" else "(@Cooldown@초)")

        # Try exact, teamsize variants (0/1/2/3/3x6/3v3) and stripped @TeamSize@
        candidates = [
            low,
            low.replace("@teamsize@", "1"),
            low.replace("@teamsize@", "3"),
            low.replace("@teamsize@", "3x6"),
            low.replace("@teamsize@", "_3x6"),
            low.replace("@teamsize@", "3v3"),
            low.replace("@teamsize@", "2"),
            low.replace("@teamsize@", "0"),
            low.replace("@teamsize@", ""),
        ]
        for cand in candidates:
            if cand in stringtable:
                val = stringtable[cand]
                # Avoid infinite self-reference
                if val.strip().lower() != match.group(0).strip().lower():
                    return val
        for prefix, by_lang in CHERRY_3X6_FALLBACKS.items():
            if low.startswith(prefix):
                return by_lang.get(lang, by_lang["en"])
        return ""

    replaced = _BRACE_RE.sub(_repl, text)
    if replaced != text and "{{" in replaced:
        return _expand_braces(replaced, stringtable, lang, depth + 1)
    return replaced


def _strip_runtime_tracker_lines(text: str) -> str:
    """Remove trailing live-match tracker blocks (e.g. 'Damage this round: @f1@')."""
    if not _TRACKER_TOKEN_RE.search(text):
        return text
    # Split on double or single <br>
    blocks = re.split(r"(<br\s*/?>)", text, flags=re.IGNORECASE)
    kept: list[str] = []
    i = 0
    while i < len(blocks):
        chunk = blocks[i]
        if _TRACKER_TOKEN_RE.search(chunk):
            # Also drop preceding separator <br> tokens so we don't leave trailing empty lines
            while kept and re.fullmatch(r"<br\s*/?>|\s*", kept[-1], flags=re.IGNORECASE):
                kept.pop()
            i += 1
            # Skip immediately following <br> attached to the removed line
            while i < len(blocks) and re.fullmatch(r"<br\s*/?>|\s*", blocks[i], flags=re.IGNORECASE):
                i += 1
            continue
        kept.append(chunk)
        i += 1
    out = "".join(kept).strip()
    out = re.sub(r"(?:<br\s*/?>\s*)+$", "", out, flags=re.IGNORECASE).strip()
    return out


def _resolve_at_placeholders(
    text: str,
    dv_map: dict[str, float],
    calcs_by_low: dict[str, dict[str, Any]],
    lang: str,
) -> str:
    if "@" not in text:
        return text

    def _repl(match: re.Match[str]) -> str:
        expr = match.group(1).strip()
        low = expr.lower()

        # Check explicit scaling suffix: Key*100, Key*-100, Key*100.0, Key/100, Key.0
        mult = 1.0
        decimals = 2
        base_key = low
        m_mul = re.fullmatch(r"(.+?)\s*\*\s*(-?[0-9]*\.?[0-9]+)", base_key)
        if m_mul:
            base_key = m_mul.group(1).strip()
            mult = float(m_mul.group(2))
        else:
            m_div = re.fullmatch(r"(.+?)\s*/\s*(-?[0-9]*\.?[0-9]+)", base_key)
            if m_div and abs(float(m_div.group(2))) > 1e-9:
                base_key = m_div.group(1).strip()
                mult = 1.0 / float(m_div.group(2))

        m_dec = re.fullmatch(r"(.+?)\.([0-3])", base_key)
        if m_dec:
            base_key = m_dec.group(1)
            decimals = int(m_dec.group(2))

        # Strip Riot cross-spell scope prefix e.g. 'spell.Augment_ShadowRunner:MSAmount' -> 'msamount'
        if ":" in base_key and base_key.startswith("spell."):
            base_key = base_key.split(":", 1)[1].strip()

        if base_key == "teamsize":
            return "3"
        if base_key in SPELL_KEYBIND_MAP:
            return SPELL_KEYBIND_MAP[base_key]

        # 1. Check calculations first (handles @TotalDamage@, @CalculatedDamage@, @ShieldValue@)
        if base_key in calcs_by_low:
            res = evaluate_calculation(calcs_by_low[base_key], dv_map, calcs_by_low, lang, outer_mult=mult)
            if res is not None:
                return res

        # 2. Check dataValues (exact, 3x6 prefix, or stripped tooltip prefix)
        dv_val = _lookup_dv(dv_map, base_key)
        if dv_val is not None:
            return fmt_num(dv_val * mult, decimals)

        # 3. Handle common Arena aliases like @Cooldown@ -> BaseCooldown / SpellCooldown
        if base_key == "cooldown":
            for alias in ("basecooldown", "spellcooldown", "activecooldown", "cd"):
                dv_val = _lookup_dv(dv_map, alias)
                if dv_val is not None:
                    return fmt_num(dv_val * mult, decimals)

        # 4. Graceful fallback if an obscure hashed calculation is absent: strip raw @Token@
        return "?"

    return _AT_TOKEN_RE.sub(_repl, text)


def riot_markup_to_rich_html(markup: str) -> str:
    """Convert resolved Riot XML markup + `%i:...%` icon tokens into XSS-safe semantic HTML."""
    if not markup:
        return ""

    # First replace %i:iconName% with a temporary safe placeholder so XML tokenization preserves it
    parts: list[str] = []
    open_stack: list[str] = []
    pos = 0

    def _emit_text(chunk: str) -> None:
        if not chunk:
            return
        last = 0
        for m in _INLINE_ICON_RE.finditer(chunk):
            if m.start() > last:
                parts.append(html.escape(chunk[last : m.start()]))
            ikey = INLINE_ICON_MAP.get(m.group(1).lower(), "")
            if ikey:
                parts.append(f'<i class="stat-ico stat-ico-{ikey}" aria-hidden="true"></i>')
            last = m.end()
        if last < len(chunk):
            parts.append(html.escape(chunk[last:]))

    for m in _XML_TOKEN_RE.finditer(markup):
        if m.start() > pos:
            _emit_text(markup[pos : m.start()])
        is_close = m.group(1) == "/"
        tag_low = m.group(2).lower()

        if tag_low == "br":
            if not is_close:
                parts.append("<br>")
        elif tag_low == "li":
            if not is_close:
                parts.append("<br>• ")
        elif tag_low in TAG_CLASS_MAP:
            cls = TAG_CLASS_MAP[tag_low]
            if not is_close:
                parts.append(f'<span class="tt-{cls}">')
                open_stack.append(cls)
            else:
                if open_stack:
                    open_stack.pop()
                    parts.append("</span>")
        # Unknown/layout wrapper tags like <mainText> are silently skipped while preserving inner text
        pos = m.end()

    if pos < len(markup):
        _emit_text(markup[pos:])

    while open_stack:
        open_stack.pop()
        parts.append("</span>")

    out = "".join(parts).strip()
    # Collapse excessive consecutive <br> (> 2)
    out = re.sub(r"(<br>\s*){3,}", "<br><br>", out)
    out = re.sub(r"^(<br>\s*)+", "", out)
    out = re.sub(r"(<br>\s*)+$", "", out)
    return out


def markup_to_plain_text(markup: str) -> str:
    """Convert resolved Riot markup into clean single-line searchable plain text."""
    if not markup:
        return ""
    cleaned = _INLINE_ICON_RE.sub("", markup)
    cleaned = re.sub(r"<br\s*/?>", " ", cleaned, flags=re.IGNORECASE)
    cleaned = _HTML_TAG_STRIP_RE.sub(" ", cleaned)
    return _WHITESPACE_RE.sub(" ", cleaned).strip()


def render_augment_tooltip(
    *,
    desc: str | None,
    tooltip: str | None,
    data_values: Any,
    calculations: dict[str, Any] | None,
    stringtable: dict[str, str] | None = None,
    lang: str = "en",
) -> tuple[str, str]:
    """Resolve an Arena Augment's dynamic formulas and return `(plain_text, rich_html)`."""
    st = stringtable or {}
    dv_map = normalize_data_values(data_values)
    calcs_low = {
        str(k).lower(): v for k, v in (calculations or {}).items() if isinstance(v, dict)
    }

    cand_tooltip = _expand_braces(tooltip or "", st, lang).strip()
    cand_desc = _expand_braces(desc or "", st, lang).strip()

    # Prefer `tooltip` when it contains concrete details (and isn't empty after stripping trackers)
    stripped_tt = _strip_runtime_tracker_lines(cand_tooltip)
    stripped_desc = _strip_runtime_tracker_lines(cand_desc)

    chosen = stripped_tt if len(markup_to_plain_text(stripped_tt)) >= max(10, int(len(markup_to_plain_text(stripped_desc)) * 0.6)) else (stripped_desc or stripped_tt)
    resolved = _resolve_at_placeholders(chosen, dv_map, calcs_low, lang)
    # Clean leftover empty parens like "()" if a cooldown wasn't defined
    resolved = re.sub(r"\(\s*\?\s*[s秒초]?\s*\)", "", resolved)
    # If too many unresolved '?' remain in tooltip, try desc as cleaner fallback
    if resolved.count("?") >= 2 and stripped_desc and stripped_desc != chosen:
        alt = _resolve_at_placeholders(stripped_desc, dv_map, calcs_low, lang)
        if alt.count("?") < resolved.count("?"):
            resolved = alt

    return markup_to_plain_text(resolved), riot_markup_to_rich_html(resolved)


def render_item_tooltip(
    *,
    item_id: int,
    raw_v1_desc: str | None,
    bin_item: dict[str, Any] | None = None,
    stringtable: dict[str, str] | None = None,
    lang: str = "en",
) -> tuple[str, str]:
    """Resolve an item's stats + dynamic passive/active formulas and return `(plain_text, rich_html)`.

    Uses `v1/items.json`'s accurate `<stats>` block combined with `items.cdtb.bin.json` +
    `lol.stringtable.json` (`Item_{id}_Tooltip` / `Item_{id}_Active`) whenever `v1/items.json`
    contains zeroed-out dynamic values or when full bin calculations are available.
    """
    raw_desc = (raw_v1_desc or "").strip()
    st = stringtable or {}

    if not bin_item or not st:
        return markup_to_plain_text(raw_desc), riot_markup_to_rich_html(raw_desc)

    loc_keys = (
        ((bin_item.get("mItemDataClient") or {}).get("mTooltipData") or {}).get("mLocKeys") or {}
    )
    tt_key = str(loc_keys.get("keyTooltip") or f"Item_{item_id}_Tooltip").lower()
    act_key = str(loc_keys.get("keyActive") or f"Item_{item_id}_Active").lower()

    tt_tpl = st.get(tt_key, "")
    act_tpl = st.get(act_key, "")

    if not tt_tpl and not act_tpl:
        return markup_to_plain_text(raw_desc), riot_markup_to_rich_html(raw_desc)

    dv_map = normalize_data_values(bin_item.get("mDataValues"))
    calcs_low = {
        str(k).lower(): v
        for k, v in (bin_item.get("mItemCalculations") or {}).items()
        if isinstance(v, dict)
    }

    # Extract clean localized <stats>...</stats> header from v1/items.json
    stats_match = _STATS_BLOCK_RE.search(raw_desc)
    stats_block = stats_match.group(0) if stats_match else ""
    # Skip empty <stats></stats>
    if stats_block and not markup_to_plain_text(stats_block):
        stats_block = ""

    sections: list[str] = []
    if stats_block:
        sections.append(stats_block)

    for tpl in (tt_tpl, act_tpl):
        if not tpl:
            continue
        expanded = _expand_braces(tpl, st, lang)
        expanded = _strip_runtime_tracker_lines(expanded)
        resolved = _resolve_at_placeholders(expanded, dv_map, calcs_low, lang)
        resolved = re.sub(r"\(\s*\?\s*[s秒초]?\s*\)", "", resolved)
        if markup_to_plain_text(resolved):
            sections.append(resolved)

    combined = "<br><br>".join(sections) if sections else raw_desc
    # Safety check: if bin template produced multiple unresolved '?' (e.g. Talisman Of Ascension
    # random stat rolls), prefer v1_desc whenever v1_desc is clean
    if combined.count("?") >= 2 and raw_desc and raw_desc.count("?") < combined.count("?"):
        return markup_to_plain_text(raw_desc), riot_markup_to_rich_html(raw_desc)

    return markup_to_plain_text(combined), riot_markup_to_rich_html(combined)
