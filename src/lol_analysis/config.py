"""Application configuration loader with safe API key discovery."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field

PLATFORM_TO_REGIONAL: dict[str, str] = {
    # Asia
    "kr": "asia",
    "jp1": "asia",
    # Americas
    "na1": "americas",
    "br1": "americas",
    "la1": "americas",
    "la2": "americas",
    # Europe & Middle East
    "euw1": "europe",
    "eun1": "europe",
    "tr1": "europe",
    "ru": "europe",
    "me1": "europe",
    # Southeast Asia & Oceania (PH2/TH2 merged into SG2 in 2025)
    "oc1": "sea",
    "sg2": "sea",
    "tw2": "sea",
    "vn2": "sea",
}


class RiotConfig(BaseModel):
    api_key_file: str = "api-key.txt"
    default_platform: str = "kr"
    timeout_seconds: float = 20.0
    fallback_rate_limits: list[tuple[int, int]] = Field(
        default_factory=lambda: [(18, 1), (95, 120)]
    )
    max_retries: int = 4


class ArenaConfig(BaseModel):
    queue_ids: list[int] = Field(default_factory=lambda: [1750])
    review_fallback_queue_ids: list[int] = Field(default_factory=lambda: [1740, 1700])
    game_mode: str = "CHERRY"
    min_valid_duration_seconds: int = 240
    matches_per_player_per_pass: int = 12
    default_seed_queue: str = "RANKED_SOLO_5x5"
    default_seed_tiers: list[tuple[str, str]] = Field(
        default_factory=lambda: [
            ("SILVER", "I"),
            ("GOLD", "I"),
            ("PLATINUM", "I"),
            ("EMERALD", "I"),
            ("DIAMOND", "IV"),
        ]
    )
    seed_riot_ids: list[str] = Field(default_factory=list)
    role_bending_augment_ids: list[int] = Field(
        default_factory=lambda: [4, 14, 41, 134, 205, 206, 225, 313]
    )
    shardblade_item_id: int = 220012


class StaticDataConfig(BaseModel):
    locale_ddragon: str = "zh_CN"
    locale_cdragon: str = "zh_cn"
    include_english: bool = True


class StorageConfig(BaseModel):
    data_dir: str = "data"
    state_db: str = "data/state/crawler.sqlite"
    static_dir: str = "data/static"
    raw_dir: str = "data/raw"
    silver_dir: str = "data/silver"
    gold_dir: str = "data/gold"
    analytics_db: str = "data/gold/arena_analytics.duckdb"
    raw_shard_max_records: int = 500
    zstd_compression_level: int = 3


class WebConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8000
    base_path: str = "/lol-arena"
    app_name: str = "LoL Arena Review (z-foundry.com)"
    riot_txt_file: str = "riot.txt"
    player_cache_ttl_seconds: int = 600
    live_player_match_limit: int = 8
    enable_local_anvil: bool = False


class Settings(BaseModel):
    project_root: Path = Field(default_factory=lambda: Path.cwd())
    riot: RiotConfig = Field(default_factory=RiotConfig)
    arena: ArenaConfig = Field(default_factory=ArenaConfig)
    static_data: StaticDataConfig = Field(default_factory=StaticDataConfig)
    storage: StorageConfig = Field(default_factory=StorageConfig)
    web: WebConfig = Field(default_factory=WebConfig)

    def resolve_path(self, relative_or_abs: str | Path) -> Path:
        p = Path(relative_or_abs)
        return p if p.is_absolute() else (self.project_root / p)

    @property
    def state_db_path(self) -> Path:
        return self.resolve_path(self.storage.state_db)

    @property
    def static_dir_path(self) -> Path:
        return self.resolve_path(self.storage.static_dir)

    @property
    def raw_dir_path(self) -> Path:
        return self.resolve_path(self.storage.raw_dir)

    @property
    def silver_dir_path(self) -> Path:
        return self.resolve_path(self.storage.silver_dir)

    @property
    def gold_dir_path(self) -> Path:
        return self.resolve_path(self.storage.gold_dir)

    @property
    def analytics_db_path(self) -> Path:
        return self.resolve_path(self.storage.analytics_db)

    def ensure_data_dirs(self) -> None:
        for path in (
            self.state_db_path.parent,
            self.static_dir_path,
            self.raw_dir_path,
            self.silver_dir_path,
            self.gold_dir_path,
            self.analytics_db_path.parent,
        ):
            path.mkdir(parents=True, exist_ok=True)

    def load_api_key(self) -> str:
        """Load Riot API key from RIOT_API_KEY env var or api-key.txt (never logs secret)."""
        env_key = os.getenv("RIOT_API_KEY", "").strip()
        if env_key:
            return env_key

        key_path = self.resolve_path(self.riot.api_key_file)
        if key_path.exists():
            key = key_path.read_text(encoding="utf-8-sig").strip()
            if key:
                return key

        raise RuntimeError(
            f"Riot API key not found. Set RIOT_API_KEY or place key in {key_path}."
        )

    def try_load_api_key(self) -> str | None:
        """Return Riot API key if configured, else None (used for graceful web fallback)."""
        try:
            return self.load_api_key()
        except RuntimeError:
            return None

    def load_riot_txt(self) -> str | None:
        """Load Riot domain verification token from RIOT_TXT_CONTENT env var or riot.txt file."""
        env_val = os.getenv("RIOT_TXT_CONTENT", "").strip()
        if env_val:
            return env_val
        file_path = self.resolve_path(self.web.riot_txt_file)
        if file_path.exists():
            content = file_path.read_text(encoding="utf-8-sig").strip()
            if content:
                return content
        return None


def platform_to_regional(platform: str) -> str:
    norm = platform.strip().lower()
    if norm not in PLATFORM_TO_REGIONAL:
        supported = ", ".join(sorted(PLATFORM_TO_REGIONAL))
        raise ValueError(f"Unsupported platform '{platform}'. Supported: {supported}")
    return PLATFORM_TO_REGIONAL[norm]


def _load_dotenv_if_present(dotenv_path: Path) -> None:
    """Load simple KEY=VALUE pairs from `.env` into `os.environ` without overwriting existing env vars."""
    if not dotenv_path.exists():
        return
    for raw_line in dotenv_path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key:
            os.environ.setdefault(key, val)


def load_settings(
    config_path: Path | str | None = None,
    project_root: Path | str | None = None,
) -> Settings:
    root = Path(project_root).resolve() if project_root else Path.cwd().resolve()
    _load_dotenv_if_present(root / ".env")
    cfg_file = Path(config_path) if config_path else (root / "config" / "settings.yaml")
    raw_data: dict[str, Any] = {}
    if cfg_file.exists():
        loaded = yaml.safe_load(cfg_file.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            raw_data = loaded
    return Settings(project_root=root, **raw_data)
