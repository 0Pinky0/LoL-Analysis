"""Tests for the Riot-compliant Arena Web Demo (FastAPI endpoints, subpath, policy guards)."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl
from fastapi.testclient import TestClient

from lol_analysis.config import Settings
from lol_analysis.etl.arena_etl import ArenaETL
from lol_analysis.research.advisor import train_advisor_payload
from lol_analysis.research.clustering import run_soft_clustering_study
from lol_analysis.research.mechanics import build_static_champion_mechanics
from lol_analysis.research.phase2a import (
    compute_archetype_interaction_matrix,
    compute_archetype_triplets,
)
from lol_analysis.storage.raw_store import RawShardWriter
from lol_analysis.storage.state_db import StateDB
from lol_analysis.web.app import create_app
from lol_analysis.web.service import build_cdragon_asset_url
from tests.test_etl_and_analytics import _seed_minimal_dims
from tests.test_research_phase1 import _make_synthetic_dataset
from tests.test_storage_and_crawler import FakeRiotClient, _make_fake_arena_match

FORBIDDEN_CODEX_KEYS = {
    "win_rate",
    "winrate",
    "top1_rate",
    "top2_rate",
    "top4_rate",
    "avg_placement",
    "placement",
    "picks",
    "pick_rate",
}

FORBIDDEN_RESEARCH_KEYS = {
    "anvil_total_rate",
    "shardblade_rate",
    "role_bending_rate",
    "dominant_item_profile",
    "augment_win_rate",
    "item_win_rate",
    "anvil_rate",
    "anvil_win_rate",
}


def _collect_keys_recursive(obj: Any) -> set[str]:
    keys: set[str] = set()
    if isinstance(obj, dict):
        for k, v in obj.items():
            keys.add(str(k))
            keys.update(_collect_keys_recursive(v))
    elif isinstance(obj, list):
        for item in obj:
            keys.update(_collect_keys_recursive(item))
    return keys


def _prepare_demo_settings(tmp_path: Path) -> Settings:
    settings = Settings(project_root=tmp_path)
    settings.ensure_data_dirs()
    _seed_minimal_dims(settings, patch="16.23")

    db = StateDB(settings.state_db_path)
    writer = RawShardWriter(settings.raw_dir_path, db)
    m1 = _make_fake_arena_match("KR_30001", [f"P_{i}" for i in range(16)], patch="16.23.1")
    writer.append_batch("kr", "16.23", [m1])
    db.close()

    ArenaETL(settings).build_silver()
    return settings


def test_cdragon_asset_url_conversion() -> None:
    assert build_cdragon_asset_url(
        "/lol-game-data/assets/ASSETS/Items/Icons2D/220000_StatAnvil.png"
    ) == (
        "https://raw.communitydragon.org/latest/plugins/rcp-be-lol-game-data/"
        "global/default/assets/items/icons2d/220000_statanvil.png"
    )
    assert build_cdragon_asset_url("assets/ux/cherry/augments/icons/warmuproutine_small.png") == (
        "https://raw.communitydragon.org/latest/game/assets/ux/cherry/augments/icons/warmuproutine_small.png"
    )


def test_web_app_pages_riot_txt_and_compliance(tmp_path: Path) -> None:
    settings = _prepare_demo_settings(tmp_path)
    app = create_app(settings=settings)

    with TestClient(app) as client:
        # 1. Index HTML uses relative asset paths (subpath-safe) and Riot Legal Jibber Jabber
        resp_index = client.get("/")
        assert resp_index.status_code == 200
        assert "./assets/styles.css" in resp_index.text
        assert "./assets/app.js" in resp_index.text
        assert "isn't endorsed by Riot Games" in resp_index.text

        # 2. Subpath redirect
        resp_redir = client.get("/lol-arena", follow_redirects=False)
        assert resp_redir.status_code == 301
        assert resp_redir.headers["location"] == "/lol-arena/"

        # 3. riot.txt returns 404 before configured, then 200 once created
        assert client.get("/riot.txt").status_code == 404
        (tmp_path / "riot.txt").write_text("verify-token-12345\n", encoding="utf-8")
        resp_riot = client.get("/riot.txt")
        assert resp_riot.status_code == 200
        assert resp_riot.text == "verify-token-12345"

        # 4. Health & overview
        health = client.get("/api/health").json()
        assert health["status"] == "ok"
        assert health["matches_indexed"] == 1
        assert health["riot_txt_configured"] is True

        ov = client.get("/api/overview").json()
        assert ov["totals"]["total_matches"] == 1
        assert len(ov["sample_players"]) >= 1

        # 5. Champions & Duos
        champs = client.get("/api/champions?patch=16.23").json()
        assert len(champs["items"]) == 16
        duos = client.get("/api/duos?patch=16.23").json()
        assert len(duos["items"]) == 8

        # 6. STRICT RIOT POLICY GUARD: Codex must NEVER expose augment or item winrates/placements
        augs = client.get("/api/codex/augments?patch=16.23").json()
        assert len(augs["items"]) == 2
        for entry in augs["items"]:
            assert not (set(entry.keys()) & FORBIDDEN_CODEX_KEYS)

        items = client.get("/api/codex/items?patch=16.23&category=prismatic").json()
        assert len(items["items"]) == 1
        for entry in items["items"]:
            assert not (set(entry.keys()) & FORBIDDEN_CODEX_KEYS)

        # 7. Local player review + 16-player match detail modal
        player = client.get(
            "/api/players/search",
            params={"riot_id": "Player1#KR1", "platform": "kr", "mode": "local"},
        ).json()
        assert player["source"] == "local_cache"
        assert player["summary"]["games"] == 1
        assert len(player["matches"][0]["player"]["augments"]) == 2

        detail = client.get("/api/matches/KR_30001").json()
        assert len(detail["subteams"]) == 8
        assert len(detail["bans"]) == 2


def test_web_app_live_player_search_with_mock_riot_client(tmp_path: Path) -> None:
    settings = _prepare_demo_settings(tmp_path)

    class _CtxFakeClient(FakeRiotClient):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

    app = create_app(settings=settings, riot_client_factory=_CtxFakeClient)
    with TestClient(app) as client:
        resp = client.get(
            "/api/players/search",
            params={"riot_id": "ArenaPro#KR1", "platform": "kr", "mode": "auto"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["source"] == "riot_live"
        assert body["summary"]["games"] == 1
        assert body["matches"][0]["match_id"] == "KR_10001"

        # Clicking the live-fetched match opens its full 16-player scoreboard from cache
        detail = client.get("/api/matches/KR_10001")
        assert detail.status_code == 200
        assert len(detail.json()["subteams"]) == 8


def test_web_app_3x6_comps_and_two_teammates(tmp_path: Path) -> None:
    settings = Settings(project_root=tmp_path)
    settings.ensure_data_dirs()
    _seed_minimal_dims(settings, patch="16.23")

    db = StateDB(settings.state_db_path)
    writer = RawShardWriter(settings.raw_dir_path, db)
    m3x6 = _make_fake_arena_match(
        "KR_88001",
        [f"P3_{i}" for i in range(18)],
        patch="16.23.1",
        team_size=3,
        queue_id=1750,
    )
    writer.append_batch("kr", "16.23", [m3x6])
    db.close()
    ArenaETL(settings).build_silver()

    app = create_app(settings=settings)
    with TestClient(app) as client:
        champs = client.get("/api/champions?patch=16.23&queue_id=1750").json()
        assert champs["team_size"] == 3
        assert champs["top_half_cutoff"] == 3
        assert len(champs["items"]) == 18

        comps = client.get("/api/comps?patch=16.23&queue_id=1750").json()
        assert len(comps["items"]) == 6
        assert len(comps["items"][0]["members"]) == 3

        duos = client.get("/api/duos?patch=16.23&queue_id=1750").json()
        assert len(duos["items"]) == 18

        rev = client.get(
            "/api/players/search",
            params={"riot_id": "Player1#KR1", "platform": "kr", "mode": "local"},
        ).json()
        assert len(rev["matches"][0]["player"]["teammates"]) == 2
        assert rev["matches"][0]["team_size"] == 3

        detail = client.get("/api/matches/KR_88001").json()
        assert detail["participant_count"] == 18
        assert len(detail["subteams"]) == 6
        assert len(detail["subteams"][0]["members"]) == 3


def test_web_app_advisor_and_taxonomy_compliance(tmp_path: Path) -> None:
    settings = _prepare_demo_settings(tmp_path)
    ds = _make_synthetic_dataset(n_matches=30)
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
            pl.col("champion_id")
            .replace_strict({k: v[0] for k, v in titles.items()})
            .alias("champion_key"),
            pl.col("champion_id")
            .replace_strict({k: v[1] for k, v in titles.items()})
            .alias("title_zh"),
        ]
    )
    static_mech = build_static_champion_mechanics(ds.taxonomy)
    clustering = run_soft_clustering_study(ds.participants, k=4, min_champ_games=2)
    payload = train_advisor_payload(ds, static_mech, k=4, n_splits=4, min_pair_evidence_games=3)

    n_sub = ds.subteams.height
    oof_p = np.full(n_sub, 3.5, dtype=np.float64)
    oof_w = np.full(n_sub, 0.5, dtype=np.float64)
    inter_df = compute_archetype_interaction_matrix(ds.subteams, clustering, oof_p, oof_w)
    trip_df = compute_archetype_triplets(
        ds.subteams, clustering, ds.taxonomy, oof_p, oof_w, min_squads=1
    )

    research_dir = settings.gold_dir_path / "research" / "patch=16.23"
    research_dir.mkdir(parents=True, exist_ok=True)
    (research_dir / "advisor_model.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )
    clustering.archetype_summary.write_parquet(research_dir / "archetype_summary.parquet")
    clustering.champion_profiles.write_parquet(research_dir / "champion_profiles.parquet")
    clustering.champion_subbuilds.write_parquet(research_dir / "champion_subbuilds.parquet")
    static_mech.write_parquet(research_dir / "champion_mechanics.parquet")
    inter_df.write_parquet(research_dir / "archetype_interactions.parquet")
    trip_df.write_parquet(research_dir / "archetype_triplets.parquet")

    app = create_app(settings=settings)
    with TestClient(app) as client:
        # 1. Advisor catalog
        cat = client.get("/api/advisor/champions?patch=16.23")
        assert cat.status_code == 200
        cat_body = cat.json()
        assert cat_body["available"] is True
        assert len(cat_body["champions"]) == 9
        assert len(cat_body["archetypes"]) == 4
        assert not (_collect_keys_recursive(cat_body) & FORBIDDEN_RESEARCH_KEYS)

        # 2. 1-pick advisor mode
        r1 = client.get("/api/advisor/recommend", params={"picks": "3", "bans": "9"})
        assert r1.status_code == 200
        b1 = r1.json()
        assert b1["mode"] == "single"
        assert b1["anchor"]["champion_id"] == 3
        assert len(b1["best_partners"]) >= 1
        assert all(p["champion_id"] != 9 for p in b1["best_partners"])
        assert len(b1["blueprints"]) >= 1
        assert not (_collect_keys_recursive(b1) & FORBIDDEN_RESEARCH_KEYS)

        # 3. 2-pick advisor mode (default total & synergy sort + bans)
        r2 = client.get(
            "/api/advisor/recommend",
            params={"picks": "1,3", "bans": "9", "sort": "synergy", "top": 5},
        )
        assert r2.status_code == 200
        b2 = r2.json()
        assert b2["mode"] == "two_pick"
        assert b2["sort_by"] == "synergy"
        assert len(b2["recommendations"]) == 5
        assert all(c["champion_id"] not in (1, 3, 9) for c in b2["recommendations"])
        assert len(b2["avoid_candidates"]) >= 1
        assert not (_collect_keys_recursive(b2) & FORBIDDEN_RESEARCH_KEYS)

        # 4. 3-pick squad evaluation + swap upgrades
        r3 = client.get("/api/advisor/recommend", params={"picks": "2,7,8"})
        assert r3.status_code == 200
        b3 = r3.json()
        assert b3["mode"] == "three_pick"
        assert b3["evaluation"]["grade"] in ("S", "A", "B", "C", "D")
        assert len(b3["evaluation"]["axes"]) >= 7
        assert len(b3["swaps"]) >= 1
        assert not (_collect_keys_recursive(b3) & FORBIDDEN_RESEARCH_KEYS)

        # 5. Error handling for duplicate / too many / unknown picks
        assert client.get("/api/advisor/recommend", params={"picks": "1,1"}).status_code == 400
        assert client.get("/api/advisor/recommend", params={"picks": "1,2,3,4"}).status_code == 400
        assert client.get("/api/advisor/recommend", params={"picks": "NoSuchHero"}).status_code == 400

        # 6. Taxonomy Atlas + filters + STRICT compliance check (no anvil/item/augment stats!)
        tax = client.get("/api/taxonomy?patch=16.23")
        assert tax.status_code == 200
        tb = tax.json()
        assert tb["available"] is True
        assert len(tb["archetypes"]) == 4
        assert len(tb["champions"]) == 9
        assert len(tb["top_archetype_pairs"]) >= 1
        assert len(tb["top_triplets"]) >= 1
        assert not (_collect_keys_recursive(tb) & FORBIDDEN_RESEARCH_KEYS)

        # Search & sort filters
        tax_search = client.get("/api/taxonomy", params={"patch": "16.23", "search": "Jinx", "sort": "win_rate"})
        assert tax_search.status_code == 200
        assert len(tax_search.json()["champions"]) == 1
        assert tax_search.json()["champions"][0]["champion_id"] == 3


def test_advisor_runtime_import_is_numpy_only() -> None:
    """Verify production FastAPI import of ArenaSquadAdvisor stays lean (no sklearn/scipy/polars)."""
    code = (
        "import sys; "
        "from lol_analysis.research.advisor import ArenaSquadAdvisor; "
        "bad = [m for m in ('sklearn', 'scipy', 'polars') if m in sys.modules]; "
        "assert not bad, f'Heavy modules imported at runtime: {bad}'"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr or proc.stdout


def test_web_app_champion_detail_and_local_anvil_guard(tmp_path: Path) -> None:
    from lol_analysis.research.anvil import train_anvil_payload

    settings = _prepare_demo_settings(tmp_path)
    ds = _make_synthetic_dataset(n_matches=30)
    # Mark some participants as anvil runs so train_anvil_payload has valid ITT data
    ds.participants = ds.participants.with_columns(
        pl.when((pl.col("champion_id") % 3 == 0) & (pl.col("placement") <= 3))
        .then(pl.lit("shardblade_confirmed"))
        .when(pl.col("champion_id") % 4 == 0)
        .then(pl.lit("anvil_attempt"))
        .otherwise(pl.lit("standard"))
        .alias("build_mode")
    )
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
            pl.col("champion_id")
            .replace_strict({k: v[0] for k, v in titles.items()})
            .alias("champion_key"),
            pl.col("champion_id")
            .replace_strict({k: v[1] for k, v in titles.items()})
            .alias("title_zh"),
        ]
    )
    static_mech = build_static_champion_mechanics(ds.taxonomy)
    clustering = run_soft_clustering_study(ds.participants, k=4, min_champ_games=2)
    adv_payload = train_advisor_payload(ds, static_mech, k=4, n_splits=4, min_pair_evidence_games=2)
    anv_payload, _, reg_sum_df, reg_shift_df, cv_df = train_anvil_payload(
        ds, static_mech, k=4, n_splits=4
    )

    research_dir = settings.gold_dir_path / "research" / "patch=16.23"
    research_dir.mkdir(parents=True, exist_ok=True)
    (research_dir / "advisor_model.json").write_text(
        json.dumps(adv_payload, ensure_ascii=False), encoding="utf-8"
    )
    (research_dir / "anvil_model.json").write_text(
        json.dumps(anv_payload, ensure_ascii=False), encoding="utf-8"
    )
    clustering.archetype_summary.write_parquet(research_dir / "archetype_summary.parquet")
    clustering.champion_profiles.write_parquet(research_dir / "champion_profiles.parquet")
    clustering.champion_subbuilds.write_parquet(research_dir / "champion_subbuilds.parquet")
    static_mech.write_parquet(research_dir / "champion_mechanics.parquet")
    reg_sum_df.write_parquet(research_dir / "anvil_regime_summary.parquet")
    reg_shift_df.write_parquet(research_dir / "anvil_regime_shifts.parquet")
    cv_df.write_parquet(research_dir / "anvil_cv_metrics.parquet")

    # 1. Public/default mode (enable_local_anvil=False): Anvil APIs MUST be 403 Forbidden!
    app_public = create_app(settings=settings)
    with TestClient(app_public) as client:
        assert client.get("/api/overview").json()["local_anvil_enabled"] is False
        assert client.get("/api/anvil/overview").status_code == 403
        assert client.get("/api/anvil/recommend", params={"picks": "1,3", "anvil_slots": 1}).status_code == 403

        # Dedicated champion detail works in public mode with ZERO anvil keys
        det = client.get("/api/champions/3")
        assert det.status_code == 200
        det_body = det.json()
        assert det_body["champion"]["champion_id"] == 3
        assert "local_anvil_profile" not in det_body
        assert len(det_body["archetype_profile"]["distribution"]) == 4
        assert not (_collect_keys_recursive(det_body) & FORBIDDEN_RESEARCH_KEYS)
        assert client.get("/api/champions/999999").status_code == 404

    # 2. Local private mode (enable_local_anvil=True): Anvil Lab & Detail Anvil card unlock!
    settings_local = settings.model_copy(deep=True)
    settings_local.web.enable_local_anvil = True
    app_local = create_app(settings=settings_local)
    with TestClient(app_local) as client:
        assert client.get("/api/overview").json()["local_anvil_enabled"] is True

        ov_anv = client.get("/api/anvil/overview")
        assert ov_anv.status_code == 200
        ov_body = ov_anv.json()
        assert ov_body["available"] is True
        assert len(ov_body["champions"]) == 9
        assert len(ov_body["regime_summary"]) >= 2

        rec2 = client.get("/api/anvil/recommend", params={"picks": "1,3", "anvil_slots": 1, "top": 5})
        assert rec2.status_code == 200
        b2 = rec2.json()
        assert b2["mode"] == "two_pick"
        assert len(b2["recommendations"]) == 5

        rec3 = client.get("/api/anvil/recommend", params={"picks": "1,3,7", "anvil_slots": 1})
        assert rec3.status_code == 200
        b3 = rec3.json()
        assert b3["mode"] == "three_pick"
        assert len(b3["assignments"]) == 3

        det_local = client.get("/api/champions/3").json()
        assert "local_anvil_profile" in det_local


def test_web_app_multilingual_lang_endpoints(tmp_path: Path) -> None:
    """Verify lang=en|zh|ko across overview, advisor, taxonomy, champion detail, review, and anvil."""
    from lol_analysis.research.anvil import train_anvil_payload

    settings = _prepare_demo_settings(tmp_path)
    ds = _make_synthetic_dataset(n_matches=30)
    ds.participants = ds.participants.with_columns(
        pl.when((pl.col("champion_id") % 3 == 0) & (pl.col("placement") <= 3))
        .then(pl.lit("shardblade_confirmed"))
        .when(pl.col("champion_id") % 4 == 0)
        .then(pl.lit("anvil_attempt"))
        .otherwise(pl.lit("standard"))
        .alias("build_mode")
    )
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
            pl.col("champion_id")
            .replace_strict({k: v[0] for k, v in titles.items()})
            .alias("champion_key"),
            pl.col("champion_id")
            .replace_strict({k: v[1] for k, v in titles.items()})
            .alias("title_zh"),
        ]
    )
    static_mech = build_static_champion_mechanics(ds.taxonomy)
    clustering = run_soft_clustering_study(ds.participants, k=4, min_champ_games=2)
    adv_payload = train_advisor_payload(ds, static_mech, k=4, n_splits=4, min_pair_evidence_games=2)
    anv_payload, _, reg_sum_df, reg_shift_df, cv_df = train_anvil_payload(
        ds, static_mech, k=4, n_splits=4
    )
    n_sub = ds.subteams.height
    oof_p = np.full(n_sub, 3.5, dtype=np.float64)
    oof_w = np.full(n_sub, 0.5, dtype=np.float64)
    inter_df = compute_archetype_interaction_matrix(ds.subteams, clustering, oof_p, oof_w)
    trip_df = compute_archetype_triplets(
        ds.subteams, clustering, ds.taxonomy, oof_p, oof_w, min_squads=1
    )

    research_dir = settings.gold_dir_path / "research" / "patch=16.23"
    research_dir.mkdir(parents=True, exist_ok=True)
    (research_dir / "advisor_model.json").write_text(
        json.dumps(adv_payload, ensure_ascii=False), encoding="utf-8"
    )
    (research_dir / "anvil_model.json").write_text(
        json.dumps(anv_payload, ensure_ascii=False), encoding="utf-8"
    )
    clustering.archetype_summary.write_parquet(research_dir / "archetype_summary.parquet")
    clustering.champion_profiles.write_parquet(research_dir / "champion_profiles.parquet")
    clustering.champion_subbuilds.write_parquet(research_dir / "champion_subbuilds.parquet")
    static_mech.write_parquet(research_dir / "champion_mechanics.parquet")
    inter_df.write_parquet(research_dir / "archetype_interactions.parquet")
    trip_df.write_parquet(research_dir / "archetype_triplets.parquet")
    reg_sum_df.write_parquet(research_dir / "anvil_regime_summary.parquet")
    reg_shift_df.write_parquet(research_dir / "anvil_regime_shifts.parquet")
    cv_df.write_parquet(research_dir / "anvil_cv_metrics.parquet")

    settings_local = settings.model_copy(deep=True)
    settings_local.web.enable_local_anvil = True
    app = create_app(settings=settings_local)

    cjk_re = re.compile(r"[\u4e00-\u9fff]")
    hangul_re = re.compile(r"[\uac00-\ud7a3]")

    with TestClient(app) as client:
        # Invalid lang rejected
        assert client.get("/api/overview?lang=fr").status_code == 422

        # 1. Overview queue labels across en / zh / ko
        ov_en = client.get("/api/overview?lang=en").json()
        ov_zh = client.get("/api/overview?lang=zh").json()
        ov_ko = client.get("/api/overview?lang=ko").json()
        assert len(ov_en["available_queues"]) >= 1
        q_en = ov_en["available_queues"][0]
        q_zh = ov_zh["available_queues"][0]
        q_ko = ov_ko["available_queues"][0]
        assert not cjk_re.search(q_en["label"]) and not hangul_re.search(q_en["label"])
        assert cjk_re.search(q_zh["label"])
        assert hangul_re.search(q_ko["label"]) and not cjk_re.search(q_ko["label"])
        assert q_en["label_en"] == q_en["label"]
        assert q_en["label_zh"] == q_zh["label"]
        assert q_en["label_ko"] == q_ko["label"]

        # 2. Player review validation errors, notices & match detail bans/queue_label
        bad_en = client.get("/api/players/search", params={"riot_id": "NoTag", "lang": "en"})
        bad_ko = client.get("/api/players/search", params={"riot_id": "NoTag", "lang": "ko"})
        assert bad_en.status_code == 400 and not cjk_re.search(bad_en.json()["detail"])
        assert bad_ko.status_code == 400 and hangul_re.search(bad_ko.json()["detail"])
        miss_en = client.get(
            "/api/players/search",
            params={"riot_id": "Ghost#KR1", "platform": "kr", "mode": "local", "lang": "en"},
        ).json()
        miss_ko = client.get(
            "/api/players/search",
            params={"riot_id": "Ghost#KR1", "platform": "kr", "mode": "local", "lang": "ko"},
        ).json()
        assert miss_en["notice"] and not cjk_re.search(miss_en["notice"])
        assert miss_ko["notice"] and hangul_re.search(miss_ko["notice"]) and not cjk_re.search(miss_ko["notice"])

        md_en = client.get("/api/matches/KR_30001?lang=en").json()
        assert not cjk_re.search(md_en["queue_label"])
        assert all("name_en" in b and "name_ko" in b for b in md_en["bans"])

        # 3. Advisor recommend (1-pick, 2-pick, 3-pick) across en / zh / ko
        for lang_code in ("en", "zh", "ko"):
            r1 = client.get("/api/advisor/recommend", params={"picks": "3", "lang": lang_code}).json()
            r2 = client.get(
                "/api/advisor/recommend", params={"picks": "1,3", "top": 5, "lang": lang_code}
            ).json()
            r3 = client.get(
                "/api/advisor/recommend", params={"picks": "2,7,8", "lang": lang_code}
            ).json()

            dyn_texts = (
                [reason for bp in r1["blueprints"] for reason in bp["summary_reasons"]]
                + r2["core_diagnosis"]
                + [x for c in r2["recommendations"] for x in c["reasons"] + c["warnings"]]
                + [p["pair"] for c in r2["recommendations"] for p in c["pair_evidence"]]
                + r3["evaluation"]["strengths"]
                + r3["evaluation"]["warnings"]
                + [ax["axis"] for ax in r3["evaluation"]["axes"]]
                + [ax["axis_label"] for ax in r3["evaluation"]["axes"]]
                + [p["pair"] for p in r3["evaluation"]["pair_evidence"]]
                + [x for sw in r3["swaps"] for x in sw["reasons"]]
            )
            assert dyn_texts
            if lang_code == "en":
                for txt in dyn_texts:
                    assert not cjk_re.search(txt), f"CJK leak in advisor EN: {txt}"
                    assert not hangul_re.search(txt), f"Hangul leak in advisor EN: {txt}"
            elif lang_code == "ko":
                assert any(hangul_re.search(txt) for txt in dyn_texts)
                for txt in dyn_texts:
                    assert not cjk_re.search(txt), f"CJK leak in advisor KO: {txt}"
            else:
                assert any(cjk_re.search(txt) for txt in dyn_texts)

        # 4. Taxonomy atlas across en / zh / ko
        tax_en = client.get("/api/taxonomy?patch=16.23&lang=en").json()
        tax_zh = client.get("/api/taxonomy?patch=16.23&lang=zh").json()
        tax_ko = client.get("/api/taxonomy?patch=16.23&lang=ko").json()

        en_tax_texts = (
            [a["top_features"] for a in tax_en["archetypes"]]
            + [a["representative_champions"] for a in tax_en["archetypes"]]
            + [a["archetype_label"] for a in tax_en["archetypes"]]
            + [tr["example_comps"] for tr in tax_en["top_triplets"]]
            + [b for c in tax_en["champions"] for b in c["mechanic_badges"]]
        )
        assert en_tax_texts
        for txt in en_tax_texts:
            assert not cjk_re.search(txt), f"CJK leak in taxonomy EN: {txt}"
            assert not hangul_re.search(txt), f"Hangul leak in taxonomy EN: {txt}"

        ko_tax_texts = (
            [a["top_features"] for a in tax_ko["archetypes"]]
            + [a["archetype_label"] for a in tax_ko["archetypes"]]
            + [b for c in tax_ko["champions"] for b in c["mechanic_badges"]]
        )
        assert any(hangul_re.search(txt) for txt in ko_tax_texts)
        for txt in ko_tax_texts:
            assert not cjk_re.search(txt), f"CJK leak in taxonomy KO: {txt}"

        assert any(cjk_re.search(a["top_features"]) for a in tax_zh["archetypes"])

        # 5. Champion detail across en / ko
        det_en = client.get("/api/champions/3?lang=en").json()
        assert not cjk_re.search(det_en["champion"]["partype"])
        for bp in det_en["synergy"]["blueprints"]:
            for r in bp["summary_reasons"]:
                assert not cjk_re.search(r)

        # 6. Stat Anvil recommend (2-pick & 3-pick) across en / zh / ko
        for lang_code in ("en", "zh", "ko"):
            a2 = client.get(
                "/api/anvil/recommend",
                params={"picks": "1,3", "anvil_slots": 1, "top": 5, "lang": lang_code},
            ).json()
            a3 = client.get(
                "/api/anvil/recommend",
                params={"picks": "1,3,7", "anvil_slots": 1, "lang": lang_code},
            ).json()
            anv_texts = (
                a2["shift_insights"]
                + [r for c in a2["recommendations"] for r in c["reasons"]]
                + [n for asg in a3["assignments"] for n in asg["notes"]]
            )
            assert anv_texts
            if lang_code == "en":
                for txt in anv_texts:
                    assert not cjk_re.search(txt), f"CJK leak in anvil EN: {txt}"
                    assert not hangul_re.search(txt), f"Hangul leak in anvil EN: {txt}"
            elif lang_code == "ko":
                assert any(hangul_re.search(txt) for txt in anv_texts)
                for txt in anv_texts:
                    assert not cjk_re.search(txt), f"CJK leak in anvil KO: {txt}"
            else:
                assert any(cjk_re.search(txt) for txt in anv_texts)
