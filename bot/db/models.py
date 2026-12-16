"""ORM-модели CryptoPulse: users, subscriptions, achievements."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from bot.db.base import Base


class User(Base):
    """Пользователь бота. Первичный ключ — Telegram ID."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    username: Mapped[str | None] = mapped_column(String(64), nullable=True)
    first_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    region: Mapped[str | None] = mapped_column(String(64), nullable=True)
    is_admin: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    last_active_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    subscriptions: Mapped[list["Subscription"]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    achievements: Mapped[list["Achievement"]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )

    def __repr__(self) -> str:
        return f"<User id={self.id} username={self.username!r}>"


class Subscription(Base):
    """Подписка пользователя на монету: порог + период проверки."""

    __tablename__ = "subscriptions"

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid, primary_key=True, default=uuid.uuid4
    )
    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # Символ для пользователя: "BTC"
    ticker: Mapped[str] = mapped_column(String(20), nullable=False)
    # ID монеты в CoinGecko для запросов: "bitcoin"
    coin_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    # Человекочитаемое имя: "Bitcoin"
    coin_name: Mapped[str] = mapped_column(String(128), nullable=False)

    threshold_percent: Mapped[Decimal] = mapped_column(
        Numeric(10, 4), nullable=False
    )
    check_interval_minutes: Mapped[int] = mapped_column(Integer, nullable=False)
    is_active: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="true", nullable=False
    )
    last_price: Mapped[Decimal | None] = mapped_column(
        Numeric(24, 10), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    # Когда следующая проверка — по этому полю планировщик находит "просроченные"
    next_check_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )

    user: Mapped[User] = relationship(back_populates="subscriptions")

    @property
    def label(self) -> str:
        """Краткая метка подписки для списков и кнопок."""
        return f"{self.ticker} ±{self.threshold_percent}% / {self.interval_label}"

    @property
    def interval_label(self) -> str:
        """Человекочитаемый период проверки."""
        from bot.utils import interval_label

        return interval_label(self.check_interval_minutes)

    def __repr__(self) -> str:
        return f"<Subscription {self.ticker} user={self.user_id}>"


class Achievement(Base):
    """Разблокированное достижение пользователя."""

    __tablename__ = "achievements"
    __table_args__ = (
        UniqueConstraint("user_id", "achievement_type", name="uq_user_achievement"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid, primary_key=True, default=uuid.uuid4
    )
    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    achievement_type: Mapped[str] = mapped_column(String(48), nullable=False)
    unlocked_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    # Дополнительно: контекст разблокировки (например, текст ошибки/описание)
    details: Mapped[str | None] = mapped_column(Text, nullable=True)

    user: Mapped[User] = relationship(back_populates="achievements")
