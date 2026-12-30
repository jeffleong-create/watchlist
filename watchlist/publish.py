"""Publish a read-only copy of the watchlist as a public website: Cloudflare Pages (recommended) or Netlify.

`python3 -m watchlist publish-setup` asks for an access token (hidden input, stored in ~/.watchlist/,
readable only by you) and creates the site. After that the site is republished automatically after
changes (at most once an hour) and after each weekly check.

Cloudflare uploads go through Cloudflare's own CLI, Wrangler (installed in ~/.watchlist/cloudflare).
"""
import datetime
import io
import json
import glob
import os
import shutil
import subprocess
import tempfile
import threading
import urllib.error
import urllib.request
import zipfile

from . import posters, sheet, taste

API = "https://api.netlify.com/api/v1"
CF_API = "https://api.cloudflare.com/client/v4"
STATIC = os.path.join(os.path.dirname(__file__), "static")


def provider(cfg): return (cfg.get("publish") or {}).get("provider", "netlify")


def token_file(cfg, which=None): return cfg.path(f"{which or provider(cfg)}_token")


def enabled(cfg):
    p = cfg.get("publish") or {}
    return bool(p.get("project") if provider(cfg) == "cloudflare" else p.get("site_id")) and os.path.exists(token_file(cfg))


# ---------------------------------------------------------------- Cloudflare Pages

def _cf(cfg, method, path, body=None, token=None):
    token = token or open(token_file(cfg, "cloudflare")).read().strip()
    req = urllib.request.Request(CF_API + path, data=None if body is None else json.dumps(body).encode(), method=method,
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json",
                                          "User-Agent": "Watchlist/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r: return json.loads(r.read())["result"]
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Cloudflare said {e.code}: {e.read().decode(errors='replace')[:300]}") from None


def find_node():
    for c in (shutil.which("node"), *sorted(glob.glob(os.path.expanduser("~/.nvm/versions/node/*/bin/node")), reverse=True),
              "/opt/homebrew/bin/node", "/usr/local/bin/node"):
        if c and os.path.exists(c): return c
    return None


def wrangler(cfg):
    """Path to Wrangler's entry script, installing it into ~/.watchlist/cloudflare the first time."""
    js = cfg.path("cloudflare", "node_modules", "wrangler", "bin", "wrangler.js")
    if not os.path.exists(js):
        node = cfg["publish"].get("node") or find_node()
        if not node: raise RuntimeError("Cloudflare publishing needs Node.js (https://nodejs.org)")
        npm = os.path.join(os.path.dirname(node), "npm")
        os.makedirs(cfg.path("cloudflare"), exist_ok=True)
        subprocess.run([npm, "install", "--prefix", cfg.path("cloudflare"), "wrangler@4", "--silent"], check=True,
                       env={**os.environ, "PATH": os.path.dirname(node) + ":" + os.environ.get("PATH", "")})
    return js


def create_cf_project(cfg, token, name):
    """Create the Pages project (or reuse it). Returns the publish settings to save."""
    accounts = _cf(cfg, "GET", "/accounts", token=token)
    if not accounts: raise RuntimeError("this token can't see any Cloudflare account; check its permissions")
    acc = accounts[0]["id"]
    try:
        p = _cf(cfg, "POST", f"/accounts/{acc}/pages/projects", {"name": name, "production_branch": "main"}, token=token)
    except RuntimeError as e:
        if "409" not in str(e) and "already exists" not in str(e): raise
        p = _cf(cfg, "GET", f"/accounts/{acc}/pages/projects/{name}", token=token)
    return {"provider": "cloudflare", "account_id": acc, "project": p["name"], "name": p["name"],
            "url": f"https://{p['subdomain']}", "node": find_node(), "min_minutes": 60}


def _deploy_cloudflare(cfg, body, n):
    p = cfg["publish"]
    node = p.get("node") or find_node()
    with tempfile.TemporaryDirectory() as tmp:
        zipfile.ZipFile(io.BytesIO(body)).extractall(tmp)
        out = subprocess.run([node, wrangler(cfg), "pages", "deploy", tmp, "--project-name", p["project"], "--branch", "main",
                              "--commit-dirty=true"], capture_output=True, text=True, timeout=600,
                             env={**os.environ, "CLOUDFLARE_API_TOKEN": open(token_file(cfg)).read().strip(),
                                  "CLOUDFLARE_ACCOUNT_ID": p["account_id"], "WRANGLER_SEND_METRICS": "false",
                                  "PATH": os.path.dirname(node) + ":" + os.environ.get("PATH", "")})
    if out.returncode != 0: raise RuntimeError("Cloudflare upload failed: " + (out.stderr or out.stdout).strip()[-400:])
    return f"Published {n} titles to {p['url']}"


def _call(cfg, method, path, body=None, ctype="application/json", token=None):
    token = token or open(token_file(cfg)).read().strip()
    data = body if isinstance(body, (bytes, type(None))) else json.dumps(body).encode()
    req = urllib.request.Request(API + path, data=data, method=method,
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": ctype,
                                          "User-Agent": "Watchlist/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r: return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Netlify said {e.code}: {e.read().decode(errors='replace')[:300]}") from None


def build(cfg):
    """Return the site as zip bytes: read-only page, data.json and the posters it uses."""
    items, last = sheet.read_items(cfg)
    taste.annotate(items)
    cache = posters.load_cache(cfg)
    files = {}
    for i in items:
        f = (cache.get(i["title"]) or {}).get("file")
        i["poster"] = f"posters/{f}" if f and os.path.exists(os.path.join(cfg.posters_dir, f)) else None
        if i["poster"]: files[i["poster"]] = os.path.join(cfg.posters_dir, f)
        i["pending"] = False
    data = {"items": items, "lastChecked": last,
            "fileUpdated": datetime.datetime.fromtimestamp(os.path.getmtime(cfg.sheet)).strftime("%-d %b %Y"),
            "config": {"title": cfg["title"], "region": cfg.region_name, "me": cfg.me, "partner": cfg.partner,
                       "both": cfg.both, "who": cfg.who_options, "myServices": cfg["my_services"],
                       "freeServices": cfg.free, "lookups": False, "tileOrder": cfg["tile_order"], "cardOrder": cfg["card_order"]}}
    page = open(os.path.join(STATIC, "index.html"), encoding="utf-8").read()
    page = page.replace("<head>", "<head>\n<script>window.WATCHLIST_STATIC = true;</script>", 1)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("index.html", page)
        z.writestr("data.json", json.dumps(data, ensure_ascii=False, default=str))
        z.writestr("_headers", "/data.json\n  Cache-Control: no-cache\n/index.html\n  Cache-Control: no-cache\n")
        for name, path in files.items(): z.write(path, name)
    return buf.getvalue(), len(items)


def deploy(cfg):
    body, n = build(cfg)
    if provider(cfg) == "cloudflare": return _deploy_cloudflare(cfg, body, n)
    site = cfg["publish"]["site_id"]
    d = _call(cfg, "POST", f"/sites/{site}/deploys", body, "application/zip")
    return f"Published {n} titles to {cfg['publish'].get('url', '')} (deploy {d.get('id', '?')[:8]})"


def create_site(cfg, token, name):
    """Create the Netlify site (or reuse it if this account already owns that name)."""
    try:
        s = _call(cfg, "POST", "/sites", {"name": name}, token=token)
    except RuntimeError as e:
        if "422" not in str(e): raise
        mine = [x for x in _call(cfg, "GET", "/sites?per_page=100", token=token) if x.get("name") == name]
        if not mine: raise RuntimeError(f"the name '{name}' is taken on Netlify, so choose another") from None
        s = mine[0]
    return {"site_id": s["id"], "name": s["name"], "url": s.get("ssl_url") or s.get("url")}


class AutoPublisher:
    """Republish after changes, but at most once per `min_minutes` (free hosting plans limit deploys),
    bundling everything changed in between. If the host refuses (e.g. limit reached), pause a day."""
    def __init__(self, cfg, delay=60):
        self.cfg, self.delay, self._timer, self._lock = cfg, delay, None, threading.Lock()
        self.min_gap = datetime.timedelta(minutes=(cfg.get("publish") or {}).get("min_minutes", 60))
        self.last, self.paused_until = None, None

    def poke(self):
        if not enabled(self.cfg): return
        with self._lock:
            if self._timer: return                       # one is already scheduled; it will include this change
            now = datetime.datetime.now()
            wait = self.delay
            if self.last: wait = max(wait, (self.last + self.min_gap - now).total_seconds())
            if self.paused_until: wait = max(wait, (self.paused_until - now).total_seconds())
            self._timer = threading.Timer(wait, self._run); self._timer.daemon = True; self._timer.start()

    def _run(self):
        with self._lock: self._timer = None
        stamp = f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S}"
        try:
            print(f"{stamp} {deploy(self.cfg)}", flush=True)
            self.last, self.paused_until = datetime.datetime.now(), None
        except Exception as e:
            self.paused_until = datetime.datetime.now() + datetime.timedelta(hours=24)
            print(f"{stamp} publish failed, pausing auto-publish for 24h: {e}", flush=True)
