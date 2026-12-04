"""Command-line interface for LoL Arena acquisition, ETL, and DuckDB analytics."""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from lol_analysis.clients.riot_api import RiotAuthError, RiotClient
from lol_analysis.collectors.arena_crawler import ArenaCrawler
from lol_analysis.config import Settings, load_settings
from lol_analysis.etl.arena_etl import ArenaETL
from lol_analysis.static_data.sync import StaticDataSyncer
from lol_analysis.storage.analytics_db import ArenaAnalyticsDB
from lol_analysis.storage.raw_store import RawShardWriter
from lol_analysis.storage.state_db import StateDB
from lol_analysis.taxonomy.sync import ChampionTaxonomySyncer

app = typer.Typer(
    name="lol-arena",
    help="League of Legends Arena match data acquisition, storage & DuckDB analytics CLI.",
    no_args_is_help=True,
)
console = Console()


def _configure_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
    )


def _get_settings(config: Path | None) -> Settings:
    return load_settings(config_path=config)


def _parse_since_timestamp(since: str | None) -> int | None:
    if not since:
        return None
    s = since.strip()
    if s.isdigit():
        return int(s)
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return int(dt.timestamp())


@app.command("check-key")
def check_key(
    platform: str = typer.Option("kr", "--platform", "-p", help="Target platform (e.g. kr, na1, euw1)."),
    config: Path | None = typer.Option(None, "--config", "-c", help="Optional path to settings.yaml."),
) -> None:
    """Verify Riot API key validity without printing the secret key."""
    settings = _get_settings(config)
    try:
        with RiotClient.from_settings(settings) as client:
            data = client.get_platform_status(platform)
            console.print(
                f"[bold green]API Key 有效[/bold green] | 平台: [cyan]{data.get('name', platform)}[/cyan] "
                f"(ID: {data.get('id', platform.upper())})"
            )
    except RiotAuthError as exc:
        console.print(f"[bold red]API Key 认证失败[/bold red]: {exc}")
        raise typer.Exit(code=1) from exc
    except Exception as exc:
        console.print(f"[bold red]检查失败[/bold red]: {exc}")
        raise typer.Exit(code=1) from exc


@app.command("sync-static")
def sync_static(
    patch: str = typer.Option("latest", "--patch", help="Target patch (e.g. 16.23) or 'latest'."),
    force: bool = typer.Option(False, "--force", help="Re-download even if patch snapshot exists."),
    with_taxonomy: bool = typer.Option(True, "--with-taxonomy/--no-with-taxonomy", help="Also build 3-source dim_champion_taxonomy."),
    config: Path | None = typer.Option(None, "--config", "-c", help="Optional path to settings.yaml."),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
) -> None:
    """Sync Data Dragon + CommunityDragon static data (champions, Arena items, augments, queues, taxonomy)."""
    _configure_logging(verbose)
    settings = _get_settings(config)
    with StaticDataSyncer(settings) as syncer, StateDB(settings.state_db_path) as state_db:
        res = syncer.sync_patch(target_patch=patch, force=force)
        state_db.record_static_patch(res.patch, res.ddragon_version, res.cdragon_version)

    tax_res = None
    if with_taxonomy:
        with ChampionTaxonomySyncer(settings) as tax_syncer:
            tax_res = tax_syncer.sync(target_patch=res.patch, force_download=force)

    with ArenaAnalyticsDB(settings) as adb:
        views = adb.refresh_views()

    status_tag = "[yellow]已缓存跳过[/yellow]" if res.skipped else "[bold green]同步完成[/bold green]"
    console.print(
        f"{status_tag} | Patch: [cyan]{res.patch}[/cyan] "
        f"(DDragon: {res.ddragon_version}, CDragon: {res.cdragon_version})"
    )
    console.print(
        f"  英雄: {res.champions_count} | 装备(含竞技场/棱彩): {res.items_count} | "
        f"海克斯强化: {res.augments_count} | 队列: {res.queues_count} | 召唤师技能: {res.summoner_spells_count}"
    )
    if tax_res:
        console.print(
            f"  三源定位维表 (dim_champion_taxonomy): 总英雄 {tax_res.total_champions} | "
            f"Meraki 匹配 {tax_res.meraki_matched} | 覆写 {tax_res.overridden_count} | "
            f"旧版回退 {tax_res.fallback_count} | 缺失 Tag {tax_res.missing_tags_count}"
        )
    console.print(f"  DuckDB 已刷新视图: {', '.join(views)}")


@app.command("sync-taxonomy")
def sync_taxonomy(
    patch: str = typer.Option("latest", "--patch", help="Target patch (e.g. 16.23) or 'latest'."),
    force_download: bool = typer.Option(False, "--force-download", help="Re-download CDragon/Meraki caches."),
    config: Path | None = typer.Option(None, "--config", "-c"),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
) -> None:
    """Build dim_champion_taxonomy from DDragon + CDragon + Meraki + champion_overrides.yaml."""
    _configure_logging(verbose)
    settings = _get_settings(config)
    with ChampionTaxonomySyncer(settings) as tax_syncer:
        res = tax_syncer.sync(target_patch=patch, force_download=force_download)
    with ArenaAnalyticsDB(settings) as adb:
        adb.refresh_views()
    console.print(
        f"[bold green]英雄三源定位维表已更新[/bold green] | Patch: [cyan]{res.patch}[/cyan] | "
        f"总数: {res.total_champions} | Meraki 匹配: {res.meraki_matched} | "
        f"覆写: {res.overridden_count} | 回退: {res.fallback_count} | 缺 Tag: {res.missing_tags_count}"
    )
    console.print(f"  输出路径: {res.output_path}")


@app.command("crawl")
def crawl(
    platform: str = typer.Option("kr", "--platform", "-p", help="Target platform (kr, na1, euw1, jp1, tw2, sg2...)."),
    max_matches: int = typer.Option(50, "--max-matches", "-n", help="Max new Arena matches to fetch this run."),
    seed: list[str] = typer.Option([], "--seed", "-s", help="Seed Riot ID(s) in Name#TAG format (repeatable)."),
    puuid: list[str] = typer.Option([], "--puuid", help="Seed encrypted PUUID(s) (repeatable)."),
    queue: list[int] = typer.Option([], "--queue", "-q", help="Arena queue ID(s), default from settings (1750 = 3x6 Arena)."),
    matches_per_player: int | None = typer.Option(None, "--per-player", help="Match IDs to inspect per player."),
    patch_filter: str | None = typer.Option(None, "--patch-filter", help="Keep only matches from this patch (e.g. 16.23)."),
    since: str | None = typer.Option(None, "--since", help="Only fetch matches after date/timestamp (e.g. 2026-11-19)."),
    auto_etl: bool = typer.Option(True, "--auto-etl/--no-auto-etl", help="Automatically sync new patches & build Silver/DuckDB views after crawl."),
    config: Path | None = typer.Option(None, "--config", "-c"),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
) -> None:
    """Crawl Arena matches using snowball BFS and save to Bronze .jsonl.zst shards."""
    _configure_logging(verbose)
    settings = _get_settings(config)
    settings.ensure_data_dirs()
    start_ts = _parse_since_timestamp(since)

    try:
        with (
            RiotClient.from_settings(settings) as client,
            StateDB(settings.state_db_path) as state_db,
        ):
            writer = RawShardWriter(
                raw_dir=settings.raw_dir_path,
                state_db=state_db,
                max_records_per_shard=settings.storage.raw_shard_max_records,
                compression_level=settings.storage.zstd_compression_level,
            )
            crawler = ArenaCrawler(settings, client, state_db, writer)

            def _log_progress(st) -> None:
                if st.matches_fetched > 0 and (st.matches_fetched % 10 == 0 or st.matches_fetched == max_matches):
                    console.print(
                        f"  [{st.platform.upper()}] [green]已抓取 {st.matches_fetched}/{max_matches} 局[/green] | "
                        f"查询玩家: {st.players_queried} | 发现新局 ID: {st.match_ids_discovered} | "
                        f"跳过非目标版本: {st.matches_skipped_patch}"
                    )

            stats = crawler.crawl(
                platform=platform,
                max_matches=max_matches,
                queue_ids=queue or None,
                seed_riot_ids=seed or None,
                seed_puuids=puuid or None,
                matches_per_player=matches_per_player,
                start_time=start_ts,
                patch_filter=patch_filter,
                on_progress=_log_progress,
            )
    except RiotAuthError as exc:
        console.print(f"[bold red]抓取中止 (API Key 认证失败)[/bold red]: {exc}")
        raise typer.Exit(code=1) from exc

    console.print(
        f"[bold green]抓取结束[/bold green] ({stats.stopped_reason}) | 平台: {stats.platform} | "
        f"入库对局: [cyan]{stats.matches_fetched}[/cyan] | 跳过旧版本: {stats.matches_skipped_patch} | "
        f"发现玩家: {stats.arena_players_discovered} | 涉及版本: {sorted(stats.patches_seen)}"
    )

    if auto_etl and stats.matches_fetched > 0:
        with StaticDataSyncer(settings) as syncer, StateDB(settings.state_db_path) as state_db:
            for p in sorted(stats.patches_seen):
                res = syncer.sync_patch(target_patch=p, force=False)
                state_db.record_static_patch(res.patch, res.ddragon_version, res.cdragon_version)
        etl = ArenaETL(settings)
        etl_res = etl.build_silver()
        with ArenaAnalyticsDB(settings) as adb:
            views = adb.refresh_views()
            adb.export_gold_parquets()
        console.print(
            f"[bold green]Silver ETL & Gold 视图已更新[/bold green] | "
            f"对局: {etl_res.matches_written} | 参与者行: {etl_res.participants_written} | "
            f"海克斯行: {etl_res.augments_rows_written} | 视图数: {len(views)}"
        )


@app.command("crawl-multi")
def crawl_multi(
    platforms: str = typer.Option("kr,euw1,na1", "--platforms", help="Comma-separated platforms on distinct regional clusters."),
    max_matches_per_platform: int = typer.Option(100, "--max-per-platform", "-n", help="Max new matches per platform."),
    queue: list[int] = typer.Option([], "--queue", "-q", help="Arena queue ID(s), default 1750."),
    patch_filter: str | None = typer.Option("16.23", "--patch-filter", help="Target patch filter (e.g. 16.23)."),
    since: str | None = typer.Option("2026-11-19", "--since", help="Only fetch matches after YYYY-MM-DD or unix timestamp."),
    matches_per_player: int | None = typer.Option(None, "--per-player", help="Match IDs inspected per player."),
    auto_etl: bool = typer.Option(True, "--auto-etl/--no-auto-etl"),
    config: Path | None = typer.Option(None, "--config", "-c"),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
) -> None:
    """Parallel multi-region Arena crawler (e.g. KR + EUW1 + NA1 simultaneously)."""
    _configure_logging(verbose)
    settings = _get_settings(config)
    settings.ensure_data_dirs()
    start_ts = _parse_since_timestamp(since)
    plat_list = [p.strip().lower() for p in platforms.split(",") if p.strip()]
    queues = queue or None

    console.print(
        f"[bold cyan]启动多服并行采集[/bold cyan] | 平台: {plat_list} | 每服目标: {max_matches_per_platform} 局 | "
        f"版本过滤: {patch_filter or '不限'} | 起始时间: {since or '不限'}"
    )

    def _run_platform(plat: str):
        with (
            RiotClient.from_settings(settings) as client,
            StateDB(settings.state_db_path) as state_db,
        ):
            writer = RawShardWriter(
                raw_dir=settings.raw_dir_path,
                state_db=state_db,
                max_records_per_shard=settings.storage.raw_shard_max_records,
                compression_level=settings.storage.zstd_compression_level,
            )
            crawler = ArenaCrawler(settings, client, state_db, writer)

            def _prog(st) -> None:
                if st.matches_fetched > 0 and (
                    st.matches_fetched % 25 == 0 or st.matches_fetched == max_matches_per_platform
                ):
                    console.print(
                        f"  [{plat.upper()}] 已抓取 {st.matches_fetched}/{max_matches_per_platform} 局 "
                        f"(查人: {st.players_queried}, 跳过旧版本: {st.matches_skipped_patch})"
                    )

            return crawler.crawl(
                platform=plat,
                max_matches=max_matches_per_platform,
                queue_ids=queues,
                matches_per_player=matches_per_player,
                start_time=start_ts,
                patch_filter=patch_filter,
                on_progress=_prog,
            )

    all_patches: set[str] = set()
    total_fetched = 0
    t_res = Table(title="多服并行采集汇总")
    t_res.add_column("平台")
    t_res.add_column("状态")
    t_res.add_column("入库局数", justify="right")
    t_res.add_column("跳过旧版本", justify="right")
    t_res.add_column("新发现玩家", justify="right")

    with ThreadPoolExecutor(max_workers=len(plat_list)) as pool:
        futs = {pool.submit(_run_platform, plat): plat for plat in plat_list}
        for fut in as_completed(futs):
            plat = futs[fut]
            st = fut.result()
            total_fetched += st.matches_fetched
            all_patches.update(st.patches_seen)
            t_res.add_row(
                plat.upper(),
                st.stopped_reason,
                str(st.matches_fetched),
                str(st.matches_skipped_patch),
                str(st.arena_players_discovered),
            )

    console.print(t_res)

    if auto_etl and total_fetched > 0:
        with StaticDataSyncer(settings) as syncer, StateDB(settings.state_db_path) as state_db:
            for p in sorted(all_patches):
                res = syncer.sync_patch(target_patch=p, force=False)
                state_db.record_static_patch(res.patch, res.ddragon_version, res.cdragon_version)
        with ChampionTaxonomySyncer(settings) as tax_syncer:
            for p in sorted(all_patches):
                tax_syncer.sync(target_patch=p, force_download=False)
        etl_res = ArenaETL(settings).build_silver()
        with ArenaAnalyticsDB(settings) as adb:
            views = adb.refresh_views()
            adb.export_gold_parquets()
        console.print(
            f"[bold green]Silver ETL & Gold 视图已刷新[/bold green] | "
            f"总入库局: {etl_res.matches_written} | 参与者行: {etl_res.participants_written} | 视图数: {len(views)}"
        )


@app.command("build-silver")
def build_silver(
    patch: str | None = typer.Option(None, "--patch", help="Optional single patch to rebuild."),
    export_gold: bool = typer.Option(True, "--export-gold/--no-export-gold"),
    config: Path | None = typer.Option(None, "--config", "-c"),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
) -> None:
    """Rebuild Silver Parquet tables from Bronze .jsonl.zst shards and refresh DuckDB views."""
    _configure_logging(verbose)
    settings = _get_settings(config)
    etl = ArenaETL(settings)
    res = etl.build_silver(target_patch=patch)

    with ArenaAnalyticsDB(settings) as adb:
        views = adb.refresh_views()
        exported = adb.export_gold_parquets() if export_gold else []

    console.print(
        f"[bold green]ETL 完成[/bold green] | 读取分片: {res.shards_read} | "
        f"版本: {res.patches_written} | 对局: {res.matches_written} | "
        f"小队: {res.subteams_written} | 参与者: {res.participants_written} | "
        f"海克斯记录: {res.augments_rows_written} | 装备记录: {res.items_rows_written} | "
        f"跳过重复: {res.duplicates_skipped}"
    )
    console.print(f"  DuckDB 视图: {', '.join(views)}")
    if exported:
        console.print(f"  已导出 Gold Parquet: {len(exported)} 个文件至 {settings.gold_dir_path}")


@app.command("reset-players")
def reset_players(
    platform: str | None = typer.Option(None, "--platform", "-p", help="Optional platform to clear (default: all)."),
    config: Path | None = typer.Option(None, "--config", "-c"),
) -> None:
    """Clear cached PUUIDs in SQLite (use after switching to a new Riot App API Key)."""
    settings = _get_settings(config)
    with StateDB(settings.state_db_path) as state_db:
        removed = state_db.clear_players(platform=platform.lower() if platform else None)
    console.print(f"[bold yellow]已清理玩家 PUUID 缓存[/bold yellow]: 移除 {removed} 条记录（已有对局归档不受影响）。")


@app.command("status")
def status(
    config: Path | None = typer.Option(None, "--config", "-c"),
) -> None:
    """Show crawl progress, Bronze shard counts, and synced static patches."""
    settings = _get_settings(config)
    with StateDB(settings.state_db_path) as state_db:
        summary = state_db.get_summary_stats()

    t_matches = Table(title="对局抓取状态 (SQLite)")
    t_matches.add_column("平台")
    t_matches.add_column("状态")
    t_matches.add_column("数量", justify="right")
    for row in summary["matches_by_status"]:
        t_matches.add_row(str(row["platform"]), str(row["status"]), str(row["cnt"]))
    console.print(t_matches)

    t_players = Table(title="玩家池状态")
    t_players.add_column("平台")
    t_players.add_column("总玩家数", justify="right")
    t_players.add_column("已查询数", justify="right")
    for row in summary["players_by_platform"]:
        t_players.add_row(str(row["platform"]), str(row["cnt"]), str(row["crawled"]))
    console.print(t_players)

    shards = summary["raw_shards"]
    console.print(
        f"Bronze 原始分片: [cyan]{shards['shards']}[/cyan] 个，共 [cyan]{shards['records']}[/cyan] 条对局记录"
    )
    if summary["static_patches"]:
        patches_str = ", ".join(
            f"{r['patch']} (DD {r['ddragon_version']})" for r in summary["static_patches"]
        )
        console.print(f"已同步静态版本: [green]{patches_str}[/green]")


@app.command("summary")
def summary(
    patch: str | None = typer.Option(None, "--patch", help="Filter by patch (e.g. 16.23)."),
    min_games: int = typer.Option(2, "--min-games", help="Minimum sample size filter."),
    top: int = typer.Option(15, "--top", help="Rows to show per table."),
    config: Path | None = typer.Option(None, "--config", "-c"),
) -> None:
    """Display quick Arena champion, augment, and duo rankings from DuckDB."""
    settings = _get_settings(config)
    with ArenaAnalyticsDB(settings) as adb:
        views = set(adb.refresh_views())
        where_patch = "AND patch = ?" if patch else ""
        params = [patch] if patch else []

        if "v_arena_champion_stats" in views:
            df_c = adb.query_pl(
                f"""
                SELECT patch, champion_name_zh, games, avg_placement, top1_rate, top4_rate, avg_damage
                FROM v_arena_champion_stats
                WHERE games >= {int(min_games)} {where_patch}
                ORDER BY avg_placement ASC, games DESC
                LIMIT {int(top)}
                """,
                params,
            )
            _print_df_table(df_c, f"斗魂竞技场英雄榜 (场次 >= {min_games})")

        if "v_arena_augment_stats" in views:
            df_a = adb.query_pl(
                f"""
                SELECT patch, augment_name_zh, rarity_zh, picks, avg_placement, top1_rate, top4_rate
                FROM v_arena_augment_stats
                WHERE picks >= {int(min_games)} {where_patch}
                ORDER BY avg_placement ASC, picks DESC
                LIMIT {int(top)}
                """,
                params,
            )
            _print_df_table(df_a, f"海克斯强化表现榜 (选取 >= {min_games})")

        if "v_arena_duo_stats" in views:
            df_d = adb.query_pl(
                f"""
                SELECT patch, champion_1_zh, champion_2_zh, games, avg_placement, top1_rate, top4_rate
                FROM v_arena_duo_stats
                WHERE games >= {int(min_games)} {where_patch}
                ORDER BY avg_placement ASC, games DESC
                LIMIT {int(top)}
                """,
                params,
            )
            _print_df_table(df_d, f"双人组合榜 (场次 >= {min_games})")


@app.command("sql")
def run_sql(
    query: str = typer.Argument(..., help="DuckDB SQL query to run against arena_analytics.duckdb."),
    config: Path | None = typer.Option(None, "--config", "-c"),
) -> None:
    """Run an ad-hoc DuckDB SQL query over Silver/Gold Arena views."""
    settings = _get_settings(config)
    with ArenaAnalyticsDB(settings) as adb:
        adb.refresh_views()
        df = adb.query_pl(query)
        _print_df_table(df, "DuckDB Query Result")


@app.command("run-phase1")
def run_phase1(
    patch: str = typer.Option("16.23", "--patch", help="Target patch (default: 16.23)."),
    queue_id: int = typer.Option(1750, "--queue", "-q", help="Target Arena queue ID (default: 1750 = 3x6 Arena)."),
    method: str = typer.Option("gmm", "--method", help="Primary soft clustering method: gmm or nmf."),
    k: int | None = typer.Option(None, "--k", help="Optional fixed archetype count K; omit to auto-select from candidates."),
    min_champ_games: int = typer.Option(5, "--min-champ-games", help="Minimum games per champion for profiles & sensitivity."),
    min_pair_games: int = typer.Option(5, "--min-pair-games", help="Minimum games per 2-champ pair for excess synergy."),
    n_splits: int = typer.Option(5, "--folds", help="Number of match-grouped CV folds for M0-M2.5 benchmark."),
    residualize_placement: bool = typer.Option(
        False,
        "--residualize-placement/--no-residualize-placement",
        help="Optionally center placement-sensitive behavioral ratios within each placement rank.",
    ),
    compare_nmf: bool = typer.Option(
        True,
        "--compare-nmf/--no-compare-nmf",
        help="Also run NMF at selected K for cross-method stability comparison when method=gmm.",
    ),
    config: Path | None = typer.Option(None, "--config", "-c"),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
) -> None:
    """Run Phase 1 Arena champion soft reclassification, polymorphism map, M0-M2.5 benchmark & report."""
    from lol_analysis.research.report import run_phase1_pipeline

    _configure_logging(verbose)
    settings = _get_settings(config)

    try:
        artifacts = run_phase1_pipeline(
            settings,
            patch=patch,
            queue_id=queue_id,
            method=method.lower(),
            k=k,
            min_champ_games=min_champ_games,
            min_pair_games=min_pair_games,
            n_splits=n_splits,
            residualize_placement=residualize_placement,
            compare_nmf=compare_nmf,
        )
    except ValueError as exc:
        console.print(f"[bold red]Phase 1 运行中止[/bold red]: {exc}")
        raise typer.Exit(code=1) from exc

    cov = artifacts.coverage
    console.print(
        f"[bold green]Phase 1 研究引擎完成[/bold green] | Patch: [cyan]{patch}[/cyan] (Queue {queue_id}) | "
        f"对局: {cov['matches']} | 小队: {cov['subteams']} | 参与者: {cov['participants']} | "
        f"选定原型数 K={artifacts.clustering.k} ({artifacts.clustering.method.upper()})"
    )
    _print_df_table(
        artifacts.clustering.archetype_summary.select(
            ["archetype_id", "archetype_name", "soft_weight_share", "hard_count", "avg_placement", "win_rate"]
        ),
        f"发现的 {artifacts.clustering.k} 个 3×6 斗魂实证原型",
    )
    bm_all = artifacts.benchmark.metrics.filter(artifacts.benchmark.metrics["slice"] == "all")
    if not bm_all.is_empty():
        _print_df_table(
            bm_all.select(
                ["model", "rmse", "delta_rmse_vs_m0", "r2", "roc_auc", "delta_auc_vs_m0", "brier_score", "p_val_vs_m0_mse"]
            ),
            f"无泄漏 Match-Grouped {artifacts.benchmark.n_splits}-Fold CV 对照基准 (All Squads)",
        )
    console.print(f"  报告路径: [cyan]{artifacts.report_path}[/cyan]")
    console.print(f"  Gold Parquet 输出数: {len(artifacts.parquet_files)} ({artifacts.output_dir})")


@app.command("run-phase2a")
def run_phase2a(
    patch: str = typer.Option("16.23", "--patch", help="Target patch (default: 16.23)."),
    queue_id: int = typer.Option(1750, "--queue", "-q", help="Target Arena queue ID (default: 1750 = 3x6 Arena)."),
    method: str = typer.Option("gmm", "--method", help="Soft clustering method for archetype base: gmm or nmf."),
    k: int = typer.Option(8, "--k", help="Archetype count K (default: 8 from Phase 1 model selection)."),
    min_champ_games: int = typer.Option(30, "--min-champ-games", help="Minimum games per champion."),
    min_triplet_squads: int = typer.Option(30, "--min-triplet-squads", help="Minimum squads per 3-archetype macro triplet."),
    n_splits: int = typer.Option(5, "--folds", help="Match-grouped CV folds."),
    residualize_placement: bool = typer.Option(
        False,
        "--residualize-placement/--no-residualize-placement",
        help="Optionally residualize placement-sensitive behavioral ratios before clustering.",
    ),
    config: Path | None = typer.Option(None, "--config", "-c"),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
) -> None:
    """Run Phase 2A fine-grained champion mechanics, archetype interactions & non-linear M3/M4 benchmark."""
    from lol_analysis.research.report import run_phase2a_pipeline

    _configure_logging(verbose)
    settings = _get_settings(config)

    try:
        artifacts = run_phase2a_pipeline(
            settings,
            patch=patch,
            queue_id=queue_id,
            method=method.lower(),
            k=k,
            min_champ_games=min_champ_games,
            min_triplet_squads=min_triplet_squads,
            n_splits=n_splits,
            residualize_placement=residualize_placement,
        )
    except ValueError as exc:
        console.print(f"[bold red]Phase 2A 运行中止[/bold red]: {exc}")
        raise typer.Exit(code=1) from exc

    cov = artifacts.coverage
    console.print(
        f"[bold green]Phase 2A 研究引擎完成[/bold green] | Patch: [cyan]{patch}[/cyan] (Queue {queue_id}) | "
        f"对局: {cov['matches']:,} | 小队: {cov['subteams']:,} | K={artifacts.benchmark.k}"
    )
    bm_all = artifacts.benchmark.metrics.filter(artifacts.benchmark.metrics["slice"] == "all")
    if not bm_all.is_empty():
        _print_df_table(
            bm_all.select(
                [
                    "model",
                    "rmse",
                    "delta_rmse_vs_m0",
                    "delta_rmse_vs_m25",
                    "r2",
                    "roc_auc",
                    "delta_auc_vs_m0",
                    "brier_score",
                    "p_val_vs_m0_mse",
                    "p_val_vs_m25_mse",
                ]
            ),
            f"Phase 2A 无泄漏 7 模型消融基准 (Match-Grouped {artifacts.benchmark.n_splits}-Fold CV)",
        )
    console.print(f"  报告路径: [cyan]{artifacts.report_path}[/cyan]")
    console.print(f"  Gold Parquet 输出数: {len(artifacts.parquet_files)} ({artifacts.output_dir})")


@app.command("serve")
def serve(
    host: str | None = typer.Option(None, "--host", help="Bind host (default from settings: 127.0.0.1)."),
    port: int | None = typer.Option(None, "--port", help="Bind port (default from settings: 8000)."),
    reload: bool = typer.Option(False, "--reload", help="Enable auto-reload for local development."),
    config: Path | None = typer.Option(None, "--config", "-c"),
) -> None:
    """Start the Riot-compliant Arena Review Web Demo (FastAPI + Uvicorn)."""
    import uvicorn

    from lol_analysis.web.app import create_app

    settings = _get_settings(config)
    bind_host = host or settings.web.host
    bind_port = port or settings.web.port
    console.print(
        f"[bold green]启动 LoL Arena Web Demo[/bold green] | "
        f"本地地址: [cyan]http://{bind_host}:{bind_port}/[/cyan] | "
        f"线上反代路径: [cyan]https://z-foundry.com{settings.web.base_path}/[/cyan]"
    )
    if reload:
        uvicorn.run(
            "lol_analysis.web.app:create_app",
            factory=True,
            host=bind_host,
            port=bind_port,
            reload=True,
        )
    else:
        fastapi_app = create_app(settings=settings)
        uvicorn.run(fastapi_app, host=bind_host, port=bind_port)


def _print_df_table(df, title: str) -> None:
    table = Table(title=title)
    for col in df.columns:
        table.add_column(str(col))
    for row in df.iter_rows():
        table.add_row(*[f"{v:.2%}" if isinstance(v, float) and "rate" in col else str(v) for col, v in zip(df.columns, row, strict=False)])
    console.print(table)


if __name__ == "__main__":
    app()
