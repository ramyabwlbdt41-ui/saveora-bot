from aiogram import Router

from app.handlers import common, create, games, join, quick, start, stats, verify


def setup_routers() -> Router:
    root = Router(name="root")
    root.include_router(start.router)
    root.include_router(common.router)
    root.include_router(stats.router)
    root.include_router(quick.router)
    root.include_router(create.router)
    root.include_router(join.router)
    root.include_router(games.router)
    root.include_router(verify.router)
    return root
