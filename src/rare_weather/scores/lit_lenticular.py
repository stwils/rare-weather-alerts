"""Lit lenticular — a lens cloud over a volcano at sunrise or sunset.

The shot: the lenticular model's standing-wave cloud, coloured by low sun. A
grey lens at noon is a record shot; the same lens at civil twilight is the
photograph. Neither parent model knows that: `lenticular` scores daylight
evenly, and `sunrise_sunset` scores a colourful sky, not a cloud on a peak.

Score = lenticular factors × twilight, where twilight is the same
peak(solar_elevation, −1.5°, 10°) curve sunrise_sunset uses. The daylight gate
is lowered to −6° (end of civil twilight) because a lens at ~5 km stays lit
after ground-level sunset. It is rarer than either parent, which is the point,
and it gets its own Rarity Thresholds from the same 2021+ backfill.

Not modelled: which side of the peak is lit. With the usual westerly the lens
sits downwind (east) of the summit; a sunset lights its west face, toward
Portland, so evening windows are likely the better half. Recorded in the
explanation so verdict data can test it.
"""

from __future__ import annotations

from . import lenticular, peak

ID = "lit_lenticular"
LABEL = "Lit lenticular"
EMOJI = "\N{SUNRISE OVER MOUNTAINS}"
SOURCE = lenticular.SOURCE
# Lead Time: needs both a wave (lenticular, 60h) and a clear path for low sun at
# a given hour, which is where forecast skill runs out first. Judgment call
# until verdict data can test it.
LEAD_TIME_HOURS = 48
VARIABLES = lenticular.VARIABLES

CIVIL_TWILIGHT = -6.0


def _twilight(elev: float) -> float:
    return peak(elev, -1.5, 10.0)


def score_hours(h: dict) -> list[float]:
    out = []
    for i in range(len(h["time"])):
        f = lenticular._factors(h, i, min_elevation=CIVIL_TWILIGHT)
        if f is None:
            out.append(0.0)
            continue
        s = _twilight(h["solar_elevation"][i])
        for v in f.values():
            s *= v
        out.append(s)
    return out


def explain(h: dict, i: int) -> str:
    when = "sunrise" if h["local_hour"][i] < 12 else "sunset"
    return f"{when}, sun {h['solar_elevation'][i]:.1f}° · " + lenticular.explain(h, i)
