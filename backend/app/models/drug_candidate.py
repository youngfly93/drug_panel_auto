"""Anonymous historical text. Only one approved edition can own a locus group."""

from datetime import datetime

from sqlalchemy import JSON, DateTime, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class DrugCandidate(Base):
    __tablename__ = "drug_candidates"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    panel_id: Mapped[str] = mapped_column(String(80), index=True)
    diagnosis: Mapped[str] = mapped_column(String(60))
    gene: Mapped[str] = mapped_column(String(40), index=True)
    scope: Mapped[str] = mapped_column(String(64), index=True)
    active_scope: Mapped[str | None] = mapped_column(String(64), unique=True)
    payload: Mapped[dict] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(16), default="pending")
    version: Mapped[int] = mapped_column(Integer, default=1)
    imported_by: Mapped[int] = mapped_column(Integer)
    reviewed_by: Mapped[int | None] = mapped_column(Integer)
    reason: Mapped[str] = mapped_column(String(300), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime)
    __mapper_args__ = {"version_id_col": version}


class DrugSource(Base):
    __tablename__ = "drug_candidate_sources"

    candidate_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    document_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    location: Mapped[str] = mapped_column(String(80))
