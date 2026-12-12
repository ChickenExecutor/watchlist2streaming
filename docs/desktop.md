# Running the lightweight version on a desktop or laptop

The lightweight version runs on any Windows, macOS or Linux computer with Python 3.10+. Your
phones can use it while the computer is on and in the same network.

## 1. Install

You need [Python 3.10+](https://www.python.org/downloads/) (on Windows, tick *Add python.exe to
PATH* in the installer) and [Git](https://git-scm.com/downloads).

**Windows (PowerShell):**

```powershell
git clone -b pi-lite https://github.com/ChickenExecutor/watchlist2streaming.git
cd watchlist2streaming
py -m venv .venv
.venv\Scripts\python -m pip install -r requirements-lite.txt
```

**macOS / Linux (Terminal):**

```bash
git clone -b pi-lite https://github.com/ChickenExecutor/watchlist2streaming.git
cd watchlist2streaming
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-lite.txt
```

## 2. Start

- **Windows:** double-click `deploy\desktop\start-windows.bat`, or run it in PowerShell.
- **macOS / Linux:** `./deploy/desktop/start.sh`

The window shows two addresses:

```
Open http://localhost:8080 on this computer
Open http://192.168.1.23:8080 on phones in the same network
```

Open the first one on the computer and the second on your phone, then create a profile and
upload your watchlist (⚙️ Settings). On the phone, *Add to Home Screen* makes it open like an app.

When Windows asks whether Python may communicate on networks, allow **private networks**,
otherwise phones can't connect. macOS may ask the same; click *Allow*.

## 3. Settings (optional)

Copy `w2s.env.example` to `w2s.env` in the project folder and edit it. The server reads it on every
start, however you start it. On Windows, make sure the file is really called `w2s.env` and not
`w2s.env.txt` (Explorer hides the extension by default). When the server starts, it prints whether the
TMDB data source is on.

| Setting | Meaning |
| --- | --- |
| `W2S_PORT` | Port of the web page (default 8080) |
| `W2S_PASSWORD` | Password for the web page |
| `TMDB_API_KEY` | Free TMDB key. TMDB is the default data source; without a key, JustWatch is used. |
| `W2S_REFRESH_HOUR` | Hour of the nightly refresh (only happens if the computer is on), `-1` = off |
| `W2S_WORKERS` | Parallel lookups (4 is fine on a desktop) |

Data is stored in `data-lite/` in the project folder.

## 4. Start automatically (optional)

**Windows:** press `Win + R`, type `shell:startup`, press Enter. Right-click in that folder →
*New → Shortcut*, and point it at `deploy\desktop\start-windows.bat` in your project folder.
The server then starts when you log in. Set the shortcut to *Run: Minimized* so its window stays
out of the way.

**macOS:** create `~/Library/LaunchAgents/com.watchlist2streaming.plist` with your path:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.watchlist2streaming</string>
  <key>ProgramArguments</key>
  <array><string>/Users/YOU/watchlist2streaming/deploy/desktop/start.sh</string></array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
</dict>
</plist>
```

Then run `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.watchlist2streaming.plist`.

**Linux:** create `~/.config/systemd/user/watchlist2streaming.service`:

```ini
[Unit]
Description=watchlist2streaming

[Service]
ExecStart=%h/watchlist2streaming/deploy/desktop/start.sh
Restart=on-failure

[Install]
WantedBy=default.target
```

Then run `systemctl --user enable --now watchlist2streaming`.

## Things to know

- Phones can only reach it while the computer is on and awake. If the computer goes to sleep,
  the page stops loading until it wakes up.
- To use it away from home, see "Access from outside your home" in
  [raspberry-pi.md](raspberry-pi.md). It works the same way on a desktop:
  - Linux/macOS: `deploy/funnel.sh on` (reads the port and password from `w2s.env`).
  - Windows: `tailscale funnel --bg 8080` in a terminal; `tailscale funnel reset` to stop.
  Set `W2S_PASSWORD` in `w2s.env` before publishing, and keep the computer awake.
- Forgot a profile password: stop the server, then run
  `python -m watchlist2streaming.web --reset-password "Name"` in the project folder.
- Updating: `git pull` in the project folder, then restart the server.
