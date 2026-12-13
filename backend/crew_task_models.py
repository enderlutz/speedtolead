"""Crew stops that aren't a customer's job (Alan, 2026-12-13: "Inventory,
$20" as stop 1 on Chris's day, above the first customer). Kept out of
database.py; imported by api/crew_tasks.py so create_all sees it at startup.
One row per worker per task per day, with its flat pay."""
from sqlalchemy import Column, Float, Index, Integer, Text

from database import Base


class CrewDayTask(Base):
    __tablename__ = "crew_day_tasks"
    __table_args__ = (Index("idx_crew_day_tasks_day", "work_date", "username"),)

    id = Column(Text, primary_key=True)
    username = Column(Text, nullable=False)
    work_date = Column(Text, nullable=False)      # YYYY-MM-DD
    sort_order = Column(Integer, default=0)       # stop number that day, like a job's order
    title = Column(Text, default="")              # "Inventory"
    note = Column(Text, default="")               # what to do, in plain words
    pay = Column(Float, default=0.0)              # flat dollars
    done_at = Column(Text, default="")
    created_at = Column(Text, default="")
    created_by = Column(Text, default="")
