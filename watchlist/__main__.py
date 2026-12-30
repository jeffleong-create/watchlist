"""Watchlist command line.

  python3 -m watchlist setup              interactive first-time setup (creates your spreadsheet + config)
  python3 -m watchlist serve              run the web app (http://localhost:8765)
  python3 -m watchlist update             weekly streaming check now  [--dry-run] [--limit N]
  python3 -m watchlist install-services   macOS: keep the web app running + schedule the weekly check
  python3 -m watchlist uninstall-services
  python3 -m watchlist suggest            add fresh suggestions now (also automatic as you review)
  python3 -m watchlist refresh-formulas   after changing your services in ~/.watchlist/config.json
  python3 -m watchlist status
  python3 -m watchlist publish-setup      put a read-only copy online (Cloudflare Pages or Netlify, free)
  python3 -m watchlist publish            republish now (normally automatic)
"""
import argparse
import datetime
import json
import os
import platform
import subprocess
import sys
import textwrap

from . import config as config_mod
from . import lookup, posters, publish, sheet, suggest

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LABEL_WEB, LABEL_UPDATE = "com.watchlist.app.web", "com.watchlist.app.update"
PROTECTED = ("Library/CloudStorage", "Library/Mobile Documents", "Documents", "Desktop", "Downloads")


def log(msg):
    print(f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S} {msg}", flush=True)


def notify(cfg, msg):
    log(msg)
    if platform.system() == "Darwin":
        subprocess.run(["osascript", "-e", "on run argv", "-e", f'display notification (item 1 of argv) with title "{cfg["title"]} update"',
                        "-e", "end run", msg], capture_output=True)


# ---------------------------------------------------------------- setup

def ask(prompt, default=""):
    shown = f" [{default}]" if default else ""
    try: v = input(f"{prompt}{shown}: ").strip()
    except EOFError: v = ""
    return v or default


def cmd_setup(args):
    cfg = config_mod.load()
    interactive = not args.defaults
    print(f"\n🍿 Watchlist setup. Settings are saved to {config_mod.CONFIG_FILE}\n")

    def choose(prompt, current, flag):
        return flag if flag is not None else (ask(prompt, current) if interactive else current)

    cfg["title"] = choose("Name for your watchlist", cfg["title"], args.title)
    print("Regions with built-in free-service lists: " + ", ".join(f"{k} ({v})" for k, v in config_mod.REGIONS.items()))
    cfg["region"] = choose("Your country code (JustWatch style, e.g. au, uk, us)", cfg["region"], args.region).lower()
    services = choose("Streaming services you pay for (comma-separated)", ", ".join(cfg["my_services"]),
                      args.services)
    cfg["my_services"] = [s.strip() for s in services.split(",") if s.strip()]
    free_default = ", ".join(config_mod.FREE_SERVICES.get(cfg["region"], []))
    free = choose("Free services you can use (comma-separated, blank for none)", free_default, args.free)
    cfg["free_services"] = [s.strip() for s in free.split(",") if s.strip()]
    cfg["people"]["me"] = choose("What should your own list be called", cfg.me, args.me)
    partner = choose("Partner/housemate list name (blank for just you)", cfg.partner or "Partner", args.partner)
    cfg["people"]["partner"] = partner if partner.lower() not in ("none", "-") else ""
    cfg["spreadsheet"] = choose("Where to keep the spreadsheet (a cloud-drive folder works too)", cfg["spreadsheet"], args.sheet)
    cfg["port"] = int(choose("Web app port", str(cfg["port"]), args.port))
    cfg["python"] = sys.executable

    if cfg.claude:
        print(f"✓ Found Claude Code at {cfg.claude}. Automatic lookups and the weekly streaming check are available.")
        cfg["weekly_update"]["enabled"] = (not args.no_weekly) and (not interactive or ask("Run the weekly streaming check every Monday 9am? (Y/n)", "y").lower().startswith("y"))
    else:
        print("ℹ Claude Code not found, so automatic lookups and the weekly check are off. Install it later and re-run setup.")
        cfg["weekly_update"]["enabled"] = False
    config_mod.save(cfg)

    if os.path.exists(cfg.sheet):
        print(f"✓ Using your existing spreadsheet: {cfg.sheet}")
    else:
        starter = args.starter if args.starter is not None else (
            not interactive or ask("Start with ~30 popular picks (you can remove them)? (Y/n)", "y").lower().startswith("y"))
        items = []
        if starter:
            data = json.load(open(os.path.join(os.path.dirname(__file__), "starter.json"), encoding="utf-8"))
            items = data["titles"]
            ov_file = cfg.path("posters_overrides.json")
            ov = json.load(open(ov_file, encoding="utf-8")) if os.path.exists(ov_file) else {}
            ov.update({t["title"]: t["wiki"] for t in items if t.get("wiki")})
            json.dump(ov, open(ov_file, "w", encoding="utf-8"), indent=1, ensure_ascii=False)
        sheet.create(cfg, items)
        print(f"✓ Created {cfg.sheet}" + (f" with {len(items)} starter picks" if items else ""))

    if platform.system() == "Darwin" and (args.install if args.install is not None else
                                          (not interactive or ask("Keep the web app running in the background? (Y/n)", "y").lower().startswith("y"))):
        cmd_install_services(args, cfg)
    else:
        print(f"\nStart the web app any time with:\n  cd {APP_DIR} && {sys.executable} -m watchlist serve")
    print(f"\nAll set. Open http://localhost:{cfg['port']}\n")


# ---------------------------------------------------------------- background services (macOS launchd)

def _plist(label, program, env, extra):
    env_xml = "".join(f"<key>{k}</key><string>{v}</string>" for k, v in env.items())
    args_xml = "".join(f"<string>{a}</string>" for a in program)
    return textwrap.dedent(f"""\
        <?xml version="1.0" encoding="UTF-8"?>
        <!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
        <plist version="1.0"><dict>
          <key>Label</key><string>{label}</string>
          <key>ProgramArguments</key><array>{args_xml}</array>
          <key>EnvironmentVariables</key><dict>{env_xml}</dict>
          {extra}
        </dict></plist>
        """)


def cmd_install_services(args, cfg=None):
    if platform.system() != "Darwin": sys.exit("Background services are macOS-only. Elsewhere, run `python3 -m watchlist serve` yourself.")
    cfg = cfg or config_mod.load()
    if not cfg.get("python"):
        cfg["python"] = sys.executable; config_mod.save(cfg)
    run_sh = os.path.join(APP_DIR, "bin", "run.sh")
    log_file = cfg.log_file
    sheet_rel = os.path.relpath(cfg.sheet, os.path.expanduser("~"))
    protected = any(sheet_rel.startswith(p) for p in PROTECTED)
    if protected:
        # macOS blocks background jobs from cloud-drive/Documents folders unless an app is granted access,
        # so the services run through a tiny helper app you grant Full Disk Access to once.
        app = os.path.expanduser("~/Applications/Watchlist Helper.app")
        os.makedirs(os.path.dirname(app), exist_ok=True)
        script = f'do shell script "/bin/zsh " & quoted form of "{run_sh}" & " >> " & quoted form of "{log_file}" & " 2>&1"'
        subprocess.run(["osacompile", "-o", app, "-e", script], check=True)
        info = os.path.join(app, "Contents", "Info.plist")
        subprocess.run(["/usr/libexec/PlistBuddy", "-c", "Add :LSUIElement bool true", info], capture_output=True)
        subprocess.run(["codesign", "--force", "--sign", "-", app], capture_output=True)
        program = [os.path.join(app, "Contents", "MacOS", "applet")]
    else:
        program = ["/bin/zsh", run_sh]
    base_env = {"WATCHLIST_HOME": config_mod.HOME, "WATCHLIST_PYTHON": cfg["python"]}
    agents = os.path.expanduser("~/Library/LaunchAgents")
    os.makedirs(agents, exist_ok=True)
    uid = os.getuid()
    jobs = [(LABEL_WEB, {**base_env, "WATCHLIST_MODE": "serve"},
             "<key>RunAtLoad</key><true/><key>KeepAlive</key><true/><key>ThrottleInterval</key><integer>30</integer>")]
    wu = cfg["weekly_update"]
    if wu["enabled"] and cfg.claude:
        jobs.append((LABEL_UPDATE, {**base_env, "WATCHLIST_MODE": "update"},
                     f"<key>StartCalendarInterval</key><dict><key>Weekday</key><integer>{wu['weekday']}</integer>"
                     f"<key>Hour</key><integer>{wu['hour']}</integer><key>Minute</key><integer>0</integer></dict>"))
    else:
        subprocess.run(["launchctl", "bootout", f"gui/{uid}/{LABEL_UPDATE}"], capture_output=True)
    for label, env, extra in jobs:
        out = f"<key>StandardOutPath</key><string>{log_file}</string><key>StandardErrorPath</key><string>{log_file}</string>"
        path = os.path.join(agents, label + ".plist")
        with open(path, "w") as f: f.write(_plist(label, program, env, extra + out))
        subprocess.run(["launchctl", "bootout", f"gui/{uid}/{label}"], capture_output=True)
        subprocess.run(["launchctl", "bootstrap", f"gui/{uid}", path], check=True)
    print(f"✓ Web app runs in the background at http://localhost:{cfg['port']} (starts at login)")
    if len(jobs) > 1:
        days = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]
        print(f"✓ Weekly streaming check: {days[wu['weekday']]}s at {wu['hour']}:00")
    if protected:
        print(textwrap.dedent(f"""
            ⚠ One manual step: your spreadsheet is in a protected folder ({sheet_rel.split('/')[0]}/…).
              Open System Settings → Privacy & Security → Full Disk Access, click +,
              press Cmd+Shift+G, enter  ~/Applications/Watchlist Helper.app  and switch it on.
              Then run:  python3 -m watchlist install-services   (to restart with access)"""))


def cmd_uninstall_services(args):
    uid = os.getuid()
    for label in (LABEL_WEB, LABEL_UPDATE):
        subprocess.run(["launchctl", "bootout", f"gui/{uid}/{label}"], capture_output=True)
        p = os.path.expanduser(f"~/Library/LaunchAgents/{label}.plist")
        if os.path.exists(p): os.remove(p)
    print("✓ Background services removed. Your spreadsheet and settings are untouched.")


# ---------------------------------------------------------------- everyday commands

def cmd_serve(args):
    from .server import serve
    serve(config_mod.load(), args.port)


def cmd_update(args):
    cfg = config_mod.load()
    log(f"=== weekly check start{' (dry run)' if args.dry_run else ''}{f' limit {args.limit}' if args.limit else ''}")
    if not cfg.claude: return notify(cfg, "Skipped: Claude Code isn't installed")
    if not os.path.exists(cfg.sheet): return notify(cfg, f"Skipped: spreadsheet not found at {cfg.sheet}")
    if sheet.excel_open(cfg): return notify(cfg, "Skipped: the spreadsheet is open in Excel. Close it and run the update again")
    if not args.dry_run:                          # free sources first, so the web lookup only covers what's left
        try: sheet.fill_facts(cfg, lambda t, k, d, c: posters.facts(cfg, t, k, d, c), log=log)
        except Exception as e: log(f"runtimes/years failed: {e}")
    try: titles = sheet.unwatched(cfg, args.limit, args.all)
    except PermissionError: return notify(cfg, "Failed: macOS blocked access to the spreadsheet. See README (Full Disk Access)")
    if not titles: return notify(cfg, "Nothing to check, everything is watched")
    try: results, raw = lookup.weekly(cfg, titles)
    except Exception as e: return notify(cfg, f"Failed: {e}")
    run_file = os.path.join(cfg.runs_dir, f"{datetime.datetime.now():%Y%m%d-%H%M%S}.txt")
    with open(run_file, "w", encoding="utf-8") as f: f.write(raw)
    for old in sorted(os.listdir(cfg.runs_dir))[:-12]: os.remove(os.path.join(cfg.runs_dir, old))
    if sheet.excel_open(cfg): return notify(cfg, "Skipped: the spreadsheet was opened during the check. Run the update again")
    notify(cfg, sheet.apply_weekly(cfg, results, args.dry_run, args.all))
    if not args.dry_run and suggest.due(cfg):
        try: suggest.run(cfg, log=log)
        except Exception as e: log(f"suggestions failed: {e}")
    if publish.enabled(cfg) and not args.dry_run:
        try: log(publish.deploy(cfg))
        except Exception as e: log(f"publish failed: {e}")


def cmd_publish_setup(args):
    import getpass
    cfg = config_mod.load()
    which = args.provider or ask("Host: cloudflare (recommended, generous free plan) or netlify", "cloudflare").lower()
    if which == "cloudflare":
        print("Publish a read-only copy of your watchlist on Cloudflare Pages (free).\n"
              "1. Sign up / log in at https://dash.cloudflare.com\n"
              "2. Profile icon → My Profile → API Tokens → Create Token → Custom token → Get started\n"
              "3. Permissions: Account · Cloudflare Pages · Edit. Account resources: your account. Create it.\n"
              "4. Paste it below (it won't be shown, and is saved only on this computer)\n")
        if not publish.find_node(): sys.exit("Cloudflare publishing needs Node.js installed (https://nodejs.org).")
    else:
        print("Publish a read-only copy of your watchlist on Netlify (free plan has a monthly deploy allowance).\n"
              "1. Sign up / log in at https://app.netlify.com\n"
              "2. Avatar → User settings → Applications → Personal access tokens → New access token\n"
              "3. Paste it below (it won't be shown, and is saved only on this computer)\n")
    token = args.token or getpass.getpass(f"{which.title()} access token: ").strip()
    if not token: sys.exit("No token entered.")
    suffix = "pages.dev" if which == "cloudflare" else "netlify.app"
    name = args.name or ask(f"Site name (becomes <name>.{suffix})", (cfg.get("publish") or {}).get("name") or "my-watchlist")
    site = publish.create_cf_project(cfg, token, name) if which == "cloudflare" else {**publish.create_site(cfg, token, name), "provider": "netlify"}
    tf = publish.token_file(cfg, which)
    with open(os.open(tf, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f: f.write(token)
    cfg["publish"] = site; config_mod.save(cfg)
    print(f"✓ Site ready: {site['url']}")
    print(publish.deploy(cfg))
    print("It republishes automatically after changes (restart the app: python3 -m watchlist install-services).")


def cmd_publish(args):
    cfg = config_mod.load()
    if not publish.enabled(cfg): sys.exit("Not set up yet. Run: python3 -m watchlist publish-setup")
    print(publish.deploy(cfg))


def cmd_suggest(args):
    cfg = config_mod.load()
    if not cfg.claude: sys.exit("Suggestions need Claude Code installed.")
    added = suggest.run(cfg, args.n, log=log)
    if added and publish.enabled(cfg): log(publish.deploy(cfg))


def cmd_refresh_formulas(args):
    sheet.refresh_formulas(config_mod.load())
    print("✓ Formulas updated")


def cmd_status(args):
    cfg = config_mod.load()
    print(json.dumps({"config": config_mod.CONFIG_FILE, "spreadsheet": cfg.sheet, "exists": os.path.exists(cfg.sheet),
                      "region": cfg.region_name, "my_services": cfg["my_services"], "free_services": cfg.free,
                      "lists": cfg.who_options, "claude": cfg.claude, "port": cfg["port"],
                      "weekly_update": cfg["weekly_update"]}, indent=2, ensure_ascii=False))


def main():
    p = argparse.ArgumentParser(prog="watchlist", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("setup", help="first-time setup")
    s.add_argument("--defaults", action="store_true", help="don't ask questions; use defaults plus any flags given")
    for flag in ("title", "region", "services", "free", "me", "partner", "sheet", "port"): s.add_argument(f"--{flag}")
    s.add_argument("--no-weekly", action="store_true")
    s.add_argument("--starter", dest="starter", action="store_true", default=None)
    s.add_argument("--no-starter", dest="starter", action="store_false")
    s.add_argument("--install", dest="install", action="store_true", default=None)
    s.add_argument("--no-install", dest="install", action="store_false")
    s.set_defaults(fn=cmd_setup)
    s = sub.add_parser("serve"); s.add_argument("--port", type=int); s.set_defaults(fn=cmd_serve)
    s = sub.add_parser("update"); s.add_argument("--dry-run", action="store_true"); s.add_argument("--limit", type=int)
    s.add_argument("--all", action="store_true", help="also re-check watched titles")
    s.set_defaults(fn=cmd_update)
    sub.add_parser("install-services").set_defaults(fn=cmd_install_services)
    sub.add_parser("uninstall-services").set_defaults(fn=cmd_uninstall_services)
    sub.add_parser("refresh-formulas").set_defaults(fn=cmd_refresh_formulas)
    s = sub.add_parser("suggest", help="add fresh suggestions based on your ratings now"); s.add_argument("--n", type=int, default=5)
    s.set_defaults(fn=cmd_suggest)
    s = sub.add_parser("publish-setup", help="publish a public read-only website (Cloudflare Pages or Netlify)")
    s.add_argument("--name"); s.add_argument("--provider", choices=["cloudflare", "netlify"])
    s.add_argument("--token", help=argparse.SUPPRESS); s.set_defaults(fn=cmd_publish_setup)
    sub.add_parser("publish", help="republish the public website now").set_defaults(fn=cmd_publish)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    args = p.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
