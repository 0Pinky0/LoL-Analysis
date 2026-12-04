"""Unit tests for Phase 2A fine-grained champion mechanics, archetype interactions, and M3/M4 benchmarks."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import polars as pl

from lol_analysis.research.clustering import run_soft_clustering_study
from lol_analysis.research.features import summarize_dataset_coverage
from lol_analysis.research.mechanics import (
    SQUAD_MECHANIC_FEATURE_NAMES,
    aggregate_champion_telemetry_lookup,
    build_champion_mechanic_atlas,
    build_squad_mechanic_features,
    build_static_champion_mechanics,
    build_static_mechanic_lookup,
    parse_participant_challenge_telemetry,
)
from lol_analysis.research.phase2a import (
    _archetype_pairwise_interactions,
    run_phase2a_benchmark,
)
from lol_analysis.research.report import render_phase2a_markdown
from tests.test_research_phase1 import _make_synthetic_dataset


def test_static_mechanics_extraction_and_fallback(tmp_path: Path) -> None:
    taxonomy = pl.DataFrame(
        [
            {
                "champion_id": 10,
                "name_zh": "正义天使",
                "name_en": "Kayle",
                "subclass_primary": "SPECIALIST",
                "attack_type": "Melee",
                "damage_type": "MIXED",
                "attack_range": 175.0,
                "style": 40,
                "playstyle_damage": 3,
                "playstyle_durability": 1,
                "playstyle_cc": 1,
                "playstyle_mobility": 1,
                "playstyle_utility": 3,
            },
            {
                "champion_id": 12,
                "name_zh": "牛头酋长",
                "name_en": "Alistar",
                "subclass_primary": "VANGUARD",
                "attack_type": "Melee",
                "damage_type": "MAGIC",
                "attack_range": 125.0,
                "style": 80,
                "playstyle_damage": 1,
                "playstyle_durability": 3,
                "playstyle_cc": 3,
                "playstyle_mobility": 1,
                "playstyle_utility": 2,
            },
            {
                "champion_id": 904,
                "name_zh": "不落魔锋",
                "name_en": "Zaahen",
                "subclass_primary": "DIVER",
                "attack_type": "Melee",
                "damage_type": "PHYSICAL",
                "attack_range": 175.0,
                "style": 50,
                "playstyle_damage": 3,
                "playstyle_durability": 2,
                "playstyle_cc": 2,
                "playstyle_mobility": 2,
                "playstyle_utility": 1,
            },
        ]
    )

    meraki_mock = {
        "Kayle": {
            "id": 10,
            "stats": {
                "health": {"flat": 670, "perLevel": 92},
                "armor": {"flat": 26, "perLevel": 4.2},
                "magicResistance": {"flat": 22, "perLevel": 1.3},
            },
            "abilities": {
                "W": [
                    {
                        "affects": "Self, Allies",
                        "damageType": None,
                        "spellEffects": None,
                        "targetRange": "900",
                        "effects": [{"description": "Kayle and the target allied champion are healed and gain bonus movement speed."}],
                    }
                ],
                "E": [
                    {
                        "affects": "Enemies",
                        "damageType": "MAGIC_DAMAGE",
                        "spellEffects": "spellaoe",
                        "targetRange": "525",
                        "effects": [{"description": "Deals bonus magic damage based on target's missing health and 8% of maximum health."}],
                    }
                ],
                "R": [
                    {
                        "affects": "Allies, Self",
                        "damageType": "MAGIC_DAMAGE",
                        "spellEffects": "spellaoe",
                        "targetRange": "900",
                        "effects": [{"description": "Grants target allied champion invulnerability for 2.5 seconds."}],
                    }
                ],
            },
        },
        "Alistar": {
            "id": 12,
            "stats": {
                "health": {"flat": 685, "perLevel": 120},
                "armor": {"flat": 47, "perLevel": 4.7},
                "magicResistance": {"flat": 32, "perLevel": 2.05},
            },
            "abilities": {
                "Q": [
                    {
                        "affects": "Enemies",
                        "damageType": "MAGIC_DAMAGE",
                        "spellEffects": "spellaoe",
                        "notes": "Cannot target untargetable enemies or trigger during resurrection.",
                        "effects": [{"description": "Knocks up nearby enemies and stuns them."}],
                    }
                ],
                "W": [
                    {
                        "affects": "Enemies",
                        "damageType": "MAGIC_DAMAGE",
                        "spellEffects": "spell",
                        "targetRange": "650",
                        "effects": [{"description": "Alistar dashes to the target enemy and knocks them back."}],
                    }
                ],
            },
        },
    }
    dd_mock = {
        "data": {
            "Zaahen": {
                "key": "904",
                "stats": {
                    "hp": 640,
                    "hpperlevel": 114,
                    "armor": 36,
                    "armorperlevel": 5.0,
                    "spellblock": 32,
                    "spellblockperlevel": 2.05,
                },
            }
        }
    }

    m_path = tmp_path / "meraki.json"
    d_path = tmp_path / "ddragon.json"
    m_path.write_text(json.dumps(meraki_mock), encoding="utf-8")
    d_path.write_text(json.dumps(dd_mock), encoding="utf-8")

    df = build_static_champion_mechanics(taxonomy, meraki_json_path=m_path, ddragon_en_json_path=d_path)
    assert df.height == 3
    assert df["has_meraki_kit"].to_list() == [True, True, False]

    kayle = df.filter(pl.col("champion_id") == 10).row(0, named=True)
    assert kayle["kit_ally_heal_shield"] == 1.0
    assert kayle["kit_ally_buff_save"] == 1.0
    assert kayle["kit_invuln_untargetable"] == 1.0
    assert kayle["kit_percent_hp_or_true"] == 1.0
    assert kayle["kit_execute_reset"] == 1.0
    assert kayle["kit_aoe_spell_count"] == 2.0

    alistar = df.filter(pl.col("champion_id") == 12).row(0, named=True)
    assert alistar["kit_knockup_displace"] == 1.0
    assert alistar["kit_hard_cc_spells"] == 2.0
    assert alistar["kit_mobility_spells"] == 1.0
    assert alistar["kit_invuln_untargetable"] == 0.0
    assert alistar["kit_base_ehp_lvl18_norm"] > kayle["kit_base_ehp_lvl18_norm"]


def test_squad_mechanics_and_archetype_interactions_invariants() -> None:
    ds = _make_synthetic_dataset(n_matches=12)
    static_mech = build_static_champion_mechanics(ds.taxonomy)
    parts_tel = parse_participant_challenge_telemetry(
        ds.participants.with_columns(
            pl.lit(
                json.dumps(
                    {
                        "enemyChampionImmobilizations": 12,
                        "immobilizeAndKillWithAlly": 5,
                        "knockEnemyIntoTeamAndKill": 2,
                        "skillshotsHit": 30,
                        "dodgeSkillShotsSmallWindow": 10,
                        "survivedThreeImmobilizesInFight": 3,
                        "tookLargeDamageSurvived": 2,
                        "saveAllyFromDeath": 1,
                        "soloKills": 2,
                    }
                )
            ).alias("challenges_json")
        )
    )

    s_lkp, s_fb = build_static_mechanic_lookup(static_mech)
    t_lkp, t_fb = aggregate_champion_telemetry_lookup(parts_tel, prior_weight=5.0)

    # Permutation invariance of 3-man squad mechanic vector
    mat = build_squad_mechanic_features([[1, 3, 7], [7, 1, 3]], s_lkp, s_fb, t_lkp, t_fb)
    assert mat.shape == (2, len(SQUAD_MECHANIC_FEATURE_NAMES))
    np.testing.assert_allclose(mat[0], mat[1], atol=1e-12)

    # Archetype pairwise interactions must sum to C(3, 2) == 3.0 and be permutation-invariant
    rng = np.random.default_rng(7)
    raw_vecs = rng.dirichlet(np.ones(4), size=4)
    arch_lkp = {cid: (raw_vecs[i], 0.5) for i, cid in enumerate([1, 3, 7, 9])}
    i_mat = _archetype_pairwise_interactions([[1, 3, 7], [7, 3, 1]], arch_lkp, np.full(4, 0.25))
    assert i_mat.shape == (2, 10)  # 4*(4+1)//2 = 10
    np.testing.assert_allclose(i_mat.sum(axis=1), [3.0, 3.0], atol=1e-12)
    np.testing.assert_allclose(i_mat[0], i_mat[1], atol=1e-12)


def test_phase2a_benchmark_and_report_end_to_end() -> None:
    ds = _make_synthetic_dataset(n_matches=36)
    static_mech = build_static_champion_mechanics(ds.taxonomy)
    clustering = run_soft_clustering_study(ds.participants, method="gmm", k=4, min_champ_games=5)
    parts_tel = parse_participant_challenge_telemetry(ds.participants)
    atlas = build_champion_mechanic_atlas(
        static_mech, parts_tel, champion_profiles=clustering.champion_profiles
    )
    assert atlas.height == 9
    assert "tel_immob_per_min" in atlas.columns
    assert "top1_archetype" in atlas.columns

    bm = run_phase2a_benchmark(
        ds,
        static_mech,
        clustering,
        method="gmm",
        n_splits=4,
        min_triplet_squads=5,
    )
    assert bm.n_matches == 36
    assert bm.n_squads == 36 * 6

    all_models = set(bm.metrics.filter(pl.col("slice") == "all")["model"].to_list())
    assert all_models == {
        "M0_additive_champ",
        "M2.5_arch_linear",
        "M3a_arch_interactions",
        "M3b_mechanics_linear",
        "M3c_combined_linear",
        "M4a_gbdt_nonlinear",
        "M4b_combined_plus_pair_synergy",
    }
    assert bm.mechanic_diagnostics.height == len(SQUAD_MECHANIC_FEATURE_NAMES)
    assert not bm.archetype_interactions.is_empty()
    assert not bm.archetype_triplets.is_empty()

    md = render_phase2a_markdown(
        patch="16.23",
        queue_id=1750,
        coverage=summarize_dataset_coverage(ds),
        champion_mechanics=atlas,
        benchmark=bm,
    )
    assert "## 1. 严格无泄漏 7 模型消融对照基准" in md
    assert "## 2. 3×6 斗魂 4×4 原型两两超额协同矩阵" in md
    assert "## 3. 细粒度 3 人阵容机制要素诊断" in md
    assert "## 4. 3 人宏观原型阵容谱系榜" in md
