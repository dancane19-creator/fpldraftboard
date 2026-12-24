"""Trade ideas: where your team is short, and who in the league can fix it.

Draft trades have to leave both squads at 2 GK / 5 DEF / 5 MID / 3 FWD, so
there are two shapes:

  1-for-1   same position: a straight upgrade, usually paid for by giving a
            player who fits their XI better than he fits yours.
  2-for-2   the same pair of positions each way. This is how depth at one
            position buys a starter at another: your third-best midfielder
            plus your weakest forward for their good forward plus a midfielder
            they can spare.

Every candidate is scored for both sides with the same model the waiver page
uses (season.squad_value: best XI week by week over the horizon, plus the
when-fit tail), so "you +0.8/wk, them +0.1/wk" means both XIs get better on
our numbers. Trades the other manager loses on are kept out unless the loss
is small, and labelled; nobody accepts a trade that obviously hurts them.

Position strength compares the average when-fit value of each team's
long-run starters at each position, so "FWD 9th of 10" is a like-for-like
ranking across the league.
"""

from __future__ import annotations

from collections import defaultdict
from itertools import combinations

from season import FORMATION, _norm, lineup, squad_value

MIN_GAIN = 0.20        # pts/wk you must gain to bother asking
FAIR = -0.10           # they can lose up to this much and it's still "fair"
STRETCH = -0.35        # beyond FAIR up to here: shown as "they'd need convincing"
PER_MANAGER = 3
TOP = 15

# Managers rarely give up their best player for two lesser ones, however the
# numbers add up. If the best player you'd get is this much better (when-fit
# pts/wk) than the best one you'd give, the trade is marked as a long shot.
STAR_GAP = 0.8

# The keep rule for trades: what comes in must be worth at least what goes
# out, when everyone is fit. Without it a good player's injury (or a quirk of
# who makes the XI) makes giving him away look like a gain.
VALUE_BACK = 1.0


def _asset(p) -> float:
    return getattr(p, "asset", getattr(p, "proj_long", 0.0))


def _cv(p) -> float:
    return getattr(p, "core_value", getattr(p, "proj_long", 0.0))


def _keeps_core(give, get) -> bool:
    """Your core players only go out for someone at least as good at the
    same position."""
    for a in give:
        if getattr(a, "core", False):
            if not any(b.pos == a.pos and _cv(b) >= _cv(a) for b in get):
                return False
    return True


def _value(squad) -> float:
    return squad_value(squad) / _norm()


def _starters(squad) -> dict[str, list]:
    """Long-run starting XI by position (when-fit values)."""
    _, xi = lineup([(getattr(p, "proj_long", 0.0), p.pos, p.draft_id) for p in squad])
    out: dict[str, list] = defaultdict(list)
    for p in squad:
        if p.draft_id in xi:
            out[p.pos].append(p)
    return out


def position_strength(teams: dict[int, list], me: int) -> list[dict]:
    """Your starters' average when-fit value at each position, ranked
    against every team in the league (1 = best)."""
    avg: dict[int, dict[str, float]] = {}
    for entry, squad in teams.items():
        st = _starters(squad)
        avg[entry] = {pos: (sum(p.proj_long for p in st[pos]) / len(st[pos])) if st[pos] else 0.0
                      for pos in FORMATION}
    rows = []
    n = len(teams)
    for pos in FORMATION:
        vals = sorted((a[pos] for a in avg.values()), reverse=True)
        mine = avg.get(me, {}).get(pos, 0.0)
        rank = vals.index(mine) + 1 if mine in vals else n
        league_avg = sum(vals) / len(vals) if vals else 0.0
        st = _starters(teams.get(me, []))[pos]
        rows.append({"pos": pos, "rank": rank, "of": n, "avg": round(mine, 2),
                     "league": round(league_avg, 2),
                     "weakest": min(st, key=lambda p: p.proj_long).name if st else ""})
    return rows


def _avg(ps) -> float:
    return sum(p.proj_long for p in ps) / len(ps) if ps else 0.0


def _why(give, get, mine_before, theirs) -> str:
    """One line on what the trade does for each side."""
    pos_in = sorted({p.pos for p in get})
    bits = []
    for p in get:
        st = getattr(p, "role_note", "") or ""
        bits.append(f"{p.name} {p.proj_long:.1f}/wk when fit" + (f" ({st})" if "benched" in st else ""))
    their_gain = ", ".join(f"{p.name} fits their XI" for p in give
                           if p.proj_long >= min((q.proj_long for q in theirs if q.pos == p.pos),
                                                 default=0))
    s = "; ".join(bits)
    if their_gain:
        s += f". For them: {their_gain}"
    return s


def suggest(players, owners: dict[int, int], my_ids: set[int],
            names: dict[int, str] | None = None) -> dict:
    """Trade ideas for the manager in `my_ids`.

    owners: {draft element id: owner entry id} as sync.draft_picks returns.
    names:  {entry id: team name}, any id form the league uses.
    Returns {"needs": [...], "trades": [...]}.
    """
    names = names or {}
    by_id = {p.draft_id: p for p in players}
    teams: dict[int, list] = defaultdict(list)
    for el, owner in owners.items():
        p = by_id.get(el)
        if p is not None:
            teams[owner].append(p)
    me = next((o for o in teams if o in my_ids), None)
    if me is None:
        return {"needs": [], "trades": []}
    mine = teams[me]
    base_me = _value(mine)
    needs = position_strength(teams, me)

    out = []
    for entry, theirs in teams.items():
        if entry == me or len(theirs) < 11:
            continue
        base_them = _value(theirs)
        cands = []

        def score(give, get):
            if not _keeps_core(give, get):
                return
            if any(getattr(a, "never_drop", False) for a in give):
                return
            if any(getattr(b, "out_for_season", False) for b in get):
                return
            if sum(map(_asset, get)) < VALUE_BACK * sum(map(_asset, give)):
                return
            ids_g = {p.draft_id for p in give}
            ids_r = {p.draft_id for p in get}
            new_me = [p for p in mine if p.draft_id not in ids_g] + list(get)
            dm = _value(new_me) - base_me
            if dm < MIN_GAIN:
                return
            new_them = [p for p in theirs if p.draft_id not in ids_r] + list(give)
            dt = _value(new_them) - base_them
            if dt < STRETCH:
                return
            star = max(_cv(b) for b in get) - max(_cv(a) for a in give)
            cands.append((dm, dt - (0.3 if star > STAR_GAP else 0.0), give, get, star))

        # 1-for-1, same position. Only ask for someone who would start for you.
        for b in theirs:
            for a in mine:
                if a.pos == b.pos and b.proj_long > a.proj_long:
                    score((a,), (b,))

        # 2-for-2 across two positions: the shape that turns surplus into need.
        their_pairs: dict[tuple, list] = defaultdict(list)
        for b1, b2 in combinations(theirs, 2):
            if b1.pos != b2.pos:
                their_pairs[tuple(sorted((b1.pos, b2.pos)))].append((b1, b2))
        for a1, a2 in combinations(mine, 2):
            if a1.pos == a2.pos:
                continue
            key = tuple(sorted((a1.pos, a2.pos)))
            for b1, b2 in their_pairs.get(key, []):
                # At least one of theirs must be better than who he replaces.
                ga = {a1.pos: a1, a2.pos: a2}
                if not any(b.proj_long > ga[b.pos].proj_long + 0.3 for b in (b1, b2)):
                    continue
                score((a1, a2), (b1, b2))

        # Best few per manager, fair ones first, no player offered twice.
        # fair ones first, and among those the ones that upgrade a weak position.
        weak = {n["pos"]: n["rank"] for n in needs if n["rank"] > n["of"] / 2}

        def helps_need(give, get):
            return max((weak[b.pos] for b in get if b.pos in weak and any(
                a.pos == b.pos and _asset(b) > _asset(a) + 0.4 for a in give)), default=0)
        cands.sort(key=lambda c: (c[1] >= FAIR, c[4] <= STAR_GAP, helps_need(c[2], c[3]),
                                  c[0] + 0.5 * min(c[1], 0)), reverse=True)
        used = set()
        kept = 0
        for dm, dt, give, get, star in cands:
            ids = {p.draft_id for p in give + get}
            if ids & used:
                continue
            used |= ids
            new_me = [p for p in mine if p not in give] + list(get)
            before, after = _starters(mine), _starters(new_me)
            fixes = [pos for pos in FORMATION
                     if _avg(after[pos]) > _avg(before[pos]) + 0.15]
            out.append({
                "fixes": fixes,
                "entry": entry,
                "team": names.get(entry, f"entry {entry}"),
                "give": [p.draft_id for p in give],
                "get": [p.draft_id for p in get],
                "give_n": [p.name for p in give],
                "get_n": [p.name for p in get],
                "you": round(dm, 2),
                "them": round(dt + (0.3 if star > STAR_GAP else 0.0), 2),
                "fair": ("long shot: their best player" if star > STAR_GAP else
                         "win-win" if dt >= 0.1 else
                         "fair" if dt >= FAIR else "they'd need convincing"),
                "why": _why(give, get, mine, theirs),
                "shape": f"{len(give)}-for-{len(get)}",
            })
            kept += 1
            if kept >= PER_MANAGER:
                break

    need_rank = {n["pos"]: n["rank"] for n in needs}
    # Fair trades first, then the biggest gain; trades that fix your weakest
    # position get a nudge.
    def key(t):
        worst = max((need_rank.get(p, 0) for p in t["fixes"]), default=0)
        realistic = t["fair"] in ("win-win", "fair")
        # Trades that fix a below-average position come first: that is the
        # reason to trade at all.
        return (realistic, worst > len(teams) / 2, t["you"] + 0.05 * worst)
    out.sort(key=key, reverse=True)
    return {"needs": needs, "trades": out[:TOP]}
