"""Opportunity lifecycle.

An Opportunity is a contiguous span of above-threshold hours for one
(Spot, Phenomenon). It alerts on detection, on tier upgrade, and on
cancellation — never on ordinary forecast-refresh drift. Sub-merge-gap dips
don't split a span. State is a small JSON file of active Opportunities.
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path

TIER_ORDER = {"notable": 1, "exceptional": 2}


@dataclass
class Span:
    start: float  # epoch of first above-threshold hour
    end: float  # epoch of last above-threshold hour
    peak_score: float
    peak_index: int  # index of peak hour in the forecast series
    tier: str
    peak_time: float = 0.0  # epoch of the peak hour


@dataclass
class Opportunity:
    id: str
    spot: str
    phenomenon: str
    start: float
    end: float
    peak_score: float
    tier: str
    alerted_tier: str
    # Confidence signals: named, independent corroboration shown beside the
    # score (e.g. {"name": "wave_airmet", "text": "wave AIRMET active"}).
    # Never a Quality Score input and never a tiering input.
    signals: list[dict] = field(default_factory=list)
    # Every signal any pass has seen over the Opportunity's life, with when it
    # was first and last seen — kept after the signal itself lapses, so the
    # archived record can be checked against ground truth.
    signals_seen: list[dict] = field(default_factory=list)
    # Epoch of the best hour in the window — what "leave by" is timed against.
    # None for Opportunities saved before it was tracked.
    peak_time: float | None = None
    # An Exceptional push has gone out for this Opportunity. Separate from
    # `alerted_tier` because an Exceptional window beyond its Phenomenon's Lead
    # Time is tracked silently and announced only once it comes within reach.
    announced: bool = False


def accumulate_signals(seen: list[dict], current: list[dict], now: float) -> list[dict]:
    """Fold this pass's signals into the life-long record, keyed by name.

    A signal seen again keeps its first sighting and takes the latest text
    (e.g. a PIREP count); one no longer present keeps its last sighting.
    """
    by_name = {s["name"]: dict(s) for s in seen}
    for sig in current:
        prior = by_name.get(sig["name"])
        by_name[sig["name"]] = {
            "name": sig["name"],
            "text": sig["text"],
            "first_seen": prior["first_seen"] if prior else now,
            "last_seen": now,
        }
    return list(by_name.values())


def spans_from_scores(
    times: list[float],
    scores: list[float],
    thr_notable: float,
    thr_exceptional: float,
    merge_gap_hours: float,
) -> list[Span]:
    hits = [i for i, s in enumerate(scores) if s >= thr_notable]
    if not hits:
        return []
    groups: list[list[int]] = [[hits[0]]]
    for i in hits[1:]:
        if times[i] - times[groups[-1][-1]] <= merge_gap_hours * 3600:
            groups[-1].append(i)
        else:
            groups.append([i])
    spans = []
    for g in groups:
        peak_i = max(g, key=lambda i: scores[i])
        peak = scores[peak_i]
        spans.append(
            Span(
                start=times[g[0]],
                end=times[g[-1]] + 3600,
                peak_score=peak,
                peak_index=peak_i,
                tier="exceptional" if peak >= thr_exceptional else "notable",
                peak_time=times[peak_i],
            )
        )
    return spans


def reconcile(
    active: list[Opportunity],
    candidates: dict[tuple[str, str], list[Span]],
    now: float,
    merge_gap_hours: float,
) -> tuple[list[Opportunity], list[dict]]:
    """Match forecast candidates against active Opportunities.

    Returns (new_active, events); each event is
    {type: detected|upgraded|cancelled, opp: Opportunity, span: Span|None}.
    """
    gap = merge_gap_hours * 3600
    events: list[dict] = []
    new_active: list[Opportunity] = []
    matched_spans: set[int] = set()

    for opp in active:
        spans = candidates.get((opp.spot, opp.phenomenon), [])
        match = next(
            (
                s
                for s in spans
                if id(s) not in matched_spans and s.start - gap <= opp.end and s.end + gap >= opp.start
            ),
            None,
        )
        if match is not None:
            matched_spans.add(id(match))
            upgraded = TIER_ORDER[match.tier] > TIER_ORDER[opp.alerted_tier]
            opp = replace(
                opp,
                start=match.start,
                end=match.end,
                peak_score=match.peak_score,
                tier=match.tier,
                alerted_tier=match.tier if upgraded else opp.alerted_tier,
                peak_time=match.peak_time,
            )
            new_active.append(opp)
            if upgraded:
                events.append({"type": "upgraded", "opp": opp, "span": match})
        elif opp.end < now:
            events.append({"type": "expired", "opp": opp, "span": None})  # ran its course
        else:
            events.append({"type": "cancelled", "opp": opp, "span": None})

    for (spot, phen), spans in candidates.items():
        for s in spans:
            if id(s) in matched_spans or s.end < now:
                continue
            opp = Opportunity(
                id=f"{spot}:{phen}:{int(s.start)}",
                spot=spot,
                phenomenon=phen,
                start=s.start,
                end=s.end,
                peak_score=s.peak_score,
                tier=s.tier,
                alerted_tier=s.tier,
                peak_time=s.peak_time,
            )
            new_active.append(opp)
            events.append({"type": "detected", "opp": opp, "span": s})

    return new_active, events


def due_pushes(
    active: list[Opportunity],
    events: list[dict],
    now: float,
    lead_hours: dict[str, float],
    scored_spots: set[str],
) -> list[dict]:
    """The pushes this pass owes, as events; marks pushed Opportunities announced.

    An Exceptional Opportunity is announced once, on the first pass where it is
    within its Phenomenon's Lead Time — which is its detection or upgrade when it
    appears inside that horizon, or a later pass as an early-detected window
    comes into range (reported as a detection). Beyond the Lead Time the
    forecast has no useful skill, so it stays on the Dashboard but doesn't push.

    Cancellations push only for announced Opportunities: you can't be told a
    window fell apart that you were never told about. Opportunities at Spots
    not scored this pass (fetch failed) wait, since the push needs drivers.
    """
    pushes = [e for e in events if e["type"] == "cancelled" and e["opp"].announced]
    event_for = {id(e["opp"]): e for e in events if e["type"] in ("detected", "upgraded")}
    for o in active:
        if o.announced or o.tier != "exceptional" or o.spot not in scored_spots:
            continue
        if o.start - now > lead_hours.get(o.phenomenon, float("inf")) * 3600:
            continue
        e = event_for.get(id(o))
        pushes.append({"type": e["type"] if e else "detected", "opp": o, "span": None})
        o.announced = True
    return pushes


def archive_departures(
    archive: list[dict], events: list[dict], now: float, retention: float
) -> list[dict]:
    """Add Opportunities that just left the active set to Recent History, prune
    records older than `retention` seconds, and return it newest first.

    A record carries `signals_seen` — every confidence signal seen during the
    Opportunity's life — only when there were any, so a signal-less record is
    shaped as it always was. "Life" ends on the last pass it was active: a
    departing Opportunity is out of the active set before this pass's signals
    are attached, so they are not recorded against it.
    """
    archive = list(archive)
    for e in events:
        if e["type"] not in ("cancelled", "expired"):
            continue
        o = e["opp"]
        record = {
            "spot": o.spot,
            "phenomenon": o.phenomenon,
            "start": o.start,
            "end": o.end,
            "peak_score": o.peak_score,
            "tier": o.tier,
            "outcome": "cancelled" if e["type"] == "cancelled" else "ended",
            "archived_at": now,
        }
        if o.signals_seen:
            record["signals_seen"] = o.signals_seen
        archive.append(record)
    archive = [a for a in archive if now - a["archived_at"] <= retention]
    archive.sort(key=lambda a: a["archived_at"], reverse=True)
    return archive


def partition_unknown(
    active: list[Opportunity], unknown_spots: set[str], now: float
) -> tuple[list[Opportunity], list[Opportunity]]:
    """Split active Opportunities into (reconcilable, held).

    A Spot whose forecast failed to fetch has no candidate Spans this pass, and
    `reconcile` would read that absence as "the forecast fell apart" and cancel
    — pushing a false cancellation over what is really a network error. Hold
    those Opportunities unchanged instead. Ones whose window has already elapsed
    stay reconcilable so they can still expire into the archive rather than
    lingering forever behind a Spot that keeps failing.
    """
    held = [o for o in active if o.spot in unknown_spots and o.end >= now]
    held_ids = {id(o) for o in held}
    return [o for o in active if id(o) not in held_ids], held


def load_state(path: Path) -> list[Opportunity]:
    if not path.exists():
        return []
    data = json.loads(path.read_text())
    opps = [Opportunity(**o) for o in data.get("opportunities", [])]
    # State saved before `signals_seen` existed: its current signals were seen
    # on the pass that wrote it, so seed the record rather than lose them if
    # the Opportunity departs before the next successful AWC fetch.
    for raw, o in zip(data.get("opportunities", []), opps):
        if "signals_seen" not in raw and data.get("updated") is not None:
            o.signals_seen = accumulate_signals([], o.signals, data["updated"])
        # Before Lead Time gating, every Exceptional Opportunity was pushed on
        # detection — so one saved then has already been announced.
        if "announced" not in raw:
            o.announced = o.alerted_tier == "exceptional"
    return opps


def load_updated(path: Path) -> float | None:
    """Epoch of the last successful `run`, or None if there has never been one.

    The freshness signal: this system's normal state is silence, so a broken
    pipeline looks exactly like a calm week unless something checks the clock.
    """
    if not path.exists():
        return None
    return json.loads(path.read_text()).get("updated")


def load_last_digest(path: Path) -> str | None:
    """Local date (ISO) the morning digest was last sent, or None."""
    if not path.exists():
        return None
    return json.loads(path.read_text()).get("last_digest")


def load_pass_times(path: Path) -> list[float]:
    """Epochs of recent successful passes (oldest first), for cadence checks."""
    if not path.exists():
        return []
    return json.loads(path.read_text()).get("pass_times", [])


def record_pass(pass_times: list[float], now: float, keep_hours: float = 48) -> list[float]:
    """Append this pass and drop entries older than the keep window."""
    cutoff = now - keep_hours * 3600
    return [t for t in pass_times if t >= cutoff] + [int(now)]


def load_archive(path: Path) -> list[dict]:
    """Past opportunities (cancelled or elapsed), kept for the retention window."""
    if not path.exists():
        return []
    return json.loads(path.read_text()).get("archive", [])


def save_state(
    path: Path,
    active: list[Opportunity],
    archive: list[dict] | None = None,
    last_digest: str | None = None,
    pass_times: list[float] | None = None,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "updated": int(time.time()),
        "opportunities": [asdict(o) for o in active],
        "archive": archive or [],
        "last_digest": last_digest,
        "pass_times": pass_times or [],
    }
    path.write_text(json.dumps(payload, indent=1))
