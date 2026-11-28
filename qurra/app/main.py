from __future__ import annotations

import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from sqlalchemy import select

from app.config import settings
from app.db import Contest, Draw, Participant, Session, User, Winner, get_draw, init_db, utcnow
from app.handlers import setup_routers
from app.middlewares import DbSessionMiddleware, ThrottleMiddleware, UserMiddleware
from app.safety import patch_callback_answer
from app.services.contest import finish_contest
from app.services.engine import finish_draw
from app.web import render_verify_page

log = logging.getLogger(__name__)


def build_bot() -> Bot:
    if not settings.bot_token:
        raise SystemExit("BOT_TOKEN غير موجود. انسخ .env.example إلى .env وضع التوكن.")
    return Bot(settings.bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))


def build_dispatcher() -> Dispatcher:
    patch_callback_answer()
    dp = Dispatcher(storage=MemoryStorage())
    for observer in (dp.message, dp.callback_query):
        observer.middleware(DbSessionMiddleware())
        observer.middleware(UserMiddleware())
    dp.callback_query.middleware(ThrottleMiddleware())
    dp.include_router(setup_routers())
    return dp


async def auto_draw_loop(bot: Bot) -> None:
    """ينهي السحوبات ومسابقات التصويت المنتهية تلقائيًا كل 30 ثانية."""
    while True:
        try:
            async with Session() as session:
                result = await session.execute(
                    select(Draw).where(
                        Draw.status == "active",
                        Draw.ends_at.is_not(None),
                        Draw.ends_at <= utcnow(),
                    )
                )
                for draw in result.scalars().all():
                    if (draw.settings or {}).get("auto", True):
                        await finish_draw(bot, session, draw)
                        log.info("auto-finished draw %s", draw.token)

                contests = await session.execute(
                    select(Contest).where(
                        Contest.status == "active",
                        Contest.ends_at.is_not(None),
                        Contest.ends_at <= utcnow(),
                    )
                )
                for contest in contests.scalars().all():
                    winners = await finish_contest(bot, session, contest)
                    log.info(
                        "auto-finished contest %s winners=%s", contest.token, winners
                    )
        except Exception:
            log.exception("auto draw loop error")
        await asyncio.sleep(30)


async def run_polling() -> None:
    bot = build_bot()
    dp = build_dispatcher()
    await init_db()

    task = asyncio.create_task(auto_draw_loop(bot))
    try:
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        task.cancel()
        await bot.session.close()


def run_webhook() -> None:
    from aiogram.webhook.aiohttp_server import SimpleRequestHandler
    from aiohttp import web

    bot = build_bot()
    dp = build_dispatcher()

    async def health(_request: web.Request) -> web.Response:
        return web.json_response({"ok": True, "service": "qurra-bot"})

    async def verify_page(request: web.Request) -> web.Response:
        token = request.match_info["token"]
        async with Session() as session:
            draw = await get_draw(session, token)
            if draw is None:
                raise web.HTTPNotFound(text="draw not found")

            ids = [
                int(i)
                for i in (
                    await session.execute(
                        select(Participant.user_id).where(Participant.draw_id == draw.id)
                    )
                ).scalars().all()
            ]
            winners = [
                int(i)
                for i in (
                    await session.execute(
                        select(Winner.user_id)
                        .where(Winner.draw_id == draw.id)
                        .order_by(Winner.position)
                    )
                ).scalars().all()
            ]
            users = {}
            if winners:
                rows = await session.execute(select(User).where(User.id.in_(winners)))
                users = {u.id: u for u in rows.scalars().all()}

            page = render_verify_page(draw, ids, winners, users)

        return web.Response(text=page, content_type="text/html")

    app = web.Application()
    app.router.add_get("/", health)
    app.router.add_get("/health", health)
    app.router.add_get("/v/{token}", verify_page)

    SimpleRequestHandler(
        dispatcher=dp,
        bot=bot,
        secret_token=settings.webhook_secret,
    ).register(app, path=settings.webhook_path)

    async def on_startup(_app: web.Application) -> None:
        await init_db()
        await bot.set_webhook(
            settings.webhook_url,
            secret_token=settings.webhook_secret,
            drop_pending_updates=True,
            allowed_updates=dp.resolve_used_update_types(),
        )
        _app["auto_task"] = asyncio.create_task(auto_draw_loop(bot))
        log.info("webhook set: %s", settings.webhook_url)

    async def on_cleanup(_app: web.Application) -> None:
        task = _app.get("auto_task")
        if task:
            task.cancel()
        await bot.delete_webhook()
        await bot.session.close()

    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)

    web.run_app(app, host="0.0.0.0", port=settings.port)


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )
    if settings.mode == "webhook":
        if not settings.base_url:
            raise SystemExit("BASE_URL مطلوب في وضع webhook")
        run_webhook()
    else:
        asyncio.run(run_polling())


if __name__ == "__main__":
    main()
