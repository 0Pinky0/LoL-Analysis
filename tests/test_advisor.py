"""Unit tests for Phase 2B Part 1: 3-man interactive Arena Squad Advisor."""

from __future__ import annotations

import json

import polars as pl
import pytest

from lol_analysis.research.advisor import ArenaSquadAdvisor, train_advisor_payload
from lol_analysis.research.mechanics import build_static_champion_mechanics
from tests.test_research_phase1 import _make_synthetic_dataset


def _build_synthetic_advisor() -> ArenaSquadAdvisor:
    ds = _make_synthetic_dataset(n_matches=36)
    # Add title_zh & champion_key columns matching real dim_champion_taxonomy
    titles = {
        1: ("Ornn", "奥恩"),
        2: ("Alistar", "阿利斯塔"),
        3: ("Jinx", "爆爆"),
        4: ("Caitlyn", "凯特琳"),
        5: ("Syndra", "辛德拉"),
        6: ("Ahri", "阿狸"),
        7: ("Lulu", "璐璐"),
        8: ("Nami", "娜美"),
        9: ("Chogath", "科加斯"),
    }
    ds.taxonomy = ds.taxonomy.with_columns(
        [
            pl.col("champion_id").replace_strict({k: v[0] for k, v in titles.items()}).alias("champion_key"),
            pl.col("champion_id").replace_strict({k: v[1] for k, v in titles.items()}).alias("title_zh"),
        ]
    )
    static_mech = build_static_champion_mechanics(ds.taxonomy)
    payload = train_advisor_payload(ds, static_mech, k=4, n_splits=4, min_pair_evidence_games=3)
    # Verify JSON round-trip cleanly
    dumped = json.dumps(payload, ensure_ascii=False)
    reloaded = json.loads(dumped)
    return ArenaSquadAdvisor(reloaded)


def test_advisor_champion_resolution_aliases() -> None:
    adv = _build_synthetic_advisor()
    assert adv.resolve_champion(3) == 3
    assert adv.resolve_champion("3") == 3
    assert adv.resolve_champion("金克丝") == 3
    assert adv.resolve_champion("爆爆") == 3
    assert adv.resolve_champion("Jinx") == 3
    assert adv.resolve_champion("chogath") == 9
    assert adv.resolve_champion("科加斯") == 9
    with pytest.raises(ValueError):
        adv.resolve_champion("不存在的英雄XYZ")


def test_advisor_evaluate_recommend_and_swap() -> None:
    adv = _build_synthetic_advisor()

    # 3-pick full evaluation: balanced Tank(1) + ADC(3) + Enchanter(7) vs double-enchanter(7, 8, 2)
    ev_good = adv.evaluate_squad([1, 3, 7])
    ev_bad = adv.evaluate_squad([2, 7, 8])
    assert ev_good.grade in ("S", "A", "B", "C", "D")
    assert len(ev_good.axis_contributions_win) >= 7
    assert ev_good.predicted_win_rate > ev_bad.predicted_win_rate

    # 2-pick recommendation: given [1 Ornn, 3 Jinx], recommend 3rd
    rec = adv.recommend_third([1, 3], exclude=[9], sort_by="total", top_n=5, bottom_n=2)
    assert len(rec.recommendations) == 5
    assert all(r.champion_id not in (1, 3, 9) for r in rec.recommendations)
    assert len(rec.core_diagnosis) >= 1
    assert len(rec.avoid_candidates) == 2

    # Synergy sort mode works and excludes banned
    rec_syn = adv.recommend_third([1, 3], sort_by="synergy", top_n=4)
    assert rec_syn.recommendations[0].excess_synergy_win >= rec_syn.recommendations[-1].excess_synergy_win

    # 1-pick recommendation returns partners + blueprints
    sp = adv.recommend_from_one(3, top_n=5, n_blueprints=3)
    assert sp.picked_id == 3
    assert len(sp.best_partners) == 5
    assert len(sp.blueprints) >= 1
    assert all(3 in bp.champion_ids and len(bp.champion_ids) == 3 for bp in sp.blueprints)

    # Swap suggestions on weak double-enchanter comp should find positive upgrade
    swaps = adv.suggest_swaps([2, 7, 8], top_n=3)
    assert len(swaps) >= 1
    assert swaps[0].delta_win_rate > 0.0
