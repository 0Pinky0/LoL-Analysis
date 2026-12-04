"""Bronze (.jsonl.zst) -> Silver (Hive-partitioned Parquet) ETL for LoL Arena matches.

Supports BOTH modern 3v3v3v3v3v3 Arena (Queue 1750 / 1740: 18 players, 6 teams of 3, Top 3 wins)
and legacy 2v2x8 Arena (Queue 1700: 16 players, 8 teams of 2, Top 4 wins).

Produces a 7-table analytical star schema per patch:
1. fact_arena_matches              (1 row / match, includes team_size & top_half_cutoff)
2. fact_arena_bans                 (1 row / non-empty ban slot; up to 18 in 3x6 or 16 in 2x8)
3. fact_arena_subteams             (1 row / squad: full 3-champ trio or 2-champ duo comp)
4. fact_arena_synergy_pairs        (exploded teammate pairs: 3 pairs per 3-man squad, 1 per duo)
5. fact_arena_participants         (1 row / participant: 18 per 3x6 match, 16 per 2x8 match)
6. fact_arena_participant_augments (exploded non-zero augment slots 1..6)
7. fact_arena_participant_items    (exploded non-zero inventory slots 0..6)
"""

from __future__ import annotations

import json
import logging
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from itertools import combinations
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from lol_analysis.config import Settings
from lol_analysis.static_data.sync import normalize_patch
from lol_analysis.storage.raw_store import find_raw_shards, iter_raw_shard

logger = logging.getLogger(__name__)


def _safe_int(val: Any, default: int = 0) -> int:
    if val is None or isinstance(val, bool):
        return default
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def _safe_float(val: Any, default: float = 0.0) -> float:
    if val is None or isinstance(val, bool):
        return default
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _extract_placement(participant: dict[str, Any]) -> int:
    """Resolve Arena subteam placement (1..6 in 3x6 or 1..8 in 2x8)."""
    sub_place = _safe_int(participant.get("subteamPlacement"), 0)
    if sub_place > 0:
        return sub_place
    place = _safe_int(participant.get("placement"), 0)
    if place > 0:
        return place
    return 0


def _extract_augments(participant: dict[str, Any]) -> list[int]:
    """Extract playerAugment1..6 (0 when slot unused)."""
    return [_safe_int(participant.get(f"playerAugment{i}"), 0) for i in range(1, 7)]


def _extract_items(participant: dict[str, Any]) -> list[int]:
    """Extract item0..6 (0 when slot empty)."""
    return [_safe_int(participant.get(f"item{i}"), 0) for i in range(7)]


def _extract_bans(teams: list[dict[str, Any]]) -> list[tuple[int, int]]:
    """Return list of (pick_turn, champion_id) for all valid bans (excluding -1)."""
    bans: list[tuple[int, int]] = []
    for team in teams or []:
        for idx, ban in enumerate(team.get("bans", []) or [], start=1):
            cid = _safe_int(ban.get("championId"), -1)
            turn = _safe_int(ban.get("pickTurn"), idx)
            if cid > 0:
                bans.append((turn, cid))
    return bans


ANVIL_AUX_ITEM_IDS: frozenset[int] = frozenset(range(220000, 220014))
DEFAULT_SHARDBLADE_ID = 220012
DEFAULT_ROLE_BENDING_AUGMENTS: frozenset[int] = frozenset({4, 14, 41, 134, 205, 206, 225, 313})


# --- Explicit Arrow Schemas ---

MATCHES_SCHEMA = pa.schema(
    [
        ("match_id", pa.string()),
        ("platform", pa.string()),
        ("patch", pa.string()),
        ("game_version", pa.string()),
        ("queue_id", pa.int32()),
        ("game_mode", pa.string()),
        ("map_id", pa.int32()),
        ("game_creation_ms", pa.int64()),
        ("game_start_utc", pa.string()),
        ("game_duration_sec", pa.int32()),
        ("end_of_game_result", pa.string()),
        ("participant_count", pa.int16()),
        ("subteam_count", pa.int16()),
        ("team_size", pa.int16()),
        ("top_half_cutoff", pa.int16()),
        ("is_valid_match", pa.bool_()),
        ("bans_json", pa.string()),
    ]
)

BANS_SCHEMA = pa.schema(
    [
        ("match_id", pa.string()),
        ("platform", pa.string()),
        ("patch", pa.string()),
        ("queue_id", pa.int32()),
        ("pick_turn", pa.int16()),
        ("champion_id", pa.int32()),
    ]
)

SUBTEAMS_SCHEMA = pa.schema(
    [
        ("match_id", pa.string()),
        ("platform", pa.string()),
        ("patch", pa.string()),
        ("queue_id", pa.int32()),
        ("game_creation_ms", pa.int64()),
        ("subteam_id", pa.int16()),
        ("team_size", pa.int16()),
        ("placement", pa.int16()),
        ("is_top1", pa.bool_()),
        ("is_top2", pa.bool_()),
        ("is_top_half", pa.bool_()),
        ("is_top4", pa.bool_()),
        ("champion_id_1", pa.int32()),
        ("champion_id_2", pa.int32()),
        ("champion_id_3", pa.int32()),
        ("comp_key", pa.string()),
        ("duo_key", pa.string()),
        ("champion_ids_json", pa.string()),
        ("puuid_1", pa.string()),
        ("puuid_2", pa.string()),
        ("puuid_3", pa.string()),
        ("team_kills", pa.int32()),
        ("team_deaths", pa.int32()),
        ("team_assists", pa.int32()),
        ("team_damage_to_champions", pa.int64()),
        ("team_damage_taken", pa.int64()),
        ("team_gold_earned", pa.int64()),
    ]
)

SYNERGY_PAIRS_SCHEMA = pa.schema(
    [
        ("match_id", pa.string()),
        ("platform", pa.string()),
        ("patch", pa.string()),
        ("queue_id", pa.int32()),
        ("game_creation_ms", pa.int64()),
        ("subteam_id", pa.int16()),
        ("team_size", pa.int16()),
        ("placement", pa.int16()),
        ("is_top1", pa.bool_()),
        ("is_top_half", pa.bool_()),
        ("is_top4", pa.bool_()),
        ("champion_id_1", pa.int32()),
        ("champion_id_2", pa.int32()),
        ("pair_key", pa.string()),
        ("pair_damage_to_champions", pa.int64()),
        ("team_damage_to_champions", pa.int64()),
    ]
)

PARTICIPANTS_SCHEMA = pa.schema(
    [
        ("match_id", pa.string()),
        ("participant_id", pa.int16()),
        ("platform", pa.string()),
        ("patch", pa.string()),
        ("queue_id", pa.int32()),
        ("game_creation_ms", pa.int64()),
        ("puuid", pa.string()),
        ("riot_id", pa.string()),
        ("champion_id", pa.int32()),
        ("champion_name", pa.string()),
        ("champ_level", pa.int16()),
        ("subteam_id", pa.int16()),
        ("team_size", pa.int16()),
        ("placement", pa.int16()),
        ("win", pa.bool_()),
        ("is_top1", pa.bool_()),
        ("is_top2", pa.bool_()),
        ("is_top_half", pa.bool_()),
        ("is_top4", pa.bool_()),
        ("partner_champion_id", pa.int32()),
        ("partner_puuid", pa.string()),
        ("teammate_champion_ids_json", pa.string()),
        ("teammate_puuids_json", pa.string()),
        ("kills", pa.int32()),
        ("deaths", pa.int32()),
        ("assists", pa.int32()),
        ("gold_earned", pa.int32()),
        ("gold_spent", pa.int32()),
        ("damage_to_champions", pa.int64()),
        ("physical_damage_to_champions", pa.int64()),
        ("magic_damage_to_champions", pa.int64()),
        ("true_damage_to_champions", pa.int64()),
        ("damage_taken", pa.int64()),
        ("damage_self_mitigated", pa.int64()),
        ("total_heal", pa.int64()),
        ("heals_on_teammates", pa.int64()),
        ("shielded_on_teammates", pa.int64()),
        ("time_ccing_others", pa.int32()),
        ("time_played_sec", pa.int32()),
        ("time_spent_dead", pa.int32()),
        ("double_kills", pa.int16()),
        ("triple_kills", pa.int16()),
        ("quadra_kills", pa.int16()),
        ("penta_kills", pa.int16()),
        ("augment_1", pa.int32()),
        ("augment_2", pa.int32()),
        ("augment_3", pa.int32()),
        ("augment_4", pa.int32()),
        ("augment_5", pa.int32()),
        ("augment_6", pa.int32()),
        ("item_0", pa.int32()),
        ("item_1", pa.int32()),
        ("item_2", pa.int32()),
        ("item_3", pa.int32()),
        ("item_4", pa.int32()),
        ("item_5", pa.int32()),
        ("item_6", pa.int32()),
        ("summoner_1_id", pa.int32()),
        ("summoner_2_id", pa.int32()),
        # Arena research features: Stat Anvil ("锻体") orthogonal mode, role-bending augments & scale-invariant behavioral ratios
        ("regular_item_count", pa.int16()),
        ("has_shardblade", pa.bool_()),
        ("build_mode", pa.string()),
        ("has_role_bending_augment", pa.bool_()),
        ("ability_uses", pa.int32()),
        ("effective_heal_shield", pa.float64()),
        ("phys_dmg_ratio", pa.float64()),
        ("magic_dmg_ratio", pa.float64()),
        ("true_dmg_ratio", pa.float64()),
        ("team_dmg_share", pa.float64()),
        ("team_tank_share", pa.float64()),
        ("team_cc_share", pa.float64()),
        ("team_heal_shield_share", pa.float64()),
        ("mitigated_ratio", pa.float64()),
        ("self_heal_ratio", pa.float64()),
        ("kill_to_takedown_ratio", pa.float64()),
        ("missions_json", pa.string()),
        ("challenges_json", pa.string()),
    ]
)

PARTICIPANT_AUGMENTS_SCHEMA = pa.schema(
    [
        ("match_id", pa.string()),
        ("participant_id", pa.int16()),
        ("platform", pa.string()),
        ("patch", pa.string()),
        ("queue_id", pa.int32()),
        ("puuid", pa.string()),
        ("champion_id", pa.int32()),
        ("subteam_id", pa.int16()),
        ("team_size", pa.int16()),
        ("placement", pa.int16()),
        ("is_top1", pa.bool_()),
        ("is_top_half", pa.bool_()),
        ("is_top4", pa.bool_()),
        ("augment_slot", pa.int16()),
        ("augment_id", pa.int32()),
    ]
)

PARTICIPANT_ITEMS_SCHEMA = pa.schema(
    [
        ("match_id", pa.string()),
        ("participant_id", pa.int16()),
        ("platform", pa.string()),
        ("patch", pa.string()),
        ("queue_id", pa.int32()),
        ("puuid", pa.string()),
        ("champion_id", pa.int32()),
        ("subteam_id", pa.int16()),
        ("team_size", pa.int16()),
        ("placement", pa.int16()),
        ("is_top1", pa.bool_()),
        ("is_top_half", pa.bool_()),
        ("is_top4", pa.bool_()),
        ("item_slot", pa.int16()),
        ("item_id", pa.int32()),
    ]
)


@dataclass
class ETLResult:
    shards_read: int = 0
    patches_written: list[str] = field(default_factory=list)
    matches_written: int = 0
    bans_written: int = 0
    subteams_written: int = 0
    synergy_pairs_written: int = 0
    participants_written: int = 0
    augments_rows_written: int = 0
    items_rows_written: int = 0
    duplicates_skipped: int = 0


def parse_arena_match(
    payload: dict[str, Any],
    min_valid_duration: int = 240,
    *,
    shardblade_item_id: int = DEFAULT_SHARDBLADE_ID,
    role_bending_augment_ids: frozenset[int] | set[int] = DEFAULT_ROLE_BENDING_AUGMENTS,
) -> tuple[
    dict[str, Any],
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
]:
    """Parse one Match-V5 Arena JSON payload (3x6 or 2x8) into normalized star-schema rows."""
    meta = payload.get("metadata", {}) or {}
    info = payload.get("info", {}) or {}

    match_id = str(meta.get("matchId", ""))
    platform = str(info.get("platformId", "")).lower() or match_id.split("_", 1)[0].lower()
    game_version = str(info.get("gameVersion", ""))
    patch = normalize_patch(game_version) if game_version else "unknown"
    queue_id = _safe_int(info.get("queueId"), 0)
    game_mode = str(info.get("gameMode", ""))
    map_id = _safe_int(info.get("mapId"), 0)
    game_creation_ms = _safe_int(info.get("gameCreation"), 0)
    game_duration_sec = _safe_int(info.get("gameDuration"), 0)
    end_result = str(info.get("endOfGameResult", ""))

    game_start_utc = (
        datetime.fromtimestamp(game_creation_ms / 1000.0, tz=UTC).isoformat()
        if game_creation_ms > 0
        else ""
    )

    raw_participants: list[dict[str, Any]] = list(info.get("participants", []) or [])
    bans = _extract_bans(info.get("teams", []) or [])
    ban_rows = [
        {
            "match_id": match_id,
            "platform": platform,
            "patch": patch,
            "queue_id": queue_id,
            "pick_turn": turn,
            "champion_id": cid,
        }
        for turn, cid in bans
    ]

    # Group by subteam_id to infer team_size (3 for 3x6, 2 for 2x8) and top_half_cutoff (3 or 4)
    by_subteam: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for p in raw_participants:
        st_id = _safe_int(p.get("playerSubteamId"), 0)
        by_subteam[st_id].append(p)

    valid_subteams = [k for k in by_subteam if k > 0]
    subteam_count = len(valid_subteams)
    team_size = max((len(by_subteam[k]) for k in valid_subteams), default=2)
    top_half_cutoff = max(1, subteam_count // 2) if subteam_count > 0 else (3 if team_size == 3 else 4)

    is_valid = (
        game_duration_sec >= min_valid_duration
        and len(raw_participants) >= 8
        and end_result != "Abort_Unexpected"
    )

    match_row = {
        "match_id": match_id,
        "platform": platform,
        "patch": patch,
        "game_version": game_version,
        "queue_id": queue_id,
        "game_mode": game_mode,
        "map_id": map_id,
        "game_creation_ms": game_creation_ms,
        "game_start_utc": game_start_utc,
        "game_duration_sec": game_duration_sec,
        "end_of_game_result": end_result,
        "participant_count": len(raw_participants),
        "subteam_count": subteam_count,
        "team_size": team_size,
        "top_half_cutoff": top_half_cutoff,
        "is_valid_match": is_valid,
        "bans_json": json.dumps([cid for _, cid in bans]),
    }

    # Build subteam rows, pairwise synergy rows, and teammate lookups
    teammates_by_pid: dict[int, list[tuple[int, str]]] = {}
    subteam_totals: dict[int, dict[str, float]] = {}
    subteam_rows: list[dict[str, Any]] = []
    synergy_pair_rows: list[dict[str, Any]] = []

    for st_id, members in sorted(by_subteam.items()):
        if st_id <= 0:
            continue

        st_dmg = sum(_safe_int(m.get("totalDamageDealtToChampions"), 0) for m in members)
        st_tank = sum(_safe_int(m.get("totalDamageTaken"), 0) for m in members)
        st_cc = sum(_safe_int(m.get("timeCCingOthers"), 0) for m in members)
        st_hs = sum(
            _safe_int(m.get("totalHealsOnTeammates"), 0)
            + _safe_int(m.get("totalDamageShieldedOnTeammates"), 0)
            for m in members
        )
        subteam_totals[st_id] = {
            "dmg": float(st_dmg),
            "tank": float(st_tank),
            "cc": float(st_cc),
            "hs": float(st_hs),
        }

        # Map each participant to all of their teammates (2 teammates in 3x6, 1 in 2x8)
        for m in members:
            pid = _safe_int(m.get("participantId"), 0)
            mates = [
                (_safe_int(other.get("championId"), 0), str(other.get("puuid", "")))
                for other in members
                if _safe_int(other.get("participantId"), 0) != pid
            ]
            mates.sort(key=lambda x: x[0])
            teammates_by_pid[pid] = mates

        sorted_members = sorted(members, key=lambda x: _safe_int(x.get("championId"), 0))
        champ_ids = [_safe_int(m.get("championId"), 0) for m in sorted_members]
        puuids = [str(m.get("puuid", "")) for m in sorted_members]

        c1 = champ_ids[0] if len(champ_ids) >= 1 else 0
        c2 = champ_ids[1] if len(champ_ids) >= 2 else 0
        c3 = champ_ids[2] if len(champ_ids) >= 3 else 0
        p1 = puuids[0] if len(puuids) >= 1 else ""
        p2 = puuids[1] if len(puuids) >= 2 else ""
        p3 = puuids[2] if len(puuids) >= 3 else ""

        comp_key = "_".join(str(c) for c in champ_ids if c > 0)
        duo_key = f"{c1}_{c2}"
        placement = _extract_placement(members[0])
        is_top1 = placement == 1
        is_top2 = 1 <= placement <= 2
        is_top_half = 1 <= placement <= top_half_cutoff
        is_top4 = 1 <= placement <= 4

        team_damage = sum(_safe_int(m.get("totalDamageDealtToChampions"), 0) for m in members)

        subteam_rows.append(
            {
                "match_id": match_id,
                "platform": platform,
                "patch": patch,
                "queue_id": queue_id,
                "game_creation_ms": game_creation_ms,
                "subteam_id": st_id,
                "team_size": len(members),
                "placement": placement,
                "is_top1": is_top1,
                "is_top2": is_top2,
                "is_top_half": is_top_half,
                "is_top4": is_top4,
                "champion_id_1": c1,
                "champion_id_2": c2,
                "champion_id_3": c3,
                "comp_key": comp_key,
                "duo_key": duo_key,
                "champion_ids_json": json.dumps(champ_ids),
                "puuid_1": p1,
                "puuid_2": p2,
                "puuid_3": p3,
                "team_kills": sum(_safe_int(m.get("kills"), 0) for m in members),
                "team_deaths": sum(_safe_int(m.get("deaths"), 0) for m in members),
                "team_assists": sum(_safe_int(m.get("assists"), 0) for m in members),
                "team_damage_to_champions": team_damage,
                "team_damage_taken": sum(_safe_int(m.get("totalDamageTaken"), 0) for m in members),
                "team_gold_earned": sum(_safe_int(m.get("goldEarned"), 0) for m in members),
            }
        )

        # Explode all unique 2-champion synergy pairs within this squad (3 pairs for 3x6, 1 for 2x8)
        for m_a, m_b in combinations(sorted_members, 2):
            ca = _safe_int(m_a.get("championId"), 0)
            cb = _safe_int(m_b.get("championId"), 0)
            if ca <= 0 or cb <= 0:
                continue
            lo, hi = (ca, cb) if ca <= cb else (cb, ca)
            pair_dmg = _safe_int(m_a.get("totalDamageDealtToChampions"), 0) + _safe_int(
                m_b.get("totalDamageDealtToChampions"), 0
            )
            synergy_pair_rows.append(
                {
                    "match_id": match_id,
                    "platform": platform,
                    "patch": patch,
                    "queue_id": queue_id,
                    "game_creation_ms": game_creation_ms,
                    "subteam_id": st_id,
                    "team_size": len(members),
                    "placement": placement,
                    "is_top1": is_top1,
                    "is_top_half": is_top_half,
                    "is_top4": is_top4,
                    "champion_id_1": lo,
                    "champion_id_2": hi,
                    "pair_key": f"{lo}_{hi}",
                    "pair_damage_to_champions": pair_dmg,
                    "team_damage_to_champions": team_damage,
                }
            )

    # Build participant + exploded augment & item rows
    participant_rows: list[dict[str, Any]] = []
    augment_rows: list[dict[str, Any]] = []
    item_rows: list[dict[str, Any]] = []

    for p in raw_participants:
        pid = _safe_int(p.get("participantId"), 0)
        puuid = str(p.get("puuid", ""))
        gname = str(p.get("riotIdGameName", "") or "")
        gtag = str(p.get("riotIdTagline", "") or "")
        riot_id = f"{gname}#{gtag}" if (gname and gtag) else gname

        champ_id = _safe_int(p.get("championId"), 0)
        st_id = _safe_int(p.get("playerSubteamId"), 0)
        st_size = len(by_subteam.get(st_id, [])) or team_size
        placement = _extract_placement(p)
        is_top1 = placement == 1
        is_top2 = 1 <= placement <= 2
        is_top_half = 1 <= placement <= top_half_cutoff
        is_top4 = 1 <= placement <= 4

        mates = teammates_by_pid.get(pid, [])
        partner_cid = mates[0][0] if mates else 0
        partner_puuid = mates[0][1] if mates else ""
        mate_cids = [m[0] for m in mates]
        mate_puuids = [m[1] for m in mates]

        augs = _extract_augments(p)
        items = _extract_items(p)

        raw_missions = p.get("missions")
        if isinstance(raw_missions, dict):
            missions_norm = {k.lower(): _safe_float(v, 0.0) for k, v in raw_missions.items()}
        else:
            missions_norm = {
                f"playerscore{i}": _safe_float(p.get(f"playerScore{i}"), 0.0)
                for i in range(12)
                if p.get(f"playerScore{i}") is not None
            }

        raw_challenges = p.get("challenges")
        challenges_dict = raw_challenges if isinstance(raw_challenges, dict) else {}
        challenges_json = (
            json.dumps(challenges_dict, ensure_ascii=False) if challenges_dict else "{}"
        )

        # Orthogonal Stat Anvil ("锻体") & role-bending augment detection
        inv_slots = items[:6]
        has_shardblade = shardblade_item_id in inv_slots
        regular_item_count = sum(
            1 for iid in inv_slots if iid > 0 and iid not in ANVIL_AUX_ITEM_IDS
        )
        gold_spent = _safe_int(p.get("goldSpent"), 0)
        if has_shardblade:
            build_mode = "shardblade_confirmed"
        elif regular_item_count <= 1 and gold_spent >= 4000:
            build_mode = "anvil_attempt"
        else:
            build_mode = "standard"

        has_role_bending = any(aid in role_bending_augment_ids for aid in augs if aid > 0)

        # Scale- & survival-duration-invariant squad-relative behavioral ratios
        dmg_total = _safe_int(p.get("totalDamageDealtToChampions"), 0)
        dmg_phys = _safe_int(p.get("physicalDamageDealtToChampions"), 0)
        dmg_magic = _safe_int(p.get("magicDamageDealtToChampions"), 0)
        dmg_true = _safe_int(p.get("trueDamageDealtToChampions"), 0)
        dmg_denom = float(dmg_total) if dmg_total > 0 else 1.0

        dmg_taken = _safe_int(p.get("totalDamageTaken"), 0)
        dmg_mitigated = _safe_int(p.get("damageSelfMitigated"), 0)
        total_heal = _safe_int(p.get("totalHeal"), 0)
        heals_mates = _safe_int(p.get("totalHealsOnTeammates"), 0)
        shields_mates = _safe_int(p.get("totalDamageShieldedOnTeammates"), 0)
        time_cc = _safe_int(p.get("timeCCingOthers"), 0)
        kills = _safe_int(p.get("kills"), 0)
        assists = _safe_int(p.get("assists"), 0)

        st_tot = subteam_totals.get(st_id, {"dmg": 0.0, "tank": 0.0, "cc": 0.0, "hs": 0.0})
        team_dmg_share = (dmg_total / st_tot["dmg"]) if st_tot["dmg"] > 0 else 0.0
        team_tank_share = (dmg_taken / st_tot["tank"]) if st_tot["tank"] > 0 else 0.0
        team_cc_share = (time_cc / st_tot["cc"]) if st_tot["cc"] > 0 else 0.0
        team_hs_share = ((heals_mates + shields_mates) / st_tot["hs"]) if st_tot["hs"] > 0 else 0.0

        ability_uses = _safe_int(challenges_dict.get("abilityUses"), 0)
        eff_hs = _safe_float(
            challenges_dict.get("effectiveHealAndShielding"),
            float(heals_mates + shields_mates),
        )
        mitigated_ratio = dmg_mitigated / (dmg_taken + 1.0)
        self_heal_ratio = max(0, total_heal - heals_mates) / (dmg_taken + 1.0)
        kill_to_takedown = kills / max(kills + assists, 1)

        participant_rows.append(
            {
                "match_id": match_id,
                "participant_id": pid,
                "platform": platform,
                "patch": patch,
                "queue_id": queue_id,
                "game_creation_ms": game_creation_ms,
                "puuid": puuid,
                "riot_id": riot_id,
                "champion_id": champ_id,
                "champion_name": str(p.get("championName", "")),
                "champ_level": _safe_int(p.get("champLevel"), 0),
                "subteam_id": st_id,
                "team_size": st_size,
                "placement": placement,
                "win": bool(p.get("win", is_top_half)),
                "is_top1": is_top1,
                "is_top2": is_top2,
                "is_top_half": is_top_half,
                "is_top4": is_top4,
                "partner_champion_id": partner_cid,
                "partner_puuid": partner_puuid,
                "teammate_champion_ids_json": json.dumps(mate_cids),
                "teammate_puuids_json": json.dumps(mate_puuids),
                "kills": kills,
                "deaths": _safe_int(p.get("deaths"), 0),
                "assists": assists,
                "gold_earned": _safe_int(p.get("goldEarned"), 0),
                "gold_spent": gold_spent,
                "damage_to_champions": dmg_total,
                "physical_damage_to_champions": dmg_phys,
                "magic_damage_to_champions": dmg_magic,
                "true_damage_to_champions": dmg_true,
                "damage_taken": dmg_taken,
                "damage_self_mitigated": dmg_mitigated,
                "total_heal": total_heal,
                "heals_on_teammates": heals_mates,
                "shielded_on_teammates": shields_mates,
                "time_ccing_others": time_cc,
                "time_played_sec": _safe_int(p.get("timePlayed"), game_duration_sec),
                "time_spent_dead": _safe_int(p.get("totalTimeSpentDead"), 0),
                "double_kills": _safe_int(p.get("doubleKills"), 0),
                "triple_kills": _safe_int(p.get("tripleKills"), 0),
                "quadra_kills": _safe_int(p.get("quadraKills"), 0),
                "penta_kills": _safe_int(p.get("pentaKills"), 0),
                "augment_1": augs[0],
                "augment_2": augs[1],
                "augment_3": augs[2],
                "augment_4": augs[3],
                "augment_5": augs[4],
                "augment_6": augs[5],
                "item_0": items[0],
                "item_1": items[1],
                "item_2": items[2],
                "item_3": items[3],
                "item_4": items[4],
                "item_5": items[5],
                "item_6": items[6],
                "summoner_1_id": _safe_int(p.get("summoner1Id"), 0),
                "summoner_2_id": _safe_int(p.get("summoner2Id"), 0),
                "regular_item_count": regular_item_count,
                "has_shardblade": has_shardblade,
                "build_mode": build_mode,
                "has_role_bending_augment": has_role_bending,
                "ability_uses": ability_uses,
                "effective_heal_shield": eff_hs,
                "phys_dmg_ratio": round(dmg_phys / dmg_denom, 4) if dmg_total > 0 else 0.0,
                "magic_dmg_ratio": round(dmg_magic / dmg_denom, 4) if dmg_total > 0 else 0.0,
                "true_dmg_ratio": round(dmg_true / dmg_denom, 4) if dmg_total > 0 else 0.0,
                "team_dmg_share": round(team_dmg_share, 4),
                "team_tank_share": round(team_tank_share, 4),
                "team_cc_share": round(team_cc_share, 4),
                "team_heal_shield_share": round(team_hs_share, 4),
                "mitigated_ratio": round(mitigated_ratio, 4),
                "self_heal_ratio": round(self_heal_ratio, 4),
                "kill_to_takedown_ratio": round(kill_to_takedown, 4),
                "missions_json": json.dumps(missions_norm),
                "challenges_json": challenges_json,
            }
        )

        for slot_idx, aug_id in enumerate(augs, start=1):
            if aug_id > 0:
                augment_rows.append(
                    {
                        "match_id": match_id,
                        "participant_id": pid,
                        "platform": platform,
                        "patch": patch,
                        "queue_id": queue_id,
                        "puuid": puuid,
                        "champion_id": champ_id,
                        "subteam_id": st_id,
                        "team_size": st_size,
                        "placement": placement,
                        "is_top1": is_top1,
                        "is_top_half": is_top_half,
                        "is_top4": is_top4,
                        "augment_slot": slot_idx,
                        "augment_id": aug_id,
                    }
                )

        for slot_idx, item_id in enumerate(items):
            if item_id > 0:
                item_rows.append(
                    {
                        "match_id": match_id,
                        "participant_id": pid,
                        "platform": platform,
                        "patch": patch,
                        "queue_id": queue_id,
                        "puuid": puuid,
                        "champion_id": champ_id,
                        "subteam_id": st_id,
                        "team_size": st_size,
                        "placement": placement,
                        "is_top1": is_top1,
                        "is_top_half": is_top_half,
                        "is_top4": is_top4,
                        "item_slot": slot_idx,
                        "item_id": item_id,
                    }
                )

    return (
        match_row,
        ban_rows,
        subteam_rows,
        synergy_pair_rows,
        participant_rows,
        augment_rows,
        item_rows,
    )


class ArenaETL:
    """Idempotent Bronze -> Silver ETL processor partitioned by patch."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def build_silver(self, target_patch: str | None = None) -> ETLResult:
        self.settings.ensure_data_dirs()
        shards = find_raw_shards(self.settings.raw_dir_path, patch=target_patch)
        result = ETLResult(shards_read=len(shards))
        if not shards:
            return result

        seen_match_ids: set[str] = set()
        matches_by_patch: dict[str, list[dict[str, Any]]] = defaultdict(list)
        bans_by_patch: dict[str, list[dict[str, Any]]] = defaultdict(list)
        subteams_by_patch: dict[str, list[dict[str, Any]]] = defaultdict(list)
        pairs_by_patch: dict[str, list[dict[str, Any]]] = defaultdict(list)
        participants_by_patch: dict[str, list[dict[str, Any]]] = defaultdict(list)
        augments_by_patch: dict[str, list[dict[str, Any]]] = defaultdict(list)
        items_by_patch: dict[str, list[dict[str, Any]]] = defaultdict(list)

        min_dur = self.settings.arena.min_valid_duration_seconds
        shardblade_id = self.settings.arena.shardblade_item_id
        role_bending_ids = frozenset(self.settings.arena.role_bending_augment_ids)

        for shard_path in shards:
            for payload in iter_raw_shard(shard_path):
                mid = str((payload.get("metadata") or {}).get("matchId", ""))
                if not mid:
                    continue
                if mid in seen_match_ids:
                    result.duplicates_skipped += 1
                    continue
                seen_match_ids.add(mid)

                m_row, b_rows, st_rows, pair_rows, p_rows, a_rows, i_rows = parse_arena_match(
                    payload,
                    min_valid_duration=min_dur,
                    shardblade_item_id=shardblade_id,
                    role_bending_augment_ids=role_bending_ids,
                )
                patch = m_row["patch"]
                matches_by_patch[patch].append(m_row)
                bans_by_patch[patch].extend(b_rows)
                subteams_by_patch[patch].extend(st_rows)
                pairs_by_patch[patch].extend(pair_rows)
                participants_by_patch[patch].extend(p_rows)
                augments_by_patch[patch].extend(a_rows)
                items_by_patch[patch].extend(i_rows)

        for patch in sorted(matches_by_patch):
            self._write_partition(
                "fact_arena_matches", patch, matches_by_patch[patch], MATCHES_SCHEMA
            )
            self._write_partition("fact_arena_bans", patch, bans_by_patch[patch], BANS_SCHEMA)
            self._write_partition(
                "fact_arena_subteams", patch, subteams_by_patch[patch], SUBTEAMS_SCHEMA
            )
            self._write_partition(
                "fact_arena_synergy_pairs", patch, pairs_by_patch[patch], SYNERGY_PAIRS_SCHEMA
            )
            self._write_partition(
                "fact_arena_participants", patch, participants_by_patch[patch], PARTICIPANTS_SCHEMA
            )
            self._write_partition(
                "fact_arena_participant_augments",
                patch,
                augments_by_patch[patch],
                PARTICIPANT_AUGMENTS_SCHEMA,
            )
            self._write_partition(
                "fact_arena_participant_items",
                patch,
                items_by_patch[patch],
                PARTICIPANT_ITEMS_SCHEMA,
            )
            result.patches_written.append(patch)
            result.matches_written += len(matches_by_patch[patch])
            result.bans_written += len(bans_by_patch[patch])
            result.subteams_written += len(subteams_by_patch[patch])
            result.synergy_pairs_written += len(pairs_by_patch[patch])
            result.participants_written += len(participants_by_patch[patch])
            result.augments_rows_written += len(augments_by_patch[patch])
            result.items_rows_written += len(items_by_patch[patch])

        return result

    def _write_partition(
        self,
        table_name: str,
        patch: str,
        rows: list[dict[str, Any]],
        schema: pa.Schema,
    ) -> Path:
        out_dir = self.settings.silver_dir_path / table_name / f"patch={patch}"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / "data.parquet"
        table = pa.Table.from_pylist(rows, schema=schema)
        pq.write_table(table, out_path, compression="zstd")
        return out_path
