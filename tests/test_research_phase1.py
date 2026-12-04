"""Unit tests for Phase 1 Arena taxonomy reclassification, polymorphism entropy, and M0-M2.5 benchmark."""

from __future__ import annotations

import json
from itertools import combinations

import numpy as np
import polars as pl
import pytest

from lol_analysis.research.benchmark import (
    compute_excess_synergy_pairs,
    run_squad_benchmark,
)
from lol_analysis.research.clustering import run_soft_clustering_study
from lol_analysis.research.features import (
    CORE_BEHAVIOR_FEATURES,
    ResearchDataset,
    compute_orthogonal_item_profiles,
    detect_premade_flags,
    enrich_behavioral_features,
    summarize_dataset_coverage,
)
from lol_analysis.research.report import render_phase1_markdown


def _make_synthetic_dataset(n_matches: int = 36, seed: int = 123) -> ResearchDataset:
    """Build a synthetic 3x6 Arena dataset across KR/EUW1/NA1 with distinct archetypes & 1 polymorphic champ."""
    rng = np.random.default_rng(seed)

    # 9 champions:
    # 1, 2: Tank Frontline (Melee)
    # 3, 4: Ranged AD Marksman
    # 5, 6: Ranged AP Burst Mage
    # 7, 8: Enchanter Support (Heal/Shield)
    # 9: Polymorphic Hybrid (50% Tank Frontline, 50% AP Burst!)
    taxonomy_rows = [
        (1, "奥恩", "Ornn", "TANK", "VANGUARD", "Melee", "MAGIC", 175.0),
        (2, "阿利斯塔", "Alistar", "TANK", "VANGUARD", "Melee", "MAGIC", 125.0),
        (3, "金克丝", "Jinx", "MARKSMAN", "MARKSMAN", "Ranged", "PHYSICAL", 525.0),
        (4, "凯特琳", "Caitlyn", "MARKSMAN", "MARKSMAN", "Ranged", "PHYSICAL", 650.0),
        (5, "辛德拉", "Syndra", "MAGE", "BURST", "Ranged", "MAGIC", 550.0),
        (6, "阿狸", "Ahri", "MAGE", "BURST", "Ranged", "MAGIC", 550.0),
        (7, "璐璐", "Lulu", "SUPPORT", "ENCHANTER", "Ranged", "MAGIC", 550.0),
        (8, "娜美", "Nami", "SUPPORT", "ENCHANTER", "Ranged", "MAGIC", 550.0),
        (9, "大虫子", "Chogath", "TANK", "SPECIALIST", "Melee", "MAGIC", 125.0),
    ]
    taxonomy = pl.DataFrame(
        [
            {
                "champion_id": cid,
                "name_zh": zh,
                "name_en": en,
                "legacy_class_primary": leg,
                "legacy_class_secondary": "",
                "new_class_primary": leg,
                "subclass_primary": sub,
                "subclass_secondary": "",
                "tag_primary_zh": zh,
                "tag_secondary_zh": "",
                "attack_type": atk,
                "damage_type": dmg,
                "adaptive_type": dmg,
                "attack_range": rng_val,
                "style": 50,
                "playstyle_damage": 2,
                "playstyle_durability": 2,
                "playstyle_cc": 2,
                "playstyle_mobility": 1,
                "playstyle_utility": 2,
            }
            for cid, zh, en, leg, sub, atk, dmg, rng_val in taxonomy_rows
        ]
    )

    def _sample_behavior(role: str) -> dict[str, float]:
        if role == "tank":
            return {
                "phys_dmg_ratio": float(np.clip(rng.normal(0.30, 0.05), 0.05, 0.9)),
                "magic_dmg_ratio": float(np.clip(rng.normal(0.65, 0.05), 0.05, 0.9)),
                "true_dmg_ratio": float(np.clip(rng.normal(0.05, 0.02), 0.0, 0.2)),
                "team_dmg_share": float(np.clip(rng.normal(0.20, 0.04), 0.05, 0.5)),
                "team_tank_share": float(np.clip(rng.normal(0.55, 0.05), 0.2, 0.85)),
                "team_cc_share": float(np.clip(rng.normal(0.58, 0.06), 0.2, 0.9)),
                "team_heal_shield_share": float(np.clip(rng.normal(0.10, 0.04), 0.0, 0.4)),
                "mitigated_ratio": float(np.clip(rng.normal(2.2, 0.3), 0.5, 5.0)),
                "self_heal_ratio": float(np.clip(rng.normal(0.35, 0.08), 0.05, 1.5)),
                "kill_to_takedown_ratio": float(np.clip(rng.normal(0.28, 0.07), 0.0, 0.8)),
                "ability_uses": int(np.clip(rng.normal(120, 20), 40, 260)),
            }
        if role == "adc":
            return {
                "phys_dmg_ratio": float(np.clip(rng.normal(0.86, 0.04), 0.6, 0.98)),
                "magic_dmg_ratio": float(np.clip(rng.normal(0.08, 0.03), 0.01, 0.25)),
                "true_dmg_ratio": float(np.clip(rng.normal(0.06, 0.02), 0.0, 0.2)),
                "team_dmg_share": float(np.clip(rng.normal(0.48, 0.05), 0.2, 0.75)),
                "team_tank_share": float(np.clip(rng.normal(0.20, 0.04), 0.05, 0.4)),
                "team_cc_share": float(np.clip(rng.normal(0.12, 0.04), 0.0, 0.3)),
                "team_heal_shield_share": float(np.clip(rng.normal(0.05, 0.02), 0.0, 0.2)),
                "mitigated_ratio": float(np.clip(rng.normal(0.45, 0.1), 0.1, 1.2)),
                "self_heal_ratio": float(np.clip(rng.normal(0.18, 0.05), 0.02, 0.6)),
                "kill_to_takedown_ratio": float(np.clip(rng.normal(0.62, 0.08), 0.2, 0.95)),
                "ability_uses": int(np.clip(rng.normal(95, 15), 30, 200)),
            }
        if role == "ap":
            return {
                "phys_dmg_ratio": float(np.clip(rng.normal(0.07, 0.03), 0.01, 0.2)),
                "magic_dmg_ratio": float(np.clip(rng.normal(0.88, 0.04), 0.65, 0.98)),
                "true_dmg_ratio": float(np.clip(rng.normal(0.05, 0.02), 0.0, 0.2)),
                "team_dmg_share": float(np.clip(rng.normal(0.46, 0.05), 0.2, 0.75)),
                "team_tank_share": float(np.clip(rng.normal(0.22, 0.04), 0.05, 0.45)),
                "team_cc_share": float(np.clip(rng.normal(0.32, 0.06), 0.05, 0.6)),
                "team_heal_shield_share": float(np.clip(rng.normal(0.04, 0.02), 0.0, 0.2)),
                "mitigated_ratio": float(np.clip(rng.normal(0.50, 0.12), 0.1, 1.4)),
                "self_heal_ratio": float(np.clip(rng.normal(0.12, 0.04), 0.01, 0.5)),
                "kill_to_takedown_ratio": float(np.clip(rng.normal(0.55, 0.08), 0.2, 0.9)),
                "ability_uses": int(np.clip(rng.normal(240, 30), 100, 420)),
            }
        # enchanter
        return {
            "phys_dmg_ratio": float(np.clip(rng.normal(0.12, 0.04), 0.02, 0.3)),
            "magic_dmg_ratio": float(np.clip(rng.normal(0.85, 0.04), 0.6, 0.97)),
            "true_dmg_ratio": float(np.clip(rng.normal(0.03, 0.01), 0.0, 0.1)),
            "team_dmg_share": float(np.clip(rng.normal(0.16, 0.04), 0.05, 0.35)),
            "team_tank_share": float(np.clip(rng.normal(0.23, 0.04), 0.05, 0.45)),
            "team_cc_share": float(np.clip(rng.normal(0.35, 0.06), 0.1, 0.65)),
            "team_heal_shield_share": float(np.clip(rng.normal(0.76, 0.06), 0.45, 0.95)),
            "mitigated_ratio": float(np.clip(rng.normal(0.65, 0.15), 0.2, 1.6)),
            "self_heal_ratio": float(np.clip(rng.normal(0.45, 0.10), 0.1, 1.5)),
            "kill_to_takedown_ratio": float(np.clip(rng.normal(0.15, 0.06), 0.0, 0.45)),
            "ability_uses": int(np.clip(rng.normal(210, 25), 90, 360)),
        }

    platforms = ["kr", "euw1", "na1"]
    part_rows: list[dict] = []
    sub_rows: list[dict] = []
    pair_rows: list[dict] = []

    for m_idx in range(n_matches):
        plat = platforms[m_idx % 3]
        mid = f"{plat.upper()}_{10000 + m_idx}"

        # Build 6 squads of 3 champions, planting a strong synergy between (3 Jinx, 7 Lulu)
        # and weak anti-synergy between (7 Lulu, 8 Nami)
        squad_defs: list[list[int]] = []
        for s_idx in range(6):
            if s_idx == 0:
                champs = [1, 3, 7]  # Balanced Tank + ADC + Enchanter (planted synergy!)
            elif s_idx == 1:
                champs = [7, 8, 2]  # Double enchanter + tank (planted anti-synergy!)
            else:
                champs = sorted(rng.choice([1, 2, 3, 4, 5, 6, 7, 8, 9], size=3, replace=False).tolist())
            squad_defs.append(champs)

        # Assign placements correlated with synergy (squad 0 tends top 1-2, squad 1 tends 5-6)
        scores = []
        for s_idx, champs in enumerate(squad_defs):
            base = float(rng.normal(0.0, 0.4))
            if 3 in champs and 7 in champs:
                base += 1.6
            if 7 in champs and 8 in champs:
                base -= 1.6
            if 1 in champs and 5 in champs:
                base += 0.5
            scores.append((base, s_idx))
        order = [s for _, s in sorted(scores, reverse=True)]
        place_by_s = {s: rank + 1 for rank, s in enumerate(order)}

        pid = 1
        for s_idx, champs in enumerate(squad_defs):
            st_id = s_idx + 1
            place = place_by_s[s_idx]
            is_top1 = place == 1
            is_top_half = place <= 3

            # Premade squad on squad 0 in first 10 matches
            if s_idx == 0 and m_idx < 10:
                puuids = ["PREMADE_A", "PREMADE_B", "PREMADE_C"]
            else:
                puuids = [f"SOLO_{m_idx}_{s_idx}_{j}" for j in range(3)]

            c_sorted = sorted(champs)
            sub_rows.append(
                {
                    "match_id": mid,
                    "platform": plat,
                    "patch": "16.23",
                    "queue_id": 1750,
                    "subteam_id": st_id,
                    "team_size": 3,
                    "placement": place,
                    "is_top1": is_top1,
                    "is_top_half": is_top_half,
                    "champion_id_1": c_sorted[0],
                    "champion_id_2": c_sorted[1],
                    "champion_id_3": c_sorted[2],
                }
            )
            for c1, c2 in combinations(c_sorted, 2):
                pair_rows.append(
                    {
                        "match_id": mid,
                        "platform": plat,
                        "patch": "16.23",
                        "queue_id": 1750,
                        "subteam_id": st_id,
                        "team_size": 3,
                        "placement": place,
                        "is_top1": is_top1,
                        "is_top_half": is_top_half,
                        "champion_id_1": c1,
                        "champion_id_2": c2,
                        "pair_key": f"{c1}-{c2}",
                    }
                )

            for idx_in_squad, cid in enumerate(champs):
                if cid in (1, 2):
                    role = "tank"
                    item_prof = "tank_frontline"
                elif cid in (3, 4):
                    role = "adc"
                    item_prof = "ad_crit_as"
                elif cid in (5, 6):
                    role = "ap"
                    item_prof = "ap_caster"
                elif cid in (7, 8):
                    role = "enchanter"
                    item_prof = "support_utility"
                else:
                    # Champion 9 splits cleanly 50% Tank / 50% AP burst
                    if (m_idx + idx_in_squad) % 2 == 0:
                        role = "tank"
                        item_prof = "tank_frontline"
                    else:
                        role = "ap"
                        item_prof = "ap_caster"

                b = _sample_behavior(role)
                is_anvil = (m_idx % 12 == 0) and (idx_in_squad == 2)
                bmode = "shardblade_confirmed" if is_anvil else "standard"
                part_rows.append(
                    {
                        "match_id": mid,
                        "participant_id": pid,
                        "platform": plat,
                        "patch": "16.23",
                        "queue_id": 1750,
                        "puuid": puuids[idx_in_squad],
                        "champion_id": cid,
                        "champion_name": f"Champ{cid}",
                        "subteam_id": st_id,
                        "team_size": 3,
                        "placement": place,
                        "is_top1": is_top1,
                        "is_top_half": is_top_half,
                        "time_played_sec": 780,
                        "build_mode": bmode,
                        "item_profile": bmode if is_anvil else item_prof,
                        "has_shardblade": is_anvil,
                        "has_role_bending_augment": (m_idx % 5 == 0 and idx_in_squad == 0),
                        **b,
                    }
                )
                pid += 1

    participants = pl.DataFrame(part_rows)
    participants = detect_premade_flags(participants, min_cooccurrences=2)
    participants = enrich_behavioral_features(participants, taxonomy, residualize_placement=False)

    return ResearchDataset(
        patch="16.23",
        queue_id=1750,
        participants=participants,
        subteams=pl.DataFrame(sub_rows),
        taxonomy=taxonomy,
        synergy_pairs=pl.DataFrame(pair_rows),
    )


def test_orthogonal_item_profiles_and_premade_flags() -> None:
    participants = pl.DataFrame(
        {
            "match_id": ["M1", "M1", "M2", "M2", "M2"],
            "participant_id": [1, 2, 1, 2, 3],
            "subteam_id": [1, 1, 1, 1, 1],
            "puuid": ["P1", "P2", "P1", "P2", "P3"],
            "build_mode": ["standard", "shardblade_confirmed", "standard", "anvil_attempt", "standard"],
        }
    )
    items_fact = pl.DataFrame(
        {
            "match_id": ["M1", "M1", "M2", "M2", "M2"],
            "participant_id": [1, 2, 1, 3, 3],
            "item_slot": [0, 0, 0, 0, 1],
            "item_id": [3089, 220012, 3075, 226617, 223107],
        }
    )
    dim_items = pl.DataFrame(
        {
            "item_id": [3089, 220012, 3075, 226617, 223107],
            "categories_json": [
                json.dumps(["SpellDamage", "MagicPenetration"]),
                json.dumps([]),
                json.dumps(["Health", "Armor"]),
                json.dumps(["Health", "SpellDamage", "ManaRegen"]),
                json.dumps(["Health", "ManaRegen"]),
            ],
        }
    )

    with_items = compute_orthogonal_item_profiles(participants, items_fact, dim_items)
    assert with_items["item_profile"].to_list() == [
        "ap_caster",
        "shardblade_confirmed",
        "tank_frontline",
        "anvil_attempt",
        "support_utility",
    ]

    with_premade = detect_premade_flags(with_items, min_cooccurrences=2)
    assert with_premade["is_likely_premade"].to_list() == [True, True, True, True, False]
    assert with_premade["max_teammate_cooccur"].to_list() == [2, 2, 2, 2, 1]


def test_enrich_behavioral_features_and_residualization() -> None:
    ds = _make_synthetic_dataset(n_matches=18)
    for col in CORE_BEHAVIOR_FEATURES:
        assert col in ds.participants.columns
        assert ds.participants[col].null_count() == 0

    # Test placement residualization removes mean gap across placement ranks
    res_df = enrich_behavioral_features(
        ds.participants.drop(
            [
                c
                for c in (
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
                if c in ds.participants.columns
            ]
        ),
        ds.taxonomy,
        residualize_placement=True,
    )
    by_rank = res_df.group_by("placement").agg(pl.col("team_dmg_share").mean().alias("m"))
    assert float(by_rank["m"].max() - by_rank["m"].min()) < 1e-9


    # Test small-denominator mate_hs_ratio_log fix: accidental 200 HP heal on non-enchanter
    # must stay near 0 (not spike to 1.0 like raw team_heal_shield_share did).
    hs_df = pl.DataFrame(
        {
            "match_id": ["M1", "M1", "M1"],
            "participant_id": [1, 2, 3],
            "subteam_id": [1, 1, 1],
            "champion_id": [1, 3, 7],
            "damage_taken": [45000, 25000, 20000],
            "heals_on_teammates": [200, 0, 28000],
            "shielded_on_teammates": [0, 0, 12000],
            "time_ccing_others": [45, 5, 30],
            "time_played_sec": [900, 900, 900],
            "phys_dmg_ratio": [0.3, 0.9, 0.1],
            "magic_dmg_ratio": [0.6, 0.1, 0.9],
            "true_dmg_ratio": [0.1, 0.0, 0.0],
            "team_dmg_share": [0.25, 0.55, 0.20],
            "team_tank_share": [0.50, 0.28, 0.22],
            "team_cc_share": [0.56, 0.06, 0.38],
            "team_heal_shield_share": [0.005, 0.0, 0.995],
            "mitigated_ratio": [2.0, 0.4, 0.6],
            "self_heal_ratio": [0.3, 0.2, 0.4],
            "kill_to_takedown_ratio": [0.3, 0.7, 0.1],
            "ability_uses": [120, 90, 200],
        }
    )
    hs_enriched = enrich_behavioral_features(hs_df, ds.taxonomy)
    vals = hs_enriched["mate_hs_ratio_log"].to_list()
    assert vals[0] < 0.05  # 200 / 95000 -> tiny!
    assert vals[2] > 1.5   # 40000 / 95000 -> strong enchanter signal!


@pytest.mark.parametrize("method", ["gmm", "nmf"])
def test_soft_clustering_entropy_subbuilds_and_sensitivity(method: str) -> None:
    ds = _make_synthetic_dataset(n_matches=36)
    cov = summarize_dataset_coverage(ds)
    assert cov["matches"] == 36
    assert cov["unique_champions"] == 9
    assert cov["likely_premade_rate"] > 0.0

    out = run_soft_clustering_study(
        ds.participants,
        method=method,
        k=4,
        min_champ_games=5,
        high_entropy_threshold=0.35,
        secondary_share_threshold=0.20,
    )
    assert out.k == 4
    assert out.participant_probs.shape == (ds.participants.height, 4)
    np.testing.assert_allclose(out.participant_probs.sum(axis=1), 1.0, atol=1e-5)

    # All entropies bounded in [0, 1]
    ents = out.champion_profiles["polymorphism_entropy"].to_numpy()
    assert np.all((ents >= 0.0) & (ents <= 1.0))

    # Champion 9 (50% Tank / 50% AP) should be detected as polymorphic with >= 2 sub-builds
    c9_row = out.champion_profiles.filter(pl.col("champion_id") == 9)
    assert c9_row.height == 1
    assert bool(c9_row["is_polymorphic"][0]) is True
    c9_subs = out.champion_subbuilds.filter(pl.col("champion_id") == 9)
    assert c9_subs.height >= 2

    # Cross-region consistency should be high (> 0.90) on synthetic stationary roles
    valid_cos = out.champion_profiles["cross_region_cosine"].drop_nulls().to_numpy()
    assert len(valid_cos) >= 5
    assert float(np.mean(valid_cos)) > 0.90

    # Sensitivity audit has all 3 clean-control cosine columns
    for col in ("no_role_bending_cosine", "standard_items_only_cosine", "non_premade_only_cosine"):
        assert col in out.sensitivity_audit.columns


def test_leak_free_benchmark_excess_synergy_and_markdown_report() -> None:
    ds = _make_synthetic_dataset(n_matches=36)
    clustering = run_soft_clustering_study(ds.participants, method="gmm", k=4, min_champ_games=5)
    nmf_comp = run_soft_clustering_study(ds.participants, method="nmf", k=4, min_champ_games=5)

    bm = run_squad_benchmark(ds, k=4, method="gmm", n_splits=4)
    assert bm.n_matches == 36
    assert bm.n_squads == 36 * 6
    assert bm.n_splits == 4

    all_rows = bm.metrics.filter(pl.col("slice") == "all")
    assert set(all_rows["model"].to_list()) == {
        "M0_additive_champ",
        "M1_legacy_6class",
        "M2_modern_13subclass",
        "M2.5_soft_archetypes_oof",
    }
    # Both non_premade_only and likely_premade_only slices should exist
    assert "non_premade_only" in bm.metrics["slice"].to_list()
    assert "likely_premade_only" in bm.metrics["slice"].to_list()

    # Check excess synergy recovers planted synergy (3+7 positive) vs anti-synergy (7+8 negative)
    syn = compute_excess_synergy_pairs(ds, champion_profiles=clustering.champion_profiles, min_pair_games=5)
    assert not syn.is_empty()
    pos_pair = syn.filter(pl.col("pair_key") == "3-7")
    neg_pair = syn.filter(pl.col("pair_key") == "7-8")
    assert pos_pair.height == 1 and float(pos_pair["eb_delta_win"][0]) > 0.0
    assert neg_pair.height == 1 and float(neg_pair["eb_delta_win"][0]) < 0.0

    md = render_phase1_markdown(
        patch="16.23",
        queue_id=1750,
        coverage=summarize_dataset_coverage(ds),
        clustering=clustering,
        nmf_comparison=nmf_comp,
        benchmark=bm,
        excess_synergy=syn,
        residualize_placement=False,
    )
    assert "## 0. 样本覆盖与数据健康诊断" in md
    assert "## 5. 严格无泄漏 3 人阵容预测对照基准" in md
    assert "## 6. 3 人小队内双人超额协同" in md
