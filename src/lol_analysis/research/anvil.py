"""Dedicated Stat Anvil ("锻体流") Single-Champion Differential & X∈{1,2,3} Anchored Squad Recommender.

Methodological guardrails against survivorship bias:
1. Never conflate `shardblade_confirmed` (item 220012, unlocked ONLY after surviving ~10-14 anvils)
   with the true expected value of committing to a Stat Anvil run.
2. Always evaluate primary champion & squad performance under the Intent-to-Treat (ITT) definition:
   `is_anvil_itt = (build_mode in {"shardblade_confirmed", "anvil_attempt"})`,
   explicitly reporting:
   - ITT Top-3 win rate, ITT Top-1 (吃鸡) rate, ITT avg placement & EB lift vs standard builds
   - Shardblade completion rate P(220012 | ITT) ("成活成型率")
   - Conditional ceiling P(Top3/Top1 | 220012) clearly labeled as survival-conditioned
3. For anchored Stat Anvil squads (`X in {1, 2, 3}`), models separate Anvil-slot & Escort-slot
   contributions using our real 13,149 Stat Anvil squads (`X=1`: 10,331; `X=2`: 1,733; `X=3`: 1,085),
   validated via Match-Grouped 5-Fold CV, and quantifies exact rank & role shifts vs `X=0`.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from itertools import combinations
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl
from sklearn.linear_model import RidgeCV
from sklearn.metrics import mean_squared_error, roc_auc_score
from sklearn.model_selection import GroupKFold
from sklearn.preprocessing import StandardScaler

from lol_analysis.config import Settings
from lol_analysis.research.advisor import (
    ArenaSquadAdvisor,
    _norm_lang,
    localize_archetype_name,
)
from lol_analysis.research.clustering import run_soft_clustering_study
from lol_analysis.research.features import ResearchDataset, load_research_dataset
from lol_analysis.research.mechanics import (
    SQUAD_MECHANIC_FEATURE_NAMES,
    aggregate_champion_telemetry_lookup,
    build_squad_mechanic_features,
    build_static_mechanic_lookup,
    load_static_champion_mechanics,
    parse_participant_challenge_telemetry,
)

ANVIL_MODES = ("shardblade_confirmed", "anvil_attempt")

ANVIL_TIER_I18N: dict[str, dict[str, str]] = {
    "S-锻体天选": {"en": "S · Anvil Chosen", "zh": "S-锻体天选", "ko": "S · 모루 특화"},
    "A-搏鸡利器": {"en": "A · Top-1 Gamble", "zh": "A-搏鸡利器", "ko": "A · 1등 승부수"},
    "B-可玩过渡": {"en": "B · Playable", "zh": "B-可玩过渡", "ko": "B · 무난함"},
    "C-常规更稳": {"en": "C · Standard Better", "zh": "C-常规更稳", "ko": "C · 일반 빌드 권장"},
}


def localize_anvil_tier(raw_tier: str, lang: str = "zh") -> str:
    lcode = _norm_lang(lang)
    entry = ANVIL_TIER_I18N.get(raw_tier)
    if entry:
        return entry.get(lcode, raw_tier)
    return raw_tier

# Key validated Phase 2A mechanics retained in regime-specific Stat Anvil models (compact to prevent overfitting X=2/3)
_KEY_ANVIL_MECH_COLS = (
    "sq_range_spread",
    "sq_dmg_type_entropy",
    "sq_style_spell_std",
    "sq_tel_mate_hs_max",
    "sq_tel_mate_hs_second",
    "sq_tel_frontline_sum",
    "sq_tel_ally_save_max",
    "sq_durability_sum",
)


@dataclass
class AnvilCandidateRec:
    champion_id: int
    name_zh: str
    title_zh: str
    top1_archetype: str
    assigned_slot: str  # "anvil" or "escort"
    anvil_tier: str
    predicted_top3: float
    predicted_top1: float
    predicted_place: float
    predicted_carrier_sb_rate: float
    champ_role_metric: float  # ITT anvil top3 if slot=="anvil", else escort/std top3
    itt_lift_top3: float
    itt_lift_top1: float
    rank_x0: int | None
    rank_shift_vs_x0: int | None  # positive = rose in priority under X-anvil anchor!
    reasons: list[str] = field(default_factory=list)


@dataclass
class AnvilSquadAssignment:
    anvil_ids: list[int]
    escort_ids: list[int]
    anvil_names_zh: list[str]
    escort_names_zh: list[str]
    predicted_top3: float
    predicted_top1: float
    predicted_place: float
    predicted_carrier_sb_rate: float
    notes: list[str] = field(default_factory=list)


@dataclass
class AnvilRecommendationResult:
    anvil_slots: int
    goal: str  # "top3" or "top1"
    target_slot_role: str  # "anvil" or "escort"
    fixed_anvil_ids: list[int]
    fixed_escort_ids: list[int]
    regime_summary: dict[str, Any]
    shift_insights: list[str]
    recommendations: list[AnvilCandidateRec]
    avoid_candidates: list[AnvilCandidateRec]
    biggest_risers_vs_x0: list[AnvilCandidateRec]
    biggest_fallers_vs_x0: list[AnvilCandidateRec]


@dataclass
class AnvilStudyArtifacts:
    patch: str
    queue_id: int
    output_dir: Path
    report_path: Path
    model_path: Path
    parquet_files: dict[str, Path]
    champion_anvil_profiles: pl.DataFrame
    regime_summary: pl.DataFrame
    regime_archetype_shifts: pl.DataFrame
    cv_metrics: pl.DataFrame


def _two_prop_z(p1: float, n1: int, p2: float, n2: int) -> float:
    if n1 <= 0 or n2 <= 0:
        return 0.0
    p_pool = (p1 * n1 + p2 * n2) / (n1 + n2)
    se = float(np.sqrt(max(p_pool * (1.0 - p_pool) * (1.0 / n1 + 1.0 / n2), 1e-8)))
    return float((p1 - p2) / se)


def _classify_anvil_tier(
    eb_itt_lift_top3: float,
    eb_itt_lift_top1: float,
    eb_anvil_top3: float,
    eb_sb_rate: float,
) -> str:
    if (eb_itt_lift_top3 >= -0.015 and eb_itt_lift_top1 >= 0.018) or (
        eb_anvil_top3 >= 0.50 and eb_sb_rate >= 0.75
    ):
        return "S-锻体天选"
    if eb_itt_lift_top1 >= 0.020 and eb_itt_lift_top3 >= -0.075:
        return "A-搏鸡利器"
    if eb_itt_lift_top3 >= -0.065:
        return "B-可玩过渡"
    return "C-常规更稳"


def compute_champion_anvil_profiles(
    participants_df: pl.DataFrame,
    taxonomy_df: pl.DataFrame,
    champion_profiles: pl.DataFrame,
    *,
    prior_std: float = 15.0,
    prior_anvil: float = 20.0,
    prior_escort: float = 20.0,
) -> tuple[pl.DataFrame, pl.DataFrame, pl.DataFrame]:
    """Compute per-champion ITT Stat Anvil differential, squad regime summary & archetype shifts."""
    df = participants_df.filter(pl.col("placement") > 0).with_columns(
        [
            pl.col("build_mode").is_in(list(ANVIL_MODES)).alias("is_anvil_itt"),
            pl.col("is_top_half").cast(pl.Float64).alias("win_f"),
            pl.col("is_top1").cast(pl.Float64).alias("top1_f"),
            pl.col("placement").cast(pl.Float64).alias("place_f"),
            pl.col("has_shardblade").cast(pl.Float64).alias("sb_f"),
        ]
    )

    sq_agg = df.group_by(["match_id", "subteam_id"]).agg(
        [
            pl.col("is_anvil_itt").sum().cast(pl.Int32).alias("sq_anvil_cnt"),
            pl.col("sb_f").sum().alias("sq_sb_cnt"),
            pl.col("place_f").first().alias("sq_place"),
            pl.col("win_f").first().alias("sq_top3"),
            pl.col("top1_f").first().alias("sq_top1"),
        ]
    )
    df = df.join(sq_agg.select(["match_id", "subteam_id", "sq_anvil_cnt", "sq_sb_cnt"]), on=["match_id", "subteam_id"], how="left")

    # 1. Squad regime summary (X = 0, 1, 2, 3)
    regime_summary = (
        sq_agg.filter(pl.col("sq_anvil_cnt").is_in([0, 1, 2, 3]))
        .group_by("sq_anvil_cnt")
        .agg(
            [
                pl.len().alias("squads"),
                pl.col("sq_place").mean().round(3).alias("avg_placement"),
                pl.col("sq_top3").mean().round(4).alias("top3_rate"),
                pl.col("sq_top1").mean().round(4).alias("top1_rate"),
                pl.when(pl.col("sq_anvil_cnt") > 0)
                .then(pl.col("sq_sb_cnt") / pl.col("sq_anvil_cnt"))
                .otherwise(0.0)
                .mean()
                .round(4)
                .alias("carrier_sb_completion_rate"),
            ]
        )
        .sort("sq_anvil_cnt")
    )

    # Global priors
    std_all = df.filter(~pl.col("is_anvil_itt"))
    anv_all = df.filter(pl.col("is_anvil_itt"))
    g_std_top3 = float(std_all["win_f"].mean() or 0.50)
    g_std_top1 = float(std_all["top1_f"].mean() or 0.165)
    g_std_place = float(std_all["place_f"].mean() or 3.48)

    g_anv_top3 = float(anv_all["win_f"].mean() or 0.42)
    g_anv_top1 = float(anv_all["top1_f"].mean() or 0.18)
    g_anv_place = float(anv_all["place_f"].mean() or 3.74)
    g_sb_rate = float(anv_all["sb_f"].mean() or 0.72)

    esc1_all = df.filter((pl.col("sq_anvil_cnt") == 1) & (~pl.col("is_anvil_itt")))
    esc2_all = df.filter((pl.col("sq_anvil_cnt") == 2) & (~pl.col("is_anvil_itt")))
    g_e1_top3 = float(esc1_all["win_f"].mean() or 0.46)
    g_e1_top1 = float(esc1_all["top1_f"].mean() or 0.18)
    g_e1_sb = float((esc1_all["sq_sb_cnt"] >= 1).cast(pl.Float64).mean() or 0.75)
    g_e2_top3 = float(esc2_all["win_f"].mean() or 0.40)
    g_e2_top1 = float(esc2_all["top1_f"].mean() or 0.19)

    # Per-champion aggregations across standard, ITT anvil, confirmed shardblade, and X=1/X=2 escorts
    def _agg_map(sub_df: pl.DataFrame) -> dict[int, dict[str, float]]:
        if sub_df.is_empty():
            return {}
        g = sub_df.group_by("champion_id").agg(
            [
                pl.len().alias("n"),
                pl.col("win_f").sum().alias("sw"),
                pl.col("top1_f").sum().alias("st1"),
                pl.col("place_f").sum().alias("sp"),
                pl.col("sb_f").sum().alias("ssb"),
                (pl.col("sq_sb_cnt") >= 1).cast(pl.Float64).sum().alias("scsb"),
            ]
        )
        return {
            int(r["champion_id"]): {
                "n": int(r["n"]),
                "sw": float(r["sw"]),
                "st1": float(r["st1"]),
                "sp": float(r["sp"]),
                "ssb": float(r["ssb"]),
                "scsb": float(r["scsb"]),
            }
            for r in g.iter_rows(named=True)
        }

    m_std = _agg_map(std_all)
    m_anv = _agg_map(anv_all)
    m_sb = _agg_map(df.filter(pl.col("build_mode") == "shardblade_confirmed"))
    m_e1 = _agg_map(esc1_all)
    m_e2 = _agg_map(esc2_all)

    cp_meta: dict[int, dict[str, Any]] = {}
    if not champion_profiles.is_empty():
        for r in champion_profiles.select(
            ["champion_id", "top1_archetype_id", "top1_archetype"]
        ).iter_rows(named=True):
            cp_meta[int(r["champion_id"])] = r

    champ_rows: list[dict[str, Any]] = []
    for trow in taxonomy_df.iter_rows(named=True):
        cid = int(trow["champion_id"])
        s = m_std.get(cid, {"n": 0, "sw": 0.0, "st1": 0.0, "sp": 0.0})
        a = m_anv.get(cid, {"n": 0, "sw": 0.0, "st1": 0.0, "sp": 0.0, "ssb": 0.0})
        sb = m_sb.get(cid, {"n": 0, "sw": 0.0, "st1": 0.0, "sp": 0.0})
        e1 = m_e1.get(cid, {"n": 0, "sw": 0.0, "st1": 0.0, "scsb": 0.0})
        e2 = m_e2.get(cid, {"n": 0, "sw": 0.0, "st1": 0.0})

        n_std, n_anv, n_sb = int(s["n"]), int(a["n"]), int(sb["n"])
        n_tot = n_std + n_anv
        anvil_rate = (n_anv / n_tot) if n_tot > 0 else 0.0

        eb_std_top3 = (s["sw"] + prior_std * g_std_top3) / (n_std + prior_std)
        eb_std_top1 = (s["st1"] + prior_std * g_std_top1) / (n_std + prior_std)
        eb_std_place = (s["sp"] + prior_std * g_std_place) / (n_std + prior_std)

        eb_anv_top3 = (a["sw"] + prior_anvil * g_anv_top3) / (n_anv + prior_anvil)
        eb_anv_top1 = (a["st1"] + prior_anvil * g_anv_top1) / (n_anv + prior_anvil)
        eb_anv_place = (a["sp"] + prior_anvil * g_anv_place) / (n_anv + prior_anvil)
        eb_sb_rate = (a["ssb"] + prior_anvil * g_sb_rate) / (n_anv + prior_anvil)

        raw_std_top3 = (s["sw"] / n_std) if n_std > 0 else g_std_top3
        raw_std_top1 = (s["st1"] / n_std) if n_std > 0 else g_std_top1
        raw_anv_top3 = (a["sw"] / n_anv) if n_anv > 0 else g_anv_top3
        raw_anv_top1 = (a["st1"] / n_anv) if n_anv > 0 else g_anv_top1

        eb_lift_top3 = eb_anv_top3 - eb_std_top3
        eb_lift_top1 = eb_anv_top1 - eb_std_top1
        eb_lift_place = eb_anv_place - eb_std_place

        z_top3 = _two_prop_z(raw_anv_top3, n_anv, raw_std_top3, n_std)
        z_top1 = _two_prop_z(raw_anv_top1, n_anv, raw_std_top1, n_std)

        cond_sb_top3 = (sb["sw"] / n_sb) if n_sb > 0 else None
        cond_sb_top1 = (sb["st1"] / n_sb) if n_sb > 0 else None

        n_e1, n_e2 = int(e1["n"]), int(e2["n"])
        eb_e1_top3 = (e1["sw"] + prior_escort * g_e1_top3) / (n_e1 + prior_escort)
        eb_e1_top1 = (e1["st1"] + prior_escort * g_e1_top1) / (n_e1 + prior_escort)
        eb_e1_csb = (e1["scsb"] + prior_escort * g_e1_sb) / (n_e1 + prior_escort)
        eb_e2_top3 = (e2["sw"] + prior_escort * g_e2_top3) / (n_e2 + prior_escort)
        eb_e2_top1 = (e2["st1"] + prior_escort * g_e2_top1) / (n_e2 + prior_escort)

        cmeta = cp_meta.get(cid, {})
        champ_rows.append(
            {
                "champion_id": cid,
                "name_zh": str(trow.get("name_zh") or trow.get("name_en") or cid),
                "title_zh": str(trow.get("title_zh") or ""),
                "name_en": str(trow.get("name_en") or ""),
                "official_subclass": str(trow.get("subclass_primary") or ""),
                "top1_archetype_id": int(cmeta.get("top1_archetype_id", 0)),
                "top1_archetype": str(cmeta.get("top1_archetype", "未分类")),
                "total_games": n_tot,
                "std_games": n_std,
                "anvil_itt_games": n_anv,
                "shardblade_games": n_sb,
                "anvil_pick_rate": round(anvil_rate, 4),
                "eb_sb_completion_rate": round(eb_sb_rate, 4),
                "eb_std_top3": round(eb_std_top3, 4),
                "eb_std_top1": round(eb_std_top1, 4),
                "eb_std_place": round(eb_std_place, 3),
                "eb_anvil_top3": round(eb_anv_top3, 4),
                "eb_anvil_top1": round(eb_anv_top1, 4),
                "eb_anvil_place": round(eb_anv_place, 3),
                "eb_itt_lift_top3": round(eb_lift_top3, 4),
                "eb_itt_lift_top1": round(eb_lift_top1, 4),
                "eb_itt_lift_place": round(eb_lift_place, 3),
                "z_itt_top3": round(z_top3, 2),
                "z_itt_top1": round(z_top1, 2),
                "cond_sb_top3": round(cond_sb_top3, 4) if cond_sb_top3 is not None else None,
                "cond_sb_top1": round(cond_sb_top1, 4) if cond_sb_top1 is not None else None,
                "anvil_tier": _classify_anvil_tier(eb_lift_top3, eb_lift_top1, eb_anv_top3, eb_sb_rate),
                "escort_x1_games": n_e1,
                "eb_escort_x1_top3": round(eb_e1_top3, 4),
                "eb_escort_x1_top1": round(eb_e1_top1, 4),
                "eb_escort_x1_carrier_sb": round(eb_e1_csb, 4),
                "escort_x2_games": n_e2,
                "eb_escort_x2_top3": round(eb_e2_top3, 4),
                "eb_escort_x2_top1": round(eb_e2_top1, 4),
            }
        )

    champ_anvil_df = pl.DataFrame(champ_rows).sort("eb_itt_lift_top1", descending=True)

    # 2. Archetype shift table across X=0 baseline, X=1 Escort, X=1 Carrier, X=2 Escort, X=3 All-Anvil
    df_arch = df.join(
        champ_anvil_df.select(["champion_id", "top1_archetype_id", "top1_archetype"]),
        on="champion_id",
        how="left",
    )

    def _arch_slice(sub: pl.DataFrame, role_label: str) -> list[dict[str, Any]]:
        if sub.is_empty():
            return []
        g = sub.group_by(["top1_archetype_id", "top1_archetype"]).agg(
            [
                pl.len().alias("n"),
                pl.col("win_f").mean().alias("top3"),
                pl.col("top1_f").mean().alias("top1"),
                pl.col("place_f").mean().alias("place"),
                pl.when(pl.col("sq_anvil_cnt") > 0)
                .then(pl.col("sq_sb_cnt") / pl.col("sq_anvil_cnt"))
                .otherwise(0.0)
                .mean()
                .alias("carrier_sb"),
            ]
        )
        mean_top3 = float(sub["win_f"].mean() or 0.5)
        mean_top1 = float(sub["top1_f"].mean() or 0.165)
        out_r = []
        for r in g.iter_rows(named=True):
            out_r.append(
                {
                    "regime_role": role_label,
                    "archetype_id": int(r["top1_archetype_id"] or 0),
                    "archetype_name": str(r["top1_archetype"] or "未分类"),
                    "n": int(r["n"]),
                    "top3_rate": round(float(r["top3"]), 4),
                    "rel_top3_vs_regime": round(float(r["top3"]) - mean_top3, 4),
                    "top1_rate": round(float(r["top1"]), 4),
                    "rel_top1_vs_regime": round(float(r["top1"]) - mean_top1, 4),
                    "avg_placement": round(float(r["place"]), 3),
                    "carrier_sb_rate": round(float(r["carrier_sb"]), 4),
                }
            )
        return out_r

    shift_rows: list[dict[str, Any]] = []
    shift_rows.extend(_arch_slice(df_arch.filter(pl.col("sq_anvil_cnt") == 0), "X0_standard"))
    shift_rows.extend(
        _arch_slice(df_arch.filter((pl.col("sq_anvil_cnt") == 1) & (~pl.col("is_anvil_itt"))), "X1_escort")
    )
    shift_rows.extend(
        _arch_slice(df_arch.filter((pl.col("sq_anvil_cnt") == 1) & (pl.col("is_anvil_itt"))), "X1_carrier")
    )
    shift_rows.extend(
        _arch_slice(df_arch.filter((pl.col("sq_anvil_cnt") == 2) & (~pl.col("is_anvil_itt"))), "X2_escort")
    )
    shift_rows.extend(
        _arch_slice(df_arch.filter((pl.col("sq_anvil_cnt") == 2) & (pl.col("is_anvil_itt"))), "X2_carrier")
    )
    shift_rows.extend(_arch_slice(df_arch.filter(pl.col("sq_anvil_cnt") == 3), "X3_all_anvil"))

    regime_shifts_df = pl.DataFrame(shift_rows).sort(["regime_role", "rel_top3_vs_regime"], descending=[False, True])
    return champ_anvil_df, regime_summary, regime_shifts_df


def _build_anvil_squad_features(
    anvil_lists: list[list[int]],
    escort_lists: list[list[int]],
    champ_map: dict[int, dict[str, Any]],
    arch_lookup: dict[int, np.ndarray],
    static_lookup: dict[int, np.ndarray],
    static_fb: np.ndarray,
    tel_lookup: dict[int, np.ndarray],
    tel_fb: np.ndarray,
    k: int,
    mech_indices: list[int],
) -> np.ndarray:
    """Build pooled hierarchical feature vector separating Anvil-carrier slots, Standard-escort slots & X=1/2/3 regime."""
    n = len(anvil_lists)
    # 12 scalar features (incl. regime indicators is_x2, is_x3 & x2-escort frontline term) + 2*K slot archetypes + key mechanics
    n_feats = 12 + 2 * k + len(mech_indices)
    out = np.zeros((n, n_feats), dtype=np.float64)
    full_squads = [a + e for a, e in zip(anvil_lists, escort_lists, strict=False)]
    x_mech_all = build_squad_mechanic_features(full_squads, static_lookup, static_fb, tel_lookup, tel_fb)
    x_mech_key = x_mech_all[:, mech_indices]
    arch_fb = np.full(k, 1.0 / k, dtype=np.float64)

    for i, (anv_ids, esc_ids) in enumerate(zip(anvil_lists, escort_lists, strict=False)):
        x_cnt = len(anv_ids)
        if anv_ids:
            a_t3 = np.array([float(champ_map[c]["eb_anvil_top3"]) for c in anv_ids])
            a_t1 = np.array([float(champ_map[c]["eb_anvil_top1"]) for c in anv_ids])
            a_sb = np.array([float(champ_map[c]["eb_sb_completion_rate"]) for c in anv_ids])
            a_arch = np.mean([arch_lookup.get(c, arch_fb) for c in anv_ids], axis=0)
            a_t3_m, a_t3_min, a_t1_m, a_sb_m = (
                float(a_t3.mean()),
                float(a_t3.min()),
                float(a_t1.mean()),
                float(a_sb.mean()),
            )
        else:
            a_t3_m = a_t3_min = a_t1_m = a_sb_m = 0.0
            a_arch = np.zeros(k, dtype=np.float64)

        if esc_ids:
            if x_cnt == 1:
                e_t3 = np.array(
                    [
                        0.60 * float(champ_map[c]["eb_std_top3"])
                        + 0.40 * float(champ_map[c]["eb_escort_x1_top3"])
                        for c in esc_ids
                    ]
                )
                e_t1 = np.array(
                    [
                        0.60 * float(champ_map[c]["eb_std_top1"])
                        + 0.40 * float(champ_map[c]["eb_escort_x1_top1"])
                        for c in esc_ids
                    ]
                )
                e_csb = np.array([float(champ_map[c]["eb_escort_x1_carrier_sb"]) for c in esc_ids])
            else:
                e_t3 = np.array(
                    [
                        0.65 * float(champ_map[c]["eb_std_top3"])
                        + 0.35 * float(champ_map[c]["eb_escort_x2_top3"])
                        for c in esc_ids
                    ]
                )
                e_t1 = np.array(
                    [
                        0.65 * float(champ_map[c]["eb_std_top1"])
                        + 0.35 * float(champ_map[c]["eb_escort_x2_top1"])
                        for c in esc_ids
                    ]
                )
                e_csb = np.array([float(champ_map[c]["eb_escort_x1_carrier_sb"]) for c in esc_ids])
            e_arch = np.mean([arch_lookup.get(c, arch_fb) for c in esc_ids], axis=0)
            e_t3_m, e_t3_min, e_t1_m, e_csb_m = (
                float(e_t3.mean()),
                float(e_t3.min()),
                float(e_t1.mean()),
                float(e_csb.mean()),
            )
            # Escort tankiness proxy (durability) specifically interacted with X=2 solo-escort regime
            esc_dur = float(np.mean([float(static_lookup.get(c, static_fb)[1]) for c in esc_ids]))
        else:
            e_t3_m = e_t3_min = e_t1_m = e_csb_m = 0.0
            e_arch = np.zeros(k, dtype=np.float64)
            esc_dur = 0.0

        scalars = [
            1.0 if x_cnt == 2 else 0.0,
            1.0 if x_cnt == 3 else 0.0,
            a_t3_m,
            a_t3_min,
            a_t1_m,
            a_sb_m,
            e_t3_m,
            e_t3_min,
            e_t1_m,
            e_csb_m,
            float(a_t3_m * e_t3_m) if (anv_ids and esc_ids) else 0.0,
            esc_dur if x_cnt == 2 else 0.0,
        ]
        out[i] = np.concatenate([scalars, a_arch, e_arch, x_mech_key[i]])
    return out


def _fast_fold_champ_map(
    train_parts: pl.DataFrame,
    all_cids: list[int],
    *,
    prior_std: float = 15.0,
    prior_anvil: float = 20.0,
    prior_escort: float = 20.0,
) -> dict[int, dict[str, float]]:
    """Fast minimal per-champion Stat Anvil EB strength lookup for nested inner-OOF training."""
    df = train_parts.filter(pl.col("placement") > 0).with_columns(
        [
            pl.col("build_mode").is_in(list(ANVIL_MODES)).alias("is_anvil_itt"),
            pl.col("is_top_half").cast(pl.Float64).alias("win_f"),
            pl.col("is_top1").cast(pl.Float64).alias("top1_f"),
            pl.col("has_shardblade").cast(pl.Float64).alias("sb_f"),
        ]
    )
    sq_agg = df.group_by(["match_id", "subteam_id"]).agg(
        [
            pl.col("is_anvil_itt").sum().cast(pl.Int32).alias("sq_anvil_cnt"),
            pl.col("sb_f").sum().alias("sq_sb_cnt"),
        ]
    )
    df = df.join(sq_agg, on=["match_id", "subteam_id"], how="left")

    std_all = df.filter(~pl.col("is_anvil_itt"))
    anv_all = df.filter(pl.col("is_anvil_itt"))
    esc1_all = df.filter((pl.col("sq_anvil_cnt") == 1) & (~pl.col("is_anvil_itt")))
    esc2_all = df.filter((pl.col("sq_anvil_cnt") == 2) & (~pl.col("is_anvil_itt")))

    g_std_t3 = float(std_all["win_f"].mean() or 0.50)
    g_std_t1 = float(std_all["top1_f"].mean() or 0.165)
    g_anv_t3 = float(anv_all["win_f"].mean() or 0.42)
    g_anv_t1 = float(anv_all["top1_f"].mean() or 0.18)
    g_sb = float(anv_all["sb_f"].mean() or 0.72)
    g_e1_t3 = float(esc1_all["win_f"].mean() or 0.46)
    g_e1_t1 = float(esc1_all["top1_f"].mean() or 0.18)
    g_e1_sb = float((esc1_all["sq_sb_cnt"] >= 1).cast(pl.Float64).mean() or 0.75)
    g_e2_t3 = float(esc2_all["win_f"].mean() or 0.40)
    g_e2_t1 = float(esc2_all["top1_f"].mean() or 0.19)

    def _m(sub: pl.DataFrame) -> dict[int, tuple[int, float, float, float, float]]:
        if sub.is_empty():
            return {}
        g = sub.group_by("champion_id").agg(
            [
                pl.len().alias("n"),
                pl.col("win_f").sum().alias("sw"),
                pl.col("top1_f").sum().alias("st1"),
                pl.col("sb_f").sum().alias("ssb"),
                (pl.col("sq_sb_cnt") >= 1).cast(pl.Float64).sum().alias("scsb"),
            ]
        )
        return {
            int(r[0]): (int(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5]))
            for r in g.iter_rows()
        }

    ms, ma, me1, me2 = _m(std_all), _m(anv_all), _m(esc1_all), _m(esc2_all)
    out: dict[int, dict[str, float]] = {}
    for cid in all_cids:
        ns, sws, st1s, _, _ = ms.get(cid, (0, 0.0, 0.0, 0.0, 0.0))
        na, swa, st1a, ssba, _ = ma.get(cid, (0, 0.0, 0.0, 0.0, 0.0))
        ne1, swe1, st1e1, _, scsbe1 = me1.get(cid, (0, 0.0, 0.0, 0.0, 0.0))
        ne2, swe2, st1e2, _, _ = me2.get(cid, (0, 0.0, 0.0, 0.0, 0.0))
        out[cid] = {
            "eb_std_top3": (sws + prior_std * g_std_t3) / (ns + prior_std),
            "eb_std_top1": (st1s + prior_std * g_std_t1) / (ns + prior_std),
            "eb_anvil_top3": (swa + prior_anvil * g_anv_t3) / (na + prior_anvil),
            "eb_anvil_top1": (st1a + prior_anvil * g_anv_t1) / (na + prior_anvil),
            "eb_sb_completion_rate": (ssba + prior_anvil * g_sb) / (na + prior_anvil),
            "eb_escort_x1_top3": (swe1 + prior_escort * g_e1_t3) / (ne1 + prior_escort),
            "eb_escort_x1_top1": (st1e1 + prior_escort * g_e1_t1) / (ne1 + prior_escort),
            "eb_escort_x1_carrier_sb": (scsbe1 + prior_escort * g_e1_sb) / (ne1 + prior_escort),
            "eb_escort_x2_top3": (swe2 + prior_escort * g_e2_t3) / (ne2 + prior_escort),
            "eb_escort_x2_top1": (st1e2 + prior_escort * g_e2_t1) / (ne2 + prior_escort),
        }
    return out


def _build_nested_oof_anvil_features(
    anv_lists: list[list[int]],
    esc_lists: list[list[int]],
    mids: np.ndarray,
    parts_scope: pl.DataFrame,
    all_cids: list[int],
    arch_lookup: dict[int, np.ndarray],
    static_lookup: dict[int, np.ndarray],
    static_fb: np.ndarray,
    tel_lookup: dict[int, np.ndarray],
    tel_fb: np.ndarray,
    k: int,
    mech_indices: list[int],
    inner_splits: int = 3,
) -> np.ndarray:
    """Compute leak-free nested inner-OOF Stat Anvil features to prevent Ridge target-encoding inflation."""
    n = len(anv_lists)
    n_feats = 12 + 2 * k + len(mech_indices)
    out = np.zeros((n, n_feats), dtype=np.float64)
    k_in = max(2, min(inner_splits, int(len(set(mids.tolist())))))
    inner_gkf = GroupKFold(n_splits=k_in)
    dummy = np.zeros(n, dtype=np.int32)
    for _in_tr, in_va in inner_gkf.split(dummy, dummy, groups=mids):
        # Exclude ONLY the held-out inner validation match_ids so all other independent matches inform champion stats
        va_mids = set(mids[in_va].tolist())
        in_parts = parts_scope.filter(~pl.col("match_id").is_in(list(va_mids)))
        in_cmap = _fast_fold_champ_map(in_parts, all_cids)
        out[in_va] = _build_anvil_squad_features(
            [anv_lists[i] for i in in_va],
            [esc_lists[i] for i in in_va],
            in_cmap,
            arch_lookup,
            static_lookup,
            static_fb,
            tel_lookup,
            tel_fb,
            k,
            mech_indices,
        )
    return out


def _fit_ridge_bundle(x: np.ndarray, y: np.ndarray) -> dict[str, Any]:
    sc = StandardScaler()
    xs = sc.fit_transform(x)
    reg = RidgeCV(alphas=(200.0, 1000.0, 5000.0, 20000.0, 60000.0)).fit(xs, y)
    return {
        "mean": [float(v) for v in sc.mean_],
        "scale": [float(v) if float(v) > 1e-12 else 1.0 for v in sc.scale_],
        "coef": [float(v) for v in reg.coef_],
        "intercept": float(reg.intercept_),
        "alpha": float(reg.alpha_),
    }


def _predict_ridge_bundle(bundle: dict[str, Any], x: np.ndarray, lo: float, hi: float) -> np.ndarray:
    mean = np.asarray(bundle["mean"], dtype=np.float64)
    scale = np.asarray(bundle["scale"], dtype=np.float64)
    coef = np.asarray(bundle["coef"], dtype=np.float64)
    intercept = float(bundle["intercept"])
    xs = (x - mean) / scale
    return np.clip(xs @ coef + intercept, lo, hi)


def train_anvil_payload(
    ds: ResearchDataset,
    static_mechanics_df: pl.DataFrame,
    *,
    k: int = 8,
    method: str = "gmm",
    n_splits: int = 5,
    random_state: int = 42,
) -> tuple[dict[str, Any], pl.DataFrame, pl.DataFrame, pl.DataFrame, pl.DataFrame]:
    """Train regime-specific Stat Anvil squad models (X=1, 2, 3) with Match-Grouped CV verification."""
    parts_tel = parse_participant_challenge_telemetry(ds.participants)
    clustering = run_soft_clustering_study(
        ds.participants, method=method, k=k, min_champ_games=1, random_state=random_state
    )
    champ_anvil_df, regime_summary_df, regime_shifts_df = compute_champion_anvil_profiles(
        ds.participants, ds.taxonomy, clustering.champion_profiles
    )

    static_lookup, static_fb = build_static_mechanic_lookup(static_mechanics_df)
    tel_lookup, tel_fb = aggregate_champion_telemetry_lookup(parts_tel, prior_weight=10.0)

    p_cols = [f"prob_a{i}" for i in range(clustering.k)]
    arch_lookup: dict[int, np.ndarray] = {}
    for r in clustering.champion_profiles.select(["champion_id", *p_cols]).iter_rows():
        vec = np.array([float(v or 0.0) for v in r[1:]], dtype=np.float64)
        s = float(vec.sum())
        arch_lookup[int(r[0])] = vec / s if s > 1e-12 else np.full(clustering.k, 1.0 / clustering.k)

    # Assemble squad-level anvil vs escort assignments from participants
    p_valid = ds.participants.filter(pl.col("placement") > 0).with_columns(
        pl.col("build_mode").is_in(list(ANVIL_MODES)).alias("is_anvil_itt")
    )
    by_sq: dict[tuple[str, int], dict[str, Any]] = {}
    for mid, st_id, cid, is_anv, has_sb, place, top3, top1 in p_valid.select(
        ["match_id", "subteam_id", "champion_id", "is_anvil_itt", "has_shardblade", "placement", "is_top_half", "is_top1"]
    ).iter_rows():
        key = (str(mid), int(st_id))
        rec = by_sq.setdefault(
            key,
            {
                "match_id": str(mid),
                "anvil": [],
                "escort": [],
                "sb_cnt": 0,
                "place": float(place),
                "top3": float(1.0 if top3 else 0.0),
                "top1": float(1.0 if top1 else 0.0),
            },
        )
        if is_anv:
            rec["anvil"].append(int(cid))
        else:
            rec["escort"].append(int(cid))
        if has_sb:
            rec["sb_cnt"] += 1

    squads_by_x: dict[int, list[dict[str, Any]]] = {1: [], 2: [], 3: []}
    for rec in by_sq.values():
        x_cnt = len(rec["anvil"])
        if x_cnt in (1, 2, 3) and (len(rec["anvil"]) + len(rec["escort"]) == 3):
            squads_by_x[x_cnt].append(rec)

    mech_idx_map = {n: i for i, n in enumerate(SQUAD_MECHANIC_FEATURE_NAMES)}
    mech_indices = [mech_idx_map[c] for c in _KEY_ANVIL_MECH_COLS]

    champ_map = {int(r["champion_id"]): r for r in champ_anvil_df.iter_rows(named=True)}
    all_cids = sorted(champ_map.keys())

    # Hierarchical partial pooling across all X in {1, 2, 3} Stat Anvil squads:
    # shares carrier/escort/mechanic slopes across all ~13k anvil squads while preserving exact regime intercepts
    # so smaller regimes (X=2, X=3) borrow statistical strength and avoid high-variance overfitting!
    pooled_squads: list[dict[str, Any]] = []
    for x_cnt in (1, 2, 3):
        for s in squads_by_x[x_cnt]:
            pooled_squads.append({**s, "x_cnt": x_cnt})

    cv_rows: list[dict[str, Any]] = []
    regime_models: dict[str, dict[str, Any]] = {}

    if len(pooled_squads) >= 15:
        n_all = len(pooled_squads)
        mids_all = np.array([s["match_id"] for s in pooled_squads])
        xcnt_all = np.array([s["x_cnt"] for s in pooled_squads], dtype=np.int32)
        y_t3 = np.array([s["top3"] for s in pooled_squads], dtype=np.float64)
        y_t1 = np.array([s["top1"] for s in pooled_squads], dtype=np.float64)
        y_pl = np.array([s["place"] for s in pooled_squads], dtype=np.float64)
        y_sb = np.array([s["sb_cnt"] / float(s["x_cnt"]) for s in pooled_squads], dtype=np.float64)
        anv_all = [s["anvil"] for s in pooled_squads]
        esc_all = [s["escort"] for s in pooled_squads]

        unique_m = int(len(set(mids_all.tolist())))
        splits_eff = max(2, min(n_splits, unique_m))
        oof_t3 = np.zeros(n_all, dtype=np.float64)
        oof_t1 = np.zeros(n_all, dtype=np.float64)
        oof_pl = np.zeros(n_all, dtype=np.float64)
        x_full_oof = np.zeros((n_all, 12 + 2 * clustering.k + len(mech_indices)), dtype=np.float64)

        gkf = GroupKFold(n_splits=splits_eff)
        for tr_idx, te_idx in gkf.split(np.zeros(n_all), y_t3.astype(np.int32), groups=mids_all):
            te_mids = set(mids_all[te_idx].tolist())
            tr_parts = ds.participants.filter(~pl.col("match_id").is_in(list(te_mids)))
            fold_cmap = _fast_fold_champ_map(tr_parts, all_cids)

            x_tr = _build_nested_oof_anvil_features(
                [anv_all[i] for i in tr_idx],
                [esc_all[i] for i in tr_idx],
                mids_all[tr_idx],
                tr_parts,
                all_cids,
                arch_lookup,
                static_lookup,
                static_fb,
                tel_lookup,
                tel_fb,
                clustering.k,
                mech_indices,
                inner_splits=3,
            )
            x_te = _build_anvil_squad_features(
                [anv_all[i] for i in te_idx],
                [esc_all[i] for i in te_idx],
                fold_cmap,
                arch_lookup,
                static_lookup,
                static_fb,
                tel_lookup,
                tel_fb,
                clustering.k,
                mech_indices,
            )
            x_full_oof[te_idx] = x_te

            b_t3 = _fit_ridge_bundle(x_tr, y_t3[tr_idx])
            b_t1 = _fit_ridge_bundle(x_tr, y_t1[tr_idx])
            b_pl = _fit_ridge_bundle(x_tr, y_pl[tr_idx])
            oof_t3[te_idx] = _predict_ridge_bundle(b_t3, x_te, 0.02, 0.98)
            oof_t1[te_idx] = _predict_ridge_bundle(b_t1, x_te, 0.01, 0.90)
            oof_pl[te_idx] = _predict_ridge_bundle(b_pl, x_te, 1.0, 6.0)

        # Report per-regime CV accuracy from the single pooled leak-free OOF predictions
        for x_cnt in (1, 2, 3):
            mask = xcnt_all == x_cnt
            n_sub = int(mask.sum())
            if n_sub < 5:
                continue
            yt3_s, yt1_s, ypl_s = y_t3[mask], y_t1[mask], y_pl[mask]
            ot3_s, ot1_s, opl_s = oof_t3[mask], oof_t1[mask], oof_pl[mask]
            cv_rows.append(
                {
                    "anvil_slots": x_cnt,
                    "squads": n_sub,
                    "matches": int(len(set(mids_all[mask].tolist()))),
                    "oof_place_rmse": round(float(np.sqrt(mean_squared_error(ypl_s, opl_s))), 4),
                    "oof_top3_auc": round(float(roc_auc_score(yt3_s.astype(np.int32), ot3_s)), 4)
                    if len(np.unique(yt3_s)) >= 2
                    else None,
                    "oof_top1_auc": round(float(roc_auc_score(yt1_s.astype(np.int32), ot1_s)), 4)
                    if len(np.unique(yt1_s)) >= 2
                    else None,
                }
            )

        # Fit final pooled model on outer-OOF features and store under pooled key (and alias for X=1/2/3)
        pooled_bundle = {
            "squads": n_all,
            "top3": _fit_ridge_bundle(x_full_oof, y_t3),
            "top1": _fit_ridge_bundle(x_full_oof, y_t1),
            "place": _fit_ridge_bundle(x_full_oof, y_pl),
            "carrier_sb": _fit_ridge_bundle(x_full_oof, y_sb),
        }
        regime_models["pooled"] = pooled_bundle
        for x_cnt in (1, 2, 3):
            if int((xcnt_all == x_cnt).sum()) > 0:
                regime_models[str(x_cnt)] = pooled_bundle

    # Build JSON-safe payload
    champions_json: dict[str, dict[str, Any]] = {}
    for cid, row in champ_map.items():
        champions_json[str(cid)] = {
            **{k_col: row[k_col] for k_col in row},
            "arch_probs": [round(float(v), 6) for v in arch_lookup.get(cid, np.full(clustering.k, 1.0 / clustering.k))],
            "static_mech": [round(float(v), 6) for v in static_lookup.get(cid, static_fb)],
            "tel_mech": [round(float(v), 6) for v in tel_lookup.get(cid, tel_fb)],
        }

    regime_summary_map = {
        str(int(r["sq_anvil_cnt"])): {k_col: r[k_col] for k_col in r}
        for r in regime_summary_df.iter_rows(named=True)
    }

    payload = {
        "schema_version": 1,
        "patch": ds.patch,
        "queue_id": ds.queue_id,
        "k": clustering.k,
        "key_mech_cols": list(_KEY_ANVIL_MECH_COLS),
        "regime_summary": regime_summary_map,
        "regime_shifts": regime_shifts_df.to_dicts(),
        "cv_metrics": cv_rows,
        "regime_models": regime_models,
        "champions": champions_json,
    }
    return payload, champ_anvil_df, regime_summary_df, regime_shifts_df, pl.DataFrame(cv_rows)


class StatAnvilAdvisor:
    """Stat Anvil ("锻体流") Single-Champion Differential & Anchored X∈{1,2,3} Squad Recommender."""

    def __init__(
        self,
        payload: dict[str, Any],
        base_advisor: ArenaSquadAdvisor | None = None,
    ) -> None:
        self.payload = payload
        self.patch = str(payload["patch"])
        self.queue_id = int(payload["queue_id"])
        self.k = int(payload["k"])
        self.base_advisor = base_advisor

        self.champions: dict[int, dict[str, Any]] = {
            int(k): v for k, v in payload["champions"].items()
        }
        self.all_champ_ids = sorted(self.champions.keys())
        self.arch_lookup: dict[int, np.ndarray] = {
            cid: np.asarray(c["arch_probs"], dtype=np.float64) for cid, c in self.champions.items()
        }
        self.static_lookup: dict[int, np.ndarray] = {
            cid: np.asarray(c["static_mech"], dtype=np.float64) for cid, c in self.champions.items()
        }
        self.tel_lookup: dict[int, np.ndarray] = {
            cid: np.asarray(c["tel_mech"], dtype=np.float64) for cid, c in self.champions.items()
        }
        self.static_fb = np.mean(list(self.static_lookup.values()), axis=0)
        self.tel_fb = np.mean(list(self.tel_lookup.values()), axis=0)

        mech_idx_map = {n: i for i, n in enumerate(SQUAD_MECHANIC_FEATURE_NAMES)}
        self.mech_indices = [mech_idx_map[c] for c in payload["key_mech_cols"]]
        self.regime_models: dict[str, dict[str, Any]] = payload["regime_models"]
        self.regime_summary: dict[str, dict[str, Any]] = payload["regime_summary"]

    @classmethod
    def load_or_build(
        cls,
        settings: Settings,
        *,
        patch: str = "16.23",
        queue_id: int = 1750,
        k: int = 8,
        force_rebuild: bool = False,
    ) -> StatAnvilAdvisor:
        out_dir = settings.gold_dir_path / "research" / f"patch={patch}"
        model_path = out_dir / "anvil_model.json"
        base_adv = ArenaSquadAdvisor.load_or_build(
            settings, patch=patch, queue_id=queue_id, k=k, force_rebuild=False
        )
        if model_path.exists() and not force_rebuild:
            payload = json.loads(model_path.read_text(encoding="utf-8"))
            if int(payload.get("schema_version", 0)) == 1 and int(payload.get("k", 0)) == k:
                return cls(payload, base_advisor=base_adv)

        ds = load_research_dataset(settings, patch=patch, queue_id=queue_id)
        static_mech = load_static_champion_mechanics(settings, ds.taxonomy, patch=patch)
        payload, *_ = train_anvil_payload(ds, static_mech, k=k)
        out_dir.mkdir(parents=True, exist_ok=True)
        model_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return cls(payload, base_advisor=base_adv)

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
        if self.base_advisor is not None:
            self.base_advisor.enrich_champion_i18n(i18n_map)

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
        lcode = _norm_lang(lang)
        if self.base_advisor is not None:
            return self.base_advisor.resolve_champion(query, lang=lcode)
        if isinstance(query, int):
            if query in self.champions:
                return query
            if lcode == "en":
                raise ValueError(f"Unknown champion_id: {query}")
            if lcode == "ko":
                raise ValueError(f"알 수 없는 챔피언 ID: {query}")
            raise ValueError(f"未知的英雄 ID: {query}")
        q = str(query).strip()
        if q.isdigit() and int(q) in self.champions:
            return int(q)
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
        for cid, c in self.champions.items():
            for fn in lookup_fields:
                val = str(c.get(fn, "")).strip().lower().replace(" ", "").replace("'", "")
                if val and val == ql:
                    return cid
        matches = [
            cid
            for cid, c in self.champions.items()
            if ql
            in " ".join(str(c.get(f, "")) for f in lookup_fields)
            .lower()
            .replace(" ", "")
            .replace("'", "")
        ]
        if len(matches) == 1:
            return matches[0]
        if lcode == "en":
            raise ValueError(f"Could not uniquely resolve champion '{query}'.")
        if lcode == "ko":
            raise ValueError(f"챔피언 '{query}'을(를) 고유하게 식별할 수 없습니다.")
        raise ValueError(f"无法唯一解析英雄 '{query}'。")

    def get_champion_anvil_profile(self, champ_id: int) -> dict[str, Any]:
        """Return single-champion Stat Anvil ITT vs Standard differential breakdown."""
        return dict(self.champions[champ_id])

    def _score_batch(
        self,
        anvil_lists: list[list[int]],
        escort_lists: list[list[int]],
        x_cnt: int,
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        model = self.regime_models.get(str(x_cnt)) or self.regime_models.get("1")
        if model is None:
            raise ValueError(f"No trained Stat Anvil regime model available for X={x_cnt}.")
        x_mat = _build_anvil_squad_features(
            anvil_lists,
            escort_lists,
            self.champions,
            self.arch_lookup,
            self.static_lookup,
            self.static_fb,
            self.tel_lookup,
            self.tel_fb,
            self.k,
            self.mech_indices,
        )
        t3 = _predict_ridge_bundle(model["top3"], x_mat, 0.05, 0.95)
        t1 = _predict_ridge_bundle(model["top1"], x_mat, 0.01, 0.85)
        pl_pred = _predict_ridge_bundle(model["place"], x_mat, 1.0, 6.0)
        sb_pred = _predict_ridge_bundle(model["carrier_sb"], x_mat, 0.10, 0.99)
        return t3, t1, pl_pred, sb_pred

    def evaluate_anvil_assignments(
        self,
        champ_ids: list[int],
        *,
        anvil_slots: int = 1,
        goal: str = "top3",
        lang: str = "zh",
    ) -> list[AnvilSquadAssignment]:
        """Given 3 champions & X∈{1,2,3} anvil slots, rank all C(3, X) assignments of WHO should anvil."""
        lcode = _norm_lang(lang)
        if len(champ_ids) != 3 or len(set(champ_ids)) != 3:
            if lcode == "en":
                raise ValueError("evaluate_anvil_assignments requires 3 distinct champion IDs.")
            if lcode == "ko":
                raise ValueError("모루 역할 배정 평가는 서로 다른 챔피언 3명이 필요합니다.")
            raise ValueError("锻体位分配评估需要恰好 3 名互不相同的英雄。")
        if anvil_slots not in (1, 2, 3):
            if lcode == "en":
                raise ValueError("anvil_slots must be 1, 2, or 3.")
            if lcode == "ko":
                raise ValueError("목표 모루 인원(anvil_slots)은 1, 2 또는 3이어야 합니다.")
            raise ValueError("锻体人数 X 必须为 1、2 或 3。")

        combos = list(combinations(champ_ids, anvil_slots))
        anv_lists = [list(c) for c in combos]
        esc_lists = [[x for x in champ_ids if x not in c] for c in combos]

        t3, t1, pl_p, sb_p = self._score_batch(anv_lists, esc_lists, anvil_slots)
        results: list[AnvilSquadAssignment] = []
        for idx, (a_ids, e_ids) in enumerate(zip(anv_lists, esc_lists, strict=False)):
            notes: list[str] = []
            for aid in a_ids:
                c = self.champions[aid]
                cname = self._champ_name(aid, lcode)
                tier_lbl = localize_anvil_tier(str(c["anvil_tier"]), lcode)
                if lcode == "en":
                    notes.append(
                        f"Anvil {cname}: {tier_lbl} "
                        f"(ITT Top-3 {c['eb_anvil_top3']*100:.1f}%, Top-1 {c['eb_anvil_top1']*100:.1f}%, SB {c['eb_sb_completion_rate']*100:.0f}%)"
                    )
                elif lcode == "ko":
                    notes.append(
                        f"모루 {cname}: {tier_lbl} "
                        f"(ITT Top 3 {c['eb_anvil_top3']*100:.1f}%, 1등 {c['eb_anvil_top1']*100:.1f}%, 완성률 {c['eb_sb_completion_rate']*100:.0f}%)"
                    )
                else:
                    notes.append(
                        f"锻体位 {cname}: {tier_lbl} "
                        f"(ITT前3 {c['eb_anvil_top3']*100:.1f}%, 吃鸡 {c['eb_anvil_top1']*100:.1f}%, 成型率 {c['eb_sb_completion_rate']*100:.0f}%)"
                    )
            for eid in e_ids:
                c = self.champions[eid]
                cname = self._champ_name(eid, lcode)
                arch_lbl = localize_archetype_name(str(c["top1_archetype"]), lcode)
                metric_key = "eb_escort_x1_top3" if anvil_slots == 1 else "eb_escort_x2_top3"
                if lcode == "en":
                    notes.append(
                        f"Escort {cname} ({arch_lbl}): X={anvil_slots} Escort Top-3 {c[metric_key]*100:.1f}%"
                    )
                elif lcode == "ko":
                    notes.append(
                        f"호위 {cname} ({arch_lbl}): X={anvil_slots} 호위 Top 3 {c[metric_key]*100:.1f}%"
                    )
                else:
                    notes.append(
                        f"护航位 {cname} ({arch_lbl}): {anvil_slots}锻护航前3 {c[metric_key]*100:.1f}%"
                    )
            results.append(
                AnvilSquadAssignment(
                    anvil_ids=a_ids,
                    escort_ids=e_ids,
                    anvil_names_zh=[str(self.champions[c]["name_zh"]) for c in a_ids],
                    escort_names_zh=[str(self.champions[c]["name_zh"]) for c in e_ids],
                    predicted_top3=round(float(t3[idx]), 4),
                    predicted_top1=round(float(t1[idx]), 4),
                    predicted_place=round(float(pl_p[idx]), 3),
                    predicted_carrier_sb_rate=round(float(sb_p[idx]), 4),
                    notes=notes,
                )
            )

        if goal == "top1":
            results.sort(key=lambda r: (r.predicted_top1, r.predicted_top3), reverse=True)
        else:
            results.sort(key=lambda r: (r.predicted_top3, r.predicted_top1), reverse=True)
        return results

    def recommend_third_anchored(
        self,
        *,
        fixed_anvil_ids: list[int],
        fixed_escort_ids: list[int],
        anvil_slots: int,
        exclude: list[int] | None = None,
        goal: str = "top3",
        top_n: int = 12,
        bottom_n: int = 5,
        lang: str = "zh",
    ) -> AnvilRecommendationResult:
        """Given 2 picked teammates with anvil/escort roles and total X∈{1,2,3}, recommend Slot #3 & compare vs X=0."""
        lcode = _norm_lang(lang)
        picked = list(fixed_anvil_ids) + list(fixed_escort_ids)
        if len(picked) != 2 or len(set(picked)) != 2:
            if lcode == "en":
                raise ValueError("recommend_third_anchored requires exactly 2 distinct picked champions.")
            if lcode == "ko":
                raise ValueError("모루 3픽 추천은 서로 다른 챔피언 2명이 필요합니다.")
            raise ValueError("锚定锻体补位需要提供恰好 2 名互不相同的已选英雄。")
        if anvil_slots not in (1, 2, 3):
            if lcode == "en":
                raise ValueError("anvil_slots must be 1, 2, or 3.")
            if lcode == "ko":
                raise ValueError("목표 모루 인원(anvil_slots)은 1, 2 또는 3이어야 합니다.")
            raise ValueError("锻体人数 X 必须为 1、2 或 3。")

        rem_anvil = anvil_slots - len(fixed_anvil_ids)
        rem_escort = (3 - anvil_slots) - len(fixed_escort_ids)
        if rem_anvil == 1 and rem_escort == 0:
            target_role = "anvil"
        elif rem_anvil == 0 and rem_escort == 1:
            target_role = "escort"
        else:
            if lcode == "en":
                raise ValueError(
                    f"Role anchor conflict: {len(fixed_anvil_ids)} Anvil + {len(fixed_escort_ids)} Escort slots "
                    f"do not match target X={anvil_slots}."
                )
            if lcode == "ko":
                raise ValueError(
                    f"역할 고정 충돌: 모루 {len(fixed_anvil_ids)}명 + 호위 {len(fixed_escort_ids)}명 지정은 "
                    f"목표 모루 인원 X={anvil_slots}과(와) 일치하지 않습니다."
                )
            raise ValueError(
                f"锚定冲突：已指定 {len(fixed_anvil_ids)} 个锻体位 + {len(fixed_escort_ids)} 个常规位，"
                f"与目标总锻体数 X={anvil_slots} 不匹配。"
            )

        excluded = set(picked) | set(exclude or [])
        candidates = [cid for cid in self.all_champ_ids if cid not in excluded]

        if target_role == "anvil":
            anv_lists = [list(fixed_anvil_ids) + [c] for c in candidates]
            esc_lists = [list(fixed_escort_ids) for _ in candidates]
        else:
            anv_lists = [list(fixed_anvil_ids) for _ in candidates]
            esc_lists = [list(fixed_escort_ids) + [c] for c in candidates]

        t3, t1, pl_p, sb_p = self._score_batch(anv_lists, esc_lists, anvil_slots)

        # Compute X=0 baseline ranking from base_advisor so we can quantify exact rank shifts!
        x0_rank_map: dict[int, int] = {}
        if self.base_advisor is not None:
            res_x0 = self.base_advisor.recommend_third(
                picked,
                exclude=list(exclude or []),
                sort_by="total",
                top_n=len(candidates),
                bottom_n=0,
                lang=lcode,
            )
            for rank_i, rec in enumerate(res_x0.recommendations, start=1):
                x0_rank_map[rec.champion_id] = rank_i

        # Rank candidates under target goal
        order = np.lexsort((-t3, -t1)) if goal == "top1" else np.lexsort((-t1, -t3))

        scored: list[AnvilCandidateRec] = []
        for new_rank, idx in enumerate(order, start=1):
            cid = candidates[int(idx)]
            c = self.champions[cid]
            r_x0 = x0_rank_map.get(cid)
            shift = (r_x0 - new_rank) if r_x0 is not None else None

            reasons: list[str] = []
            if target_role == "anvil":
                role_metric = float(c["eb_anvil_top3"])
                tier_lbl = localize_anvil_tier(str(c["anvil_tier"]), lcode)
                if lcode == "en":
                    reasons.append(
                        f"Anvil Tier {tier_lbl} (ITT Top-3 {c['eb_anvil_top3']*100:.1f}% / Top-1 {c['eb_anvil_top1']*100:.1f}%)"
                    )
                    reasons.append(f"Shardblade completion {c['eb_sb_completion_rate']*100:.0f}%")
                    if float(c["eb_itt_lift_top1"]) >= 0.025:
                        reasons.append(f"Top-1 lift vs Standard {c['eb_itt_lift_top1']*100:+.1f}%")
                elif lcode == "ko":
                    reasons.append(
                        f"모루 티어 {tier_lbl} (ITT Top 3 {c['eb_anvil_top3']*100:.1f}% / 1등 {c['eb_anvil_top1']*100:.1f}%)"
                    )
                    reasons.append(f"조각의 검 완성률 {c['eb_sb_completion_rate']*100:.0f}%")
                    if float(c["eb_itt_lift_top1"]) >= 0.025:
                        reasons.append(f"일반 빌드 대비 1등률 {c['eb_itt_lift_top1']*100:+.1f}%")
                else:
                    reasons.append(
                        f"锻体位评级 {tier_lbl}（ITT前3 {c['eb_anvil_top3']*100:.1f}% / 吃鸡 {c['eb_anvil_top1']*100:.1f}%）"
                    )
                    reasons.append(f"碎片之刃成型率 {c['eb_sb_completion_rate']*100:.0f}%")
                    if float(c["eb_itt_lift_top1"]) >= 0.025:
                        reasons.append(f"吃鸡率相对常规 {c['eb_itt_lift_top1']*100:+.1f}%")
            else:
                e_key = "eb_escort_x1_top3" if anvil_slots == 1 else "eb_escort_x2_top3"
                e_t1_key = "eb_escort_x1_top1" if anvil_slots == 1 else "eb_escort_x2_top1"
                role_metric = float(c[e_key])
                if lcode == "en":
                    reasons.append(
                        f"X={anvil_slots} Escort Top-3 {c[e_key]*100:.1f}% / Top-1 {c[e_t1_key]*100:.1f}%"
                    )
                    if anvil_slots == 1:
                        reasons.append(
                            f"Carrier Shardblade rate {c['eb_escort_x1_carrier_sb']*100:.0f}%"
                        )
                    if anvil_slots == 2 and c["top1_archetype"] in ("法坦/抗性前排", "近战物理冲阵战士"):
                        reasons.append("Top solo early/mid-game stabilizer archetype for X=2 Anvil")
                elif lcode == "ko":
                    reasons.append(
                        f"X={anvil_slots} 호위 Top 3 {c[e_key]*100:.1f}% / 1등 {c[e_t1_key]*100:.1f}%"
                    )
                    if anvil_slots == 1:
                        reasons.append(
                            f"아군 모루 완성률 {c['eb_escort_x1_carrier_sb']*100:.0f}%"
                        )
                    if anvil_slots == 2 and c["top1_archetype"] in ("法坦/抗性前排", "近战物理冲阵战士"):
                        reasons.append("2모루 조합 최고의 초·중반 단독 버팀목 아키타입")
                else:
                    reasons.append(
                        f"{anvil_slots}锻护航前3 {c[e_key]*100:.1f}% / 吃鸡 {c[e_t1_key]*100:.1f}%"
                    )
                    if anvil_slots == 1:
                        reasons.append(f"带飞锻体成型率 {c['eb_escort_x1_carrier_sb']*100:.0f}%")
                    if anvil_slots == 2 and c["top1_archetype"] in ("法坦/抗性前排", "近战物理冲阵战士"):
                        reasons.append("双锻局顶级前中期单人抗压兜底原型")

            if shift is not None and shift >= 25:
                if lcode == "en":
                    reasons.append(f"Priority surged +{shift} ranks vs Normal X=0")
                elif lcode == "ko":
                    reasons.append(f"일반 0모루 대비 우선순위 +{shift}계단 급상승")
                else:
                    reasons.append(f"相比常规0锻位次飙升 +{shift} 位")

            scored.append(
                AnvilCandidateRec(
                    champion_id=cid,
                    name_zh=str(c["name_zh"]),
                    title_zh=str(c["title_zh"]),
                    top1_archetype=str(c["top1_archetype"]),
                    assigned_slot=target_role,
                    anvil_tier=str(c["anvil_tier"]),
                    predicted_top3=round(float(t3[int(idx)]), 4),
                    predicted_top1=round(float(t1[int(idx)]), 4),
                    predicted_place=round(float(pl_p[int(idx)]), 3),
                    predicted_carrier_sb_rate=round(float(sb_p[int(idx)]), 4),
                    champ_role_metric=round(role_metric, 4),
                    itt_lift_top3=round(float(c["eb_itt_lift_top3"]), 4),
                    itt_lift_top1=round(float(c["eb_itt_lift_top1"]), 4),
                    rank_x0=r_x0,
                    rank_shift_vs_x0=shift,
                    reasons=reasons,
                )
            )

        with_shift = [r for r in scored if r.rank_shift_vs_x0 is not None]
        risers = sorted(with_shift, key=lambda r: int(r.rank_shift_vs_x0 or 0), reverse=True)[:5]
        fallers = sorted(with_shift, key=lambda r: int(r.rank_shift_vs_x0 or 0))[:5]

        # Regime-specific strategic shift insights
        insights: list[str] = []
        reg_x = self.regime_summary.get(str(anvil_slots), {})
        reg_0 = self.regime_summary.get("0", {})
        if reg_x and reg_0:
            d_t3 = (float(reg_x["top3_rate"]) - float(reg_0["top3_rate"])) * 100
            d_t1 = (float(reg_x["top1_rate"]) - float(reg_0["top1_rate"])) * 100
            if lcode == "en":
                insights.append(
                    f"Regime benchmark (X={anvil_slots} vs X=0): Squad Top-3 rate {d_t3:+.1f}%, Top-1 rate {d_t1:+.2f}% (higher-variance ceiling trade-off)"
                )
            elif lcode == "ko":
                insights.append(
                    f"표본 기준 비교 (X={anvil_slots} vs 0모루): 팀 평균 Top 3 승률 {d_t3:+.1f}%, 1등률 {d_t1:+.2f}% (고변동성 우승 고점 구조)"
                )
            else:
                insights.append(
                    f"万局基准对比（X={anvil_slots} vs 0锻）：全队平均前 3 率 {d_t3:+.1f}%，但吃鸡率 {d_t1:+.2f}%（高方差搏上限格局）"
                )
        if target_role == "escort" and anvil_slots == 1:
            if lcode == "en":
                insights.append(
                    "X=1 Escort shift: avoid passive low-damage enchanters (X=1 escort Top-3 drops sharply to 40.6%); prioritize early/mid-game carries, divers, or AP bruisers that buy rounds for the Anvil carrier to come online"
                )
            elif lcode == "ko":
                insights.append(
                    "1모루 호위 핵심 변화: 수동적 저화력 유틸 서포터(1모루 호위 Top 3 40.6%로 급락)를 피하고, 모루 담당이 완성될 때까지 초·중반 라운드를 버텨줄 메이지/돌진 전사/원딜 또는 AP 브루저를 우선 선택하세요"
                )
            else:
                insights.append(
                    "1锻局常规护航位核心变化：规避纯被动低伤害软辅（1锻局护航前3暴跌至40.6%），优先选前中期能独立撑场面的法核/冲阵战士/射核或法坦保锻体成型"
                )
        elif target_role == "escort" and anvil_slots == 2:
            if lcode == "en":
                insights.append(
                    "X=2 Solo Escort shift: squishy marksmen/mages often get eliminated early (~37% Top-3); prioritize an AP bruiser/tank or AD diver who can solo-stabilize early rounds (41–43% Top-3, 20–22.5% Top-1)"
                )
            elif lcode == "ko":
                insights.append(
                    "2모루 단독 호위 핵심 변화: 물몸 원딜/메이지는 초·중반에 조기 탈락하기 쉽습니다(Top 3 ~37%). 단독으로 라운드를 끌어줄 AP 브루저/탱커 또는 근접 돌진 전사를 우선하세요(Top 3 41–43%, 1등 20–22.5%)"
                )
            else:
                insights.append(
                    "2锻局唯一常规兜底位核心变化：脆皮射手/法核极易在前中期直接暴毙（前3仅~37%），优先选法坦前排或冲阵战士单人拖回合（前3 41–43%、吃鸡 20–22.5%）"
                )
        elif target_role == "anvil" and anvil_slots == 3:
            if lcode == "en":
                insights.append(
                    "X=3 Full-Anvil shift: commit only to item-independent S/A-tier Anvil carriers with strong base kits and broad stat scaling (melee divers or AP bruisers); strictly avoid core-item-dependent champions"
                )
            elif lcode == "ko":
                insights.append(
                    "전원 3모루 핵심 변화: 코어 아이템 의존도가 낮고 기본 스킬셋으로 초·중반을 버티며 모든 능력치 효율이 높은 S/A티어 모루 특화 챔피언(근접 돌진형 또는 AP 브루저)을 선택하고 아이템 의존형 챔피언을 피하세요"
                )
            else:
                insights.append(
                    "全员3锻局核心变化：必须选择不吃单件核心装、前中期基础技能组能苟回合且全属性利用率高的锻体天选位（近战冲阵或AP盾法），严避依赖核心装的传统英雄"
                )
        else:
            if lcode == "en":
                insights.append(
                    "Slot #3 Anvil Carrier shift: prioritize S-tier ITT Anvil carriers with high Shardblade completion and strong Top-1 lift (e.g., Aurora, Amumu, Mel, Vex, Viego), and avoid item-reliant champions that lose heavily on Anvils (e.g., Yasuo, Sion, K'Sante)"
                )
            elif lcode == "ko":
                insights.append(
                    "3픽 모루 담당 핵심 변화: ITT 조각의 검 완성률과 1등률 증분이 뛰어난 S티어 모루 핵심 챔피언(오로라, 아무무, 멜, 벡스, 비에고 등)을 우선 선택하고, 모루 효율이 크게 떨어지는 아이템 의존형 챔피언(야스오, 사이온, 크산테 등)을 피하세요"
                )
            else:
                insights.append(
                    "第 3 人为锻体位核心变化：优先选择 ITT 锻体成活率高且吃鸡净增显著的锻体天选核（如双界灵兔、阿木木、流光镜影、薇古丝、破败之王），避开传统强但锻体巨亏的装备依赖型英雄（如亚索、赛恩、奎桑提）"
                )

        return AnvilRecommendationResult(
            anvil_slots=anvil_slots,
            goal=goal,
            target_slot_role=target_role,
            fixed_anvil_ids=list(fixed_anvil_ids),
            fixed_escort_ids=list(fixed_escort_ids),
            regime_summary=reg_x,
            shift_insights=insights,
            recommendations=scored[:top_n],
            avoid_candidates=list(reversed(scored[-bottom_n:])) if bottom_n > 0 else [],
            biggest_risers_vs_x0=risers,
            biggest_fallers_vs_x0=fallers,
        )


def _md_table(headers: list[str], rows: list[list[Any]]) -> str:
    if not rows:
        return "_（无满足阈值的记录）_\n"
    lines = [
        "| " + " | ".join(str(h) for h in headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for r in rows:
        lines.append("| " + " | ".join(str(v) if v is not None else "—" for v in r) + " |")
    return "\n".join(lines) + "\n"


def render_anvil_markdown(
    *,
    patch: str,
    queue_id: int,
    champ_anvil_df: pl.DataFrame,
    regime_summary_df: pl.DataFrame,
    regime_shifts_df: pl.DataFrame,
    cv_metrics_df: pl.DataFrame,
    min_anvil_games: int = 50,
) -> str:
    """Render comprehensive Chinese Stat Anvil research report with explicit survivorship-bias guardrails."""
    now_str = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    lines: list[str] = [
        f"# 斗魂竞技场 3×6（Patch {patch} / Queue {queue_id}）锻体流（Stat Anvil）专题研究报告",
        "",
        f"- **生成时间**：{now_str}",
        "- **核心统计口径（ITT 防幸存者偏差）**：`is_anvil_itt = shardblade_confirmed (碎片之刃 220012) ∪ anvil_attempt (≤1件常规装且消费≥4000g)`。",
        "- **重要方法论声明**：仅看 `碎片之刃` 会因「活到后期才出碎片之刃」产生严重幸存者偏差；本报告所有主结论均以 **ITT（意向锻体全样本）** 为准，并单独列出「成型后条件上限（Conditional Ceiling）」供对照；此外玩家主动选锻体可能伴随经济海克斯/自选择效应，请审慎解读因果。",
        "",
        "## 1. 不同锻体人数（X = 0 / 1 / 2 / 3）小队风险-收益结构",
        "",
    ]

    reg_rows = [
        [
            f"X = {r['sq_anvil_cnt']} 锻",
            f"{r['squads']:,}",
            f"{r['avg_placement']:.3f}",
            f"{r['top3_rate']*100:.2f}%",
            f"{r['top1_rate']*100:.2f}%",
            f"{r['carrier_sb_completion_rate']*100:.1f}%" if r["sq_anvil_cnt"] > 0 else "—",
        ]
        for r in regime_summary_df.iter_rows(named=True)
    ]
    lines.append(
        _md_table(
            ["小队锻体人数", "小队数", "均名次", "前 3 率 (稳健下限)", "吃鸡率 Top1 (爆发上限)", "锻体位碎片之刃成型率"],
            reg_rows,
        )
    )

    lines.append("## 2. 单英雄视角：锻体 ITT 真实表现差异榜（锻体场次 ≥ " + str(min_anvil_games) + "）")
    lines.append("")
    eligible = champ_anvil_df.filter(pl.col("anvil_itt_games") >= min_anvil_games)

    lines.append("### 2.1 锻体 ITT 前 3 胜率净增 Top 15（最适合稳健锻体的英雄）")
    lines.append("")
    top_t3 = eligible.sort("eb_itt_lift_top3", descending=True).head(15)
    lines.append(
        _md_table(
            [
                "英雄",
                "评级",
                "实证原型",
                "锻体局数(占比)",
                "成型率",
                "ITT 前3",
                "常规前3",
                "EB 前3净增",
                "ITT 吃鸡",
                "EB 吃鸡净增",
                "成型后吃鸡上限*",
            ],
            [
                [
                    r["name_zh"],
                    r["anvil_tier"],
                    r["top1_archetype"],
                    f"{r['anvil_itt_games']} ({r['anvil_pick_rate']*100:.1f}%)",
                    f"{r['eb_sb_completion_rate']*100:.1f}%",
                    f"{r['eb_anvil_top3']*100:.1f}%",
                    f"{r['eb_std_top3']*100:.1f}%",
                    f"{r['eb_itt_lift_top3']*100:+.2f}%",
                    f"{r['eb_anvil_top1']*100:.1f}%",
                    f"{r['eb_itt_lift_top1']*100:+.2f}%",
                    f"{r['cond_sb_top1']*100:.1f}%" if r["cond_sb_top1"] is not None else "—",
                ]
                for r in top_t3.iter_rows(named=True)
            ],
        )
    )

    lines.append("### 2.2 锻体 ITT 吃鸡率（Top1）净增 Top 15（最适合“搏吃鸡”的锻体核心）")
    lines.append("")
    top_t1 = eligible.sort("eb_itt_lift_top1", descending=True).head(15)
    lines.append(
        _md_table(
            [
                "英雄",
                "评级",
                "锻体局数",
                "成型率",
                "ITT 吃鸡",
                "常规吃鸡",
                "EB 吃鸡净增",
                "Z(Top1)",
                "ITT 前3",
                "EB 前3净增",
                "成型后吃鸡上限*",
            ],
            [
                [
                    r["name_zh"],
                    r["anvil_tier"],
                    r["anvil_itt_games"],
                    f"{r['eb_sb_completion_rate']*100:.1f}%",
                    f"{r['eb_anvil_top1']*100:.1f}%",
                    f"{r['eb_std_top1']*100:.1f}%",
                    f"{r['eb_itt_lift_top1']*100:+.2f}%",
                    f"{r['z_itt_top1']:+.2f}",
                    f"{r['eb_anvil_top3']*100:.1f}%",
                    f"{r['eb_itt_lift_top3']*100:+.2f}%",
                    f"{r['cond_sb_top1']*100:.1f}%" if r["cond_sb_top1"] is not None else "—",
                ]
                for r in top_t1.iter_rows(named=True)
            ],
        )
    )

    lines.append("### 2.3 锻体巨亏避坑榜 Top 12（常规出装远强于锻体）")
    lines.append("")
    bot_t3 = eligible.sort("eb_itt_lift_top3", descending=False).head(12)
    lines.append(
        _md_table(
            ["英雄", "锻体局数(占比)", "成型率", "ITT 前3", "常规前3", "EB 前3净增", "ITT 吃鸡", "EB 吃鸡净增"],
            [
                [
                    r["name_zh"],
                    f"{r['anvil_itt_games']} ({r['anvil_pick_rate']*100:.1f}%)",
                    f"{r['eb_sb_completion_rate']*100:.1f}%",
                    f"{r['eb_anvil_top3']*100:.1f}%",
                    f"{r['eb_std_top3']*100:.1f}%",
                    f"{r['eb_itt_lift_top3']*100:+.2f}%",
                    f"{r['eb_anvil_top1']*100:.1f}%",
                    f"{r['eb_itt_lift_top1']*100:+.2f}%",
                ]
                for r in bot_t3.iter_rows(named=True)
            ],
        )
    )

    lines.append("## 3. 锚定 X ∈ {1, 2, 3} 锻体后，各原型定位优先级如何变化？")
    lines.append("")
    role_labels = [
        ("X0_standard", "基准：X=0 常规局（全队 0 锻）"),
        ("X1_escort", "X=1 局：非锻体护航位（2 名常规队友）"),
        ("X1_carrier", "X=1 局：唯一锻体位（1 名锻体核）"),
        ("X2_escort", "X=2 局：唯一常规兜底位（1 兜底保 2 锻）"),
        ("X3_all_anvil", "X=3 局：全员锻体（3 人全锻）"),
    ]
    for rkey, rtitle in role_labels:
        sub = regime_shifts_df.filter(pl.col("regime_role") == rkey).sort("top3_rate", descending=True)
        if sub.is_empty():
            continue
        lines.append(f"### {rtitle}")
        lines.append("")
        lines.append(
            _md_table(
                ["实证原型", "人次", "小队前3率", "相对该模式均值", "小队吃鸡率", "相对均值(Top1)", "均名次", "锻体成型率"],
                [
                    [
                        r["archetype_name"],
                        r["n"],
                        f"{r['top3_rate']*100:.2f}%",
                        f"{r['rel_top3_vs_regime']*100:+.2f}%",
                        f"{r['top1_rate']*100:.2f}%",
                        f"{r['rel_top1_vs_regime']*100:+.2f}%",
                        f"{r['avg_placement']:.3f}",
                        f"{r['carrier_sb_rate']*100:.1f}%" if rkey != "X0_standard" else "—",
                    ]
                    for r in sub.iter_rows(named=True)
                ],
            )
        )

    lines.append("## 4. 分模式锻体阵容模型 Match-Grouped 5-Fold CV 无泄漏检验")
    lines.append("")
    lines.append(
        _md_table(
            ["锻体模式", "小队数", "对局数", "OOF 名次 RMSE↓", "OOF 前3 AUC↑", "OOF 吃鸡 AUC↑"],
            [
                [
                    f"X = {r['anvil_slots']} 锻",
                    r["squads"],
                    r["matches"],
                    r["oof_place_rmse"],
                    r["oof_top3_auc"],
                    r["oof_top1_auc"],
                ]
                for r in cv_metrics_df.iter_rows(named=True)
            ],
        )
    )

    lines.extend(
        [
            "## 5. 合规与使用说明",
            "",
            "- `*` 表中「成型后吃鸡上限」为条件概率 `P(Top1 | 220012)`，天然包含存活筛选，仅用于对比后期天花板，**绝不可与常规出装胜率直接横比**。",
            "- 本报告及 `lol-arena advise-anvil` 属于离线科研/本地决策工具；若未来回流至 `z-foundry.com/lol-arena/` 公开站点，需结合 Riot 竞技场装备/强化展示政策审慎评估后再决定露出形式。",
            "",
        ]
    )
    return "\n".join(lines)


def run_anvil_study_pipeline(
    settings: Settings,
    *,
    patch: str = "16.23",
    queue_id: int = 1750,
    k: int = 8,
    min_anvil_games: int = 50,
    n_splits: int = 5,
    random_state: int = 42,
) -> AnvilStudyArtifacts:
    """Run full Stat Anvil study, persist `anvil_model.json`, Parquet tables & Markdown report."""
    ds = load_research_dataset(settings, patch=patch, queue_id=queue_id)
    if ds.participants.is_empty():
        raise ValueError(f"No Silver participants found for patch={patch}, queue_id={queue_id}.")

    static_mech = load_static_champion_mechanics(settings, ds.taxonomy, patch=patch)
    payload, champ_df, reg_sum_df, reg_shift_df, cv_df = train_anvil_payload(
        ds, static_mech, k=k, n_splits=n_splits, random_state=random_state
    )

    out_dir = settings.gold_dir_path / "research" / f"patch={patch}"
    out_dir.mkdir(parents=True, exist_ok=True)
    model_path = out_dir / "anvil_model.json"
    model_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    tables = {
        "champion_anvil_profiles": champ_df,
        "anvil_regime_summary": reg_sum_df,
        "anvil_regime_shifts": reg_shift_df,
        "anvil_cv_metrics": cv_df,
    }
    pfiles: dict[str, Path] = {}
    for name, df in tables.items():
        if not df.is_empty():
            p = out_dir / f"{name}.parquet"
            df.write_parquet(p)
            pfiles[name] = p

    md = render_anvil_markdown(
        patch=patch,
        queue_id=queue_id,
        champ_anvil_df=champ_df,
        regime_summary_df=reg_sum_df,
        regime_shifts_df=reg_shift_df,
        cv_metrics_df=cv_df,
        min_anvil_games=min_anvil_games,
    )
    report_path = out_dir / "anvil_report.md"
    report_path.write_text(md, encoding="utf-8")

    return AnvilStudyArtifacts(
        patch=patch,
        queue_id=queue_id,
        output_dir=out_dir,
        report_path=report_path,
        model_path=model_path,
        parquet_files=pfiles,
        champion_anvil_profiles=champ_df,
        regime_summary=reg_sum_df,
        regime_archetype_shifts=reg_shift_df,
        cv_metrics=cv_df,
    )
