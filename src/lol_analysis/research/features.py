"""Single-match scale-invariant behavioral feature builder, orthogonal item profiler & premade detector.

Design principles:
1. Core clustering features (`CORE_BEHAVIOR_FEATURES`) are strictly scale- and survival-duration-
   invariant ratios (damage split, 3-man squad relative shares, log-mitigation, log-self-heal,
   kill/takedown ratio, log-abilities/min, static attack range & ranged indicator).
   This works identically for standard builds AND Stat Anvil ("锻体流") players!
2. Item builds are kept ORTHOGONAL as `item_profile` (`ap_caster`, `ad_crit_as`, `ad_bruiser`,
   `tank_frontline`, `support_utility`, `hybrid`) plus `build_mode` (`standard`,
   `shardblade_confirmed`, `anvil_attempt`).
3. Premade 3-stacks / recurring duos are detected from cross-match PUUID teammate co-occurrence
   so sensitivity checks can separate solo vs. premade squads.
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass
from itertools import combinations
from typing import Any

import duckdb
import numpy as np
import polars as pl

from lol_analysis.config import Settings

CORE_BEHAVIOR_FEATURES: list[str] = [
    "phys_dmg_ratio",
    "magic_dmg_ratio",
    "true_dmg_ratio",
    "team_dmg_share",
    "team_tank_share",
    "cc_per_min_log",
    "mate_hs_ratio_log",
    "mitigated_ratio_log",
    "self_heal_ratio_log",
    "kill_to_takedown_ratio",
    "abilities_per_min_log",
    "attack_range_norm",
]

FEATURE_LABELS_ZH: dict[str, str] = {
    "phys_dmg_ratio": "物理伤害占比",
    "magic_dmg_ratio": "魔法伤害占比",
    "true_dmg_ratio": "真实伤害占比",
    "team_dmg_share": "队内输出占比",
    "team_tank_share": "队内承伤占比",
    "cc_per_min_log": "分均控制时长",
    "mate_hs_ratio_log": "队友奶盾承伤比",
    "mitigated_ratio_log": "减伤抗性效率",
    "self_heal_ratio_log": "自我续航效率",
    "kill_to_takedown_ratio": "击杀收割倾向",
    "abilities_per_min_log": "技能施放频次",
    "attack_range_norm": "基础攻击射程",
}

_ITEM_CAT_MAP: dict[str, str] = {
    "SpellDamage": "ap",
    "MagicPenetration": "ap",
    "Mana": "ap",
    "Damage": "ad",
    "ArmorPenetration": "ad",
    "LifeSteal": "ad",
    "CriticalStrike": "crit_as",
    "AttackSpeed": "crit_as",
    "OnHit": "crit_as",
    "Health": "hp",
    "Armor": "tank",
    "SpellBlock": "tank",
    "MagicResist": "tank",
    "HealthRegen": "tank",
    "ManaRegen": "support",
    "Aura": "support",
}


@dataclass
class ResearchDataset:
    patch: str
    queue_id: int
    participants: pl.DataFrame
    subteams: pl.DataFrame
    taxonomy: pl.DataFrame
    synergy_pairs: pl.DataFrame


def _classify_item_categories(cat_counts: dict[str, int], build_mode: str) -> str:
    if build_mode in ("shardblade_confirmed", "anvil_attempt"):
        return build_mode
    total = sum(cat_counts.values())
    if total == 0:
        return "unknown"
    ap = cat_counts.get("ap", 0)
    ad = cat_counts.get("ad", 0)
    crit_as = cat_counts.get("crit_as", 0)
    tank = cat_counts.get("tank", 0)
    hp = cat_counts.get("hp", 0)
    sup = cat_counts.get("support", 0)

    # Enchanter/support items in Arena almost uniquely carry ManaRegen/Aura alongside Health/AP;
    # separating raw `hp` from resistances (`tank`) prevents Moonstone/Redemption/Rylai builds
    # from being mislabeled as `tank_frontline`.
    if sup >= 2 and sup >= tank:
        return "support_utility"

    scores = {
        "ap_caster": ap + 0.2 * hp,
        "ad_crit_as": crit_as + 0.4 * ad,
        "ad_bruiser": ad + 0.35 * hp + 0.25 * tank,
        "tank_frontline": tank * 1.25 + hp * 0.55,
        "support_utility": sup * 2.1 + (0.25 * ap if sup > 0 else 0.0),
    }
    best_label, best_val = max(scores.items(), key=lambda kv: kv[1])
    if best_val <= 0:
        return "hybrid"
    # If AP and AD/Crit are both strong, mark hybrid
    if ap >= 3 and (ad + crit_as) >= 3:
        return "hybrid"
    return best_label


def compute_orthogonal_item_profiles(
    participants_df: pl.DataFrame,
    items_fact_df: pl.DataFrame,
    dim_items_df: pl.DataFrame,
) -> pl.DataFrame:
    """Attach orthogonal `item_profile` per (match_id, participant_id) without touching core clustering."""
    if items_fact_df.is_empty() or dim_items_df.is_empty():
        return participants_df.with_columns(pl.col("build_mode").alias("item_profile"))

    cat_by_item: dict[int, list[str]] = {}
    for row in dim_items_df.select(["item_id", "categories_json"]).iter_rows():
        iid, raw_json = int(row[0]), row[1]
        buckets: list[str] = []
        if isinstance(raw_json, str) and raw_json:
            try:
                for cat in json.loads(raw_json):
                    mapped = _ITEM_CAT_MAP.get(str(cat))
                    if mapped:
                        buckets.append(mapped)
            except Exception:
                pass
        cat_by_item[iid] = buckets

    counts_by_key: dict[tuple[str, int], dict[str, int]] = {}
    for mid, pid, slot, iid in items_fact_df.select(
        ["match_id", "participant_id", "item_slot", "item_id"]
    ).iter_rows():
        if int(slot) >= 6:
            continue
        key = (str(mid), int(pid))
        bucket_counts = counts_by_key.setdefault(key, {})
        for b in cat_by_item.get(int(iid), []):
            bucket_counts[b] = bucket_counts.get(b, 0) + 1

    profiles: list[str] = []
    for mid, pid, bmode in participants_df.select(
        ["match_id", "participant_id", "build_mode"]
    ).iter_rows():
        counts = counts_by_key.get((str(mid), int(pid)), {})
        profiles.append(_classify_item_categories(counts, str(bmode)))

    return participants_df.with_columns(pl.Series("item_profile", profiles))


def detect_premade_flags(
    participants_df: pl.DataFrame,
    min_cooccurrences: int = 2,
) -> pl.DataFrame:
    """Detect likely premade teammates via cross-match same-subteam PUUID co-occurrence."""
    pair_matches: dict[tuple[str, str], set[str]] = {}
    grouped = participants_df.select(["match_id", "subteam_id", "puuid"]).iter_rows()

    by_squad: dict[tuple[str, int], list[str]] = {}
    for mid, st_id, puuid in grouped:
        if not puuid or puuid == "BOT":
            continue
        by_squad.setdefault((str(mid), int(st_id)), []).append(str(puuid))

    for (mid, _st_id), puuids in by_squad.items():
        uniq = sorted(set(puuids))
        for a, b in combinations(uniq, 2):
            pair_matches.setdefault((a, b), set()).add(mid)

    pair_counts = {pair: len(mids) for pair, mids in pair_matches.items()}

    max_co_list: list[int] = []
    is_premade_list: list[bool] = []
    for mid, st_id, puuid in participants_df.select(["match_id", "subteam_id", "puuid"]).iter_rows():
        squad_members = by_squad.get((str(mid), int(st_id)), [])
        best = 1
        for other in squad_members:
            if other == puuid:
                continue
            pair = (puuid, other) if puuid < other else (other, puuid)
            cnt = pair_counts.get(pair, 1)
            if cnt > best:
                best = cnt
        max_co_list.append(best)
        is_premade_list.append(best >= min_cooccurrences)

    return participants_df.with_columns(
        [
            pl.Series("max_teammate_cooccur", max_co_list, dtype=pl.Int16),
            pl.Series("is_likely_premade", is_premade_list, dtype=pl.Boolean),
        ]
    )


def enrich_behavioral_features(
    participants_df: pl.DataFrame,
    taxonomy_df: pl.DataFrame,
    *,
    residualize_placement: bool = False,
) -> pl.DataFrame:
    """Join champion taxonomy and compute the 13 scale-invariant clustering features."""
    tax_cols = [
        c
        for c in (
            "champion_id",
            "name_zh",
            "name_en",
            "legacy_class_primary",
            "legacy_class_secondary",
            "new_class_primary",
            "subclass_primary",
            "subclass_secondary",
            "tag_primary_zh",
            "tag_secondary_zh",
            "attack_type",
            "damage_type",
            "adaptive_type",
            "attack_range",
            "style",
            "playstyle_damage",
            "playstyle_durability",
            "playstyle_cc",
            "playstyle_mobility",
            "playstyle_utility",
        )
        if c in taxonomy_df.columns
    ]
    joined = participants_df.join(taxonomy_df.select(tax_cols), on="champion_id", how="left")

    # Compute squad-level total damage taken for scale-invariant teammate heal/shield ratio,
    # avoiding the small-denominator 250/250=1.0 artifact in non-enchanter squads.
    has_raw_hs = (
        "heals_on_teammates" in joined.columns
        and "shielded_on_teammates" in joined.columns
        and "damage_taken" in joined.columns
    )
    if has_raw_hs:
        mate_hs_expr = (
            (
                (
                    pl.col("heals_on_teammates").fill_null(0).cast(pl.Float64)
                    + pl.col("shielded_on_teammates").fill_null(0).cast(pl.Float64)
                )
                / (
                    pl.col("damage_taken")
                    .fill_null(0)
                    .cast(pl.Float64)
                    .sum()
                    .over(["match_id", "subteam_id"])
                    + 5000.0
                )
            )
            .clip(0.0, 2.0)
            .mul(10.0)
            .log1p()
            .alias("mate_hs_ratio_log")
        )
    else:
        mate_hs_expr = (
            pl.col("team_heal_shield_share")
            .fill_null(0.0)
            .cast(pl.Float64)
            .clip(0.0, 1.0)
            .mul(3.0)
            .log1p()
            .alias("mate_hs_ratio_log")
        )

    if "time_ccing_others" in joined.columns:
        cc_expr = (
            (
                pl.col("time_ccing_others").fill_null(0).cast(pl.Float64)
                * 60.0
                / pl.col("time_played_sec").cast(pl.Float64).clip(60.0, 3600.0)
            )
            .clip(0.0, 30.0)
            .log1p()
            .alias("cc_per_min_log")
        )
    else:
        cc_expr = (
            pl.col("team_cc_share")
            .fill_null(0.0)
            .cast(pl.Float64)
            .clip(0.0, 1.0)
            .mul(5.0)
            .log1p()
            .alias("cc_per_min_log")
        )

    enriched = joined.with_columns(
        [
            cc_expr,
            mate_hs_expr,
            pl.col("mitigated_ratio").clip(0.0, 10.0).log1p().alias("mitigated_ratio_log"),
            pl.col("self_heal_ratio").clip(0.0, 5.0).log1p().alias("self_heal_ratio_log"),
            (
                (pl.col("ability_uses").cast(pl.Float64) * 60.0)
                / pl.col("time_played_sec").cast(pl.Float64).clip(60.0, 3600.0)
            )
            .clip(0.0, 120.0)
            .log1p()
            .alias("abilities_per_min_log"),
            pl.col("attack_range")
            .fill_null(175.0)
            .cast(pl.Float64)
            .clip(125.0, 650.0)
            .alias("attack_range_norm"),
        ]
    )

    if residualize_placement and "placement" in enriched.columns and enriched.height > 20:
        # Optionally center placement-sensitive behavioral shares within each placement rank
        dynamic_cols = [
            "team_dmg_share",
            "team_tank_share",
            "cc_per_min_log",
            "mate_hs_ratio_log",
            "mitigated_ratio_log",
            "self_heal_ratio_log",
            "kill_to_takedown_ratio",
            "abilities_per_min_log",
        ]
        overall_means = {c: float(enriched[c].mean() or 0.0) for c in dynamic_cols}
        enriched = enriched.with_columns(
            [
                (
                    pl.col(c)
                    - pl.col(c).mean().over("placement")
                    + pl.lit(overall_means[c])
                ).alias(c)
                for c in dynamic_cols
            ]
        )

    return enriched


def load_research_dataset(
    settings: Settings,
    *,
    patch: str = "16.23",
    queue_id: int = 1750,
    residualize_placement: bool = False,
) -> ResearchDataset:
    """Load filtered, feature-enriched Silver Parquet tables for Phase 1–2 research."""
    con = duckdb.connect(":memory:")

    def _read_parquet(table_name: str, where_sql: str, params: list[Any]) -> pl.DataFrame:
        tdir = settings.silver_dir_path / table_name
        if not tdir.exists() or not any(tdir.rglob("*.parquet")):
            return pl.DataFrame()
        glob_expr = (tdir / "**" / "*.parquet").as_posix()
        rel = con.sql(
            f"SELECT * FROM read_parquet('{glob_expr}', hive_partitioning = true, union_by_name = true) WHERE {where_sql}",
            params=params,
        )
        arrow_tbl = rel.to_arrow_table() if hasattr(rel, "to_arrow_table") else rel.arrow()
        return pl.from_arrow(arrow_tbl)

    matches = _read_parquet(
        "fact_arena_matches",
        "patch = ? AND queue_id = ? AND is_valid_match = TRUE",
        [patch, queue_id],
    )
    valid_mids = set(matches["match_id"].to_list()) if not matches.is_empty() else set()

    participants = _read_parquet(
        "fact_arena_participants",
        "patch = ? AND queue_id = ? AND placement > 0",
        [patch, queue_id],
    )
    if valid_mids and not participants.is_empty():
        participants = participants.filter(pl.col("match_id").is_in(list(valid_mids)))

    subteams = _read_parquet(
        "fact_arena_subteams",
        "patch = ? AND queue_id = ? AND placement > 0",
        [patch, queue_id],
    )
    if valid_mids and not subteams.is_empty():
        subteams = subteams.filter(pl.col("match_id").is_in(list(valid_mids)))

    synergy_pairs = _read_parquet(
        "fact_arena_synergy_pairs",
        "patch = ? AND queue_id = ? AND placement > 0",
        [patch, queue_id],
    )
    if valid_mids and not synergy_pairs.is_empty():
        synergy_pairs = synergy_pairs.filter(pl.col("match_id").is_in(list(valid_mids)))

    items_fact = _read_parquet(
        "fact_arena_participant_items",
        "patch = ? AND queue_id = ? AND item_slot < 6",
        [patch, queue_id],
    )
    dim_items = _read_parquet("dim_items", "patch = ?", [patch])
    taxonomy = _read_parquet("dim_champion_taxonomy", "patch = ?", [patch])
    con.close()

    if not participants.is_empty():
        participants = compute_orthogonal_item_profiles(participants, items_fact, dim_items)
        participants = detect_premade_flags(participants)
        if not taxonomy.is_empty():
            participants = enrich_behavioral_features(
                participants, taxonomy, residualize_placement=residualize_placement
            )

    return ResearchDataset(
        patch=patch,
        queue_id=queue_id,
        participants=participants,
        subteams=subteams,
        taxonomy=taxonomy,
        synergy_pairs=synergy_pairs,
    )


def summarize_dataset_coverage(ds: ResearchDataset) -> dict[str, Any]:
    """Quick diagnostics on sample balance across regions, build modes, and champions."""
    p = ds.participants
    if p.is_empty():
        return {"matches": 0, "participants": 0}
    region_counts = dict(Counter(p["platform"].to_list()))
    mode_counts = dict(Counter(p["build_mode"].to_list())) if "build_mode" in p.columns else {}
    return {
        "patch": ds.patch,
        "queue_id": ds.queue_id,
        "matches": int(p["match_id"].n_unique()),
        "subteams": int(ds.subteams.height),
        "participants": int(p.height),
        "unique_champions": int(p["champion_id"].n_unique()),
        "participants_by_region": region_counts,
        "build_modes": mode_counts,
        "role_bending_rate": round(float(p["has_role_bending_augment"].mean() or 0.0), 4)
        if "has_role_bending_augment" in p.columns
        else 0.0,
        "likely_premade_rate": round(float(p["is_likely_premade"].mean() or 0.0), 4)
        if "is_likely_premade" in p.columns
        else 0.0,
    }


def extract_feature_matrix(participants_df: pl.DataFrame) -> np.ndarray:
    """Return dense float64 matrix (N x len(CORE_BEHAVIOR_FEATURES)) with NaNs zero-filled."""
    cols = [
        participants_df[c].fill_null(0.0).fill_nan(0.0).cast(pl.Float64).to_numpy()
        for c in CORE_BEHAVIOR_FEATURES
    ]
    return np.column_stack(cols)
