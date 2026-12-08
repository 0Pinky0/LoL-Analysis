"""Thread-safe DuckDB + Riot API query service for the Riot-compliant Arena Web Demo.

Supports 3v3v3v3v3v3 Arena (Queue 1750 / 1740: 18 players, 6 teams of 3, Top 3 wins)
as well as historical 2v2x8 Arena (Queue 1700: 16 players, 8 teams of 2, Top 4 wins).

Strict Riot Games Developer Policy compliance:
- Champion, teammate-pair synergy, and full 3-champion squad composition stats are exposed.
- Single-match personal history (including the augments/items chosen in that specific game)
  is exposed for player match review.
- Augment & Arena-item win rates, average placements, or statistical tier lists are
  STRICTLY EXCLUDED from all public web API responses.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from collections import defaultdict
from typing import Any

import duckdb

from lol_analysis.clients.riot_api import (
    RiotAPIError,
    RiotAuthError,
    RiotClient,
    RiotNotFoundError,
)
from lol_analysis.config import PLATFORM_TO_REGIONAL, Settings, platform_to_regional
from lol_analysis.etl.arena_etl import parse_arena_match
from lol_analysis.research.advisor import (
    BEHAVIOR_FEATURE_LABELS_I18N,
    axis_canonical_key,
    localize_archetype_name,
)
from lol_analysis.static_data.sync import DDRAGON_BASE

logger = logging.getLogger(__name__)

CDRAGON_PLUGIN_DEFAULT = (
    "https://raw.communitydragon.org/latest/plugins/rcp-be-lol-game-data/global/default/"
)
CDRAGON_GAME_BASE = "https://raw.communitydragon.org/latest/game/"

QUEUE_LABELS: dict[int, str] = {
    1750: "斗魂竞技场 3×6 (18人6队)",
    1740: "勇敢斗魂 3×6 (18人6队)",
    1700: "经典斗魂 2×8 (16人8队)",
    1710: "斗魂竞技场 (1710)",
}

QUEUE_LABELS_I18N: dict[int, dict[str, str]] = {
    1750: {
        "en": "Arena 3×6 (18 Players · 6 Teams)",
        "zh": "斗魂竞技场 3×6 (18人6队)",
        "ko": "아레나 3×6 (18인 6팀)",
    },
    1740: {
        "en": "Bravery Arena 3×6 (18 Players · 6 Teams)",
        "zh": "勇敢斗魂 3×6 (18人6队)",
        "ko": "용맹 아레나 3×6 (18인 6팀)",
    },
    1700: {
        "en": "Classic Arena 2×8 (16 Players · 8 Teams)",
        "zh": "经典斗魂 2×8 (16人8队)",
        "ko": "클래식 아레나 2×8 (16인 8팀)",
    },
    1710: {
        "en": "Arena (Queue 1710)",
        "zh": "斗魂竞技场 (1710)",
        "ko": "아레나 (큐 1710)",
    },
}

PARTYPE_I18N: dict[str, dict[str, str]] = {
    "法力": {"en": "Mana", "zh": "法力", "ko": "마나"},
    "mana": {"en": "Mana", "zh": "法力", "ko": "마나"},
    "能量": {"en": "Energy", "zh": "能量", "ko": "기력"},
    "energy": {"en": "Energy", "zh": "能量", "ko": "기력"},
    "怒气": {"en": "Fury", "zh": "怒气", "ko": "분노"},
    "fury": {"en": "Fury", "zh": "怒气", "ko": "분노"},
    "rage": {"en": "Rage", "zh": "怒气", "ko": "분노"},
    "勇气": {"en": "Courage", "zh": "勇气", "ko": "용기"},
    "courage": {"en": "Courage", "zh": "勇气", "ko": "용기"},
    "豪意": {"en": "Grit", "zh": "豪意", "ko": "투지"},
    "grit": {"en": "Grit", "zh": "豪意", "ko": "투지"},
    "剑意": {"en": "Flow", "zh": "剑意", "ko": "기류"},
    "flow": {"en": "Flow", "zh": "剑意", "ko": "기류"},
    "热量": {"en": "Heat", "zh": "热量", "ko": "열"},
    "heat": {"en": "Heat", "zh": "热量", "ko": "열"},
    "残暴": {"en": "Ferocity", "zh": "残暴", "ko": "야성"},
    "ferocity": {"en": "Ferocity", "zh": "残暴", "ko": "야성"},
    "护盾": {"en": "Shield", "zh": "护盾", "ko": "보호막"},
    "shield": {"en": "Shield", "zh": "护盾", "ko": "보호막"},
    "鲜血魔井": {"en": "Blood Well", "zh": "鲜血魔井", "ko": "피의 샘"},
    "blood well": {"en": "Blood Well", "zh": "鲜血魔井", "ko": "피의 샘"},
    "猩红冲刺": {"en": "Crimson Rush", "zh": "猩红冲刺", "ko": "핏빛 쇄도"},
    "crimson rush": {"en": "Crimson Rush", "zh": "猩红冲刺", "ko": "핏빛 쇄도"},
    "无": {"en": "None", "zh": "无", "ko": "없음"},
    "none": {"en": "None", "zh": "无", "ko": "없음"},
    "": {"en": "None", "zh": "无", "ko": "없음"},
}

MECH_BADGE_DEFS: tuple[tuple[str, str, dict[str, str]], ...] = (
    ("kit_knockup_displace", "knockup", {"en": "Knockup / Engage", "zh": "击飞/强开", "ko": "에어본/이니시"}),
    ("kit_ally_heal_shield", "ally_hs", {"en": "Ally Heal / Shield", "zh": "队友奶盾", "ko": "아군 회복/보호막"}),
    ("kit_ally_buff_save", "ally_save", {"en": "Ally Save / Peel", "zh": "保命/增速", "ko": "아군 세이브/버프"}),
    ("kit_self_sustain", "self_sustain", {"en": "Self Sustain", "zh": "自我续航", "ko": "자가 회복"}),
    ("kit_invuln_untargetable", "invuln", {"en": "Invuln / Untargetable", "zh": "无敌/隐身", "ko": "무적/지정불가"}),
    ("kit_percent_hp_or_true", "anti_tank", {"en": "Anti-Tank / %HP", "zh": "反坦/真伤", "ko": "안티탱커/고정피해"}),
    ("kit_execute_reset", "execute", {"en": "Execute / Reset", "zh": "斩杀/刷新", "ko": "처형/초기화"}),
)

_TOP_FEAT_RE = re.compile(r"^(.+?)\s*\(([+-]?\d+(?:\.\d+)?)\)$")


def _norm_web_lang(lang: str | None) -> str:
    if lang in ("en", "zh", "ko"):
        return lang
    return "en"


def _queue_label(queue_id: int, lang: str = "en") -> str:
    lcode = _norm_web_lang(lang)
    entry = QUEUE_LABELS_I18N.get(queue_id)
    if entry:
        return entry[lcode]
    if lcode == "zh":
        return f"队列 {queue_id}"
    if lcode == "ko":
        return f"큐 {queue_id}"
    return f"Queue {queue_id}"


def _localize_partype(raw: str | None, lang: str = "en") -> str:
    lcode = _norm_web_lang(lang)
    text = str(raw or "").strip()
    entry = PARTYPE_I18N.get(text) or PARTYPE_I18N.get(text.lower())
    if entry:
        return entry[lcode]
    return text


def _localize_top_features(raw: str | None, lang: str = "en") -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    lcode = _norm_web_lang(lang)
    if lcode == "zh":
        return text
    parts: list[str] = []
    for token in [x.strip() for x in text.split(",") if x.strip()]:
        m = _TOP_FEAT_RE.match(token)
        if m:
            feat_zh, score = m.group(1).strip(), m.group(2)
            feat_lbl = BEHAVIOR_FEATURE_LABELS_I18N.get(feat_zh, {}).get(lcode, feat_zh)
            parts.append(f"{feat_lbl} ({score})")
        else:
            parts.append(BEHAVIOR_FEATURE_LABELS_I18N.get(token, {}).get(lcode, token))
    return ", ".join(parts)


def _localize_rep_champions(raw: str | None, zh_to_loc: dict[str, str], lang: str = "en") -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    lcode = _norm_web_lang(lang)
    if lcode == "zh":
        return text
    tokens = [x.strip() for x in text.split(",") if x.strip()]
    return ", ".join(zh_to_loc.get(tok, tok) for tok in tokens)


def _localize_example_comps(raw: str | None, zh_to_loc: dict[str, str], lang: str = "en") -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    lcode = _norm_web_lang(lang)
    if lcode == "zh":
        return text
    out_comps: list[str] = []
    for comp in [x.strip() for x in text.split(",") if x.strip()]:
        if "/" in comp:
            members = [zh_to_loc.get(m.strip(), m.strip()) for m in comp.split("/") if m.strip()]
            out_comps.append(" / ".join(members))
        elif "+" in comp:
            members = [zh_to_loc.get(m.strip(), m.strip()) for m in comp.split("+") if m.strip()]
            out_comps.append(" + ".join(members))
        else:
            out_comps.append(zh_to_loc.get(comp, comp))
    return ", ".join(out_comps)


_SERVICE_MESSAGES: dict[str, dict[str, str]] = {
    "invalid_riot_id": {
        "en": "Please enter a full Riot ID (format: Name#Tag, e.g. Faker#KR1).",
        "zh": "请输入完整 Riot ID（格式：玩家名#标签，例如 Faker#KR1）",
        "ko": "올바른 Riot ID를 입력해 주세요 (형식: 닉네임#태그, 예: Faker#KR1).",
    },
    "invalid_platform": {
        "en": "Unsupported platform '{platform}'.",
        "zh": "不支持的大区平台 '{platform}'。",
        "ko": "지원하지 않는 서버 플랫폼 '{platform}'입니다.",
    },
    "local_not_found": {
        "en": "No Arena matches for this player were found in the local index.",
        "zh": "本地索引库中暂未收录该玩家的斗魂对局。",
        "ko": "로컬 인덱스에서 해당 플레이어의 아레나 전적을 찾을 수 없습니다.",
    },
    "no_key_local_hit": {
        "en": "Riot API key is not configured; showing cached matches from the local index.",
        "zh": "未配置 Riot API Key，已展示本地索引库中的历史对局。",
        "ko": "Riot API 키가 설정되지 않아 로컬 인덱스의 기록을 표시합니다.",
    },
    "no_key_no_local": {
        "en": "Riot API key is not configured and this player is not in the local index.",
        "zh": "当前未配置有效 Riot API Key，且本地库中未收录该玩家。",
        "ko": "유효한 Riot API 키가 설정되지 않았고 로컬 인덱스에도 해당 플레이어가 없습니다.",
    },
    "live_no_matches": {
        "en": "No recent Arena (3×6 / 2×8) matches were found for this player on this platform.",
        "zh": "该玩家在该大区近期没有斗魂竞技场（3×6 / 2×8）对局记录。",
        "ko": "이 서버에서 해당 플레이어의 최근 아레나 (3×6 / 2×8) 경기 기록이 없습니다.",
    },
    "live_not_found": {
        "en": "Riot ID '{riot_id}' was not found on {platform}. Please check the Name and Tag.",
        "zh": "未在 {platform} 所属集群查到 Riot ID「{riot_id}」，请检查名称与标签。",
        "ko": "{platform} 클러스터에서 Riot ID '{riot_id}'을(를) 찾을 수 없습니다. 닉네임과 태그를 확인해 주세요.",
    },
    "live_error_local_hit": {
        "en": "Live Riot API is temporarily unavailable; showing cached matches from the local index.",
        "zh": "实时 API 暂不可用，已自动回退展示本地索引库记录。",
        "ko": "실시간 Riot API를 일시적으로 사용할 수 없어 로컬 인덱스 기록으로 대체 표시합니다.",
    },
    "live_error_no_local": {
        "en": "Live Riot API is temporarily unavailable and this player is not in the local index.",
        "zh": "实时 Riot API 暂不可用，且本地库无此玩家记录。",
        "ko": "실시간 Riot API를 일시적으로 사용할 수 없으며 로컬 인덱스에도 기록이 없습니다.",
    },
    "advisor_missing": {
        "en": "Squad advisor model (advisor_model.json) is not available for patch {patch}.",
        "zh": "当前版本 {patch} 尚未生成阵容顾问模型（advisor_model.json）。",
        "ko": "패치 {patch}의 조합 추천 모델(advisor_model.json)이 아직 생성되지 않았습니다.",
    },
    "advisor_pick_count": {
        "en": "Please provide 1, 2, or 3 picked champions for recommendation or diagnosis.",
        "zh": "请提供 1、2 或 3 名已选英雄进行推荐或诊断。",
        "ko": "추천 또는 진단을 위해 1명, 2명 또는 3명의 챔피언을 선택해 주세요.",
    },
    "duplicate_picks": {
        "en": "Duplicate champions found in picks; please select distinct champions.",
        "zh": "已选英雄中存在重复，请选择互不相同的英雄。",
        "ko": "중복된 챔피언이 있습니다. 서로 다른 챔피언을 선택해 주세요.",
    },
    "anvil_missing": {
        "en": "Stat Anvil model (anvil_model.json) is not available for patch {patch}.",
        "zh": "当前版本 {patch} 尚未生成锻体模型（anvil_model.json）。",
        "ko": "패치 {patch}의 모루 모델(anvil_model.json)이 아직 생성되지 않았습니다.",
    },
    "anvil_slots_invalid": {
        "en": "Target Stat Anvil player count X must be 1, 2, or 3.",
        "zh": "锻体人数 X 必须为 1、2 或 3。",
        "ko": "목표 모루 인원 X는 1, 2 또는 3이어야 합니다.",
    },
    "anvil_pick_count": {
        "en": "Stat Anvil Advisor requires 2 picks (recommend 3rd) or 3 picks (rank who goes Anvil).",
        "zh": "锻体阵容顾问需要提供 2 名（补第 3 人）或 3 名（最优锻体位分配）已选英雄。",
        "ko": "모루 조합 추천기는 2명(3픽 추천) 또는 3명(모루 담당 배정)의 챔피언이 필요합니다.",
    },
}


def _msg(key: str, lang: str = "en", **kwargs: Any) -> str:
    lcode = _norm_web_lang(lang)
    tmpl = _SERVICE_MESSAGES[key][lcode]
    return tmpl.format(**kwargs) if kwargs else tmpl

SILVER_WEB_TABLES = [
    "dim_champions",
    "dim_items",
    "dim_augments",
    "dim_queues",
    "dim_summoner_spells",
    "fact_arena_matches",
    "fact_arena_bans",
    "fact_arena_subteams",
    "fact_arena_synergy_pairs",
    "fact_arena_participants",
]


def build_champion_icon_url(ddragon_version: str, champion_key: str) -> str:
    if not champion_key:
        return ""
    return f"{DDRAGON_BASE}/cdn/{ddragon_version}/img/champion/{champion_key}.png"


def build_cdragon_asset_url(raw_path: str | None) -> str:
    """Convert CDragon icon paths into browser-loadable HTTPS URLs."""
    if not raw_path:
        return ""
    path = raw_path.strip()
    if path.startswith("http://") or path.startswith("https://"):
        return path
    lower = path.lower()
    prefix = "/lol-game-data/assets/"
    if lower.startswith(prefix):
        return f"{CDRAGON_PLUGIN_DEFAULT}{lower[len(prefix):]}"
    if lower.startswith("assets/"):
        return f"{CDRAGON_GAME_BASE}{lower}"
    if lower.startswith("/assets/"):
        return f"{CDRAGON_GAME_BASE}{lower[1:]}"
    return ""


def build_champion_splash_url(champion_key: str) -> str:
    if not champion_key:
        return ""
    return f"{DDRAGON_BASE}/cdn/img/champion/splash/{champion_key}_0.jpg"


def _read_ddragon_version_for_patch(settings: Settings, patch: str) -> str:
    manifest_path = settings.static_dir_path / "raw" / patch / "manifest.json"
    if manifest_path.exists():
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
            ver = str(data.get("ddragon_version", "")).strip()
            if ver:
                return ver
        except Exception:
            pass
    return f"{patch}.1" if "." in patch else "16.23.1"


def _parse_int_list_json(raw: Any) -> list[int]:
    if isinstance(raw, list):
        return [int(x) for x in raw if str(x).lstrip("-").isdigit() and int(x) > 0]
    if isinstance(raw, str) and raw.strip():
        try:
            arr = json.loads(raw)
            if isinstance(arr, list):
                return [int(x) for x in arr if str(x).lstrip("-").isdigit() and int(x) > 0]
        except Exception:
            pass
    return []


class _TTLCache:
    def __init__(self, ttl_seconds: int = 600, max_entries: int = 256) -> None:
        self._ttl = ttl_seconds
        self._max = max_entries
        self._data: dict[str, tuple[float, Any]] = {}
        self._lock = threading.Lock()

    def get(self, key: str) -> Any | None:
        now = time.monotonic()
        with self._lock:
            entry = self._data.get(key)
            if entry is None:
                return None
            expires_at, value = entry
            if now >= expires_at:
                self._data.pop(key, None)
                return None
            return value

    def set(self, key: str, value: Any) -> None:
        now = time.monotonic()
        with self._lock:
            if len(self._data) >= self._max:
                oldest_key = min(self._data, key=lambda k: self._data[k][0])
                self._data.pop(oldest_key, None)
            self._data[key] = (now + self._ttl, value)


class ArenaWebService:
    """Read-only analytical & live-review service backed by in-memory DuckDB over Silver Parquets."""

    def __init__(
        self,
        settings: Settings,
        riot_client_factory: Any | None = None,
    ) -> None:
        self.settings = settings
        self._riot_client_factory = riot_client_factory
        self._lock = threading.RLock()
        self._conn = duckdb.connect(":memory:")
        self._conn.execute("SET memory_limit='128MB';")
        self._conn.execute("SET threads=1;")
        self._conn.execute("SET preserve_insertion_order=false;")
        self._views: set[str] = set()
        self._advisors: dict[str, Any] = {}
        self._anvil_advisors: dict[str, Any] = {}
        self._champ_i18n_cache: dict[str, dict[int, dict[str, Any]]] = {}
        self._player_cache = _TTLCache(ttl_seconds=settings.web.player_cache_ttl_seconds)
        self._live_match_cache = _TTLCache(
            ttl_seconds=max(settings.web.player_cache_ttl_seconds, 1800),
            max_entries=512,
        )
        self.reload_views()

    def is_local_anvil_enabled(self) -> bool:
        """Strictly opt-in gate for local private Stat Anvil Lab (always False on public site)."""
        if self.settings.web.enable_local_anvil:
            return True
        return os.getenv("LOL_ENABLE_LOCAL_ANVIL", "").strip().lower() in ("1", "true", "yes")

    def _get_champ_i18n(self, patch: str | None = None) -> dict[int, dict[str, Any]]:
        resolved = self._resolve_static_patch(patch)
        with self._lock:
            if resolved in self._champ_i18n_cache:
                return self._champ_i18n_cache[resolved]
        out: dict[int, dict[str, Any]] = {}
        if "dim_champions" in self._views:
            for r in self._query_dicts(
                "SELECT * FROM dim_champions WHERE patch = ?", [resolved]
            ):
                cid = int(r["champion_id"])
                name_zh = str(r.get("name_zh") or "")
                name_en = str(r.get("name_en") or r.get("champion_key") or name_zh or cid)
                name_ko = str(r.get("name_ko") or name_en)
                out[cid] = {
                    "champion_id": cid,
                    "champion_key": str(r.get("champion_key") or ""),
                    "name_zh": name_zh or name_en,
                    "title_zh": str(r.get("title_zh") or ""),
                    "name_en": name_en,
                    "title_en": str(r.get("title_en") or ""),
                    "name_ko": name_ko,
                    "title_ko": str(r.get("title_ko") or ""),
                    "partype": str(r.get("partype") or ""),
                    "hp": float(r.get("hp") or 0.0),
                    "hp_per_level": float(r.get("hp_per_level") or 0.0),
                    "armor": float(r.get("armor") or 0.0),
                    "spellblock": float(r.get("spellblock") or 0.0),
                    "attack_damage": float(r.get("attack_damage") or 0.0),
                    "attack_range": float(r.get("attack_range") or 0.0),
                    "move_speed": float(r.get("move_speed") or 0.0),
                }
        with self._lock:
            self._champ_i18n_cache[resolved] = out
        return out

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def reload_views(self) -> list[str]:
        """Register in-memory views over Silver Parquet files (no lock conflict with crawler)."""
        with self._lock:
            registered: set[str] = set()
            for tbl in SILVER_WEB_TABLES:
                tbl_dir = self.settings.silver_dir_path / tbl
                if not tbl_dir.exists() or not any(tbl_dir.rglob("*.parquet")):
                    continue
                glob_expr = (tbl_dir / "**" / "*.parquet").as_posix()
                self._conn.execute(
                    f"""
                    CREATE OR REPLACE VIEW {tbl} AS
                    SELECT * FROM read_parquet('{glob_expr}', hive_partitioning = true, union_by_name = true)
                    """
                )
                registered.add(tbl)
            self._views = registered
            self._champ_i18n_cache.clear()
            return sorted(registered)

    def _query_dicts(self, sql: str, params: list[Any] | None = None) -> list[dict[str, Any]]:
        with self._lock:
            cur = self._conn.execute(sql, params or [])
            cols = [desc[0] for desc in (cur.description or [])]
            return [dict(zip(cols, row, strict=False)) for row in cur.fetchall()]

    def _list_patches(self) -> tuple[list[str], list[str]]:
        match_patches: list[str] = []
        static_patches: list[str] = []
        if "fact_arena_matches" in self._views:
            rows = self._query_dicts(
                "SELECT DISTINCT patch FROM fact_arena_matches ORDER BY patch DESC"
            )
            match_patches = [str(r["patch"]) for r in rows]
        if "dim_champions" in self._views:
            rows = self._query_dicts("SELECT DISTINCT patch FROM dim_champions ORDER BY patch DESC")
            static_patches = [str(r["patch"]) for r in rows]
        return match_patches, static_patches

    def _resolve_static_patch(self, preferred_patch: str | None) -> str:
        match_patches, static_patches = self._list_patches()
        if preferred_patch and preferred_patch in static_patches:
            return preferred_patch
        if match_patches and match_patches[0] in static_patches:
            return match_patches[0]
        if static_patches:
            return static_patches[0]
        return preferred_patch or "16.23"

    def _load_static_lookups(
        self, patch: str
    ) -> tuple[str, dict[int, dict[str, Any]], dict[int, dict[str, Any]], dict[int, dict[str, Any]]]:
        resolved_patch = self._resolve_static_patch(patch)
        dd_ver = _read_ddragon_version_for_patch(self.settings, resolved_patch)
        champs: dict[int, dict[str, Any]] = {}
        augs: dict[int, dict[str, Any]] = {}
        items: dict[int, dict[str, Any]] = {}

        if "dim_champions" in self._views:
            for cid, info in self._get_champ_i18n(resolved_patch).items():
                champs[cid] = {
                    "champion_id": cid,
                    "champion_key": info["champion_key"],
                    "name_zh": info["name_zh"],
                    "title_zh": info["title_zh"],
                    "name_en": info["name_en"],
                    "title_en": info["title_en"],
                    "name_ko": info["name_ko"],
                    "title_ko": info["title_ko"],
                    "icon_url": build_champion_icon_url(dd_ver, info["champion_key"]),
                }

        if "dim_augments" in self._views:
            for r in self._query_dicts(
                "SELECT * FROM dim_augments WHERE patch = ?",
                [resolved_patch],
            ):
                aid = int(r["augment_id"])
                name_zh = str(r.get("name_zh") or r.get("name_en") or aid)
                name_en = str(r.get("name_en") or name_zh)
                name_ko = str(r.get("name_ko") or name_en)
                rarity = str(r.get("rarity") or "unknown")
                desc_zh = str(r.get("desc_zh") or "")
                desc_en = str(r.get("desc_en") or desc_zh)
                desc_ko = str(r.get("desc_ko") or desc_en)
                augs[aid] = {
                    "augment_id": aid,
                    "name_zh": name_zh,
                    "name_en": name_en,
                    "name_ko": name_ko,
                    "rarity": rarity,
                    "rarity_zh": str(r.get("rarity_zh") or rarity),
                    "rarity_en": str(r.get("rarity_en") or rarity),
                    "rarity_ko": str(r.get("rarity_ko") or rarity),
                    "desc_zh": desc_zh,
                    "desc_en": desc_en,
                    "desc_ko": desc_ko,
                    "rich_zh": str(r.get("rich_zh") or desc_zh),
                    "rich_en": str(r.get("rich_en") or desc_en),
                    "rich_ko": str(r.get("rich_ko") or desc_ko),
                    "icon_url": build_cdragon_asset_url(r.get("icon_small") or r.get("icon_large")),
                }

        if "dim_items" in self._views:
            for r in self._query_dicts(
                "SELECT * FROM dim_items WHERE patch = ?",
                [resolved_patch],
            ):
                iid = int(r["item_id"])
                icon = build_cdragon_asset_url(r.get("icon_path"))
                if not icon and r.get("icon_path"):
                    icon = f"{DDRAGON_BASE}/cdn/{dd_ver}/img/item/{r['icon_path']}"
                name_zh = str(r.get("name_zh") or r.get("name_en") or iid)
                name_en = str(r.get("name_en") or name_zh)
                name_ko = str(r.get("name_ko") or name_en)
                desc_zh = str(r.get("description_plain") or "")
                desc_en = str(r.get("desc_plain_en") or desc_zh)
                desc_ko = str(r.get("desc_plain_ko") or desc_en)
                items[iid] = {
                    "item_id": iid,
                    "name_zh": name_zh,
                    "name_en": name_en,
                    "name_ko": name_ko,
                    "item_category": str(r.get("item_category") or "standard"),
                    "price_total": int(r.get("price_total") or 0),
                    "description_plain": desc_zh,
                    "desc_en": desc_en,
                    "desc_ko": desc_ko,
                    "rich_zh": str(r.get("rich_zh") or desc_zh),
                    "rich_en": str(r.get("rich_en") or desc_en),
                    "rich_ko": str(r.get("rich_ko") or desc_ko),
                    "icon_url": icon,
                }

        return dd_ver, champs, augs, items

    # --- Public Compliant Read Methods ---

    def get_health(self) -> dict[str, Any]:
        match_patches, static_patches = self._list_patches()
        total_matches = 0
        if "fact_arena_matches" in self._views:
            rows = self._query_dicts("SELECT COUNT(*) AS cnt FROM fact_arena_matches")
            total_matches = int(rows[0]["cnt"]) if rows else 0
        return {
            "status": "ok",
            "app_name": self.settings.web.app_name,
            "match_patches": match_patches,
            "static_patches": static_patches,
            "matches_indexed": total_matches,
            "riot_api_configured": self.settings.try_load_api_key() is not None,
            "riot_txt_configured": self.settings.load_riot_txt() is not None,
        }

    def get_overview(self, *, lang: str = "en") -> dict[str, Any]:
        lcode = _norm_web_lang(lang)
        match_patches, static_patches = self._list_patches()
        default_patch = (
            match_patches[0] if match_patches else (static_patches[0] if static_patches else "")
        )
        dd_ver = _read_ddragon_version_for_patch(self.settings, default_patch or "16.23")

        totals = {
            "total_matches": 0,
            "valid_matches": 0,
            "unique_players": 0,
            "champions_cataloged": 0,
            "augments_cataloged": 0,
            "arena_items_cataloged": 0,
        }
        patch_breakdown: list[dict[str, Any]] = []
        available_queues: list[dict[str, Any]] = []
        sample_players: list[dict[str, Any]] = []

        if "fact_arena_matches" in self._views:
            patch_breakdown = self._query_dicts(
                """
                SELECT
                    patch,
                    queue_id,
                    platform,
                    MAX(team_size) AS team_size,
                    COUNT(*) AS total_matches,
                    SUM(CASE WHEN is_valid_match THEN 1 ELSE 0 END) AS valid_matches,
                    ROUND(AVG(game_duration_sec) / 60.0, 1) AS avg_duration_min
                FROM fact_arena_matches
                GROUP BY patch, queue_id, platform
                ORDER BY patch DESC, queue_id DESC, total_matches DESC
                """
            )
            totals["total_matches"] = sum(int(r["total_matches"]) for r in patch_breakdown)
            totals["valid_matches"] = sum(int(r["valid_matches"]) for r in patch_breakdown)

            q_rows = self._query_dicts(
                """
                SELECT
                    queue_id,
                    MAX(team_size) AS team_size,
                    COUNT(*) AS total_matches
                FROM fact_arena_matches
                GROUP BY queue_id
                ORDER BY queue_id DESC
                """
            )
            for qr in q_rows:
                qid = int(qr["queue_id"])
                available_queues.append(
                    {
                        "queue_id": qid,
                        "team_size": int(qr["team_size"] or 3),
                        "label": _queue_label(qid, lcode),
                        "label_en": _queue_label(qid, "en"),
                        "label_zh": _queue_label(qid, "zh"),
                        "label_ko": _queue_label(qid, "ko"),
                        "total_matches": int(qr["total_matches"]),
                    }
                )

        if "fact_arena_participants" in self._views:
            p_cnt = self._query_dicts(
                "SELECT COUNT(DISTINCT puuid) AS cnt FROM fact_arena_participants WHERE puuid != ''"
            )
            totals["unique_players"] = int(p_cnt[0]["cnt"]) if p_cnt else 0
            sample_players = self._query_dicts(
                """
                SELECT
                    riot_id,
                    platform,
                    MAX(team_size) AS team_size,
                    COUNT(*) AS games,
                    ROUND(AVG(placement), 2) AS avg_placement
                FROM fact_arena_participants
                WHERE riot_id LIKE '%#%'
                GROUP BY riot_id, platform
                ORDER BY MAX(team_size) DESC, games DESC, avg_placement ASC
                LIMIT 8
                """
            )

        static_ref_patch = self._resolve_static_patch(default_patch)
        if "dim_champions" in self._views:
            r = self._query_dicts(
                "SELECT COUNT(*) AS cnt FROM dim_champions WHERE patch = ?", [static_ref_patch]
            )
            totals["champions_cataloged"] = int(r[0]["cnt"]) if r else 0
        if "dim_augments" in self._views:
            r = self._query_dicts(
                "SELECT COUNT(*) AS cnt FROM dim_augments WHERE patch = ? AND in_arena_core = TRUE",
                [static_ref_patch],
            )
            totals["augments_cataloged"] = int(r[0]["cnt"]) if r else 0
        if "dim_items" in self._views:
            r = self._query_dicts(
                "SELECT COUNT(*) AS cnt FROM dim_items WHERE patch = ? AND is_arena_item = TRUE",
                [static_ref_patch],
            )
            totals["arena_items_cataloged"] = int(r[0]["cnt"]) if r else 0

        default_queue_id = available_queues[0]["queue_id"] if available_queues else 1750
        return {
            "app_name": self.settings.web.app_name,
            "default_patch": default_patch,
            "default_queue_id": default_queue_id,
            "match_patches": match_patches,
            "static_patches": static_patches,
            "available_queues": available_queues,
            "ddragon_version": dd_ver,
            "platforms": sorted(PLATFORM_TO_REGIONAL.keys()),
            "riot_api_configured": self.settings.try_load_api_key() is not None,
            "local_anvil_enabled": self.is_local_anvil_enabled(),
            "totals": totals,
            "patch_breakdown": patch_breakdown,
            "sample_players": sample_players,
        }

    def get_champion_stats(
        self,
        *,
        patch: str | None = None,
        queue_id: int | None = None,
        min_games: int = 1,
        search: str = "",
        sort_by: str = "avg_placement",
        limit: int = 200,
    ) -> dict[str, Any]:
        if not {"fact_arena_matches", "fact_arena_participants"}.issubset(self._views):
            return {"patch": patch or "", "queue_id": queue_id, "team_size": 3, "total_matches": 0, "items": []}

        match_patches, _ = self._list_patches()
        selected_patch = patch or (match_patches[0] if match_patches else "")
        dd_ver = _read_ddragon_version_for_patch(self.settings, selected_patch or "16.23")

        m_clauses = ["is_valid_match = TRUE"]
        m_params: list[Any] = []
        if selected_patch:
            m_clauses.append("patch = ?")
            m_params.append(selected_patch)
        if queue_id is not None:
            m_clauses.append("queue_id = ?")
            m_params.append(queue_id)

        meta_rows = self._query_dicts(
            f"SELECT COUNT(*) AS cnt, COALESCE(MAX(team_size), 3) AS team_size, COALESCE(MAX(top_half_cutoff), 3) AS cutoff FROM fact_arena_matches WHERE {' AND '.join(m_clauses)}",
            m_params,
        )
        total_matches = int(meta_rows[0]["cnt"]) if meta_rows else 0
        team_size = int(meta_rows[0]["team_size"]) if meta_rows else 3
        top_half_cutoff = int(meta_rows[0]["cutoff"]) if meta_rows else 3

        p_clauses = ["m.is_valid_match = TRUE", "p.placement > 0"]
        p_params: list[Any] = []
        if selected_patch:
            p_clauses.append("p.patch = ?")
            p_params.append(selected_patch)
        if queue_id is not None:
            p_clauses.append("p.queue_id = ?")
            p_params.append(queue_id)

        champ_join = (
            "LEFT JOIN dim_champions dc ON p.patch = dc.patch AND p.champion_id = dc.champion_id"
            if "dim_champions" in self._views
            else ""
        )

        b_clauses = ["m.is_valid_match = TRUE"]
        b_params: list[Any] = []
        if selected_patch:
            b_clauses.append("b.patch = ?")
            b_params.append(selected_patch)
        if queue_id is not None:
            b_clauses.append("b.queue_id = ?")
            b_params.append(queue_id)

        ban_cte = (
            f"""
            ban_agg AS (
                SELECT
                    b.champion_id,
                    COUNT(DISTINCT b.match_id) AS matches_banned,
                    COUNT(*) AS ban_votes
                FROM fact_arena_bans b
                INNER JOIN fact_arena_matches m ON b.match_id = m.match_id
                WHERE {' AND '.join(b_clauses)}
                GROUP BY b.champion_id
            ),
            """
            if "fact_arena_bans" in self._views
            else "ban_agg AS (SELECT CAST(NULL AS INTEGER) AS champion_id, 0 AS matches_banned, 0 AS ban_votes WHERE FALSE),"
        )
        sql_params = (b_params if "fact_arena_bans" in self._views else []) + p_params

        sort_map = {
            "avg_placement": "avg_placement ASC, games DESC",
            "win_rate": "win_rate DESC, games DESC",
            "top4_rate": "win_rate DESC, games DESC",
            "top1_rate": "top1_rate DESC, games DESC",
            "games": "games DESC, avg_placement ASC",
            "ban_rate": "ban_rate DESC, games DESC",
            "avg_damage": "avg_damage DESC, games DESC",
            "avg_dpm": "avg_dpm DESC, games DESC",
        }
        order_clause = sort_map.get(sort_by, sort_map["avg_placement"])

        name_zh_expr = (
            "COALESCE(dc.name_zh, p.champion_name)"
            if "dim_champions" in self._views
            else "p.champion_name"
        )
        name_en_expr = (
            "COALESCE(dc.name_en, p.champion_name)"
            if "dim_champions" in self._views
            else "p.champion_name"
        )
        key_expr = (
            "COALESCE(dc.champion_key, p.champion_name)"
            if "dim_champions" in self._views
            else "p.champion_name"
        )

        rows = self._query_dicts(
            f"""
            WITH {ban_cte}
            champ_agg AS (
                SELECT
                    p.champion_id,
                    ANY_VALUE({key_expr}) AS champion_key,
                    ANY_VALUE({name_zh_expr}) AS name_zh,
                    ANY_VALUE({name_en_expr}) AS name_en,
                    COUNT(*) AS games,
                    ROUND(AVG(p.placement), 2) AS avg_placement,
                    ROUND(AVG(CASE WHEN p.is_top1 THEN 1.0 ELSE 0.0 END), 4) AS top1_rate,
                    ROUND(AVG(CASE WHEN p.is_top_half THEN 1.0 ELSE 0.0 END), 4) AS win_rate,
                    ROUND(AVG(CASE WHEN p.is_top4 THEN 1.0 ELSE 0.0 END), 4) AS top4_rate,
                    ROUND(AVG(p.kills), 1) AS avg_kills,
                    ROUND(AVG(p.deaths), 1) AS avg_deaths,
                    ROUND(AVG(p.assists), 1) AS avg_assists,
                    ROUND(AVG(p.damage_to_champions), 0) AS avg_damage,
                    ROUND(AVG(p.damage_to_champions * 60.0 / NULLIF(p.time_played_sec, 0)), 0) AS avg_dpm,
                    ROUND(AVG(p.heals_on_teammates + p.shielded_on_teammates), 0) AS avg_heal_shield
                FROM fact_arena_participants p
                INNER JOIN fact_arena_matches m ON p.match_id = m.match_id
                {champ_join}
                WHERE {' AND '.join(p_clauses)}
                GROUP BY p.champion_id
            )
            SELECT
                c.*,
                COALESCE(b.matches_banned, 0) AS matches_banned,
                COALESCE(b.ban_votes, 0) AS ban_votes,
                ROUND(COALESCE(b.matches_banned, 0) * 1.0 / NULLIF({max(total_matches, 1)}, 0), 4) AS ban_rate
            FROM champ_agg c
            LEFT JOIN ban_agg b ON c.champion_id = b.champion_id
            WHERE c.games >= ?
            ORDER BY {order_clause}
            LIMIT ?
            """,
            [*sql_params, max(1, min_games), max(1, min(limit, 300))],
        )

        q = search.strip().lower()
        i18n_map = self._get_champ_i18n(selected_patch or "16.23")
        # Optionally enrich with realized 3x6 archetype & polymorphism entropy if Gold research exists
        adv_lookup: dict[int, dict[str, Any]] = {}
        adv = self._get_advisor(selected_patch or "16.23")
        if adv is not None:
            adv_lookup = adv.champions

        items: list[dict[str, Any]] = []
        for r in rows:
            cid = int(r["champion_id"])
            cinfo = adv_lookup.get(cid, {})
            ci18n = i18n_map.get(cid, {})
            title_zh = str(ci18n.get("title_zh") or cinfo.get("title_zh") or "")
            name_ko = str(ci18n.get("name_ko") or r["name_en"] or "")
            title_en = str(ci18n.get("title_en") or "")
            title_ko = str(ci18n.get("title_ko") or "")
            if (
                q
                and q not in str(r["name_zh"]).lower()
                and q not in str(r["name_en"]).lower()
                and q not in name_ko.lower()
                and q not in title_zh.lower()
                and q not in title_en.lower()
                and q not in title_ko.lower()
            ):
                continue
            r["icon_url"] = build_champion_icon_url(dd_ver, str(r["champion_key"]))
            r["title_zh"] = title_zh
            r["title_en"] = title_en
            r["name_ko"] = name_ko
            r["title_ko"] = title_ko
            r["top1_archetype"] = str(cinfo.get("top1_archetype") or "")
            r["official_subclass"] = str(cinfo.get("official_subclass") or "")
            r["polymorphism_entropy"] = (
                round(float(cinfo["polymorphism_entropy"]), 3)
                if "polymorphism_entropy" in cinfo
                else None
            )
            items.append(r)

        return {
            "patch": selected_patch,
            "queue_id": queue_id,
            "team_size": team_size,
            "top_half_cutoff": top_half_cutoff,
            "total_matches": total_matches,
            "items": items,
        }

    def get_duo_stats(
        self,
        *,
        patch: str | None = None,
        queue_id: int | None = None,
        min_games: int = 1,
        search: str = "",
        limit: int = 60,
    ) -> dict[str, Any]:
        """Teammate 2-champion synergy cores (exploded from 3-man squads in 3x6, or duos in 2x8)."""
        source_tbl = (
            "fact_arena_synergy_pairs"
            if "fact_arena_synergy_pairs" in self._views
            else "fact_arena_subteams"
        )
        if not {"fact_arena_matches", source_tbl}.issubset(self._views):
            return {"patch": patch or "", "queue_id": queue_id, "items": []}

        match_patches, _ = self._list_patches()
        selected_patch = patch or (match_patches[0] if match_patches else "")
        dd_ver = _read_ddragon_version_for_patch(self.settings, selected_patch or "16.23")

        clauses = ["m.is_valid_match = TRUE", "s.placement > 0"]
        params: list[Any] = []
        if selected_patch:
            clauses.append("s.patch = ?")
            params.append(selected_patch)
        if queue_id is not None:
            clauses.append("s.queue_id = ?")
            params.append(queue_id)

        key_col = "pair_key" if source_tbl == "fact_arena_synergy_pairs" else "duo_key"
        has_dim = "dim_champions" in self._views
        duo_join = (
            """
            LEFT JOIN dim_champions dc1 ON s.patch = dc1.patch AND s.champion_id_1 = dc1.champion_id
            LEFT JOIN dim_champions dc2 ON s.patch = dc2.patch AND s.champion_id_2 = dc2.champion_id
            """
            if has_dim
            else ""
        )
        rows = self._query_dicts(
            f"""
            SELECT
                s.{key_col} AS pair_key,
                s.champion_id_1,
                s.champion_id_2,
                MAX(s.team_size) AS team_size,
                ANY_VALUE({'COALESCE(dc1.champion_key, \'\')' if has_dim else '\'\''}) AS key_1,
                ANY_VALUE({'COALESCE(dc2.champion_key, \'\')' if has_dim else '\'\''}) AS key_2,
                ANY_VALUE({'COALESCE(dc1.name_zh, CAST(s.champion_id_1 AS VARCHAR))' if has_dim else 'CAST(s.champion_id_1 AS VARCHAR)'}) AS champ_1_zh,
                ANY_VALUE({'COALESCE(dc2.name_zh, CAST(s.champion_id_2 AS VARCHAR))' if has_dim else 'CAST(s.champion_id_2 AS VARCHAR)'}) AS champ_2_zh,
                ANY_VALUE({'COALESCE(dc1.name_en, \'\')' if has_dim else '\'\''}) AS champ_1_en,
                ANY_VALUE({'COALESCE(dc2.name_en, \'\')' if has_dim else '\'\''}) AS champ_2_en,
                COUNT(*) AS games,
                ROUND(AVG(s.placement), 2) AS avg_placement,
                ROUND(AVG(CASE WHEN s.is_top1 THEN 1.0 ELSE 0.0 END), 4) AS top1_rate,
                ROUND(AVG(CASE WHEN s.is_top_half THEN 1.0 ELSE 0.0 END), 4) AS win_rate,
                ROUND(AVG(CASE WHEN s.is_top4 THEN 1.0 ELSE 0.0 END), 4) AS top4_rate,
                ROUND(AVG(s.team_damage_to_champions), 0) AS avg_team_damage
            FROM {source_tbl} s
            INNER JOIN fact_arena_matches m ON s.match_id = m.match_id
            {duo_join}
            WHERE {' AND '.join(clauses)}
            GROUP BY s.{key_col}, s.champion_id_1, s.champion_id_2
            HAVING COUNT(*) >= ?
            ORDER BY games DESC, avg_placement ASC
            LIMIT ?
            """,
            [*params, max(1, min_games), max(1, min(limit, 200))],
        )

        q = search.strip().lower()
        i18n_map = self._get_champ_i18n(selected_patch or "16.23")
        items: list[dict[str, Any]] = []
        for r in rows:
            c1 = i18n_map.get(int(r["champion_id_1"]), {})
            c2 = i18n_map.get(int(r["champion_id_2"]), {})
            r["champ_1_ko"] = str(c1.get("name_ko") or r["champ_1_en"] or "")
            r["champ_2_ko"] = str(c2.get("name_ko") or r["champ_2_en"] or "")
            haystack = (
                f"{r['champ_1_zh']} {r['champ_2_zh']} {r['champ_1_en']} {r['champ_2_en']} "
                f"{r['champ_1_ko']} {r['champ_2_ko']}"
            ).lower()
            if q and q not in haystack:
                continue
            r["icon_1_url"] = build_champion_icon_url(dd_ver, str(r["key_1"]))
            r["icon_2_url"] = build_champion_icon_url(dd_ver, str(r["key_2"]))
            items.append(r)

        return {"patch": selected_patch, "queue_id": queue_id, "items": items}

    def get_comp_stats(
        self,
        *,
        patch: str | None = None,
        queue_id: int | None = None,
        team_size: int | None = None,
        min_games: int = 1,
        search: str = "",
        limit: int = 60,
    ) -> dict[str, Any]:
        """Full 3-champion squad (or legacy 2-champion duo) team composition stats."""
        if not {"fact_arena_matches", "fact_arena_subteams"}.issubset(self._views):
            return {"patch": patch or "", "queue_id": queue_id, "items": []}

        match_patches, _ = self._list_patches()
        selected_patch = patch or (match_patches[0] if match_patches else "")
        dd_ver = _read_ddragon_version_for_patch(self.settings, selected_patch or "16.23")

        clauses = ["m.is_valid_match = TRUE", "s.placement > 0"]
        params: list[Any] = []
        if selected_patch:
            clauses.append("s.patch = ?")
            params.append(selected_patch)
        if queue_id is not None:
            clauses.append("s.queue_id = ?")
            params.append(queue_id)
        if team_size is not None:
            clauses.append("s.team_size = ?")
            params.append(team_size)

        has_dim = "dim_champions" in self._views
        comp_join = (
            """
            LEFT JOIN dim_champions dc1 ON s.patch = dc1.patch AND s.champion_id_1 = dc1.champion_id
            LEFT JOIN dim_champions dc2 ON s.patch = dc2.patch AND s.champion_id_2 = dc2.champion_id
            LEFT JOIN dim_champions dc3 ON s.patch = dc3.patch AND s.champion_id_3 = dc3.champion_id
            """
            if has_dim
            else ""
        )
        rows = self._query_dicts(
            f"""
            SELECT
                s.comp_key,
                s.team_size,
                s.champion_id_1,
                s.champion_id_2,
                s.champion_id_3,
                ANY_VALUE({'COALESCE(dc1.champion_key, \'\')' if has_dim else '\'\''}) AS key_1,
                ANY_VALUE({'COALESCE(dc2.champion_key, \'\')' if has_dim else '\'\''}) AS key_2,
                ANY_VALUE({'COALESCE(dc3.champion_key, \'\')' if has_dim else '\'\''}) AS key_3,
                ANY_VALUE({'COALESCE(dc1.name_zh, CAST(s.champion_id_1 AS VARCHAR))' if has_dim else 'CAST(s.champion_id_1 AS VARCHAR)'}) AS champ_1_zh,
                ANY_VALUE({'COALESCE(dc2.name_zh, CAST(s.champion_id_2 AS VARCHAR))' if has_dim else 'CAST(s.champion_id_2 AS VARCHAR)'}) AS champ_2_zh,
                ANY_VALUE({'CASE WHEN s.champion_id_3 > 0 THEN COALESCE(dc3.name_zh, CAST(s.champion_id_3 AS VARCHAR)) ELSE \'\' END' if has_dim else 'CASE WHEN s.champion_id_3 > 0 THEN CAST(s.champion_id_3 AS VARCHAR) ELSE \'\' END'}) AS champ_3_zh,
                ANY_VALUE({'COALESCE(dc1.name_en, \'\')' if has_dim else '\'\''}) AS champ_1_en,
                ANY_VALUE({'COALESCE(dc2.name_en, \'\')' if has_dim else '\'\''}) AS champ_2_en,
                ANY_VALUE({'COALESCE(dc3.name_en, \'\')' if has_dim else '\'\''}) AS champ_3_en,
                COUNT(*) AS games,
                ROUND(AVG(s.placement), 2) AS avg_placement,
                ROUND(AVG(CASE WHEN s.is_top1 THEN 1.0 ELSE 0.0 END), 4) AS top1_rate,
                ROUND(AVG(CASE WHEN s.is_top_half THEN 1.0 ELSE 0.0 END), 4) AS win_rate,
                ROUND(AVG(s.team_damage_to_champions), 0) AS avg_team_damage
            FROM fact_arena_subteams s
            INNER JOIN fact_arena_matches m ON s.match_id = m.match_id
            {comp_join}
            WHERE {' AND '.join(clauses)}
            GROUP BY s.comp_key, s.team_size, s.champion_id_1, s.champion_id_2, s.champion_id_3
            HAVING COUNT(*) >= ?
            ORDER BY games DESC, avg_placement ASC
            LIMIT ?
            """,
            [*params, max(1, min_games), max(1, min(limit, 200))],
        )

        q = search.strip().lower()
        i18n_map = self._get_champ_i18n(selected_patch or "16.23")
        items: list[dict[str, Any]] = []
        for r in rows:
            cid1 = int(r["champion_id_1"])
            cid2 = int(r["champion_id_2"])
            cid3 = int(r["champion_id_3"] or 0)
            c1, c2, c3 = i18n_map.get(cid1, {}), i18n_map.get(cid2, {}), i18n_map.get(cid3, {})
            haystack = (
                f"{r['champ_1_zh']} {r['champ_2_zh']} {r['champ_3_zh']} "
                f"{r['champ_1_en']} {r['champ_2_en']} {r['champ_3_en']} "
                f"{c1.get('name_ko', '')} {c2.get('name_ko', '')} {c3.get('name_ko', '')}"
            ).lower()
            if q and q not in haystack:
                continue
            members = [
                {
                    "champion_id": cid1,
                    "name_zh": r["champ_1_zh"],
                    "name_en": r["champ_1_en"] or c1.get("name_en", str(cid1)),
                    "name_ko": c1.get("name_ko") or r["champ_1_en"] or str(cid1),
                    "icon_url": build_champion_icon_url(dd_ver, str(r["key_1"])),
                },
                {
                    "champion_id": cid2,
                    "name_zh": r["champ_2_zh"],
                    "name_en": r["champ_2_en"] or c2.get("name_en", str(cid2)),
                    "name_ko": c2.get("name_ko") or r["champ_2_en"] or str(cid2),
                    "icon_url": build_champion_icon_url(dd_ver, str(r["key_2"])),
                },
            ]
            if cid3 > 0:
                members.append(
                    {
                        "champion_id": cid3,
                        "name_zh": r["champ_3_zh"],
                        "name_en": r["champ_3_en"] or c3.get("name_en", str(cid3)),
                        "name_ko": c3.get("name_ko") or r["champ_3_en"] or str(cid3),
                        "icon_url": build_champion_icon_url(dd_ver, str(r["key_3"])),
                    }
                )
            items.append(
                {
                    "comp_key": r["comp_key"],
                    "team_size": int(r["team_size"]),
                    "members": members,
                    "games": int(r["games"]),
                    "avg_placement": float(r["avg_placement"]),
                    "top1_rate": float(r["top1_rate"]),
                    "win_rate": float(r["win_rate"]),
                    "avg_team_damage": float(r["avg_team_damage"] or 0),
                }
            )

        return {"patch": selected_patch, "queue_id": queue_id, "items": items}

    def get_codex_augments(
        self,
        *,
        patch: str | None = None,
        rarity: str = "",
        arena_only: bool = True,
        search: str = "",
    ) -> dict[str, Any]:
        """Pure Encyclopedia endpoint for Arena Augments — STRICTLY NO winrate/placement metrics."""
        if "dim_augments" not in self._views:
            return {"patch": patch or "", "items": []}

        resolved_patch = self._resolve_static_patch(patch)
        clauses = ["patch = ?"]
        params: list[Any] = [resolved_patch]
        if arena_only:
            clauses.append("in_arena_core = TRUE")
        if rarity:
            clauses.append("rarity = ?")
            params.append(rarity)

        rows = self._query_dicts(
            f"""
            SELECT *
            FROM dim_augments
            WHERE {' AND '.join(clauses)}
            ORDER BY
                CASE rarity
                    WHEN 'kPrismatic' THEN 1
                    WHEN 'kGold' THEN 2
                    WHEN 'kSilver' THEN 3
                    ELSE 4
                END,
                name_en ASC,
                name_zh ASC
            """,
            params,
        )

        q = search.strip().lower()
        items: list[dict[str, Any]] = []
        for r in rows:
            name_zh = str(r.get("name_zh") or "")
            name_en = str(r.get("name_en") or name_zh)
            name_ko = str(r.get("name_ko") or name_en)
            desc_zh = str(r.get("desc_zh") or "")
            desc_en = str(r.get("desc_en") or desc_zh)
            desc_ko = str(r.get("desc_ko") or desc_en)
            haystack = (
                f"{name_zh} {name_en} {name_ko} {desc_zh} {desc_en} {desc_ko} {r.get('api_name', '')}"
            ).lower()
            if q and q not in haystack:
                continue
            rarity = str(r.get("rarity") or "unknown")
            items.append(
                {
                    "augment_id": int(r["augment_id"]),
                    "name_zh": name_zh,
                    "name_en": name_en,
                    "name_ko": name_ko,
                    "rarity": rarity,
                    "rarity_zh": str(r.get("rarity_zh") or rarity),
                    "rarity_en": str(r.get("rarity_en") or rarity),
                    "rarity_ko": str(r.get("rarity_ko") or rarity),
                    "in_arena_core": bool(r.get("in_arena_core")),
                    "desc_zh": desc_zh,
                    "desc_en": desc_en,
                    "desc_ko": desc_ko,
                    "rich_zh": str(r.get("rich_zh") or desc_zh),
                    "rich_en": str(r.get("rich_en") or desc_en),
                    "rich_ko": str(r.get("rich_ko") or desc_ko),
                    "icon_url": build_cdragon_asset_url(r.get("icon_small") or r.get("icon_large")),
                }
            )
        return {"patch": resolved_patch, "items": items}

    def get_codex_items(
        self,
        *,
        patch: str | None = None,
        category: str = "prismatic",
        search: str = "",
    ) -> dict[str, Any]:
        """Pure Encyclopedia endpoint for Arena Items — STRICTLY NO winrate/placement metrics."""
        if "dim_items" not in self._views:
            return {"patch": patch or "", "items": []}

        resolved_patch = self._resolve_static_patch(patch)
        dd_ver = _read_ddragon_version_for_patch(self.settings, resolved_patch)
        clauses = ["patch = ?"]
        params: list[Any] = [resolved_patch]
        if category == "all_arena":
            clauses.append("is_arena_item = TRUE")
        elif category and category != "all":
            clauses.append("item_category = ?")
            params.append(category)

        rows = self._query_dicts(
            f"""
            SELECT *
            FROM dim_items
            WHERE {' AND '.join(clauses)}
            ORDER BY price_total DESC, item_id ASC
            """,
            params,
        )

        q = search.strip().lower()
        items: list[dict[str, Any]] = []
        for r in rows:
            name_zh = str(r.get("name_zh") or "")
            name_en = str(r.get("name_en") or name_zh)
            name_ko = str(r.get("name_ko") or name_en)
            desc_zh = str(r.get("description_plain") or "")
            desc_en = str(r.get("desc_plain_en") or desc_zh)
            desc_ko = str(r.get("desc_plain_ko") or desc_en)
            haystack = f"{name_zh} {name_en} {name_ko} {desc_zh} {desc_en} {desc_ko}".lower()
            if q and q not in haystack:
                continue
            icon = build_cdragon_asset_url(r.get("icon_path"))
            if not icon and r.get("icon_path"):
                icon = f"{DDRAGON_BASE}/cdn/{dd_ver}/img/item/{r['icon_path']}"
            items.append(
                {
                    "item_id": int(r["item_id"]),
                    "name_zh": name_zh,
                    "name_en": name_en,
                    "name_ko": name_ko,
                    "item_category": str(r.get("item_category") or "standard"),
                    "price_total": int(r.get("price_total") or 0),
                    "description_plain": desc_zh,
                    "desc_en": desc_en,
                    "desc_ko": desc_ko,
                    "rich_zh": str(r.get("rich_zh") or desc_zh),
                    "rich_en": str(r.get("rich_en") or desc_en),
                    "rich_ko": str(r.get("rich_ko") or desc_ko),
                    "icon_url": icon,
                }
            )
        return {"patch": resolved_patch, "items": items}

    # --- Personal Match Review (Local Silver + Optional Live Riot API with TTL Cache) ---

    def _enrich_participant(
        self,
        p: dict[str, Any],
        champs: dict[int, dict[str, Any]],
        augs: dict[int, dict[str, Any]],
        items: dict[int, dict[str, Any]],
        dd_ver: str,
    ) -> dict[str, Any]:
        cid = int(p["champion_id"])
        c_info = champs.get(cid, {})

        mate_cids = _parse_int_list_json(p.get("teammate_champion_ids_json"))
        if not mate_cids:
            fallback_pid = int(p.get("partner_champion_id") or 0)
            if fallback_pid > 0:
                mate_cids = [fallback_pid]

        teammates = []
        for mcid in mate_cids:
            m_info = champs.get(mcid, {})
            teammates.append(
                {
                    "champion_id": mcid,
                    "name_zh": m_info.get("name_zh") or str(mcid),
                    "name_en": m_info.get("name_en") or m_info.get("name_zh") or str(mcid),
                    "name_ko": m_info.get("name_ko") or m_info.get("name_en") or str(mcid),
                    "icon_url": m_info.get("icon_url", ""),
                }
            )

        aug_list = []
        for slot in range(1, 7):
            aid = int(p.get(f"augment_{slot}") or 0)
            if aid <= 0:
                continue
            a_info = augs.get(aid)
            aug_list.append(
                a_info
                or {
                    "augment_id": aid,
                    "name_zh": f"强化 #{aid}",
                    "name_en": f"Augment #{aid}",
                    "name_ko": f"증강 #{aid}",
                    "rarity": "unknown",
                    "rarity_zh": "未知",
                    "rarity_en": "Unknown",
                    "rarity_ko": "알 수 없음",
                    "desc_zh": "",
                    "desc_en": "",
                    "desc_ko": "",
                    "rich_zh": "",
                    "rich_en": "",
                    "rich_ko": "",
                    "icon_url": "",
                }
            )

        item_list = []
        for slot in range(6):
            iid = int(p.get(f"item_{slot}") or 0)
            if iid <= 0:
                continue
            i_info = items.get(iid)
            item_list.append(
                i_info
                or {
                    "item_id": iid,
                    "name_zh": f"装备 #{iid}",
                    "name_en": f"Item #{iid}",
                    "name_ko": f"아이템 #{iid}",
                    "item_category": "standard",
                    "price_total": 0,
                    "description_plain": "",
                    "desc_en": "",
                    "desc_ko": "",
                    "rich_zh": "",
                    "rich_en": "",
                    "rich_ko": "",
                    "icon_url": f"{DDRAGON_BASE}/cdn/{dd_ver}/img/item/{iid}.png",
                }
            )

        team_size = int(p.get("team_size") or (len(teammates) + 1) or 3)
        placement = int(p.get("placement") or 0)
        is_top_half = bool(
            p.get("is_top_half")
            if p.get("is_top_half") is not None
            else (1 <= placement <= (3 if team_size == 3 else 4))
        )

        return {
            "participant_id": int(p["participant_id"]),
            "riot_id": p.get("riot_id") or "Unknown",
            "champion_id": cid,
            "champion_name_zh": c_info.get("name_zh") or p.get("champion_name") or str(cid),
            "champion_name_en": c_info.get("name_en") or p.get("champion_name") or str(cid),
            "champion_name_ko": c_info.get("name_ko") or c_info.get("name_en") or p.get("champion_name") or str(cid),
            "champion_icon_url": c_info.get("icon_url")
            or build_champion_icon_url(dd_ver, str(p.get("champion_name", ""))),
            "team_size": team_size,
            "teammates": teammates,
            "partner_name_zh": " + ".join(t["name_zh"] for t in teammates),
            "partner_name_en": " + ".join(t["name_en"] for t in teammates),
            "partner_name_ko": " + ".join(t["name_ko"] for t in teammates),
            "subteam_id": int(p.get("subteam_id") or 0),
            "placement": placement,
            "is_top1": bool(p.get("is_top1")),
            "is_top_half": is_top_half,
            "is_top4": bool(p.get("is_top4")),
            "kills": int(p.get("kills") or 0),
            "deaths": int(p.get("deaths") or 0),
            "assists": int(p.get("assists") or 0),
            "damage_to_champions": int(p.get("damage_to_champions") or 0),
            "damage_taken": int(p.get("damage_taken") or 0),
            "total_heal": int(p.get("total_heal") or 0),
            "heals_on_teammates": int(p.get("heals_on_teammates") or 0),
            "shielded_on_teammates": int(p.get("shielded_on_teammates") or 0),
            "gold_earned": int(p.get("gold_earned") or 0),
            "time_played_sec": int(p.get("time_played_sec") or 0),
            "augments": aug_list,
            "items": item_list,
        }

    def _summarize_player_matches(
        self,
        riot_id: str,
        platform: str,
        source: str,
        matches: list[dict[str, Any]],
        notice: str = "",
    ) -> dict[str, Any]:
        total = len(matches)
        valid_placements = [m["player"]["placement"] for m in matches if m["player"]["placement"] > 0]
        avg_place = (
            round(sum(valid_placements) / len(valid_placements), 2) if valid_placements else 0.0
        )
        top1 = sum(1 for m in matches if m["player"]["is_top1"])
        wins = sum(1 for m in matches if m["player"]["is_top_half"])

        champ_counts: dict[str, dict[str, Any]] = {}
        for m in matches:
            p = m["player"]
            key = p["champion_name_zh"]
            entry = champ_counts.setdefault(
                key,
                {
                    "champion_name_zh": key,
                    "champion_name_en": p.get("champion_name_en", key),
                    "champion_name_ko": p.get("champion_name_ko", p.get("champion_name_en", key)),
                    "icon_url": p["champion_icon_url"],
                    "games": 0,
                    "placements": [],
                },
            )
            entry["games"] += 1
            if p["placement"] > 0:
                entry["placements"].append(p["placement"])

        recent_champions = sorted(
            [
                {
                    "champion_name_zh": v["champion_name_zh"],
                    "champion_name_en": v["champion_name_en"],
                    "champion_name_ko": v["champion_name_ko"],
                    "icon_url": v["icon_url"],
                    "games": v["games"],
                    "avg_placement": round(sum(v["placements"]) / len(v["placements"]), 2)
                    if v["placements"]
                    else 0.0,
                }
                for v in champ_counts.values()
            ],
            key=lambda x: (-x["games"], x["avg_placement"]),
        )[:5]

        return {
            "riot_id": riot_id,
            "platform": platform,
            "source": source,
            "notice": notice,
            "summary": {
                "games": total,
                "avg_placement": avg_place,
                "top1_count": top1,
                "win_count": wins,
                "win_rate": round(wins / total, 4) if total else 0.0,
                "top4_count": wins,
                "top4_rate": round(wins / total, 4) if total else 0.0,
                "recent_champions": recent_champions,
            },
            "matches": matches,
        }

    def _search_player_local(
        self, riot_id: str, platform: str, *, lang: str = "en"
    ) -> dict[str, Any] | None:
        if not {"fact_arena_matches", "fact_arena_participants"}.issubset(self._views):
            return None

        lcode = _norm_web_lang(lang)
        rows = self._query_dicts(
            """
            WITH matched AS (
                SELECT
                    match_id,
                    participant_id,
                    platform,
                    patch,
                    queue_id,
                    riot_id,
                    champion_id,
                    champion_name,
                    subteam_id,
                    team_size,
                    placement,
                    is_top1,
                    is_top_half,
                    is_top4,
                    partner_champion_id,
                    teammate_champion_ids_json,
                    kills,
                    deaths,
                    assists,
                    gold_earned,
                    damage_to_champions,
                    damage_taken,
                    total_heal,
                    heals_on_teammates,
                    shielded_on_teammates,
                    time_played_sec,
                    augment_1,
                    augment_2,
                    augment_3,
                    augment_4,
                    augment_5,
                    augment_6,
                    item_0,
                    item_1,
                    item_2,
                    item_3,
                    item_4,
                    item_5
                FROM fact_arena_participants
                WHERE LOWER(riot_id) = LOWER(?)
                  AND (? = '' OR LOWER(platform) = LOWER(?))
            )
            SELECT
                p.*,
                m.game_duration_sec,
                m.game_start_utc,
                m.participant_count,
                m.subteam_count,
                m.top_half_cutoff
            FROM matched p
            INNER JOIN fact_arena_matches m ON p.match_id = m.match_id
            ORDER BY m.game_creation_ms DESC
            LIMIT 20
            """,
            [riot_id.strip(), platform.strip(), platform.strip()],
        )
        if not rows:
            return None

        lookup_cache: dict[str, tuple[Any, ...]] = {}
        match_cards: list[dict[str, Any]] = []
        actual_riot_id = str(rows[0]["riot_id"])
        actual_platform = str(rows[0]["platform"])

        for r in rows:
            patch = str(r["patch"])
            if patch not in lookup_cache:
                lookup_cache[patch] = self._load_static_lookups(patch)
            dd_ver, champs, augs, items = lookup_cache[patch]
            enriched = self._enrich_participant(r, champs, augs, items, dd_ver)
            qid = int(r["queue_id"] or 1750)
            match_cards.append(
                {
                    "match_id": r["match_id"],
                    "patch": patch,
                    "queue_id": qid,
                    "queue_label": _queue_label(qid, lcode),
                    "game_duration_sec": int(r["game_duration_sec"] or 0),
                    "game_start_utc": r["game_start_utc"] or "",
                    "participant_count": int(r["participant_count"] or 18),
                    "subteam_count": int(r.get("subteam_count") or 6),
                    "team_size": enriched["team_size"],
                    "top_half_cutoff": int(r.get("top_half_cutoff") or 3),
                    "player": enriched,
                }
            )

        return self._summarize_player_matches(
            actual_riot_id,
            actual_platform,
            source="local_cache",
            matches=match_cards,
        )

    def _build_match_detail_from_parsed(
        self,
        match_row: dict[str, Any],
        ban_rows: list[dict[str, Any]],
        participant_rows: list[dict[str, Any]],
        *,
        lang: str = "en",
    ) -> dict[str, Any]:
        lcode = _norm_web_lang(lang)
        patch = str(match_row["patch"])
        dd_ver, champs, augs, items = self._load_static_lookups(patch)

        enriched_players = [
            self._enrich_participant(p, champs, augs, items, dd_ver) for p in participant_rows
        ]
        by_subteam: dict[int, list[dict[str, Any]]] = defaultdict(list)
        for ep in enriched_players:
            by_subteam[ep["subteam_id"]].append(ep)

        subteam_count = int(match_row.get("subteam_count") or len(by_subteam) or 6)
        team_size = int(match_row.get("team_size") or 3)
        top_half_cutoff = int(match_row.get("top_half_cutoff") or max(1, subteam_count // 2))

        subteams = []
        for st_id, members in by_subteam.items():
            place = members[0]["placement"] if members else 99
            subteams.append(
                {
                    "subteam_id": st_id,
                    "team_size": len(members),
                    "placement": place,
                    "is_top1": place == 1,
                    "is_top_half": 1 <= place <= top_half_cutoff,
                    "is_top4": 1 <= place <= 4,
                    "members": members,
                }
            )
        subteams.sort(key=lambda x: (x["placement"] if x["placement"] > 0 else 99, x["subteam_id"]))

        bans = []
        for b in ban_rows:
            cid = int(b["champion_id"])
            c_info = champs.get(cid, {})
            name_en = str(c_info.get("name_en") or c_info.get("name_zh") or cid)
            bans.append(
                {
                    "champion_id": cid,
                    "name_zh": str(c_info.get("name_zh") or name_en),
                    "name_en": name_en,
                    "name_ko": str(c_info.get("name_ko") or name_en),
                    "icon_url": c_info.get("icon_url", ""),
                }
            )

        qid = int(match_row["queue_id"] or 1750)
        return {
            "match_id": match_row["match_id"],
            "platform": match_row["platform"],
            "patch": patch,
            "queue_id": qid,
            "queue_label": _queue_label(qid, lcode),
            "game_duration_sec": int(match_row["game_duration_sec"] or 0),
            "game_start_utc": match_row.get("game_start_utc", ""),
            "participant_count": int(match_row.get("participant_count") or len(enriched_players)),
            "subteam_count": subteam_count,
            "team_size": team_size,
            "top_half_cutoff": top_half_cutoff,
            "bans": bans,
            "subteams": subteams,
        }

    def search_player_review(
        self,
        *,
        riot_id: str,
        platform: str = "kr",
        mode: str = "auto",
        lang: str = "en",
    ) -> dict[str, Any]:
        lcode = _norm_web_lang(lang)
        cleaned = riot_id.strip()
        if "#" not in cleaned:
            raise ValueError(_msg("invalid_riot_id", lcode))

        plat = platform.strip().lower()
        try:
            platform_to_regional(plat)
        except ValueError as exc:
            raise ValueError(_msg("invalid_platform", lcode, platform=platform)) from exc

        if mode == "local":
            local = self._search_player_local(cleaned, plat, lang=lcode)
            if local:
                return local
            return self._summarize_player_matches(
                cleaned,
                plat,
                source="local_cache",
                matches=[],
                notice=_msg("local_not_found", lcode),
            )

        cache_key = f"{plat}:{cleaned.lower()}:{lcode}"
        cached = self._player_cache.get(cache_key)
        if cached is not None:
            return cached

        api_key = self.settings.try_load_api_key()
        if not api_key and self._riot_client_factory is None:
            local = self._search_player_local(cleaned, plat, lang=lcode)
            if local:
                local["notice"] = _msg("no_key_local_hit", lcode)
                return local
            return self._summarize_player_matches(
                cleaned,
                plat,
                source="local_cache",
                matches=[],
                notice=_msg("no_key_no_local", lcode),
            )

        game_name, tag_line = cleaned.split("#", 1)
        try:
            client = (
                self._riot_client_factory()
                if self._riot_client_factory is not None
                else RiotClient.from_settings(self.settings)
            )
            with client:
                acc = client.get_account_by_riot_id(plat, game_name, tag_line)
                puuid = str(acc.get("puuid", ""))
                canonical_rid = f"{acc.get('gameName', game_name)}#{acc.get('tagLine', tag_line)}"
                if not puuid:
                    raise RiotNotFoundError(404, "PUUID missing", "account-v1")

                # Check primary 3x6 Arena queues first, falling back to Bravery 3x6 / legacy 2x8
                candidate_queues = list(
                    dict.fromkeys(
                        [
                            *self.settings.arena.queue_ids,
                            *self.settings.arena.review_fallback_queue_ids,
                        ]
                    )
                )
                mids: list[str] = []
                for qid in candidate_queues:
                    found = client.get_match_ids_by_puuid(
                        plat,
                        puuid,
                        queue=qid,
                        start=0,
                        count=self.settings.web.live_player_match_limit,
                    )
                    if found:
                        mids = found
                        break

                match_cards: list[dict[str, Any]] = []
                lookup_cache: dict[str, tuple[Any, ...]] = {}

                for mid in mids:
                    cached_detail = self._live_match_cache.get(mid)
                    if cached_detail is None:
                        payload = client.get_match(plat, mid)
                        m_row, b_rows, _, _, p_rows, _, _ = parse_arena_match(
                            payload,
                            min_valid_duration=self.settings.arena.min_valid_duration_seconds,
                        )
                        detail = self._build_match_detail_from_parsed(
                            m_row, b_rows, p_rows, lang=lcode
                        )
                        self._live_match_cache.set(mid, (detail, p_rows, m_row))
                        cached_detail = (detail, p_rows, m_row)

                    detail, p_rows, m_row = cached_detail
                    patch = str(m_row["patch"])
                    if patch not in lookup_cache:
                        lookup_cache[patch] = self._load_static_lookups(patch)
                    dd_ver, champs, augs, items = lookup_cache[patch]

                    target_p = next((x for x in p_rows if x.get("puuid") == puuid), None)
                    if target_p is None:
                        continue
                    enriched = self._enrich_participant(target_p, champs, augs, items, dd_ver)
                    qid = int(m_row["queue_id"] or 1750)
                    match_cards.append(
                        {
                            "match_id": mid,
                            "patch": patch,
                            "queue_id": qid,
                            "queue_label": _queue_label(qid, lcode),
                            "game_duration_sec": int(m_row["game_duration_sec"] or 0),
                            "game_start_utc": m_row.get("game_start_utc", ""),
                            "participant_count": int(m_row.get("participant_count") or 18),
                            "subteam_count": int(m_row.get("subteam_count") or 6),
                            "team_size": enriched["team_size"],
                            "top_half_cutoff": int(m_row.get("top_half_cutoff") or 3),
                            "player": enriched,
                        }
                    )

            result = self._summarize_player_matches(
                canonical_rid,
                plat,
                source="riot_live",
                matches=match_cards,
                notice="" if match_cards else _msg("live_no_matches", lcode),
            )
            self._player_cache.set(cache_key, result)
            return result

        except RiotNotFoundError:
            local = self._search_player_local(cleaned, plat, lang=lcode)
            if local:
                return local
            return self._summarize_player_matches(
                cleaned,
                plat,
                source="riot_live",
                matches=[],
                notice=_msg("live_not_found", lcode, riot_id=cleaned, platform=plat.upper()),
            )
        except (RiotAuthError, RiotAPIError) as exc:
            logger.warning("Live Riot API lookup failed for %s: %s", cleaned, exc)
            local = self._search_player_local(cleaned, plat, lang=lcode)
            if local:
                local["notice"] = _msg("live_error_local_hit", lcode)
                return local
            return self._summarize_player_matches(
                cleaned,
                plat,
                source="fallback",
                matches=[],
                notice=_msg("live_error_no_local", lcode),
            )

    def get_match_detail(self, match_id: str, *, lang: str = "en") -> dict[str, Any] | None:
        lcode = _norm_web_lang(lang)
        cached = self._live_match_cache.get(match_id)
        if cached is not None:
            detail = dict(cached[0])
            detail["queue_label"] = _queue_label(int(detail.get("queue_id") or 1750), lcode)
            return detail

        if not {"fact_arena_matches", "fact_arena_participants"}.issubset(self._views):
            return None

        m_rows = self._query_dicts(
            "SELECT * FROM fact_arena_matches WHERE match_id = ? LIMIT 1", [match_id]
        )
        if not m_rows:
            return None

        p_rows = self._query_dicts(
            """
            SELECT
                match_id,
                participant_id,
                platform,
                patch,
                queue_id,
                riot_id,
                champion_id,
                champion_name,
                subteam_id,
                team_size,
                placement,
                is_top1,
                is_top_half,
                is_top4,
                partner_champion_id,
                teammate_champion_ids_json,
                kills,
                deaths,
                assists,
                gold_earned,
                damage_to_champions,
                damage_taken,
                total_heal,
                heals_on_teammates,
                shielded_on_teammates,
                time_played_sec,
                augment_1,
                augment_2,
                augment_3,
                augment_4,
                augment_5,
                augment_6,
                item_0,
                item_1,
                item_2,
                item_3,
                item_4,
                item_5
            FROM fact_arena_participants
            WHERE match_id = ?
            ORDER BY placement ASC, subteam_id ASC
            """,
            [match_id],
        )
        b_rows = (
            self._query_dicts(
                "SELECT * FROM fact_arena_bans WHERE match_id = ? ORDER BY pick_turn ASC",
                [match_id],
            )
            if "fact_arena_bans" in self._views
            else []
        )
        return self._build_match_detail_from_parsed(m_rows[0], b_rows, p_rows, lang=lcode)

    # --- Phase 2B Compliant Research Endpoints (3-Man Squad Advisor & 173-Champ Taxonomy Atlas) ---
    # Strictly Riot-compliant: ZERO augment winrates, ZERO Arena-item winrates, ZERO Stat Anvil winrates.

    def _resolve_research_patch(self, preferred_patch: str | None) -> str:
        research_root = self.settings.gold_dir_path / "research"
        if preferred_patch and (research_root / f"patch={preferred_patch}").exists():
            return preferred_patch
        if research_root.exists():
            dirs = sorted(
                (p.name.split("patch=", 1)[1] for p in research_root.glob("patch=*") if p.is_dir()),
                reverse=True,
            )
            if dirs:
                return dirs[0]
        return preferred_patch or "16.23"

    def _get_advisor(self, patch: str | None = None) -> Any | None:
        resolved = self._resolve_research_patch(patch)
        with self._lock:
            if resolved in self._advisors:
                return self._advisors[resolved]
        model_path = self.settings.gold_dir_path / "research" / f"patch={resolved}" / "advisor_model.json"
        if not model_path.exists():
            return None
        try:
            from lol_analysis.research.advisor import ArenaSquadAdvisor

            payload = json.loads(model_path.read_text(encoding="utf-8"))
            adv = ArenaSquadAdvisor(payload)
            adv.enrich_champion_i18n(self._get_champ_i18n(resolved))
            with self._lock:
                self._advisors[resolved] = adv
            return adv
        except Exception as exc:
            logger.warning("Failed loading advisor_model.json for patch %s: %s", resolved, exc)
            return None

    def _read_research_parquet(self, patch: str, filename: str) -> list[dict[str, Any]]:
        path = self.settings.gold_dir_path / "research" / f"patch={patch}" / filename
        if not path.exists():
            return []
        return self._query_dicts(f"SELECT * FROM read_parquet('{path.as_posix()}')")

    def get_advisor_champions(
        self, *, patch: str | None = None, lang: str = "en"
    ) -> dict[str, Any]:
        """Return lightweight champion catalog & archetype metadata for the interactive Squad Advisor."""
        lcode = _norm_web_lang(lang)
        resolved = self._resolve_research_patch(patch)
        adv = self._get_advisor(resolved)
        if adv is None:
            return {"available": False, "patch": resolved, "champions": [], "archetypes": []}

        dd_ver = _read_ddragon_version_for_patch(self.settings, resolved)
        i18n_map = self._get_champ_i18n(resolved)
        champs: list[dict[str, Any]] = []
        for cid in adv.all_champ_ids:
            c = adv.champions[cid]
            ci = i18n_map.get(cid, {})
            name_en = str(ci.get("name_en") or c.get("name_en", ""))
            champs.append(
                {
                    "champion_id": cid,
                    "champion_key": c.get("champion_key", ""),
                    "name_zh": c.get("name_zh", ""),
                    "title_zh": c.get("title_zh", "") or ci.get("title_zh", ""),
                    "name_en": name_en,
                    "title_en": str(ci.get("title_en") or ""),
                    "name_ko": str(ci.get("name_ko") or name_en),
                    "title_ko": str(ci.get("title_ko") or ""),
                    "icon_url": build_champion_icon_url(dd_ver, str(c.get("champion_key", ""))),
                    "official_class": c.get("official_class", ""),
                    "official_subclass": c.get("official_subclass", ""),
                    "top1_archetype_id": int(c.get("top1_archetype_id", 0)),
                    "top1_archetype": c.get("top1_archetype", ""),
                    "top2_archetype": c.get("top2_archetype", ""),
                    "polymorphism_entropy": float(c.get("polymorphism_entropy", 0.0)),
                    "games": int(c.get("games", 0)),
                    "eb_win_rate": float(c.get("eb_win_rate", 0.5)),
                    "eb_placement": float(c.get("eb_placement", 3.5)),
                    "raw_win_rate": float(c.get("raw_win_rate", 0.5)),
                    "raw_avg_placement": float(c.get("raw_avg_placement", 3.5)),
                }
            )
        sort_name_key = f"name_{lcode}"
        champs.sort(key=lambda x: (-x["games"], str(x.get(sort_name_key) or x["name_en"])))
        archetypes_out = [
            {
                **a,
                "archetype_label": localize_archetype_name(str(a.get("archetype_name", "")), lcode),
            }
            for a in adv.payload.get("archetypes", [])
        ]
        return {
            "available": True,
            "patch": adv.patch,
            "queue_id": adv.queue_id,
            "n_matches": adv.n_matches,
            "n_squads": adv.n_squads,
            "k": adv.k,
            "archetypes": archetypes_out,
            "champions": champs,
        }

    def get_advisor_recommendation(
        self,
        *,
        picks: list[str],
        bans: list[str] | None = None,
        role: str = "",
        sort_by: str = "total",
        top: int = 15,
        patch: str | None = None,
        lang: str = "en",
    ) -> dict[str, Any]:
        """Run compliant 1-pick, 2-pick, or 3-pick squad advice backed by M3c model."""
        lcode = _norm_web_lang(lang)
        resolved = self._resolve_research_patch(patch)
        adv = self._get_advisor(resolved)
        if adv is None:
            raise ValueError(_msg("advisor_missing", lcode, patch=resolved))

        clean_picks = [p.strip() for p in picks if p and p.strip()]
        if len(clean_picks) not in (1, 2, 3):
            raise ValueError(_msg("advisor_pick_count", lcode))

        picked_ids = [adv.resolve_champion(p, lang=lcode) for p in clean_picks]
        if len(set(picked_ids)) != len(picked_ids):
            raise ValueError(_msg("duplicate_picks", lcode))

        banned_ids = [adv.resolve_champion(b, lang=lcode) for b in (bans or []) if b and b.strip()]
        dd_ver = _read_ddragon_version_for_patch(self.settings, adv.patch)
        i18n_map = self._get_champ_i18n(adv.patch)

        def _champ_card(cid: int) -> dict[str, Any]:
            c = adv.champions[cid]
            ci = i18n_map.get(cid, {})
            name_en = str(ci.get("name_en") or c.get("name_en", ""))
            return {
                "champion_id": cid,
                "name_zh": c["name_zh"],
                "title_zh": c.get("title_zh", "") or ci.get("title_zh", ""),
                "name_en": name_en,
                "title_en": str(ci.get("title_en") or ""),
                "name_ko": str(ci.get("name_ko") or name_en),
                "title_ko": str(ci.get("title_ko") or ""),
                "icon_url": build_champion_icon_url(dd_ver, str(c.get("champion_key", ""))),
                "top1_archetype": c["top1_archetype"],
                "top2_archetype": c.get("top2_archetype", ""),
                "official_subclass": c.get("official_subclass", ""),
                "polymorphism_entropy": float(c.get("polymorphism_entropy", 0.0)),
                "eb_win_rate": float(c.get("eb_win_rate", 0.5)),
            }

        meta = {
            "patch": adv.patch,
            "queue_id": adv.queue_id,
            "n_matches": adv.n_matches,
            "n_squads": adv.n_squads,
            "picked": [_champ_card(cid) for cid in picked_ids],
            "banned": [_champ_card(cid) for cid in banned_ids],
        }

        if len(picked_ids) == 1:
            sp = adv.recommend_from_one(
                picked_ids[0],
                exclude=banned_ids,
                role_filter=role.strip() or None,
                top_n=max(1, min(top, 30)),
                n_blueprints=6,
                lang=lcode,
            )
            partners = []
            for pr in sp.best_partners:
                pcid = int(pr["champion_id"])
                ci = i18n_map.get(pcid, {})
                name_en = str(ci.get("name_en") or adv.champions[pcid].get("name_en", ""))
                partners.append(
                    {
                        **pr,
                        "name_en": name_en,
                        "title_en": str(ci.get("title_en") or ""),
                        "name_ko": str(ci.get("name_ko") or name_en),
                        "title_ko": str(ci.get("title_ko") or ""),
                        "icon_url": build_champion_icon_url(
                            dd_ver, str(adv.champions[pcid].get("champion_key", ""))
                        ),
                    }
                )
            blueprints = [
                {
                    "grade": bp.grade,
                    "predicted_win_rate": bp.predicted_win_rate,
                    "excess_synergy_win": bp.excess_synergy_win,
                    "predicted_placement": bp.predicted_placement,
                    "summary_reasons": bp.summary_reasons,
                    "members": [_champ_card(cid) for cid in bp.champion_ids],
                }
                for bp in sp.blueprints
            ]
            return {
                **meta,
                "mode": "single",
                "anchor": _champ_card(sp.picked_id),
                "best_partners": partners,
                "blueprints": blueprints,
            }

        if len(picked_ids) == 2:
            res = adv.recommend_third(
                picked_ids,
                exclude=banned_ids,
                role_filter=role.strip() or None,
                sort_by="synergy" if sort_by == "synergy" else "total",
                top_n=max(1, min(top, 40)),
                bottom_n=6,
                lang=lcode,
            )

            def _rec_dict(r: Any) -> dict[str, Any]:
                ci = i18n_map.get(r.champion_id, {})
                name_en = str(ci.get("name_en") or r.name_en)
                return {
                    "champion_id": r.champion_id,
                    "name_zh": r.name_zh,
                    "title_zh": r.title_zh or str(ci.get("title_zh") or ""),
                    "name_en": name_en,
                    "title_en": str(ci.get("title_en") or ""),
                    "name_ko": str(ci.get("name_ko") or name_en),
                    "title_ko": str(ci.get("title_ko") or ""),
                    "icon_url": build_champion_icon_url(
                        dd_ver, str(adv.champions[r.champion_id].get("champion_key", ""))
                    ),
                    "top1_archetype": r.top1_archetype,
                    "official_subclass": r.official_subclass,
                    "solo_win_rate": r.solo_win_rate,
                    "predicted_win_rate": r.predicted_win_rate,
                    "excess_synergy_win": r.excess_synergy_win,
                    "predicted_placement": r.predicted_placement,
                    "excess_synergy_placement": r.excess_synergy_placement,
                    "grade": r.grade,
                    "reasons": r.reasons,
                    "warnings": r.warnings,
                    "pair_evidence": r.pair_evidence,
                }

            return {
                **meta,
                "mode": "two_pick",
                "sort_by": res.sort_by,
                "core_diagnosis": res.core_diagnosis,
                "recommendations": [_rec_dict(r) for r in res.recommendations],
                "avoid_candidates": [_rec_dict(a) for a in res.avoid_candidates],
            }

        # 3-pick full squad evaluation & swap suggestions
        ev = adv.evaluate_squad(picked_ids, lang=lcode)
        swaps = adv.suggest_swaps(picked_ids, exclude=banned_ids, top_n=6, lang=lcode)
        axis_list = [
            {
                "axis": ax,
                "axis_label": ax,
                "axis_key": axis_canonical_key(ax),
                "delta_win": val,
            }
            for ax, val in sorted(ev.axis_contributions_win.items(), key=lambda kv: kv[1], reverse=True)
        ]
        swap_list = [
            {
                "replace_out": _champ_card(sw.replace_out_id),
                "replace_in": _champ_card(sw.replace_in_id),
                "new_predicted_win_rate": sw.new_predicted_win_rate,
                "delta_win_rate": sw.delta_win_rate,
                "new_excess_synergy_win": sw.new_excess_synergy_win,
                "delta_excess_synergy_win": sw.delta_excess_synergy_win,
                "reasons": sw.reasons,
            }
            for sw in swaps
        ]
        return {
            **meta,
            "mode": "three_pick",
            "evaluation": {
                "grade": ev.grade,
                "m0_expected_win_rate": ev.m0_expected_win_rate,
                "predicted_win_rate": ev.predicted_win_rate,
                "excess_synergy_win": ev.excess_synergy_win,
                "m0_expected_placement": ev.m0_expected_placement,
                "predicted_placement": ev.predicted_placement,
                "excess_synergy_placement": ev.excess_synergy_placement,
                "mechanic_synergy_win": ev.mechanic_synergy_win,
                "archetype_synergy_win": ev.archetype_synergy_win,
                "axes": axis_list,
                "strengths": ev.strengths,
                "warnings": ev.warnings,
                "pair_evidence": ev.pair_evidence,
            },
            "swaps": swap_list,
        }

    def get_taxonomy_atlas(
        self,
        *,
        patch: str | None = None,
        archetype: str = "",
        mechanic: str = "",
        search: str = "",
        sort_by: str = "entropy",
        lang: str = "en",
    ) -> dict[str, Any]:
        """Return Riot-compliant 173-champion Empirical Archetype, Polymorphism & Kit Mechanic Atlas.

        Strictly excludes Stat Anvil rates, role-bending augment rates, and item build winrates.
        """
        lcode = _norm_web_lang(lang)
        resolved = self._resolve_research_patch(patch)
        dd_ver = _read_ddragon_version_for_patch(self.settings, resolved)

        archetypes = self._read_research_parquet(resolved, "archetype_summary.parquet")
        profiles = self._read_research_parquet(resolved, "champion_profiles.parquet")
        mechanics = self._read_research_parquet(resolved, "champion_mechanics.parquet")
        subbuilds = self._read_research_parquet(resolved, "champion_subbuilds.parquet")
        interactions = self._read_research_parquet(resolved, "archetype_interactions.parquet")
        triplets = self._read_research_parquet(resolved, "archetype_triplets.parquet")

        if not profiles and not archetypes:
            return {"available": False, "patch": resolved, "archetypes": [], "champions": []}

        # Key & title lookup from dim_champions / advisor
        adv = self._get_advisor(resolved)
        key_map: dict[int, tuple[str, str, str]] = {}
        if adv is not None:
            for cid, c in adv.champions.items():
                key_map[cid] = (
                    str(c.get("champion_key", "")),
                    str(c.get("title_zh", "")),
                    str(c.get("name_en", "")),
                )
        elif "dim_champions" in self._views:
            for r in self._query_dicts(
                "SELECT champion_id, champion_key, name_en FROM dim_champions WHERE patch = ?",
                [resolved],
            ):
                key_map[int(r["champion_id"])] = (str(r["champion_key"]), "", str(r["name_en"]))

        mech_by_id = {int(m["champion_id"]): m for m in mechanics}
        # Only expose behavioral archetype split shares (strip item_profile to keep zero item stats)
        subs_by_id: dict[int, list[dict[str, Any]]] = defaultdict(list)
        for s in subbuilds:
            subs_by_id[int(s["champion_id"])].append(
                {
                    "rank": int(s["subbuild_rank"]),
                    "archetype_name": str(s["archetype_name"]),
                    "soft_share": float(s["soft_share"]),
                    "hard_games": int(s["hard_games"]),
                }
            )

        q = search.strip().lower()
        arch_f = archetype.strip().lower()
        mech_f = mechanic.strip().lower()
        i18n_map = self._get_champ_i18n(resolved)

        # Reverse Chinese name -> localized name map for representative_champions & example_comps
        zh_to_loc: dict[str, str] = {}
        if adv is not None:
            for c in adv.champions.values():
                nzh = str(c.get("name_zh") or "").strip()
                if not nzh:
                    continue
                if lcode == "en":
                    loc = str(c.get("name_en") or c.get("champion_key") or nzh)
                elif lcode == "ko":
                    loc = str(c.get("name_ko") or c.get("name_en") or c.get("champion_key") or nzh)
                else:
                    loc = nzh
                zh_to_loc[nzh] = loc
        for ci in i18n_map.values():
            nzh = str(ci.get("name_zh") or "").strip()
            if not nzh:
                continue
            if lcode == "en":
                loc = str(ci.get("name_en") or ci.get("champion_key") or nzh)
            elif lcode == "ko":
                loc = str(ci.get("name_ko") or ci.get("name_en") or ci.get("champion_key") or nzh)
            else:
                loc = nzh
            zh_to_loc[nzh] = loc

        champions_out: list[dict[str, Any]] = []
        for p in profiles:
            cid = int(p["champion_id"])
            ckey, title_zh, name_en = key_map.get(cid, ("", "", ""))
            ci = i18n_map.get(cid, {})
            ckey = ckey or str(ci.get("champion_key") or "")
            name_en = str(ci.get("name_en") or name_en or p.get("name_zh", ""))
            title_zh = title_zh or str(ci.get("title_zh") or "")
            title_en = str(ci.get("title_en") or "")
            name_ko = str(ci.get("name_ko") or name_en)
            title_ko = str(ci.get("title_ko") or "")
            m = mech_by_id.get(cid, {})

            badges: list[str] = []
            badge_keys_ordered: list[str] = []
            badge_keys: set[str] = set()
            for col, bkey, blabels in MECH_BADGE_DEFS:
                if float(m.get(col, 0.0) or 0.0) > 0.5:
                    badges.append(blabels[lcode])
                    badge_keys_ordered.append(bkey)
                    badge_keys.add(bkey)

            is_poly = bool(p.get("is_polymorphic", False))
            if is_poly:
                badge_keys.add("polymorphic")

            top1_arch = str(p.get("top1_archetype", ""))
            if arch_f:
                arch_hay = (
                    f"{top1_arch} {localize_archetype_name(top1_arch, 'en')} "
                    f"{localize_archetype_name(top1_arch, 'ko')}"
                ).lower()
                if arch_f not in arch_hay:
                    continue
            if mech_f and mech_f not in badge_keys:
                continue
            if (
                q
                and q not in str(p.get("name_zh", "")).lower()
                and q not in title_zh.lower()
                and q not in name_en.lower()
                and q not in title_en.lower()
                and q not in name_ko.lower()
                and q not in title_ko.lower()
                and q not in str(p.get("official_subclass", "")).lower()
            ):
                continue

            champions_out.append(
                {
                    "champion_id": cid,
                    "name_zh": str(p.get("name_zh", "")),
                    "title_zh": title_zh,
                    "name_en": name_en,
                    "title_en": title_en,
                    "name_ko": name_ko,
                    "title_ko": title_ko,
                    "icon_url": build_champion_icon_url(dd_ver, ckey),
                    "official_class": str(p.get("official_class", "")),
                    "official_subclass": str(p.get("official_subclass", "")),
                    "attack_type": str(m.get("attack_type", "")),
                    "damage_type": str(m.get("damage_type", "")),
                    "games": int(p.get("games", 0)),
                    "avg_placement": float(p.get("avg_placement", 3.5)),
                    "win_rate": float(p.get("win_rate", 0.5)),
                    "top1_archetype": top1_arch,
                    "top1_prob": float(p.get("top1_prob", 0.0)),
                    "top2_archetype": str(p.get("top2_archetype", "")),
                    "top2_prob": float(p.get("top2_prob", 0.0)),
                    "polymorphism_entropy": float(p.get("polymorphism_entropy", 0.0)),
                    "is_polymorphic": is_poly,
                    "cross_region_cosine": (
                        float(p["cross_region_cosine"])
                        if p.get("cross_region_cosine") is not None
                        else None
                    ),
                    "hard_cc_spells": int(round(float(m.get("kit_hard_cc_spells", 0) or 0))),
                    "aoe_spells": int(round(float(m.get("kit_aoe_spell_count", 0) or 0))),
                    "mobility_spells": int(round(float(m.get("kit_mobility_spells", 0) or 0))),
                    "style_spell_ratio": round(float(m.get("style_spell_ratio", 0.5) or 0.5), 2),
                    "mechanic_badges": badges,
                    "mechanic_badge_keys": badge_keys_ordered,
                    "subbuilds": sorted(subs_by_id.get(cid, []), key=lambda x: x["rank"]),
                }
            )

        if sort_by == "win_rate":
            champions_out.sort(key=lambda x: (-x["win_rate"], -x["games"]))
        elif sort_by == "avg_placement":
            champions_out.sort(key=lambda x: (x["avg_placement"], -x["games"]))
        elif sort_by == "games":
            champions_out.sort(key=lambda x: (-x["games"], x["avg_placement"]))
        else:
            champions_out.sort(key=lambda x: (-x["polymorphism_entropy"], -x["games"]))

        archetypes_out = [
            {
                **a,
                "archetype_label": localize_archetype_name(str(a.get("archetype_name", "")), lcode),
                "top_features": _localize_top_features(a.get("top_features"), lcode),
                "representative_champions": _localize_rep_champions(
                    a.get("representative_champions"), zh_to_loc, lcode
                ),
            }
            for a in archetypes
        ]

        inter_sorted = sorted(
            interactions, key=lambda r: float(r.get("eb_excess_win", 0.0)), reverse=True
        )
        trip_sorted = [
            {
                **tr,
                "triplet_label_localized": localize_archetype_name(
                    str(tr.get("triplet_label", "")), lcode
                ),
                "example_comps": _localize_example_comps(
                    tr.get("example_comps"), zh_to_loc, lcode
                ),
            }
            for tr in sorted(
                triplets, key=lambda r: float(r.get("eb_excess_win", 0.0)), reverse=True
            )
        ]

        return {
            "available": True,
            "patch": resolved,
            "archetypes": archetypes_out,
            "top_archetype_pairs": inter_sorted[:8],
            "worst_archetype_pairs": list(reversed(inter_sorted[-6:])) if len(inter_sorted) >= 6 else [],
            "top_triplets": trip_sorted[:8],
            "worst_triplets": list(reversed(trip_sorted[-6:])) if len(trip_sorted) >= 6 else [],
            "champions": champions_out,
        }

    # --- Dedicated Champion Detail Dossier ---

    def get_champion_detail(
        self,
        champion_id: int,
        *,
        patch: str | None = None,
        queue_id: int | None = 1750,
        lang: str = "en",
    ) -> dict[str, Any] | None:
        """Return a comprehensive Riot-compliant single-champion dossier (stats, archetype, kit, synergies)."""
        lcode = _norm_web_lang(lang)
        resolved = self._resolve_research_patch(patch)
        dd_ver = _read_ddragon_version_for_patch(self.settings, resolved)
        i18n_map = self._get_champ_i18n(resolved)
        ci = i18n_map.get(champion_id, {})

        adv = self._get_advisor(resolved)
        adv_c = adv.champions.get(champion_id) if adv is not None else None
        if not ci and adv_c is None:
            return None

        ckey = str(ci.get("champion_key") or (adv_c or {}).get("champion_key") or "")
        name_zh = str((adv_c or {}).get("name_zh") or ci.get("name_zh") or champion_id)
        name_en = str(ci.get("name_en") or (adv_c or {}).get("name_en") or name_zh)
        name_ko = str(ci.get("name_ko") or name_en)

        # 1. Patch performance stats & rank among all champions
        perf: dict[str, Any] = {}
        stats_res = self.get_champion_stats(
            patch=resolved, queue_id=queue_id, min_games=1, sort_by="avg_placement", limit=250
        )
        all_items = stats_res.get("items") or []
        for idx, row in enumerate(all_items, start=1):
            if int(row["champion_id"]) == champion_id:
                perf = {
                    **row,
                    "rank": idx,
                    "total_ranked": len(all_items),
                    "total_matches": stats_res.get("total_matches", 0),
                    "top_half_cutoff": stats_res.get("top_half_cutoff", 3),
                }
                break

        # 2. Archetype distribution & empirical profile (strictly stripping anvil/item fields)
        profiles = self._read_research_parquet(resolved, "champion_profiles.parquet")
        prof_row = next((r for r in profiles if int(r["champion_id"]) == champion_id), None)
        subbuilds = [
            {
                "rank": int(s["subbuild_rank"]),
                "archetype_name": str(s["archetype_name"]),
                "soft_share": float(s["soft_share"]),
                "hard_games": int(s["hard_games"]),
            }
            for s in self._read_research_parquet(resolved, "champion_subbuilds.parquet")
            if int(s["champion_id"]) == champion_id
        ]
        subbuilds.sort(key=lambda x: x["rank"])

        arch_dist: list[dict[str, Any]] = []
        if adv is not None and adv_c is not None:
            arch_meta = {
                int(a["archetype_id"]): str(a["archetype_name"])
                for a in adv.payload.get("archetypes", [])
            }
            for aid, prob in enumerate(adv_c.get("arch_probs") or []):
                arch_dist.append(
                    {
                        "archetype_id": aid,
                        "archetype_name": arch_meta.get(aid, f"Archetype #{aid}"),
                        "probability": round(float(prob), 4),
                    }
                )
            arch_dist.sort(key=lambda x: x["probability"], reverse=True)

        # 3. Decomposed kit mechanics
        mechanics_rows = self._read_research_parquet(resolved, "champion_mechanics.parquet")
        m = next((r for r in mechanics_rows if int(r["champion_id"]) == champion_id), {})
        badge_keys: list[str] = []
        badges: list[str] = []
        for col, bkey, blabels in MECH_BADGE_DEFS:
            if float(m.get(col, 0.0) or 0.0) > 0.5:
                badge_keys.append(bkey)
                badges.append(blabels[lcode])

        # 4. Synergy recommendations & historical pair evidence
        best_partners: list[dict[str, Any]] = []
        blueprints: list[dict[str, Any]] = []
        if adv is not None and champion_id in adv.champions:
            rec1 = self.get_advisor_recommendation(
                picks=[str(champion_id)], top=10, patch=resolved, lang=lcode
            )
            best_partners = rec1.get("best_partners", [])[:10]
            blueprints = rec1.get("blueprints", [])[:6]

        pair_rows = self._read_research_parquet(resolved, "excess_synergy_pairs.parquet")
        hist_pairs: list[dict[str, Any]] = []
        for pr in pair_rows:
            c1, c2 = int(pr["champion_id_1"]), int(pr["champion_id_2"])
            if c1 != champion_id and c2 != champion_id:
                continue
            partner_id = c2 if c1 == champion_id else c1
            pci = i18n_map.get(partner_id, {})
            padv = adv.champions.get(partner_id, {}) if adv is not None else {}
            p_ckey = str(pci.get("champion_key") or padv.get("champion_key") or "")
            p_en = str(pci.get("name_en") or padv.get("name_en") or partner_id)
            hist_pairs.append(
                {
                    "partner_id": partner_id,
                    "partner_name_zh": str(padv.get("name_zh") or pci.get("name_zh") or partner_id),
                    "partner_name_en": p_en,
                    "partner_name_ko": str(pci.get("name_ko") or p_en),
                    "partner_icon_url": build_champion_icon_url(dd_ver, p_ckey),
                    "partner_archetype": str(padv.get("top1_archetype") or ""),
                    "games": int(pr.get("games", 0)),
                    "raw_win_rate": float(pr.get("raw_win_rate", 0.5)),
                    "expected_win_rate": float(pr.get("expected_win_rate", 0.5)),
                    "eb_delta_win": float(pr.get("eb_delta_win", 0.0)),
                    "eb_delta_placement": float(pr.get("eb_delta_placement", 0.0)),
                    "z_score_win": float(pr.get("z_score_win", 0.0)),
                }
            )
        hist_pairs.sort(key=lambda x: x["eb_delta_win"], reverse=True)

        # 5. Optional local-only Stat Anvil profile (STRICTLY omitted unless local private mode enabled)
        anvil_profile: dict[str, Any] | None = None
        if self.is_local_anvil_enabled():
            anv_adv = self._get_anvil_advisor(resolved)
            if anv_adv is not None and champion_id in anv_adv.champions:
                raw_ap = anv_adv.get_champion_anvil_profile(champion_id)
                anvil_profile = {
                    k: v
                    for k, v in raw_ap.items()
                    if k not in ("arch_probs", "static_mech", "tel_mech")
                }

        result: dict[str, Any] = {
            "patch": resolved,
            "queue_id": queue_id,
            "champion": {
                "champion_id": champion_id,
                "champion_key": ckey,
                "name_zh": name_zh,
                "title_zh": str(ci.get("title_zh") or (adv_c or {}).get("title_zh") or ""),
                "name_en": name_en,
                "title_en": str(ci.get("title_en") or ""),
                "name_ko": name_ko,
                "title_ko": str(ci.get("title_ko") or ""),
                "icon_url": build_champion_icon_url(dd_ver, ckey),
                "splash_url": build_champion_splash_url(ckey),
                "official_class": str(
                    (prof_row or {}).get("official_class") or (adv_c or {}).get("official_class") or ""
                ),
                "official_subclass": str(
                    (prof_row or {}).get("official_subclass")
                    or (adv_c or {}).get("official_subclass")
                    or ""
                ),
                "attack_type": str(m.get("attack_type") or (adv_c or {}).get("attack_type") or ""),
                "damage_type": str(m.get("damage_type") or (adv_c or {}).get("damage_type") or ""),
                "partype": _localize_partype(ci.get("partype"), lcode),
                "base_stats": {
                    "hp": float(ci.get("hp") or 0.0),
                    "hp_per_level": float(ci.get("hp_per_level") or 0.0),
                    "armor": float(ci.get("armor") or 0.0),
                    "spellblock": float(ci.get("spellblock") or 0.0),
                    "attack_damage": float(ci.get("attack_damage") or 0.0),
                    "attack_range": float(ci.get("attack_range") or 0.0),
                    "move_speed": float(ci.get("move_speed") or 0.0),
                },
            },
            "performance": perf,
            "archetype_profile": {
                "top1_archetype": str(
                    (prof_row or {}).get("top1_archetype") or (adv_c or {}).get("top1_archetype") or ""
                ),
                "top1_prob": float((prof_row or {}).get("top1_prob", 0.0)),
                "top2_archetype": str(
                    (prof_row or {}).get("top2_archetype") or (adv_c or {}).get("top2_archetype") or ""
                ),
                "top2_prob": float((prof_row or {}).get("top2_prob", 0.0)),
                "polymorphism_entropy": float(
                    (prof_row or {}).get("polymorphism_entropy")
                    or (adv_c or {}).get("polymorphism_entropy")
                    or 0.0
                ),
                "is_polymorphic": bool((prof_row or {}).get("is_polymorphic", False)),
                "cross_region_cosine": (
                    float(prof_row["cross_region_cosine"])
                    if prof_row and prof_row.get("cross_region_cosine") is not None
                    else None
                ),
                "distribution": arch_dist,
                "subbuilds": subbuilds,
            },
            "mechanics": {
                "mechanic_badges": badges,
                "mechanic_badge_keys": badge_keys,
                "hard_cc_spells": int(round(float(m.get("kit_hard_cc_spells", 0) or 0))),
                "aoe_spells": int(round(float(m.get("kit_aoe_spell_count", 0) or 0))),
                "mobility_spells": int(round(float(m.get("kit_mobility_spells", 0) or 0))),
                "style_spell_ratio": round(float(m.get("style_spell_ratio", 0.5) or 0.5), 2),
                "durability_rating": round(float(m.get("playstyle_durability", 0.0) or 0.0), 2),
                "damage_rating": round(float(m.get("playstyle_damage", 0.0) or 0.0), 2),
                "cc_rating": round(float(m.get("playstyle_cc", 0.0) or 0.0), 2),
                "utility_rating": round(float(m.get("playstyle_utility", 0.0) or 0.0), 2),
                "mobility_rating": round(float(m.get("playstyle_mobility", 0.0) or 0.0), 2),
            },
            "synergy": {
                "best_partners": best_partners,
                "blueprints": blueprints,
                "historical_best_pairs": hist_pairs[:8],
                "historical_worst_pairs": list(reversed(hist_pairs[-6:])) if len(hist_pairs) >= 6 else [],
            },
        }
        if anvil_profile is not None:
            result["local_anvil_profile"] = anvil_profile
        return result

    # --- Local Private Stat Anvil Lab Endpoints (STRICTLY OPT-IN, NEVER EXPOSED PUBLICLY) ---

    def _get_anvil_advisor(self, patch: str | None = None) -> Any | None:
        if not self.is_local_anvil_enabled():
            return None
        resolved = self._resolve_research_patch(patch)
        with self._lock:
            if resolved in self._anvil_advisors:
                return self._anvil_advisors[resolved]
        model_path = self.settings.gold_dir_path / "research" / f"patch={resolved}" / "anvil_model.json"
        if not model_path.exists():
            return None
        try:
            from lol_analysis.research.anvil import StatAnvilAdvisor

            payload = json.loads(model_path.read_text(encoding="utf-8"))
            base_adv = self._get_advisor(resolved)
            anv = StatAnvilAdvisor(payload, base_advisor=base_adv)
            anv.enrich_champion_i18n(self._get_champ_i18n(resolved))
            with self._lock:
                self._anvil_advisors[resolved] = anv
            return anv
        except Exception as exc:
            logger.warning("Failed loading anvil_model.json for patch %s: %s", resolved, exc)
            return None

    def get_anvil_overview(self, *, patch: str | None = None, lang: str = "en") -> dict[str, Any]:
        """Local-only Stat Anvil ITT differential table, X=0..3 regime summary & archetype shifts."""
        _norm_web_lang(lang)
        if not self.is_local_anvil_enabled():
            raise PermissionError("Local private Stat Anvil Lab is disabled in this deployment.")
        resolved = self._resolve_research_patch(patch)
        anv = self._get_anvil_advisor(resolved)
        if anv is None:
            return {"available": False, "patch": resolved, "champions": []}

        dd_ver = _read_ddragon_version_for_patch(self.settings, resolved)
        i18n_map = self._get_champ_i18n(resolved)
        adv = self._get_advisor(resolved)

        regime_summary = self._read_research_parquet(resolved, "anvil_regime_summary.parquet")
        regime_shifts = self._read_research_parquet(resolved, "anvil_regime_shifts.parquet")
        cv_metrics = self._read_research_parquet(resolved, "anvil_cv_metrics.parquet")

        champs_out: list[dict[str, Any]] = []
        for cid in anv.all_champ_ids:
            c = anv.champions[cid]
            ci = i18n_map.get(cid, {})
            ckey = str(ci.get("champion_key") or (adv.champions.get(cid, {}) if adv else {}).get("champion_key") or "")
            name_en = str(ci.get("name_en") or c.get("name_en") or c.get("name_zh") or cid)
            champs_out.append(
                {
                    "champion_id": cid,
                    "champion_key": ckey,
                    "icon_url": build_champion_icon_url(dd_ver, ckey),
                    "name_zh": str(c.get("name_zh") or ""),
                    "title_zh": str(c.get("title_zh") or ci.get("title_zh") or ""),
                    "name_en": name_en,
                    "title_en": str(ci.get("title_en") or ""),
                    "name_ko": str(ci.get("name_ko") or name_en),
                    "title_ko": str(ci.get("title_ko") or ""),
                    "top1_archetype": str(c.get("top1_archetype") or ""),
                    "anvil_tier": str(c.get("anvil_tier") or ""),
                    "total_games": int(c.get("total_games", 0)),
                    "anvil_itt_games": int(c.get("anvil_itt_games", 0)),
                    "anvil_pick_rate": float(c.get("anvil_pick_rate", 0.0)),
                    "eb_sb_completion_rate": float(c.get("eb_sb_completion_rate", 0.0)),
                    "eb_std_top3": float(c.get("eb_std_top3", 0.5)),
                    "eb_anvil_top3": float(c.get("eb_anvil_top3", 0.5)),
                    "eb_itt_lift_top3": float(c.get("eb_itt_lift_top3", 0.0)),
                    "eb_std_top1": float(c.get("eb_std_top1", 0.1667)),
                    "eb_anvil_top1": float(c.get("eb_anvil_top1", 0.1667)),
                    "eb_itt_lift_top1": float(c.get("eb_itt_lift_top1", 0.0)),
                    "eb_std_place": float(c.get("eb_std_place", 3.5)),
                    "eb_anvil_place": float(c.get("eb_anvil_place", 3.5)),
                    "cond_sb_top3": c.get("cond_sb_top3"),
                    "cond_sb_top1": c.get("cond_sb_top1"),
                    "eb_escort_x1_top3": float(c.get("eb_escort_x1_top3", 0.5)),
                    "eb_escort_x1_top1": float(c.get("eb_escort_x1_top1", 0.1667)),
                    "eb_escort_x1_carrier_sb": float(c.get("eb_escort_x1_carrier_sb", 0.7)),
                    "eb_escort_x2_top3": float(c.get("eb_escort_x2_top3", 0.5)),
                    "eb_escort_x2_top1": float(c.get("eb_escort_x2_top1", 0.1667)),
                    "z_itt_top3": float(c.get("z_itt_top3", 0.0)),
                    "z_itt_top1": float(c.get("z_itt_top1", 0.0)),
                }
            )
        champs_out.sort(key=lambda x: (-x["eb_itt_lift_top1"], -x["eb_itt_lift_top3"]))

        return {
            "available": True,
            "patch": anv.patch,
            "queue_id": anv.queue_id,
            "n_matches": int(anv.payload.get("n_matches") or (adv.n_matches if adv else 0)),
            "n_squads": int(anv.payload.get("n_squads") or (adv.n_squads if adv else 0)),
            "regime_summary": regime_summary,
            "regime_shifts": regime_shifts,
            "cv_metrics": cv_metrics,
            "champions": champs_out,
        }

    def get_anvil_recommendation(
        self,
        *,
        picks: list[str],
        anvil_slots: int = 1,
        fixed_anvils: list[str] | None = None,
        fixed_escorts: list[str] | None = None,
        bans: list[str] | None = None,
        goal: str = "top3",
        top: int = 15,
        patch: str | None = None,
        lang: str = "en",
    ) -> dict[str, Any]:
        """Local-only Stat Anvil squad advisor supporting X∈{1,2,3} anchored 2-pick and 3-pick flows."""
        if not self.is_local_anvil_enabled():
            raise PermissionError("Local private Stat Anvil Lab is disabled in this deployment.")
        lcode = _norm_web_lang(lang)
        resolved = self._resolve_research_patch(patch)
        anv = self._get_anvil_advisor(resolved)
        if anv is None:
            raise ValueError(_msg("anvil_missing", lcode, patch=resolved))
        if anvil_slots not in (1, 2, 3):
            raise ValueError(_msg("anvil_slots_invalid", lcode))

        clean_picks = [p.strip() for p in picks if p and p.strip()]
        if len(clean_picks) not in (2, 3):
            raise ValueError(_msg("anvil_pick_count", lcode))

        picked_ids = [anv.resolve_champion(p, lang=lcode) for p in clean_picks]
        if len(set(picked_ids)) != len(picked_ids):
            raise ValueError(_msg("duplicate_picks", lcode))

        banned_ids = [anv.resolve_champion(b, lang=lcode) for b in (bans or []) if b and b.strip()]
        dd_ver = _read_ddragon_version_for_patch(self.settings, anv.patch)
        i18n_map = self._get_champ_i18n(anv.patch)
        adv = self._get_advisor(resolved)

        def _card(cid: int) -> dict[str, Any]:
            c = anv.champions[cid]
            ci = i18n_map.get(cid, {})
            ckey = str(ci.get("champion_key") or (adv.champions.get(cid, {}) if adv else {}).get("champion_key") or "")
            name_en = str(ci.get("name_en") or c.get("name_en") or c.get("name_zh") or cid)
            return {
                "champion_id": cid,
                "name_zh": str(c.get("name_zh") or ""),
                "title_zh": str(c.get("title_zh") or ci.get("title_zh") or ""),
                "name_en": name_en,
                "title_en": str(ci.get("title_en") or ""),
                "name_ko": str(ci.get("name_ko") or name_en),
                "title_ko": str(ci.get("title_ko") or ""),
                "icon_url": build_champion_icon_url(dd_ver, ckey),
                "top1_archetype": str(c.get("top1_archetype") or ""),
                "anvil_tier": str(c.get("anvil_tier") or ""),
                "eb_anvil_top3": float(c.get("eb_anvil_top3", 0.5)),
                "eb_anvil_top1": float(c.get("eb_anvil_top1", 0.1667)),
                "eb_itt_lift_top3": float(c.get("eb_itt_lift_top3", 0.0)),
                "eb_itt_lift_top1": float(c.get("eb_itt_lift_top1", 0.0)),
                "eb_sb_completion_rate": float(c.get("eb_sb_completion_rate", 0.7)),
            }

        goal_norm = "top1" if goal == "top1" else "top3"
        base_meta = {
            "patch": anv.patch,
            "anvil_slots": anvil_slots,
            "goal": goal_norm,
            "picked": [_card(cid) for cid in picked_ids],
            "banned": [_card(cid) for cid in banned_ids],
        }

        if len(picked_ids) == 3:
            assigns = anv.evaluate_anvil_assignments(
                picked_ids, anvil_slots=anvil_slots, goal=goal_norm, lang=lcode
            )
            x0_eval = None
            if adv is not None:
                ev0 = adv.evaluate_squad(picked_ids, lang=lcode)
                x0_eval = {
                    "grade": ev0.grade,
                    "predicted_win_rate": ev0.predicted_win_rate,
                    "predicted_placement": ev0.predicted_placement,
                    "excess_synergy_win": ev0.excess_synergy_win,
                }
            return {
                **base_meta,
                "mode": "three_pick",
                "x0_baseline": x0_eval,
                "assignments": [
                    {
                        "anvil_members": [_card(cid) for cid in a.anvil_ids],
                        "escort_members": [_card(cid) for cid in a.escort_ids],
                        "predicted_top3": a.predicted_top3,
                        "predicted_top1": a.predicted_top1,
                        "predicted_place": a.predicted_place,
                        "predicted_carrier_sb_rate": a.predicted_carrier_sb_rate,
                        "notes": a.notes,
                    }
                    for a in assigns
                ],
            }

        # 2-pick anchored recommendation
        fa_ids = [
            anv.resolve_champion(x, lang=lcode) for x in (fixed_anvils or []) if x and x.strip()
        ]
        fe_ids = [
            anv.resolve_champion(x, lang=lcode) for x in (fixed_escorts or []) if x and x.strip()
        ]

        # Smart default role assignment if user didn't explicitly lock both picks
        if not fa_ids and not fe_ids:
            if anvil_slots == 3:
                fa_ids = list(picked_ids)
                fe_ids = []
            elif anvil_slots == 2:
                # Default: assign the stronger anvil candidate as anvil, the other as escort (so slot #3 is anvil)
                sorted_p = sorted(
                    picked_ids,
                    key=lambda cid: float(anv.champions[cid].get("eb_itt_lift_top1", 0.0)),
                    reverse=True,
                )
                fa_ids = [sorted_p[0]]
                fe_ids = [sorted_p[1]]
            else:
                # X = 1 default: both picked are escorts -> recommend best 3rd-slot Anvil carrier!
                fa_ids = []
                fe_ids = list(picked_ids)
        else:
            # Fill any unassigned picked champion into the remaining open role
            assigned = set(fa_ids) | set(fe_ids)
            for cid in picked_ids:
                if cid in assigned:
                    continue
                if len(fa_ids) < anvil_slots and (
                    (anvil_slots - len(fa_ids)) > 1 or len(fe_ids) >= (3 - anvil_slots)
                ):
                    fa_ids.append(cid)
                else:
                    fe_ids.append(cid)

        res = anv.recommend_third_anchored(
            fixed_anvil_ids=fa_ids,
            fixed_escort_ids=fe_ids,
            anvil_slots=anvil_slots,
            exclude=banned_ids,
            goal=goal_norm,
            top_n=max(1, min(top, 40)),
            bottom_n=6,
            lang=lcode,
        )

        def _cand_dict(r: Any) -> dict[str, Any]:
            ci = i18n_map.get(r.champion_id, {})
            ckey = str(
                ci.get("champion_key")
                or (adv.champions.get(r.champion_id, {}) if adv else {}).get("champion_key")
                or ""
            )
            name_en = str(ci.get("name_en") or anv.champions[r.champion_id].get("name_en") or r.name_zh)
            return {
                "champion_id": r.champion_id,
                "name_zh": r.name_zh,
                "title_zh": r.title_zh or str(ci.get("title_zh") or ""),
                "name_en": name_en,
                "title_en": str(ci.get("title_en") or ""),
                "name_ko": str(ci.get("name_ko") or name_en),
                "title_ko": str(ci.get("title_ko") or ""),
                "icon_url": build_champion_icon_url(dd_ver, ckey),
                "top1_archetype": r.top1_archetype,
                "assigned_slot": r.assigned_slot,
                "anvil_tier": r.anvil_tier,
                "predicted_top3": r.predicted_top3,
                "predicted_top1": r.predicted_top1,
                "predicted_place": r.predicted_place,
                "predicted_carrier_sb_rate": r.predicted_carrier_sb_rate,
                "champ_role_metric": r.champ_role_metric,
                "itt_lift_top3": r.itt_lift_top3,
                "itt_lift_top1": r.itt_lift_top1,
                "rank_x0": r.rank_x0,
                "rank_shift_vs_x0": r.rank_shift_vs_x0,
                "reasons": r.reasons,
            }

        return {
            **base_meta,
            "mode": "two_pick",
            "target_slot_role": res.target_slot_role,
            "fixed_anvils": [_card(cid) for cid in res.fixed_anvil_ids],
            "fixed_escorts": [_card(cid) for cid in res.fixed_escort_ids],
            "regime_summary": res.regime_summary,
            "shift_insights": res.shift_insights,
            "recommendations": [_cand_dict(r) for r in res.recommendations],
            "avoid_candidates": [_cand_dict(a) for a in res.avoid_candidates],
            "biggest_risers_vs_x0": [_cand_dict(r) for r in res.biggest_risers_vs_x0],
            "biggest_fallers_vs_x0": [_cand_dict(f) for f in res.biggest_fallers_vs_x0],
        }
