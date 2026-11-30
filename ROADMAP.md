# Roadmap

Ordered by what most threatens the system's one job: telling the truth about
when it's worth driving somewhere. Each item states the evidence, not just the
idea. Domain terms are as defined in [CONTEXT.md](CONTEXT.md).

---

## Now — the system is currently mis-firing

### 1. Sunrise/sunset thresholds are degenerate — **fixed**

*See [Shipped](#shipped) at the foot of this file. Item 6 remains the deeper
fix: it adds a factor that discriminates on more than local cloud amounts.*

### 2–4. Trustworthy silence — **fixed**

*One bad spot fetch killing the run; silent failure reading as "nothing rare";
the digest drifting an hour every winter. See [Shipped](#shipped).*

---

## Next — make the scores trustworthy

### 5. A ground-truth loop

Every model is currently unvalidated hand-tuned physics. `data/greatest_hits.md`
exists to be reviewed against memory and never has been, and there is no path
for *live* alerts to teach the system anything. Nothing closes the loop.

Smallest useful version: a verdict per past Opportunity — was it worth going? —
recorded from the Recent History section and kept in state. Even a dozen labels
would expose which factor is miscalibrated, and it converts every alert from a
cost into training signal.

### 6. Horizon probe for sunrise/sunset

The module's own docstring names the blind spot: a single-column forecast can't
see whether the horizon *in the sun's direction* is clear 100 km away, which is
what actually decides whether a sunset lights up. Sample a second point ~100 km
along the sun's azimuth and require its low cloud to be broken.

This is the highest-value model change available: it fixes the documented
false-positive source **and** supplies the discriminating factor that item 1
needs to break the ties.

### 6b. Lenticular v2: wind direction and stability — **built**

Shipped 2026-08-06; see [docs/lenticular-v2.md](docs/lenticular-v2.md) for the
calibration and the honest scorecard, including a hypothesis that the data
refuted (there is no population of unstable days here to filter out — the
Cascade free troposphere is stably stratified in ~100% of hours).

Still open, deliberately deferred: Froude number (needs per-peak effective
obstacle heights), and which side of the summit the lens sits on. The tier
override from 2026-07-25 remains in place — deciding whether v2 has earned it
back needs verdict data (item 5), not another guess.

### 7. Lead Time — **built**

*See [Shipped](#shipped).*

### 8. Alerts carry no confidence

CONTEXT.md says a Forecast Alert "carries a probability"; it doesn't. Two cheap
sources: multi-model agreement (Open-Meteo's `models=` parameter across
ICON/GFS/ECMWF for the same hours), or run-to-run stability — we refresh hourly,
so "this window has held for 6 straight runs" is already derivable from state
and is the more honest signal for a photographer deciding whether to commit.

### 9. Thresholds are frozen

`data/thresholds.json` was computed once and never updates. Worse, the inputs
to regenerate it — `data/raw/` (82 MB) and `daily_scores.json` — are gitignored
and exist only on this Mac, so CI *cannot* recompute them and every model tweak
requires a local re-run. Schedule an incremental monthly refresh, and decide
where the daily-scores cache lives so it isn't a single-machine dependency.

Open question worth an ADR: thresholds are annual, so alerts naturally cluster
in each phenomenon's season. That's probably right (you want the best fog of the
year, not "unusual fog for July") — but it should be a decision on the record
rather than an accident.

---

## Then — more useful in the field

### 10. "Leave by" times — **built**

*See [Shipped](#shipped). The `drive_minutes` values are first estimates.*

### 11. Longer planning horizon for Notable

`forecast_days: 3`. Open-Meteo serves 16. Exceptional should stay short-range
(that's where skill lives), but seeing a promising day 5 out is what lets you
keep an evening free.

### 12. Dashboard depth

The hourly curve behind each Opportunity (when it peaks, how long it holds),
actual sunrise/sunset clock times at the spot, and a small map. Today a card
gives a window and one line of drivers; deciding *when within the window* to be
standing there is left to you.

### 13. Wildfire smoke as a modifier

A PNW summer reality the system is blind to: smoke both ruins clarity and
produces lurid sunsets. Open-Meteo's Air Quality API has PM2.5 and AOD. Right
model is a modifier on existing scores, not a new Phenomenon.

### 14. Aurora nowcast

CONTEXT.md already defines Nowcast Alert and names aurora as the motivating case
— the only phenomenon whose Lead Time is too short to forecast. NOAA SWPC's Kp
feed plus the existing cloud-cover scoring is most of the work. Genuinely rare,
high payoff, and the domain language is already written.

### 15. Lenticular ground truth from summit webcams

Item 5 asks for a verdict per Opportunity and nobody has recorded one. For
lenticular alone the label can be collected mechanically: Timberline, Mt. Hood
Meadows, Skibowl and the ODOT US-26 cameras all face the peak, and a lens cloud
is unmistakable in a still frame. Adams and St. Helens have fewer public cams
but at least one each; Jefferson has none, and stays unlabelled.

Scope:
- `webcams:` list per Spot in `spots.yaml` (name, image URL, bearing to peak).
- During daylight, when the lenticular score at a Spot is above the Notable
  threshold **or** an Opportunity is active, fetch one frame per pass and
  classify it with a vision model into `{lenticular, cap, banner, clear,
  obscured, unusable}`. Store `(spot, time, score, label, image hash)` in
  `data/observations.jsonl`, committed alongside state.
- Also sample a small random fraction of *low*-score daylight hours, or the
  dataset has no negatives and can't say anything about misses.
- A `lenticular` label while no Opportunity is active raises a **Nowcast Alert**
  ("confirmed on Timberline cam now") — the first use of the term CONTEXT.md
  already defines.

Done when: 30+ labelled frames exist, and a one-off script reports
precision/recall of the current threshold against them, per factor. That table
is what decides whether the 2026-07-25 tier override is earned back.

Risks: cam URLs rot (log and skip, never fail the pass); night/whiteout frames
must land in `unusable`, not `clear`; the classifier's own error rate should be
spot-checked by hand on the first 20 before anything is calibrated against it.

### 16. Lenticular v3: trapped-wave detection from the full profile

v2 knows a wave is *possible*. It can't tell a single smooth cap from the
stacked, downstream-repeating lens that is the photograph, because that
distinction is about wave trapping, and trapping is set by how stability and
wind change *through* the profile, not at two levels.

Open-Meteo's forecast API — and the Historical Forecast API used for backfill,
so ADR 0001 symmetry holds — serves temperature, RH, wind and geopotential at
850/800/700/600/500/400/300 hPa, plus `cloud_cover_<level>hPa`. That is enough
for:

- **Scorer parameter** per layer, `l² = N²/U² − U″/U` (the curvature term can
  be dropped at first). `l²` *decreasing* with height is the trapping
  condition. Factor: monotonic decrease across 850→400 hPa.
- **Froude number** `Fr = U / (N·h)` with an `obstacle_height_m` per volcano
  Spot (summit minus mean terrain 50 km upwind; ~2500 m Hood, Adams,
  Jefferson; ~1800 m St. Helens). `peak()` near Fr≈1.
- **Lens altitude** from per-level cloud: cloud at 600/500 hPa with clear
  850/925 hPa is the lenticular signature and replaces the crude
  `moisture = peak(RH700)` guess about where the cloud is.
- **Upstream column.** Stability and moisture should come from a second point
  ~60 km west of each peak, not the summit column — the same trick as item 6.

Method: as for v2, compute the new factors over the 2021+ climatology *first*,
publish the distributions in `docs/lenticular-v3.md`, and only then choose
breakpoints. v2 already showed one plausible factor (stability as a gate) is
nearly useless here; expect the same of at least one of these. Item 15's
labels are the only way to know which.

### 17. Lit lenticular — **built**

*See [Shipped](#shipped).*

### 18. Aviation mountain-wave products as a confidence signal — **built**

Pilots are told about the same waves we're trying to photograph. The Aviation
Weather Center serves both as JSON with no key:

- **AIRMET Tango / G-AIRMET** with `hazard: MTN_WAVE` (or `TURB` with a
  mountain-wave remark) over the Cascades — issued hours ahead, valid 6h.
- **PIREPs** within ~80 km of a Spot containing `MTN WAVE`, `MWAVE`, `LLWS`
  remarks, or moderate+ turbulence at 10–20k ft.

Neither is a Quality Score input (no backfill archive, so ADR 0001 forbids it).
Both are *confidence*: render "wave AIRMET active" / "2 PIREPs reporting wave"
on the Opportunity card and in the push, and log them next to each
Opportunity so item 15 can test whether they predict the label. Same shape as
item 8, and should share its "confidence" field.

### 19. Multi-model agreement, HRRR first

Item 8 proposes model agreement generically. For lenticular it matters more
than for any other Phenomenon: the 3 km HRRR resolves the Cascade crest, the
global models feeding `best_match` do not, and the score is mostly 700 hPa
wind, which is exactly what terrain resolution changes.

- Fetch each lenticular Spot with `models=gfs_hrrr` (48h horizon) and
  `models=ecmwf_ifs025` in addition to the default; score each independently.
- Confidence = fraction of models above threshold for the same window;
  surface it on the card and in the push, and let the Exceptional push require
  ≥2 of 3 once item 15 shows whether that costs real hits.
- Keep thresholds calibrated on the default model only; the others vote, they
  don't get their own percentile.

Also the cheapest way to check the "Watch: ERA5 vs live" item below for the
forecast-archive phenomena: if HRRR and the default disagree systematically on
700 hPa wind, the calibration inherits that bias.

---

## Housekeeping

- **State commits are piling up on `main`** — 727 commits by 2026-09-17, nearly
  all `chore: update opportunity state` (GitHub's sparse scheduling keeps it to
  ~6/day rather than 24, but it's unbounded), and they cause push rejections
  whenever you commit by hand. Move state to an orphan branch, an Actions
  cache, or fold it into the published Pages artifact.
- ~~**Remove `continue-on-error` from the three Pages steps.**~~ Done
  2026-08-06, alongside splitting publishing into its own job — see Shipped.
- **Tests cover only the Opportunity lifecycle, and nothing runs them in CI.**
  No coverage of score models, threshold math, dashboard rendering, or digest
  text. Add pytest + a CI workflow.
- **Batch the Open-Meteo calls.** 22 sequential requests per run where
  comma-separated coordinates would do it in one or two — faster, kinder to the
  free tier, and fewer independent failure points (see item 2).
- **Archive can double-count.** An Opportunity that is cancelled and later
  re-detected lands in Recent History twice; dedupe on `(spot, phenomenon, start)`.
- **Watch: ERA5 vs live-forecast calibration for fog and sunrise/sunset.**
  Those two are backfilled from ERA5 reanalysis but scored live from forecast
  models, which have different cloud and humidity biases — so their thresholds
  could sit systematically out of reach (or too easy) live. Not evidenced yet:
  Aug 7–Sep 17 2026 produced zero Notable days, but so did the same window in
  2016 and 2018. If autumn fog season also stays empty, this is the prime
  suspect; the check is to compare live-score percentiles against ERA5 ones
  over a few months of logged daily maxima.
- **Small cleanups**: dead `others = ""` in
  [dashboard.py:148](src/rare_weather/dashboard.py:148); `_fmt_window` duplicated
  between `dashboard.py` and `pipeline.py`.
- ~~**Lenticular can still tie at the ceiling.**~~ Closed by v2 (2026-08-06):
  the continuous cross-barrier and stability factors leave one day at the
  distribution maximum, no ties.
- **Nothing guards against a degenerate threshold.** Item 1 was invisible until
  measured by hand. `thresholds.compute` should warn when a tier threshold sits
  at the distribution maximum, or when the Notable→Exceptional band collapses.

---

## Shipped

### Lead Time, "leave by", and lit lenticular — 2026-11-30

**Lead Time (item 7).** Each score model declares `LEAD_TIME_HOURS` — fog 36,
storm light 36, sunrise/sunset 48, lit lenticular 48, lenticular 60. An
Exceptional window beyond it is tracked and shown (its card says so) but not
pushed; the first pass that finds it in range announces it, once. An
`announced` flag on the Opportunity replaces "alerted at Exceptional" as the
push record, which also means a cancellation is only pushed for a window you
were told about. The values are judgment calls; verdict data should set them.

**"Leave by" (item 10).** Every Spot has a `drive_minutes` (first estimates —
correct them), and every card and Exceptional push says *Leave by 05:25 (75 min
drive) for the 07:00 peak*, timed to the Opportunity's own peak hour less
`arrive_early_minutes` (20). Fixed in passing: card drivers were explained at
the forecast-wide best hour, not the Opportunity's.

**Lit lenticular (item 17).** `lenticular × peak(solar_elevation, −1.5°, 10°)`
on the four volcanoes, with the daylight gate lowered to −6° since a lens at
~5 km stays lit after ground sunset. Scored over the same 2021-04 → 2026-07
archive as lenticular: raw p98 0.232 / p99.5 0.349, so the 0.25 / 0.35 floors
bind — **≈6.0 Notable days and 1.9 Exceptional pushes a year**. Top days all
sit at sun −1.5° to −3° under 65–100 km/h westerly cross-barrier flow and
clear low cloud. Half of its Exceptional days are also lenticular-Exceptional
days, so roughly one day a year pushes both; worth revisiting if that grates.

### The digest stopped silently skipping — 2026-09-17

The DST fix from items 2–4 gated the digest on the *exact* local hour, assuming
GitHub runs cron schedules roughly on time. It doesn't: the 13:10/14:10 UTC
entries actually fired at 16:14–19:17 UTC (09:14–12:17 local), matched the
06:00 gate almost never, and the digest printed "not the digest hour — skipping"
and exited **green** on every run from Aug 25 to Sep 17 — 13 sends out of 99.
A health feature failing silently behind green checkmarks is exactly the failure
mode it was built to prevent.

The fix separates the digest's two jobs, which had been sharing one unreliable
trigger:

- **Board delivery rides on the alert pass.** The first pass on or after
  `digest_hour` sends it, and `last_digest` in state makes it once per local day.
  A late schedule now delays the digest instead of dropping it. Regression tests
  cover the 10:36-local case that broke, once-per-day, and both DST offsets.
- **Outage detection moved to an independent watchdog** (`watchdog.yml`). It
  has to be independent: a digest sent from inside the pass can't report the
  pass dying. It pushes only when state is stale, so late or duplicated runs cost
  nothing. `digest.yml` is now a manual "send me the board now" button.

`stale_after_hours` went from 6 to 18. Measured over 200 scheduled runs, GitHub
fires the "hourly" cron ~6×/day — median gap 2.8h, max 13.3h, 13 gaps over 6h —
so a 6h threshold would have cried wolf on ordinary throttling.

### Publishing can no longer block alerting — 2026-08-06

Found by accident: two hourly runs sat in `pending`/`waiting` for six hours
while a GitHub Pages deployment hung in `waiting` (GitHub-side; even the cancel
API was returning 502s). The cause on our side was that `environment:
github-pages` was declared at *job* level, so the Pages deployment queue gated
the entire job — fetch, scoring, pushes and the state commit included, none of
which involve Pages.

Split into two jobs: `run` carries no environment and does all the alerting;
`deploy` holds the environment and publishes. `continue-on-error` came off the
Pages steps at the same time — it was masking failures, and now a deploy failure
is both visible and harmless to alerting. The deploy job uses
`cancel-in-progress: true`, so a hung deployment is superseded by the next hour
rather than accumulating a queue.

The staleness watchdog from items 2–4 would have caught this within six hours;
this makes the underlying coupling go away.

### Trustworthy silence (items 2–4) — 2026-07-24

The system is calibrated to be quiet — roughly eight Exceptional pushes a year —
so a dead pipeline and a calm month produce the identical experience. Three
changes so that silence can be believed:

**A failed fetch no longer costs the pass, or fakes a cancellation.** `_collect`
now catches per spot. The subtle half is that a missing Spot previously looked
to `reconcile` exactly like a vanished forecast, so a network blip would have
pushed a *false cancellation* — `partition_unknown` holds those Opportunities
untouched instead, while still letting elapsed ones expire so nothing lingers
behind a Spot that stays down. Above `max_spot_failure_fraction` (34%) the pass
aborts without touching state rather than publishing a hollowed-out board.

**The digest reports outages.** It reads `updated` from state and, past
`stale_after_hours` (6), sends "not updating — the hourly pass hasn't succeeded
in N hours" instead of a reassuring "nothing rare today". The dashboard judges
freshness client-side, since a static page is read long after it's written, and
raises the same warning band on open.

**The morning briefing stopped drifting.** Cron is UTC and never shifts for
daylight saving, so the single 13:10 entry meant 06:10 in summer and 05:10 in
winter. Two cron entries now bracket both, and `digest` gates on the *local*
hour (`digest_hour`), so exactly one fires year-round.

### Sunrise/sunset thresholds are degenerate (item 1) — 2026-07-24

`canvas` summed two weighted `peak()` terms to a maximum of 1.2 and clamped,
reintroducing the flat top `peak()` exists to remove. Taking the regional daily
max over 14 correlated spots then landed on that plateau on **71 of 3,664 days
(1.94%)** — so the Exceptional threshold computed to exactly 1.00, sunrise/sunset
pushed ~4x its intended rate, and the spot named in each push was chosen
arbitrarily among ties.

Two changes in [sunrise_sunset.py](src/rare_weather/scores/sunrise_sunset.py):
the canvas weights now sum to 1 instead of being clamped, and a new `twilight`
factor weights the score by how close the sun is to the horizon — faithful to
the phenomenon (colour is a civil-twilight event, not a golden-hour one) and
continuous in solar elevation, so scores cannot tie at the ceiling.

Regional daily-max distribution, before → after:

| | Notable | Exceptional | Tier band | Days tied at max | Exceptional rate |
|---|---|---|---|---|---|
| before | 0.9942 | **1.0000** | 0.006 | 71 (1.94%) | 1.94% — ~7/yr |
| after | 0.6866 | 0.8086 | 0.122 | 1 | 0.52% — **1.9/yr** |

The other three phenomena are unchanged. Top-scoring days now sit at solar
elevation −1° to −2.5° with high cloud 40–50% and clear low cloud, spread across
seasons and spots.
