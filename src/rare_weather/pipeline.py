"""Live pipeline.

`run_once` fetches forecasts for every Spot, scores every tagged Phenomenon,
reconciles Opportunities against state, regenerates the dashboard, and pushes —
but only for Exceptional-tier lifecycle changes (regional top 0.5%). Notable
Opportunities are tracked and shown on the dashboard, and summarized once a day
by the morning digest, which the first pass on or after the digest hour sends.
`watchdog` is the independent outage check; `status` is a read-only console
view for tuning.
"""

from __future__ import annotations

import os
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from . import aviation, dashboard, hours, notify, openmeteo, opportunities, thresholds, travel
from .config import Settings, Spot, load_settings, load_spots
from .scores import MODELS

TIER_LABEL = {"notable": "Notable", "exceptional": "EXCEPTIONAL"}


def _fmt_window(start: float, end: float, tz: str) -> str:
    zi = ZoneInfo(tz)
    s, e = datetime.fromtimestamp(start, zi), datetime.fromtimestamp(end, zi)
    day = s.strftime("%a %b %-d")
    if s.date() != e.date():
        return f"{day} {s:%H:%M} – {e.strftime('%a')} {e:%H:%M}"
    return f"{day} {s:%H:%M}–{e:%H:%M}"


def _age(seconds: float) -> str:
    """Rough human duration: '3 hours', '2 days'."""
    hours = seconds / 3600
    if hours < 1:
        return f"{int(seconds // 60)} minutes"
    if hours < 48:
        n = round(hours)
        return f"{n} hour{'s' if n != 1 else ''}"
    return f"{round(hours / 24)} days"


def _dashboard_url(cfg: Settings, anchor: str | None = None) -> str | None:
    base = os.environ.get("DASHBOARD_URL") or cfg.raw["notify"].get("dashboard_url")
    if not base:
        return None
    base = base.rstrip("/")
    return f"{base}/#{anchor}" if anchor else base


def _collect(cfg: Settings, spots: list[Spot]) -> tuple[dict[str, dict], list[str]]:
    """Fetch + score every spot, tolerating individual failures.

    Returns ({spot_id: {"hours": h, "scores": {phen: [..]}}}, failed_spot_ids).
    One unreachable Spot out of two dozen must not cost the whole pass — the
    caller decides whether too many failed to trust the result.
    """
    out: dict[str, dict] = {}
    failed: list[str] = []
    for spot in spots:
        variables = sorted({v for p in spot.phenomena for v in MODELS[p].VARIABLES})
        try:
            raw = openmeteo.fetch_forecast(
                spot.latitude, spot.longitude, variables, cfg.forecast_days, cfg.timezone
            )
            h = hours.prepare(raw, spot.latitude, spot.longitude, cfg.timezone, spot.barrier_bearing)
        except Exception as exc:  # noqa: BLE001 — any failure is one spot's failure
            print(f"  ! {spot.id}: forecast unavailable ({type(exc).__name__}: {exc})")
            failed.append(spot.id)
            continue
        out[spot.id] = {
            "hours": h,
            "scores": {p: MODELS[p].score_hours(h) for p in spot.phenomena},
        }
    return out, failed


def _coalesce(events: list[dict], gap_hours: float) -> list[list[dict]]:
    """Group same-phenomenon, same-type events whose windows are near each other."""
    groups: list[list[dict]] = []
    for ev in sorted(events, key=lambda e: (e["opp"].phenomenon, e["type"], e["opp"].start)):
        g = next(
            (
                g
                for g in groups
                if g[0]["opp"].phenomenon == ev["opp"].phenomenon
                and g[0]["type"] == ev["type"]
                and any(
                    ev["opp"].start - gap_hours * 3600 <= o["opp"].end
                    and ev["opp"].end + gap_hours * 3600 >= o["opp"].start
                    for o in g
                )
            ),
            None,
        )
        (g.append(ev) if g else groups.append([ev]))
    return groups


def alert_text(
    etype: str, opp: opportunities.Opportunity, spot_name: str, explanation: str, others: str, tz: str
) -> tuple[str, str]:
    """(title, body) of the push for an Exceptional lifecycle change.

    Confidence signals ride along on detections and upgrades; a cancellation
    reports only that the window is gone.
    """
    model = MODELS[opp.phenomenon]
    if etype == "cancelled":
        title = f"{model.EMOJI} {model.LABEL} cancelled — {spot_name}"
        body = f"The Exceptional window {_fmt_window(opp.start, opp.end, tz)} no longer holds."
    else:
        verb = "upgraded to " if etype == "upgraded" else ""
        title = f"{model.EMOJI} {model.LABEL} {verb}EXCEPTIONAL — {spot_name}"
        body = f"{_fmt_window(opp.start, opp.end, tz)} · peak score {opp.peak_score:.2f}\n{explanation}"
        if opp.signals:
            body += "\n✈️ " + " · ".join(s["text"] for s in opp.signals)
    if others:
        body += f"\nAlso: {others}"
    return title, body


def run_once(dry_run: bool = False) -> None:
    cfg = load_settings()
    spots = load_spots()
    spot_by_id = {s.id: s for s in spots}
    thr = thresholds.load(cfg.path("thresholds"))
    state_path = cfg.path("state")
    active = opportunities.load_state(state_path)
    archive = opportunities.load_archive(state_path)
    now = time.time()
    tz = cfg.timezone

    collected, failed = _collect(cfg, spots)
    # Too many failures and the remaining picture isn't worth acting on: every
    # missing Spot looks like a vanished forecast, so publishing would hollow
    # out the board. Fail loudly and leave state untouched for the next pass.
    max_fraction = cfg.raw.get("max_spot_failure_fraction", 0.34)
    if failed and len(failed) > max_fraction * len(spots):
        raise RuntimeError(
            f"{len(failed)}/{len(spots)} spot forecasts unavailable "
            f"({', '.join(failed)}) — aborting without touching state"
        )
    if failed:
        print(f"continuing without {len(failed)} spot(s): {', '.join(failed)}")

    candidates: dict[tuple[str, str], list[opportunities.Span]] = {}
    for spot in spots:
        c = collected.get(spot.id)
        if c is None:
            continue  # fetch failed; held below rather than treated as "gone"
        h = c["hours"]
        for phen, scores in c["scores"].items():
            rt = thresholds.regional_for(thr, phen)
            if rt is None:
                continue  # no baseline yet — backfill hasn't covered this phenomenon
            spans = opportunities.spans_from_scores(
                h["time"], scores, rt["notable"], rt["exceptional"], cfg.merge_gap_hours
            )
            if spans:
                candidates[(spot.id, phen)] = spans

    # Opportunities at a Spot we couldn't reach are held, not cancelled.
    reconcilable, held = opportunities.partition_unknown(active, set(failed), now)
    active, events = opportunities.reconcile(reconcilable, candidates, now, cfg.merge_gap_hours)
    active.extend(held)

    # Aviation wave reports: one fetch for the whole pass, never per Spot. A
    # failed fetch (None) leaves last pass's signals in place and records no
    # sighting.
    wave_spots = [s for s in spots if aviation.PHENOMENA & set(s.phenomena)]
    if wave_spots:
        reports = aviation.fetch_reports([(s.latitude, s.longitude) for s in wave_spots])
        aviation.attach_signals(active, spot_by_id, reports, now)

    # Archive opportunities that just left the active set (cancelled or elapsed),
    # and prune the history to the retention window.
    retention = cfg.raw.get("archive_retention_hours", 72) * 3600
    archive = opportunities.archive_departures(archive, events, now, retention)

    # Push only Exceptional lifecycle changes within each Phenomenon's Lead
    # Time, and cancellations of windows already pushed; never plain expiry.
    lead_hours = {p: m.LEAD_TIME_HOURS for p, m in MODELS.items()}
    pushable = opportunities.due_pushes(active, events, now, lead_hours, set(collected))
    for group in _coalesce(pushable, cfg.coalesce_gap_hours):
        group.sort(key=lambda e: e["opp"].peak_score, reverse=True)
        best = group[0]
        opp, etype = best["opp"], best["type"]
        spot = spot_by_id[opp.spot]
        others = ", ".join(spot_by_id[e["opp"].spot].name for e in group[1:])
        explanation = ""
        if etype != "cancelled":
            c = collected[opp.spot]
            i = hours.peak_index(c["hours"]["time"], c["scores"][opp.phenomenon], opp.start, opp.end)
            explanation = MODELS[opp.phenomenon].explain(c["hours"], i)
            leave = travel.leave_by_text(opp, spot, now, travel.arrive_early(cfg), tz)
            if leave:
                explanation = f"{leave}\n{explanation}"
        title, body = alert_text(etype, opp, spot.name, explanation, others, tz)
        notify.send(
            title, body, "exceptional", cfg.raw["notify"]["ntfy_url"], dry_run,
            click_url=_dashboard_url(cfg, dashboard.anchor(opp.spot, opp.phenomenon)),
        )

    # The morning digest rides on the pass: the first one on or after the digest
    # hour sends it, however late GitHub ran the schedule. Recorded in state so
    # it goes out exactly once per local day.
    pass_times = opportunities.record_pass(opportunities.load_pass_times(state_path), now)
    last_digest = opportunities.load_last_digest(state_path)
    if digest_due(now, tz, _digest_hour(cfg), last_digest):
        slow = cadence_warning(pass_times, now, cfg.raw.get("slow_gap_hours", 4))
        send_digest(cfg, active, now, dry_run, footer=slow)
        last_digest = datetime.fromtimestamp(now, ZoneInfo(tz)).date().isoformat()

    data = dashboard.build_data(cfg, spots, thr, active, collected, now, archive, failed)
    if not dry_run:
        dashboard.write_site(cfg, data)
        # dry run must not consume state (including marking the digest sent)
        opportunities.save_state(state_path, active, archive, last_digest, pass_times)

    n_exc = sum(1 for o in active if o.tier == "exceptional")
    print(
        f"{len(active)} active opportunities ({n_exc} exceptional); "
        f"{len(pushable)} pushed this run"
        + (f"; {len(held)} held behind failed fetches" if held else "")
    )


def digest_due(now: float, tz: str, digest_hour: int, last_digest: str | None) -> bool:
    """True if today's digest hasn't gone out and it's at/after the digest hour.

    "At or after", not "at": GitHub runs scheduled workflows hours late (the
    hourly alert cron lands ~6x/day, gaps up to 13h), so an exact-hour gate
    silently skipped the digest for weeks behind green checkmarks. Instead,
    whichever pass first lands on or after the hour sends it, once per local day.
    """
    local = datetime.fromtimestamp(now, ZoneInfo(tz))
    return local.hour >= digest_hour and last_digest != local.date().isoformat()


def cadence_warning(
    pass_times: list[float], now: float, slow_gap_hours: float, window_hours: float = 24
) -> str | None:
    """A line for the digest if passes over the last day came too far apart.

    The watchdog only notices a pass that has *stopped*. A pass that still runs
    but only every 8–10h (GitHub's throttled "hourly" cron, Nov 2026) is worse
    in a quieter way: a dawn fog window or a lens cloud can come and go between
    passes, and no alert ever fires. `pass_times` includes the current pass.
    """
    cutoff = now - window_hours * 3600
    recent = sorted(t for t in pass_times if t >= cutoff)
    if len(recent) < 2:
        return None  # not enough history yet to judge (e.g. first day after deploy)
    # A gap that straddles the window start counts in full — but only when the
    # pass before it is on record; otherwise it's just missing history.
    before = [t for t in pass_times if t < cutoff]
    points = ([max(before)] if before else []) + recent
    longest = max(b - a for a, b in zip(points, points[1:]))
    if longest <= slow_gap_hours * 3600:
        return None
    n = len(recent)
    return (
        f"⏱ Slow schedule: {n} pass{'' if n == 1 else 'es'} in the last {window_hours:g}h, "
        f"longest gap {longest / 3600:.0f}h — short windows can be missed."
    )


def _digest_hour(cfg: Settings) -> int:
    return int(os.environ.get("RWA_DIGEST_HOUR", cfg.raw.get("digest_hour", 6)))


def send_digest(
    cfg: Settings, active: list, now: float, dry_run: bool = False, footer: str | None = None
) -> None:
    """The morning board: every Notable+ Opportunity in the next 24h, or an
    explicit "nothing rare" — silence must always mean something definite."""
    tz = cfg.timezone
    spot_by_id = {s.id: s for s in load_spots()}
    horizon = now + 24 * 3600
    todays = [o for o in active if o.start <= horizon and o.end >= now]
    if not todays:
        title = "🌦 Today's board — nothing rare"
        body = "No notable opportunities in the next 24 hours."
    else:
        todays.sort(key=lambda o: (o.tier != "exceptional", o.start))
        lines = [
            f"{MODELS[o.phenomenon].EMOJI} {MODELS[o.phenomenon].LABEL} {TIER_LABEL[o.tier]} — "
            f"{spot_by_id[o.spot].name}, {_fmt_window(o.start, o.end, tz)}"
            for o in todays
        ]
        n = len(todays)
        title = f"🌦 Today's board — {n} opportunit{'y' if n == 1 else 'ies'}"
        body = "\n".join(lines)
    if footer:
        body += "\n\n" + footer
    notify.send(
        title, body, "notable", cfg.raw["notify"]["ntfy_url"], dry_run,
        click_url=_dashboard_url(cfg),
    )


def digest(dry_run: bool = False) -> None:
    """Send the board now, from committed state (manual / on-demand).

    The scheduled digest is sent by `run_once` itself. This reads state from
    disk, so it reports an outage instead of a board if that state is stale.
    """
    cfg = load_settings()
    now = time.time()
    if _report_if_stale(cfg, now, dry_run):
        return
    state_path = cfg.path("state")
    slow = cadence_warning(
        opportunities.load_pass_times(state_path), now, cfg.raw.get("slow_gap_hours", 4)
    )
    send_digest(cfg, opportunities.load_state(state_path), now, dry_run, footer=slow)


def watchdog(dry_run: bool = False) -> None:
    """Push only if the alert pass has stopped updating state; otherwise silent.

    Deliberately a separate trigger from the pass it watches: a digest sent
    from inside `run_once` can't report that `run_once` has died. Because it
    only speaks when something is wrong, late or duplicated runs cost nothing.
    """
    cfg = load_settings()
    if not _report_if_stale(cfg, time.time(), dry_run):
        print("state is fresh — nothing to report")


def _report_if_stale(cfg: Settings, now: float, dry_run: bool) -> bool:
    """Push an outage notice if state is stale. Returns True if it was."""
    tz = cfg.timezone
    stale_after = cfg.raw.get("stale_after_hours", 18) * 3600
    updated = opportunities.load_updated(cfg.path("state"))
    if updated is not None and now - updated <= stale_after:
        return False
    age = "ever" if updated is None else f" {_age(now - updated)}"
    when = (
        ""
        if updated is None
        else f" (last good pass {datetime.fromtimestamp(updated, ZoneInfo(tz)):%a %b %-d, %H:%M})"
    )
    notify.send(
        "⚠️ Rare Weather Alerts — not updating",
        f"The alert pass hasn't succeeded in{age}{when}.\n"
        "The board is stale; treat a quiet dashboard as unknown, not calm.",
        "notable",
        cfg.raw["notify"]["ntfy_url"],
        dry_run,
        click_url=_dashboard_url(cfg),
    )
    return True


def status() -> None:
    """Print every (Spot, Phenomenon)'s best upcoming hour vs regional thresholds."""
    cfg = load_settings()
    spots = load_spots()
    try:
        thr = thresholds.load(cfg.path("thresholds"))
    except FileNotFoundError:
        thr = {}
    collected, failed = _collect(cfg, spots)
    tz = cfg.timezone

    rows = []
    for spot in spots:
        c = collected.get(spot.id)
        if c is None:
            continue
        h = c["hours"]
        for phen, scores in c["scores"].items():
            i = max(range(len(scores)), key=scores.__getitem__)
            rt = thresholds.regional_for(thr, phen) or {}
            tier = (
                "EXCEPTIONAL"
                if scores[i] >= rt.get("exceptional", 9)
                else "Notable"
                if scores[i] >= rt.get("notable", 9)
                else ""
            )
            rows.append((scores[i], spot.name, phen, h["time"][i], tier, rt))
    rows.sort(reverse=True)

    print(f"{'score':>5}  {'tier':<12} {'spot':<26} {'phenomenon':<15} {'best hour':<18} {'reg n/e'}")
    for score, name, phen, epoch, tier, rt in rows:
        when = datetime.fromtimestamp(epoch, ZoneInfo(tz)).strftime("%a %H:%M")
        thr_s = f"{rt.get('notable', 0):.2f}/{rt.get('exceptional', 0):.2f}" if rt else "—"
        print(f"{score:5.2f}  {tier:<12} {name:<26} {phen:<15} {when:<18} {thr_s}")
    if failed:
        print(f"\nforecast unavailable for {len(failed)} spot(s): {', '.join(failed)}")
