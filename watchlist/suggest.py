"""Keep suggestions fresh: fill your suggestions up to CAP picks based on your taste, then keep rotating them.

While there are fewer than CAP waiting, it adds a batch every few hours (sooner after you rate something).
Once full, new picks replace the oldest suggestions you haven't touched (no rating, thumbs, watchlist or comment),
more often when your ratings have changed. Dropped titles aren't suggested again.

State in ~/.watchlist/suggest_state.json: when it last ran, how many ratings existed then, and what was dropped.
"""
import datetime
import json
import threading

from . import lookup, sheet

CAP = 100                    # most suggestions waiting at once
BATCH = 15                   # picks per run while filling up
ROTATE = 10                  # picks swapped per run once full
FILL_HOURS = 3               # while filling: run this often, or sooner after a new rating
ROTATE_HOURS = 72            # once full: swap this often, or after MIN_NEW_RATINGS new ratings
MIN_NEW_RATINGS = 2
CHECK_EVERY = 3 * 3600       # how often the app checks whether a run is due (seconds)


def _state_file(cfg): return cfg.path("suggest_state.json")


def _load(cfg):
    try: return json.load(open(_state_file(cfg)))
    except Exception: return {}


def _rated_count(items): return sum(1 for i in items if i["rating"] is not None or i["liked"] or i["notInterested"])


def _pool(items):
    """What the Suggestions tile shows: titles you haven't started, put on your watchlist or passed on."""
    return [i for i in items if not i["watched"] and not i["watching"] and not i["onWatchlist"] and not i["notInterested"]]


def _untouched(items):
    """Auto-suggestions you haven't interacted with, oldest first (rows are appended, so sheet order is age)."""
    return [i["title"] for i in _pool(items) if i["section"] == sheet.SUGGESTED and i["rating"] is None and not i["liked"]
            and not i["comments"]]


def how_many(cfg):
    """Number of new picks to ask for now (0 = not due)."""
    if not cfg.claude: return 0
    items, _ = sheet.read_items(cfg)
    st = _load(cfg)
    pool = len(_pool(items))
    new = _rated_count(items) - st.get("rated", 0)
    hours = (datetime.datetime.now() - datetime.datetime.fromisoformat(st["last"])).total_seconds() / 3600 if st.get("last") else 1e9
    if pool < CAP: return min(BATCH, CAP - pool) if new >= 1 or hours >= FILL_HOURS else 0
    if not _untouched(items): return 0                       # full of titles you're engaging with: leave them be
    return ROTATE if new >= MIN_NEW_RATINGS or hours >= ROTATE_HOURS else 0


def due(cfg): return how_many(cfg) > 0


def run(cfg, n=None, log=print):
    n = n or how_many(cfg) or ROTATE
    liked, disliked, existing = sheet.taste(cfg)
    if not liked: return []
    st = _load(cfg)
    dropped = st.get("dropped", [])
    recs = lookup.suggest(cfg, liked, disliked, existing + dropped, n)
    added = sheet.add_suggestions(cfg, recs)
    # back down to the cap by dropping the oldest suggestions you haven't touched (never the ones just added)
    items, _ = sheet.read_items(cfg)
    over = len(_pool(items)) - CAP
    gone = [t for t in _untouched(items) if t not in added][:max(over, 0)]
    for t in gone: sheet.remove(cfg, t)
    if gone: items, _ = sheet.read_items(cfg)
    json.dump({"last": datetime.datetime.now().isoformat(timespec="minutes"), "rated": _rated_count(items), "added": added,
               "dropped": (dropped + gone)[-500:]}, open(_state_file(cfg), "w"))
    log(f"New suggestions: {', '.join(added) or 'none (all were already on your list)'}"
        + (f" | replaced: {', '.join(gone)}" if gone else "") + f" | {len(_pool(items))}/{CAP} waiting")
    return added


class Scheduler:
    """Top up / rotate suggestions after a quiet spell following rating activity, and on a timer in between."""
    def __init__(self, cfg, on_added, delay=600):
        self.cfg, self.on_added, self.delay, self._timer, self._lock, self._running = cfg, on_added, delay, None, threading.Lock(), False
        self._tick()

    def _tick(self):
        t = threading.Timer(CHECK_EVERY, self._tick); t.daemon = True; t.start()
        if not self._timer: threading.Thread(target=self._go, daemon=True).start()

    def poke(self):
        with self._lock:
            if self._timer: self._timer.cancel()
            self._timer = threading.Timer(self.delay, self._go); self._timer.daemon = True; self._timer.start()

    def _go(self):
        with self._lock: self._timer = None
        if self._running: return
        self._running = True
        try:
            if due(self.cfg) and run(self.cfg, log=lambda m: print(f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S} {m}", flush=True)):
                self.on_added()
        except Exception as e: print(f"suggestions failed: {e}", flush=True)
        finally: self._running = False
