"""
integrations/models/integration.py — Integration credential storage model.
Stores OAuth tokens and API keys per user per integration.
"""
from datetime import datetime, timezone
from typing import Optional
from sqlalchemy import String, Text, DateTime
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class IntegrationModel(Base):
    __tablename__ = "integrations"

    id:           Mapped[int]           = mapped_column(primary_key=True, autoincrement=True)
    user_id:      Mapped[str]           = mapped_column(String(64), index=True)
    provider:     Mapped[str]           = mapped_column(String(50), index=True)  # jira, slack, teams, gmail, google_cal, google_drive
    access_token: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    refresh_token:Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    extra_data:   Mapped[Optional[str]] = mapped_column(Text, nullable=True)     # JSON blob
    created_at:   Mapped[datetime]      = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )
    updated_at:   Mapped[datetime]      = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )
