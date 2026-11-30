"""Lead Time gating of pushes, "leave by" times, and the Opportunity's own peak.
Run: pytest tests/test_field.py"""

import json
import tempfile
from dataclasses import replace
from pathlib import Path

from rare_weather import dashboard
from rare_weather.config import Settings, Spot
from rare_weather.hours import peak_index
from rare_weather.opportunities import Opportunity, due_pushes, load_state, reconcile, spans_from_scores
from rare_weather.travel import leave_by_text

H = 3600
TZ = "America/Los_Angeles"
LEAD = {"fog": 36, "lenticular": 60}
T0 = 1796025600  # 2026-11-30T08:00Z = 00:00 PST


def _opp(start_h, tier="exceptional", phen="fog", spot="a", **kw) -> Opportunity:
    return Opportunity(
        id=f"{spot}:{phen}:{start_h}", spot=spot, phenomenon=phen,
        start=T0 + start_h * H, end=T0 + (start_h + 3) * H, peak_score=0.9,
        tier=tier, alerted_tier=tier, **kw,
    )


# --- Lead Time ----------------------------------------------------------------

def test_exceptional_inside_lead_time_pushes_on_detection():
    o = _opp(10)
    pushes = due_pushes([o], [{"type": "detected", "opp": o, "span": None}], T0, LEAD, {"a"})
    assert [p["type"] for p in pushes] == ["detected"] and o.announced


def test_exceptional_beyond_lead_time_waits_then_pushes_once_in_range():
    o = _opp(50)  # fog 50h out; fog lead time 36h
    assert due_pushes([o], [{"type": "detected", "opp": o, "span": None}], T0, LEAD, {"a"}) == []
    assert not o.announced
    # a later pass, no lifecycle event, now 30h out -> announced as a detection
    pushes = due_pushes([o], [], T0 + 20 * H, LEAD, {"a"})
    assert [p["type"] for p in pushes] == ["detected"] and o.announced
    # and never again
    assert due_pushes([o], [], T0 + 21 * H, LEAD, {"a"}) == []


def test_lead_time_is_per_phenomenon():
    o = _opp(50, phen="lenticular")  # inside lenticular's 60h
    assert len(due_pushes([o], [], T0, LEAD, {"a"})) == 1


def test_upgrade_keeps_its_type():
    o = _opp(5)
    pushes = due_pushes([o], [{"type": "upgraded", "opp": o, "span": None}], T0, LEAD, {"a"})
    assert [p["type"] for p in pushes] == ["upgraded"]


def test_notable_never_pushes_and_a_downgraded_window_does_not_push_late():
    assert due_pushes([_opp(5, tier="notable")], [], T0, LEAD, {"a"}) == []
    # detected Exceptional far out, since fell to Notable: don't announce it as Exceptional
    o = replace(_opp(5), tier="notable")
    assert due_pushes([o], [], T0, LEAD, {"a"}) == []


def test_cancellation_pushes_only_if_announced():
    quiet, told = _opp(50), _opp(10, announced=True)
    evs = [{"type": "cancelled", "opp": quiet, "span": None},
           {"type": "cancelled", "opp": told, "span": None}]
    assert [p["opp"] for p in due_pushes([], evs, T0, LEAD, {"a"})] == [told]


def test_unscored_spot_waits_for_its_drivers():
    o = _opp(5)
    assert due_pushes([o], [], T0, LEAD, scored_spots=set()) == [] and not o.announced


def test_reconcile_carries_announced_and_peak_time():
    times = [T0 + i * H for i in range(24)]
    scores = [0.0] * 24
    scores[6], scores[7] = 0.85, 0.95
    spans = spans_from_scores(times, scores, 0.4, 0.8, 6)
    active, _ = reconcile([], {("a", "fog"): spans}, T0, 6)
    assert active[0].peak_time == T0 + 7 * H
    active[0].announced = True
    active, ev = reconcile(active, {("a", "fog"): spans}, T0, 6)
    assert ev == [] and active[0].announced


def test_state_from_before_lead_gating_counts_exceptionals_as_announced():
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "state.json"
        legacy = [
            {k: v for k, v in vars(o).items() if k not in ("announced", "peak_time")}
            for o in (_opp(5), _opp(8, tier="notable", spot="b"))
        ]
        path.write_text(json.dumps({"updated": T0, "opportunities": legacy}))
        exc, nota = load_state(path)
        assert exc.announced and not nota.announced and exc.peak_time is None


# --- leave by -----------------------------------------------------------------

HOOD = Spot("mt-hood", "Mt. Hood", 45.37, -121.70, phenomena=["lenticular"], drive_minutes=75)


def test_leave_by_counts_back_from_the_peak():
    o = _opp(7, peak_time=T0 + 7 * H)  # peak 07:00 local
    assert leave_by_text(o, HOOD, T0, 20, TZ) == "🚗 Leave by 05:25 (75 min drive) for the 07:00 peak"


def test_leave_by_names_the_day_when_not_today():
    o = _opp(31, peak_time=T0 + 31 * H)  # tomorrow 07:00
    assert leave_by_text(o, HOOD, T0, 20, TZ) == "🚗 Leave by Tue 05:25 (75 min drive) for the Tue 07:00 peak"


def test_leave_now_when_late_and_nothing_after_the_peak():
    o = _opp(1, peak_time=T0 + 1 * H)
    assert leave_by_text(o, HOOD, T0, 20, TZ).startswith("🚗 Leave now")
    assert leave_by_text(o, HOOD, T0 + 2 * H, 20, TZ) == ""
    assert leave_by_text(o, replace(HOOD, drive_minutes=None), T0, 20, TZ) == ""


def test_card_shows_leave_by_and_lead_note():
    cfg = Settings({"timezone": TZ, "home_base": {"name": "Portland, OR"}})
    far = _opp(70, phen="lenticular", spot="mt-hood", peak_time=T0 + 71 * H)
    page = dashboard.render_html(dashboard.build_data(cfg, [HOOD], {}, [far], {}, T0))
    assert "🚗 Leave by" in page
    assert "Beyond the 60h lenticular lead time" in page


# --- the Opportunity's own peak ----------------------------------------------

def test_peak_index_stays_inside_the_window():
    times = [i * H for i in range(10)]
    scores = [0, 0.5, 0.6, 0, 0, 0, 0, 0.99, 0, 0]
    assert peak_index(times, scores, 1 * H, 3 * H) == 2  # not 7, the forecast-wide max
