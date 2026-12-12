import json
from datetime import datetime
from decimal import Decimal

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, TypeDecorator
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


class DecText(TypeDecorator):
    """Decimal を文字列で保存する(SQLiteのfloat化による誤差を避ける)"""
    impl = String
    cache_ok = True

    def process_bind_param(self, v, dialect):
        if v is None:
            return None
        if isinstance(v, float):
            raise TypeError("float は保存できません(Decimal を使用)")
        return str(Decimal(str(v)))

    def process_result_value(self, v, dialect):
        return None if v is None else Decimal(v)


def now():
    return datetime.now().replace(microsecond=0)


class Project(Base):
    __tablename__ = "projects"
    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(30), default="")
    title: Mapped[str] = mapped_column(String(200), default="")
    client: Mapped[str] = mapped_column(String(200), default="")
    honorific: Mapped[str] = mapped_column(String(10), default="御中")
    site: Mapped[str] = mapped_column(String(300), default="")
    valid_until: Mapped[str] = mapped_column(String(10), default="")
    payment_terms: Mapped[str] = mapped_column(Text, default="")
    remarks: Mapped[str] = mapped_column(Text, default="")
    works: Mapped[str] = mapped_column(String(100), default="塗装,足場")   # カンマ区切り
    scaffold_exempt: Mapped[bool] = mapped_column(Boolean, default=False)
    tax_rate: Mapped[Decimal] = mapped_column(DecText, default=Decimal("0.10"))
    round_line: Mapped[str] = mapped_column(String(8), default="floor")
    round_tax: Mapped[str] = mapped_column(String(8), default="floor")
    overhead_rate: Mapped[Decimal] = mapped_column(DecText, default=Decimal("0.08"))
    mgmt_rate: Mapped[Decimal] = mapped_column(DecText, default=Decimal("0"))
    discount: Mapped[int] = mapped_column(Integer, default=0)
    min_margin: Mapped[Decimal] = mapped_column(DecText, default=Decimal("0.15"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)

    buildings = relationship("Building", cascade="all, delete-orphan", order_by="Building.id")
    measurements = relationship("Measurement", cascade="all, delete-orphan", order_by="Measurement.id")
    lines = relationship("LineItem", cascade="all, delete-orphan", order_by="LineItem.sort, LineItem.id")
    photos = relationship("Photo", cascade="all, delete-orphan", order_by="Photo.id")
    revisions = relationship("Revision", cascade="all, delete-orphan", order_by="Revision.number")


class Building(Base):
    __tablename__ = "buildings"
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(100))
    floors: Mapped[int] = mapped_column(Integer, default=2)
    height: Mapped[Decimal | None] = mapped_column(DecText, nullable=True)
    perimeter: Mapped[Decimal | None] = mapped_column(DecText, nullable=True)


class Measurement(Base):
    __tablename__ = "measurements"
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    building_id: Mapped[int] = mapped_column(ForeignKey("buildings.id", ondelete="CASCADE"))
    key: Mapped[str] = mapped_column(String(20))
    label: Mapped[str] = mapped_column(String(100), default="")
    w: Mapped[Decimal] = mapped_column(DecText, default=Decimal(0))
    h: Mapped[Decimal] = mapped_column(DecText, default=Decimal(1))
    n: Mapped[Decimal] = mapped_column(DecText, default=Decimal(1))
    sign: Mapped[int] = mapped_column(Integer, default=1)
    jw: Mapped[Decimal | None] = mapped_column(DecText, nullable=True)
    jd: Mapped[Decimal | None] = mapped_column(DecText, nullable=True)
    source: Mapped[str] = mapped_column(String(10), default="manual")
    verified: Mapped[bool] = mapped_column(Boolean, default=True)
    photo_id: Mapped[int | None] = mapped_column(ForeignKey("photos.id", ondelete="SET NULL"), nullable=True)
    note: Mapped[str] = mapped_column(String(300), default="")


class LineItem(Base):
    __tablename__ = "lines"
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    building_id: Mapped[int | None] = mapped_column(ForeignKey("buildings.id", ondelete="CASCADE"), nullable=True)
    phase: Mapped[str] = mapped_column(String(30), default="")
    code: Mapped[str] = mapped_column(String(20), default="FREE")
    section: Mapped[str] = mapped_column(String(30), default="共通・その他")
    name: Mapped[str] = mapped_column(String(200))
    spec: Mapped[str] = mapped_column(String(200), default="")
    unit: Mapped[str] = mapped_column(String(10), default="式")
    unit_price: Mapped[int] = mapped_column(Integer, default=0)
    qty_key: Mapped[str | None] = mapped_column(String(20), nullable=True)
    qty_manual: Mapped[Decimal | None] = mapped_column(DecText, nullable=True)
    factor: Mapped[Decimal] = mapped_column(DecText, default=Decimal(1))
    cost_price: Mapped[int | None] = mapped_column(Integer, nullable=True)
    basis: Mapped[str] = mapped_column(String(300), default="")
    sort: Mapped[int] = mapped_column(Integer, default=0)


class CatalogRow(Base):
    __tablename__ = "catalog"
    code: Mapped[str] = mapped_column(String(20), primary_key=True)
    work: Mapped[str] = mapped_column(String(20))
    section: Mapped[str] = mapped_column(String(30))
    name: Mapped[str] = mapped_column(String(200))
    spec: Mapped[str] = mapped_column(String(200), default="")
    unit: Mapped[str] = mapped_column(String(10))
    price: Mapped[int] = mapped_column(Integer)
    pmin: Mapped[int] = mapped_column(Integer)
    pmax: Mapped[int] = mapped_column(Integer)
    role: Mapped[str | None] = mapped_column(String(30), nullable=True)
    qty_key: Mapped[str | None] = mapped_column(String(20), nullable=True)
    factor: Mapped[Decimal] = mapped_column(DecText, default=Decimal(1))
    coverage: Mapped[Decimal | None] = mapped_column(DecText, nullable=True)
    pack_kg: Mapped[Decimal | None] = mapped_column(DecText, nullable=True)


class Photo(Base):
    __tablename__ = "photos"
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    building_id: Mapped[int | None] = mapped_column(ForeignKey("buildings.id", ondelete="SET NULL"), nullable=True)
    name: Mapped[str] = mapped_column(String(200), default="")
    sha256: Mapped[str] = mapped_column(String(64))
    ahash: Mapped[str | None] = mapped_column(String(16), nullable=True)
    taken_at: Mapped[str | None] = mapped_column(String(25), nullable=True)
    width: Mapped[int] = mapped_column(Integer, default=0)
    height: Mapped[int] = mapped_column(Integer, default=0)
    blur: Mapped[float | None] = mapped_column(nullable=True)
    brightness: Mapped[float | None] = mapped_column(nullable=True)
    part: Mapped[str] = mapped_column(String(30), default="")
    face: Mapped[str] = mapped_column(String(50), default="")
    tags_json: Mapped[str] = mapped_column(Text, default="[]")
    note: Mapped[str] = mapped_column(String(300), default="")
    ai_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)

    @property
    def tags(self) -> list[str]:
        try:
            return list(json.loads(self.tags_json or "[]"))
        except ValueError:
            return []


class Revision(Base):
    __tablename__ = "revisions"
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    number: Mapped[int] = mapped_column(Integer)
    issued_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    total: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))
    snapshot: Mapped[str] = mapped_column(Text)
    ack: Mapped[str] = mapped_column(Text, default="")
