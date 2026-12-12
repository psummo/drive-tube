# drive-tube

> [!WARNING]
> **For passengers only. Never for the driver.**
> drive-tube is meant to entertain passengers, for example children in the back seat or on a rear screen. The driver must never watch, operate or be distracted by it while the vehicle is moving. Using it is entirely at your own risk: the driver alone is responsible for driving safely and for complying with the traffic laws of their country, and any accident, injury, damage, fine or other consequence arising from the use of this tool is the sole responsibility of the driver. The authors and contributors accept no liability of any kind.
>
> drive-tube is an independent open-source project, provided "as is" without warranty of any kind (see [LICENSE](LICENSE)). It is not affiliated with, endorsed by or connected to Tesla, Google or YouTube. You are responsible for respecting YouTube's terms of service and the rights of content owners.

A lightweight YouTube player for in-car browsers (built for the Tesla browser), so that passengers can keep watching while the car is moving: those browsers block `<video>` and `<audio>` while driving. Besides YouTube it plays **live TV channels from M3U playlists** (free-to-air Italian channels by default), **RaiPlay**, and **Twitch** and **Kick** streams and videos.

drive-tube is a small Python server with no dependencies beyond the standard library (see [Code layout](#code-layout)). `yt-dlp` finds the YouTube stream and `ffmpeg` prepares it for the browser, which plays it on a canvas and through the Web Audio API, with no `<video>` or `<audio>` tags. Audio is the master clock and the video follows it.

Two video formats, selectable in the settings:
- **H.264** (default): the video arrives from YouTube as-is, with no re-encoding, and the browser decodes it with FFmpeg's decoder compiled to WebAssembly and draws it with WebGL. The same decoder also handles **H.265 (HEVC)**, 8 and 10 bit, for live channels, films in M3U lists and other sources that use it: the server reads the codec from the stream and tells the player, which prepares the right decoder. H.265 costs the device somewhat more (in a test at 720p: about 110 frames per second of decoding against 135 for H.264). Formats that are neither go to MJPEG automatically. It needs about 0.5–2 Mbit/s and almost no server CPU. It works over plain http. It requires a browser with WebAssembly SIMD (Chrome 91 or later; the Tesla browser has it).
- **MJPEG**: the server turns the video into JPEG frames. It needs far more bandwidth (tens of Mbit/s) but works everywhere. It is used automatically when a video has no H.264 format or the browser lacks WebAssembly SIMD.

In both modes the audio is MP3 decoded by the browser.

## Requirements
A Linux machine with:
- `python3` and `git`
- `ffmpeg` with `libmp3lame` (most builds include it)
- `yt-dlp`
- **Node.js 22 or later** (or Deno): yt-dlp needs a JavaScript runtime for YouTube, and the PO token provider (see below) needs Node 22+. If it's missing, the admin page can download it for you (no sudo needed)

## Easy setup (one script)
On a fresh Debian/Ubuntu or Fedora/RHEL/Amazon Linux machine, `setup.sh` does everything below for you: system packages (python3, git, ffmpeg), `yt-dlp`, Node.js 22 (user-local, no sudo), Deno, the clone of this repo, the admin password (asked once, stored in `~/.config/drive-tube/env` with mode 600, never in the code) and the systemd service.
```bash
curl -fsSL https://raw.githubusercontent.com/psummo/drive-tube/main/setup.sh -o setup.sh
bash setup.sh
```
Then open `http://YOUR-SERVER:8090/admin` (open the port in the firewall) and create your access codes. Running it again updates everything. Prefer to do it by hand? Follow the steps below.

## On an Android phone (Termux)
drive-tube can run on the phone itself: the Tesla joins the phone's hotspot and its browser opens the phone's address on that network. The phone reaches YouTube through the mobile network, whose addresses are shared by many real users, so YouTube is far less suspicious of them than of a cloud server, and no server or home connection is needed. Video travels YouTube → phone → car on the phone's data, as it would anyway with the hotspot.

It runs in **Termux** (install it from F-Droid, not from the Play Store, whose version is outdated):
```bash
curl -fsSL https://raw.githubusercontent.com/psummo/drive-tube/main/termux/setup.sh -o setup.sh
bash setup.sh
```
The script installs Python, ffmpeg, Node and yt-dlp (`yt-dlp[default]`, which includes the JavaScript challenge solver), downloads drive-tube, asks for the admin password and prepares automatic start. Then:
- start it with `bash ~/drive-tube/termux/start.sh` (stop: `termux/stop.sh`). It keeps the phone awake while running, restarts drive-tube if it stops and prints the addresses; open the one marked **HOTSPOT** in the Tesla browser (for example `http://192.168.43.1:8090/`). `localhost` would not work: in the car it means the car itself. The admin page shows the same addresses.
- set Termux's battery usage to *Unrestricted* in Android's settings, otherwise Android may close it in the background;
- optional: the **Termux:Boot** app starts drive-tube when the phone boots, and **Termux:Widget** adds a home-screen button.

On some phones the hotspot address changes from time to time: check it in the startup message or in the admin page. *Aggiorna yt-dlp* in the admin page uses `pip` on Termux, and the drive-tube update works as on a server.

## Installation
Install the dependencies with your distribution's package manager:

```bash
# Debian / Ubuntu
sudo apt update && sudo apt install -y python3 git ffmpeg curl

# Fedora / RHEL and derivatives
sudo dnf install -y python3 git ffmpeg curl
```
If your distribution doesn't ship `ffmpeg`, download a static Linux build and copy the binary to `/usr/local/bin`.

The `nodejs` package on Debian/Ubuntu is often too old. You don't have to install Node yourself: the PO token button in the admin page (see below) downloads the latest official LTS build into `~/.local/share/drive-tube/node` when it can't find Node 22+. drive-tube also finds a Node installed with nvm, fnm, volta, asdf or in `/usr/local`, even though the systemd service doesn't load your shell's `PATH`, and uses the newest one. If only Node is available (no Deno), drive-tube enables it for yt-dlp automatically (`--js-runtimes node:PATH`).

Install `yt-dlp` (standalone binary, no extra Python packages needed):
```bash
sudo curl -L https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp -o /usr/local/bin/yt-dlp
sudo chmod a+rx /usr/local/bin/yt-dlp
```
Later you can update it from the admin page (see below).

Download and run:
```bash
git clone https://github.com/psummo/drive-tube.git
cd drive-tube
YT_ADMIN='a-long-admin-password' python3 yt_mjpeg.py
```
The server listens on port **8090**: open `http://YOUR-SERVER:8090/`. If there is a firewall, open port 8090 for inbound traffic. To use another port: `YT_PORT=9000`.

## First setup: admin password and access codes
Nobody can use drive-tube without an **access code**: without one, every page redirects to the login. Codes are created, disabled and deleted from the **`/admin`** page, which is protected by the admin password in the `YT_ADMIN` environment variable. The password never lives in the code or on GitHub.

1. Start the server with `YT_ADMIN` set (see the systemd section below for a permanent setup).
2. Open `/admin`, log in with the password and create a code for yourself and one for each person you share the server with. Leave the code field empty to get a random 10-character code.
3. Open the app and enter your code. The browser remembers it.

Without `YT_ADMIN` the admin page stays off and explains how to enable it; without at least one code nobody can log in.

## Run as a service (systemd)
From the `drive-tube` folder, these commands create a service that runs as your user from the current path:
```bash
sudo tee /etc/systemd/system/drive-tube.service >/dev/null <<UNIT
[Unit]
Description=drive-tube
After=network.target

[Service]
User=$(whoami)
WorkingDirectory=$PWD
ExecStartPre=-$(command -v git) -C $PWD pull --ff-only
ExecStart=$(command -v python3) yt_mjpeg.py
Restart=always
StandardOutput=append:$HOME/yt.log
StandardError=append:$HOME/yt.log

[Install]
WantedBy=multi-user.target
UNIT
sudo systemctl daemon-reload && sudo systemctl enable --now drive-tube
```
Then add the admin password:
```bash
sudo systemctl edit drive-tube
```
and in the editor write:
```
[Service]
Environment=YT_ADMIN=a-long-admin-password
```
then `sudo systemctl restart drive-tube`.

Special characters in the password: in the shell, use single quotes (`YT_ADMIN='my!pass?'`), because bash interprets `!` even inside double quotes (`event not found`). In the systemd file `!` and `?` are fine as they are, but `%` must be written as `%%`, and a password with spaces needs double quotes around the whole assignment: `Environment="YT_ADMIN=my pass!"`.

The `ExecStartPre` line pulls the latest version every time the service starts. The log goes to `~/yt.log` and can also be read from the admin page. To stop or restart: `sudo systemctl stop|restart drive-tube`.

## Access, sessions and the admin page
- Each code has its own session (video, settings and ffmpeg are separate) and works on **one screen at a time**: opening it on another screen stops the first one, which shows a "Guarda qui" (watch here) button to take it back. Two screens with different videos need two codes. At most 10 sessions in total.
- Disabling or deleting a code immediately closes the sessions using it.
- After 8 wrong attempts from the same address within 10 minutes, login is blocked for a few minutes.
- Codes are stored in `~/.config/drive-tube/access.json`, readable only by your user.
- From the admin page you can see and close active sessions, check and install updates, restart the server, manage YouTube cookies and the PO token, update yt-dlp and read the log. The player itself has no update or log controls.
- **yt-dlp** (*Server* section) shows the installed and the latest version; the button downloads the latest stable release to `~/.local/bin/yt-dlp`, which from then on takes precedence over the system one. The same row shows the ffmpeg and JavaScript runtime versions.

Over plain http, codes and the admin password travel unencrypted. If you share the server, use HTTPS (see below).

## Privacy
drive-tube does not keep track of what people watch or search:
- the log never contains video ids, titles, searches or stream URLs (they are replaced by `<video>`, `<ricerca>`, `<url>` before writing), only technical events tagged with the access code's name;
- the admin page shows each session's code, mode and last activity, but not the video;
- nothing about videos is written to disk on the server. Recent searches, settings, *Continua a guardare* and *Ultimi visti* live in the viewer's own browser (cookies and `localStorage`).

## YouTube: cookies or PO token
From cloud server IPs, YouTube often asks for an anti-bot check. There are two ways to pass it, and they can be combined.

### Your account cookies (optional)
Export your youtube.com cookies in Netscape format and upload them from the admin page (*Cookie YouTube* section). Only the `youtube.com` cookies are kept (a full browser export also holds your mail, bank and other sites; everything else is discarded) and they are saved to `~/cookies.txt`, readable only by your user. **Carica senza account** (upload without account) also drops the account cookies (`SID`, `LOGIN_INFO`...) and keeps only the anonymous visitor ones: worth a try, but from a flagged IP YouTube usually wants a signed-in account. Prefer a secondary Google account: YouTube can suspend accounts used from servers. **Usa i cookie per** (use cookies for) chooses who uses them: *nessuno* (nobody), *solo admin* (admin only) or *tutti* (everyone). Whoever uses them acts with your account, and their home page also shows your subscriptions, "Watch later" and liked videos. If the file exists and you never made a choice, everyone uses it, as in older versions. Without cookies the home page shows only searches.

**Cookies from a real browser on the server.** *Prendi i cookie con un browser sul server* runs a real Chromium (Playwright) on the server: it opens YouTube, accepts the cookie consent banner, opens a video and saves the cookies it gets, including the HttpOnly ones that no web page can read, then tries a video with them and says whether YouTube accepts the requests. These are visitor cookies (no account), obtained from the server's own address. *Installa il browser* installs Playwright 1.56 and Chromium under `~/.local/share/drive-tube/browser` and `~/.cache/ms-playwright` (needs Node, about 300 MB); if Chromium does not start because of missing system libraries, the admin page shows the one-time command to run over SSH (`sudo node .../playwright/cli.js install-deps chromium`). Set *Usa i cookie per* to *tutti* so that the app uses them.

**Signing in to an account in the server's browser.** *Accedi con un account Google nel browser del server* opens Google's sign-in page in the server's Chromium and shows it in the admin page as a picture you can click on, with fields to type the email, the password and any verification code, plus Enter/Tab/Backspace. The password goes only to Google's page on the server: it is not stored and not logged. When you are signed in, *Ho fatto l'accesso: salva i cookie* saves the account's cookies for yt-dlp. The browser keeps its profile (`~/.local/share/drive-tube/browser/profile`, mode 700) and renews the cookies by itself every 6 hours and as soon as they turn out to be expired, first loading into the profile the latest values that yt-dlp rotated, so that browser and yt-dlp go on with the same session from the same address. *Rinnova ora i cookie dell'account* does it on demand. Use a secondary account (a Google account does not need a Gmail address). Google may refuse sign-ins from automated browsers; and over plain http the password travels unencrypted to the server, so prefer the HTTPS port if you have it.

**Making them last.** YouTube rotates the cookies of an active browser session: if you export them from the browser you normally use and keep using YouTube there, the copy on the server stops working soon after (subscriptions, "Watch later" and liked videos disappear from the home page, and the log shows `The playlist does not exist`). Export them from a private/incognito window instead: sign in to YouTube, export the cookies, upload them, then close that window without using it again. **Verifica i cookie** (check the cookies) in the admin page tells whether YouTube still recognises the account; new cookies are checked right after upload, and when the home page finds the personal playlists gone the admin page and the log say *cookie NON validi*. Video thumbnails are loaded by the browser straight from YouTube, so they show up whatever the state of the cookies.

### PO token, no account needed
The [bgutil-ytdlp-pot-provider](https://github.com/Brainicism/bgutil-ytdlp-pot-provider) plugin generates the "PO tokens" YouTube checks in real browsers. It has two parts: a yt-dlp plugin and a small local server (port 4416, bound to `127.0.0.1`) that needs **Node.js 22+**.

In the admin page, *PO token* section, **Installa / aggiorna plugin e server** (install / update plugin and server) does everything: it finds Node 22+ (or downloads it, see above), downloads the plugin to `~/.config/yt-dlp/plugins/`, clones the latest server release into `~/bgutil-ytdlp-pot-provider`, runs `npm ci` and `tsc` (a few minutes) and starts it. Progress is shown on the page. From then on drive-tube starts the server at every launch and restarts it if it stops. Press the same button again to update. **Solo il plugin** (plugin only) updates just the plugin.

To do it by hand instead:
```bash
git clone --single-branch --branch 2.0.2 https://github.com/Brainicism/bgutil-ytdlp-pot-provider.git ~/bgutil-ytdlp-pot-provider
cd ~/bgutil-ytdlp-pot-provider/server && npm ci && npx tsc
```
Or with Docker: `docker run --name bgutil-provider -d --init --restart unless-stopped -p 127.0.0.1:4416:4416 brainicism/bgutil-ytdlp-pot-provider` (drive-tube uses any server that answers on port 4416).

Then **Prova con un video** (test with a video) asks YouTube for a short video and shows whether the request passes and whether a token was generated. If YouTube still refuses, the server IP may be blocked: a PO token does not get around IP blocks.

If you share the server, the safest setup is PO token for everyone and cookies for nobody or admin only.

### When YouTube still says "Sign in to confirm you're not a bot"
That message usually means YouTube distrusts the server's IP address (cloud providers are flagged often), and a PO token alone does not fix it. The admin page's *Rete verso YouTube* (network to YouTube) section helps:
- **Trova una configurazione che funziona** (find a working setup) tries several combinations of YouTube player client (`tv`, `mweb`, `web_safari`, `web_embedded`, `android_vr`) and IPv4-only, and shows which pass. **Usa questa** (use this) saves one; it applies to every yt-dlp call (`--extractor-args youtube:player_client=...`, `-4`).
- **Automatic**: you no longer need to press the button. 45 seconds after start (and every 12 hours) drive-tube runs the same diagnosis by itself and remembers the combinations that pass. If the one in use does not pass, it switches to the first that does. The test downloads a real first piece (10 MB request with `Referer`, then the variants the chunk proxy would try), so a combination that passes can really be played. When YouTube refuses a stream (403) during playback, the player tries the other valid combinations one after the other instead of a fixed list. Nothing changes if no combination passes. The valid ones are shown next to *in uso* (in use) in the same section.
- **Proxy**: if nothing passes, route yt-dlp through a connection YouTube trusts, such as a SOCKS proxy on a home network (`socks5://host:port`, also `http://` and `https://`). The diagnosis uses the saved proxy too.
- Otherwise, cookies (above) for the admin only.

Settings are stored in `~/.config/drive-tube/access.json`.

## YouTube through your home connection (recommended)
YouTube distrusts the IP addresses of cloud servers: that is where the "Sign in to confirm you're not a bot" checks, the quickly expiring cookies and the slowed-down streams come from. The most effective fix is to send only the requests to YouTube out of your home connection, which YouTube sees as an ordinary user, while drive-tube itself stays on the server.

An always-on device at home (a Raspberry Pi, Home Assistant, a Mac or a Linux PC) opens an SSH tunnel to the server. The connection starts from home, so no router port has to be opened. On the server the tunnel appears as a SOCKS5 proxy on `127.0.0.1:1080`, reachable only from the server itself. yt-dlp and the stream download both use it: stream URLs only work from the address that requested them. If the tunnel drops (home offline, device off), drive-tube notices within 15 seconds and goes back to the server's own address on its own.

**1. On the server, once.** Let SSH notice dead tunnels quickly, so that a tunnel can reconnect right after a home internet hiccup:
```bash
printf 'ClientAliveInterval 30\nClientAliveCountMax 3\n' | sudo tee /etc/ssh/sshd_config.d/drive-tube-tunnel.conf
sudo systemctl reload ssh
```
The server's SSH port must be reachable from your home connection (on AWS: *Security group → Inbound rules*).

**2. At home: create the key.** Copy [`tunnel/home-tunnel.sh`](tunnel/home-tunnel.sh) to the home device and run it once with your server:
```bash
SERVER=admin@yourname.duckdns.org sh home-tunnel.sh
```
It creates a key next to the script and prints one line to add to `~/.ssh/authorized_keys` on the server. The line is restricted: that key can only open the tunnel on `127.0.0.1:1080`, with no shell and no other ports.

**3. At home: keep it running.** Run the same command again: it stays connected and reconnects by itself.
- *Home Assistant OS*: install the **Advanced SSH & Web Terminal** add-on. In its terminal run `mkdir -p /share/drive-tube && curl -fsSL https://raw.githubusercontent.com/psummo/drive-tube/main/tunnel/home-tunnel.sh -o /share/drive-tube/home-tunnel.sh`, then do step 2 there (`SERVER=... sh /share/drive-tube/home-tunnel.sh`). Finally add to the add-on's configuration
  ```yaml
  init_commands:
    - SERVER=admin@yourname.duckdns.org nohup sh /share/drive-tube/home-tunnel.sh > /share/drive-tube/tunnel.log 2>&1 &
  ```
  and restart the add-on. The tunnel uses a few MB of memory.
- *Raspberry Pi OS or another Linux*: a systemd service, for example `/etc/systemd/system/drive-tube-tunnel.service` with `Environment=SERVER=admin@yourname.duckdns.org`, `ExecStart=/bin/sh /home/pi/home-tunnel.sh`, `Restart=always`, `User=pi`, then `sudo systemctl enable --now drive-tube-tunnel`.

**4. In the admin page**, *Rete verso YouTube* section: set the proxy to `socks5://127.0.0.1:1080` and save. Next to it the page shows *proxy attivo* or *proxy NON raggiungibile*. **Trova una configurazione che funziona** now also checks that the stream downloads through the proxy.

Videos then travel home → server → car, so each viewer uses some of the home upload bandwidth (about 1–3 Mbit/s at 720p). With a home connection, cookies are often no longer needed.

## HTTPS (optional)
The app works over plain http; HTTPS protects access codes and the admin password on the network. The server enables it on a separate port (**8443**) when it finds a certificate in `~/yt-cert/fullchain.pem` and `~/yt-cert/privkey.pem`; port 8090 keeps working.

You need a domain name pointing to the machine (a free [DuckDNS](https://www.duckdns.org) name works). Get a free Let's Encrypt certificate with certbot:

1. Open inbound ports **80** (used by Let's Encrypt for verification) and **8443**. On AWS EC2: *Security group → Inbound rules*.
2. Install certbot:
   ```bash
   sudo apt install -y certbot   # Debian / Ubuntu
   sudo dnf install -y certbot   # Fedora / RHEL / Amazon Linux
   ```
3. From the `drive-tube` folder, set your domain and run:
   ```bash
   DOM=yourname.duckdns.org
   sudo certbot certonly --standalone -d $DOM --agree-tos --register-unsafely-without-email --non-interactive \
     --deploy-hook "install -D -m 600 -o $(whoami) /etc/letsencrypt/live/$DOM/fullchain.pem $HOME/yt-cert/fullchain.pem && install -D -m 600 -o $(whoami) /etc/letsencrypt/live/$DOM/privkey.pem $HOME/yt-cert/privkey.pem && systemctl restart drive-tube"
   ```
   The deploy hook copies the certificate where the server reads it and restarts the service. It runs again on every automatic renewal (about every 60 days), as long as port 80 stays open and the machine is on.
4. Open `https://yourname.duckdns.org:8443/`. The log shows `https://0.0.0.0:8443/`; if it says `https spento`, the certificate was not found.

Port and paths can be changed with `YT_HTTPS_PORT`, `YT_CERT` and `YT_KEY`.

## Behind a reverse proxy, at the root or under a sub-path
drive-tube works at the root of a domain (`https://tube.example.org/`) and under a sub-path (`https://example.org/drivetube/`), so several apps can share one domain and one certificate. At the root nothing needs to be configured. Under a sub-path the app needs to know its prefix, in one of two ways:

- **`X-Forwarded-Prefix` header** (recommended): the proxy sends it with every request and drive-tube adds the prefix to links, redirects and cookies by itself. Nothing to set in the app.
- **`YT_BASE_PATH=/drivetube`** in the service environment (`~/.config/drive-tube/env` or `Environment=` in the systemd unit): for proxies that can't add the header. It wins over the header.

The proxy may either strip the prefix or pass it through: both work. Cookies get `Path=/drivetube`, so they don't mix with the other apps on the same domain. Opening port 8090 directly keeps working as before.

Caddy:
```caddy
example.org {
    redir /drivetube /drivetube/
    handle_path /drivetube/* {
        reverse_proxy 127.0.0.1:8090 {
            header_up X-Forwarded-Prefix /drivetube
            flush_interval -1
        }
    }
}
```

nginx:
```nginx
location = /drivetube { return 301 /drivetube/; }
location /drivetube/ {
    proxy_pass http://127.0.0.1:8090/;
    proxy_set_header X-Forwarded-Prefix /drivetube;
    proxy_buffering off;
    proxy_read_timeout 1h;
}
```

Traefik: a `StripPrefix` middleware for `/drivetube` (it sets `X-Forwarded-Prefix` by itself).

Buffering off (`flush_interval -1`, `proxy_buffering off`) lets audio and video flow as they are produced.

## Home: live TV, YouTube, Twitch
After login, `/home` shows a tile for each section, plus *Riprendi* (resume) for whatever was playing. Above the tiles, two rows that scroll sideways: *Continua a guardare* (continue watching) with the YouTube videos left halfway, each with a red progress bar and the time left, opening at the second where you stopped, and *Ultimi visti* (last watched) with the TV channels and RaiPlay live channels watched for at least 10 seconds. The same rows are at the top of `/youtube` (when not searching) and `/live`. Opening a video of the list from anywhere else (`/watch?v=`) also resumes it. A video leaves the row when it is watched to the end (last 30 seconds or 95%); the rows keep the last 12 videos and 10 channels. All of it stays in the browser: the player writes the `yt_cont` cookie (id, second and duration of each video, saved every 5 seconds, when a link is tapped and when the page is left) and `tv_seen` (channel ids), while names and logos go to the browser's `localStorage` (`dt_names`), because in a cookie they would travel with every request. Nothing is written on the server. Each section has its own page, and a bar at the top of every page switches between them Tapping a link, a tile or a section of the bar (or sending a search) shows at once that the page is loading: a moving blue line at the top, the tapped item outlined and, after a moment, a spinner in the middle. Some pages take a few seconds on the server (Twitch/Kick live lists, YouTube, RaiPlay), and without it you could not tell whether the tap had been taken. The same indicator appears when leaving the player and on the search and channel pages; it goes away by itself when you come back with the browser's back button. On the section pages it also stays on while the page is still waiting for its own requests, for example while `/youtube` fetches the suggestions or Twitch/Kick check who is live, so a page that has arrived but is still empty does not look finished:
- **`/live`, TV in diretta**: channels from one or more M3U playlists, with their logos and a search box. The player's home button goes back to the channel list, and tapping the video shows the next channels of the same list, for quick zapping.
- **`/youtube`**: the YouTube home as before (search, recent searches, suggestions, subscriptions). Old `/home?q=...` links still work.
  The suggestion grid changes every time it is opened: it always uses the 2 latest recent searches plus 3 older ones picked at random, videos similar to the one playing, to one watched recently and to one watched further back on the same browser (ids kept in the `yt_seen` cookie, last 30), and, with the account, a random mix of newer and older subscriptions (last 100), watch later and liked videos, plus videos similar to a liked one and to one from the YouTube history picked at random. Videos already shown near the top in the last few openings move to the bottom.
- **`/raiplay`**: RaiPlay's home rows, the genres (Italian series, films, international series, programmes, documentaries, kids, teen, sport, music and theatre), search by programme name, a programme's seasons and episodes, and the RaiPlay live channels. The catalogue is read from raiplay.it's public JSON pages, the videos are played through yt-dlp. Tapping the video offers the next episodes of the same season. Much of RaiPlay is visible only from Italy (the player says so instead of showing RaiPlay's "not available" clip), and DRM-protected titles cannot be played.
- **`/twitch`** and **`/kick`**: *In diretta ora* (live now) lists the most watched live streams, filtered by language (Italian by default, or all languages; the choice is remembered) and by category: the most watched categories are shown as filters, *altre categorie* opens them all with their pictures. A stream opens straight in the player, and *+* adds the channel to your favourites. The lists come from the sites' own public APIs (Twitch's GraphQL, Kick's web API) and are refreshed every 90 seconds. You can also add the channels you follow (name or link); they are stored in a cookie of your browser. The page shows which are live, with a preview picture; a live channel opens straight in the player, an offline one shows its recent saved videos (VODs). Streams and videos come through yt-dlp. Kick sits behind Cloudflare, so yt-dlp has to present itself as a real browser, which needs `curl_cffi`: drive-tube downloads the official self-contained yt-dlp build (which includes it) to `~/.local/bin/yt-dlp-full` the first time you open Kick, or from the admin page (*Server*, *yt-dlp completo*). For the live lists drive-tube itself needs `curl_cffi` too: it downloads the ready-made packages (`curl_cffi`, `cffi`, `certifi`, `pycparser`) from PyPI, checks their checksums and unpacks them in `~/.local/share/drive-tube/pylib` (no pip, no sudo). It is used only for Kick and is updated together with yt-dlp. Cloudflare may still refuse requests from some cloud addresses.

### Live TV playlists
The playlists are managed in the admin page, section *TV in diretta (liste M3U)*: add any public M3U/M3U8 playlist by URL, remove it, reload it, or go back to the default. The defaults are:
- **TV italiane**: the Italian list of the [Free-TV/IPTV](https://github.com/Free-TV/IPTV) project (`playlists/playlist_italy.m3u8`), which collects only free, publicly available streams: Rai, Mediaset, La7, TV8, Nove, Rai News 24 and many local channels;
- **Canali in italiano**: the Italian-language list of [iptv-org](https://github.com/iptv-org/iptv) (`languages/ita.m3u`), which also holds the free Italian channels of Pluto TV, Samsung TV Plus and Rakuten TV, RSI (Switzerland) and San Marino RTV;
- **Bambini (mondo)** and **Notizie dal mondo**: iptv-org's kids and news categories, from every country.

Lists that become defaults in a later version are added once to an existing setup; a default you remove stays removed. Lists can also hold films and episodes: an entry with a real duration in `#EXTINF` or pointing to a video file (`.mp4`, `.mkv`...) plays as a video with a seek bar instead of as a live channel (marked ▶ in the list; the duration is read with ffprobe when the list does not give it), and the list's groups (`group-title`, for example "Film" or "Serie TV") become filters on the page. Lists are downloaded by the server, kept in memory and refreshed every 6 hours; `#EXTVLCOPT` user agent/referrer lines and Kodi-style `url|Referer=...` headers are honoured. Only `http`/`https` streams are played.

Channels marked **Ⓖ** (Free-TV) or **[Geo-blocked]** (iptv-org) in the list are geo-blocked: they only play from an Italian IP address. The live page lists them separately. From a server abroad (for example AWS Stockholm) they usually fail with *probabilmente trasmesso solo in Italia*; the channels without Ⓖ (for example the Rai 1/2/3 streams of the default list) work from anywhere. To watch the Ⓖ channels, run drive-tube on a machine in Italy (an EC2 in the Milan region `eu-south-1`, a home server, or an Android phone with Termux).

How it plays: for an HLS playlist with several qualities the server picks the highest up to the resolution set in the settings (720p by default; H.264 when the browser decodes it), with the separate audio track if there is one, and hands the URLs straight to ffmpeg (no yt-dlp, no chunk proxy). A live stream has no seek bar; if the connection drops, ffmpeg restarts from the current moment and the picture carries on. Netflix, Prime Video and similar services are not supported: their streams are DRM-protected.

## Player settings
The gear icon (top left) opens the settings: video format (H.264 or MJPEG), resolution, frame rate and JPEG quality (these two for MJPEG only), audio quality, audio buffer, the double-tap jump and the diagnostics panel. In H.264 the resolution is the one you choose, up to 1080p (the most YouTube offers in H.264); 1080p needs about twice the bandwidth and more decoding work in the browser. **Salva e applica** (save and apply) stores them in **browser cookies**: there is no configuration file on the server. Changing only the diagnostics panel or the double-tap jump applies at once without reloading the page, so a problem in progress stays there to be observed; the other settings reload the player. **Risincronizza audio e video** (resync), in the same panel, restarts the stream from the current position without reloading the page. Without cookies the defaults in the code apply (`SETTINGS` in `drivetube/config.py`). Recent searches are stored in a cookie too.

Tapping the video shows the suggestions, the home button, the picture-fit and full-screen buttons and a pause button in the middle; they hide after 5 seconds. While paused they stay visible.

Gestures on the video (not on live streams):
- **Double tap on the right** goes forward, **on the left** goes back, by 10 seconds (20 or 30 with *Doppio tocco* in the settings). Each further quick tap adds the same again (three taps = 20 s); the jump happens when you stop tapping, with the total shown on screen.
- **Touch and hold** fast-forwards: the amount grows faster the longer you hold (about half a minute in 2.5 s, a minute in 3 s, several minutes in 6-7 s), shown as `+time → arrival`; the jump happens when you let go. Moving the finger before the hold starts cancels it.
- In H.264, a jump forward that lands inside what has already arrived (up to about two minutes ahead) plays on at once from the buffer, without asking the server again: the decoder restarts from the nearest keyframe and the sound from the already received MP3, which is kept compressed for the same two minutes. Jumps back, or beyond the buffer, reload from the server as before. The same applies to taps on the progress bar.

With *Diagnostica* set to *Visibile* in the settings (hidden by default), a panel at the top left shows, in H.264 mode, how many seconds are buffered and the live frame rate: `28 fps (video 30)` means 28 frames shown in the last second out of the 30 the video has; `saltati N` (skipped) counts frames dropped because the decoder fell behind. On a slow connection the player adapts: every time it has to stop for loading, it waits for a longer buffer before carrying on (4, 12, 20, 28, then 30 seconds) and the next videos start with a bigger margin too. Frames are decoded a little ahead and shown on the screen refresh, following a smoothed copy of the audio clock, so they come out at even intervals. If the browser keeps the audio switched off (some only allow it after a tap), the player notices within a few seconds and asks for a tap on the screen, then carries on from the same point with sound. If the browser throttles its screen refresh (the tab goes to the background, or the screen slows down), the video keeps advancing from the internal timer instead of freezing while the audio clock runs on. On a device that cannot decode the video fast enough, the picture no longer freezes: it plays as fast as the device allows and, if it falls too far behind the sound, it resynchronises by jumping to the current position. If that happens often, choosing 480p in the settings decodes faster. The same line ends with the audio state (`audio running 96KB 12blk 12prog`: browser audio state, MP3 received, blocks decoded and scheduled), and audio events are also written to the server log as `player: ...` lines, so a playback problem on the car can be diagnosed from the admin page.

## Updates
- **From the admin page**, *Server* section: the update button compares the version with `main`; installing downloads the latest version from GitHub, checks the syntax of every file, moves the current `yt_mjpeg.py` and `drivetube/` to `.backup/` and restarts the server.
- **By hand**: `cd drive-tube && git pull`, then restart the service. If you had updated from the admin page, the folder no longer matches git: run `git fetch origin && git reset --hard origin/main` instead.
- **From 14.x to 15.0**: the 14.x updater only downloads `yt_mjpeg.py`. When the new `yt_mjpeg.py` starts and finds no `drivetube/` folder next to it, it downloads it from GitHub once, so updating from the admin page works. On a git checkout, running `git fetch origin && git reset --hard origin/main` and restarting the service is cleaner.

## Releases
Releases are published with a `vX.Y` tag: GitHub Actions checks the syntax and creates the release with a `drive-tube-vX.Y.tar.gz` archive (`yt_mjpeg.py`, `drivetube/`, README, LICENSE, `setup.sh`).

## Test pages
Available after login:
- `/test`: which features the browser offers (WebCodecs, WebAssembly, WebGL, image formats).
- `/wasmtest`: downloads a few seconds of the current video in H.264, measures how many frames per second the browser can decode and plays it in real time.
- `/frametest`: loads youtube.com and the embeddable player in frames inside drive-tube and tries to read their cookies, to show what the browser allows (YouTube refuses to be framed and cross-site cookies are never readable).
- `/keytest`: shows every event the browser receives from touches (press length, long press), keys (including media and volume keys), the scroll wheel, game controllers and the Media Session API (the system's "now playing" card and its next/previous/pause buttons). Each event is also written to the server log as `keytest: ...`, so a test in the car can be read later from the admin page. Use it to find out which steering-wheel buttons reach a web page.

## Code layout
`yt_mjpeg.py` is only the entry point (the systemd service runs it) and holds the version number. The server is the `drivetube/` package; the frontend is in `drivetube/web/`.

| Module | What it does |
|---|---|
| `drivetube/youtube.py` | **Getting data from YouTube** through yt-dlp: search, channels, personal feed, suggestions, a video's information and its stream URLs. It knows nothing about ffmpeg or the player, so it can be reused on its own. |
| `drivetube/media.py` | **ffmpeg**: the command line, the FIFO queues, reading MJPEG frames, demuxing H.264 from MPEG-TS, MP3 audio. It knows nothing about YouTube: it gets ready-made URLs. |
| `drivetube/live.py` | **Live TV**: M3U playlists (configured in admin, cached), channel parsing and the choice of the HLS variant handed to ffmpeg. |
| `drivetube/raiplay.py` | **RaiPlay** catalogue from raiplay.it's JSON pages: home, genres, search, programmes, episodes, live channels. |
| `drivetube/streamers.py` | **Twitch and Kick** through yt-dlp: favourites, who is live, saved videos, stream URLs (one class per platform). |
| `drivetube/explore.py` | Live streams available now on Twitch and Kick, by language and category, and the top categories. |
| `drivetube/generic.py` | yt-dlp for sites other than YouTube: stream URLs, information and readable error messages (geo-blocking, DRM, offline). |
| `drivetube/recent.py` | The *Continua a guardare* and *Ultimi visti* rows, drawn from the browser's `yt_cont` and `tv_seen` cookies. |
| `drivetube/sources.py` | Turns what follows `/watch?v=` into something to play: a YouTube id, `tv.<list>.<channel>`, `rai.<video>`, `rail.<channel>`, `tw.<channel>`, `twv.<video>`, `k.<channel>` or `kv.<channel>~<video>`. |
| `drivetube/chunkproxy.py` | Local proxy that downloads any HTTP URL in 10 MB pieces and resumes dropped connections. |
| `drivetube/basepath.py` | Serving under a sub-path behind a reverse proxy: prefix from `YT_BASE_PATH` or `X-Forwarded-Prefix`, added to links, redirects and cookie paths. |
| `drivetube/player.py` | Playback for each browser session: ties `youtube`, `live`, `raiplay` and `streamers` to `media`, handles start, restarts after errors or 403, pause and cleanup. |
| `drivetube/server.py` | HTTP server: pages, player API, admin page, start-up. |
| `drivetube/context.py` | Per-browser sessions, thread context and the privacy-aware log. |
| `drivetube/access.py`, `settings.py` | Access codes and admin password; player settings and recent searches in browser cookies. |
| `drivetube/tools.py`, `potoken.py` | yt-dlp and Node.js versions and updates; PO token provider and the network diagnosis. |
| `drivetube/update.py` | Update from the admin page. |
| `drivetube/config.py` | Version, port, paths and default settings. |
| `drivetube/web/` | **Frontend**: the player (`player.html`, with its CSS and JavaScript), home, search, channel, login, admin and test pages, and the H.264 decoder (`h264.wasm`). |

For example, a script that only needs YouTube search can do:
```python
import sys; sys.path.insert(0, "/path/to/drive-tube")
from drivetube.youtube import search_yt, video_info
print(search_yt("lofi"))
```
(`search_yt` and the other list functions read the access cookie settings for the current browser session; outside a session they run without cookies.)

## Repository contents
| File | What it is for |
|---|---|
| `yt_mjpeg.py` | Entry point and version number. |
| `drivetube/` | The app: backend modules and, in `web/`, the frontend (see [Code layout](#code-layout)). |
| `termux/` | Install, start and stop scripts for running drive-tube on an Android phone with Termux. |
| `tunnel/home-tunnel.sh` | Tunnel from a device at home, so that YouTube sees your home connection (see [YouTube through your home connection](#youtube-through-your-home-connection-recommended)). |
| `setup.sh` | One-script install (see [Easy setup](#easy-setup-one-script)). |
| `README.md` | This guide. |
| `LICENSE` | MIT license, with the passengers-only notice. |
| `wasm/h264dec.c` | Source of the H.264/H.265 decoder that runs in the browser: a thin C wrapper around FFmpeg's decoders. |
| `wasm/build.sh` | Script that rebuilds the decoder from FFmpeg's sources and copies it to `drivetube/web/h264.wasm`. |
| `.github/workflows/release.yml` | Publishes a GitHub release archive when a `vX.Y` tag is pushed. |

**You do not need the `wasm/` folder to use or host drive-tube.** The compiled decoder is already in `drivetube/web/h264.wasm` (served compressed to the browser as `/h264.wasm`). The folder is in the repository only so the decoder can be audited and rebuilt. Do this only if you want to change or update the decoder: `wasm/build.sh` needs clang/lld (15 or later), cmake, ninja, make, git and python3, downloads FFmpeg n7.1 and works in `wasm/.build/` (ignored by git).

## Changelog

### 15.41
- **A stream that YouTube cuts with 403 halfway no longer freezes the screen for minutes.** When YouTube accepts the first piece of a stream and then refuses the rest from this address (seen with the `visionos` client of yt-dlp's default set, which does not use a PO token), ffmpeg used to retry the same URL after 1, 3, 7, 15... seconds, up to 2 minutes. It now gives up after about a second, so drive-tube immediately gets fresh URLs and then moves on to the other clients.

### 15.40
- **PO token ready from the first video after a restart from the admin page.** The restart replaces the drive-tube process, but the PO token server it had started stayed alive, writing its log into a pipe nobody read any more: it still answered the health check, so the new drive-tube did not start its own, and it died at its first token request (broken pipe). The first streams went out without a token (`pot=no`) until the supervisor restarted it 20–60 s later. Now the server is stopped before the restart, and before asking YouTube for a video's streams drive-tube starts the PO token server if it is installed but not answering, waiting up to 10 seconds for it.
- The harmless `Could not listen on [::1]:4416` line (no IPv6 on the machine; the server listens on 127.0.0.1) no longer appears in the log.

### 15.39
- **Videos start with the YouTube client that worked last time.** When YouTube refuses the normal configuration and a fallback client (for example `web_embedded`) gets the stream going, drive-tube remembers it (in `access.json`, for 12 hours) and the next videos, in any session and after a restart, start from it. Before, every video started again from the normal configuration and went through the whole chain of 403s and client changes, 5–7 s of yt-dlp per attempt, almost a minute before the picture. If the remembered client stops working (403 or yt-dlp error), drive-tube forgets it and goes straight back to the normal configuration; when the normal configuration works again it is remembered instead. Saving the YouTube network in the admin page also clears it. The log says `i prossimi video partono da ...` and `parto da ... (l'ultima che ha funzionato)`.

### 15.38
- **Sound no longer ahead of the picture with the fallback YouTube clients.** When YouTube refuses the default formats (403) and drive-tube falls back to clients that give an HLS stream (mweb, web_embedded), that stream's timestamps start at about 1.4 s instead of 0, and the segments refused with 403 that ffmpeg skips leave a hole. The player places the audio by byte count and the video by timestamp, so the sound ran ahead (1.4 s in a test, 9.4 s with four missing segments), and *Risincronizza* could not help. ffmpeg now pads the audio with silence up to the video's timestamps and across every hole, so the two stay aligned.
- **Audio no longer runs ahead after the audio stream reconnects.** On a slow upload (server at home), the player sometimes reconnects the audio stream when no sound has arrived after a few seconds. The server used to carry on from where its queue had got to, so everything the first connection had already sent, still sitting in network and proxy buffers, was lost, while the player placed the new audio at the start again: from then on the sound was ahead of the picture by that amount. Now the player says how far it got, the server sends that stretch again from the last ~4 MB it sent and tells the player where the stream resumes, and an older audio connection stops taking data from the queue.
- **The sync row in *Diagnostica* tells the truth**: it used to compare the audio clock with the frame on screen, and the video follows exactly that clock, so it said `ok` almost always. It now also says when there is no audio scheduled (`audio senza dati`), how many times the audio was realigned, and the audio output latency, which the video now follows as well.
- The messages after 12–25 seconds without video no longer point at cookies, which they never checked: they say whether the server already has the video and the connection to the screen is slow, or it is still waiting for YouTube. Real YouTube errors still come from the server as before.

### 15.37
- **Works under a sub-path behind a reverse proxy**: one domain can host several apps (`https://example.org/drivetube/`, `https://example.org/other-app/`). The prefix comes from the proxy's `X-Forwarded-Prefix` header or from `YT_BASE_PATH`; links, redirects and cookie paths get it, and requests are accepted with or without it. At the root nothing changes. See [Behind a reverse proxy](#behind-a-reverse-proxy-at-the-root-or-under-a-sub-path).

### 15.36
- **1080p works in H.264**: the resolution setting offered 1080p, but H.264 silently capped it at 720p, so choosing it changed nothing. Now the choice is respected for YouTube, TV lists, RaiPlay, Twitch and Kick (YouTube H.264 stops at 1080p; the default stays 720p). MJPEG is unchanged. If a video has no H.264 stream at the chosen height, the next lower one is used.

### 15.35
- **Log of how long yt-dlp takes to get the stream URLs**: a slow start was impossible to place (PO token, JavaScript challenge, a 403 followed by fallback clients?). Now each attempt writes `yt-dlp stream: 7.2 s (client mweb, ok)`, so a fallback after a 403 shows up as several lines and each one has its own time.

### 15.34
- **The diagnosis now tests the stream the way the player downloads it**: before, it fetched only the first 64 KB of a 360p stream without a `Referer`, while the player asks for 10 MB pieces with one. So the diagnosis could say *OK* for a combination whose real playback then got a 403 on every try (seen on a home server: all clients "OK", every video 403 at 0:00). Now it takes the same 720p H.264 format as the player and downloads a real first piece, video and audio, through the same chunk proxy.
- **The chunk proxy adapts when the first piece gets a 403**: it retries the same URL without the `Referer`, then with 1 MB and 256 KB pieces, and keeps the first variant that works for that stream. The log says which one passed (`stream youtube: 403 con Referer, pezzi da 10 MB, passa senza Referer, pezzi da 1 MB (...)`). If none passes, the URL itself is refused and the line shows what it is made of, without any personal data: client (`c=`), format (`itag`), whether it carries a PO token, and whether it was issued to an IPv4 or IPv6 address (`client=MWEB itag=18 pot=si ip=v4`). A diagnosis that passes only with a variant reports it next to *stream: scaricabile*.

### 15.33
- **Automatic YouTube network setup**: before, you had to press *Trova una configurazione che funziona* and then *Usa questa* by hand, and after a 403 the player went through a fixed list of clients (`tv`, `web_safari`, `mweb`, `android_vr`) even when some of them could never work from your IP, with the same IPv4 setting for all. Now the diagnosis runs by itself 45 seconds after start and every 12 hours, saves the combinations (client + IPv4) whose stream really downloads, switches to the first valid one if the one in use fails, and after a 403 the player tries only the valid combinations, one after the other. The fixed list is still used until the first diagnosis has run. The admin page shows the valid combinations next to *in uso*.

### 15.32
- **Continua a guardare and Ultimi visti**: a sideways-scrolling row at the top of `/home` and `/youtube` with the YouTube videos left halfway (progress bar, time left, opens at the second where you stopped; `/watch?v=` of one of them resumes it too), and a row on `/home` and `/live` with the last TV channels and RaiPlay live channels watched for at least 10 seconds. The player saves the position in the `yt_cont` cookie every 5 seconds, on any tapped link and when the page is left; channels go to `tv_seen`, names and logos to `localStorage`. Finished videos leave the row. Nothing is stored on the server.

### 15.31
- **More varied suggestions on `/youtube`**: the grid used to show nearly the same videos every time, always the first few of each list. Now each opening picks at random: the 2 latest recent searches plus 3 older ones, part of the results of each search, a random mix of new and older subscriptions (the feed is fetched 100 deep instead of 45), watch later and liked videos (up to 60 and 150), and videos similar to a random liked video and to a random one from the YouTube history (with the account). Without the account the browser remembers the last 30 watched videos (ids only, `yt_seen` cookie) and suggests videos similar to a recent one and to an older one. The order of the sources changes each time (videos similar to the one playing stay first), and videos already shown near the top in the previous openings go to the bottom.

### 15.30
- **The loading indicator also covers requests the page makes after it has arrived**: on the section pages (TV, YouTube, RaiPlay, Twitch, Kick) the top line and the spinner stay on while any of the page's own requests is still open, for example while `/youtube` fetches the suggestions (`/home/more`) or Twitch/Kick check which favourites are live. Before, YouTube could look finished but empty while the suggestions were still loading. Not on the player, which keeps requests open all the time. A request that must not turn it on (a periodic check, say) passes `{dtQuiet:true}` to `fetch`.

### 15.29
- **Loading indicator when changing page**: switching between sections (TV, YouTube, RaiPlay, Twitch, Kick), opening a channel, a programme or a video, or sending a search used to show nothing until the next page arrived, so you could not tell whether the tap had been taken. Now a blue line runs along the top at once, the tapped item is outlined and after a moment a spinner appears in the middle. It also covers the player's home button and next items, the search and channel pages, and disappears when coming back with the back button.

### 15.28
- **Audio ahead of the picture after a network drop, fixed**: when the stream broke with the audio behind the video, ffmpeg restarted from the video position and the missing stretch of audio was simply lost, so from then on the sound ran ahead of the picture until the page was reloaded. Now it restarts from the audio position and drops the video already sent (by timestamp in H.264, by frame count in MJPEG). The log line shows both positions: `riparto da S (video a V, audio a A)`.
- On the player, an audio block that fails to decode leaves a gap instead of moving all the following sound earlier.
- The diagnostics panel (and the double-tap jump) can be switched on without reloading the page, and the settings panel has a **Risincronizza audio e video** button.

### 15.27
- **Forward jumps inside the buffer** (double tap, touch and hold, progress bar) no longer reload: in H.264 the player keeps about two minutes of video and of compressed audio ahead and jumps there directly, restarting the decoder from the nearest keyframe. Audio is now decoded only for the next few seconds and kept compressed beyond that.

### 15.26
- **Gestures on the video**: double tap right/left to jump 10 s forward/back (20 or 30 in the settings, more taps add up), touch and hold to fast-forward with a growing step, the target shown on screen. No double-tap zoom or long-press menu on the video anymore.
- Changing only the diagnostics panel or the double-tap jump no longer reopens the stream.

### 15.25
- **Play/pause react at once**: the player used to wait for the server's answer before pausing or resuming, which on the car's mobile connection (or with the browser busy decoding) could take seconds. Now it pauses/resumes immediately and tells the server in the background, with the wanted state (not a toggle) so the two cannot drift apart if a request is retried.

### 15.24
- The Internet Archive section is gone.
- **More default live TV lists**: besides the free Italian channels of Free-TV, iptv-org's Italian-language list (with the free Pluto TV, Samsung TV Plus and Rakuten TV channels for Italy), kids and world news. They are added once to existing setups; iptv-org's `[Geo-blocked]` channels are listed apart like Free-TV's Ⓖ ones.

### 15.23
- **H.265 (HEVC)** decoded in the browser too, 8 and 10 bit: the WebAssembly decoder now includes FFmpeg's HEVC decoder, and the server tells the player which codec the stream uses. HLS playlists prefer H.264 and fall back to H.265.
- **Archivio**: public-domain films, cartoons and classic TV from the Internet Archive, with shelves, search, episodes and seeking.
- **Films and episodes in M3U lists** play with a seek bar, and the lists' groups become filters.

### 15.22
- **403 from YouTube, fixed fallback**: when YouTube refused the stream, the fallback clients failed one after the other (`web_safari` offers only combined video+audio HLS streams, which the H.264 format choice did not accept; `android_vr` was skipped because it does not take cookies) and the player kept spinning without a message. Now combined streams are accepted (HLS playlists go straight to ffmpeg), `android_vr` runs without cookies, and if every client fails the player says so. The fallback client no longer carries over to the next video.
- **Faster seeks and reloads**: the stream URLs of the current video are reused for 20 minutes instead of running yt-dlp (several seconds) at every seek or page reload; after a 403 they are fetched again at once.
- Problem reports also show the PO token server, the last cookie check and how old the stream URLs are.

### 15.21
- **Twitch and Kick: live streams available now**, the most watched first, with filters for language (Italian or all) and the most watched categories, plus a page with all categories. Channels can be added to the favourites straight from the list.

### 15.20
- **RaiPlay** section: home rows, genres, search, programmes with seasons and episodes, RaiPlay live channels; next episodes offered in the player; clear messages for geo-blocked and DRM-protected titles.
- **Kick** section, like Twitch: favourite channels, live status with preview, live streams and saved videos. The self-contained yt-dlp build needed by Kick installs by itself on first use, or from the admin page.

### 15.19
- **New home with three sections**: live TV, YouTube and Twitch, each on its own page (`/live`, `/youtube`, `/twitch`) with a bar to switch between them and a *Riprendi* tile for what was playing. The YouTube home moved to `/youtube`; old links redirect.
- **Live TV from M3U playlists**, more than one if you like, managed from the admin page. Default: the free Italian channels of Free-TV/IPTV. Geo-blocked channels (Ⓖ) are listed apart and, when they refuse the connection, the player says they are probably visible only from Italy. Qualities above 720p are skipped, the next channels of the list are offered for zapping, and a dropped live stream resumes without the picture going back in time.
- **Twitch**: favourite channels kept in the browser, live status with preview, live streams and saved videos (VODs, with seeking) in the player.

### 15.18
- The status line at the top of the player is gone by default. *Diagnostica* in the player settings turns on a tidy panel at the top left with separate rows for video, server, sync and audio. The same status is always included in *Segnala un problema* reports.

### 15.17
- **Faster home page**: the page now arrives as soon as the search you typed is ready, and the mixed grid (recent searches, suggestions, personal feed, channels) is prepared in the background at the same time and fills in right after, instead of the page waiting for a dozen yt-dlp runs in two rounds. Lists already loaded are shown at once even when older than 10 minutes and refreshed in the background for next time; identical requests at the same moment share one yt-dlp run; subscriptions take one run instead of three. In a test with a 2-second yt-dlp and an empty cache, the page appears after 2.1 s instead of 4.6 s. The log shows how long the page and the suggestions took.
- The visitor-cookie button no longer replaces account cookies.

### 15.16
- **Google sign-in in the server's browser**: from the admin page you can sign in to a (secondary) Google account inside the server's Chromium, seeing its screen and clicking/typing into it. The account's cookies are then saved for yt-dlp and renewed automatically every 6 hours and whenever they expire, by the same browser profile and from the same address as yt-dlp, carrying over the cookies yt-dlp rotated. The password is never stored or logged.

### 15.15
- Browser cookies run in the background and the admin page shows each step as it happens (Chromium started, YouTube opened, consent accepted, video opened, cookies saved, video test) with the result next to the button. Reloading the page does not stop it, and a second click while it runs does not start another one.

### 15.14
- Browser cookies: when Chromium cannot start, the admin page now shows Playwright's full reason instead of only its first line, and for missing system libraries it gives the exact one-time command to run over SSH.

### 15.13
- **Cookies from a browser on the server**: the admin page can install Playwright and Chromium and use them to open YouTube, accept the consent banner, open a video and save the resulting cookies (visitor, no account, including HttpOnly ones), then test a video with them. A web page inside drive-tube cannot do this (`/frametest` shows why), a real browser on the server can.

### 15.12
- `/frametest` page (linked from `/test`): YouTube inside drive-tube in a frame, and an attempt to read its cookies, to check on the car what the browser allows.

### 15.11
- **Android (Termux)**: drive-tube runs on a phone, with the Tesla on the phone's hotspot (see [On an Android phone](#on-an-android-phone-termux)). `termux/setup.sh` installs everything and sets up automatic start, `termux/start.sh` keeps the phone awake, restarts drive-tube if it stops and prints the address to open in the car. The ffmpeg exchange files go to the system's temporary folder instead of `/tmp`, which Android does not have; on Termux the yt-dlp update uses `pip` and Node comes from Termux's packages. The server prints its addresses at start, with the hotspot one marked, and the admin page lists them too.

### 15.10
- **Cookies no longer overwritten by parallel yt-dlp runs**: yt-dlp rewrites its cookie file when it finishes, with the values YouTube has rotated. drive-tube runs several yt-dlp at once (search, the personal feed lists, video info), and each one wrote back the cookies it had read at the start, so a fresh rotation was often replaced by an older value; Google may close a session when a rotated-out cookie is used again. Now every yt-dlp works on its own private copy and only the cookies it actually changed are merged back into `~/cookies.txt`, one at a time under a lock (atomic write, mode 600). In a simulation with 6 parallel runs per home page, the file used to miss the latest rotation in most rounds; now only when two runs rotate at the same moment.

### 15.9
- **YouTube through your home connection**: the stream download now works through a SOCKS5 proxy too (before, only http proxies), so an SSH tunnel from a device at home (`tunnel/home-tunnel.sh`, see [YouTube through your home connection](#youtube-through-your-home-connection-recommended)) makes all YouTube traffic leave from the home IP instead of the datacenter's. If the proxy stops answering, drive-tube goes back to the server's own address within 15 seconds and says so in the log; the admin page shows whether the proxy is up, and the network diagnosis tests the stream through it.

### 15.8
- **Cookie check**: *Verifica i cookie* in the admin page tells whether YouTube still recognises the account behind the cookies (it reads "Watch later", which exists only for a signed-in user). New cookies are checked right after upload, and when the home page gets "The playlist does not exist" for the personal playlists the admin page shows *NON validi* and the log says so plainly. The admin page also explains how to export cookies so that YouTube does not rotate them away.

### 15.7
- **Segnala un problema**: in the player's settings panel (gear icon) a button, with an optional note, saves a report on the server: the session's state (format, position, ffmpeg, errors, server speed), the browser's state (screen, network, what is on screen, audio, buffered video) and the last log lines of the player, of the session and of the server, already stripped of personal data. Reports are listed in the admin page (*Segnalazioni*) to open, download or delete; the latest 50 are kept in `~/.config/drive-tube/reports/`.
- Clearer log when YouTube slows the stream down (the usual cause of endless loading that a page reload does not fix, typically solved by updating yt-dlp): the download proxy logs `stream youtube LENTO: N KB/s` for slow pieces, and yt-dlp warnings are logged even when it succeeds.

### 15.6
- `/keytest` test I: like H, but the silent `<audio>` really lasts 10 minutes (H looped a 2-second clip, which the car may see as a track that keeps restarting and buffering); duration and position come from the audio itself.

### 15.5
- `/keytest` test H: turns the page into a full media source (silent `<audio>`, tone, title, artwork, moving position, every command) to check whether play/pause and next/previous from the car's media card and steering wheel reach the page while the "video limited" message is shown (it sits at the top and does not cover the browser's centre).

### 15.4
- Findings from `/keytest` in the car: the Tesla media card shows a page's Media Session (title, artwork) only after the page has played an `<audio>` element, and that same `<audio>` triggers the "video limited" message, which then stays until the page is reloaded. Media Session alone (with or without Web Audio, duration/position or extra commands) neither blocks nor appears in the card. Canvas drawing is never blocked. So drive-tube keeps away from media elements and does not use the Media Session.
- The player's `?ms=1` test now works like test E: title, thumbnail, real duration and position updated every second, and the media card commands wired to the player (play/pause/stop, seek to, ±10 s). Still off unless `?ms=1` is given.

### 15.3
- `/keytest`: three more tests to find what made the first version of the page trigger "video limited" while the reworked one does not: E repeats the first page's test exactly, F adds only duration/position (`setPositionState`) to the plain Media Session, G adds only the seek-to and skip-ad commands.

### 15.2
- `/keytest` reworked after the first test in the car: the log is always visible on the right, with the last event in large type. A canvas animation shows whether canvas drawing keeps going while the Tesla shows its "video limited" message. The Media Session check is split into four tests (Media Session only, Web Audio tone only, both, silent `<audio>` plus Media Session) to find what triggers the message. A fifth test opens the real player with `?ms=1`, which turns on the Media Session (title and thumbnail) for that test only.
- Finding so far: on the Tesla, setting the Media Session triggers "video limited to audio only" even without any `<audio>` or `<video>` element, so the player never uses it unless `?ms=1` is given.

### 15.1
- New `/keytest` page (linked from `/test`) to find out which car controls reach the browser: touches and long presses, keys, steering-wheel scroll wheel, controllers, and the Media Session API in two variants (Web Audio only, as drive-tube plays, and with a silent `<audio>` element).

### 15.0
- **Code split into modules**: the single 5,400-line file is now the `drivetube/` package. Getting data from YouTube (`youtube.py`) is separate from ffmpeg (`media.py`), the local download proxy and the player logic, and the frontend (HTML, CSS, JavaScript and the WebAssembly decoder) lives in `drivetube/web/` as plain files. `yt_mjpeg.py` stays the entry point, so the systemd service does not change. No change in behaviour: the same end-to-end test (playback in H.264 and MJPEG, audio, search, channels, suggestions, admin) passes before and after.
- The admin page update now downloads the whole package, checks every file and keeps the previous version in `.backup/`. Updating from 14.x works too (see [Updates](#updates)).

### 14.16
- **Picture fit**: a new button over the video switches between *Adatta* (whole picture, black bars), *Riempi* (fills the screen, crops the edges) and *Stira* (fills the screen, stretched). The choice is remembered in the browser. Where the browser allows it, *Schermo intero* switches to full screen.
- Clearer controls: the home button now reads "Home" with a bigger icon, the top buttons line up and have a border, the search button on the home page is readable (white on blue), and the suggestion strip is smaller and lower so it no longer covers the play/pause button.

### 14.15
- **Personal feed fixed**: subscriptions, watch later and liked videos were fetched in worker threads that lost the session, so yt-dlp ran without the account cookies and YouTube answered "The playlist does not exist". They now use the cookies like the rest of the app.

### 14.14
- **Fewer stalls, especially on long videos**: ffmpeg used to download each stream with a single HTTP request to the end of the file; YouTube slows down or drops such requests after a few MB, so long videos stalled for loading again and again. The stream now goes through a small local proxy (127.0.0.1 only) that fetches it from YouTube in 10 MB pieces, as yt-dlp does, and resumes from the same byte when a connection drops, without ffmpeg noticing. Seeking still works (byte ranges are passed through). An http(s) proxy set in the admin page now applies to the stream too.

### 14.13
- **403 on the stream**: when YouTube refuses the stream (HTTP 403) the player no longer retries the same rejected URL: it fetches fresh URLs right away and, if the 403 repeats, tries other YouTube clients in turn (`tv`, `web_safari`, `mweb`, `android_vr`). The client that works is kept for the rest of that session and written to the log, so you can save it in the admin page.
- **Network diagnosis checks the real stream**: *Trova una configurazione che funziona* used to check only that yt-dlp could read the video, which passes even when the stream itself is then refused. It now also downloads the first bytes of the stream, so a combination marked OK actually plays.

### 14.12
- **Mixed home**: the search you just made stays on top; everything else (recent searches, suggestions for the current video, channel videos and, with cookies, your personal feed) is now interleaved in a single grid instead of one section per source, so the suggestions land in between the other videos.

### 14.11
- **Tab title**: the player page now shows the video title as the browser tab title (fetched together with the duration, so it appears a moment after the page loads).
- **Idle sessions**: a session with no active ffmpeg and no activity is now closed after 30 minutes (was 3 hours), so the admin page no longer lists stale "home" sessions for hours. Settings live in browser cookies and a video can be resumed from its URL, so nothing is lost.

### 14.10
- **Suggestions now work on blocked IPs**: on datacenter IPs (e.g. AWS EC2) YouTube blocks the `youtube:tab` extractor, so playlists, mixes and channel pages fail with "The playlist does not exist", leaving the home page empty. The "suggested for this video" section no longer uses the `RD` mix playlist; it looks up the video's title and channel and finds similar videos through search, which still works. Channel sections on the home page fall back to search when the channel page is blocked.
- Note: the personal feed (subscriptions / watch later / liked) relies on `youtube:tab` and cannot be fetched from a blocked IP even with cookies. Use a proxy in the admin page's *Rete verso YouTube* section to restore it.

### 14.9
- **Home page**: shows up to 6 recent searches (was 3), and loads videos from channels found in search results as extra sections, so the home page is richer even in "related only" mode or without cookies.
- **Live streams**: detected automatically via yt-dlp; the progress bar and time display are replaced by a red LIVE indicator, seeking is disabled, the URL no longer updates with a timestamp, and ffmpeg reconnects automatically if the stream drops instead of marking it as finished.

### 14.8
- Search results doubled (16 instead of 8).
- Admin setting to choose between personal feed (subscriptions/watch later/liked) and related-only mode when cookies are active.

### 14.7
- MJPEG-only settings (FPS, JPEG quality) are hidden when in H.264 mode.
- Sidebar simplified: removed the tab bar since there is only one panel.

### 14.6
- Admin panel: sessions show "in riproduzione" only when ffmpeg is alive or the client was active in the last 30 seconds, not just because a URL was set.

## License
drive-tube is open source, released under the [MIT License](LICENSE). The embedded WebAssembly H.264 decoder is built from [FFmpeg](https://ffmpeg.org) n7.1 (LGPL 2.1 or later, configured without GPL parts); `wasm/build.sh` rebuilds it from the official FFmpeg sources.
