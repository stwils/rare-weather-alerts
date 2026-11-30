"""Opportunity lifecycle, coalescing and digest-scheduling tests.
Run: python tests/test_lifecycle.py"""

from datetime import datetime
from zoneinfo import ZoneInfo

import json
import tempfile
from pathlib import Path

from rare_weather.opportunities import (
    Opportunity,
    accumulate_signals,
    archive_departures,
    load_archive,
    load_state,
    partition_unknown,
    reconcile,
    save_state,
    spans_from_scores,
)
from rare_weather.pipeline import _coalesce, digest_due

H = 3600
TIMES = [i * H for i in range(48)]


def scores_at(pairs: dict[int, float]) -> list[float]:
    s = [0.0] * 48
    for i, v in pairs.items():
        s[i] = v
    return s


def test_span_merging():
    # hours 10-13 and 16-18 with a 3h gap -> one span (merge gap 6h)
    spans = spans_from_scores(
        TIMES, scores_at({10: 0.5, 11: 0.5, 12: 0.5, 13: 0.5, 16: 0.9, 17: 0.9, 18: 0.9}),
        0.4, 0.8, 6,
    )
    assert len(spans) == 1
    s = spans[0]
    assert (s.tier, s.start, s.end, s.peak_index) == ("exceptional", 10 * H, 19 * H, 16)
    # gap > 6h splits
    assert len(spans_from_scores(TIMES, scores_at({5: 0.5, 20: 0.5}), 0.4, 0.8, 6)) == 2


def test_lifecycle():
    spans = spans_from_scores(TIMES, scores_at({10: 0.9}), 0.4, 0.8, 6)
    active, ev = reconcile([], {("a", "fog"): spans}, now=0, merge_gap_hours=6)
    assert [e["type"] for e in ev] == ["detected"]
    assert active[0].alerted_tier == "exceptional"

    # same span on the next refresh -> no events (the anti-spam rule)
    active, ev = reconcile(active, {("a", "fog"): spans}, now=0, merge_gap_hours=6)
    assert ev == [] and len(active) == 1

    # forecast falls apart before the window ends -> cancelled
    a3, ev3 = reconcile(active, {}, now=5 * H, merge_gap_hours=6)
    assert [e["type"] for e in ev3] == ["cancelled"] and a3 == []

    # window already past -> expired (archived, not pushed as a cancellation)
    a4, ev4 = reconcile(active, {}, now=30 * H, merge_gap_hours=6)
    assert [e["type"] for e in ev4] == ["expired"] and a4 == []


def test_upgrade():
    weak = spans_from_scores(TIMES, scores_at({10: 0.5}), 0.4, 0.8, 6)
    active, _ = reconcile([], {("a", "fog"): weak}, now=0, merge_gap_hours=6)
    strong = spans_from_scores(TIMES, scores_at({10: 0.9}), 0.4, 0.8, 6)
    active, ev = reconcile(active, {("a", "fog"): strong}, now=0, merge_gap_hours=6)
    assert [e["type"] for e in ev] == ["upgraded"]
    assert active[0].alerted_tier == "exceptional"


def _opp(spot, phen, start_h, end_h, score=0.5):
    return Opportunity(
        id=f"{spot}:{phen}:{start_h}", spot=spot, phenomenon=phen,
        start=start_h * H, end=end_h * H, peak_score=score, tier="notable",
        alerted_tier="notable",
    )


def test_unreachable_spot_is_not_a_cancellation():
    """A failed fetch must not read as 'the forecast fell apart'."""
    live, dead = _opp("a", "fog", 10, 14), _opp("b", "fog", 10, 14)
    reconcilable, held = partition_unknown([live, dead], {"b"}, now=5 * H)
    assert reconcilable == [live] and held == [dead]

    # ...and the held one is carried through untouched, raising no event
    active, ev = reconcile(reconcilable, {}, now=5 * H, merge_gap_hours=6)
    active.extend(held)
    assert [e["type"] for e in ev] == ["cancelled"]  # only the reachable spot
    assert active == [dead]


def test_unreachable_spot_still_expires():
    """Held ≠ immortal: an elapsed window still retires even if its spot is down."""
    past = _opp("b", "fog", 10, 14)
    reconcilable, held = partition_unknown([past], {"b"}, now=30 * H)
    assert reconcilable == [past] and held == []
    _, ev = reconcile(reconcilable, {}, now=30 * H, merge_gap_hours=6)
    assert [e["type"] for e in ev] == ["expired"]


TZ = "America/Los_Angeles"


def _at(stamp: str) -> float:
    return datetime.fromisoformat(stamp).replace(tzinfo=ZoneInfo(TZ)).timestamp()


def test_digest_survives_late_runs():
    """Regression: GitHub ran the 06:xx digest cron at ~10:36 local, and an
    exact-hour gate skipped it every day from Aug 25 to Sep 17."""
    assert digest_due(_at("2026-09-17T10:36"), TZ, 6, "2026-09-16")  # the bug case
    assert digest_due(_at("2026-09-17T06:00"), TZ, 6, None)  # first ever, on time
    assert not digest_due(_at("2026-09-17T05:59"), TZ, 6, "2026-09-16")  # too early


def test_digest_goes_out_once_per_local_day():
    assert not digest_due(_at("2026-09-17T13:00"), TZ, 6, "2026-09-17")
    assert digest_due(_at("2026-09-17T23:30"), TZ, 6, "2026-09-16")  # late, but not missed
    # just after local midnight belongs to the new day, but it's before 06:00
    assert not digest_due(_at("2026-09-18T00:30"), TZ, 6, "2026-09-17")


def test_digest_uses_local_time_across_dst():
    # 06:30 local in winter (PST, UTC-8) and summer (PDT, UTC-7) both count
    assert digest_due(_at("2026-12-15T06:30"), TZ, 6, "2026-12-14")
    assert digest_due(_at("2026-07-15T06:30"), TZ, 6, "2026-07-14")


def test_coalesce():
    events = [
        {"type": "detected", "opp": _opp("a", "fog", 10, 14, 0.5), "span": None},
        {"type": "detected", "opp": _opp("b", "fog", 11, 15, 0.9), "span": None},  # same morning
        {"type": "detected", "opp": _opp("c", "fog", 40, 44, 0.6), "span": None},  # next day
        {"type": "detected", "opp": _opp("d", "lenticular", 11, 15, 0.7), "span": None},
    ]
    groups = _coalesce(events, gap_hours=12)
    keys = sorted(tuple(sorted(e["opp"].spot for e in g)) for g in groups)
    assert keys == [("a", "b"), ("c",), ("d",)]


WAVE = [{"name": "wave_airmet", "text": "wave AIRMET active"}]


def test_signals_ride_along_with_a_tracked_opportunity():
    spans = spans_from_scores(TIMES, scores_at({10: 0.9}), 0.4, 0.8, 6)
    active, _ = reconcile([], {("hood", "lenticular"): spans}, now=0, merge_gap_hours=6)
    assert active[0].signals == []  # a fresh detection has none yet
    active[0].signals = WAVE
    refreshed = spans_from_scores(TIMES, scores_at({10: 0.9, 11: 0.85}), 0.4, 0.8, 6)
    active, _ = reconcile(active, {("hood", "lenticular"): refreshed}, now=0, merge_gap_hours=6)
    assert active[0].signals == WAVE


def test_signals_survive_a_state_round_trip():
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "state.json"
        o = _opp("hood", "lenticular", 10, 14)
        o.signals = WAVE
        save_state(path, [o])
        assert load_state(path)[0].signals == WAVE


def test_state_written_before_signals_existed_still_loads():
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "state.json"
        legacy = {k: v for k, v in _opp("a", "fog", 10, 14).__dict__.items() if k != "signals"}
        path.write_text(json.dumps({"opportunities": [legacy]}))
        assert load_state(path)[0].signals == []


AIRMET = {"name": "wave_airmet", "text": "wave AIRMET active"}


def _pireps(n):
    return {"name": "wave_pireps", "text": f"{n} PIREPs reporting wave"}


def test_state_written_before_accumulation_seeds_it_from_current_signals():
    """Signals on an Opportunity saved before `signals_seen` existed were seen
    on the pass that wrote the state — don't lose them if it departs next pass."""
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "state.json"
        legacy = {k: v for k, v in _opp("hood", "lenticular", 10, 14).__dict__.items() if k != "signals_seen"}
        legacy["signals"] = [AIRMET]
        path.write_text(json.dumps({"updated": 9 * H, "opportunities": [legacy]}))
        assert load_state(path)[0].signals_seen == [
            {"name": "wave_airmet", "text": "wave AIRMET active", "first_seen": 9 * H, "last_seen": 9 * H}
        ]


def test_signals_accumulate_across_passes():
    seen = accumulate_signals([], [AIRMET], now=1 * H)
    seen = accumulate_signals(seen, [AIRMET, _pireps(2)], now=2 * H)
    seen = accumulate_signals(seen, [AIRMET, _pireps(3)], now=3 * H)
    assert seen == [
        {"name": "wave_airmet", "text": "wave AIRMET active", "first_seen": 1 * H, "last_seen": 3 * H},
        {"name": "wave_pireps", "text": "3 PIREPs reporting wave", "first_seen": 2 * H, "last_seen": 3 * H},
    ]


def test_a_signal_that_disappears_keeps_its_last_sighting():
    seen = accumulate_signals([], [AIRMET], now=1 * H)
    seen = accumulate_signals(seen, [AIRMET], now=2 * H)
    seen = accumulate_signals(seen, [], now=3 * H)  # AIRMET expired
    seen = accumulate_signals(seen, [], now=4 * H)
    assert seen == [{"name": "wave_airmet", "text": "wave AIRMET active", "first_seen": 1 * H, "last_seen": 2 * H}]


def test_accumulated_signals_ride_along_with_a_tracked_opportunity():
    spans = spans_from_scores(TIMES, scores_at({10: 0.9}), 0.4, 0.8, 6)
    active, _ = reconcile([], {("hood", "lenticular"): spans}, now=0, merge_gap_hours=6)
    assert active[0].signals_seen == []
    active[0].signals_seen = accumulate_signals([], [AIRMET], now=0)
    active, _ = reconcile(active, {("hood", "lenticular"): spans}, now=0, merge_gap_hours=6)
    assert [s["name"] for s in active[0].signals_seen] == ["wave_airmet"]


def _departed(opp, etype="cancelled"):
    return {"type": etype, "opp": opp, "span": None}


def test_archived_opportunity_keeps_signals_seen_during_its_life():
    o = _opp("hood", "lenticular", 10, 14)
    o.signals_seen = accumulate_signals([], [AIRMET], now=5 * H)
    o.signals_seen = accumulate_signals(o.signals_seen, [], now=6 * H)
    o.signals = []  # nothing on the final pass
    archive = archive_departures([], [_departed(o)], now=7 * H, retention=72 * H)
    assert archive == [
        {
            "spot": "hood",
            "phenomenon": "lenticular",
            "start": 10 * H,
            "end": 14 * H,
            "peak_score": 0.5,
            "tier": "notable",
            "outcome": "cancelled",
            "archived_at": 7 * H,
            "signals_seen": [
                {"name": "wave_airmet", "text": "wave AIRMET active", "first_seen": 5 * H, "last_seen": 5 * H}
            ],
        }
    ]


def test_archived_opportunity_without_signals_has_todays_shape():
    o = _opp("a", "fog", 10, 14)
    archive = archive_departures([], [_departed(o, "expired")], now=15 * H, retention=72 * H)
    assert archive == [
        {
            "spot": "a",
            "phenomenon": "fog",
            "start": 10 * H,
            "end": 14 * H,
            "peak_score": 0.5,
            "tier": "notable",
            "outcome": "ended",
            "archived_at": 15 * H,
        }
    ]


def test_only_departures_are_archived():
    o = _opp("a", "fog", 10, 14)
    events = [{"type": t, "opp": o, "span": None} for t in ("detected", "upgraded")]
    assert archive_departures([], events, now=0, retention=72 * H) == []


def test_archived_signals_survive_pruning_until_the_record_is_pruned():
    o = _opp("hood", "lenticular", 10, 14)
    o.signals_seen = accumulate_signals([], [AIRMET], now=5 * H)
    archive = archive_departures([], [_departed(o)], now=7 * H, retention=72 * H)
    newer = _opp("a", "fog", 20, 24)
    archive = archive_departures(archive, [_departed(newer)], now=30 * H, retention=72 * H)
    assert [a["spot"] for a in archive] == ["a", "hood"]  # newest first
    assert archive[1]["signals_seen"][0]["name"] == "wave_airmet"
    # round-trips through state untouched
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "state.json"
        save_state(path, [], archive)
        assert load_archive(path) == archive
    archive = archive_departures(archive, [], now=80 * H, retention=72 * H)
    assert [a["spot"] for a in archive] == ["a"]


if __name__ == "__main__":
    test_span_merging()
    test_lifecycle()
    test_upgrade()
    test_unreachable_spot_is_not_a_cancellation()
    test_unreachable_spot_still_expires()
    test_digest_survives_late_runs()
    test_digest_goes_out_once_per_local_day()
    test_digest_uses_local_time_across_dst()
    test_coalesce()
    test_signals_ride_along_with_a_tracked_opportunity()
    test_signals_survive_a_state_round_trip()
    test_state_written_before_signals_existed_still_loads()
    test_state_written_before_accumulation_seeds_it_from_current_signals()
    test_signals_accumulate_across_passes()
    test_a_signal_that_disappears_keeps_its_last_sighting()
    test_accumulated_signals_ride_along_with_a_tracked_opportunity()
    test_archived_opportunity_keeps_signals_seen_during_its_life()
    test_archived_opportunity_without_signals_has_todays_shape()
    test_only_departures_are_archived()
    test_archived_signals_survive_pruning_until_the_record_is_pruned()
    print("all tests pass")


# --- pass cadence -----------------------------------------------------------

from rare_weather.opportunities import load_pass_times, record_pass, save_state  # noqa: E402
from rare_weather.pipeline import cadence_warning  # noqa: E402


def test_record_pass_keeps_a_rolling_window():
    now = 100 * H
    times = record_pass([10 * H, 60 * H, 90 * H], now, keep_hours=48)
    assert times == [60 * H, 90 * H, 100 * H]


def test_cadence_quiet_when_hourly():
    now = 100 * H
    times = [now - k * H for k in range(30, -1, -1)]
    assert cadence_warning(times, now, slow_gap_hours=4) is None


def test_cadence_flags_the_november_pattern():
    """Nov 2026: passes landing every 8–10h. Each one still succeeded, so the
    staleness watchdog stayed silent while dawn windows went unseen."""
    now = 100 * H
    times = [62 * H, 71 * H, 80 * H, 90 * H, 100 * H]
    msg = cadence_warning(times, now, slow_gap_hours=4)
    assert msg is not None
    assert "3 passes in the last 24h" in msg and "longest gap 10h" in msg


def test_cadence_counts_a_gap_straddling_the_window_start():
    now = 100 * H
    # 70h -> 85h is a 15h gap; most of it before the 24h window opens at 76h
    times = [70 * H] + [85 * H + k * H for k in range(16)]
    msg = cadence_warning(times, now, slow_gap_hours=4)
    assert msg is not None and "longest gap 15h" in msg


def test_cadence_silent_without_history():
    """First pass after deploy: no record to judge from, so say nothing."""
    assert cadence_warning([100 * H], 100 * H, slow_gap_hours=4) is None
    # Short history, all hourly: the missing time before it isn't a gap.
    assert cadence_warning([97 * H, 98 * H, 99 * H, 100 * H], 100 * H, 4) is None


def test_pass_times_round_trip_and_old_state_loads():
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "state.json"
        path.write_text(json.dumps({"updated": 1, "opportunities": [], "archive": []}))
        assert load_pass_times(path) == []  # state written before this field existed
        save_state(path, [], [], None, [1, 2, 3])
        assert load_pass_times(path) == [1, 2, 3]
