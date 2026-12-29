"""Keep suggestions fresh as you review: up to CAP picks based on what you like and what you've passed on.

Every review counts (a rating, 👍/👎, watched, watching, watchlist, not interested, a comment). A couple of minutes after you
stop, it refreshes: waiting suggestions that no longer fit your taste are dropped, and new picks fill the list back
up to CAP. If nothing fit badly, it still swaps a few of the oldest untouched ones so the list keeps moving.
Below CAP it keeps topping up, batch after batch, until full; once full it also rotates every few days. Dropped titles aren't suggested again.

State in ~/.watchlist/suggest_state.json: when it last ran, what each title looked like then, and what was dropped.
"""
import datetime
import json
import threading

from . import lookup, sheet

CAP = 100                    # most suggestions waiting at once
BATCH = 15                   # most new picks per run while filling up
ROTATE = 5                   # picks swapped per run once full
MANUAL = 10                  # picks per press of the page's refresh button
ROTATE_HOURS = 72            # with no activity: rotate this often once full (below CAP it always tops up)
QUIET = 120                  # seconds to wait after your last review, so a burst of reviews is one refresh
CHECK_EVERY = 3 * 3600       # how often the app checks whether a run is due (seconds)


def _state_file(cfg): return cfg.path("suggest_state.json")


def _load(cfg):
    try: return json.load(open(_state_file(cfg)))
    except Exception: return {}


def _marks(items):
    """What you've told it about each title, so a refresh can tell when something changed."""
    return {i["title"]: f'{i["rating"]}|{i["liked"]}|{i["watched"]}|{i["watching"]}|{i["onWatchlist"]}|{i["notInterested"]}'
            + (f'|{len(i["comments"])}:{i["comments"][-1]["text"][:40]}' if i["comments"] else "") for i in items}


def _changes(items, st):
    before = st.get("marks")
    if before is None: return 1                                # first run with this version: treat as changed
    now = _marks(items)
    return sum(1 for t, m in now.items() if before.get(t, "None|None|False|False|False|False") != m)


def _pool(items):
    """What the Suggestions tile shows: titles you haven't started, put on your watchlist or passed on."""
    return [i for i in items if not i["watched"] and not i["watching"] and not i["onWatchlist"] and not i["notInterested"]]


def _untouched(items):
    """Auto-suggestions you haven't interacted with, oldest first (rows are appended, so sheet order is age)."""
    return [i for i in _pool(items) if i["section"] == sheet.SUGGESTED and i["rating"] is None and not i["liked"]
            and not i["comments"]]


def how_many(cfg):
    """Number of new picks to ask for now (0 = not due)."""
    if not cfg.claude: return 0
    items, _ = sheet.read_items(cfg)
    st = _load(cfg)
    pool = len(_pool(items))
    hours = (datetime.datetime.now() - datetime.datetime.fromisoformat(st["last"])).total_seconds() / 3600 if st.get("last") else 1e9
    if _changes(items, st): return min(BATCH, CAP - pool) if pool < CAP else ROTATE
    if pool < CAP: return min(BATCH, CAP - pool)
    if pool >= CAP and hours >= ROTATE_HOURS and _untouched(items): return ROTATE
    return 0


def due(cfg): return how_many(cfg) > 0


def run(cfg, n=None, log=print):
    n = n or how_many(cfg) or ROTATE
    taste = sheet.taste(cfg)
    if not taste["loved"] and not taste["wanted"]: return []
    st = _load(cfg)
    dropped = st.get("dropped", [])
    items, _ = sheet.read_items(cfg)
    waiting = _untouched(items)
    names = {i["title"] for i in waiting}
    show = lambda i: f'{i["title"]} ({i["type"]}{", " + ", ".join(i["genres"]) if i["genres"] else ""})'
    recs, misfits = lookup.suggest(cfg, taste, taste["existing"] + dropped, [show(i) for i in waiting], n)
    misfits = [t for t in dict.fromkeys(misfits) if t in names][:15]          # only untouched suggestions, never yours
    for t in misfits: sheet.remove(cfg, t)
    added = sheet.add_suggestions(cfg, recs)
    # back down to the cap by dropping the oldest suggestions you haven't touched (never the ones just added)
    items, _ = sheet.read_items(cfg)
    over = len(_pool(items)) - CAP
    aged = [i["title"] for i in _untouched(items) if i["title"] not in added][:max(over, 0)]
    for t in aged: sheet.remove(cfg, t)
    items, _ = sheet.read_items(cfg)
    json.dump({"last": datetime.datetime.now().isoformat(timespec="minutes"), "marks": _marks(items), "added": added,
               "dropped": (dropped + misfits + aged)[-500:]}, open(_state_file(cfg), "w"))
    log(f"New suggestions: {', '.join(added) or 'none (all were already on your list)'}"
        + (f" | dropped as no longer your taste: {', '.join(misfits)}" if misfits else "")
        + (f" | rotated out: {', '.join(aged)}" if aged else "") + f" | {len(_pool(items))}/{CAP} waiting")
    return added or misfits


class Scheduler:
    """Refresh suggestions a short quiet spell after you review something, and on a timer in between."""
    def __init__(self, cfg, on_added, delay=QUIET):
        self.cfg, self.on_added, self.delay = cfg, on_added, delay
        self._timer, self._lock, self._running, self._again = None, threading.Lock(), False, False
        self._tick()

    def _tick(self):
        t = threading.Timer(CHECK_EVERY, self._tick); t.daemon = True; t.start()
        if not self._timer: threading.Thread(target=self._go, daemon=True).start()

    def poke(self):
        with self._lock:
            if self._running: self._again = True; return          # reviewed during a refresh: go again after it
            if self._timer: self._timer.cancel()
            self._timer = threading.Timer(self.delay, self._go); self._timer.daemon = True; self._timer.start()

    @property
    def running(self): return self._running

    def run_now(self, n=MANUAL):
        """The page's refresh button: fresh picks right away, even if the list is full. False if one is already running."""
        with self._lock:
            if self._running: return False
            if self._timer: self._timer.cancel(); self._timer = None
            self._running, self._again = True, False
        threading.Thread(target=self._go, kwargs={"n": n, "claimed": True}, daemon=True).start()
        return True

    def _go(self, n=None, claimed=False):
        with self._lock:
            self._timer = None
            if self._running and not claimed: return
            self._running, self._again = True, False
        try:
            log = lambda m: print(f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S} {m}", flush=True)
            if (n or due(self.cfg)) and run(self.cfg, n=n, log=log):
                self.on_added()
                items, _ = sheet.read_items(self.cfg)
                if len(_pool(items)) < CAP: self._again = True      # still short: next batch straight after
        except Exception as e: print(f"suggestions failed: {e}", flush=True)
        finally:
            with self._lock: self._running = False
            if self._again: self.poke()
