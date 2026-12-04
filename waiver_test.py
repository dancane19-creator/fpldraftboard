"""Waiver model regression test, built from the real GW13 board (Dec 2026).

Two things went wrong on the live board and are pinned here:

  1. Watkins (status "u", "Has joined Al Hilal permanently") was the #1
     claim. The zero-minutes fallback gave him his preseason projection and
     never looked at availability.
  2. Thomas-Asante was paired with dropping Delap, a nailed starter serving a
     two-match ban, instead of Wissa, who has lost his place at Newcastle.
     The drop used a four-week window, so the ban halved Delap's value, and
     it only knew season-long start rates, so Wissa looked like a regular.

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


GW = 13
EVENTS = [{"id": GW + 1 + k, "deadline_time": f"{d(2 + 7 * k).isoformat()}T11:00:00Z"}
          for k in range(8)]


def fixtures(diffs):
    return [{"opp": "X", "h": True, "d": dd, "gw": GW + 1 + k, "t": ""}
            for k, dd in enumerate(diffs)]


_next_id = [1000]


def make(name, pos, team, *, mins, starts, pts, recent, status="a",
         news="", chance=None, proj=0.0, ep=0.0, pid=None, diffs=None,
         start_pct=0.0, form=0.0):
    """recent = list of (minutes, starts) for GWs 8..13, oldest first."""
    if pid is None:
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
    p._raw = dict(id=pid, minutes=mins, starts=starts, total_points=pts, form=form)
    p._recent = recent
    return p


def snapshot(players):
    recent = {}
    for k, g in enumerate(range(GW - 5, GW + 1)):
        recent[str(g)] = {str(p.draft_id): [m, s, 0]
                          for p in players for (m, s) in [p._recent[k]]}
    return {"game": {"current_event": GW},
            "draft": {"elements": [p._raw for p in players],
                      "events": {"data": EVENTS}},
            "recent": recent}


NAILED = [(90, 1)] * 6
BENCHED = [(90, 1), (0, 0), (20, 0), (15, 0), (0, 0), (25, 0)]   # 1 of last 6

squad = [
    make("Trafford", "GKP", "MCI", mins=1170, starts=13, pts=64, recent=NAILED),
    make("Roefs", "GKP", "SUN", mins=1170, starts=13, pts=47, recent=NAILED),
    make("De Cuyper", "DEF", "BHA", mins=1170, starts=13, pts=90, recent=NAILED),
    make("Jacquet", "DEF", "REN", mins=1170, starts=13, pts=60, recent=NAILED),
    make("Ajayi", "DEF", "HUL", mins=1170, starts=13, pts=57, recent=NAILED),
    make("Kayode", "DEF", "BRE", mins=1080, starts=12, pts=50, recent=NAILED),
    make("Tarkowski", "DEF", "EVE", mins=1000, starts=11, pts=48, recent=NAILED,
         status="s", news=f"Suspended until {note(10)}", chance=0),
    make("O.Dango", "MID", "BRE", mins=850, starts=9, pts=55, recent=NAILED),
    make("Ayari", "MID", "BHA", mins=1000, starts=11, pts=50, recent=NAILED),
    make("Ndiaye", "MID", "MCI", mins=1080, starts=12, pts=45, recent=NAILED),
    make("Cunha", "MID", "MUN", mins=850, starts=9, pts=42, recent=NAILED),
    make("Semenyo", "MID", "BOU", mins=600, starts=6, pts=28,
         recent=[(90, 1), (90, 1), (0, 0), (20, 0), (90, 1), (30, 0)]),
    make("Wissa", "FWD", "NEW", mins=761, starts=8, pts=24, recent=BENCHED, form=1.0),
    make("McBurnie", "FWD", "SUN", mins=1170, starts=13, pts=62, recent=NAILED,
         status="s", news=f"Suspended until {note(11)}", chance=0),
    make("Delap", "FWD", "NFO", mins=910, starts=11, pts=35,
         recent=[(90, 1), (90, 1), (0, 0), (90, 1), (85, 1), (88, 1)],
         status="s", news=f"Suspended until {note(10)}", chance=0, form=4.5),
]
free = [
    make("Watkins", "FWD", "AVL", mins=0, starts=0, pts=0, recent=[(0, 0)] * 6,
         status="u", news="Has joined Al Hilal permanently", chance=0,
         proj=150.0, ep=0.0, start_pct=0.9),
    make("G.Jesus", "FWD", "ARS", mins=0, starts=0, pts=0, recent=[(0, 0)] * 6,
         status="u", news="Has joined FC Barcelona permanently", chance=0,
         proj=60.0),
    make("Wright", "FWD", "COV", mins=0, starts=0, pts=0, recent=[(0, 0)] * 6,
         status="i", news="Lack of match fitness - Unknown return date",
         chance=0, proj=40.0),
    make("Thomas-Asante", "FWD", "COV", mins=631, starts=6, pts=41,
         recent=[(90, 1), (70, 1), (90, 1), (25, 0), (90, 1), (80, 1)], form=4.8),
    make("Gonzalo", "FWD", "RMA", mins=900, starts=11, pts=30, recent=NAILED),
    make("Nketiah", "FWD", "CRY", mins=300, starts=3, pts=14,
         recent=[(0, 0), (20, 0), (90, 1), (15, 0), (0, 0), (30, 0)]),
    # A regular back from injury: three blank weeks then fit. Must not be
    # mistaken for a benched player.
    make("Returner", "MID", "AVL", mins=800, starts=9, pts=55,
         recent=[(90, 1), (90, 1), (90, 1), (0, 0), (0, 0), (0, 0)]),
]
players = squad + free
SNAP = snapshot(players)
enrich(players, SNAP)
mine = {p.draft_id for p in squad}
owned = set(mine)
by = {p.name: p for p in players}
tg = waiver_targets(players, owned, mine)
tmap = {t["p"].name: t for t in tg}

fails = 0


def check(cond, msg):
    global fails
    print(("  ok    " if cond else "  FAIL  ") + msg)
    fails += 0 if cond else 1


print("players who left the league")
check(by["Watkins"].left and by["G.Jesus"].left, "Watkins and Jesus flagged as LEFT")
check("Watkins" not in tmap and "G.Jesus" not in tmap,
      "neither appears as a claim")
check(by["Watkins"].proj_week == 0 and sum(by["Watkins"].weeks) == 0,
      "Watkins projects zero")
check(by["Wright"].proj_week == 0,
      f"injured zero-minute player gets no fallback next week ({by['Wright'].proj_week:.2f})")

print("recent role")
w, dl, ta = by["Wissa"], by["Delap"], by["Thomas-Asante"]
check(w.role_rate < 0.45,
      f"Wissa's role reflects the bench (season {w.start_rate:.2f} -> {w.role_rate:.2f})")
check(dl.role_rate > 0.8, f"Delap still a starter ({dl.role_rate:.2f})")
r = by["Returner"]
check(r.role_rate > 0.55,
      f"regular back from injury not treated as benched ({r.role_rate:.2f})")

print("the Thomas-Asante claim")
t = tmap["Thomas-Asante"]
check(t["drop"] is w,
      f"drops Wissa, not Delap (got {t['drop'].name if t['drop'] else None}: "
      f"{t['drop_why']})")
check(t["gain"] > 0, f"still a positive claim (+{t['gain']:.2f}/wk)")
fw = [p.name for p in drop_candidates(players, mine, owned) if p.pos == "FWD"]
check(fw[0] == "Wissa", f"Wissa is first FWD to drop {fw}")
check(dl.proj_fit > w.proj_fit,
      f"Delap fit {dl.proj_fit:.2f}/wk > Wissa {w.proj_fit:.2f}/wk")

print("claim order")
top = [x["p"].name for x in tg[:5]]
print("   ", ", ".join(f"{x['p'].name} {x['gain']:+.2f} (drop {x['drop'].name if x['drop'] else '-'})"
                       for x in tg[:5]))
check(top[0] != "Watkins", "Watkins is not #1")

print()
print("all good" if not fails else f"{fails} failed")
if __name__ == "__main__":
    raise SystemExit(1 if fails else 0)
