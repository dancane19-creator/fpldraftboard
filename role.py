"""Why a player did or didn't play, and who plays when someone is out.

season.py turns minutes into projections. This module decides what those
minutes *mean*, because the same blank week can be three different things:

  * a ban          - he was sent off (or hit the yellow-card limit). Says
                     nothing about his place; Tarkowski is still Everton's
                     first-choice centre-back after a red card.
  * an absence     - injured or ill. Also says nothing about his place.
  * being dropped  - fit, available, and the manager picked someone else.
                     This is the only one that should lower his role.

Every finished gameweek in the window is classified from structured data:
red and yellow cards in the per-match stats, an early exit just before a
run of blank weeks, whether he walked straight back into the side
afterwards, FPL's injury flag at the time (from the status log the board
now keeps between runs) and FPL's flag right now. Excused weeks are taken
out of the start-rate sample entirely.

Two team-level effects are layered on top:

  * deputy starts  - a player who has only been starting because the regular
                     was injured gets little credit for those starts once
                     the regular is fit again.
  * next man up    - when a regular is out (or doubtful) in a coming week,
                     his expected starts are handed to the teammates at the
                     same position who are most likely to replace him, judged
                     by who actually got the minutes most recently. That is
                     the "Gomes gets more minutes with Goretzka injured" case.

Nothing here reads headlines; they stay context for a human (see news.py).
"""

from __future__ import annotations

from dataclasses import dataclass

# The role sample: the last six gameweeks his club played, recent ones
# counting more.
ROLE_WINDOW = 6
RECENCY = 0.85

# Share of the role estimate that comes from the recent window rather than
# the season, once there are four or more weeks of usable evidence.
RECENT_WEIGHT = 0.65

# Premier League bans. A straight red is three matches; a second yellow is
# one, but FPL records both as a red card, so three is assumed and the ban
# simply ends early if he plays again. Yellow-card limits: five by GW19 is a
# one-match ban, ten by GW32 is two.
RED_BAN = 3
YELLOW_BANS = ((5, 19, 1), (10, 32, 2))

# Started but went off before this many minutes, then missed games: injured.
EARLY_EXIT = 60

# Went off at or before half-time: the bench cameos that follow are him
# being eased back, not dropped (Cunha GW11-13: off at 45', then 27' and 29').
HALF_TIME_EXIT = 50

# A start that only happened because the regular was out counts this much
# toward the deputy's role once the regular is fit.
DEPUTY_CREDIT = 0.35

# Who stands in: a regular is anyone starting at least this share of the
# games he's available for. A stand-in's role is capped at MAX_STANDIN.
REGULAR = 0.55
MAX_STANDIN = 0.92

# FPL's positions are coarse (a holding midfielder and a winger are both
# MID), so not every freed start goes to a like-for-like teammate: some go
# to a formation change or a player from another line.
LIKE_FOR_LIKE = 0.80

EXCUSED = ("ban", "injury", "absent")

# How much a kind of week counts in the start-rate sample. An unexplained
# blank week for a player who was a regular beforehand ("unknown") is
# half-evidence: he may have been dropped, or injured without a flag.
SAMPLE_WEIGHT = {"start": 1.0, "sub": 1.0, "unused": 1.0,
                 "unknown": 0.5, "return": 0.5}


@dataclass
class Match:
    gw: int
    m: float = 0.0
    st: int = 0
    pts: float = 0.0
    red: int = 0
    yel: int = 0
    xg: float = 0.0
    xa: float = 0.0
    kind: str = "unused"       # start sub unused unknown return ban injury absent blank
    why: str = ""


def _row(rec: dict, g: int, pid: int) -> list:
    r = list((rec.get(str(g)) or {}).get(str(pid)) or [])
    return r + [0] * (7 - len(r))


def team_played(players, rec: dict) -> dict[int, set[str]]:
    """Clubs with at least one player on the pitch in each gameweek, so a
    blank week for his club isn't mistaken for him being left out."""
    team_of = {p.draft_id: p.team_short for p in players}
    out: dict[int, set[str]] = {}
    for g, row in rec.items():
        if not str(g).isdigit():
            continue
        s = out.setdefault(int(g), set())
        for pid, r in (row or {}).items():
            if r and r[0] > 0:
                t = team_of.get(int(pid))
                if t:
                    s.add(t)
    return out


def _flag_kind(entry) -> str | None:
    """What FPL's flag before a gameweek says about missing it."""
    if not entry:
        return None
    st, ch = (entry + [None])[:2]
    st = (st or "a").lower()
    if st == "s":
        return "ban"
    if st in ("i", "n", "u"):
        return "injury"
    if st == "d":
        return "injury"                       # didn't play while flagged doubtful
    return None


def history(p, rec: dict, played: dict, log: dict, season_yel: float | None) -> list[Match]:
    """Every gameweek in the window, classified."""
    gws = sorted(int(g) for g in rec if str(g).isdigit())
    window_yel = sum(_row(rec, g, p.draft_id)[4] for g in gws)
    cum_yel = (season_yel - window_yel) if season_yel is not None else None
    ban_left, ban_why = 0, ""
    out: list[Match] = []
    for g in gws:
        r = _row(rec, g, p.draft_id)
        mt = Match(gw=g, m=r[0], st=int(r[1]), pts=r[2], red=int(r[3]),
                   yel=int(r[4]), xg=r[5], xa=r[6])
        if p.team_short not in played.get(g, set()):
            mt.kind = "blank"
        elif mt.m > 0:
            mt.kind = "start" if mt.st > 0 else "sub"
            ban_left = 0                      # he's playing, so no ban now
            # A cameo while FPL had him flagged is fitness management.
            if mt.kind == "sub" and _flag_kind((log.get(str(g)) or {}).get(str(p.draft_id))):
                mt.kind, mt.why = "return", "flagged, eased back"
        elif ban_left > 0:
            mt.kind, mt.why = "ban", ban_why
            ban_left -= 1
        else:
            fk = _flag_kind((log.get(str(g)) or {}).get(str(p.draft_id)))
            if fk:
                mt.kind = fk
                mt.why = "flagged suspended" if fk == "ban" else "flagged injured"
        # Bans earned in this match start from the next one.
        if mt.kind in ("start", "sub"):
            if mt.red:
                ban_left, ban_why = RED_BAN, f"red card GW{g}"
            if cum_yel is not None:
                before = cum_yel
                cum_yel += mt.yel
                for thr, until, n in YELLOW_BANS:
                    if before < thr <= cum_yel and g <= until:
                        ban_left, ban_why = max(ban_left, n), f"{thr} yellows by GW{g}"
        out.append(mt)
    _before_debut(p, out)
    _after_early_exit(out)
    # How often he started before the window opened, from season totals: the
    # only evidence of whether he was a regular when a run of blank weeks
    # starts right at the beginning of the window (Semenyo, hurt in GW7).
    pre_gws = (gws[0] - 1) if gws else 0
    pre_starts = getattr(p, "season_starts", 0) - sum(1 for m in out if m.st > 0)
    pre_rate = min(1.0, pre_starts / pre_gws) if pre_gws > 0 and pre_starts >= 0 else None
    _explain_streaks(p, out, pre_rate)
    return out


def _after_early_exit(ms: list[Match]) -> None:
    """Bench cameos straight after going off at half-time are him being
    eased back from a knock: half-weight evidence, like any return."""
    live = [m for m in ms if m.kind != "blank"]
    for i, m in enumerate(live):
        if m.kind == "start" and m.m <= HALF_TIME_EXIT and not m.red:
            for n in live[i + 1:i + 3]:
                if n.kind != "sub":
                    break
                n.kind, n.why = "return", f"eased back after going off at {int(m.m)}' in GW{m.gw}"


def _before_debut(p, ms: list[Match]) -> None:
    """Blank weeks before a player's first minutes of the season aren't him
    being left out: he hadn't signed yet, or was injured from the start.
    Only knowable when every minute he has played falls inside the window."""
    played = sum(m.m for m in ms)
    if played <= 0 or played + 1 < getattr(p, "season_minutes", 0):
        return
    for m in ms:
        if m.m > 0:
            break
        if m.kind in ("unused", "injury"):
            m.kind, m.why = "blank", "before his first game this season"


def _explain_streaks(p, ms: list[Match], pre_rate: float | None = None) -> None:
    """Second pass over runs of blank weeks the first pass couldn't explain.

    A regular (judged on the games before the streak, or on his record before
    the window when the streak opens it) whose run of blank weeks ends with
    him back in the starting XI, either straight away or after a sub
    appearance or two, was absent rather than dropped. So was a regular who
    played no minutes at all for three weeks or more and has since come back:
    dropped players nearly always still get minutes off the bench.
    """
    live = [m for m in ms if m.kind != "blank"]
    i = 0
    while i < len(live):
        if live[i].kind != "unused":
            i += 1
            continue
        j = i
        while j < len(live) and live[j].kind == "unused":
            j += 1
        streak = live[i:j]
        before = live[:i]
        prev = before[-1] if before else None
        nxt = live[j] if j < len(live) else None
        apps = [m for m in before if m.kind in ("start", "sub", "return")]
        starts = [m for m in before if m.kind == "start"]
        if apps:
            regular = len(starts) >= max(1, 0.6 * len(apps))
        elif pre_rate is not None:
            regular = pre_rate >= 0.6
        else:
            regular = p.start_rate >= 0.6
        after = [m for m in live[j:j + 3] if m.kind in ("start", "sub")]
        back_starting = any(m.kind == "start" for m in after[:3])
        kind, why = "unused", ""
        if prev and prev.kind == "start" and prev.m < EARLY_EXIT and not prev.red:
            kind, why = "injury", f"went off after {int(prev.m)}' in GW{prev.gw}"
        elif nxt is not None and regular and (back_starting or len(streak) >= 3):
            kind, why = "absent", ("back starting since" if back_starting
                                   else "no minutes at all, then back")
        elif nxt is None and _absent_now(p):
            kind = "ban" if (p.status or "").lower() == "s" else "injury"
            why = "flagged now"
        elif regular:
            kind, why = "unknown", "regular before, no reason in the data"
        for m in streak:
            m.kind, m.why = kind, why
        # Easing back in: the first sub appearances right after an excused
        # absence say little about his place.
        if kind in EXCUSED:
            k = j
            while k < len(live) and live[k].kind == "sub" and k < j + 2:
                live[k].kind = "return"
                k += 1
        i = j


def _absent_now(p) -> bool:
    st = (p.status or "a").lower()
    return st in ("i", "s", "n", "u") or p.play_next <= 0.5


def sample(ms: list[Match], deputy_gws: set[int] = frozenset()) -> tuple[float | None, float, int, int, int]:
    """(recent start rate when available, weighted sample size, starts,
    available weeks, sub appearances) over the role window."""
    live = [m for m in ms if m.kind != "blank"][-ROLE_WINDOW:]
    num = den = 0.0
    n_av = starts = subs = 0
    for age, m in enumerate(reversed(live)):
        wt = SAMPLE_WEIGHT.get(m.kind)
        if wt is None:
            continue                          # excused: not evidence either way
        w = (RECENCY ** age) * wt
        s = 1.0 if m.kind == "start" else 0.0
        if s and m.gw in deputy_gws:
            s = DEPUTY_CREDIT
        num += w * s
        den += w
        n_av += 1
        starts += m.kind == "start"
        subs += m.kind == "sub"
    return (num / den if den else None), den, starts, n_av, subs


def blend(recent: float | None, den: float, season: float) -> float:
    if recent is None:
        return season
    wr = RECENT_WEIGHT * min(1.0, den / 3.0)
    return wr * recent + (1.0 - wr) * season


def season_rate(p, ms: list[Match], gw: int) -> float:
    """Season starts over the games he was actually available for, as far
    as the window can tell. A player whose whole season sits inside the
    window is measured from his debut."""
    excused = sum(1 for m in ms if m.kind in EXCUSED)
    blanks = sum(1 for m in ms if m.kind == "blank")
    played = sum(m.m for m in ms)
    if ms and played > 0 and played + 1 >= p.season_minutes:
        gw = len(ms)                          # nothing before the window
    avail = max(p.season_starts, gw - excused - blanks, 1.0)
    return min(1.0, p.season_starts / avail)


def assign(players, snap: dict) -> None:
    """Classify every player's recent weeks and set his role, in place.

    Sets on each player: matches, role_rate (start share when available),
    recent_starts / recent_n / recent_subs (starts out of available weeks),
    bench_mins, role_note, form_poor.
    """
    rec = snap.get("recent") or {}
    log = snap.get("status_log") or {}
    gw = int((snap.get("game") or {}).get("current_event") or 0)
    played = team_played(players, rec)
    yel = {e["id"]: e.get("yellow_cards")
           for e in (snap.get("draft") or {}).get("elements", [])}

    for p in players:
        y = yel.get(p.draft_id)
        p.matches = history(p, rec, played, log, float(y) if y is not None else None) \
            if rec else []
        _set_role(p, p.matches, gw)

    # Deputies: a start made while a now-fit regular at his club and position
    # was banned or injured counts for little.
    groups = _groups(players)
    for g in groups.values():
        regs = [q for q in g if q.role_rate >= 0.75 and q.play_next >= 0.75
                and not getattr(q, "left", False)]
        for p in g:
            dep, names = set(), []
            for q in regs:
                if q is p:
                    continue
                out_gws = {m.gw for m in q.matches if m.kind in EXCUSED}
                mine = {m.gw for m in p.matches if m.kind == "start"} & out_gws
                # Only a deputy if he wasn't starting anyway: a regular who
                # kept playing while a teammate was out is just a regular.
                other = [m for m in p.matches if m.gw not in out_gws
                         and SAMPLE_WEIGHT.get(m.kind) is not None]
                if other and sum(m.kind == "start" for m in other) >= 0.5 * len(other):
                    continue
                if mine:
                    dep |= mine
                    names.append(q.name)
            if dep:
                _set_role(p, p.matches, gw, dep)
                p.role_note = _join(p.role_note,
                                    f"{len(dep)} of his starts came with {', '.join(names)} out")


def _set_role(p, ms: list[Match], gw: int, deputy: set[int] = frozenset()) -> None:
    recent, den, starts, n_av, subs = sample(ms, deputy)
    season = season_rate(p, ms, gw) if gw else p.start_rate
    p.season_avail = season
    p.role_rate = blend(recent, den, season)
    p.recent_starts, p.recent_n, p.recent_subs = starts, n_av, subs
    live = [m for m in ms if m.kind != "blank"][-ROLE_WINDOW:]
    non_start = [m.m for m in live if m.kind in ("sub", "unused", "return")]
    p.bench_mins = (sum(non_start) / len(non_start)) if non_start else 0.0
    # Form over the whole fetched window: a benched player's cameos in the
    # last six alone are too few minutes to judge.
    p.form_poor = _form_poor(p, [m for m in ms if m.kind != "blank"])
    p.role_note = _note(p, live)


def _form_poor(p, live: list[Match]) -> bool:
    """Recent output well below his own season level."""
    apps = [m for m in live if m.m > 0]
    mins = sum(m.m for m in apps)
    if len(apps) < 2 or mins < 90 or p.p90 <= 0:
        return False
    rp90 = sum(m.pts for m in apps) / mins * 90.0
    return rp90 < 0.7 * p.p90


def _note(p, live: list[Match]) -> str:
    bits = []
    adj = getattr(p, "xg_adj", 0.0)
    if adj >= 0.35:
        bits.append(f"underlying numbers better than his points (+{adj:.1f}/90 from xG/xA)")
    elif adj <= -0.35:
        bits.append(f"points running ahead of his xG/xA ({adj:.1f}/90)")
    bans = [m for m in live if m.kind == "ban"]
    if bans:
        bits.append(f"{bans[0].why or 'suspended'}, banned {len(bans)}")
    inj = [m for m in live if m.kind == "injury"]
    if inj:
        bits.append(f"missed {len(inj)} injured" +
                    (f" ({inj[0].why})" if inj[0].why.startswith("went off") else ""))
    ab = [m for m in live if m.kind == "absent"]
    if ab:
        n_ab = sum(1 for m in getattr(p, "matches", live) if m.kind == "absent")
        bits.append(f"missed {n_ab} (likely injured), {ab[-1].why}")
    ret = [m for m in live if m.kind == "return" and m.why]
    if ret:
        bits.append(f"{len(ret)} bench cameo{'s' if len(ret) > 1 else ''} while easing back")
    unk = [m for m in live if m.kind == "unknown"]
    if unk:
        bits.append(f"missed {len(unk)}, reason unclear")
    benched = [m for m in live if m.kind in ("sub", "unused")]
    if p.recent_n >= 3 and len(benched) >= 2 and p.recent_starts / p.recent_n < 0.5:
        b = f"benched {len(benched)} of last {p.recent_n} when fit"
        if p.form_poor:
            b += " after poor form"
        bits.append(b)
    return "; ".join(bits)


def _join(a: str, b: str) -> str:
    return f"{a}; {b}" if a else b


def _groups(players) -> dict[tuple[str, str], list]:
    g: dict[tuple[str, str], list] = {}
    for p in players:
        if not getattr(p, "left", False):
            g.setdefault((p.team_short, p.pos), []).append(p)
    return g


def _avail(p, k: int) -> float:
    """Chance he's available in week k of the horizon (0 = next GW)."""
    if k < getattr(p, "misses", 0):
        return 0.0
    return p.play_next if k == 0 else 1.0


def redistribute(players, horizon: int) -> None:
    """Hand a missing regular's starts to whoever is most likely to replace
    him, week by week. Sets p.role_weeks (per-week start share when
    available) and p.opp_note.

    The stand-in is judged on who actually got the minutes most recently,
    which is the best evidence of the manager's pecking order: the player
    who came on when the regular went off injured is usually the one who
    starts the next game.
    """
    for p in players:
        p.role_weeks = [p.role_rate] * horizon
        p.opp_note = ""
    for (team, pos), g in _groups(players).items():
        if len(g) < 2:
            continue
        regs = [q for q in g if q.role_rate >= REGULAR]
        for k in range(horizon):
            out = [(q, 1.0 - _avail(q, k)) for q in regs]
            out = [(q, u) for q, u in out if u > 0.2]
            freed = LIKE_FOR_LIKE * sum(q.role_rate * u for q, u in out)
            if freed < 0.15:
                continue
            gone = {q.draft_id for q, u in out if u >= 0.5}
            cands = [c for c in g if c.draft_id not in gone and _avail(c, k) >= 0.75
                     and c.role_weeks[k] < MAX_STANDIN - 0.05]
            scores = {c.draft_id: _standin_score(c) for c in cands}
            cands = [c for c in cands if scores[c.draft_id] > 0.05]
            if not cands:
                continue
            tot = sum(scores[c.draft_id] ** 2 for c in cands)
            for c in sorted(cands, key=lambda c: -scores[c.draft_id]):
                share = scores[c.draft_id] ** 2 / tot
                boost = min(MAX_STANDIN - c.role_weeks[k], freed * share)
                if boost <= 0:
                    continue
                c.role_weeks[k] += boost
                if boost >= 0.12 and not c.opp_note:
                    who = ", ".join(q.name for q, u in out)
                    c.opp_note = f"{who} {'doubtful' if k == 0 and all(u < 1 for _, u in out) else 'out'}: next in line"


def _standin_score(c) -> float:
    """How likely he is to be the one who steps in: minutes in the latest
    match his club played, minutes over the last three, and quality."""
    live = [m for m in getattr(c, "matches", []) if m.kind != "blank"]
    last = live[-1].m / 90.0 if live else 0.0
    last3 = live[-3:]
    avg3 = (sum(m.m for m in last3) / (90.0 * len(last3))) if last3 else 0.0
    base = {"GKP": 3.5, "DEF": 3.5, "MID": 4.0, "FWD": 4.0}.get(c.pos, 3.5)
    q = min(1.0, max(0.0, c.p90 / base)) if c.p90 else 0.3
    return 0.45 * min(1.0, last) + 0.35 * min(1.0, avg3) + 0.20 * q
