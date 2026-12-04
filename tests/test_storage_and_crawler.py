"""Unit tests for SQLite StateDB, multi-frame Zstd RawShardWriter, and ArenaCrawler BFS."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from lol_analysis.collectors.arena_crawler import ArenaCrawler
from lol_analysis.config import Settings
from lol_analysis.storage.raw_store import RawShardWriter, iter_raw_shard
from lol_analysis.storage.state_db import StateDB


def _make_fake_arena_match(
    match_id: str,
    puuids: list[str],
    patch: str = "16.23.634.1234",
    *,
    team_size: int = 2,
    queue_id: int | None = None,
) -> dict[str, Any]:
    subteam_count = max(1, len(puuids) // team_size)
    cutoff = max(1, subteam_count // 2)
    qid = queue_id if queue_id is not None else (1750 if team_size == 3 else 1700)
    participants = []
    for idx, puuid in enumerate(puuids, start=1):
        subteam = ((idx - 1) // team_size) + 1
        participants.append(
            {
                "participantId": idx,
                "puuid": puuid,
                "riotIdGameName": f"Player{idx}",
                "riotIdTagline": "KR1",
                "championId": 100 + idx,
                "championName": f"Champ{idx}",
                "teamId": 100 if subteam <= cutoff else 200,
                "playerSubteamId": subteam,
                "subteamPlacement": subteam,
                "placement": subteam,
                "win": subteam <= cutoff,
                "kills": idx,
                "deaths": 2,
                "assists": 3,
                "totalDamageDealtToChampions": 20000 + idx * 1000,
                "totalDamageTaken": 18000,
                "totalHealsOnTeammates": 1500,
                "totalDamageShieldedOnTeammates": 1200,
                "goldEarned": 14000,
                "timePlayed": 1200,
                "item0": 447101,
                "item1": 223153,
                "item2": 3006,
                "item3": 0,
                "item4": 0,
                "item5": 0,
                "item6": 3348,
                "playerAugment1": 93,
                "playerAugment2": 1205,
                "playerAugment3": 93 if team_size == 3 else 0,
                "playerAugment4": 1205 if team_size == 3 else 0,
                "playerAugment5": 0,
                "playerAugment6": 0,
                "summoner1Id": 2201,
                "summoner2Id": 2202,
            }
        )
    return {
        "metadata": {
            "dataVersion": "2",
            "matchId": match_id,
            "participants": puuids,
        },
        "info": {
            "gameCreation": 1764800000000,
            "gameDuration": 1250,
            "gameMode": "CHERRY",
            "gameVersion": patch,
            "mapId": 30,
            "platformId": "KR",
            "queueId": qid,
            "endOfGameResult": "GameComplete",
            "participants": participants,
            "teams": [
                {"teamId": 100, "win": True, "bans": [{"championId": 157, "pickTurn": 1}]},
                {"teamId": 200, "win": False, "bans": [{"championId": 238, "pickTurn": 2}]},
            ],
        },
    }


class FakeRiotClient:
    def __init__(self) -> None:
        self.p_seed = "PUUID_SEED_001"
        self.p_m1 = [self.p_seed] + [f"PUUID_M1_{i:02d}" for i in range(2, 17)]
        self.p_m2 = [self.p_m1[1]] + [f"PUUID_M2_{i:02d}" for i in range(2, 17)]
        self.matches = {
            "KR_10001": _make_fake_arena_match("KR_10001", self.p_m1),
            "KR_10002": _make_fake_arena_match("KR_10002", self.p_m2),
        }

    def get_account_by_riot_id(self, regional: str, game_name: str, tag_line: str) -> dict[str, Any]:
        return {"puuid": self.p_seed, "gameName": game_name, "tagLine": tag_line}

    def get_match_ids_by_puuid(self, regional: str, puuid: str, **kwargs: Any) -> list[str]:
        if puuid == self.p_seed:
            return ["KR_10001"]
        if puuid == self.p_m1[1]:
            return ["KR_10001", "KR_10002"]
        return []

    def get_match(self, regional: str, match_id: str) -> dict[str, Any]:
        return self.matches[match_id]


def test_raw_shard_writer_multi_frame_and_rollover(tmp_path: Path) -> None:
    db = StateDB(tmp_path / "state.sqlite")
    writer = RawShardWriter(
        raw_dir=tmp_path / "raw",
        state_db=db,
        max_records_per_shard=2,
    )
    m1 = _make_fake_arena_match("KR_1", [f"P{i}" for i in range(16)])
    m2 = _make_fake_arena_match("KR_2", [f"P{i}" for i in range(16)])
    m3 = _make_fake_arena_match("KR_3", [f"P{i}" for i in range(16)])

    r1 = writer.append_batch("kr", "16.23", [m1])
    r2 = writer.append_batch("kr", "16.23", [m2, m3])

    assert r1[0][1].endswith("arena_matches_0001.jsonl.zst")
    assert r2[0][1].endswith("arena_matches_0001.jsonl.zst")
    assert r2[1][1].endswith("arena_matches_0002.jsonl.zst")

    shard1_items = list(iter_raw_shard(tmp_path / "raw" / r1[0][1]))
    shard2_items = list(iter_raw_shard(tmp_path / "raw" / r2[1][1]))
    assert [x["metadata"]["matchId"] for x in shard1_items] == ["KR_1", "KR_2"]
    assert [x["metadata"]["matchId"] for x in shard2_items] == ["KR_3"]
    db.close()


def test_arena_crawler_bfs_snowball(tmp_path: Path) -> None:
    settings = Settings(project_root=tmp_path)
    settings.ensure_data_dirs()
    db = StateDB(settings.state_db_path)
    writer = RawShardWriter(settings.raw_dir_path, db, max_records_per_shard=50)
    fake_client = FakeRiotClient()

    crawler = ArenaCrawler(settings, fake_client, db, writer)  # type: ignore[arg-type]
    stats = crawler.crawl(
        platform="kr",
        max_matches=2,
        seed_riot_ids=["ArenaPro#KR1"],
        flush_every=1,
    )

    assert stats.matches_fetched == 2
    assert stats.patches_seen == {"16.23"}
    # Discovered 16 players from match 1 + 15 new from match 2
    assert db.count_players("kr") == 31
    summary = db.get_summary_stats()
    assert summary["raw_shards"]["records"] == 2
    db.close()
