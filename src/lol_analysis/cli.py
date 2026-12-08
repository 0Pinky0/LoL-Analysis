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


@app.command("advise")
def advise(
    pick: list[str] = typer.Option(
        [],
        "--pick",
        "-p",
        help="Picked teammate champion(s) (1, 2, or 3; supports 中文称号/本名/英文名/ID, repeatable).",
    ),
    ban: list[str] = typer.Option(
        [],
        "--ban",
        "-b",
        help="Banned or unavailable champion(s) to exclude (repeatable).",
    ),
    role: str | None = typer.Option(
        None,
        "--role",
        "-r",
        help="Optional role/archetype filter for candidate recommendations (e.g. 软辅, 远程, 前排, MARKSMAN).",
    ),
    sort_by: str = typer.Option(
        "total",
        "--sort",
        help="Ranking mode for 2-pick recommendations: 'total' (overall Top3 rate) or 'synergy' (pure comp fit).",
    ),
    top: int = typer.Option(12, "--top", "-n", help="Number of recommendations to display."),
    patch: str = typer.Option("16.23", "--patch", help="Target patch (default: 16.23)."),
    queue_id: int = typer.Option(1750, "--queue", "-q", help="Target Arena queue ID (default: 1750)."),
    k: int = typer.Option(8, "--k", help="Archetype count K (default: 8)."),
    rebuild_model: bool = typer.Option(
        False,
        "--rebuild-model",
        help="Force retraining and caching `advisor_model.json` from latest Silver data.",
    ),
    config: Path | None = typer.Option(None, "--config", "-c"),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
) -> None:
    """Interactive 3-man Arena Squad Recommender & Comp Diagnostics (1-pick, 2-pick, or 3-pick)."""
    from lol_analysis.research.advisor import ArenaSquadAdvisor

    _configure_logging(verbose)
    settings = _get_settings(config)

    if len(pick) not in (1, 2, 3):
        console.print("[bold red]参数错误[/bold red]: 请通过 `--pick` 传入 1、2 或 3 名英雄（例如 `-p 腕豪 -p 金克丝`）。")
        raise typer.Exit(code=1)

    try:
        advisor = ArenaSquadAdvisor.load_or_build(
            settings,
            patch=patch,
            queue_id=queue_id,
            k=k,
            force_rebuild=rebuild_model,
        )
        picked_ids = [advisor.resolve_champion(p) for p in pick]
        banned_ids = [advisor.resolve_champion(b) for b in ban]
    except ValueError as exc:
        console.print(f"[bold red]解析失败[/bold red]: {exc}")
        raise typer.Exit(code=1) from exc

    console.print(
        f"[bold cyan]斗魂 3×6 阵容顾问[/bold cyan] | Patch [cyan]{advisor.patch}[/cyan] "
        f"(基于 {advisor.n_matches:,} 局 / {advisor.n_squads:,} 支小队训练，M3c 机制+原型交互模型)"
    )

    if len(picked_ids) == 2:
        res = advisor.recommend_third(
            picked_ids,
            exclude=banned_ids,
            role_filter=role,
            sort_by=sort_by.lower(),
            top_n=top,
            bottom_n=5,
        )
        console.print(
            f"已选 2 人核心: [bold]{res.picked_names_zh[0]}[/bold] ({res.picked_archetypes[0]}) + "
            f"[bold]{res.picked_names_zh[1]}[/bold] ({res.picked_archetypes[1]})"
        )
        for note in res.core_diagnosis:
            console.print(f"  [yellow]•[/yellow] {note}")

        t_rec = Table(title=f"推荐第 3 人补位 Top {len(res.recommendations)}（排序: {res.sort_by}）")
        t_rec.add_column("评级", justify="center")
        t_rec.add_column("推荐英雄")
        t_rec.add_column("实证原型")
        t_rec.add_column("单卡 Top3", justify="right")
        t_rec.add_column("预测总 Top3", justify="right")
        t_rec.add_column("机制/原型超额", justify="right")
        t_rec.add_column("预测均名次", justify="right")
        t_rec.add_column("核心补齐理由")
        for r in res.recommendations:
            ev_tag = ""
            if r.pair_evidence:
                best_ev = max(r.pair_evidence, key=lambda e: e["eb_delta_win"])
                ev_tag = f" | 史证:{best_ev['pair']}({best_ev['games']}局,{best_ev['eb_delta_win']*100:+.1f}%)"
            t_rec.add_row(
                r.grade,
                f"{r.name_zh} ({r.title_zh})" if r.title_zh else r.name_zh,
                r.top1_archetype,
                f"{r.solo_win_rate * 100:.1f}%",
                f"{r.predicted_win_rate * 100:.1f}%",
                f"{r.excess_synergy_win * 100:+.2f}%",
                f"{r.predicted_placement:.2f}",
                " · ".join(r.reasons) + ev_tag,
            )
        console.print(t_rec)

        if res.avoid_candidates:
            t_av = Table(title="避坑警示（机制/原型负协同最严重 Top 5）")
            t_av.add_column("英雄")
            t_av.add_column("实证原型")
            t_av.add_column("预测总 Top3", justify="right")
            t_av.add_column("机制/原型超额", justify="right")
            t_av.add_column("冲突警示")
            for a in res.avoid_candidates:
                t_av.add_row(
                    a.name_zh,
                    a.top1_archetype,
                    f"{a.predicted_win_rate * 100:.1f}%",
                    f"{a.excess_synergy_win * 100:+.2f}%",
                    "；".join(a.warnings) or "结构重叠度过高",
                )
            console.print(t_av)

    elif len(picked_ids) == 1:
        sp = advisor.recommend_from_one(
            picked_ids[0],
            exclude=banned_ids,
            role_filter=role,
            top_n=top,
            n_blueprints=6,
        )
        console.print(
            f"锚定核心: [bold]{sp.picked_name_zh}[/bold] | 主原型: [cyan]{sp.picked_archetype}[/cyan] "
            f"| 次原型: {sp.picked_secondary_archetype} | 多态熵: {sp.polymorphism_entropy:.3f} | "
            f"单卡 EB Top3: {sp.solo_win_rate * 100:.1f}%"
        )

        t_p = Table(title=f"最佳 2 号位搭档 Top {len(sp.best_partners)}")
        t_p.add_column("搭档英雄")
        t_p.add_column("实证原型")
        t_p.add_column("单卡 Top3", justify="right")
        t_p.add_column("3人期望 Top3", justify="right")
        t_p.add_column("期望协同增量", justify="right")
        t_p.add_column("原型配对历史超额", justify="right")
        for pr in sp.best_partners:
            t_p.add_row(
                f"{pr['name_zh']} ({pr['title_zh']})" if pr["title_zh"] else pr["name_zh"],
                pr["top1_archetype"],
                f"{pr['solo_win_rate'] * 100:.1f}%",
                f"{pr['expected_3man_win_rate'] * 100:.1f}%",
                f"{pr['expected_synergy_win'] * 100:+.2f}%",
                f"{pr['archetype_pair_excess'] * 100:+.2f}%",
            )
        console.print(t_p)

        t_bp = Table(title="推荐完整 3 人成型蓝图（不同宏观结构）")
        t_bp.add_column("评级", justify="center")
        t_bp.add_column("3 人阵容")
        t_bp.add_column("实证原型结构")
        t_bp.add_column("预测 Top3", justify="right")
        t_bp.add_column("超额协同", justify="right")
        t_bp.add_column("预测均名次", justify="right")
        t_bp.add_column("核心优势")
        for bp in sp.blueprints:
            t_bp.add_row(
                bp.grade,
                " + ".join(bp.champion_names_zh),
                " / ".join(bp.archetype_names),
                f"{bp.predicted_win_rate * 100:.1f}%",
                f"{bp.excess_synergy_win * 100:+.2f}%",
                f"{bp.predicted_placement:.2f}",
                " · ".join(bp.summary_reasons),
            )
        console.print(t_bp)

    else:
        ev = advisor.evaluate_squad(picked_ids)
        console.print(
            f"3 人完整阵容诊断: [bold]{' + '.join(ev.champion_names_zh)}[/bold] | "
            f"综合评级: [bold green]{ev.grade}[/bold green] | "
            f"预测 Top3: [cyan]{ev.predicted_win_rate * 100:.1f}%[/cyan] "
            f"(单卡期望 {ev.m0_expected_win_rate * 100:.1f}% + 阵容协同 {ev.excess_synergy_win * 100:+.2f}%) | "
            f"预测均名次: {ev.predicted_placement:.2f}"
        )
        console.print(f"  实证原型: {' / '.join(ev.archetype_names)}")
        if ev.strengths:
            console.print(f"  [green]阵容亮点[/green]: {'；'.join(ev.strengths)}")
        if ev.warnings:
            console.print(f"  [bold red]风险警示[/bold red]: {'；'.join(ev.warnings)}")

        t_ax = Table(title="战术维度协同归因拆解（相对 M0 单卡基线）")
        t_ax.add_column("战术维度")
        t_ax.add_column("Top3 胜率贡献", justify="right")
        for ax, val in sorted(ev.axis_contributions_win.items(), key=lambda kv: kv[1], reverse=True):
            t_ax.add_row(ax, f"{val * 100:+.2f}%")
        console.print(t_ax)

        if ev.pair_evidence:
            t_ev = Table(title="队内历史双人组合证据（万局样本 >= 10 局）")
            t_ev.add_column("双人组合")
            t_ev.add_column("同队场次", justify="right")
            t_ev.add_column("实际 Top3", justify="right")
            t_ev.add_column("期望 Top3", justify="right")
            t_ev.add_column("EB 超额", justify="right")
            for pe in ev.pair_evidence:
                t_ev.add_row(
                    pe["pair"],
                    str(pe["games"]),
                    f"{pe['raw_win_rate'] * 100:.1f}%",
                    f"{pe['expected_win_rate'] * 100:.1f}%",
                    f"{pe['eb_delta_win'] * 100:+.2f}%",
                )
            console.print(t_ev)

        swaps = advisor.suggest_swaps(picked_ids, exclude=banned_ids, top_n=5)
        if swaps:
            t_sw = Table(title="单人替换优化建议 Top 5")
            t_sw.add_column("换下")
            t_sw.add_column("换上")
            t_sw.add_column("新原型")
            t_sw.add_column("新预测 Top3", justify="right")
            t_sw.add_column("胜率净增", justify="right")
            t_sw.add_column("主要改善维度")
            for sw in swaps:
                t_sw.add_row(
                    sw.replace_out_name_zh,
                    sw.replace_in_name_zh,
                    sw.replace_in_archetype,
                    f"{sw.new_predicted_win_rate * 100:.1f}%",
                    f"{sw.delta_win_rate * 100:+.2f}%",
                    " · ".join(sw.reasons),
                )
            console.print(t_sw)


@app.command("run-anvil-study")
def run_anvil_study(
    patch: str = typer.Option("16.23", "--patch", help="Target patch (default: 16.23)."),
    queue_id: int = typer.Option(1750, "--queue", "-q", help="Target Arena queue ID (default: 1750)."),
    k: int = typer.Option(8, "--k", help="Archetype count K (default: 8)."),
    min_anvil_games: int = typer.Option(50, "--min-anvil-games", help="Min ITT Stat Anvil games for champion rankings."),
    n_splits: int = typer.Option(5, "--folds", help="Match-grouped CV folds for X=1/2/3 verification."),
    config: Path | None = typer.Option(None, "--config", "-c"),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
) -> None:
    """Run dedicated Stat Anvil (锻体流) ITT differential study, train anvil_model.json & write report."""
    from lol_analysis.research.anvil import run_anvil_study_pipeline

    _configure_logging(verbose)
    settings = _get_settings(config)

    try:
        art = run_anvil_study_pipeline(
            settings,
            patch=patch,
            queue_id=queue_id,
            k=k,
            min_anvil_games=min_anvil_games,
            n_splits=n_splits,
        )
    except ValueError as exc:
        console.print(f"[bold red]锻体专题研究中止[/bold red]: {exc}")
        raise typer.Exit(code=1) from exc

    console.print(
        f"[bold green]锻体流专题研究完成[/bold green] | Patch: [cyan]{patch}[/cyan] | "
        f"模型缓存: [cyan]{art.model_path}[/cyan]"
    )
    _print_df_table(art.regime_summary, "X = 0 / 1 / 2 / 3 锻体小队风险-收益基准")
    _print_df_table(art.cv_metrics, "分模式锻体阵容模型 Match-Grouped CV 无泄漏验证")
    console.print(f"  专题报告: [cyan]{art.report_path}[/cyan]")
    console.print(f"  Gold Parquet 输出数: {len(art.parquet_files)} ({art.output_dir})")


@app.command("advise-anvil")
def advise_anvil(
    anvil_slots: int = typer.Option(1, "--anvil-slots", "-x", help="Target number of Stat Anvil players in squad (1, 2, or 3)."),
    anvil: list[str] = typer.Option([], "--anvil", "-a", help="Picked teammate(s) anchored as Stat Anvil carrier (repeatable)."),
    std: list[str] = typer.Option([], "--std", "-s", help="Picked teammate(s) anchored as Standard-build escort (repeatable)."),
    pick: list[str] = typer.Option([], "--pick", "-p", help="3 picked champions (to rank WHO should run Stat Anvil), or 1 champion with --champ."),
    champ: str | None = typer.Option(None, "--champ", help="Inspect a single champion's ITT Stat Anvil vs Standard profile."),
    ban: list[str] = typer.Option([], "--ban", "-b", help="Banned/excluded champions (repeatable)."),
    goal: str = typer.Option("top3", "--goal", "-g", help="Optimization target: 'top3' (稳前3) or 'top1' (搏吃鸡)."),
    top: int = typer.Option(10, "--top", "-n", help="Number of rows to display."),
    patch: str = typer.Option("16.23", "--patch", help="Target patch (default: 16.23)."),
    queue_id: int = typer.Option(1750, "--queue", "-q", help="Target Arena queue ID (default: 1750)."),
    k: int = typer.Option(8, "--k", help="Archetype count K (default: 8)."),
    rebuild_model: bool = typer.Option(False, "--rebuild-model", help="Rebuild anvil_model.json from Silver data."),
    config: Path | None = typer.Option(None, "--config", "-c"),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
) -> None:
    """Dedicated Stat Anvil (锻体流) single-champion lookup & X∈{1,2,3} anchored squad recommender."""
    from lol_analysis.research.anvil import StatAnvilAdvisor

    _configure_logging(verbose)
    settings = _get_settings(config)

    try:
        adv = StatAnvilAdvisor.load_or_build(
            settings, patch=patch, queue_id=queue_id, k=k, force_rebuild=rebuild_model
        )
        banned_ids = [adv.resolve_champion(b) for b in ban]
    except ValueError as exc:
        console.print(f"[bold red]初始化失败[/bold red]: {exc}")
        raise typer.Exit(code=1) from exc

    goal_norm = goal.strip().lower()
    if goal_norm not in ("top3", "top1"):
        console.print("[bold red]参数错误[/bold red]: `--goal` 仅支持 `top3` 或 `top1`。")
        raise typer.Exit(code=1)

    # Mode 1: Single-champion Stat Anvil differential lookup
    if champ:
        try:
            cid = adv.resolve_champion(champ)
        except ValueError as exc:
            console.print(f"[bold red]英雄解析失败[/bold red]: {exc}")
            raise typer.Exit(code=1) from exc
        p = adv.get_champion_anvil_profile(cid)
        console.print(
            f"[bold cyan]单英雄锻体画像[/bold cyan] | [bold]{p['name_zh']} ({p['title_zh'] or p['name_en']})[/bold] | "
            f"原型: {p['top1_archetype']} | 锻体评级: [bold green]{p['anvil_tier']}[/bold green]"
        )
        t_c = Table(title="常规出装 vs 意向锻体(ITT) vs 成型上限")
        t_c.add_column("维度")
        t_c.add_column("数值", justify="right")
        t_c.add_row("总场次 / 意向锻体场次 (锻体率)", f"{p['total_games']} / {p['anvil_itt_games']} ({p['anvil_pick_rate']*100:.1f}%)")
        t_c.add_row("碎片之刃(220012)成型率 (EB)", f"{p['eb_sb_completion_rate']*100:.1f}%")
        t_c.add_row("常规出装 Top3 / 吃鸡 / 均名次 (EB)", f"{p['eb_std_top3']*100:.1f}% / {p['eb_std_top1']*100:.1f}% / {p['eb_std_place']:.2f}")
        t_c.add_row("意向锻体 ITT Top3 / 吃鸡 / 均名次 (EB)", f"{p['eb_anvil_top3']*100:.1f}% / {p['eb_anvil_top1']*100:.1f}% / {p['eb_anvil_place']:.2f}")
        t_c.add_row("ITT 相对常规净增 (Top3 / 吃鸡)", f"{p['eb_itt_lift_top3']*100:+.2f}% / {p['eb_itt_lift_top1']*100:+.2f}% (Z_t1={p['z_itt_top1']:+.2f})")
        if p.get("cond_sb_top1") is not None:
            t_c.add_row("条件上限：成型后 Top3 / 吃鸡 (含幸存偏差)", f"{p['cond_sb_top3']*100:.1f}% / {p['cond_sb_top1']*100:.1f}%")
        t_c.add_row("1锻局做常规护航表现 (前3 / 吃鸡 / 带成型率)", f"{p['eb_escort_x1_top3']*100:.1f}% / {p['eb_escort_x1_top1']*100:.1f}% / {p['eb_escort_x1_carrier_sb']*100:.1f}% (n={p['escort_x1_games']})")
        t_c.add_row("2锻局做单人兜底表现 (前3 / 吃鸡)", f"{p['eb_escort_x2_top3']*100:.1f}% / {p['eb_escort_x2_top1']*100:.1f}% (n={p['escort_x2_games']})")
        console.print(t_c)
        return

    # Mode 2: 3 picked champions -> rank WHO should run Stat Anvil given X
    if len(pick) == 3 and not anvil and not std:
        try:
            cids = [adv.resolve_champion(p) for p in pick]
            assigns = adv.evaluate_anvil_assignments(cids, anvil_slots=anvil_slots, goal=goal_norm)
        except ValueError as exc:
            console.print(f"[bold red]评估失败[/bold red]: {exc}")
            raise typer.Exit(code=1) from exc

        console.print(
            f"[bold cyan]3 人阵容锻体位最优分配[/bold cyan] | 目标锻体人数: [bold]X={anvil_slots}[/bold] | 排序目标: {goal_norm}"
        )
        t_as = Table(title=f"所有 C(3,{anvil_slots}) 种锻体分工方案对比")
        t_as.add_column("锻体位 (Anvil)")
        t_as.add_column("常规护航位 (Standard)")
        t_as.add_column("预测前3", justify="right")
        t_as.add_column("预测吃鸡", justify="right")
        t_as.add_column("预测均名次", justify="right")
        t_as.add_column("锻体成型率", justify="right")
        t_as.add_column("分工评估说明")
        for a in assigns:
            t_as.add_row(
                " + ".join(a.anvil_names_zh),
                " + ".join(a.escort_names_zh) if a.escort_names_zh else "（全员锻体）",
                f"{a.predicted_top3*100:.1f}%",
                f"{a.predicted_top1*100:.1f}%",
                f"{a.predicted_place:.2f}",
                f"{a.predicted_carrier_sb_rate*100:.1f}%",
                " | ".join(a.notes),
            )
        console.print(t_as)
        return

    # Mode 3: 2 picked teammates with explicit --anvil / --std roles -> recommend Slot #3 & show shift vs X=0
    if len(anvil) + len(std) == 2:
        try:
            anv_ids = [adv.resolve_champion(x) for x in anvil]
            std_ids = [adv.resolve_champion(x) for x in std]
            res = adv.recommend_third_anchored(
                fixed_anvil_ids=anv_ids,
                fixed_escort_ids=std_ids,
                anvil_slots=anvil_slots,
                exclude=banned_ids,
                goal=goal_norm,
                top_n=top,
                bottom_n=5,
            )
        except ValueError as exc:
            console.print(f"[bold red]推荐失败[/bold red]: {exc}")
            raise typer.Exit(code=1) from exc

        role_zh = "锻体核心位 (Anvil)" if res.target_slot_role == "anvil" else "常规护航/兜底位 (Standard)"
        anv_str = " + ".join(adv.champions[i]["name_zh"] for i in res.fixed_anvil_ids) or "无"
        std_str = " + ".join(adv.champions[i]["name_zh"] for i in res.fixed_escort_ids) or "无"
        console.print(
            f"[bold cyan]锚定 X={res.anvil_slots} 锻体阵容补位推荐[/bold cyan] | "
            f"已定锻体位: [magenta]{anv_str}[/magenta] | 已定常规位: [green]{std_str}[/green] | "
            f"待补第 3 人角色: [bold yellow]{role_zh}[/bold yellow] | 目标: {res.goal}"
        )
        for ins in res.shift_insights:
            console.print(f"  [yellow]•[/yellow] {ins}")

        t_r = Table(title=f"推荐第 3 人（{role_zh}）Top {len(res.recommendations)}（附相对 0 锻常规排位变化）")
        t_r.add_column("推荐英雄")
        t_r.add_column("实证原型")
        t_r.add_column("锻体评级")
        t_r.add_column("预测前3", justify="right")
        t_r.add_column("预测吃鸡", justify="right")
        t_r.add_column("预测成型率", justify="right")
        t_r.add_column("0锻位次→变化", justify="right")
        t_r.add_column("核心依据")
        for r in res.recommendations:
            shift_str = (
                f"#{r.rank_x0} ({r.rank_shift_vs_x0:+d})"
                if (r.rank_x0 is not None and r.rank_shift_vs_x0 is not None)
                else "—"
            )
            t_r.add_row(
                f"{r.name_zh} ({r.title_zh})" if r.title_zh else r.name_zh,
                r.top1_archetype,
                r.anvil_tier,
                f"{r.predicted_top3*100:.1f}%",
                f"{r.predicted_top1*100:.1f}%",
                f"{r.predicted_carrier_sb_rate*100:.1f}%",
                shift_str,
                " · ".join(r.reasons),
            )
        console.print(t_r)

        if res.biggest_risers_vs_x0:
            riser_txt = "、".join(
                f"{r.name_zh}({r.top1_archetype}, {r.rank_shift_vs_x0:+d}位)"
                for r in res.biggest_risers_vs_x0
            )
            faller_txt = "、".join(
                f"{r.name_zh}({r.top1_archetype}, {r.rank_shift_vs_x0:+d}位)"
                for r in res.biggest_fallers_vs_x0
            )
            console.print(f"  [bold green]相对 0 锻顺位飙升最多[/bold green]: {riser_txt}")
            console.print(f"  [bold red]相对 0 锻顺位暴跌最多[/bold red]: {faller_txt}")
        return

    # Mode 4: Default overview leaderboard when no 2-man/3-man picks supplied
    console.print(
        f"[bold cyan]锻体流单卡推荐总览[/bold cyan] | 目标: {goal_norm} | "
        "提示：传入 `--anvil A --std B -x 1` 可查 2 补 3 推荐，传入 `-p A -p B -p C -x 1` 可查谁该锻体，传入 `--champ A` 可查单卡明细。"
    )
    elig = [c for c in adv.champions.values() if int(c["anvil_itt_games"]) >= 40 and int(c["champion_id"]) not in banned_ids]
    sort_key = "eb_itt_lift_top1" if goal_norm == "top1" else "eb_itt_lift_top3"
    elig.sort(key=lambda c: float(c[sort_key]), reverse=True)
    t_ov = Table(title=f"最佳锻体单卡 Top {min(top, len(elig))}（按 {sort_key} 排序，ITT 场次 >= 40）")
    t_ov.add_column("英雄")
    t_ov.add_column("评级")
    t_ov.add_column("实证原型")
    t_ov.add_column("锻体局数", justify="right")
    t_ov.add_column("成型率", justify="right")
    t_ov.add_column("ITT前3(净增)", justify="right")
    t_ov.add_column("ITT吃鸡(净增)", justify="right")
    for c in elig[:top]:
        t_ov.add_row(
            c["name_zh"],
            c["anvil_tier"],
            c["top1_archetype"],
            str(c["anvil_itt_games"]),
            f"{c['eb_sb_completion_rate']*100:.1f}%",
            f"{c['eb_anvil_top3']*100:.1f}% ({c['eb_itt_lift_top3']*100:+.1f}%)",
            f"{c['eb_anvil_top1']*100:.1f}% ({c['eb_itt_lift_top1']*100:+.1f}%)",
        )
    console.print(t_ov)


@app.command("serve")
def serve(
    host: str | None = typer.Option(None, "--host", help="Bind host (default from settings: 127.0.0.1)."),
    port: int | None = typer.Option(None, "--port", help="Bind port (default from settings: 8000)."),
    reload: bool = typer.Option(False, "--reload", help="Enable auto-reload for local development."),
    enable_local_anvil: bool = typer.Option(
        False,
        "--enable-local-anvil",
        help="Enable local-only private Stat Anvil Lab endpoints & tab (never use on public deployments).",
    ),
    config: Path | None = typer.Option(None, "--config", "-c"),
) -> None:
    """Start the Arena Review Web Demo (FastAPI + Uvicorn)."""
    import os

    import uvicorn

    from lol_analysis.web.app import create_app

    settings = _get_settings(config)
    if enable_local_anvil:
        settings.web.enable_local_anvil = True
        os.environ["LOL_ENABLE_LOCAL_ANVIL"] = "1"
    bind_host = host or settings.web.host
    bind_port = port or settings.web.port
    mode_tag = " [yellow](LOCAL PRIVATE ANVIL LAB ENABLED)[/yellow]" if settings.web.enable_local_anvil else ""
    console.print(
        f"[bold green]启动 LoL Arena Web Demo[/bold green]{mode_tag} | "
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
