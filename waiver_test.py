"""Waiver model regression test, built from the real board (Dec 2026).

What went wrong on the live board and is pinned here:

  GW13  Watkins (status "u", "Has joined Al Hilal permanently") was the #1
        claim. Thomas-Asante was paired with dropping Delap, a starter on a
        two-match ban, instead of Wissa, who has lost his place.
  GW15  O'Nien was paired with dropping Tarkowski (sent off, served a
        three-match ban, first-choice centre-back) and half the midfield
        claims with dropping Semenyo (went off injured, missed two, back in
        the side). Both read as "started 3 of last 6" with no reason. And
        nothing knew Gomes stands to start more with Goretzka injured.

Run:  py waiver_test.py
"""
from datetime import date, timedelta

from model import Player, has_left
import season
from season import drop_candidates, enrich, waiver_targets

TODAY = date.today()


def d(days: int) -> date:
    return TODAY + timedelta(days=days)


def note(days: int) -> str:
    return d(days).strftime("%d %b").lstrip("0")


GW = 15
WINDOW = list(range(GW - 7, GW + 1))          # GW8..GW15, as fetch_recent keeps
EVENTS = [{"id": GW + 1 + k, "deadline_time": f"{d(2 + 7 * k).isoformat()}T11:00:00Z"}
          for k in range(38 - GW)]


def fixtures(diffs):
    return [{"opp": "X", "h": True, "d": dd, "gw": GW + 1 + k, "t": ""}
            for k, dd in enumerate(diffs)]


_next_id = [1000]

# Shorthand for a match: S = full start, B = didn't play, s(n) = sub for n
# minutes, X(n) = started and went off after n, R = started and sent off.
S = (90, 1)
B = (0, 0)


def s(n):
    return (n, 0)


def X(n):
    return (n, 1)


R = (60, 1, 1)


def make(name, pos, team, *, pts, recent, status="a", news="", chance=None,
         proj=0.0, ep=0.0, diffs=None, start_pct=0.0, form=0.0, yel=0,
         rpts=None, season_extra=(0, 0), xg=None):
    """recent: one tuple per gameweek in WINDOW, oldest first.
    season_extra: (minutes, starts) played before the window."""
    _next_id[0] += 1
    pid = _next_id[0]
    p = Player(draft_id=pid, code=pid, name=name, full_name=name, pos=pos,
               team=team, team_short=team, price=6.0, draft_rank=100,
               ep_next=ep, status=status, chance=1.0 if status == "a" else 0.05,
               news=news, pens=None, corners=None, freekicks=None,
               last_season_pts=None, last_season_mins=None,
               chance_next=chance, left=has_left(status, news))
    p.next_fix = fixtures(diffs or [3] * 8)
    p.proj, p.start_pct = proj, start_pct
    recent = [tuple(r) + (0,) * (3 - len(r)) for r in recent]
    assert len(recent) == len(WINDOW), name
    mins = season_extra[0] + sum(r[0] for r in recent)
    starts = season_extra[1] + sum(r[1] for r in recent)
    p._raw = dict(id=pid, minutes=mins, starts=starts, total_points=pts,
                  form=form, yellow_cards=yel)
    if xg:                                   # (xG, xA, goals, assists)
        p._raw.update(expected_goals=xg[0], expected_assists=xg[1],
                      goals_scored=xg[2], assists=xg[3])
    apps = [r for r in recent if r[0] > 0]
    per = (rpts if rpts is not None else pts * 0.5) / max(1, len(apps))
    p._recent = [(m, st, (per if m else 0), red) for m, st, red in recent]
    return p


def snapshot(players, log=None):
    recent = {}
    for k, g in enumerate(WINDOW):
        recent[str(g)] = {str(p.draft_id): [r[0], r[1], r[2], r[3], 0, 0, 0]
                          for p in players for r in [p._recent[k]] if r[0] > 0}
    return {"game": {"current_event": GW},
            "draft": {"elements": [p._raw for p in players],
                      "events": {"data": EVENTS}},
            "recent": recent, "status_log": log or {}}


ALL8 = [S] * 8
FULL = (630, 7)                                  # seven starts before GW8

squad = [
    make("Trafford", "GKP", "LEE", pts=75, recent=ALL8, season_extra=FULL),
    make("Roefs", "GKP", "SUN", pts=50, recent=ALL8, season_extra=FULL),
    make("De Cuyper", "DEF", "BHA", pts=95, recent=ALL8, season_extra=FULL),
    make("Jacquet", "DEF", "LIV", pts=62, recent=ALL8, season_extra=FULL),
    make("Ajayi", "DEF", "HUL", pts=60, recent=ALL8, season_extra=FULL),
    make("Kayode", "DEF", "BRE", pts=50, recent=[S, S, S, s(10), S, S, S, S],
         season_extra=FULL),
    # Sent off in GW12, banned GW13-15, fit now with FPL's note cleared.
    make("Tarkowski", "DEF", "EVE", pts=58, recent=[S, S, S, S, R, B, B, B],
         season_extra=FULL),
    make("O.Dango", "MID", "BRE", pts=80, recent=ALL8, season_extra=FULL),
    # The real GW9-16 run: off at 45' in GW11, two bench cameos easing back,
    # a start, a missed week, then 11' while FPL had him at 75%. 63 points
    # in 883 minutes: elite when he plays.
    make("Cunha", "MID", "MUN", pts=63, recent=[X(65), S, X(45), s(27), s(29), X(68), B, s(11)],
         season_extra=(548, 6), xg=(4.0, 2.0, 6, 3), proj=160.0, start_pct=0.85),
    make("Ndiaye", "MID", "MCI", pts=52, recent=ALL8, season_extra=FULL),
    # The real GW15 pattern: hurt in GW7, before the window opened, so the
    # early exit is never seen. Five weeks with no minutes, back via the
    # bench in GW13, starting since. Six starts in GW1-7 before that.
    make("Semenyo", "MID", "MCI", pts=42, recent=[B, B, B, B, B, s(28), X(65), X(45)],
         season_extra=(553, 6), xg=(5.0, 2.5, 3, 2)),
    # Villa: rotation player who came on after 7' when Goretzka went off.
    make("Gomes", "MID", "AVL", pts=40, recent=[s(24), s(12), B, S, S, X(59), s(83), B],
         season_extra=(330, 4)),
    make("Delap", "FWD", "NFO", pts=55, recent=[S, S, S, B, S, S, S, S],
         season_extra=FULL, yel=5),
    # Lost his place: one start in the window, poor output when he plays.
    make("Wissa", "FWD", "NEW", pts=25, recent=[S, s(20), B, s(15), B, s(25), B, s(10)],
         season_extra=FULL, form=1.0, rpts=3),
    make("McBurnie", "FWD", "HUL", pts=70, recent=ALL8, season_extra=FULL,
         status="i", news="Thigh injury - Unknown return date", chance=0),
]

villa = [
    make("Kamara", "MID", "AVL", pts=46, recent=ALL8, season_extra=FULL),
    # Signed mid-season, first game GW9; injured in GW14 and now out.
    make("Goretzka", "MID", "AVL", pts=24, recent=[B, S, S, S, B, S, X(7), B],
         status="i", news=f"Hamstring injury - Expected back {note(40)}",
         chance=0),
    make("Mbaye", "MID", "AVL", pts=10, recent=[B, s(5), B, B, B, B, B, s(10)]),
    make("Barkley", "MID", "AVL", pts=12, recent=[B, B, s(10), B, B, B, B, B],
         season_extra=(200, 2)),
]

free = [
    make("Watkins", "FWD", "AVL", pts=0, recent=[B] * 8, status="u",
         news="Has joined Al Hilal permanently", chance=0, proj=150.0,
         start_pct=0.9),
    make("Thomas-Asante", "FWD", "COV", pts=48, recent=[S, X(70), S, s(25), S, S, S, S],
         season_extra=(360, 4), form=4.8),
    make("Nketiah", "FWD", "CRY", pts=14, recent=[B, s(20), S, s(15), B, s(30), B, s(20)]),
    make("O'Nien", "DEF", "SUN", pts=58, recent=ALL8, season_extra=FULL),
    make("Anthony", "MID", "BRE", pts=56, recent=[S, S, S, s(30), S, S, S, S],
         season_extra=FULL),
    make("Okafor", "MID", "LEE", pts=62, recent=[S, S, S, S, S, X(45), B, S],
         season_extra=(540, 6), xg=(3.0, 2.0, 5, 3)),
    make("Bobb", "MID", "FUL", pts=68, recent=ALL8, season_extra=FULL),
]

# Everyone else in the league, owned by other managers, so "core" means
# top of the league and not top of this little list.
others = []
for pos, n, top in (("GKP", 18, 80), ("DEF", 60, 110), ("MID", 60, 120), ("FWD", 28, 110)):
    for k in range(n):
        others.append(make(f"{pos}{k}", pos, f"T{k % 20}",
                           pts=int(top * (1 - k / n) ** 1.6),
                           recent=ALL8, season_extra=FULL))

# A keeper for every club above who plays every week, so each club is seen
# to have played (a blank week for his club isn't a week he was left out).
clubs = sorted({p.team_short for p in squad + villa + free})
others += [make(f"{c}-gk", "GKP", c, pts=20, recent=ALL8, season_extra=FULL)
           for c in clubs]

# Deputy: started three while the regular was injured; regular is back.
deputy_case = [
    make("Regular", "DEF", "WOL", pts=70, recent=[S, S, X(30), B, B, B, S, S],
         season_extra=FULL),
    make("Deputy", "DEF", "WOL", pts=30, recent=[B, B, s(60), S, S, S, B, B],
         season_extra=(90, 1)),
]

others += [make("WOL-gk", "GKP", "WOL", pts=20, recent=ALL8, season_extra=FULL)]
players = squad + villa + free + others + deputy_case
_cunha = next(p for p in players if p.name == "Cunha")
SNAP = snapshot(players, log={str(GW): {str(_cunha.draft_id): ["d", 75]}})
enrich(players, SNAP)
mine = {p.draft_id for p in squad}
owned = {p.draft_id for p in players if p not in free}
by = {p.name: p for p in players}
tg = waiver_targets(players, owned, mine)
tmap = {t["p"].name: t for t in tg}

fails = 0


def check(cond, msg):
    global fails
    print(("  ok    " if cond else "  FAIL  ") + msg)
    fails += 0 if cond else 1


def show(n):
    p = by[n]
    kinds = " ".join(m.kind[:3] for m in p.matches)
    return f"{n}: role {p.role_rate:.2f} [{kinds}] {p.role_note!r}"


print("players who left the league")
check(by["Watkins"].left, "Watkins flagged as LEFT")
check("Watkins" not in tmap, "Watkins never appears as a claim")

print("why he missed games")
tk, se, wi = by["Tarkowski"], by["Semenyo"], by["Wissa"]
print("   ", show("Tarkowski"))
print("   ", show("Semenyo"))
print("   ", show("Wissa"))
check([m.kind for m in tk.matches][-3:] == ["ban"] * 3, "Tarkowski's three blanks read as a ban")
check(tk.role_rate > 0.9, f"Tarkowski still a nailed starter ({tk.role_rate:.2f})")
check("red card GW12" in tk.role_note, "and the board says why")
check(se.role_rate > 0.75, f"Semenyo's five blank weeks don't cost him his role ({se.role_rate:.2f})")
check("injured" in se.role_note and "benched" not in se.role_note,
      "read as injury, not benching, though it started before the window")
check(se.xg_adj > 0.3, f"his xG/xA lifts his projection (+{se.xg_adj:.2f}/90)")
check(wi.role_rate < 0.35, f"Wissa's benching does count ({wi.role_rate:.2f})")
check("benched" in wi.role_note and "poor form" in wi.role_note,
      "Wissa: benched after poor form")
dp = by["Deputy"]
print("   ", show("Deputy"))
check(dp.role_rate < 0.4, f"deputy's starts while the regular was out count for little ({dp.role_rate:.2f})")

print("injury flags remembered between runs")
import role as role_mod
fl = make("Flagged", "MID", "BHA", pts=50, recent=[S, S, S, S, S, S, B, B],
          season_extra=FULL)
fl.play_next, fl.p90 = 1.0, 4.0
rec = snapshot([fl])["recent"]
played = {g: {"BHA"} for g in WINDOW}
no_log = role_mod.history(fl, rec, played, {}, None)
with_log = role_mod.history(fl, rec, played,
                            {"14": {str(fl.draft_id): ["i", 0]},
                             "15": {str(fl.draft_id): ["d", 25]}}, None)
check([m.kind for m in no_log][-2:] == ["unknown"] * 2,
      "without the log: two blanks for a regular are 'unclear', half-weight")
check([m.kind for m in with_log][-2:] == ["injury"] * 2,
      "with the log: read as injury, out of the sample")

print("core players are never waiver fodder")
check(tk.core, f"Tarkowski is core (top {season.CORE_N['DEF']} DEF when fit)")
o, a = tmap["O'Nien"], tmap["Anthony"]
check(o["drop"] is not tk, f"O'Nien does not drop Tarkowski (drops {o['drop'].name if o['drop'] else '-'}: {o['drop_why']})")
check(all(t["drop"] is not se for t in tg if t["p"].pos == "MID"),
      "no midfield claim drops Semenyo")
check(a["drop"] is not se, f"Anthony does not drop Semenyo (drops {a['drop'].name if a['drop'] else '-'}: {a['drop_why']})")
order = [p.name for p in drop_candidates(players, mine, owned)]
check(order.index("Tarkowski") > order.index("Kayode"), "Kayode goes before Tarkowski")
mids = [n for n in order if by[n].pos == "MID"]
check(mids[0] != "Semenyo", f"Semenyo is not the first MID to drop ({mids})")

print("elite players kept")
cu = by["Cunha"]
print("   ", show("Cunha"), f"quality {cu.quality90:.2f}/90")
check(cu.core, "Cunha is core (quality when he plays, not his last six weeks)")
check(cu.role_rate > 0.5, f"cameos while easing back don't read as benched ({cu.role_rate:.2f})")
for n in ("Okafor", "Bobb"):
    check(tmap[n]["drop"] is not cu,
          f"{n} does not drop Cunha (drops {tmap[n]['drop'].name if tmap[n]['drop'] else '-'})")

print("next man up")
go = by["Gomes"]
print(f"    Gomes role {go.role_rate:.2f} -> weeks {[round(r, 2) for r in go.role_weeks]} {go.opp_note!r}")
print(f"    Barkley role {by['Barkley'].role_rate:.2f} -> {[round(r, 2) for r in by['Barkley'].role_weeks]}")
check(go.role_weeks[0] > go.role_rate + 0.2, "Gomes gets Goretzka's starts")
check("Goretzka" in go.opp_note, "and the board says why")
check(by["Barkley"].role_weeks[0] - by["Barkley"].role_rate <
      go.role_weeks[0] - go.role_rate, "more of them than Barkley does")
gr = by["Goretzka"]
check(gr.role_rate > 0.6, f"Goretzka measured from his debut, not GW1 ({gr.role_rate:.2f})")

print("the Thomas-Asante claim still holds")
t = tmap["Thomas-Asante"]
check(t["drop"] is wi, f"drops Wissa ({t['drop_why']})")

print("trade ideas")
import random
import trades as trades_mod
rng = random.Random(3)
pool = {pos: [p for p in others + villa if p.pos == pos and not p.name.endswith("-gk")]
        for pos in ("GKP", "DEF", "MID", "FWD")}
for v in pool.values():
    rng.shuffle(v)
owners = {p.draft_id: 1 for p in squad}
for e in range(2, 11):
    for pos, n in (("GKP", 2), ("DEF", 5), ("MID", 5), ("FWD", 3)):
        for _ in range(n):
            if pool[pos]:
                owners[pool[pos].pop().draft_id] = e
tr = trades_mod.suggest(players, owners, {1})
pid = {p.draft_id: p for p in players}
check(len(tr["needs"]) == 4 and len(tr["trades"]) > 0, f"{len(tr['trades'])} trade ideas, needs for 4 positions")
check(all(sorted(pid[i].pos for i in x["give"]) == sorted(pid[i].pos for i in x["get"])
          for x in tr["trades"]), "every trade keeps both squads 2/5/5/3")
check(all(x["you"] >= trades_mod.MIN_GAIN for x in tr["trades"]), "every trade helps you")
bad = [x for x in tr["trades"] for i in x["give"] if pid[i].core and not any(
       pid[j].pos == pid[i].pos and trades_mod._cv(pid[j]) >= trades_mod._cv(pid[i]) for j in x["get"])]
check(not bad, "no core player traded for someone worse")
check(any("FWD" in x["fixes"] for x in tr["trades"]) or tr["needs"][3]["rank"] <= 3,
      "a weak forward line gets a trade that fixes FWD")
for x in tr["trades"][:4]:
    print(f"    {x['team']:<10} give {' + '.join(x['give_n']):<22} get {' + '.join(x['get_n']):<16} "
          f"you {x['you']:+.2f} them {x['them']:+.2f} {x['fair']} fixes {x['fixes']}")

print("tonight's real board (GW16, 23 Dec): McBurnie, 73 pts, out 3-4 weeks")
from types import SimpleNamespace as NS
from season import can_replace, estimate_return, return_gw


def real(n, pos, tp, mn, pf, pl, core=False, miss=0, rr=1.0):
    """A row as published: pf = per week when fit now, pl = long run."""
    _next_id[0] += 1
    q = Player(draft_id=_next_id[0], code=0, name=n, full_name=n, pos=pos, team=n,
               team_short="X", price=5, draft_rank=1, ep_next=0, status="i" if miss else "a",
               chance=1, news="", pens=None, corners=None, freekicks=None,
               last_season_pts=None, last_season_mins=None)
    q.season_points, q.season_minutes, q.role_rate, q.core = tp, mn, rr, core
    q.proj_fit, q.proj_week = pf, 0.0 if miss else pf
    q.asset, q.asset_now, q.core_value, q.proj_long = pl, pf, max(pf, pl), pl
    q.weeks = [0.0 if k < miss else pf for k in range(6)]
    q.misses, q.back_gw = miss, (17 + miss if miss else None)
    q.out_for_season = q.never_drop = False
    q.recent_n, q.recent_starts, q.role_note = 6, 5, ""
    return q


rs = [real(*r) for r in [
    ("Trafford", "GKP", 83, 1440, 5.19, 4.8, True), ("Roefs", "GKP", 58, 1440, 3.62, 3.48),
    ("De Cuyper", "DEF", 105, 1314, 7.32, 6.14, True), ("Jacquet", "DEF", 70, 1402, 4.74, 4.16, True),
    ("Ajayi", "DEF", 73, 1391, 4.76, 3.66), ("Tarkowski", "DEF", 58, 1119, 4.37, 4.21, True),
    ("Kayode", "DEF", 59, 1281, 4.11, 3.3), ("O.Dango", "MID", 68, 893, 5.68, 4.33, True),
    ("Ndoye", "MID", 52, 880, 4.4, 3.33), ("Ndiaye", "MID", 56, 1156, 3.96, 3.24),
    ("Semenyo", "MID", 43, 703, 3.62, 3.57, True), ("Cunha", "MID", 63, 883, 3.31, 3.47, True, 0, 0.42),
    ("Thomas-Asante", "FWD", 47, 871, 3.73, 2.6), ("Delap", "FWD", 55, 1060, 4.3, 3.43),
    ("McBurnie", "FWD", 73, 1204, 4.79, 3.86, False, 4)]]
rf = [real(*r) for r in [
    ("Welbeck", "FWD", 17, 400, 2.28, 1.82, False, 0, 0.47), ("Osula", "FWD", 29, 665, 2.29, 1.92, False, 0, 0.58),
    ("Gonzalo", "FWD", 29, 993, 1.86, 2.03, False, 0, 0.33), ("Zirkzee", "FWD", 18, 346, 2.2, 1.29, False, 0, 0.42),
    ("Okafor", "MID", 49, 735, 4.72, 3.24, False, 0, 0.88), ("Upgrade", "FWD", 80, 1300, 5.4, 5.2)]]
rf[0].weeks = [3.4] * 6                       # Welbeck while Emegha is out
rmine = {q.draft_id for q in rs}
rt = {x["p"].name: x for x in waiver_targets(rs + rf, set(rmine), rmine)}
for n in ("Welbeck", "Osula", "Gonzalo", "Zirkzee"):
    check(rt[n]["drop"] is None and not rt[n]["rec"], f"{n}: hold ({rt[n]['drop_why']})")
check(rt["Upgrade"]["rec"] and rt["Upgrade"]["drop"].name == "Thomas-Asante",
      "a forward who really is better replaces Thomas-Asante, not McBurnie")
print(f"    Okafor: {'drop ' + rt['Okafor']['drop'].name if rt['Okafor']['drop'] else 'hold'} {rt['Okafor']['drop_why']}")
order = [q.name for q in season.drop_order(rs) if q.pos == "FWD"]
check(order == ["Thomas-Asante", "Delap", "McBurnie"], f"forwards to let go, in order: {order}")

print("no-date injuries get a typical recovery time")
mc = by["McBurnie"]
mc.news_added = TODAY.isoformat()
_, miss = return_gw(mc, SNAP)
check(3 <= miss <= 6 and mc.back_est, f"thigh, no date: misses about {miss}, not the season")
back, miss = return_gw(mc, SNAP, overrides={"return": {"McBurnie": d(21).isoformat()}})
check(miss == 3 and not mc.back_est, f"overrides.json date is used (misses {miss})")
mc.news = "ACL injury - Unknown return date"
back, miss = return_gw(mc, SNAP)
check(back is None and miss == 38 - GW, "ACL: out for the season, droppable")
mc.news = "Thigh injury - Unknown return date"

print("the rule holds for everyone, not just the names above")
rng2 = random.Random(11)
pool_all = [p for p in players if not p.left]
broken = checked = 0
flips = []
for trial in range(60):
    sq = []
    for pos, n in (("GKP", 2), ("DEF", 5), ("MID", 5), ("FWD", 3)):
        sq += rng2.sample([p for p in pool_all if p.pos == pos], n)
    ids = {p.draft_id for p in sq}
    # Hurt one of them for four weeks: nobody new may be offered his spot.
    v = rng2.choice(sq)
    before = {q.draft_id for q in pool_all if q.pos == v.pos and q.draft_id not in ids
              and can_replace(q, v)[0]}
    saved = v.weeks, v.misses, v.back_gw, v.play_next
    v.weeks, v.misses, v.back_gw, v.play_next = [0.0] * 4 + v.weeks[4:], 4, GW + 5, 0.0
    after = {q.draft_id for q in pool_all if q.pos == v.pos and q.draft_id not in ids
             and can_replace(q, v)[0]}
    flips += [v.name] if before != after else []
    for x in waiver_targets(pool_all, ids, ids):
        if x["drop"] is not None and not x["drop"].out_for_season:
            checked += 1
            healthy = sum(1 for q in sq if q.pos == x["drop"].pos and q.weeks[0] > 0)
            if healthy >= season.FORMATION[x["drop"].pos][0]:
                new = 0.5 * (x["p"].asset + x["p"].asset_now)
                broken += new < x["drop"].asset * season.KEEP_MARGIN - 1e-9
    v.weeks, v.misses, v.back_gw, v.play_next = saved
check(not flips, "an injury never makes anyone droppable who wasn't before")
check(checked > 500 and not broken, f"{checked} suggested drops in 60 random squads, none for a worse player")
check(all(sum(pid[i].asset for i in x["get"]) >= sum(pid[i].asset for i in x["give"]) - 1e-9
          for x in tr["trades"]), "no trade gives up more value than it brings back")

print("claim order")
print("   ", "\n     ".join(
    f"{x['p'].name:<14} {x['gain']:+.2f}/wk  drop {x['drop'].name if x['drop'] else '-':<10} {x['drop_why']}"
    for x in tg[:6]))

print()
print("all good" if not fails else f"{fails} failed")
if __name__ == "__main__":
    raise SystemExit(1 if fails else 0)
