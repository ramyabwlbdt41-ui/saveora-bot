from __future__ import annotations

import html
import logging

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import Contest, User, Vote, utcnow
from app.keyboards import vote_kb
from app.services.draw import hash_ids
from app.services.engine import get_users

log = logging.getLogger(__name__)


async def vote_counts(session: AsyncSession, contest: Contest) -> list[int]:
    counts = [0] * len(contest.options or [])
    res = await session.execute(
        select(Vote.option_index, func.count())
        .where(Vote.contest_id == contest.id)
        .group_by(Vote.option_index)
    )
    for idx, total in res.all():
        if 0 <= int(idx) < len(counts):
            counts[int(idx)] = int(total)
    return counts


async def total_votes(session: AsyncSession, contest: Contest) -> int:
    return sum(await vote_counts(session, contest))


def _bar(count: int, total: int, width: int = 10) -> str:
    filled = int(round(width * count / total)) if total else 0
    return "█" * filled + "░" * (width - filled)


async def contest_text(session: AsyncSession, contest: Contest) -> str:
    counts = await vote_counts(session, contest)
    total = sum(counts)

    lines = [f"🗳 <b>{html.escape(contest.question)}</b>", ""]
    for i, opt in enumerate(contest.options or []):
        lines.append(
            f"{i + 1}️⃣ {html.escape(str(opt))} — <b>{counts[i]}</b>\n"
            f"<code>{_bar(counts[i], total)}</code>"
        )

    lines += ["", f"👥 عدد المصوّتين: <b>{total}</b>"]
    if contest.winners_count > 1:
        lines.append(f"🏆 عدد الخيارات الفائزة: <b>{contest.winners_count}</b>")

    if contest.status == "finished":
        winners = [int(w) for w in (contest.winners or [])]
        lines.append("")
        if winners:
            lines.append("🏁 <b>النتيجة النهائية — الأكثر أصواتًا</b>")
            medals = ["🥇", "🥈", "🥉"]
            for pos, idx in enumerate(winners, 1):
                if not 0 <= idx < len(contest.options or []):
                    continue
                medal = medals[pos - 1] if pos <= 3 else "•"
                opt = html.escape(str(contest.options[idx]))
                lines.append(f"{medal} {opt} — <b>{counts[idx]}</b> صوت")

            top = winners[0]
            tied = [i for i, c in enumerate(counts) if c == counts[top] and i != top]
            if tied:
                lines.append("")
                lines.append("ℹ️ عند التعادل يفوز الخيار الأسبق في القائمة.")
        else:
            lines.append("😕 لم يصوّت أحد في هذه المسابقة.")
        lines += [
            "",
            f"#️⃣ بصمة المصوّتين: <code>{(contest.snapshot_hash or '')[:16]}</code>",
        ]
    else:
        if contest.ends_at:
            lines.append(f"⏳ ينتهي: <b>{contest.ends_at:%Y-%m-%d %H:%M} UTC</b>")
        lines += ["", "صوّت من الأزرار أدناه 👇"]

    return "\n".join(lines)


async def refresh_contest_message(bot: Bot, session: AsyncSession, contest: Contest) -> None:
    if not contest.chat_id or not contest.message_id:
        return
    text = await contest_text(session, contest)
    ended = contest.status != "active"
    try:
        await bot.edit_message_text(
            chat_id=contest.chat_id,
            message_id=contest.message_id,
            text=text,
            reply_markup=vote_kb(contest.token, contest.options or [], ended),
        )
    except TelegramBadRequest as exc:
        log.debug("contest edit failed for %s: %s", contest.token, exc)


async def finish_contest(bot: Bot, session: AsyncSession, contest: Contest) -> list[int]:
    """ينهي التصويت ويعيد فهارس الخيارات الفائزة (الأكثر أصواتًا)."""
    if contest.status != "active":
        return []

    counts = await vote_counts(session, contest)
    if not any(counts):
        return []

    total_options = len(contest.options or [])
    wanted = max(1, min(int(contest.winners_count or 1), total_options))

    # ترتيب حتمي: الأكثر أصواتًا أولًا، وعند التعادل الأسبق في القائمة
    order = sorted(range(total_options), key=lambda i: (-counts[i], i))
    winners = [i for i in order[:wanted] if counts[i] > 0]

    res = await session.execute(select(Vote.user_id).where(Vote.contest_id == contest.id))
    voter_ids = [int(i) for i in res.scalars().all()]

    contest.winners = winners
    contest.snapshot_hash = hash_ids(voter_ids)
    contest.status = "finished"
    contest.finished_at = utcnow()
    await session.commit()
    await refresh_contest_message(bot, session, contest)
    return winners


async def get_contest_users(session: AsyncSession, ids: list[int]) -> dict[int, User]:
    return await get_users(session, ids)
