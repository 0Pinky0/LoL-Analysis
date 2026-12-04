"""Three-source Champion Taxonomy builder for Patch-versioned Arena research.

Merges:
1. Data Dragon (`champion.json`):
   - Legacy Classes (`tags`: Fighter/Tank/Mage/Assassin/Marksman/Support)
   - Exact numeric `attack_range` & base stats
2. CommunityDragon (`plugins/rcp-be-lol-game-data/.../v1/champions/{id}.json`):
   - Official client `Tag(s)` (`championTagInfo`: zh_cn & default English)
   - `tacticalInfo` (`attackType`, `damageType`, `style` 1..10, `difficulty` 1..3)
   - `playstyleInfo` (`damage`, `durability`, `crowdControl`, `mobility`, `utility` 0..3)
3. Meraki Analytics (`cdn.merakianalytics.com/.../champions.json`):
   - Modern Riot 13 Subclasses extracted cleanly from `roles` (mapped upward to 7 main Classes)
   - `adaptiveType`, `resource`, `positions`
4. Local `config/champion_overrides.yaml`:
   - Auditable backfill for newest champions & optional manual adjustments.
"""

from __future__ import annotations

import json
import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pyarrow as pa
import pyarrow.parquet as pq
import yaml

from lol_analysis.config import Settings
from lol_analysis.static_data.sync import CDRAGON_BASE, DDRAGON_BASE, normalize_patch

logger = logging.getLogger(__name__)

MERAKI_CHAMPIONS_URL = "https://cdn.merakianalytics.com/riot/lol/resources/latest/en-US/champions.json"

SUBCLASS_TO_CLASS: dict[str, str] = {
    "ENCHANTER": "CONTROLLER",
    "CATCHER": "CONTROLLER",
    "JUGGERNAUT": "FIGHTER",
    "DIVER": "FIGHTER",
    "BURST": "MAGE",
    "BATTLEMAGE": "MAGE",
    "ARTILLERY": "MAGE",
    "MARKSMAN": "MARKSMAN",
    "ASSASSIN": "SLAYER",
    "SKIRMISHER": "SLAYER",
    "VANGUARD": "TANK",
    "WARDEN": "TANK",
    "SPECIALIST": "SPECIALIST",
}

MODERN_SUBCLASSES: frozenset[str] = frozenset(SUBCLASS_TO_CLASS.keys())

# The 11 subclasses that NEVER appear in Riot's Legacy 6-class tags.
# Meraki's `roles` array merges Legacy tags alphabetically, so ASSASSIN / MARKSMAN
# often precede the champion's true modern subclass (e.g. Yasuo: ['ASSASSIN', 'FIGHTER', 'SKIRMISHER']).
EXCLUSIVE_MODERN_SUBCLASSES: frozenset[str] = frozenset(
    MODERN_SUBCLASSES - {"ASSASSIN", "MARKSMAN"}
)

LEGACY_TO_NEW_FALLBACK: dict[str, tuple[str, str]] = {
    "ASSASSIN": ("SLAYER", "ASSASSIN"),
    "FIGHTER": ("FIGHTER", "DIVER"),
    "MAGE": ("MAGE", "BURST"),
    "MARKSMAN": ("MARKSMAN", "MARKSMAN"),
    "SUPPORT": ("CONTROLLER", "ENCHANTER"),
    "TANK": ("TANK", "VANGUARD"),
}

TAXONOMY_SCHEMA = pa.schema(
    [
        ("patch", pa.string()),
        ("champion_id", pa.int32()),
        ("champion_key", pa.string()),
        ("name_zh", pa.string()),
        ("title_zh", pa.string()),
        ("name_en", pa.string()),
        # Legacy official 6-class taxonomy (DDragon / CDragon roles)
        ("legacy_class_primary", pa.string()),
        ("legacy_class_secondary", pa.string()),
        ("legacy_classes_json", pa.string()),
        # Modern official 7-class / 13-subclass taxonomy (Meraki + overrides)
        ("new_class_primary", pa.string()),
        ("new_class_secondary", pa.string()),
        ("subclass_primary", pa.string()),
        ("subclass_secondary", pa.string()),
        ("subclasses_json", pa.string()),
        ("new_class_source", pa.string()),
        # Official Riot Client Tag(s) (CDragon championTagInfo)
        ("tag_primary_zh", pa.string()),
        ("tag_secondary_zh", pa.string()),
        ("tag_primary_en", pa.string()),
        ("tag_secondary_en", pa.string()),
        # Tactical & playstyle official metadata
        ("attack_type", pa.string()),
        ("damage_type", pa.string()),
        ("adaptive_type", pa.string()),
        ("resource", pa.string()),
        ("attack_range", pa.float64()),
        ("style", pa.int16()),
        ("difficulty", pa.int16()),
        ("playstyle_damage", pa.int16()),
        ("playstyle_durability", pa.int16()),
        ("playstyle_cc", pa.int16()),
        ("playstyle_mobility", pa.int16()),
        ("playstyle_utility", pa.int16()),
        ("positions_json", pa.string()),
        # Audit columns
        ("is_overridden", pa.bool_()),
        ("override_reason", pa.string()),
    ]
)


@dataclass
class TaxonomySyncResult:
    patch: str
    ddragon_version: str
    cdragon_version: str
    total_champions: int
    meraki_matched: int
    overridden_count: int
    fallback_count: int
    missing_tags_count: int
    output_path: Path


def extract_modern_subclasses(meraki_roles: list[str] | None) -> list[str]:
    """Extract canonical modern Riot subclasses from Meraki's mixed `roles` list.

    Because Meraki merges Legacy classes (`ASSASSIN`, `MARKSMAN`) alphabetically with
    modern subclasses, prefer the 11 exclusively-modern subclasses when present; fall
    back to `ASSASSIN`/`MARKSMAN` only for pure Assassins and Marksmen (genuine dual
    hybrids like Jhin, Varus, Senna, Pyke, Rengar are declared in champion_overrides.yaml).
    """
    if not meraki_roles:
        return []
    normed: list[str] = []
    for role in meraki_roles:
        r = str(role).strip().upper()
        if r in MODERN_SUBCLASSES and r not in normed:
            normed.append(r)

    exclusive = [r for r in normed if r in EXCLUSIVE_MODERN_SUBCLASSES]
    if exclusive:
        return exclusive
    return normed


def load_champion_overrides(overrides_path: Path) -> dict[int, dict[str, Any]]:
    if not overrides_path.exists():
        return {}
    raw = yaml.safe_load(overrides_path.read_text(encoding="utf-8")) or {}
    items = raw.get("overrides", {}) if isinstance(raw, dict) else {}
    out: dict[int, dict[str, Any]] = {}
    for k, v in (items or {}).items():
        if str(k).isdigit() and isinstance(v, dict):
            out[int(k)] = v
    return out


def build_taxonomy_rows(
    *,
    patch: str,
    dd_champs_zh: dict[str, Any],
    dd_champs_en: dict[str, Any] | None,
    cd_champs_zh: dict[int, dict[str, Any]],
    cd_champs_en: dict[int, dict[str, Any]],
    meraki_by_id: dict[int, dict[str, Any]],
    overrides: dict[int, dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    en_dd_map = (dd_champs_en or {}).get("data", {})
    rows: list[dict[str, Any]] = []
    counts = {"meraki_matched": 0, "overridden": 0, "fallback": 0, "missing_tags": 0}

    for champ_key, dd_obj in (dd_champs_zh.get("data", {}) or {}).items():
        cid = int(dd_obj["key"])
        dd_en = en_dd_map.get(champ_key, {})
        cd_zh = cd_champs_zh.get(cid, {})
        cd_en = cd_champs_en.get(cid, {})
        mk = meraki_by_id.get(cid)
        ov = overrides.get(cid)

        # 1. Legacy classes (DDragon tags or CDragon roles)
        raw_legacy = [str(t).upper() for t in (dd_obj.get("tags") or []) if t]
        if not raw_legacy and cd_zh.get("roles"):
            raw_legacy = [str(t).upper() for t in cd_zh.get("roles", []) if t]
        legacy_1 = raw_legacy[0] if len(raw_legacy) >= 1 else ""
        legacy_2 = raw_legacy[1] if len(raw_legacy) >= 2 else ""

        # 2. Modern subclasses (Meraki -> override -> legacy fallback)
        subclasses = extract_modern_subclasses(mk.get("roles") if mk else None)
        if subclasses:
            new_source = "meraki"
            counts["meraki_matched"] += 1
        else:
            new_source = "legacy_fallback"

        sub_1 = subclasses[0] if len(subclasses) >= 1 else ""
        sub_2 = subclasses[1] if len(subclasses) >= 2 else ""

        is_overridden = False
        override_reason = ""
        if ov:
            is_overridden = True
            counts["overridden"] += 1
            override_reason = str(ov.get("override_reason", ""))
            if ov.get("subclass_primary"):
                sub_1 = str(ov["subclass_primary"]).strip().upper()
                sub_2 = str(ov.get("subclass_secondary", "") or "").strip().upper()
                subclasses = [s for s in (sub_1, sub_2) if s]
                new_source = "override"

        if not sub_1:
            fb_cls, fb_sub = LEGACY_TO_NEW_FALLBACK.get(legacy_1, ("SPECIALIST", "SPECIALIST"))
            sub_1 = fb_sub
            subclasses = [sub_1]
            new_class_1 = fb_cls
            new_class_2 = ""
            counts["fallback"] += 1
        else:
            new_class_1 = SUBCLASS_TO_CLASS.get(sub_1, "SPECIALIST")
            new_class_2 = SUBCLASS_TO_CLASS.get(sub_2, "") if sub_2 else ""
            if new_class_2 == new_class_1:
                new_class_2 = ""

        if ov and ov.get("new_class_primary"):
            new_class_1 = str(ov["new_class_primary"]).strip().upper()

        # 3. Official Riot Client Tag(s)
        tag_zh = cd_zh.get("championTagInfo") or {}
        tag_en = cd_en.get("championTagInfo") or {}
        tag_p_zh = str((ov or {}).get("tag_primary_zh") or tag_zh.get("championTagPrimary") or "")
        tag_s_zh = str(
            (ov or {}).get("tag_secondary_zh") or tag_zh.get("championTagSecondary") or ""
        )
        tag_p_en = str((ov or {}).get("tag_primary_en") or tag_en.get("championTagPrimary") or "")
        tag_s_en = str(
            (ov or {}).get("tag_secondary_en") or tag_en.get("championTagSecondary") or ""
        )
        if not tag_p_zh and not tag_p_en:
            counts["missing_tags"] += 1

        # 4. Tactical & playstyle metadata
        tac = cd_zh.get("tacticalInfo") or cd_en.get("tacticalInfo") or {}
        play = cd_zh.get("playstyleInfo") or cd_en.get("playstyleInfo") or {}
        dd_stats = dd_obj.get("stats") or {}

        attack_range = float(dd_stats.get("attackrange", 0.0))
        attack_type = str(
            tac.get("attackType")
            or (mk.get("attackType", "").lower() if mk else "")
            or ("ranged" if attack_range >= 350 else "melee")
        ).lower()
        damage_type = str(tac.get("damageType") or "")
        adaptive_type = str(
            (ov or {}).get("adaptive_type")
            or (mk.get("adaptiveType") if mk else "")
            or (
                "MAGIC_DAMAGE"
                if damage_type == "kMagic"
                else "PHYSICAL_DAMAGE"
                if damage_type == "kPhysical"
                else "MIXED_DAMAGE"
            )
        )
        resource = str((mk.get("resource") if mk else "") or dd_obj.get("partype") or "")
        positions = (mk.get("positions") if mk else None) or []

        rows.append(
            {
                "patch": patch,
                "champion_id": cid,
                "champion_key": str(dd_obj.get("id", champ_key)),
                "name_zh": str(dd_obj.get("name", "")),
                "title_zh": str(dd_obj.get("title", "")),
                "name_en": str(dd_en.get("name", dd_obj.get("id", champ_key))),
                "legacy_class_primary": legacy_1,
                "legacy_class_secondary": legacy_2,
                "legacy_classes_json": json.dumps(raw_legacy),
                "new_class_primary": new_class_1,
                "new_class_secondary": new_class_2,
                "subclass_primary": sub_1,
                "subclass_secondary": sub_2,
                "subclasses_json": json.dumps(subclasses),
                "new_class_source": new_source,
                "tag_primary_zh": tag_p_zh,
                "tag_secondary_zh": tag_s_zh,
                "tag_primary_en": tag_p_en,
                "tag_secondary_en": tag_s_en,
                "attack_type": attack_type,
                "damage_type": damage_type,
                "adaptive_type": adaptive_type,
                "resource": resource,
                "attack_range": attack_range,
                "style": int(tac.get("style", 0) or 0),
                "difficulty": int(tac.get("difficulty", 0) or 0),
                "playstyle_damage": int(play.get("damage", 0) or 0),
                "playstyle_durability": int(play.get("durability", 0) or 0),
                "playstyle_cc": int(play.get("crowdControl", 0) or 0),
                "playstyle_mobility": int(play.get("mobility", 0) or 0),
                "playstyle_utility": int(play.get("utility", 0) or 0),
                "positions_json": json.dumps(positions),
                "is_overridden": is_overridden,
                "override_reason": override_reason,
            }
        )

    rows.sort(key=lambda r: r["champion_id"])
    return rows, counts


class ChampionTaxonomySyncer:
    """Syncs DDragon + CDragon per-champion details + Meraki subclasses into dim_champion_taxonomy."""

    def __init__(self, settings: Settings, client: httpx.Client | None = None) -> None:
        self.settings = settings
        self._owns_client = client is None
        self._client = client or httpx.Client(
            timeout=25.0,
            follow_redirects=True,
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=12),
            headers={"User-Agent": "LoL-Arena-Research/0.1"},
        )

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> ChampionTaxonomySyncer:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def _get_json(self, url: str) -> Any:
        resp = self._client.get(url)
        resp.raise_for_status()
        return resp.json()

    def _resolve_versions(self, target_patch: str | None) -> tuple[str, str, str]:
        versions = self._get_json(f"{DDRAGON_BASE}/api/versions.json")
        if not target_patch or target_patch.lower() == "latest":
            dd_ver = versions[0]
            patch = normalize_patch(dd_ver)
        else:
            patch = normalize_patch(target_patch)
            dd_ver = next((v for v in versions if normalize_patch(v) == patch), versions[0])

        probe = f"{CDRAGON_BASE}/{patch}/plugins/rcp-be-lol-game-data/global/zh_cn/v1/champion-summary.json"
        try:
            cd_ver = patch if self._client.head(probe).status_code == 200 else "latest"
        except httpx.HTTPError:
            cd_ver = "latest"
        return patch, dd_ver, cd_ver

    def _fetch_cdragon_champions_bulk(
        self, cd_ver: str, champ_ids: list[int], locale: str
    ) -> dict[int, dict[str, Any]]:
        results: dict[int, dict[str, Any]] = {}

        def _fetch_one(cid: int) -> tuple[int, dict[str, Any] | None]:
            url = f"{CDRAGON_BASE}/{cd_ver}/plugins/rcp-be-lol-game-data/global/{locale}/v1/champions/{cid}.json"
            try:
                resp = self._client.get(url)
                if resp.status_code != 200:
                    return cid, None
                d = resp.json()
                # Strip bulky skins/bio/spells to keep local cache compact & fast
                return cid, {
                    "id": d.get("id", cid),
                    "name": d.get("name"),
                    "alias": d.get("alias"),
                    "roles": d.get("roles"),
                    "tacticalInfo": d.get("tacticalInfo"),
                    "playstyleInfo": d.get("playstyleInfo"),
                    "championTagInfo": d.get("championTagInfo"),
                }
            except httpx.HTTPError as exc:
                logger.warning("CDragon champion %d (%s) fetch failed: %s", cid, locale, exc)
                return cid, None

        with ThreadPoolExecutor(max_workers=12) as pool:
            futs = [pool.submit(_fetch_one, cid) for cid in champ_ids]
            for fut in as_completed(futs):
                cid, payload = fut.result()
                if payload is not None:
                    results[cid] = payload
        return results

    def sync(
        self,
        target_patch: str | None = None,
        *,
        force_download: bool = False,
        overrides_path: Path | None = None,
    ) -> TaxonomySyncResult:
        self.settings.ensure_data_dirs()
        patch, dd_ver, cd_ver = self._resolve_versions(target_patch)

        raw_dir = self.settings.static_dir_path / "raw" / patch
        raw_dir.mkdir(parents=True, exist_ok=True)

        dd_zh_path = raw_dir / f"ddragon_champion_{self.settings.static_data.locale_ddragon}.json"
        dd_en_path = raw_dir / "ddragon_champion_en_US.json"
        cd_zh_cache = raw_dir / "cdragon_champions_taxonomy_zh_cn.json"
        cd_en_cache = raw_dir / "cdragon_champions_taxonomy_default.json"
        meraki_cache = raw_dir / "meraki_champions.json"

        # 1. Data Dragon champion.json (reuse cached snapshot if present)
        if dd_zh_path.exists() and not force_download:
            dd_zh = json.loads(dd_zh_path.read_text(encoding="utf-8"))
        else:
            dd_zh = self._get_json(
                f"{DDRAGON_BASE}/cdn/{dd_ver}/data/{self.settings.static_data.locale_ddragon}/champion.json"
            )
            dd_zh_path.write_text(json.dumps(dd_zh, ensure_ascii=False), encoding="utf-8")

        if dd_en_path.exists() and not force_download:
            dd_en = json.loads(dd_en_path.read_text(encoding="utf-8"))
        else:
            dd_en = self._get_json(f"{DDRAGON_BASE}/cdn/{dd_ver}/data/en_US/champion.json")
            dd_en_path.write_text(json.dumps(dd_en, ensure_ascii=False), encoding="utf-8")

        champ_ids = sorted(int(v["key"]) for v in (dd_zh.get("data") or {}).values())

        # 2. CommunityDragon per-champion tacticalInfo / playstyleInfo / championTagInfo
        if cd_zh_cache.exists() and not force_download:
            cd_zh = {int(k): v for k, v in json.loads(cd_zh_cache.read_text(encoding="utf-8")).items()}
        else:
            cd_zh = self._fetch_cdragon_champions_bulk(cd_ver, champ_ids, "zh_cn")
            cd_zh_cache.write_text(json.dumps(cd_zh, ensure_ascii=False), encoding="utf-8")

        if cd_en_cache.exists() and not force_download:
            cd_en = {int(k): v for k, v in json.loads(cd_en_cache.read_text(encoding="utf-8")).items()}
        else:
            cd_en = self._fetch_cdragon_champions_bulk(cd_ver, champ_ids, "default")
            cd_en_cache.write_text(json.dumps(cd_en, ensure_ascii=False), encoding="utf-8")

        # 3. Meraki Analytics champions.json (Modern 13 subclasses)
        if meraki_cache.exists() and not force_download:
            meraki_raw = json.loads(meraki_cache.read_text(encoding="utf-8"))
        else:
            try:
                meraki_raw = self._get_json(MERAKI_CHAMPIONS_URL)
                meraki_cache.write_text(json.dumps(meraki_raw, ensure_ascii=False), encoding="utf-8")
            except httpx.HTTPError as exc:
                logger.warning("Failed fetching Meraki champions.json: %s", exc)
                meraki_raw = {}

        meraki_by_id = {
            int(v["id"]): v for v in (meraki_raw or {}).values() if isinstance(v, dict) and "id" in v
        }

        # 4. Local declarative overrides (always re-read so edits take effect immediately!)
        ov_file = overrides_path or (self.settings.project_root / "config" / "champion_overrides.yaml")
        overrides = load_champion_overrides(ov_file)

        rows, counts = build_taxonomy_rows(
            patch=patch,
            dd_champs_zh=dd_zh,
            dd_champs_en=dd_en,
            cd_champs_zh=cd_zh,
            cd_champs_en=cd_en,
            meraki_by_id=meraki_by_id,
            overrides=overrides,
        )

        out_dir = self.settings.silver_dir_path / "dim_champion_taxonomy" / f"patch={patch}"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / "data.parquet"
        pq.write_table(pa.Table.from_pylist(rows, schema=TAXONOMY_SCHEMA), out_path, compression="zstd")

        meta_path = raw_dir / "taxonomy_manifest.json"
        meta_path.write_text(
            json.dumps(
                {
                    "patch": patch,
                    "ddragon_version": dd_ver,
                    "cdragon_version": cd_ver,
                    "synced_at": datetime.now(UTC).isoformat(),
                    "total_champions": len(rows),
                    **counts,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

        return TaxonomySyncResult(
            patch=patch,
            ddragon_version=dd_ver,
            cdragon_version=cd_ver,
            total_champions=len(rows),
            meraki_matched=counts["meraki_matched"],
            overridden_count=counts["overridden"],
            fallback_count=counts["fallback"],
            missing_tags_count=counts["missing_tags"],
            output_path=out_path,
        )
