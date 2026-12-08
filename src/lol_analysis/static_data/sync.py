"""Patch-versioned static data synchronization from Data Dragon & CommunityDragon.

Why both sources?
- Data Dragon (official): canonical patch list (`versions.json`), champion base stats,
  summoner spells, standard item metadata.
- CommunityDragon (client-extracted): complete Arena data that DDragon omits, including
  all 600+ Cherry/Arena augments, 430+ Arena-tuned & Prismatic items (22xxxx / 44xxxx),
  and official queue definitions (`queues.json`).
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pyarrow as pa
import pyarrow.parquet as pq

from lol_analysis.config import Settings
from lol_analysis.static_data.tooltip_parser import (
    markup_to_plain_text,
    render_augment_tooltip,
    render_item_tooltip,
    riot_markup_to_rich_html,
)

logger = logging.getLogger(__name__)

DDRAGON_BASE = "https://ddragon.leagueoflegends.com"
CDRAGON_BASE = "https://raw.communitydragon.org"

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WHITESPACE_RE = re.compile(r"\s+")

RARITY_CODE_MAP: dict[Any, str] = {
    0: "kSilver",
    1: "kGold",
    2: "kPrismatic",
    4: "kEventChoice",
    "kSilver": "kSilver",
    "kGold": "kGold",
    "kPrismatic": "kPrismatic",
    "kEventChoice": "kEventChoice",
}

RARITY_ZH_MAP: dict[str, str] = {
    "kSilver": "白银",
    "kGold": "黄金",
    "kPrismatic": "棱彩",
    "kEventChoice": "事件/特殊",
}

RARITY_EN_MAP: dict[str, str] = {
    "kSilver": "Silver",
    "kGold": "Gold",
    "kPrismatic": "Prismatic",
    "kEventChoice": "Special",
}

RARITY_KO_MAP: dict[str, str] = {
    "kSilver": "실버",
    "kGold": "골드",
    "kPrismatic": "프리즘",
    "kEventChoice": "특수",
}

_STRINGTABLE_KEEP_PREFIXES = (
    "item_",
    "cherry_",
    "arena_",
)


def _filter_stringtable(raw: dict[str, Any] | None) -> dict[str, str]:
    """Keep only Arena/Item/Cherry keys from the 30MB Riot stringtable (lowers size ~20x)."""
    if not isinstance(raw, dict):
        return {}
    entries = raw.get("entries", raw)
    if not isinstance(entries, dict):
        return {}
    out: dict[str, str] = {}
    for k, v in entries.items():
        if not isinstance(v, str):
            continue
        low = str(k).lower()
        if low.startswith(_STRINGTABLE_KEEP_PREFIXES):
            out[low] = v
    return out


def normalize_patch(version_str: str) -> str:
    """Convert '16.23.634.1234' or '16.23.1' into canonical 'major.minor' patch '16.23'."""
    parts = [p for p in version_str.strip().split(".") if p]
    if len(parts) >= 2:
        return f"{parts[0]}.{parts[1]}"
    return version_str.strip()


def strip_html(text: str | None) -> str:
    if not text:
        return ""
    cleaned = _HTML_TAG_RE.sub(" ", text)
    return _WHITESPACE_RE.sub(" ", cleaned).strip()


def classify_arena_item(item_id: int, name: str, desc: str, price_total: int) -> str:
    """Classify item IDs into Arena-relevant tiers for cleaner build analysis."""
    if 440000 <= item_id < 450000:
        return "prismatic"
    if 220000 <= item_id <= 220020:
        return "anvil"
    if 220021 <= item_id < 230000:
        return "arena_variant"
    if 300000 <= item_id < 320000:
        return "arena_or_special"
    if 4000 <= item_id < 4100:
        return "guardian_starter"
    if "棱彩" in name or "Prismatic" in name:
        return "prismatic"
    return "standard"


@dataclass
class SyncResult:
    patch: str
    ddragon_version: str
    cdragon_version: str
    champions_count: int
    items_count: int
    augments_count: int
    queues_count: int
    summoner_spells_count: int
    skipped: bool = False


class StaticDataSyncer:
    """Downloads patch-pinned DDragon + CDragon snapshots and materializes Silver dim Parquets."""

    def __init__(
        self,
        settings: Settings,
        client: httpx.Client | None = None,
    ) -> None:
        self.settings = settings
        self._owns_client = client is None
        self._client = client or httpx.Client(
            timeout=30.0,
            follow_redirects=True,
            headers={"User-Agent": "LoL-Arena-Analysis/0.1"},
        )

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> StaticDataSyncer:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def _get_json(self, url: str) -> Any:
        resp = self._client.get(url)
        resp.raise_for_status()
        return resp.json()

    def _get_json_optional(self, url: str) -> Any | None:
        try:
            resp = self._client.get(url)
            if resp.status_code == 404:
                return None
            resp.raise_for_status()
            return resp.json()
        except httpx.HTTPError as exc:
            logger.warning("Optional static URL failed (%s): %s", url, exc)
            return None

    def fetch_versions(self) -> list[str]:
        return self._get_json(f"{DDRAGON_BASE}/api/versions.json")

    def resolve_ddragon_version(self, target_patch: str | None = None) -> tuple[str, str]:
        """Resolve a requested patch ('16.23' or None for latest) -> (patch, ddragon_version)."""
        versions = self.fetch_versions()
        if not versions:
            raise RuntimeError("Empty versions list returned from Data Dragon")

        if not target_patch or target_patch.lower() == "latest":
            dd_ver = versions[0]
            return normalize_patch(dd_ver), dd_ver

        norm = normalize_patch(target_patch)
        for v in versions:
            if v == target_patch or normalize_patch(v) == norm:
                return norm, v

        # Fallback to latest if an unreleased/unindexed micro-patch appears
        logger.warning(
            "Patch '%s' not found in Data Dragon versions.json; falling back to latest %s",
            target_patch,
            versions[0],
        )
        return norm, versions[0]

    def _resolve_cdragon_base(self, patch: str) -> str:
        """Use exact CDragon patch directory if available, else fall back to 'latest'."""
        probe_url = (
            f"{CDRAGON_BASE}/{patch}/plugins/rcp-be-lol-game-data/global/"
            f"{self.settings.static_data.locale_cdragon}/v1/queues.json"
        )
        try:
            resp = self._client.head(probe_url)
            if resp.status_code == 200:
                return patch
        except httpx.HTTPError:
            pass
        return "latest"

    def is_patch_synced(self, patch: str) -> bool:
        manifest = self.settings.static_dir_path / "raw" / patch / "manifest.json"
        aug_parquet = (
            self.settings.silver_dir_path / "dim_augments" / f"patch={patch}" / "data.parquet"
        )
        return manifest.exists() and aug_parquet.exists()

    def sync_patch(self, target_patch: str | None = None, force: bool = False) -> SyncResult:
        """Download DDragon & CDragon snapshots for a patch and write Silver dim Parquet tables."""
        self.settings.ensure_data_dirs()
        patch, dd_ver = self.resolve_ddragon_version(target_patch)

        if not force and self.is_patch_synced(patch):
            manifest_path = self.settings.static_dir_path / "raw" / patch / "manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            return SyncResult(
                patch=patch,
                ddragon_version=manifest.get("ddragon_version", dd_ver),
                cdragon_version=manifest.get("cdragon_version", patch),
                champions_count=manifest.get("counts", {}).get("champions", 0),
                items_count=manifest.get("counts", {}).get("items", 0),
                augments_count=manifest.get("counts", {}).get("augments", 0),
                queues_count=manifest.get("counts", {}).get("queues", 0),
                summoner_spells_count=manifest.get("counts", {}).get("summoner_spells", 0),
                skipped=True,
            )

        cd_ver = self._resolve_cdragon_base(patch)
        loc_dd = self.settings.static_data.locale_ddragon
        loc_cd = self.settings.static_data.locale_cdragon
        include_en = self.settings.static_data.include_english

        raw_patch_dir = self.settings.static_dir_path / "raw" / patch
        raw_patch_dir.mkdir(parents=True, exist_ok=True)

        # 1. Fetch Data Dragon payloads (ZH, EN, KO)
        dd_champs_zh = self._get_json(f"{DDRAGON_BASE}/cdn/{dd_ver}/data/{loc_dd}/champion.json")
        dd_items_zh = self._get_json(f"{DDRAGON_BASE}/cdn/{dd_ver}/data/{loc_dd}/item.json")
        dd_spells_zh = self._get_json(f"{DDRAGON_BASE}/cdn/{dd_ver}/data/{loc_dd}/summoner.json")

        dd_champs_en = (
            self._get_json_optional(f"{DDRAGON_BASE}/cdn/{dd_ver}/data/en_US/champion.json")
            if include_en
            else None
        )
        dd_items_en = (
            self._get_json_optional(f"{DDRAGON_BASE}/cdn/{dd_ver}/data/en_US/item.json")
            if include_en
            else None
        )
        dd_spells_en = (
            self._get_json_optional(f"{DDRAGON_BASE}/cdn/{dd_ver}/data/en_US/summoner.json")
            if include_en
            else None
        )

        dd_champs_ko = self._get_json_optional(
            f"{DDRAGON_BASE}/cdn/{dd_ver}/data/ko_KR/champion.json"
        )
        dd_items_ko = self._get_json_optional(f"{DDRAGON_BASE}/cdn/{dd_ver}/data/ko_KR/item.json")

        # 2. Fetch CommunityDragon payloads (Arena augments, Arena items, Queues in ZH/EN/KO)
        cd_plugin_zh = f"{CDRAGON_BASE}/{cd_ver}/plugins/rcp-be-lol-game-data/global/{loc_cd}/v1"
        cd_plugin_en = f"{CDRAGON_BASE}/{cd_ver}/plugins/rcp-be-lol-game-data/global/default/v1"
        cd_plugin_ko = f"{CDRAGON_BASE}/{cd_ver}/plugins/rcp-be-lol-game-data/global/ko_kr/v1"

        cd_queues_zh = self._get_json(f"{cd_plugin_zh}/queues.json")
        cd_items_zh = self._get_json(f"{cd_plugin_zh}/items.json")
        cd_cherry_augs_zh = self._get_json(f"{cd_plugin_zh}/cherry-augments.json")
        cd_arena_zh = self._get_json_optional(f"{CDRAGON_BASE}/{cd_ver}/cdragon/arena/{loc_cd}.json")

        cd_items_en = self._get_json_optional(f"{cd_plugin_en}/items.json") if include_en else None
        cd_cherry_augs_en = (
            self._get_json_optional(f"{cd_plugin_en}/cherry-augments.json") if include_en else None
        )
        cd_arena_en = (
            self._get_json_optional(f"{CDRAGON_BASE}/{cd_ver}/cdragon/arena/en_us.json")
            if include_en
            else None
        )

        cd_items_ko = self._get_json_optional(f"{cd_plugin_ko}/items.json")
        cd_cherry_augs_ko = self._get_json_optional(f"{cd_plugin_ko}/cherry-augments.json")
        cd_arena_ko = self._get_json_optional(f"{CDRAGON_BASE}/{cd_ver}/cdragon/arena/ko_kr.json")

        # 2b. Optional Game bin & localized stringtables to resolve dynamic formulas (items & augments)
        cd_items_bin = self._get_json_optional(f"{CDRAGON_BASE}/{cd_ver}/game/items.cdtb.bin.json")
        if cd_items_bin is None and cd_ver != "latest":
            cd_items_bin = self._get_json_optional(f"{CDRAGON_BASE}/latest/game/items.cdtb.bin.json")

        st_en = _filter_stringtable(
            self._get_json_optional(
                f"{CDRAGON_BASE}/{cd_ver}/game/en_us/data/menu/en_us/lol.stringtable.json"
            )
            or (
                self._get_json_optional(
                    f"{CDRAGON_BASE}/latest/game/en_us/data/menu/en_us/lol.stringtable.json"
                )
                if cd_ver != "latest"
                else None
            )
        )
        st_zh = _filter_stringtable(
            self._get_json_optional(
                f"{CDRAGON_BASE}/{cd_ver}/game/zh_cn/data/menu/en_us/lol.stringtable.json"
            )
            or (
                self._get_json_optional(
                    f"{CDRAGON_BASE}/latest/game/zh_cn/data/menu/en_us/lol.stringtable.json"
                )
                if cd_ver != "latest"
                else None
            )
        )
        st_ko = _filter_stringtable(
            self._get_json_optional(
                f"{CDRAGON_BASE}/{cd_ver}/game/ko_kr/data/menu/en_us/lol.stringtable.json"
            )
            or (
                self._get_json_optional(
                    f"{CDRAGON_BASE}/latest/game/ko_kr/data/menu/en_us/lol.stringtable.json"
                )
                if cd_ver != "latest"
                else None
            )
        )

        # Save raw snapshots for reproducibility
        raw_files: dict[str, Any] = {
            f"ddragon_champion_{loc_dd}.json": dd_champs_zh,
            f"ddragon_item_{loc_dd}.json": dd_items_zh,
            f"ddragon_summoner_{loc_dd}.json": dd_spells_zh,
            f"cdragon_queues_{loc_cd}.json": cd_queues_zh,
            f"cdragon_items_{loc_cd}.json": cd_items_zh,
            f"cdragon_cherry_augments_{loc_cd}.json": cd_cherry_augs_zh,
        }
        if dd_champs_en is not None:
            raw_files["ddragon_champion_en_US.json"] = dd_champs_en
        if dd_champs_ko is not None:
            raw_files["ddragon_champion_ko_KR.json"] = dd_champs_ko
        if cd_arena_zh is not None:
            raw_files[f"cdragon_arena_{loc_cd}.json"] = cd_arena_zh
        if cd_arena_en is not None:
            raw_files["cdragon_arena_en_us.json"] = cd_arena_en
        if cd_arena_ko is not None:
            raw_files["cdragon_arena_ko_kr.json"] = cd_arena_ko
        for fname, payload in raw_files.items():
            (raw_patch_dir / fname).write_text(
                json.dumps(payload, ensure_ascii=False), encoding="utf-8"
            )

        # 3. Build & write Silver dimension Parquets
        champions_rows = build_champion_rows(patch, dd_champs_zh, dd_champs_en, dd_champs_ko)
        items_rows = build_item_rows(
            patch,
            dd_items_zh,
            dd_items_en,
            cd_items_zh,
            cd_items_en,
            dd_items_ko=dd_items_ko,
            cd_items_ko=cd_items_ko,
            cd_items_bin=cd_items_bin,
            stringtable_en=st_en,
            stringtable_zh=st_zh,
            stringtable_ko=st_ko,
        )
        augments_rows = build_augment_rows(
            patch,
            cd_cherry_augs_zh,
            cd_cherry_augs_en,
            cd_arena_zh,
            cd_arena_en,
            cd_cherry_ko=cd_cherry_augs_ko,
            cd_arena_ko=cd_arena_ko,
            stringtable_en=st_en,
            stringtable_zh=st_zh,
            stringtable_ko=st_ko,
        )
        queues_rows = build_queue_rows(patch, cd_queues_zh)
        spells_rows = build_summoner_spell_rows(patch, dd_spells_zh, dd_spells_en)

        self._write_dim_parquet("dim_champions", patch, champions_rows, CHAMPIONS_SCHEMA)
        self._write_dim_parquet("dim_items", patch, items_rows, ITEMS_SCHEMA)
        self._write_dim_parquet("dim_augments", patch, augments_rows, AUGMENTS_SCHEMA)
        self._write_dim_parquet("dim_queues", patch, queues_rows, QUEUES_SCHEMA)
        self._write_dim_parquet("dim_summoner_spells", patch, spells_rows, SPELLS_SCHEMA)

        manifest = {
            "patch": patch,
            "ddragon_version": dd_ver,
            "cdragon_version": cd_ver,
            "synced_at": datetime.now(UTC).isoformat(),
            "counts": {
                "champions": len(champions_rows),
                "items": len(items_rows),
                "augments": len(augments_rows),
                "queues": len(queues_rows),
                "summoner_spells": len(spells_rows),
            },
        }
        (raw_patch_dir / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        return SyncResult(
            patch=patch,
            ddragon_version=dd_ver,
            cdragon_version=cd_ver,
            champions_count=len(champions_rows),
            items_count=len(items_rows),
            augments_count=len(augments_rows),
            queues_count=len(queues_rows),
            summoner_spells_count=len(spells_rows),
            skipped=False,
        )

    def _write_dim_parquet(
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


# --- Explicit Arrow Schemas for Stable DuckDB Reads ---

CHAMPIONS_SCHEMA = pa.schema(
    [
        ("patch", pa.string()),
        ("champion_id", pa.int32()),
        ("champion_key", pa.string()),
        ("name_zh", pa.string()),
        ("title_zh", pa.string()),
        ("name_en", pa.string()),
        ("title_en", pa.string()),
        ("name_ko", pa.string()),
        ("title_ko", pa.string()),
        ("tags_json", pa.string()),
        ("partype", pa.string()),
        ("hp", pa.float64()),
        ("hp_per_level", pa.float64()),
        ("armor", pa.float64()),
        ("spellblock", pa.float64()),
        ("attack_damage", pa.float64()),
        ("attack_range", pa.float64()),
        ("move_speed", pa.float64()),
    ]
)

ITEMS_SCHEMA = pa.schema(
    [
        ("patch", pa.string()),
        ("item_id", pa.int32()),
        ("name_zh", pa.string()),
        ("name_en", pa.string()),
        ("name_ko", pa.string()),
        ("item_category", pa.string()),
        ("is_arena_item", pa.bool_()),
        ("price_total", pa.int32()),
        ("price_base", pa.int32()),
        ("in_store", pa.bool_()),
        ("categories_json", pa.string()),
        ("from_items_json", pa.string()),
        ("to_items_json", pa.string()),
        ("stats_json", pa.string()),
        ("description_plain", pa.string()),
        ("desc_plain_en", pa.string()),
        ("desc_plain_ko", pa.string()),
        ("rich_en", pa.string()),
        ("rich_zh", pa.string()),
        ("rich_ko", pa.string()),
        ("icon_path", pa.string()),
        ("source", pa.string()),
    ]
)

AUGMENTS_SCHEMA = pa.schema(
    [
        ("patch", pa.string()),
        ("augment_id", pa.int32()),
        ("api_name", pa.string()),
        ("name_zh", pa.string()),
        ("name_en", pa.string()),
        ("name_ko", pa.string()),
        ("rarity", pa.string()),
        ("rarity_zh", pa.string()),
        ("rarity_en", pa.string()),
        ("rarity_ko", pa.string()),
        ("in_arena_core", pa.bool_()),
        ("display_tags_json", pa.string()),
        ("desc_zh", pa.string()),
        ("tooltip_zh", pa.string()),
        ("desc_en", pa.string()),
        ("desc_ko", pa.string()),
        ("rich_en", pa.string()),
        ("rich_zh", pa.string()),
        ("rich_ko", pa.string()),
        ("data_values_json", pa.string()),
        ("icon_small", pa.string()),
        ("icon_large", pa.string()),
    ]
)

QUEUES_SCHEMA = pa.schema(
    [
        ("patch", pa.string()),
        ("queue_id", pa.int32()),
        ("name_zh", pa.string()),
        ("short_name_zh", pa.string()),
        ("description_zh", pa.string()),
        ("game_mode_group", pa.string()),
        ("is_arena", pa.bool_()),
    ]
)

SPELLS_SCHEMA = pa.schema(
    [
        ("patch", pa.string()),
        ("spell_id", pa.int32()),
        ("spell_key", pa.string()),
        ("name_zh", pa.string()),
        ("name_en", pa.string()),
        ("cooldown_sec", pa.float64()),
        ("description_zh", pa.string()),
    ]
)


# --- Row Builders ---


def build_champion_rows(
    patch: str,
    dd_champs_zh: dict[str, Any],
    dd_champs_en: dict[str, Any] | None,
    dd_champs_ko: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    en_map: dict[str, dict[str, Any]] = (dd_champs_en or {}).get("data", {})
    ko_map: dict[str, dict[str, Any]] = (dd_champs_ko or {}).get("data", {})
    rows: list[dict[str, Any]] = []
    for champ_key, obj in dd_champs_zh.get("data", {}).items():
        stats = obj.get("stats", {}) or {}
        en_obj = en_map.get(champ_key, {})
        ko_obj = ko_map.get(champ_key, {})
        name_en = str(en_obj.get("name", obj.get("id", champ_key)))
        rows.append(
            {
                "patch": patch,
                "champion_id": int(obj["key"]),
                "champion_key": str(obj.get("id", champ_key)),
                "name_zh": str(obj.get("name", "")),
                "title_zh": str(obj.get("title", "")),
                "name_en": name_en,
                "title_en": str(en_obj.get("title", "")),
                "name_ko": str(ko_obj.get("name", name_en)),
                "title_ko": str(ko_obj.get("title", "")),
                "tags_json": json.dumps(obj.get("tags", []), ensure_ascii=False),
                "partype": str(obj.get("partype", "")),
                "hp": float(stats.get("hp", 0.0)),
                "hp_per_level": float(stats.get("hpperlevel", 0.0)),
                "armor": float(stats.get("armor", 0.0)),
                "spellblock": float(stats.get("spellblock", 0.0)),
                "attack_damage": float(stats.get("attackdamage", 0.0)),
                "attack_range": float(stats.get("attackrange", 0.0)),
                "move_speed": float(stats.get("movespeed", 0.0)),
            }
        )
    rows.sort(key=lambda r: r["champion_id"])
    return rows


def build_item_rows(
    patch: str,
    dd_items_zh: dict[str, Any],
    dd_items_en: dict[str, Any] | None,
    cd_items_zh: list[dict[str, Any]],
    cd_items_en: list[dict[str, Any]] | None,
    *,
    dd_items_ko: dict[str, Any] | None = None,
    cd_items_ko: list[dict[str, Any]] | None = None,
    cd_items_bin: dict[str, Any] | None = None,
    stringtable_en: dict[str, str] | None = None,
    stringtable_zh: dict[str, str] | None = None,
    stringtable_ko: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Merge CDragon items (includes 22xxxx/44xxxx Arena items) with DDragon & items.cdtb formulas."""
    dd_zh_map: dict[int, dict[str, Any]] = {
        int(k): v for k, v in (dd_items_zh.get("data", {}) or {}).items() if str(k).isdigit()
    }
    dd_en_map: dict[int, dict[str, Any]] = {
        int(k): v
        for k, v in ((dd_items_en or {}).get("data", {}) or {}).items()
        if str(k).isdigit()
    }
    dd_ko_map: dict[int, dict[str, Any]] = {
        int(k): v
        for k, v in ((dd_items_ko or {}).get("data", {}) or {}).items()
        if str(k).isdigit()
    }
    cd_zh_map: dict[int, dict[str, Any]] = {
        int(it["id"]): it for it in cd_items_zh if isinstance(it, dict) and "id" in it
    }
    cd_en_map: dict[int, dict[str, Any]] = {
        int(it["id"]): it for it in (cd_items_en or []) if isinstance(it, dict) and "id" in it
    }
    cd_ko_map: dict[int, dict[str, Any]] = {
        int(it["id"]): it for it in (cd_items_ko or []) if isinstance(it, dict) and "id" in it
    }
    bin_map: dict[str, Any] = cd_items_bin if isinstance(cd_items_bin, dict) else {}

    all_ids = sorted(set(dd_zh_map) | set(cd_zh_map))
    rows: list[dict[str, Any]] = []
    for item_id in all_ids:
        cd = cd_zh_map.get(item_id)
        dd = dd_zh_map.get(item_id)
        cd_en = cd_en_map.get(item_id)
        dd_en = dd_en_map.get(item_id)
        cd_ko = cd_ko_map.get(item_id)
        dd_ko = dd_ko_map.get(item_id)
        bin_item = bin_map.get(f"Items/{item_id}")

        name_zh = str((cd or {}).get("name") or (dd or {}).get("name") or "")
        name_en = str((cd_en or {}).get("name") or (dd_en or {}).get("name") or name_zh)
        name_ko = str((cd_ko or {}).get("name") or (dd_ko or {}).get("name") or name_en)

        dd_gold = (dd or {}).get("gold", {}) or {}
        price_total = int(
            cd.get("priceTotal", 0)
            if cd is not None and cd.get("priceTotal") is not None
            else dd_gold.get("total", 0)
        )
        price_base = int(
            cd.get("price", 0)
            if cd is not None and cd.get("price") is not None
            else dd_gold.get("base", 0)
        )
        in_store = bool(
            cd.get("inStore")
            if cd is not None and "inStore" in cd
            else dd_gold.get("purchasable", False)
        )
        categories = (cd or {}).get("categories") or (dd or {}).get("tags") or []
        from_items = (cd or {}).get("from") or [
            int(x) for x in (dd or {}).get("from", []) if str(x).isdigit()
        ]
        to_items = (cd or {}).get("to") or [
            int(x) for x in (dd or {}).get("into", []) if str(x).isdigit()
        ]
        raw_desc_zh = (cd or {}).get("description") or (dd or {}).get("description") or ""
        raw_desc_en = (cd_en or {}).get("description") or (dd_en or {}).get("description") or raw_desc_zh
        raw_desc_ko = (cd_ko or {}).get("description") or (dd_ko or {}).get("description") or raw_desc_en

        desc_plain_zh, rich_zh = render_item_tooltip(
            item_id=item_id,
            raw_v1_desc=raw_desc_zh,
            bin_item=bin_item if isinstance(bin_item, dict) else None,
            stringtable=stringtable_zh,
            lang="zh",
        )
        desc_plain_en, rich_en = render_item_tooltip(
            item_id=item_id,
            raw_v1_desc=raw_desc_en,
            bin_item=bin_item if isinstance(bin_item, dict) else None,
            stringtable=stringtable_en,
            lang="en",
        )
        desc_plain_ko, rich_ko = render_item_tooltip(
            item_id=item_id,
            raw_v1_desc=raw_desc_ko,
            bin_item=bin_item if isinstance(bin_item, dict) else None,
            stringtable=stringtable_ko,
            lang="ko",
        )

        icon_path = str(
            (cd or {}).get("iconPath") or ((dd or {}).get("image") or {}).get("full") or ""
        )
        stats_obj = (dd or {}).get("stats") or {}

        item_cat = classify_arena_item(item_id, name_zh, desc_plain_zh, price_total)
        is_arena = item_cat in (
            "prismatic",
            "anvil",
            "arena_variant",
            "arena_or_special",
            "guardian_starter",
        )
        source = "both" if (cd and dd) else ("cdragon" if cd else "ddragon")

        rows.append(
            {
                "patch": patch,
                "item_id": item_id,
                "name_zh": name_zh,
                "name_en": name_en,
                "name_ko": name_ko,
                "item_category": item_cat,
                "is_arena_item": is_arena,
                "price_total": price_total,
                "price_base": price_base,
                "in_store": in_store,
                "categories_json": json.dumps(categories, ensure_ascii=False),
                "from_items_json": json.dumps(from_items, ensure_ascii=False),
                "to_items_json": json.dumps(to_items, ensure_ascii=False),
                "stats_json": json.dumps(stats_obj, ensure_ascii=False),
                "description_plain": desc_plain_zh,
                "desc_plain_en": desc_plain_en,
                "desc_plain_ko": desc_plain_ko,
                "rich_en": rich_en,
                "rich_zh": rich_zh,
                "rich_ko": rich_ko,
                "icon_path": icon_path,
                "source": source,
            }
        )
    return rows


def build_augment_rows(
    patch: str,
    cd_cherry_zh: list[dict[str, Any]],
    cd_cherry_en: list[dict[str, Any]] | None,
    cd_arena_zh: dict[str, Any] | None,
    cd_arena_en: dict[str, Any] | None,
    *,
    cd_cherry_ko: list[dict[str, Any]] | None = None,
    cd_arena_ko: dict[str, Any] | None = None,
    stringtable_en: dict[str, str] | None = None,
    stringtable_zh: dict[str, str] | None = None,
    stringtable_ko: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Merge CDragon cherry-augments (600+ IDs) with cdragon/arena (formula-resolved EN/ZH/KO)."""
    cherry_zh_map = {
        int(a["id"]): a for a in cd_cherry_zh if isinstance(a, dict) and "id" in a
    }
    cherry_en_map = {
        int(a["id"]): a for a in (cd_cherry_en or []) if isinstance(a, dict) and "id" in a
    }
    cherry_ko_map = {
        int(a["id"]): a for a in (cd_cherry_ko or []) if isinstance(a, dict) and "id" in a
    }
    arena_zh_map = {
        int(a["id"]): a
        for a in ((cd_arena_zh or {}).get("augments") or [])
        if isinstance(a, dict) and "id" in a
    }
    arena_en_map = {
        int(a["id"]): a
        for a in ((cd_arena_en or {}).get("augments") or [])
        if isinstance(a, dict) and "id" in a
    }
    arena_ko_map = {
        int(a["id"]): a
        for a in ((cd_arena_ko or {}).get("augments") or [])
        if isinstance(a, dict) and "id" in a
    }

    all_ids = sorted(set(cherry_zh_map) | set(arena_zh_map))
    rows: list[dict[str, Any]] = []
    for aug_id in all_ids:
        cz = cherry_zh_map.get(aug_id, {})
        ce = cherry_en_map.get(aug_id, {})
        ck = cherry_ko_map.get(aug_id, {})
        az = arena_zh_map.get(aug_id, {})
        ae = arena_en_map.get(aug_id, {})
        ak = arena_ko_map.get(aug_id, {})

        raw_rarity = cz.get("rarity") if cz.get("rarity") is not None else az.get("rarity")
        rarity = RARITY_CODE_MAP.get(raw_rarity, str(raw_rarity or "unknown"))
        rarity_zh = RARITY_ZH_MAP.get(rarity, rarity)
        rarity_en = RARITY_EN_MAP.get(rarity, rarity)
        rarity_ko = RARITY_KO_MAP.get(rarity, rarity)

        api_name = str(az.get("apiName") or cz.get("augmentNameId") or "")
        name_zh = str(az.get("name") or cz.get("nameTRA") or cz.get("simpleNameTRA") or "")
        name_en = str(ae.get("name") or ce.get("nameTRA") or api_name or name_zh)
        name_ko = str(ak.get("name") or ck.get("nameTRA") or ck.get("simpleNameTRA") or name_en)

        dv = az.get("dataValues") or ae.get("dataValues") or ak.get("dataValues") or {}
        calcs = az.get("calculations") or ae.get("calculations") or ak.get("calculations") or {}

        desc_zh, rich_zh = render_augment_tooltip(
            desc=az.get("desc") or cz.get("summaryDescription") or "",
            tooltip=az.get("tooltip") or "",
            data_values=dv,
            calculations=calcs,
            stringtable=stringtable_zh,
            lang="zh",
        )
        desc_en, rich_en = render_augment_tooltip(
            desc=ae.get("desc") or ce.get("summaryDescription") or "",
            tooltip=ae.get("tooltip") or "",
            data_values=dv,
            calculations=calcs,
            stringtable=stringtable_en,
            lang="en",
        )
        desc_ko, rich_ko = render_augment_tooltip(
            desc=ak.get("desc") or ck.get("summaryDescription") or "",
            tooltip=ak.get("tooltip") or "",
            data_values=dv,
            calculations=calcs,
            stringtable=stringtable_ko,
            lang="ko",
        )

        # Fallback if a non-Arena augment has only summary text without Arena payload
        if not desc_en and desc_zh:
            desc_en, rich_en = desc_zh, rich_zh
        if not desc_ko and desc_en:
            desc_ko, rich_ko = desc_en, rich_en

        tooltip_zh = markup_to_plain_text(az.get("tooltip") or "") or desc_zh
        if not rich_zh and desc_zh:
            rich_zh = riot_markup_to_rich_html(desc_zh)

        rows.append(
            {
                "patch": patch,
                "augment_id": aug_id,
                "api_name": api_name,
                "name_zh": name_zh,
                "name_en": name_en,
                "name_ko": name_ko,
                "rarity": rarity,
                "rarity_zh": rarity_zh,
                "rarity_en": rarity_en,
                "rarity_ko": rarity_ko,
                "in_arena_core": aug_id in arena_zh_map,
                "display_tags_json": json.dumps(
                    cz.get("augmentDisplayTags", []), ensure_ascii=False
                ),
                "desc_zh": desc_zh,
                "tooltip_zh": tooltip_zh,
                "desc_en": desc_en,
                "desc_ko": desc_ko,
                "rich_en": rich_en,
                "rich_zh": rich_zh,
                "rich_ko": rich_ko,
                "data_values_json": json.dumps(dv, ensure_ascii=False),
                "icon_small": str(
                    az.get("iconSmall") or cz.get("augmentSmallIconPath") or ""
                ),
                "icon_large": str(
                    az.get("iconLarge") or cz.get("augmentLargeIconPath") or ""
                ),
            }
        )
    return rows


def build_queue_rows(patch: str, cd_queues_zh: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for q in cd_queues_zh:
        if not isinstance(q, dict) or "id" not in q:
            continue
        qid = int(q["id"])
        name = str(q.get("name", ""))
        desc = str(q.get("description", ""))
        group = str(q.get("gameSelectModeGroup", ""))
        is_arena = (1700 <= qid < 1800) or ("斗魂竞技场" in name) or ("arena" in name.lower())
        rows.append(
            {
                "patch": patch,
                "queue_id": qid,
                "name_zh": name,
                "short_name_zh": str(q.get("shortName", "")),
                "description_zh": desc,
                "game_mode_group": group,
                "is_arena": is_arena,
            }
        )
    rows.sort(key=lambda r: r["queue_id"])
    return rows


def build_summoner_spell_rows(
    patch: str,
    dd_spells_zh: dict[str, Any],
    dd_spells_en: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    en_map = (dd_spells_en or {}).get("data", {})
    rows: list[dict[str, Any]] = []
    for spell_key, obj in (dd_spells_zh.get("data", {}) or {}).items():
        en_obj = en_map.get(spell_key, {})
        cooldowns = obj.get("cooldown") or [0]
        rows.append(
            {
                "patch": patch,
                "spell_id": int(obj["key"]),
                "spell_key": str(obj.get("id", spell_key)),
                "name_zh": str(obj.get("name", "")),
                "name_en": str(en_obj.get("name", obj.get("id", spell_key))),
                "cooldown_sec": float(cooldowns[0]) if cooldowns else 0.0,
                "description_zh": strip_html(obj.get("description", "")),
            }
        )
    rows.sort(key=lambda r: r["spell_id"])
    return rows
