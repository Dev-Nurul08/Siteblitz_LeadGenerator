"""
Contact groups (docs/contact-groups.md): a DERIVED table, rebuilt as a whole by scripts/contact_groups.py.

One row per business record. The primary record of each unique business carries the group, the channel states and the
usable values; a merged duplicate points at its primary (`unique_business_id`) and carries the same group. A record set
aside as personal data has no unique business and no group. Source tables (businesses, source_records, ...) are only
read, never changed; dropping this table loses nothing that a rebuild cannot recreate.
"""

from datetime import datetime
from typing import Optional

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.database import Base


class BusinessContactGroup(Base):
    __tablename__ = "business_contact_groups"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    business_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("businesses.id", ondelete="CASCADE"), unique=True, index=True, nullable=False
    )
    # The primary record's business id; NULL for a record set aside as personal data.
    unique_business_id: Mapped[Optional[int]] = mapped_column(Integer, index=True, nullable=True)
    is_primary: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # 0 none · 1 phone only · 2 e-mail only · 3 phone + e-mail · 4 social / other only; NULL = personal data.
    contact_group: Mapped[Optional[int]] = mapped_column(Integer, index=True, nullable=True)
    phone_state: Mapped[Optional[str]] = mapped_column(String(30), nullable=True)
    email_state: Mapped[Optional[str]] = mapped_column(String(30), nullable=True)
    social_state: Mapped[Optional[str]] = mapped_column(String(30), nullable=True)
    states: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    merge_reasons: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    # Usable values, on the primary row only (members: empty lists).
    phones: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    emails: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    socials: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    other_links: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    problems: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    personal_data: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    do_not_contact: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    rules_version: Mapped[str] = mapped_column(String(30), nullable=False)
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
