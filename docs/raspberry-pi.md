# Running the lightweight version on a Raspberry Pi

The lightweight version (`python -m watchlist2streaming.web`) needs only Python and `requests`.
The Pi stores the watchlists and looks films up. Search, filters and paging run in each
person's browser, so even a **Pi Zero / Zero W** handles 2–3 people.

## What you need

- A Raspberry Pi. Any model works. The original **Pi Zero (without W) has no Wi-Fi**, so it
  needs a USB network adapter.
- A microSD card with **Raspberry Pi OS Lite**, Bookworm or newer (Python 3.10+ is required).
  Use the 32-bit version on a Pi Zero / Zero W. In Raspberry Pi Imager, set the Wi-Fi, a user
  name and *Enable SSH* before writing the card.

## Install

Log in to the Pi (`ssh <user>@<pi-name>.local`), then:

```bash
sudo apt-get install -y git
```

```bash
git clone -b pi-lite https://github.com/ChickenExecutor/watchlist2streaming.git
```

```bash
cd watchlist2streaming && ./deploy/pi/install.sh
```

The script asks for a **TMDB API key** (recommended), which enables TMDB, the default data source. Without one, JustWatch is used. You can also
pass it directly: `TMDB_API_KEY=your-key ./deploy/pi/install.sh`. Running the script again with a
new key replaces the old one. The key is stored only in `/etc/watchlist2streaming.env`, which
only root can read, and never in the repository.

The script installs `python3-requests` from the system packages, so nothing gets compiled. It
then creates the settings file `/etc/watchlist2streaming.env` and starts a background service
that comes back after reboots and restarts if it crashes. At the end it prints the address to
open, e.g. `http://192.168.1.50:8080`.

Open that address on a phone in the same Wi-Fi network, create a profile for each person, and
choose *Add to Home Screen* in the browser menu to use it like an app.

## Settings

Edit `/etc/watchlist2streaming.env` (`sudo nano /etc/watchlist2streaming.env`), then run
`sudo systemctl restart watchlist2streaming`.

| Setting | Meaning |
| --- | --- |
| `W2S_PORT` | Port of the web page (default 8080) |
| `W2S_PASSWORD` | Password for the web page. Recommended as soon as people outside your home network can reach it. |
| `TMDB_API_KEY` | Free TMDB key. TMDB is the default data source; without a key, profiles use JustWatch instead. |
| `W2S_REFRESH_HOUR` | Hour of the nightly refresh. It syncs from Letterboxd for profiles that enabled syncing, then updates availability. `-1` turns it off. |
| `W2S_WORKERS` | Parallel lookups (2 for a Zero, 4–6 for a Pi 3/4/5) |
| `YOUTUBE_API_KEY` | YouTube Data API key. Turns on free films from official YouTube channels (see below). |
| `W2S_YOUTUBE_CHANNELS` | Channels and playlists to read instead of the defaults, comma-separated: handles, channel or playlist ids, or links |

Data lives in `data-lite/` inside the repository folder: one folder per profile (watchlist,
other Letterboxd lists, saved swipe results) plus a shared cache, so a film on several watchlists is only looked up once.

### Location

Every profile picks its country under **Settings → 📍 Location** (Germany by default): streaming
offers, prices and free YouTube films are then for that country. Changing it looks the films up
again. A movie night uses the host's location; films of guests from elsewhere are looked up there
for the night.

### Free films on YouTube

Film distributors put whole films on their own YouTube channels for free (with ads), in Germany for
example Netzkino and STUDIOCANAL. With a YouTube Data API key the Pi finds them in two ways and shows
them with a *YouTube* offer under *Free with ads*:

- **Channels:** once a week (and right after the first start or a change of the list) it reads all
  uploads of the configured channels and keeps the full-length videos, with the countries they play
  in: a profile only gets the ones that play in its location.
- **Search:** films that no profile can watch with its subscriptions or for free (also films only to
  rent or buy) are searched for in the profile's location, by the title in that country's language
  and in English, up to 90 searches a day (for all locations together). A film
  that isn't found is searched again after three weeks. Finds from any channel are shown right
  away, except YouTube's own film store (those films cost money), reviews, trailers and similar.

A video only counts when it is about as long as the film's runtime on TMDB/JustWatch
(±10 minutes, or ±12 % for long films), so trailers, cut versions and hour-long loops are left out.

Admins see under **Settings → Free films on YouTube → Waiting to be searched** which films the
search hasn't reached yet because of the daily limit, in the order it will search them.
**Search now** next to a film searches just that one right away. It uses one of the day's
searches, and still works once the 90 are used up: it then takes what's left of YouTube's own
10,000 daily units (about 10 more searches), until YouTube says the quota is used up.

Everyone can switch YouTube off for their own profile with the **▶️ YouTube** button next to the
search box (it is its own switch, not a filter). Films that are only free on YouTube then show as
not available; the choice is saved with the profile.

**Search finds can be unofficial (pirated or fake) uploads.** The app marks every YouTube link with
⚠️ and says so below the films. Under **Settings → Free films on YouTube** an admin sees what the
search found, by channel, and can block a channel whose videos are fake or not the film.
Everyone can also press **🚩 Fake** next to a YouTube link: a channel the search found is then
blocked for all profiles; on a channel read every week (Netzkino, STUDIOCANAL) only that video is
hidden. Admins see who did it and can unblock the channel or show the video again.

Video titles are compared with the film's title in the location's language and its original
title, whatever language a profile uses. Matching goes by title and year, so a rare wrong match is possible.

1. In the [Google Cloud Console](https://console.cloud.google.com/) create a project, enable the
   *YouTube Data API v3* and create an API key (restrict it to that API).
2. Add it on the Pi only: `sudo nano /etc/watchlist2streaming.env`, line `YOUTUBE_API_KEY=...`, then
   `sudo systemctl restart watchlist2streaming`. Never put the key into the repository or a chat.
3. `journalctl -u watchlist2streaming | grep -i youtube` shows a line per channel, "YouTube: N free
   films found" after the scan, and how many films each search pass found.

Quota: a search costs 100 of the 10,000 free units a day, so 90 searches use most of it; reading
the channels costs about 2 units per 50 videos. The quota resets at midnight Pacific time (9:00 in
Germany). Google can raise it on request (free, takes a while).

The default channels are in `watchlist2streaming/youtube_channels.json`. To use others, set
`W2S_YOUTUBE_CHANNELS` to comma-separated channel handles, channel ids, playlist ids or links to a
channel or playlist.

## Access from outside your home

Both options below use [Tailscale](https://tailscale.com). Nothing needs to be opened on
your router. Install it on the Pi first:

```bash
curl -fsSL https://tailscale.com/install.sh | sh
```

```bash
sudo tailscale up
```

Open the link it prints and sign in. Tailscale runs on a Pi Zero W, but adds noticeable CPU
load there.

### Option A: private (only your devices)

1. Install the Tailscale app on your phone and sign in with the same account.
2. Open `http://<pi-name>:8080` (or the Pi's `100.x.y.z` address) from anywhere.

To give friends access, share the Pi from the Tailscale admin console (*Machines → … → Share*).
They need a free Tailscale account and the app.

### Option B: public link with Tailscale Funnel (no app needed)

Funnel publishes the page at `https://<pi-name>.<your-tailnet>.ts.net`. Anyone with the
link can open it in a normal browser, with HTTPS.

1. **Set a site password first.** Put `W2S_PASSWORD=...` in `/etc/watchlist2streaming.env`
   (`sudo nano /etc/watchlist2streaming.env`), then
   `sudo systemctl restart watchlist2streaming`.
2. In the [Tailscale admin console](https://login.tailscale.com/admin/dns), turn on
   **HTTPS Certificates** (under *DNS*). Funnel also has to be allowed for the Pi; the first
   `tailscale funnel` command prints a link to do that if it isn't yet.
3. Publish it:

   ```bash
   ~/watchlist2streaming/deploy/funnel.sh on
   ```

   The script reads the port from the env file, warns if no site password is set, and runs
   `tailscale funnel --bg <port>`. The public address is printed. Funnel stays on across
   reboots.
4. To stop: `deploy/funnel.sh off`. To check: `deploy/funnel.sh status`.

It can take a few minutes after the first `on` until the address resolves everywhere.

What protects the page:

- The **site password** (`W2S_PASSWORD`) is asked once per browser before anything is shown.
- **Every profile has its own password.** Each person sees only the profile list until they
  unlock their own. Changing a password in *Settings → Profile* logs that profile out on all
  other devices.
- After 10 wrong passwords within 15 minutes, further attempts for that login are refused
  for a while. This also locks out the real person, so if that happens just wait.
- Login cookies are marked secure when the page is opened through HTTPS.

**Admin:** the first profile created is the admin (on older installs: the oldest profile). In
*Settings → Manage profiles* the admin can rename profiles, set a new password when one was
forgotten, give or take admin rights and delete profiles, but can't open other profiles. There is
always at least one admin.

Forgot a profile password? Ask the admin, or on the Pi:

```bash
cd ~/watchlist2streaming && python3 -m watchlist2streaming.web --data-dir data-lite --reset-password "Name"
```

It asks for the new password twice. Use the data folder from your install (`data-lite` in the
project folder unless you set `W2S_DATA_DIR`).

Deleting a profile: everyone can delete their own in *Settings → Profile → Delete profile* (asks for
the profile password). To delete one from the command line, e.g. when its password is forgotten:

```bash
cd ~/watchlist2streaming && python3 -m watchlist2streaming.web --data-dir data-lite --delete-profile "Name"
```

## Maintenance

```bash
journalctl -u watchlist2streaming -f
```

```bash
cd ~/watchlist2streaming && git fetch && git pull && sudo systemctl restart watchlist2streaming
```

The first refresh of about 150 films takes a minute or two on a Pi Zero. Letterboxd ratings (if turned on in *Settings → Watchlist*) are
read one film at a time afterwards, which takes another 2–3 minutes for 150 films; they are then
cached for a week. After that only new
films are looked up, plus anything older than 24 hours during the nightly refresh.
