"""In-season projection and waiver valuation.

The preseason model in model.py leans on price and draft rank because every
counting stat is zeroed before Gameweek 1. Once real matches exist that
scaffolding should come down: actual minutes, starts, form and underlying
numbers are strictly better evidence than FPL's own price tag.

This module takes over once `current_event` is set, and it answers a different
question from the draft board. In a draft the question was "who is worth a
pick". On waivers it is:

    How many points does this free agent add to MY team, given who I would
    actually be dropping or benching for him?

That is a different replacement level. During the draft, replacement was the
best player nobody in the league starts. On waivers, replacement is **your own
worst startable player at that position**. A free agent projected for 4.0 a
week is a huge add if your fifth defender is on 1.5, and worthless if he is on
4.2. Ranking by raw projection misses that completely, which is why most people
churn their bench for no gain.

Two other things the draft model could not do and this one can:

  * **Start rate is now observed, not estimated.** starts / team games played
    is a fact. A player at 2 starts from 2 is nailed; one at 0 from 2 who came
    off the bench twice is a trap however good his per-90 looks.
  * **Small samples need pulling toward a prior.** Two gameweeks is noise. A
    player on 10.0 points per game after two matches is not a 380-point player.
    Everything here is shrunk toward a positional baseline, hard early, less so
    as matches accumulate.
"""

from __future__ import annotations

import json
import os
import re
from datetime import date, timedelta

from model import SQUAD_LIMITS, Player

# How many matches of evidence before per-90 output is trusted at face value.
# Below this the estimate is pulled toward the positional baseline in
# proportion to how little we have seen.
SHRINK_MATCHES = 8.0

# Points per 90 a replacement-level player at each position produces. Used as
# the shrink target, so a two-game wonder regresses toward something sane.
BASELINE_P90 = {"GKP": 3.2, "DEF": 3.0, "MID": 3.2, "FWD": 3.0}

# Defensive contribution thresholds, unchanged for 2026/27.
DC_THRESHOLD = {"DEF": 10, "MID": 12, "FWD": 12, "GKP": 999}

# How far ahead the drop decision looks. A drop is permanent, so this has to
# see past a short ban: a starter suspended for two games still has four
# games of value inside the window, while a man out for two months has none.
# Four weeks was too short; a two-match ban halved a starter's value and got
# him dropped for a bench player.
HORIZON_GWS = 6

# Later weeks count a little less: projections get less certain. Only a
# little, because a player you drop is gone: a rival picks him up.
WEEK_DECAY = 0.95

# Everything after the horizon, to the end of the season, at each player's
# when-fit rate. enrich() sets this from the gameweeks actually left.
SEASON_GWS = 38
_TAIL = {"weeks": 10, "w": sum(WEEK_DECAY ** k for k in range(6, 16))}


def _set_tail(weeks_left: int) -> None:
    n = max(0, weeks_left - HORIZON_GWS)
    _TAIL["weeks"] = n
    _TAIL["w"] = sum(WEEK_DECAY ** k for k in range(HORIZON_GWS, HORIZON_GWS + n))


# THE KEEP RULE. You never give up the better player for the worse one.
# "Better" is asset value: points per week when fit, with injuries and bans
# left out of it entirely, because they end and a drop doesn't. The man coming
# in has to beat the man going out by KEEP_MARGIN (CORE_MARGIN if he is one
# of the league's best), or the swap isn't suggested whatever it would add
# next week. See can_replace() for the few exceptions.
KEEP_MARGIN = 1.15

# A swap adding less than this per week is noise, not advice.
MIN_CLAIM_GAIN = 0.15

# Out for at least this share of what's left of the season: he can go.
SEASON_OVER = 0.6

# Typical total absence in weeks, by the injury named in FPL's note, for when
# the note gives no date. Rough, on the long side, and shown as an estimate.
INJURY_WEEKS = (
    (r"\bacl\b|cruciate|achilles|ruptur", 36),
    (r"broken|fractur|surgery|operation", 12),
    (r"\bknee\b|ligament", 8),
    (r"ankle|foot|shoulder|hamstring", 6),
    (r"thigh|quad|calf|groin|muscle|hip|back", 5),
    (r"illness|knock|\bhead\b|concussion|unspecified|fitness", 2),
)
DEFAULT_INJURY_WEEKS = 6
MIN_WEEKS_LEFT = 2      # past the typical time and still no date: 2 more weeks
OVERRIDES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "overrides.json")

# Core: the league's best players at each position *when they play*, among
# established starters. Judged on quality (points per 90 with the xG/xA
# adjustment, blended with the preseason projection so a few weeks of noise
# can't knock an elite player off) and on his season-long share of starts,
# not on the last few weeks: an injury, a ban or being eased back from a
# knock doesn't make Cunha or Tarkowski less elite. A core player is never
# suggested as a drop unless the man coming in is better by CORE_MARGIN on
# the same measure.
CORE_N = {"GKP": 6, "DEF": 20, "MID": 20, "FWD": 10}
CORE_MIN_ROLE = 0.60          # a starter when fit, over the season
CORE_MARGIN = 1.25
PRIOR_GAMES = 6.0             # preseason projection counts as this many 90s

# Underlying threat. Goals and assists are noisy; xG and xA say what a
# player's chances were worth. Half the gap between the attacking points his
# xG/xA would have earned and the ones he actually got is added back (or
# taken off), capped, and shrunk on small samples. This is what separates a
# winger getting into the box every week and not finishing from one whose
# returns came from two lucky deflections, and it's the closest the model
# gets to "ceiling".
GOAL_PTS = {"GKP": 6, "DEF": 6, "MID": 5, "FWD": 4}
XG_WEIGHT = 0.5
XG_CAP = 1.2

# Fixture difficulty as a multiplier on a week's projection. Modest on
# purpose: a hard fixture trims a forward's expected points, it doesn't zero
# them. A double gameweek sums two of these, a blank gets none.
FDR_MULT = {1: 1.15, 2: 1.08, 3: 1.00, 4: 0.90, 5: 0.80}

# Legal Draft formations: exactly one keeper, 3-5 DEF, 2-5 MID, 1-3 FWD.
FORMATION = {"GKP": (1, 1), "DEF": (3, 5), "MID": (2, 5), "FWD": (1, 3)}

# Bench depth is worth a little (auto-subs cover surprise absences), but only
# a little: the week-by-week lineup already fields your bench whenever a
# starter is known to be out.
BENCH_WEIGHT = 0.10

# Two drops whose cost differs by less than this (points per week over the
# horizon) are treated as a tie, and the tie goes to keeping the better
# player when fit. Both are usually depth at that point, and depth is judged
# on who you'd rather have when called on.
NEAR_TIE = 0.10

# FPL's own availability letter, as a chance of playing next round when the
# feed gives no percentage. Injured/suspended with no number means out.
STATUS_PLAY = {"a": 1.0, "d": 0.5, "i": 0.0, "s": 0.0, "u": 0.0, "n": 0.15}

_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct",
     "nov", "dec"], start=1)}
_DATE_RE = re.compile(r"\b(\d{1,2})\s+(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*",
                      re.I)
_VAGUE_RE = re.compile(r"\b(early|mid|late)\s+(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*",
                       re.I)


def upcoming_events(snap: dict) -> list[dict]:
    """Gameweeks still to play, in order, from bootstrap-static's events."""
    ev = (snap.get("draft") or {}).get("events") or {}
    data = ev.get("data") if isinstance(ev, dict) else ev
    if not isinstance(data, list):
        return []
    gw = current_event(snap)
    out = [e for e in data if isinstance(e, dict) and (e.get("id") or 0) > gw]
    out.sort(key=lambda e: e.get("id") or 0)
    return out


def parse_return_date(news: str, today: date | None = None) -> date | None:
    """The date FPL's note says a player is back, if it names one.

    FPL writes things like "Knee injury - Expected back 25 Sep",
    "Suspended until 20 Sep" or "Expected back early October". A note with
    no date returns None, which the caller treats as out for the horizon.
    """
    if not news:
        return None
    today = today or date.today()
    m = _DATE_RE.search(news)
    day = mon = None
    if m:
        day, mon = int(m.group(1)), _MONTHS[m.group(2)[:3].lower()]
    else:
        v = _VAGUE_RE.search(news)
        if v:
            day = {"early": 5, "mid": 15, "late": 25}[v.group(1).lower()]
            mon = _MONTHS[v.group(2)[:3].lower()]
    if not mon:
        return None
    year = today.year
    # A month well behind us means next calendar year (Jan return, said in Nov).
    if mon < today.month - 6:
        year += 1
    try:
        return date(year, mon, min(day or 1, 28))
    except ValueError:
        return None


def load_overrides(path: str | None = None) -> dict:
    """The user's own return dates and never-drop list. Missing or broken
    file means none; it never fails the build."""
    try:
        with open(path or OVERRIDES, "r", encoding="utf-8") as fh:
            d = json.load(fh)
        return {"return": dict(d.get("return") or {}),
                "never_drop": set(d.get("never_drop") or [])}
    except Exception:
        return {"return": {}, "never_drop": set()}


def _iso(v) -> date | None:
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


def estimate_return(p: Player, today: date) -> date:
    """When an injured player with no return date is likely back: typical
    time out for that injury, counted from when FPL posted the note."""
    news = (p.news or "").lower()
    weeks = next((w for pat, w in INJURY_WEEKS if re.search(pat, news)),
                 DEFAULT_INJURY_WEEKS)
    start = _iso(p.news_added) or today
    return max(start + timedelta(weeks=weeks), today + timedelta(weeks=MIN_WEEKS_LEFT))


def return_gw(p: Player, snap: dict, today: date | None = None,
              overrides: dict | None = None) -> tuple[int | None, int]:
    """(first gameweek he can play again, how many gameweeks he misses).
    (None, 0) for anyone not flagged; a back gameweek of None with misses > 0
    means he isn't expected back this season.

    Uses the date in FPL's note; failing that the user's overrides.json;
    failing that a typical recovery time (p.back_est is then True). No date
    does not mean gone for good: treating it that way is how McBurnie, 73
    points and three or four weeks out, got offered up for Welbeck.
    """
    p.back_est = False
    events = upcoming_events(snap)
    if not events:
        return None, 0
    p_next = play_next(p)
    if p_next >= 0.75:
        return None, 0
    today = today or date.today()
    back = parse_return_date(p.news, today)
    if back is None:
        if p_next > 0:
            return events[0].get("id"), 0      # a doubt, not an absence
        back = _iso(((overrides or {}).get("return") or {}).get(p.full_name))
        if back is None or back <= today:
            # Not a minute all season and no date: nothing to estimate from.
            if getattr(p, "season_minutes", 0) <= 0:
                return None, len(events)
            back = estimate_return(p, today)
            p.back_est = True
    left = max(len(events), SEASON_GWS - current_event(snap))
    first = events[0].get("id") or 0
    missed, last = None, None
    for i, e in enumerate(events):
        dl = _iso(e.get("deadline_time"))
        if dl is None:
            continue
        last = (i, dl)
        if dl >= back:
            missed = i
            break
    if missed is None:                         # past the listed fixtures
        if last is None:
            missed = max(1, round((back - today).days / 7))
        else:
            missed = last[0] + max(1, -(-(back - last[1]).days // 7))
    missed = max(missed, 1)                    # FPL says 0% for the next one
    if missed >= left:
        return None, left
    return first + missed, missed


def play_next(p: Player) -> float:
    """Chance of playing next round: FPL's own percentage when given, else
    read from the availability letter."""
    if p.chance_next is not None:
        return max(0.0, min(1.0, p.chance_next / 100.0))
    return STATUS_PLAY.get((p.status or "a").lower(), 1.0)

# Used to turn the preseason model's full-season projection into a weekly
# rate for players with no in-season minutes to observe yet.
WEEKS_IN_SEASON = 38.0


def is_in_season(snap: dict) -> bool:
    game = snap.get("game") or {}
    ev = game.get("current_event")
    return bool(ev)


def current_event(snap: dict) -> int:
    return int((snap.get("game") or {}).get("current_event") or 0)


def _f(v, default: float = 0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def enrich(players: list[Player], snap: dict) -> None:
    """Attach observed season form to each player, in place.

    Adds: start_rate, role_rate (start share when available, see role.py),
    p90, dc_p90, dc_hit, proj_week, proj_fit, proj_long, weeks (per-GW
    projection over HORIZON_GWS), proj_horizon, core, role_note, opp_note.
    """
    import role as role_mod

    gw = current_event(snap)
    draft_by_id = {e["id"]: e for e in (snap.get("draft") or {}).get("elements", [])}
    classic_by_code = {e.get("code"): e for e in (snap.get("classic") or {}).get("elements", [])}
    events = upcoming_events(snap)
    weeks_left = max(0, SEASON_GWS - gw)      # not len(events): may be truncated
    _set_tail(weeks_left)
    overrides = load_overrides()

    for p in players:
        e = draft_by_id.get(p.draft_id, {})
        mins = _f(e.get("minutes"))
        starts = _f(e.get("starts"))
        pts = _f(e.get("total_points"))
        dc = _f(e.get("defensive_contribution"))

        p.season_minutes = mins
        p.season_starts = starts
        p.season_points = pts
        p.form = _f(e.get("form"))

        # Start rate against the gameweeks actually played so far. Capped at 1
        # because a doubled gameweek would otherwise push it past 100%.
        p.start_rate = min(1.0, starts / gw) if gw else 0.0

        # Points per 90, shrunk toward the positional baseline. With two games
        # played the estimate is roughly 80% baseline, which is the honest
        # weighting for that little evidence.
        nineties = mins / 90.0
        raw_p90 = (pts / nineties) if nineties > 0.3 else 0.0
        w = min(1.0, nineties / SHRINK_MATCHES)
        base = BASELINE_P90.get(p.pos, 3.0)
        p.p90 = w * raw_p90 + (1.0 - w) * base if nineties > 0 else 0.0

        # Underlying threat: xG/xA from the draft feed, else the classic one.
        c = classic_by_code.get(p.code, {})
        def stat(k):
            v = e.get(k)
            return _f(v if v is not None else c.get(k))
        p.xgi90 = p.xg_adj = 0.0
        if nineties >= 3 and p.pos != "GKP":
            gp = GOAL_PTS.get(p.pos, 5)
            actual = stat("goals_scored") * gp + stat("assists") * 3
            expect = stat("expected_goals") * gp + stat("expected_assists") * 3
            p.xgi90 = (stat("expected_goals") + stat("expected_assists")) / nineties
            if expect > 0 or actual > 0:
                gap90 = (expect - actual) / nineties
                p.xg_adj = max(-XG_CAP, min(XG_CAP, XG_WEIGHT * gap90)) * w
                p.p90 = max(0.0, p.p90 + p.xg_adj)

        # Defensive actions per 90, and a crude estimate of how often that
        # clears the 2-point threshold. The feed gives a season total of raw
        # actions, not per-match, so this cannot see variance within it.
        p.dc_p90 = (dc / nineties) if nineties > 0.3 else 0.0
        thr = DC_THRESHOLD.get(p.pos, 999)
        p.dc_hit = max(0.0, min(0.95, (p.dc_p90 - thr * 0.55) / (thr * 0.75))) \
            if p.dc_p90 > 0 else 0.0

        p.play_next = play_next(p)

    # Role: what share of the games he's *available* for does he start?
    # Bans and injuries are read out of the match data and taken out of the
    # sample, so a red card or a hamstring doesn't read as being dropped.
    role_mod.assign(players, snap)

    for p in players:
        mins = p.season_minutes
        role = p.role_rate
        # Expected minutes when fit: full games for the share he starts, plus
        # what he actually gets off the bench the rest of the time.
        if p.recent_n >= 2:
            bench = min(30.0, p.bench_mins)
        elif mins > 0 and gw > p.season_starts:
            bench = min(30.0, max(0.0, mins - 85.0 * p.season_starts)
                        / max(1.0, gw - p.season_starts))
        else:
            bench = 0.0
        p.bench_est = bench
        fit_mins = 90.0 * role + (1.0 - role) * bench
        p.proj_fit = p.p90 * (fit_mins / 90.0)

        # Next week uses FPL's own chance of playing next round, which is
        # the official injury note turned into a number. A player at 0% does
        # not project 55% of his value next week, he projects nothing.
        exp_mins = fit_mins * p.play_next
        p.exp_minutes = exp_mins
        p.proj_week = p.p90 * (exp_mins / 90.0)

        # A player with zero minutes this season has no start_rate to trust -
        # a new signing or a long-term injury return has no observed sample
        # yet, so fall back to the preseason model (or FPL's ep_next, if that
        # is higher). That fallback still has to respect availability: it
        # used to skip it, which is how a player sold to Saudi Arabia in
        # September kept showing up as the best free agent in December.
        if mins == 0 and not p.left and (p.ep_next > 0 or p.proj > 0):
            from_draft_model = (p.proj / WEEKS_IN_SEASON) if p.proj > 0 else 0.0
            fit = max(from_draft_model, p.ep_next)
            p.proj_fit = max(p.proj_fit, fit)
            p.proj_week = p.proj_fit * p.play_next
            p.role_rate = max(p.role_rate, p.start_pct)
            if "NEW" not in p.flags:
                p.flags = p.flags + ["NEW"]

        if p.left:
            # Gone from the league: nothing this week, nothing ever.
            p.proj_fit = p.proj_week = p.exp_minutes = 0.0
            p.play_next = 0.0

        p.back_gw, p.misses = return_gw(p, snap, overrides=overrides)

    # Who plays when a regular is out: his starts go to the next man up,
    # week by week, before the weekly projections are built.
    role_mod.redistribute(players, HORIZON_GWS)

    for p in players:
        p.weeks = weekly_projection(p, events)
        p.proj_horizon = sum(p.weeks)
        # Share of the weeks after the horizon he is available for.
        tail_missed = max(0, p.misses - HORIZON_GWS)
        avail = 0.0 if p.left else \
            max(0.0, 1.0 - tail_missed / _TAIL["weeks"]) if _TAIL["weeks"] else 1.0

        # Quality when he plays: in-season points per 90 (xG-adjusted)
        # blended with what the preseason model expected per full game, so a
        # handful of weeks can't overturn a proven player's level.
        nineties = p.season_minutes / 90.0
        # p.proj = full-season points x (0.30 + 0.70 x start_pct), and
        # start_pct is cut to almost nothing when he is hurt. Divide by exactly
        # that factor, or an injury reads as a drop in quality.
        prior90 = (p.proj / WEEKS_IN_SEASON / (0.30 + 0.70 * p.start_pct)) \
            if p.proj > 0 else 0.0
        if prior90 > 0 and p.p90 > 0:
            wq = nineties / (nineties + PRIOR_GAMES)
            p.quality90 = wq * p.p90 + (1.0 - wq) * prior90
        else:
            p.quality90 = p.p90 or prior90
        # Long-run role: half recent, half season, so one managed spell
        # doesn't define him for the rest of the year.
        season_av = getattr(p, "season_avail", p.start_rate)
        role_long = 0.5 * p.role_rate + 0.5 * season_av
        role_core = max(p.role_rate, season_av)
        bench = getattr(p, "bench_est", 0.0)
        # asset:      worth per week when fit. Injuries and bans never touch it.
        # asset_now:  the same on his role right now, for a man coming in.
        # proj_long:  asset scaled by availability after the horizon.
        if p.season_minutes > 0:
            p.asset = p.quality90 * _fit_mins(role_long, bench) / 90.0
            p.asset_now = p.quality90 * _fit_mins(p.role_rate, bench) / 90.0
            p.core_value = p.quality90 * _fit_mins(role_core, bench) / 90.0
        else:                                 # no minutes yet: preseason only
            p.asset = p.asset_now = p.core_value = p.proj_fit
        if p.left:
            p.asset = p.asset_now = p.core_value = 0.0
        p.proj_long = avail * p.asset
        p.out_for_season = p.left or (
            p.misses > 0 and (p.back_gw is None or p.misses >= SEASON_OVER * max(1, weeks_left)))
        p.never_drop = p.full_name in overrides["never_drop"]
        p.role_core = role_core

    # Core: the best at each position by quality when he plays, plus the
    # highest scorers so far (points on the board need no model), among those
    # who start when fit.
    for p in players:
        p.core = False
    for pos, n in CORE_N.items():
        g = sorted((p for p in players if p.pos == pos and not p.left
                    and p.role_core >= CORE_MIN_ROLE and p.season_minutes >= 270),
                   key=lambda p: p.quality90, reverse=True)
        by_pts = sorted(g, key=lambda p: p.season_points, reverse=True)
        for p in g[:n] + by_pts[:n]:
            p.core = p.core_value > 0


def _fit_mins(role: float, bench: float) -> float:
    return 90.0 * role + (1.0 - role) * bench


def weekly_projection(p: Player, events: list[dict],
                      horizon: int = HORIZON_GWS) -> list[float]:
    """Projected points for each of the next `horizon` gameweeks.

    Week one uses next-round availability; after that he is assumed fit
    unless the injury note puts him out. Each week uses that week's role,
    which is higher than usual if a teammate in his position is missing
    (role.redistribute), and is scaled by fixture difficulty, summed for a
    double and zeroed for a blank.
    """
    roles = list(getattr(p, "role_weeks", None) or [p.role_rate] * horizon)
    roles += [p.role_rate] * (horizon - len(roles))
    bench = getattr(p, "bench_est", 0.0)
    base_mins = _fit_mins(p.role_rate, bench)

    def rate(k: int) -> float:
        # Scale his when-fit rate by how much more (or less) he plays that
        # week. Works for the preseason fallback too, which has no p90.
        if base_mins <= 0:
            return p.proj_fit
        return p.proj_fit * _fit_mins(roles[k], bench) / base_mins

    gws = [e.get("id") for e in events[:horizon] if e.get("id")]
    if not gws:
        return [rate(0) * p.play_next] + [rate(k) for k in range(1, horizon)]
    by_gw: dict[int, list[int]] = {}
    for f in p.next_fix or []:
        if f.get("gw") is not None:
            by_gw.setdefault(int(f["gw"]), []).append(int(f.get("d") or 3))
    last_known = max(by_gw) if by_gw else 0
    out = []
    for k, g in enumerate(gws):
        if k < p.misses:
            out.append(0.0)
            continue
        base = rate(k) * (p.play_next if k == 0 else 1.0)
        if not by_gw:
            mult = 1.0                      # no fixture data at all
        elif g in by_gw:
            mult = sum(FDR_MULT.get(d, 1.0) for d in by_gw[g])
        elif g <= last_known:
            mult = 0.0                      # a blank gameweek for his club
        else:
            mult = 1.0                      # beyond the fixture lookahead
        out.append(base * mult)
    while len(out) < horizon:
        out.append(rate(len(out)))
    return out


def lineup(cands: list[tuple[float, str, int]]) -> tuple[float, set[int]]:
    """Best legal XI from (points, position, id) tuples.

    Fill each position's minimum with its best players, then the remaining
    slots with the best of what's left, up to each position's maximum. With
    only min/max constraints per position that greedy fill is optimal.
    Returns (XI points + a small bench-depth allowance, ids in the XI).
    """
    by_pos: dict[str, list[tuple[float, int]]] = {}
    for v, pos, pid in cands:
        by_pos.setdefault(pos, []).append((v, pid))
    total, xi, extras, bench = 0.0, set(), [], []
    for pos, (lo, hi) in FORMATION.items():
        g = sorted(by_pos.get(pos, []), reverse=True)
        for v, pid in g[:lo]:
            total += v
            xi.add(pid)
        extras += [(v, pid, pos) for v, pid in g[lo:hi]]
        bench += [v for v, _ in g[hi:] if pos != "GKP"]
    extras.sort(reverse=True)
    room = 11 - len(xi)
    for v, pid, pos in extras[:room]:
        total += v
        xi.add(pid)
    bench += [v for v, _, pos in extras[room:] if pos != "GKP"]
    bench.sort(reverse=True)
    return total + BENCH_WEIGHT * sum(bench[:3]), xi


def _weights(horizon: int = HORIZON_GWS) -> list[float]:
    return [WEEK_DECAY ** k for k in range(horizon)]


def squad_value(squad: list[Player], horizon: int = HORIZON_GWS) -> float:
    """Decay-weighted lineup points over the horizon, re-picking the best XI
    every week so a suspended starter is covered by whoever is next up, plus
    the long-run tail at everyone's when-fit rate."""
    total = 0.0
    for k, w in enumerate(_weights(horizon)):
        cands = [((p.weeks[k] if k < len(p.weeks) else 0.0), p.pos, p.draft_id)
                 for p in squad]
        total += w * lineup(cands)[0]
    return total + _TAIL["w"] * _tail(squad)


def _tail(squad) -> float:
    return lineup([(getattr(p, "proj_long", 0.0), p.pos, p.draft_id)
                   for p in squad])[0]


def _norm() -> float:
    """Total weight of the horizon plus the tail, to turn values per week."""
    return sum(_weights()) + _TAIL["w"]


def _filler(pos: str, free: list[Player] | None, horizon: int = HORIZON_GWS):
    """A stand-in for "whoever you'd pick up": the third-best free agent at
    the position over the horizon, or a flat 1 pt/wk with no free list."""
    from types import SimpleNamespace
    weeks = [1.0] * horizon
    if free:
        g = sorted((p for p in free if p.pos == pos and not p.left),
                   key=lambda p: sum(p.weeks), reverse=True)
        if g:
            # Floored at the flat body: there is always someone starting
            # for a weak club on the wire, even if the scored list is thin.
            weeks = [max(1.0, v) for v in g[min(2, len(g) - 1)].weeks]
    long = sum(weeks) / len(weeks) if weeks else 1.0
    return SimpleNamespace(pos=pos, draft_id=-1, weeks=weeks, proj_long=long)


def drop_costs(squad: list[Player], free: list[Player] | None = None) -> dict[int, float]:
    """What losing each player costs your lineup, per week over the horizon.

    Draft has no empty roster spots, so every drop is a swap: the cost is
    measured with a replacement-level free agent at the same position coming
    in. Zero (or below) means he wouldn't make your XI over a waiver body.
    """
    base = squad_value(squad)
    wsum = _norm()
    fill = {pos: _filler(pos, free) for pos in SQUAD_LIMITS}
    return {p.draft_id: (base - squad_value([q for q in squad if q is not p]
                                            + [fill[p.pos]])) / wsum
            for p in squad}


def raw90(p) -> float:
    """Plain points per 90 this season, no modelling."""
    m = getattr(p, "season_minutes", 0) or 0
    return p.season_points / m * 90.0 if m > 0 else 0.0


def can_replace(new, old) -> tuple[bool, str]:
    """May `new` take `old`'s roster spot? The keep rule, in one place.

    Yes if `old` has left the league or is done for the season. Otherwise
    `new` must be the clearly better player when both are fit, and must not
    be behind on both plain season points and points per 90 (unless `old`
    has lost his place). Returns (allowed, why not).
    """
    if old.left:
        return True, ""
    if getattr(old, "never_drop", False):
        return False, f"{old.name} is on your never-drop list"
    if getattr(old, "out_for_season", False):
        return True, ""
    val = 0.5 * (new.asset + new.asset_now)
    core = getattr(old, "core", False)
    held = old.core_value if core else old.asset
    if val < held * (CORE_MARGIN if core else KEEP_MARGIN):
        return False, f"{old.name} is worth more when fit ({held:.1f} vs {val:.1f}/wk)"
    if old.role_rate >= 0.5 and new.season_points < old.season_points \
            and raw90(new) < raw90(old):
        return False, (f"{old.name} has outscored him "
                       f"({old.season_points:.0f} pts to {new.season_points:.0f})")
    return True, ""


def drop_order(squad: list[Player], cost: dict[int, float] | None = None) -> list[Player]:
    """Who to let go first: men who left or are done for the season, then the
    least valuable when fit. Core and never-drop players come last. A short
    injury or ban moves nobody up this list."""
    def key(p):
        gone = p.left or getattr(p, "out_for_season", False)
        safe = getattr(p, "never_drop", False) or (getattr(p, "core", False) and not gone)
        return (safe, not gone, p.asset)
    return sorted(squad, key=key)


def drop_reason(p: Player) -> str:
    """One short line on why this is the man to let go."""
    if p.left:
        return "left the league"
    if getattr(p, "out_for_season", False):
        return "out for the season" if p.back_gw is None else f"out until GW{p.back_gw}"
    bits = []
    note = getattr(p, "role_note", "")
    if note:
        bits.append(note)
    elif p.recent_n >= 3 and p.recent_starts / p.recent_n < 0.6:
        bits.append(f"started {p.recent_starts} of last {p.recent_n} when fit")
    if p.misses:
        bits.append(f"misses {p.misses}, back {'around ' if getattr(p, 'back_est', False) else ''}GW{p.back_gw}")
    bits.append(f"{p.proj_fit:.1f}/wk fit")
    return ", ".join(bits)


def my_replacement(my_squad: list[Player], pos: str) -> float:
    """Weekly points of the man a new signing would actually displace.

    Not the worst player you own at the position, because you might be
    carrying a legitimate bench player. It is the weakest of those you would
    field, which is what a new arrival has to beat to change anything.
    """
    starters = {"GKP": 1, "DEF": 4, "MID": 4, "FWD": 2}
    group = sorted([p for p in my_squad if p.pos == pos],
                   key=lambda x: x.proj_week, reverse=True)
    if not group:
        return 0.0
    n = min(starters.get(pos, 3), len(group))
    return group[n - 1].proj_week


def waiver_targets(players: list[Player], owned: set[int], my_ids: set[int],
                   pinned: set[int] | None = None) -> list[dict]:
    """Rank free agents by what the best swap for each adds to your team.

    For every free agent this tries every same-position player you own as
    the drop (Draft waivers are like-for-like), re-picks your best XI for
    each of the next HORIZON_GWS weeks with and without the swap, adds the
    long-run tail at when-fit rates, and keeps the drop that loses least.

    Only drops that pass the keep rule (can_replace) are considered, so for
    most free agents most weeks the honest answer is "hold": drop is None
    and drop_why says who is better. The one exception is cover: if you can't
    field the minimum at a position next gameweek, your least valuable
    non-core player there may go for someone who plays.

    gain       points per week, horizon and tail together
    gain_short the same over the next HORIZON_GWS weeks only
    gain_next  next gameweek alone
    drop       the Player to let go, drop_why the reason
    rec        True if the claim is worth making (MIN_CLAIM_GAIN or more)
    """
    pinned = pinned or set()
    my_squad = [p for p in players if p.draft_id in my_ids]
    free = [p for p in players if p.draft_id not in owned
            and not p.left and (p.status or "a").lower() != "u"]

    repl = {pos: my_replacement(my_squad, pos) for pos in SQUAD_LIMITS}
    weights = _weights()
    wsum = sum(weights)
    norm = _norm()

    def week_cands(squad, k):
        return [((p.weeks[k] if k < len(p.weeks) else 0.0), p.pos, p.draft_id)
                for p in squad]
    base_week = [lineup(week_cands(my_squad, k))[0] for k in range(len(weights))]
    base_short = sum(w * v for w, v in zip(weights, base_week))
    base_tail = _TAIL["w"] * _tail(my_squad)

    by_pos: dict[str, list[Player]] = {}
    for p in my_squad:
        by_pos.setdefault(p.pos, []).append(p)

    # Positions you can't field the minimum at next gameweek.
    short_of, cover_drop = {}, {}
    for pos, (lo, _) in FORMATION.items():
        g = by_pos.get(pos, [])
        short_of[pos] = sum(1 for q in g if q.weeks and q.weeks[0] > 0) < lo
        soft = [q for q in g if not q.core and not q.never_drop]
        if soft:
            cover_drop[pos] = min(soft, key=lambda q: q.asset)

    out = []
    for p in free:
        opts, blocks = [], []
        mates = by_pos.get(p.pos, [])
        for x in mates:
            ok, why_not = can_replace(p, x)
            if not ok and short_of[p.pos] and p.weeks and p.weeks[0] > 0 \
                    and x is cover_drop.get(p.pos):
                ok = True
            if not ok:
                blocks.append((x.asset, why_not))
                continue
            trial = [q for q in my_squad if q is not x] + [p]
            wk = [lineup(week_cands(trial, k))[0] for k in range(len(weights))]
            short = sum(w * v for w, v in zip(weights, wk)) - base_short
            total = short + _TAIL["w"] * _tail(trial) - base_tail
            opts.append((total, short, wk[0] - base_week[0], x))
        if opts:
            # Near-ties go to keeping the better player when fit.
            top = max(o[0] for o in opts)
            near = [o for o in opts if o[0] >= top - NEAR_TIE * norm]
            total, short, nxt, drop = min(near, key=lambda o: (not o[3].left, o[3].asset))
            why = drop_reason(drop)
        else:
            total, short, nxt, drop = 0.0, 0.0, 0.0, None
            why = min(blocks)[1] if blocks else ""
        confidence = p.role_rate * p.chance
        out.append({
            "p": p,
            "gain": total / norm,
            "gain_short": short / wsum,
            "gain_next": nxt,
            "gain_total": total,
            "gain_season": total / norm * 36,      # rough rest-of-season value
            "replaces": repl.get(p.pos, 0.0),
            "drop": drop,
            "drop_why": why,
            "rec": drop is not None and total / norm >= MIN_CLAIM_GAIN,
            "confidence": confidence,
            "pinned": p.draft_id in pinned,
        })

    # Pinned players sort to the top regardless of score, because a long shot
    # you want first still costs nothing: if he is gone the claim falls through
    # to the next one on the list.
    out.sort(key=lambda d: (d["pinned"], d["rec"], d["gain"], d["p"].asset),
             reverse=True)
    return out


def drop_candidates(players: list[Player], my_ids: set[int],
                    owned: set[int] | None = None) -> list[Player]:
    """Your own squad, cheapest to lose first.

    Same order the board uses (drop_order): value when fit, core last.
    """
    return drop_order([p for p in players if p.draft_id in my_ids])
