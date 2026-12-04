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

import re
from datetime import date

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

# Later weeks count a little less: projections get less certain, and you get
# another waiver window every week to correct course.
WEEK_DECAY = 0.90

# Share of the start-rate estimate that comes from the recent window rather
# than the whole season. Role changes (a new signing taking a place, a manager
# change) show up here weeks before the season average catches up.
RECENT_WEIGHT = 0.60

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


def return_gw(p: Player, snap: dict, today: date | None = None) -> tuple[int | None, int]:
    """(first gameweek he can play again, how many of the next HORIZON_GWS
    he misses). (None, 0) for anyone not flagged.

    A flagged player with no date in the note is assumed out for the whole
    horizon, which is the conservative reading and what the note usually
    means when FPL leaves the date off.
    """
    events = upcoming_events(snap)
    if not events:
        return None, 0
    nxt = events[0].get("id")
    p_next = play_next(p)
    if p_next >= 0.75:
        return None, 0
    back = parse_return_date(p.news, today)
    horizon = events[:HORIZON_GWS]
    if back is None:
        if p_next > 0:
            return nxt, 0          # a doubt, not an absence
        return None, len(horizon)
    for i, e in enumerate(horizon):
        dl = (e.get("deadline_time") or "")[:10]
        if dl and dl >= back.isoformat():
            return e.get("id"), i
    return None, len(horizon)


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


def recent_role(p: Player, snap: dict) -> tuple[int, int, int, float]:
    """(GWs in window, starts, sub appearances, avg minutes when not starting)
    over the recent per-gameweek data fetch_all keeps in snap["recent"].

    A player who is injured or suspended right now has an explained run of
    zero-minute weeks at the end of the window; those are dropped so a
    starter coming back from a knock isn't mistaken for a benched one.
    """
    rec = snap.get("recent") or {}
    gws = sorted(int(g) for g in rec if str(g).isdigit())
    window = []
    for g in gws:
        row = (rec.get(str(g)) or {}).get(str(p.draft_id))
        m, st = (row[0], row[1]) if row else (0, 0)
        window.append((m, st))
    absent_now = p.play_next < 1.0 or (p.status or "a").lower() in "idsn"
    if absent_now:
        while window and window[-1] == (0, 0):
            window.pop()
    n = len(window)
    starts = sum(1 for m, st in window if st > 0)
    subs = sum(1 for m, st in window if st == 0 and m > 0)
    non_start = [m for m, st in window if st == 0]
    bench_mins = (sum(non_start) / len(non_start)) if non_start else 0.0
    return n, starts, subs, bench_mins


def enrich(players: list[Player], snap: dict) -> None:
    """Attach observed season form to each player, in place.

    Adds: games, starts, start_rate, role_rate, p90, dc_p90, dc_hit,
    proj_week, proj_fit, weeks (per-GW projection over HORIZON_GWS),
    proj_horizon.
    """
    gw = current_event(snap)
    draft_by_id = {e["id"]: e for e in (snap.get("draft") or {}).get("elements", [])}
    events = upcoming_events(snap)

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

        # Defensive actions per 90, and a crude estimate of how often that
        # clears the 2-point threshold. The feed gives a season total of raw
        # actions, not per-match, so this cannot see variance within it.
        p.dc_p90 = (dc / nineties) if nineties > 0.3 else 0.0
        thr = DC_THRESHOLD.get(p.pos, 999)
        p.dc_hit = max(0.0, min(0.95, (p.dc_p90 - thr * 0.55) / (thr * 0.75))) \
            if p.dc_p90 > 0 else 0.0

        p.play_next = play_next(p)

        # Role: the season start rate, pulled toward what has happened lately.
        # Sub appearances are an unambiguous "lost his place" signal and get
        # full weight. A window of nothing but zero-minute weeks is ambiguous
        # (unused sub, or an injury FPL has since cleared) so it gets less.
        n, rs, subs, bench_mins = recent_role(p, snap)
        p.recent_n, p.recent_starts, p.recent_subs = n, rs, subs
        role = p.start_rate
        if n >= 2:
            recent = rs / n
            wr = RECENT_WEIGHT * min(1.0, n / 4.0)
            if rs == 0 and subs == 0:
                wr = min(wr, 0.30)
            role = wr * recent + (1.0 - wr) * p.start_rate
        p.role_rate = role

        # Expected minutes when fit: full games for the share he starts, plus
        # what he actually gets off the bench the rest of the time.
        if n >= 2:
            bench = min(30.0, bench_mins)
        elif mins > 0 and gw > starts:
            bench = min(30.0, max(0.0, mins - 85.0 * starts) / max(1.0, gw - starts))
        else:
            bench = 0.0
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

        # The next HORIZON_GWS weeks, reading the injury note for a return
        # date and the fixture list for who he plays (and whether he plays
        # twice or not at all). This drives the drop decision.
        p.back_gw, p.misses = return_gw(p, snap)
        p.weeks = weekly_projection(p, events)
        p.proj_horizon = sum(p.weeks)


def weekly_projection(p: Player, events: list[dict],
                      horizon: int = HORIZON_GWS) -> list[float]:
    """Projected points for each of the next `horizon` gameweeks.

    Week one uses next-round availability; after that he is assumed fit
    unless the injury note puts him out. Each week is scaled by fixture
    difficulty, summed for a double and zeroed for a blank.
    """
    gws = [e.get("id") for e in events[:horizon] if e.get("id")]
    if not gws:
        return [p.proj_week] + [p.proj_fit] * (horizon - 1)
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
        base = p.proj_week if k == 0 else p.proj_fit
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
        out.append(p.proj_fit)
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
    every week so a suspended starter is covered by whoever is next up."""
    total = 0.0
    for k, w in enumerate(_weights(horizon)):
        cands = [((p.weeks[k] if k < len(p.weeks) else 0.0), p.pos, p.draft_id)
                 for p in squad]
        total += w * lineup(cands)[0]
    return total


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
    return SimpleNamespace(pos=pos, draft_id=-1, weeks=weeks)


def drop_costs(squad: list[Player], free: list[Player] | None = None) -> dict[int, float]:
    """What losing each player costs your lineup, per week over the horizon.

    Draft has no empty roster spots, so every drop is a swap: the cost is
    measured with a replacement-level free agent at the same position coming
    in. Zero (or below) means he wouldn't make your XI over a waiver body.
    """
    base = squad_value(squad)
    wsum = sum(_weights())
    fill = {pos: _filler(pos, free) for pos in SQUAD_LIMITS}
    return {p.draft_id: (base - squad_value([q for q in squad if q is not p]
                                            + [fill[p.pos]])) / wsum
            for p in squad}


def drop_order(squad: list[Player], cost: dict[int, float]) -> list[Player]:
    """Squad cheapest-to-lose first, near-ties going to the weaker player."""
    left, out = list(squad), []
    while left:
        lo = min(cost.get(p.draft_id, 0.0) for p in left)
        near = [p for p in left if cost.get(p.draft_id, 0.0) <= lo + NEAR_TIE]
        pick = min(near, key=lambda p: (p.proj_fit, sum(p.weeks), p.role_rate))
        out.append(pick)
        left.remove(pick)
    return out


def drop_reason(p: Player) -> str:
    """One short line on why this is the man to let go."""
    if p.left:
        return "left the league"
    if p.misses >= HORIZON_GWS:
        return "out, no return date" if p.back_gw is None else f"out until GW{p.back_gw}"
    bits = []
    if p.recent_n >= 3 and p.recent_starts / p.recent_n < 0.6:
        bits.append(f"started {p.recent_starts} of last {p.recent_n}")
    if p.misses:
        bits.append(f"misses {p.misses}, back GW{p.back_gw}")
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
    each of the next HORIZON_GWS weeks with and without the swap, and keeps
    the drop that loses least. So a bench player is dropped before a
    starter who is serving a short ban, a man who has left the league goes
    first of all, and a claim that would only sit on your bench scores
    close to zero however good his own numbers look.

    gain       decay-weighted points per week over the horizon
    gain_next  the same for next gameweek alone
    drop       the Player to let go, drop_why the reason
    """
    pinned = pinned or set()
    my_squad = [p for p in players if p.draft_id in my_ids]
    free = [p for p in players if p.draft_id not in owned
            and not p.left and (p.status or "a").lower() != "u"]

    repl = {pos: my_replacement(my_squad, pos) for pos in SQUAD_LIMITS}
    weights = _weights()
    wsum = sum(weights)

    # Per-week base lineup, computed once.
    def week_cands(squad, k):
        return [((p.weeks[k] if k < len(p.weeks) else 0.0), p.pos, p.draft_id)
                for p in squad]
    base_week = [lineup(week_cands(my_squad, k))[0] for k in range(len(weights))]
    base = sum(w * v for w, v in zip(weights, base_week))

    by_pos: dict[str, list[Player]] = {}
    for p in my_squad:
        by_pos.setdefault(p.pos, []).append(p)

    out = []
    for p in free:
        best = None
        if my_squad and any(v > 0 for v in p.weeks):
            opts = []
            for x in by_pos.get(p.pos, []):
                trial = [q for q in my_squad if q is not x] + [p]
                wk = [lineup(week_cands(trial, k))[0] for k in range(len(weights))]
                total = sum(w * v for w, v in zip(weights, wk)) - base
                opts.append((total, wk[0] - base_week[0], x))
            if opts:
                # Near-ties (typically two bench players, both costing almost
                # nothing) go to keeping the better player when fit.
                top = max(o[0] for o in opts)
                near = [o for o in opts if o[0] >= top - NEAR_TIE * wsum]
                best = min(near, key=lambda o: (o[2].proj_fit, sum(o[2].weeks)))
        if best:
            total, nxt, drop = best
        else:
            total, nxt, drop = -wsum * repl.get(p.pos, 0.0), 0.0, None
        confidence = p.role_rate * p.chance
        out.append({
            "p": p,
            "gain": total / wsum,
            "gain_next": nxt,
            "gain_total": total,
            "gain_season": total / wsum * 36,      # rough rest-of-season value
            "replaces": repl.get(p.pos, 0.0),
            "drop": drop,
            "drop_why": drop_reason(drop) if drop else "",
            "confidence": confidence,
            "pinned": p.draft_id in pinned,
        })

    # Pinned players sort to the top regardless of score, because a long shot
    # you want first still costs nothing: if he is gone the claim falls through
    # to the next one on the list.
    out.sort(key=lambda d: (d["pinned"], d["gain"], d["gain_next"]), reverse=True)
    return out


def drop_candidates(players: list[Player], my_ids: set[int],
                    owned: set[int] | None = None) -> list[Player]:
    """Your own squad, cheapest to lose first.

    Ordered by what each player is worth to your lineup over the horizon,
    so a bench player goes before a starter serving a two-match ban.
    """
    mine = [p for p in players if p.draft_id in my_ids]
    free = [p for p in players if owned is not None and p.draft_id not in owned]
    return drop_order(mine, drop_costs(mine, free or None))
