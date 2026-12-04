"""Tests for the Riot-compliant Arena Web Demo (FastAPI endpoints, subpath, policy guards)."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from lol_analysis.config import Settings
from lol_analysis.etl.arena_etl import ArenaETL
from lol_analysis.storage.raw_store import RawShardWriter
from lol_analysis.storage.state_db import StateDB
from lol_analysis.web.app import create_app
from lol_analysis.web.service import build_cdragon_asset_url
from tests.test_etl_and_analytics import _seed_minimal_dims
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
