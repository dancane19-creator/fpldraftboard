"""
Data layer for the FPL Draft board.

Pulls from two public, no-auth-required endpoints:

  1. https://draft.premierleague.com/api/bootstrap-static
     The Draft game's player list. Gives us `draft_rank` (FPL's own preseason
     draft ranking), set-piece order fields, injury status, and positions.

  2. https://fantasy.premierleague.com/api/bootstrap-static/
     The Classic game's player list. Gives us `now_cost`. Price is Classic-only
     and irrelevant to Draft scoring, but it is extremely useful as a *signal*:
     it is FPL's own paid valuation of how many points they expect a player to
     score. We join it in on the `code` field, which is stable across both games.

Neither endpoint needs a league ID or a login.

Optionally (--deep) we also hit:
  3. https://fantasy.premierleague.com/api/element-summary/{id}/
     which returns `history_past` = that player's totals for every prior season.
     This is the only way to get last-season output during preseason, because
     the bootstrap counting stats are all reset to 0 before Gameweek 1.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Any

DRAFT_BOOTSTRAP = "https://draft.premierleague.com/api/bootstrap-static"
DRAFT_GAME = "https://draft.premierleague.com/api/game"
CLASSIC_BOOTSTRAP = "https://fantasy.premierleague.com/api/bootstrap-static/"
CLASSIC_SUMMARY = "https://fantasy.premierleague.com/api/element-summary/{}/"
FIXTURES = "https://fantasy.premierleague.com/api/fixtures/?future=1"
DRAFT_LIVE = "https://draft.premierleague.com/api/event/{}/live"

# How many finished gameweeks of per-match data to keep. The role window is
# the last six; the two before it are there so a red card just before the
# window still explains the games he then missed.
RECENT_GWS = 8

# Layout of one player's row in snap["recent"]. Bump RECENT_V when it
# changes so an old cached snapshot is refetched rather than misread.
RECENT_FIELDS = ("minutes", "starts", "total_points", "red_cards",
                 "yellow_cards", "expected_goals", "expected_assists")
RECENT_V = 2

# FPL's availability flags as they stood before each gameweek, carried from
# one run to the next. FPL only ever shows the current note, so this is the
# one way to know afterwards that a player missed GW14 because he was
# injured rather than because he was dropped.
STATUS_LOG = "status_log.json"

# The FPL servers reject requests with a default urllib user agent.
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept": "application/json",
}

CACHE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cache")


def _get_json(url: str, timeout: int = 30, retries: int = 3) -> Any:
    last_err = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as exc:  # noqa: BLE001 - we want to retry on anything
            last_err = exc
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"Failed to fetch {url}: {last_err!r}")


def _cache_path(name: str) -> str:
    os.makedirs(CACHE_DIR, exist_ok=True)
    return os.path.join(CACHE_DIR, name)


def fetch_all(deep: bool = False, use_cache: bool = True,
              max_age_hours: float = 6.0) -> dict:
    """Fetch (or load from cache) everything the board needs.

    Returns a dict with keys: draft, classic, past (maybe empty), game.
    """
    snap_file = _cache_path("snapshot.json")

    if use_cache and os.path.exists(snap_file):
        age_h = (time.time() - os.path.getmtime(snap_file)) / 3600.0
        if age_h < max_age_hours:
            with open(snap_file, "r", encoding="utf-8") as fh:
                snap = json.load(fh)
            # Only reuse the cache if it already has the depth we asked for,
            # and, in season, the recent per-gameweek data the waiver model
            # reads role changes from.
            in_season = bool((snap.get("game") or {}).get("current_event"))
            if ((not deep or snap.get("past")) and snap.get("fixtures")
                    and (not in_season or snap.get("recent_v") == RECENT_V)):
                snap["_cache_age_hours"] = round(age_h, 2)
                return snap

    draft = _get_json(DRAFT_BOOTSTRAP)
    classic = _get_json(CLASSIC_BOOTSTRAP)
    game = _get_json(DRAFT_GAME)
    # Upcoming fixtures carry FPL's own difficulty rating per side, which is
    # what the next-five strip on the dashboard is built from.
    try:
        fixtures = _get_json(FIXTURES)
    except Exception:
        fixtures = []

    past: dict[str, Any] = {}
    if deep:
        past = _fetch_history(classic)

    recent = fetch_recent(int(game.get("current_event") or 0))
    status_log = update_status_log(load_status_log(), draft, game)

    snap = {
        "fetched_at": time.time(),
        "draft": draft,
        "classic": classic,
        "game": game,
        "past": past,
        "fixtures": fixtures,
        "recent": recent,
        "recent_v": RECENT_V,
        "status_log": status_log,
    }
    with open(snap_file, "w", encoding="utf-8") as fh:
        json.dump(snap, fh)
    snap["_cache_age_hours"] = 0.0
    return snap


def fetch_recent(gw: int, n: int = RECENT_GWS) -> dict:
    """Minutes, starts and points per player for the last `n` finished GWs.

    Returns {"<gw>": {"<draft id>": [minutes, starts, points, reds, yellows,
    xG, xA]}} (see RECENT_FIELDS); players who didn't play are left out to
    keep the snapshot small. Season totals
    can't tell a striker who started the first eight and has been benched for
    five from one who has started every week lately; this can. Best effort:
    any gameweek that fails to load is simply missing.
    """
    out: dict[str, Any] = {}
    if gw <= 0:
        return out
    gws = list(range(max(1, gw - n + 1), gw + 1))

    def one(g: int):
        try:
            data = _get_json(DRAFT_LIVE.format(g), timeout=25, retries=2)
        except Exception:
            return g, None
        els = data.get("elements") or {}
        if isinstance(els, list):          # tolerate the classic shape too
            els = {str(e.get("id")): e for e in els if isinstance(e, dict)}
        row = {}
        for pid, e in els.items():
            st = (e or {}).get("stats") or {}
            if not st.get("minutes") and not st.get("total_points"):
                continue                   # didn't play: absence is the default
            row[str(pid)] = [round(float(st.get(k) or 0), 2) for k in RECENT_FIELDS]
        return g, row

    with ThreadPoolExecutor(max_workers=4) as pool:
        for g, row in pool.map(one, gws):
            if row:
                out[str(g)] = row
    return out


def _pages_url(name: str) -> str | None:
    """The file's URL on this repo's GitHub Pages site, when running in
    GitHub Actions (or anywhere GITHUB_REPOSITORY is set)."""
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    if "/" not in repo:
        return None
    owner, name_ = repo.split("/", 1)
    return f"https://{owner.lower()}.github.io/{name_}/{name}"


def load_status_log() -> dict:
    """Merge the status log kept in the local cache with the one the last
    published board carries. Either may be missing; the result may be {}."""
    log: dict[str, Any] = {}
    sources = []
    url = _pages_url(STATUS_LOG)
    if url:
        try:
            sources.append(_get_json(url, timeout=15, retries=1))
        except Exception:
            pass
    try:
        with open(_cache_path(STATUS_LOG), "r", encoding="utf-8") as fh:
            sources.append(json.load(fh))
    except Exception:
        pass
    for src in sources:
        if isinstance(src, dict):
            for gw, row in src.items():
                if str(gw).isdigit() and isinstance(row, dict):
                    log.setdefault(str(gw), {}).update(row)
    return log


def update_status_log(log: dict, draft: dict, game: dict, keep: int = 12) -> dict:
    """Record who is flagged going into the next gameweek.

    Each run overwrites the entry for the upcoming gameweek, so once its
    deadline passes the entry holds the last word before kick-off. Only
    flagged players are stored: {"<gw>": {"<id>": [status, chance]}}.
    """
    cur = int(game.get("current_event") or 0)
    nxt = int(game.get("next_event") or 0) or \
        (cur + 1 if game.get("current_event_finished", True) else cur)
    if nxt <= 0:
        return log
    flagged = {}
    for e in draft.get("elements", []):
        st = (e.get("status") or "a").lower()
        ch = e.get("chance_of_playing_next_round")
        if st != "a" or (ch is not None and ch < 100):
            flagged[str(e["id"])] = [st, ch]
    log = dict(log)
    log[str(nxt)] = flagged
    for gw in sorted((g for g in log if g.isdigit()), key=int)[:-keep]:
        del log[gw]
    try:
        with open(_cache_path(STATUS_LOG), "w", encoding="utf-8") as fh:
            json.dump(log, fh)
    except Exception:
        pass
    return log


def _fetch_history(classic: dict) -> dict:
    """Pull last-season totals for every player. ~700 requests, threaded."""
    ids = [e["id"] for e in classic.get("elements", [])]
    out: dict[str, Any] = {}

    def one(pid: int):
        try:
            data = _get_json(CLASSIC_SUMMARY.format(pid), timeout=20, retries=2)
            return pid, data.get("history_past", [])
        except Exception:
            return pid, None

    # 8 workers keeps us polite; the whole sweep lands in roughly 1-2 minutes.
    with ThreadPoolExecutor(max_workers=8) as pool:
        for pid, hist in pool.map(one, ids):
            if hist is not None:
                out[str(pid)] = hist
    return out


def load_snapshot(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def save_snapshot(snap: dict, path: str) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(snap, fh)
