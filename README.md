# 🍿 Watchlist

A personal movie & TV watchlist for you (and optionally a partner or housemate). It has a web page with posters,
descriptions, cast, ratings and where each title is streaming in your country. Everything is stored in a normal
Excel spreadsheet that you own. Keep it on your computer or in Google Drive, Dropbox or iCloud and open it in Excel,
Numbers or Google Sheets.

- **Browse** by who it's for, genre, TV or movie, and what's on your services or free to stream. Sort by IMDb,
  Letterboxd, your own rating or shortest first, and search by title, actor or director. Click a director or actor to
  see everything they've made (from Wikidata), with one-click add to your watchlist.
  Every card also lists 5 similar titles ("You'll like this if you liked…"), marked when they're on your list, with
  one-click add to your watchlist or watched list. Every title shows its IMDb and
  Letterboxd ratings and its running time (episode length for TV). Each title lists every service it's on in your
  country (paid, free-to-air and free apps), whether or not you subscribe.
- **Arrange** it your way: drag the tiles along the top, and drag titles by their poster into your own order.
- **Track** what you've watched, give it 1–5 stars (half stars OK), a separate 👍 / 👎 and comments, and add or
  remove anything from your watchlist. The page keeps itself up to date while it's open.
- **Add** a title from the page. The poster is found automatically, and with Claude Code installed so are the
  streaming services, genre, IMDb/Letterboxd ratings, a short description and the cast.
- **Weekly check** (optional, needs Claude Code): every week it re-checks where your unwatched titles are streaming,
  flags anything leaving soon, and sends a notification of what changed.
- **Suggestions** (optional, needs Claude Code): picks ranked by a taste formula built from your star ratings,
  👍 / 👎, what you mark not interested and the tone of your comments, shown as a 🎯 match % on each card. New picks
  arrive a couple of minutes after you review something (no cap), and clear misfits are dropped. Press
  **↻ New suggestions** on the Suggestions tab for fresh picks any time.
- **Share** (optional): publish a read-only copy as a free website on Cloudflare Pages or Netlify.

Everything runs on your own computer. The page is only reachable from your machine, at `http://localhost:8765`,
unless you choose to publish a read-only copy (see below).

## Requirements

- **Python 3.9+** with `openpyxl` (`python3 -m pip install --user openpyxl`). macOS comes with Python 3 once the
  Command Line Tools are installed (`xcode-select --install`).
- **macOS** for the always-on background service and the weekly check. On Linux/Windows the web app works.
  Run it with `python3 -m watchlist serve` and use cron or Task Scheduler for `python3 -m watchlist update`.
- **Optional: [Claude Code](https://claude.com/claude-code)**, installed and signed in. It powers the automatic
  lookups and the weekly streaming check, and they use *your* Claude account's usage. A weekly check of ~60
  titles takes a few minutes. Without Claude Code everything else still works, and you fill in details yourself.

Posters come from free public sources (TVmaze, Wikipedia, iTunes), with no account or API key needed.

## Install

```bash
git clone https://github.com/jeffleong-create/watchlist.git ~/watchlist-app
cd ~/watchlist-app
python3 -m pip install --user openpyxl
python3 -m watchlist setup
```

Setup asks a few questions, each with a sensible default:

| Question | Example |
|---|---|
| Name for your watchlist | `Sam & Alex's Watchlist` |
| Country code | `au`, `uk`, `us`, `nz`, `ca`, `ie` (others work too, but you type the free services yourself) |
| Services you pay for | `Netflix, Prime Video, Disney+` |
| Free services you use | Pre-filled for your country, e.g. `BBC iPlayer, ITVX, Channel 4, My5` |
| Your list's name / partner's name | `Alex` / `Sam` (leave the partner blank for a solo list) |
| Where to keep the spreadsheet | `~/Watchlist/watchlist.xlsx`, or a Google Drive / Dropbox folder to open it in the cloud |
| Starter picks | ~30 well-loved titles to get going. Remove any you don't want |

Then open **http://localhost:8765**.

### Spreadsheet in Google Drive, iCloud or Documents (macOS)

macOS stops background apps from reading cloud-drive folders, Documents, Desktop and Downloads. If you keep the
spreadsheet there, setup creates a small **Watchlist Helper** app, and you grant it access once:

1. System Settings → Privacy & Security → **Full Disk Access** → **+**
2. Press **Cmd+Shift+G**, enter `~/Applications/Watchlist Helper.app`, then **Open**, and switch it on.
3. Run `python3 -m watchlist install-services` to restart with access.

The helper only runs this app. Keeping the spreadsheet in `~/Watchlist/` (the default) avoids this step.

## Everyday use

| | |
|---|---|
| Open the app | http://localhost:8765 |
| Run the weekly check now | `python3 -m watchlist update` (add `--dry-run --limit 3` to test without saving) |
| Re-check everything, watched titles too | `python3 -m watchlist update --all` |
| Add suggestions now | `python3 -m watchlist suggest --n 10` |
| Publish the read-only site now | `python3 -m watchlist publish` |
| See your settings | `python3 -m watchlist status` |
| Stop / start background services | `python3 -m watchlist uninstall-services` / `install-services` |
| Logs | `~/.watchlist/watchlist.log` |
| Backups | `~/.watchlist/backups/`, taken before each day's web edits and each weekly update. The newest 20 are kept |

Run commands from the app folder (`cd ~/watchlist-app`).

**Editing in the spreadsheet** works too: mark *Watched* with "Yes", rate, or add a title on the first empty row.
For a title added there, leave the streaming column empty, and the next weekly check fills it in along with the
genre, ratings, description and cast.

Avoid editing the same title in the spreadsheet and the web page at the same moment. If the file is open in
Excel, the app and the weekly check wait rather than overwrite it.

## Changing settings

Edit `~/.watchlist/config.json`, or re-run `python3 -m watchlist setup`. Your spreadsheet is kept. After changing
your services, run `python3 -m watchlist refresh-formulas` so the spreadsheet's *Can watch now?* column matches,
then `python3 -m watchlist install-services` to restart the app.

```json
{
  "title": "Watchlist",
  "spreadsheet": "~/Watchlist/watchlist.xlsx",
  "region": "au",
  "my_services": ["Netflix", "Prime Video", "Disney+"],
  "free_services": ["ABC iview", "SBS On Demand", "7plus", "9Now", "10 Play"],
  "people": {"me": "Me", "partner": "Partner", "both": "Both"},
  "port": 8765,
  "weekly_update": {"enabled": true, "weekday": 1, "hour": 9}
}
```

`weekday` is 0 = Sunday … 6 = Saturday. Set `"partner": ""` for a solo list.

**Wrong poster?** Add the exact Wikipedia article to `~/.watchlist/posters_overrides.json`, e.g.
`{"Fresh": "Fresh (2022 film)"}`, delete that title from `~/.watchlist/posters.json`, and reload the page.

## Sharing a read-only copy online

```bash
python3 -m watchlist publish-setup        # asks for Cloudflare (recommended) or Netlify, and an access token
```

This creates a website such as `https://my-watchlist.pages.dev` showing your list, posters, ratings and where things
are streaming. Nobody can edit it. After that it republishes automatically after changes (at most once an hour) and
after each weekly check. Cloudflare needs [Node.js](https://nodejs.org). The token is saved only in `~/.watchlist/`.

## Several people on one computer

Each macOS user account gets its own `~/.watchlist/` and spreadsheet. To run a second, separate list under the same
account, set `WATCHLIST_HOME=~/.watchlist-other` when running setup and the app, and pick a different port.

## How it works

```
watchlist/
  __main__.py   command line: setup, serve, update, install-services, …
  config.py     settings (~/.watchlist/config.json)
  sheet.py      all spreadsheet reads/writes (columns are found by header name)
  server.py     local web server + JSON API (localhost only, rejects cross-site requests)
  lookup.py     web lookups via the Claude Code CLI (`claude -p`, web search/fetch tools only)
  suggest.py    keeps suggestions topped up and rotating from your ratings
  publish.py    the optional read-only website (Cloudflare Pages or Netlify)
  people.py     directors' and actors' filmographies (Wikidata), cached for a month
  taste.py      the taste formula behind match % and suggestions
  posters.py    poster lookup and cache (TVmaze, Wikipedia, iTunes)
  static/       the web page (one HTML file, no build step)
  prompts/      instructions used for the lookups
  starter.json  optional starter picks
bin/run.sh      what the background services run
```

Streaming availability comes from JustWatch pages, read by Claude. It's usually right but not guaranteed. A
low-confidence result is noted rather than applied, so check JustWatch before signing up for anything.
