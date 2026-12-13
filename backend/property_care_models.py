"""Property Care (A&T extras spotted on a Sterling cleaning visit), 2026-12-12.
Kept out of database.py; imported by api/property_care.py so create_all sees
it at startup. One row per customer: the cleaner's inspection, then Alan's
pricing of it."""
from sqlalchemy import Column, Index, Integer, Text

from database import Base


class PropertyInspection(Base):
    __tablename__ = "property_inspections"
    __table_args__ = (Index("idx_property_inspections_status", "status", "submitted_at"),)

    id = Column(Text, primary_key=True)
    lead_id = Column(Text, nullable=False, unique=True)
    # draft (the cleaner is still on it) | submitted | closed
    status = Column(Text, default="draft")
    services_json = Column(Text, default="[]")   # service keys the cleaner ticked
    no_extra = Column(Integer, default=0)          # "No additional cleaning needed"
    cant_reason = Column(Text, default="")         # couldn't inspect: why
    submitted_at = Column(Text, default="")
    submitted_by = Column(Text, default="")
    revision = Column(Integer, default=0)          # +1 on every submit after the first
    alert_sent_at = Column(Text, default="")       # Alan's "price this" text, once
    alert_status = Column(Text, default="")        # sent | failed | skipped
    # Alan's pricing: {service: {metrics, source, cost_cents, cost_note,
    # override_cents, override_reason, excluded, exclude_reason}}
    lines_json = Column(Text, default="{}")
    message = Column(Text, default="")             # the customer text, as edited
    close_reason = Column(Text, default="")
    log_json = Column(Text, default="[]")          # who did what, when
    created_at = Column(Text, default="")
    updated_at = Column(Text, default="")
