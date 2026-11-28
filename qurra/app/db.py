from __future__ import annotations

import asyncio
import datetime as dt
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    select,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.config import settings


def utcnow() -> dt.datetime:
    """وقت UTC بدون timezone (متوافق مع SQLite و Postgres)."""
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    username: Mapped[str | None] = mapped_column(String(64))
    first_name: Mapped[str | None] = mapped_column(String(128))
    is_premium: Mapped[bool] = mapped_column(Boolean, default=False)
    points: Mapped[int] = mapped_column(Integer, default=0)
    wins: Mapped[int] = mapped_column(Integer, default=0)
    losses: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=utcnow)


class Chat(Base):
    __tablename__ = "chats"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    title: Mapped[str | None] = mapped_column(String(255))
    username: Mapped[str | None] = mapped_column(String(64))
    type: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=utcnow)


class Draw(Base):
    __tablename__ = "draws"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    token: Mapped[str] = mapped_column(String(16), unique=True, index=True)
    chat_id: Mapped[int | None] = mapped_column(BigInteger, index=True)
    creator_id: Mapped[int] = mapped_column(BigInteger, index=True)
    mode: Mapped[str] = mapped_column(String(16), default="quick")  # quick | channel
    title: Mapped[str] = mapped_column(String(200), default="سحب")
    description: Mapped[str | None] = mapped_column(String(4000))
    winners_count: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(16), default="active")  # active | finished
    seed: Mapped[str] = mapped_column(String(128))
    seed_hash: Mapped[str] = mapped_column(String(128))
    snapshot_hash: Mapped[str | None] = mapped_column(String(128))
    settings: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    message_id: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=utcnow)
    ends_at: Mapped[dt.datetime | None] = mapped_column(DateTime)
    finished_at: Mapped[dt.datetime | None] = mapped_column(DateTime)


class Participant(Base):
    __tablename__ = "participants"
    __table_args__ = (UniqueConstraint("draw_id", "user_id", name="uq_participant"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    draw_id: Mapped[int] = mapped_column(ForeignKey("draws.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(BigInteger, index=True)
    tickets: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=utcnow)


class Winner(Base):
    __tablename__ = "winners"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    draw_id: Mapped[int] = mapped_column(ForeignKey("draws.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(BigInteger, index=True)
    position: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=utcnow)


class Contest(Base):
    """مسابقة تصويت: سؤال + خيارات، والفائز هو الخيار الأكثر أصواتًا."""

    __tablename__ = "contests"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    token: Mapped[str] = mapped_column(String(16), unique=True, index=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, index=True)
    creator_id: Mapped[int] = mapped_column(BigInteger, index=True)
    question: Mapped[str] = mapped_column(String(500))
    options: Mapped[list[str]] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(16), default="active")  # active | finished
    winners_count: Mapped[int] = mapped_column(Integer, default=1)
    winners: Mapped[list[int]] = mapped_column(JSON, default=list)
    seed: Mapped[str] = mapped_column(String(128))
    seed_hash: Mapped[str] = mapped_column(String(128))
    snapshot_hash: Mapped[str | None] = mapped_column(String(128))
    message_id: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=utcnow)
    ends_at: Mapped[dt.datetime | None] = mapped_column(DateTime)
    finished_at: Mapped[dt.datetime | None] = mapped_column(DateTime)


class Vote(Base):
    __tablename__ = "votes"
    __table_args__ = (UniqueConstraint("contest_id", "user_id", name="uq_vote"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    contest_id: Mapped[int] = mapped_column(
        ForeignKey("contests.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[int] = mapped_column(BigInteger, index=True)
    option_index: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=utcnow)


engine = create_async_engine(settings.db_url, echo=False, pool_pre_ping=True)
Session = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


async def init_db() -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def ensure_user(session: AsyncSession, tg_user: Any) -> User:
    """يسجّل/يحدّث المستخدم ويعيده — آمن ضد التحديثات المتزامنة."""
    user = await session.get(User, tg_user.id)

    if user is None:
        for attempt in range(3):
            candidate = User(
                id=tg_user.id,
                username=getattr(tg_user, "username", None),
                first_name=getattr(tg_user, "first_name", None),
                is_premium=bool(getattr(tg_user, "is_premium", False)),
            )
            session.add(candidate)
            try:
                await session.flush()
                user = candidate
                break
            except IntegrityError:
                # تحديث آخر سجّل نفس المستخدم في نفس اللحظة
                await session.rollback()
                user = await session.get(User, tg_user.id)
                if user is not None:
                    break
                await asyncio.sleep(0.1 * (attempt + 1))

        if user is None:
            raise RuntimeError(f"تعذر إنشاء المستخدم {tg_user.id}")

    user.username = getattr(tg_user, "username", None)
    user.first_name = getattr(tg_user, "first_name", None)
    user.is_premium = bool(getattr(tg_user, "is_premium", False))
    return user


async def get_draw(session: AsyncSession, token: str) -> Draw | None:
    res = await session.execute(select(Draw).where(Draw.token == token))
    return res.scalar_one_or_none()


async def get_contest(session: AsyncSession, token: str) -> Contest | None:
    res = await session.execute(select(Contest).where(Contest.token == token))
    return res.scalar_one_or_none()


async def ensure_chat(session: AsyncSession, chat: Any) -> Chat:
    """يسجّل/يحدّث القناة أو المجموعة."""
    chat_type = getattr(chat, "type", None)
    if hasattr(chat_type, "value"):
        chat_type = chat_type.value

    obj = await session.get(Chat, chat.id)
    if obj is None:
        obj = Chat(
            id=chat.id,
            title=getattr(chat, "title", None),
            username=getattr(chat, "username", None),
            type=str(chat_type) if chat_type else None,
        )
        session.add(obj)
        await session.flush()
    else:
        obj.title = getattr(chat, "title", None) or obj.title
        obj.username = getattr(chat, "username", None) or obj.username
        obj.type = str(chat_type) if chat_type else obj.type
    return obj
