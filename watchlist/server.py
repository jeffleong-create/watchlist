"""Local web app: serves the page and a small JSON API over the spreadsheet. Listens on 127.0.0.1 only."""
import datetime
import json
import os
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import config as config_mod, lookup, people, posters, publish, sheet, suggest, taste

STATIC = os.path.join(os.path.dirname(__file__), "static")
IMAGE_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}


class App:
    def __init__(self, cfg):
        self.cfg = cfg
        self._cache = (None, None)
        self._fetching = set()
        self.publisher = publish.AutoPublisher(cfg)
        self.suggester = suggest.Scheduler(cfg, on_added=self.changed)   # new picks as you review, no cap

    def changed(self):
        self.invalidate()
        self.publisher.poke()                 # republish the public site shortly after edits

    def invalidate(self): self._cache = (None, None)

    def data(self):
        mtime = os.path.getmtime(self.cfg.sheet)
        if self._cache[0] != mtime:
            items, last = sheet.read_items(self.cfg)
            self._cache = (mtime, (items, last))
        items, last = self._cache[1]
        taste.annotate(items)                     # 🎯 match % from your ratings, thumbs, passes and comments
        cache = posters.load_cache(self.cfg)
        todo = [(i["title"], i["type"], i["creators"]) for i in items if i["title"] not in cache and i["title"] not in self._fetching]
        if todo: threading.Thread(target=self._fetch_posters, args=(todo,), daemon=True).start()
        for i in items:
            f = (cache.get(i["title"]) or {}).get("file")
            i["poster"] = f"/posters/{urllib.parse.quote(f)}" if f else None
        c = self.cfg
        return {"items": items, "lastChecked": last, "suggesting": self.suggester.running,
                "fileUpdated": datetime.datetime.fromtimestamp(mtime).strftime("%-d %b %Y, %-I:%M %p"),
                "config": {"title": c["title"], "region": c.region_name, "me": c.me, "partner": c.partner, "both": c.both,
                           "who": c.who_options, "myServices": c["my_services"], "freeServices": c.free,
                           "lookups": bool(c.claude), "tileOrder": c["tile_order"], "cardOrder": c["card_order"]}}

    def _fetch_posters(self, todo):
        for title, kind, directors in todo:
            self._fetching.add(title)
            try: posters.resolve(self.cfg, title, kind, directors=directors)
            except Exception as e: print(f"poster lookup failed for {title}: {e}", flush=True)
            finally: self._fetching.discard(title)

    def add(self, body):
        title = sheet.add(self.cfg, body.get("title"), body.get("type"), body.get("with"), body.get("why"), body.get("status"))
        self.invalidate()
        threading.Thread(target=self._enrich, args=(title, body.get("type")), daemon=True).start()
        return title

    def _enrich(self, title, kind):
        try: posters.resolve(self.cfg, title, kind)
        except Exception as e: print(f"poster lookup failed for {title}: {e}", flush=True)
        info = None
        if self.cfg.claude:
            try: info = lookup.one(self.cfg, title, kind)
            except Exception as e: print(f"lookup failed for {title}: {e}", flush=True)
        try: sheet.apply_lookup(self.cfg, title, info)
        except Exception as e: print(f"couldn't save lookup for {title}: {e}", flush=True)
        if kind == "Movie" and info and info.get("directors"):    # now we know who made it: make sure it's the right film's poster
            try: posters.resolve(self.cfg, title, kind, force=True, directors=info["directors"])
            except Exception as e: print(f"poster lookup failed for {title}: {e}", flush=True)
        self.changed()


def make_handler(app):
    class Handler(BaseHTTPRequestHandler):
        def _send(self, code, body, ctype, extra=()):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            for k, v in extra: self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code, obj):
            self._send(code, json.dumps(obj, default=str, ensure_ascii=False).encode(), "application/json; charset=utf-8",
                       [("Cache-Control", "no-store")])

        def _local_only(self):
            # Block DNS rebinding and cross-site requests: only this page on localhost may use the API.
            port = self.server.server_address[1]
            ok = {f"localhost:{port}", f"127.0.0.1:{port}"}
            origin = self.headers.get("Origin")
            if self.headers.get("Host") not in ok or (origin and origin.split("://", 1)[-1] not in ok):
                self._send(403, b"Forbidden", "text/plain")
                return False
            return True

        def do_GET(self):
            if not self._local_only(): return
            path = self.path.split("?")[0]
            if path == "/api/watchlist":
                try: self._json(200, app.data())
                except Exception as e: self._json(500, {"error": str(e)})
            elif path == "/api/person":                 # a director's / actor's full filmography
                name = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("name", [""])[0].strip()
                if not name: return self._json(400, {"error": "name needed"})
                try:
                    items, _ = sheet.read_items(app.cfg)
                    mine = [i["title"] for i in items if name.lower() in (n.lower() for n in i["creators"] + i["cast"])]
                    self._json(200, people.filmography(app.cfg, name, mine))
                except Exception as e: self._json(502, {"error": f"couldn't look up {name}: {e}"})
            elif path.startswith("/posters/"):
                name = os.path.basename(urllib.parse.unquote(path))
                full = os.path.join(app.cfg.posters_dir, name)
                ext = os.path.splitext(name)[1].lower()
                if ext not in IMAGE_TYPES or not os.path.isfile(full): return self._send(404, b"Not found", "text/plain")
                with open(full, "rb") as f: self._send(200, f.read(), IMAGE_TYPES[ext], [("Cache-Control", "max-age=86400")])
            elif path in ("/", "/index.html"):
                with open(os.path.join(STATIC, "index.html"), "rb") as f:
                    self._send(200, f.read(), "text/html; charset=utf-8", [("Cache-Control", "no-store")])
            else:
                self._send(404, b"Not found", "text/plain")

        def do_POST(self):
            if not self._local_only(): return
            if self.path not in ("/api/update", "/api/add", "/api/remove", "/api/tiles", "/api/order", "/api/suggest"): return self._send(404, b"Not found", "text/plain")
            if not self.headers.get("Content-Type", "").startswith("application/json"): return self._send(415, b"JSON only", "text/plain")
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                if self.path == "/api/add":
                    title = app.add(body)
                    app.publisher.poke()
                    return self._json(200, {**app.data(), "added": title})
                if self.path == "/api/suggest":
                    if not app.cfg.claude: return self._json(400, {"error": "Suggestions need Claude Code installed"})
                    started = app.suggester.run_now()
                    return self._json(200, {**app.data(), "started": started})
                if self.path == "/api/tiles":
                    app.cfg["tile_order"] = [str(k) for k in body.get("order") or []][:30]
                    config_mod.save(app.cfg)
                    app.changed()                 # the public copy shows tiles in the same order
                    return self._json(200, app.data())
                if self.path == "/api/order":
                    app.cfg["card_order"] = [str(t) for t in body.get("order") or []][:2000]
                    config_mod.save(app.cfg)
                    app.changed()
                    return self._json(200, app.data())
                if self.path == "/api/remove":
                    sheet.remove(app.cfg, body["title"])
                    app.suggester.poke()             # a freed slot gets a fresh pick
                else:
                    changes = {}
                    if "watched" in body: changes["watched"] = bool(body["watched"])
                    if "watching" in body: changes["watching"] = bool(body["watching"])
                    if "watchlist" in body: changes["watchlist"] = bool(body["watchlist"])
                    if "notInterested" in body: changes["notInterested"] = bool(body["notInterested"])
                    if body.get("addComment"): changes["addComment"] = str(body["addComment"])
                    if body.get("deleteComment") is not None: changes["deleteComment"] = int(body["deleteComment"])
                    if "rating" in body: changes["rating"] = None if body["rating"] in (None, "") else float(body["rating"])
                    if "liked" in body: changes["liked"] = body["liked"] or None
                    sheet.edit(app.cfg, body["title"], changes)
                    if {"rating", "liked", "watched", "watching", "watchlist", "notInterested", "addComment", "deleteComment"} & set(changes):
                        app.suggester.poke()
                app.changed()
                self._json(200, app.data())
            except FileExistsError as e: self._json(409, {"error": str(e)})
            except Exception as e: self._json(400, {"error": str(e)})

        def log_message(self, *a): pass

    return Handler


def serve(cfg, port=None):
    port = port or cfg["port"]
    app = App(cfg)
    print(f"{cfg['title']} running on http://localhost:{port}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", port), make_handler(app)).serve_forever()
