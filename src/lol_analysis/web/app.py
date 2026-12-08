"""FastAPI application for LoL Arena Review Web Demo (subpath & riot.txt ready)."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from lol_analysis.config import Settings, load_settings
from lol_analysis.web.service import ArenaWebService

STATIC_DIR = Path(__file__).resolve().parent / "static"


def create_app(
    settings: Settings | None = None,
    riot_client_factory: Any | None = None,
) -> FastAPI:
    cfg = settings or load_settings()
    service = ArenaWebService(cfg, riot_client_factory=riot_client_factory)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        service.close()

    app = FastAPI(
        title=cfg.web.app_name,
        description=(
            "Riot-compliant League of Legends Arena personal match review, "
            "champion & duo overview, and Arena codex."
        ),
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.service = service
    app.state.settings = cfg

    if STATIC_DIR.exists():
        app.mount("/assets", StaticFiles(directory=str(STATIC_DIR)), name="assets")

    @app.get("/", include_in_schema=False)
    def serve_index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/lol-arena", include_in_schema=False)
    def redirect_subpath() -> RedirectResponse:
        return RedirectResponse(url="/lol-arena/", status_code=301)

    @app.get("/riot.txt", response_class=PlainTextResponse)
    def riot_verification() -> PlainTextResponse:
        token = cfg.load_riot_txt()
        if not token:
            raise HTTPException(
                status_code=404,
                detail="riot.txt is not configured yet (set RIOT_TXT_CONTENT or create riot.txt).",
            )
        return PlainTextResponse(content=token)

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return service.get_health()

    @app.get("/api/overview")
    def overview(
        lang: str = Query(default="en", pattern="^(en|zh|ko)$"),
    ) -> dict[str, Any]:
        return service.get_overview(lang=lang)

    @app.get("/api/champions")
    def champions(
        patch: str | None = Query(default=None),
        queue_id: int | None = Query(default=None),
        min_games: int = Query(default=1, ge=1, le=10000),
        search: str = Query(default=""),
        sort: str = Query(default="avg_placement"),
        limit: int = Query(default=200, ge=1, le=300),
    ) -> dict[str, Any]:
        return service.get_champion_stats(
            patch=patch,
            queue_id=queue_id,
            min_games=min_games,
            search=search,
            sort_by=sort,
            limit=limit,
        )

    @app.get("/api/duos")
    def duos(
        patch: str | None = Query(default=None),
        queue_id: int | None = Query(default=None),
        min_games: int = Query(default=1, ge=1, le=10000),
        search: str = Query(default=""),
        limit: int = Query(default=60, ge=1, le=200),
    ) -> dict[str, Any]:
        return service.get_duo_stats(
            patch=patch,
            queue_id=queue_id,
            min_games=min_games,
            search=search,
            limit=limit,
        )

    @app.get("/api/comps")
    def comps(
        patch: str | None = Query(default=None),
        queue_id: int | None = Query(default=None),
        team_size: int | None = Query(default=None, ge=2, le=4),
        min_games: int = Query(default=1, ge=1, le=10000),
        search: str = Query(default=""),
        limit: int = Query(default=60, ge=1, le=200),
    ) -> dict[str, Any]:
        return service.get_comp_stats(
            patch=patch,
            queue_id=queue_id,
            team_size=team_size,
            min_games=min_games,
            search=search,
            limit=limit,
        )

    @app.get("/api/codex/augments")
    def codex_augments(
        patch: str | None = Query(default=None),
        rarity: str = Query(default=""),
        arena_only: bool = Query(default=True),
        search: str = Query(default=""),
    ) -> dict[str, Any]:
        return service.get_codex_augments(
            patch=patch, rarity=rarity, arena_only=arena_only, search=search
        )

    @app.get("/api/codex/items")
    def codex_items(
        patch: str | None = Query(default=None),
        category: str = Query(default="prismatic"),
        search: str = Query(default=""),
    ) -> dict[str, Any]:
        return service.get_codex_items(patch=patch, category=category, search=search)

    @app.get("/api/players/search")
    def search_player(
        riot_id: str = Query(..., min_length=3),
        platform: str = Query(default="kr"),
        mode: str = Query(default="auto", pattern="^(auto|local)$"),
        lang: str = Query(default="en", pattern="^(en|zh|ko)$"),
    ) -> dict[str, Any]:
        try:
            return service.search_player_review(
                riot_id=riot_id, platform=platform, mode=mode, lang=lang
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/matches/{match_id}")
    def match_detail(
        match_id: str,
        lang: str = Query(default="en", pattern="^(en|zh|ko)$"),
    ) -> dict[str, Any]:
        detail = service.get_match_detail(match_id, lang=lang)
        if detail is None:
            msg = (
                f"未找到对局 {match_id}。"
                if lang == "zh"
                else f"매치 {match_id}을(를) 찾을 수 없습니다."
                if lang == "ko"
                else f"Match {match_id} not found."
            )
            raise HTTPException(status_code=404, detail=msg)
        return detail

    @app.get("/api/advisor/champions")
    def advisor_champions(
        patch: str | None = Query(default=None),
        lang: str = Query(default="en", pattern="^(en|zh|ko)$"),
    ) -> dict[str, Any]:
        return service.get_advisor_champions(patch=patch, lang=lang)

    @app.get("/api/advisor/recommend")
    def advisor_recommend(
        picks: str = Query(..., min_length=1, description="Comma-separated 1, 2, or 3 champion IDs or names."),
        bans: str = Query(default="", description="Optional comma-separated banned champion IDs or names."),
        role: str = Query(default="", description="Optional archetype/class filter for candidate recommendations."),
        sort: str = Query(default="total", pattern="^(total|synergy)$"),
        top: int = Query(default=15, ge=1, le=40),
        patch: str | None = Query(default=None),
        lang: str = Query(default="en", pattern="^(en|zh|ko)$"),
    ) -> dict[str, Any]:
        pick_list = [p.strip() for p in picks.split(",") if p.strip()]
        ban_list = [b.strip() for b in bans.split(",") if b.strip()]
        try:
            return service.get_advisor_recommendation(
                picks=pick_list,
                bans=ban_list,
                role=role,
                sort_by=sort,
                top=top,
                patch=patch,
                lang=lang,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/taxonomy")
    def taxonomy_atlas(
        patch: str | None = Query(default=None),
        archetype: str = Query(default=""),
        mechanic: str = Query(default=""),
        search: str = Query(default=""),
        sort: str = Query(default="entropy", pattern="^(entropy|win_rate|avg_placement|games)$"),
        lang: str = Query(default="en", pattern="^(en|zh|ko)$"),
    ) -> dict[str, Any]:
        return service.get_taxonomy_atlas(
            patch=patch,
            archetype=archetype,
            mechanic=mechanic,
            search=search,
            sort_by=sort,
            lang=lang,
        )

    @app.get("/api/champions/{champion_id}")
    def champion_detail(
        champion_id: int,
        patch: str | None = Query(default=None),
        queue_id: int | None = Query(default=1750),
        lang: str = Query(default="en", pattern="^(en|zh|ko)$"),
    ) -> dict[str, Any]:
        detail = service.get_champion_detail(
            champion_id, patch=patch, queue_id=queue_id, lang=lang
        )
        if detail is None:
            msg = (
                f"未找到英雄 {champion_id}。"
                if lang == "zh"
                else f"챔피언 {champion_id}을(를) 찾을 수 없습니다."
                if lang == "ko"
                else f"Champion {champion_id} not found."
            )
            raise HTTPException(status_code=404, detail=msg)
        return detail

    @app.get("/api/anvil/overview")
    def anvil_overview(
        patch: str | None = Query(default=None),
        lang: str = Query(default="en", pattern="^(en|zh|ko)$"),
    ) -> dict[str, Any]:
        try:
            return service.get_anvil_overview(patch=patch, lang=lang)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc

    @app.get("/api/anvil/recommend")
    def anvil_recommend(
        picks: str = Query(..., min_length=1, description="Comma-separated 2 or 3 champion IDs or names."),
        anvil_slots: int = Query(default=1, ge=1, le=3),
        fixed_anvils: str = Query(default=""),
        fixed_escorts: str = Query(default=""),
        bans: str = Query(default=""),
        goal: str = Query(default="top3", pattern="^(top3|top1)$"),
        top: int = Query(default=15, ge=1, le=40),
        patch: str | None = Query(default=None),
        lang: str = Query(default="en", pattern="^(en|zh|ko)$"),
    ) -> dict[str, Any]:
        pick_list = [p.strip() for p in picks.split(",") if p.strip()]
        fa_list = [x.strip() for x in fixed_anvils.split(",") if x.strip()]
        fe_list = [x.strip() for x in fixed_escorts.split(",") if x.strip()]
        ban_list = [b.strip() for b in bans.split(",") if b.strip()]
        try:
            return service.get_anvil_recommendation(
                picks=pick_list,
                anvil_slots=anvil_slots,
                fixed_anvils=fa_list,
                fixed_escorts=fe_list,
                bans=ban_list,
                goal=goal,
                top=top,
                patch=patch,
                lang=lang,
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    return app
