# Weekend Game Picker

A local web app that knows every game you own on **Steam, GOG, Epic and Amazon** (the last three via Heroic Launcher),
pulls **play times** from HowLongToBeat and **ratings** from Metacritic / Steam users / OpenCritic, and ranks your
backlog by *"how good is it"* × *"can I finish it before I forget it"*.

Everything runs on your PC. Your data stays in `data/` (SQLite + settings) — or, for the standalone app, in your
user folder (see below).

## Run a prebuilt package

Both packages are in `dist/`. The paths below start at the project root.

| | File | How to run |
|---|---|---|
| **Windows 10/11** | `dist/WeekendGamePicker.exe` (~15 MB) | Double-click the file. The executable is unsigned, so Windows may show a warning. Only run a copy you trust. |
| **Debian / Ubuntu / Mint / Pop!_OS** | `dist/weekend-game-picker_1.0.0_all.deb` (~2 MB) | Run `sudo apt install ./dist/weekend-game-picker_1.0.0_all.deb`, then start *Weekend Game Picker* from the app menu or run `weekend-game-picker`. |

The app opens in **its own window** using the web engine your system already has — WebView2 on Windows (part of
Windows 10/11, also present when Edge was removed), WebKitGTK on Linux (the .deb pulls it in via `python3-gi` +
`gir1.2-webkit2-4.1`). No browser is bundled. Closing the window quits the app. If the window can't be shown, it
opens in your default browser instead and quits about a minute after you close the last tab. Links and store
sign-in pages open in your normal browser.

Data folder of the standalone app (delete it to start over):

| Windows | Linux | macOS |
|---|---|---|
| `%LOCALAPPDATA%\WeekendGamePicker` | `~/.local/share/weekend-game-picker` | `~/Library/Application Support/Weekend Game Picker` |

`app.log` in that folder has the output. Set `GAME_PICKER_DATA` to use another folder.

**When sharing the app**, send just the package for the recipient's platform. Keep `data/` and the
standalone data folder private. They can contain API keys in `settings.json` and sign-in tokens in `accounts.json`.

**Building the packages** (from a checkout):

```bash
pip install -r requirements.txt -r requirements-build.txt
python packaging/build.py exe   # on Windows → dist/WeekendGamePicker.exe  (PyInstaller)
python packaging/build.py deb   # on any OS  → dist/weekend-game-picker_<version>_all.deb
```

The .deb is architecture-independent: it uses the system's `python3` (3.10+) and ships the app plus pure-Python
builds of its dependencies, so one file works on x86 and ARM. `packaging/make_icons.py` regenerates the icons from
`web/logo.svg`. To run from source in a window instead of a browser tab: `python app.py --window`.

## Start from source

Needs Python 3.10+. The first run creates a Python environment and installs one package.

**Windows:** double-click **`start.bat`**.

**Linux (incl. Steam Deck desktop mode) / macOS:**

```bash
chmod +x start.sh   # once
./start.sh          # add --no-browser to skip opening a browser
```

On Debian/Ubuntu you may first need `sudo apt install python3-venv`. If the folder was copied from Windows,
`start.sh` creates a separate `.venv-posix` so the Windows `.venv` keeps working.

It opens <http://localhost:8765>. On every start it re-reads your libraries and continues fetching missing metadata
in the background. The **first full fetch takes ~45 minutes** for ~1,200 games (public APIs are rate-limited); after that
only new games are fetched. You can use the app while it runs — cards fill in as data arrives.

## Get your full Steam library (recommended)

Without a key the app only sees Steam games you've installed, played or opened in the client.

1. Get a free Web API key at <https://steamcommunity.com/dev/apikey> (domain: `localhost`).
2. Steam profile → Edit Profile → Privacy → **Game details: Public**.
3. In the app: ⚙ Settings → paste key → *Save & sync*.

## GOG, Epic & Amazon without Heroic (optional)

If you don't use Heroic Launcher, connect the stores directly: ⚙ Settings → *GOG, Epic & Amazon accounts* → **Connect**.
A tab opens with the store's own sign-in page; after signing in you paste back what it shows:

| Store | What to paste |
|---|---|
| GOG | the full address of the (almost empty) page you land on — it contains `code=…` |
| Epic | the short text page with `"authorizationCode"` (all of it, or just the code) |
| Amazon | the full amazon.com address you land on — it contains `openid.oa2.authorization_code=…` |

Codes expire after a few minutes and work once. Your password never goes through this app; the resulting sign-in
tokens are stored **unencrypted** in `data/accounts.json` (owner-only permissions on Linux/macOS) — don't share that
file. *Disconnect* deletes them (for Amazon it also unregisters the device).

- A connected account becomes the source of *what you own* for that store. If Heroic is installed too, it still adds
  installed state, playtime and Heroic launch links.
- Without Heroic, ▶ buttons open the official launcher (`goggalaxy://`, `com.epicgames.launcher://`,
  `amazon-games://`) if it's installed.
- This uses the same private launcher APIs as the open-source projects Heroic is built on (gogdl, legendary, nile).
  They aren't official public APIs and can break when a store changes something.

## How the score works

| Part | What it is |
|---|---|
| **Quality** (0–100) | Weighted mix of Metacritic (from Steam), OpenCritic (optional), Steam user reviews (shrunk toward 70% when there are few reviews and rescaled to critic range), and HowLongToBeat player ratings. |
| **Time fit** (0–100%) | Your budget = weeks × (weekend + weekday hours). Games whose HLTB length fits the budget get 100%; longer games decay exponentially. Unknown length = 50%. |
| **Session-based** | Roguelikes, arcade, puzzle, racing… (by their top Steam tags, unless story-heavy) count as fitting: there's no plot to forget. |
| **Memory-heavy penalty** | Grand strategy, 4X, CRPGs, open worlds… get a configurable penalty because they're hard to resume after a week. |
| **Pick score** | `quality^(1-a) × fit^a × penalty` where `a` is the *Quality ↔ Fits my time* slider. |

For games you mark **Playing**, only the remaining time (HLTB − your playtime) counts.

**The bar on each card** is a timeline of your *finish within* window: one segment per week, each worth your weekly
hours. Blue = how far the game's length reaches at your pace, mint = what you've already played, an amber end cap =
it doesn't fit the window. Striped mint = session-based (no length needed), dashed = length unknown. Hover it for numbers.

## Features against "I forgot what I was doing"

- **Continue where you left off** strip at the top for games marked *Playing*, with your notes and a ▶ launch button.
- **Notes** per game ("where I am / what's next / controls"), auto-saved.
- **YouTube recap** link in every game's details.
- **Pick for this weekend** — weighted random from your top 20, with reasons.

## Fixing matches

Titles are matched automatically across stores and against Steam/HowLongToBeat. If a match is wrong, open the game
→ *change* next to the HLTB or Steam match → pick the right one (or *No match*). Games owned on several stores are
merged into one card (badges **S** / **G** / **E** / **A**; filled = installed).

## Where it looks for Steam and Heroic

Detected automatically; if several installs exist, the one used most recently wins. ⚙ Settings shows what was found
and lets you override it (`~` works).

| | Windows | Linux | macOS |
|---|---|---|---|
| **Steam** | registry, `C:\Program Files (x86)\Steam` | `~/.local/share/Steam`, `~/.steam/steam`, Flatpak `~/.var/app/com.valvesoftware.Steam/.local/share/Steam`, Snap `~/snap/steam/common/.local/share/Steam` | `~/Library/Application Support/Steam` |
| **Heroic** | `%APPDATA%\heroic` | `~/.config/heroic`, Flatpak `~/.var/app/com.heroicgameslauncher.hgl/config/heroic`, Snap `~/snap/heroic/current/.config/heroic` | `~/Library/Application Support/heroic` |

Proton, the Steam Linux Runtime, redistributables and dedicated servers are left out of the Steam list.
Launch buttons need the `heroic://` link handler, which the Flatpak, .deb, .rpm and AUR packages register; a bare
AppImage may not, unless you integrate it (e.g. with AppImageLauncher).

## Data sources

- **Steam**: Web API `GetOwnedGames` (with key) or local Steam files; store API for genres, categories and Metacritic score.
- **Heroic**: `store_cache/{gog,legendary,nile}_library.json` in Heroic's config folder, GOG API cache for genres/themes, Heroic playtime.
- **SteamSpy**: user tags + review counts (Steam's own review endpoint isn't reachable from here).
- **HowLongToBeat**: via the `howlongtobeatpy` library (unofficial — if HLTB changes their site, run
  `.venv\Scripts\python.exe -m pip install -U howlongtobeatpy`).
- **OpenCritic** (optional): RapidAPI key in Settings. The free plan has a small daily quota, so the app spends it on
  games without a Metacritic score first.
- Launch buttons use `steam://rungameid/…` and `heroic://launch?appName=…&runner=…`.
