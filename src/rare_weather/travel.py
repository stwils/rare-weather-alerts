"""Getting there: "leave by" times from each Spot's drive time.

Travel Radius is drive time, and a window is only useful if you can be standing
at the Spot for it — so every Opportunity card and push says when to leave.
"""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from .config import Settings, Spot


def arrive_early(cfg: Settings) -> int:
    return int(cfg.raw.get("arrive_early_minutes", 20))


def leave_by(peak_time: float, drive_minutes: int, arrive_early_minutes: int) -> float:
    """When to leave home to be set up at the Spot before the peak hour."""
    return peak_time - (drive_minutes + arrive_early_minutes) * 60


def leave_by_text(opp, spot: Spot, now: float, arrive_early_minutes: int, tz: str) -> str:
    """'🚗 Leave by 05:10 (75 min drive) for the 06:45 peak', or '' when the
    Spot has no drive time or the peak has passed. A departure time already
    behind us reads 'leave now' — the window may still be worth it."""
    peak = opp.peak_time if opp.peak_time is not None else opp.start
    if spot.drive_minutes is None or peak < now:
        return ""
    zi = ZoneInfo(tz)
    go = leave_by(peak, spot.drive_minutes, arrive_early_minutes)
    when = "now" if go <= now else "by " + _clock(go, now, zi)
    return f"🚗 Leave {when} ({spot.drive_minutes} min drive) for the {_clock(peak, now, zi)} peak"


def _clock(t: float, now: float, zi: ZoneInfo) -> str:
    """'05:10' today, 'Tue 05:10' on another day."""
    d, today = datetime.fromtimestamp(t, zi), datetime.fromtimestamp(now, zi).date()
    return f"{d:%H:%M}" if d.date() == today else f"{d:%a %H:%M}"
