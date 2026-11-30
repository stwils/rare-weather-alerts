"""Render the static dashboard published to GitHub Pages.

One self-contained HTML file (no external assets), regenerated every run:
  - Active Opportunities (Notable+), each anchored for deep-linking from alerts
  - The full board: every (Spot, Phenomenon)'s best upcoming hour vs the
    regional thresholds, so near-misses are visible too

A sibling data.json carries the same content for any future programmatic use.
"""

from __future__ import annotations

import html
import json
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from . import travel
from .config import Settings, Spot
from .hours import peak_index
from .scores import MODELS

TIER_BADGE = {"exceptional": ("EXCEPTIONAL", "#b45309"), "notable": ("Notable", "#2563eb")}


def anchor(spot_id: str, phenomenon: str) -> str:
    return f"{spot_id}--{phenomenon}"


def _fmt_window(start: float, end: float, tz: str) -> str:
    zi = ZoneInfo(tz)
    s, e = datetime.fromtimestamp(start, zi), datetime.fromtimestamp(end, zi)
    day = s.strftime("%a %b %-d")
    if s.date() != e.date():
        return f"{day} {s:%H:%M} – {e.strftime('%a')} {e:%H:%M}"
    return f"{day} {s:%H:%M}–{e:%H:%M}"


def build_data(
    cfg: Settings,
    spots: list[Spot],
    thr: dict,
    active: list,
    collected: dict,
    now: float,
    archive: list[dict] | None = None,
    unavailable: list[str] | None = None,
) -> dict:
    spot_by_id = {s.id: s for s in spots}
    tz = cfg.timezone

    opps = []
    for o in sorted(active, key=lambda o: (o.tier != "exceptional", o.start)):
        spot = spot_by_id[o.spot]
        model = MODELS[o.phenomenon]
        # driver text at the opportunity's own peak hour, if we scored this run
        drivers = ""
        c = collected.get(o.spot)
        if c:
            scores = c["scores"].get(o.phenomenon, [])
            if scores:
                i = peak_index(c["hours"]["time"], scores, o.start, o.end)
                drivers = model.explain(c["hours"], i)
        # An Exceptional window still beyond its Lead Time is shown but not pushed.
        lead_h = getattr(model, "LEAD_TIME_HOURS", None)
        held = (
            o.tier == "exceptional"
            and not getattr(o, "announced", True)
            and lead_h is not None
            and o.start - now > lead_h * 3600
        )
        opps.append(
            {
                "anchor": anchor(o.spot, o.phenomenon),
                "phenomenon": o.phenomenon,
                "label": model.LABEL,
                "emoji": model.EMOJI,
                "tier": o.tier,
                "spot": spot.name,
                "spot_id": o.spot,
                "lat": spot.latitude,
                "lon": spot.longitude,
                "window": _fmt_window(o.start, o.end, tz),
                "start": o.start,
                "end": o.end,
                "peak_score": round(o.peak_score, 3),
                "drivers": drivers,
                "signals": [sig["text"] for sig in o.signals],
                "leave_by": travel.leave_by_text(o, spot, now, travel.arrive_early(cfg), tz),
                "lead_note": (
                    f"Beyond the {lead_h}h {model.LABEL.lower()} lead time — "
                    "no push until it comes within range"
                    if held
                    else ""
                ),
            }
        )

    board = []
    for spot in spots:
        c = collected.get(spot.id)
        if not c:
            continue
        for phen, scores in c["scores"].items():
            i = max(range(len(scores)), key=scores.__getitem__)
            rt = thr.get("_regional", {}).get(phen, {})
            board.append(
                {
                    "spot": spot.name,
                    "phenomenon": phen,
                    "label": MODELS[phen].LABEL,
                    "score": round(scores[i], 3),
                    "when": datetime.fromtimestamp(c["hours"]["time"][i], ZoneInfo(tz)).strftime(
                        "%a %H:%M"
                    ),
                    "notable": round(rt.get("notable", 0), 3),
                    "exceptional": round(rt.get("exceptional", 0), 3),
                }
            )
    board.sort(key=lambda r: r["score"], reverse=True)

    history = []
    for a in archive or []:
        model = MODELS[a["phenomenon"]]
        history.append(
            {
                "label": model.LABEL,
                "emoji": model.EMOJI,
                "spot": spot_by_id[a["spot"]].name if a["spot"] in spot_by_id else a["spot"],
                "tier": a["tier"],
                "outcome": a["outcome"],
                "window": _fmt_window(a["start"], a["end"], tz),
                "peak_score": round(a["peak_score"], 3),
                # every confidence signal seen during the Opportunity's life
                "signals": [sig["text"] for sig in a.get("signals_seen", [])],
                "archived_at": a["archived_at"],
                "archived_str": datetime.fromtimestamp(a["archived_at"], ZoneInfo(tz)).strftime(
                    "%a %b %-d"
                ),
            }
        )

    return {
        "generated": int(now),
        "generated_str": datetime.fromtimestamp(now, ZoneInfo(tz)).strftime("%a %b %-d, %H:%M %Z"),
        "home": cfg.raw["home_base"]["name"],
        "opportunities": opps,
        "board": board,
        "history": history,
        "stale_after_hours": cfg.raw.get("stale_after_hours", 18),
        "unavailable": [
            spot_by_id[s].name if s in spot_by_id else s for s in (unavailable or [])
        ],
    }


def _esc(s: str) -> str:
    return html.escape(str(s))


def _signals_html(texts: list[str] | None) -> str:
    """The ✈️ confidence-signal line, or nothing when there are none."""
    return f'<div class="signals">✈️ {_esc(" · ".join(texts))}</div>' if texts else ""


def render_html(data: dict) -> str:
    op_cards = []
    if not data["opportunities"]:
        op_cards.append(
            '<p class="empty">No active opportunities in the forecast window. '
            "Rare should feel rare — check back tomorrow.</p>"
        )
    for o in data["opportunities"]:
        label, color = TIER_BADGE[o["tier"]]
        maps = f'https://maps.google.com/?q={o["lat"]},{o["lon"]}'
        others = ""
        drivers = f'<div class="drivers">{_esc(o["drivers"])}</div>' if o["drivers"] else ""
        signals = _signals_html(o.get("signals"))
        leave = f'<div class="leave">{_esc(o["leave_by"])}</div>' if o.get("leave_by") else ""
        lead = f'<div class="lead">{_esc(o["lead_note"])}</div>' if o.get("lead_note") else ""
        op_cards.append(
            f"""<article class="opp" id="{_esc(o['anchor'])}">
  <div class="opp-head">
    <span class="emoji">{o['emoji']}</span>
    <span class="phen">{_esc(o['label'])}</span>
    <span class="badge" style="background:{color}">{label}</span>
  </div>
  <div class="spot"><a href="{maps}" target="_blank" rel="noopener">{_esc(o['spot'])} ↗</a></div>
  <div class="window">{_esc(o['window'])} · peak {o['peak_score']:.2f}</div>
  {leave}
  {drivers}
  {lead}
  {signals}
</article>"""
        )

    board_rows = []
    for r in data["board"]:
        tier_cls = (
            "exceptional"
            if r["score"] >= r["exceptional"] and r["exceptional"] > 0
            else "notable"
            if r["score"] >= r["notable"] and r["notable"] > 0
            else ""
        )
        board_rows.append(
            f"<tr class='{tier_cls}'><td>{r['score']:.2f}</td><td>{_esc(r['label'])}</td>"
            f"<td>{_esc(r['spot'])}</td><td>{_esc(r['when'])}</td>"
            f"<td class='thr'>{r['notable']:.2f} / {r['exceptional']:.2f}</td></tr>"
        )

    unavailable = ""
    if data.get("unavailable"):
        names = _esc(", ".join(data["unavailable"]))
        unavailable = (
            f'<div class="warn">Forecast unavailable on the last pass for {names} — '
            "those spots are missing from the board below.</div>"
        )

    OUTCOME = {"cancelled": ("Cancelled", "cancelled"), "ended": ("Ended", "ended")}
    history_section = ""
    if data.get("history"):
        hist_rows = []
        for hh in data["history"]:
            otext, ocls = OUTCOME.get(hh["outcome"], (hh["outcome"].title(), "ended"))
            tier_txt = "Exceptional" if hh["tier"] == "exceptional" else "Notable"
            hsignals = _signals_html(hh.get("signals"))
            hist_rows.append(
                f"<tr><td><span class='outcome {ocls}'>{otext}</span></td>"
                f"<td>{hh['emoji']} {_esc(hh['label'])}</td><td>{_esc(hh['spot'])}</td>"
                f"<td>{_esc(hh['window'])}{hsignals}</td>"
                f"<td class='thr'>{tier_txt} · {hh['peak_score']:.2f}</td></tr>"
            )
        history_section = f"""
  <h2>Recent history · last 72h</h2>
  <table>
    <thead><tr><th>Outcome</th><th>Phenomenon</th><th>Spot</th><th>Window</th><th>Tier · peak</th></tr></thead>
    <tbody>{''.join(hist_rows)}</tbody>
  </table>"""

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Rare Weather Alerts — {_esc(data['home'])}</title>
<style>
  :root {{ color-scheme: light dark; --bg:#fff; --fg:#111; --muted:#666; --card:#f6f7f9; --line:#e3e5e9; }}
  @media (prefers-color-scheme: dark) {{
    :root {{ --bg:#0f1115; --fg:#e8eaed; --muted:#9aa0a6; --card:#1a1d23; --line:#2a2e37; }}
  }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; font:16px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;
         background:var(--bg); color:var(--fg); }}
  header {{ padding:20px 16px 8px; }}
  h1 {{ font-size:1.3rem; margin:0 0 2px; }}
  .sub {{ color:var(--muted); font-size:.85rem; }}
  main {{ max-width:760px; margin:0 auto; padding:8px 16px 48px; }}
  h2 {{ font-size:.8rem; text-transform:uppercase; letter-spacing:.05em; color:var(--muted);
       margin:28px 0 10px; }}
  .opp {{ background:var(--card); border:1px solid var(--line); border-radius:12px;
         padding:14px 16px; margin:10px 0; scroll-margin-top:16px; }}
  .opp:target {{ outline:2px solid #b45309; }}
  .opp-head {{ display:flex; align-items:center; gap:8px; }}
  .emoji {{ font-size:1.3rem; }}
  .phen {{ font-weight:600; }}
  .badge {{ margin-left:auto; color:#fff; font-size:.68rem; font-weight:700; padding:2px 8px;
           border-radius:999px; letter-spacing:.03em; }}
  .spot a {{ color:inherit; text-decoration:none; font-size:1.05rem; }}
  .window {{ color:var(--muted); font-size:.9rem; margin-top:2px; }}
  .drivers {{ color:var(--muted); font-size:.82rem; margin-top:6px; font-variant-numeric:tabular-nums; }}
  .signals {{ font-size:.82rem; margin-top:6px; font-weight:600; }}
  .leave {{ font-size:.9rem; margin-top:6px; font-weight:600; }}
  .lead {{ color:var(--muted); font-size:.78rem; margin-top:6px; font-style:italic; }}
  .empty {{ color:var(--muted); }}
  table {{ width:100%; border-collapse:collapse; font-size:.85rem; }}
  th,td {{ text-align:left; padding:6px 8px; border-bottom:1px solid var(--line);
          font-variant-numeric:tabular-nums; }}
  th {{ color:var(--muted); font-weight:600; font-size:.72rem; text-transform:uppercase; }}
  tr.notable td:first-child {{ color:#2563eb; font-weight:700; }}
  tr.exceptional td:first-child {{ color:#b45309; font-weight:700; }}
  td.thr {{ color:var(--muted); }}
  .outcome {{ font-size:.68rem; font-weight:700; padding:2px 7px; border-radius:999px;
             color:#fff; letter-spacing:.03em; white-space:nowrap; }}
  .outcome.cancelled {{ background:#9ca3af; }}
  .outcome.ended {{ background:#6b7280; }}
  .warn {{ background:#7c2d12; color:#fff; border-radius:10px; padding:11px 14px;
          margin:10px 0; font-size:.85rem; }}
  footer {{ color:var(--muted); font-size:.75rem; padding:24px 16px; text-align:center; }}
</style>
</head>
<body>
<header>
  <h1>🌦 Rare Weather Alerts</h1>
  <div class="sub">{_esc(data['home'])} · updated {_esc(data['generated_str'])}</div>
</header>
<main>
  <div id="stale" class="warn" hidden></div>
  {unavailable}
  <h2>Active opportunities</h2>
  {''.join(op_cards)}
  <h2>Full board · best upcoming hour per spot</h2>
  <table>
    <thead><tr><th>Score</th><th>Phenomenon</th><th>Spot</th><th>Best hour</th><th>Reg. n / e</th></tr></thead>
    <tbody>{''.join(board_rows)}</tbody>
  </table>
  {history_section}
</main>
<footer>Rarity is judged against 10 years of regional history. Exceptional = regional top 0.5%.</footer>
<script>
// This page is static, so freshness has to be judged when it's read, not when
// it's written: a quiet board is normal here, and indistinguishable from a
// pipeline that died three days ago.
(function () {{
  var age = Date.now() - {data['generated']} * 1000;
  if (age <= {data['stale_after_hours']} * 3600000) return;
  var h = Math.round(age / 3600000);
  var el = document.getElementById('stale');
  el.textContent = 'Last updated ' + (h < 48 ? h + ' hours' : Math.round(h / 24) + ' days') +
    ' ago \\u2014 the alert pass has stopped. Treat a quiet board as unknown, not calm.';
  el.hidden = false;
}})();
</script>
</body>
</html>"""


def write_site(cfg: Settings, data: dict) -> Path:
    site = cfg.path("site")
    site.mkdir(parents=True, exist_ok=True)
    (site / "index.html").write_text(render_html(data))
    (site / "data.json").write_text(json.dumps(data, indent=1))
    return site
