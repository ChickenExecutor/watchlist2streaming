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

The script asks for an optional **TMDB API key**, which enables the TMDB data source. You can also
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
| `TMDB_API_KEY` | Free TMDB key. The TMDB data source only appears when this is set. |
| `W2S_REFRESH_HOUR` | Hour of the nightly refresh. It syncs from Letterboxd for profiles that enabled syncing, then updates availability. `-1` turns it off. |
| `W2S_WORKERS` | Parallel lookups (2 for a Zero, 4–6 for a Pi 3/4/5) |

Data lives in `data-lite/` inside the repository folder: one folder per profile plus a shared
cache, so a film on several watchlists is only looked up once.

## Access from outside your home: Tailscale

[Tailscale](https://tailscale.com) connects your devices privately without opening anything
to the internet.

1. On the Pi: `curl -fsSL https://tailscale.com/install.sh | sh`, then `sudo tailscale up` and
   open the link it prints to sign in.
2. Install the Tailscale app on your phone and sign in with the same account.
3. Open `http://<pi-name>:8080` (or the Pi's `100.x.y.z` address) from anywhere.

To give friends access, share the Pi from the Tailscale admin console (*Machines → … → Share*).
They need a free Tailscale account and the app. Tailscale runs on a Pi Zero W, but it adds
noticeable CPU load there.

If you'd rather expose the page publicly (port forwarding or a Cloudflare Tunnel), **set
`W2S_PASSWORD` first**.

## Maintenance

```bash
journalctl -u watchlist2streaming -f
```

```bash
cd ~/watchlist2streaming && git pull && sudo systemctl restart watchlist2streaming
```

The first refresh of about 150 films takes a minute or two on a Pi Zero. After that only new
films are looked up, plus anything older than 24 hours during the nightly refresh.
