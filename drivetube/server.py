"""Server HTTP: pagine, API del player, pagina admin, avvio."""
import hmac
import html
import json
import os
import random
import re
import secrets
import ssl
import subprocess
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, unquote, urlparse
from .basepath import cookie_path, request_base, rewrite_html, strip_base, with_base
from .config import COOKIES, HEADERS, IS_TERMUX, PORT, SETTINGS_UI, UA, VERSION, feed_cache
from .context import (
    MAX_PER_CODE,
    OWNER,
    SESSIONS,
    SESSIONS_LOCK,
    _bprint,
    _tls,
    bind,
    cur,
    in_session,
    lock,
    print,
    state,
    sthread,
)
from .settings import (
    C,
    apply_settings,
    cookie_value,
    push_recent,
    push_watched,
    recent_cookie_header,
    recent_from_cookie,
    watched_cookie_header,
    watched_from_cookie,
)
from .access import (
    ACCESS,
    ACCESS_LOCK,
    ADMIN_PASS,
    access_save,
    admin_token,
    code_label,
    code_label_any,
    cookie_mode,
    home_feed,
    is_admin,
    login_blocked,
    login_failed,
    new_code,
    use_cookies,
    who_is,
)
from .tools import pylib_install, ytdlp_full_install, ytdlp_full_state, ytdlp_status, ytdlp_update
from .youtube import (
    run_yt,
    COOKIE_CHECK,
    account_sections,
    channel_videos,
    cookies_check,
    cookies_youtube_only,
    related_of,
    search_yt,
    similar_to,
    yt_cmd,
    yt_net_label,
)
from .potoken import (
    pot_install_begin,
    pot_install_plugin,
    pot_status,
    pot_supervisor,
    yt_autopilot,
    pot_test,
    yt_diagnose,
)
from .netutil import is_hotspot, local_ipv4, proxy_alive, QuietServer, client_gone
from .chunkproxy import start_chunk_proxy
from .media import V_CAP, ffmpeg_alive

# coda audio: chi toglie un pezzo e il conteggio dei byte mandati cambiano insieme
A_LOCK = threading.Lock()
from .player import (
    arm_stop,
    cancel_stop,
    close_session,
    fetch_duration,
    get_session,
    janitor,
    new_session,
    next_of_current,
    now_pos,
    open_watch,
    set_page,
    start_ff,
    stop_all,
    yt_here,
)
from . import explore, live, raiplay
from .recent import cont_html, cont_pos, tv_html
from .streamers import KICK, PLATFORMS, TWITCH
from .update import check_update, install_update, restart_self
from .report import delete_report, list_reports, read_report, save_report
from .browser import (
    account_refresh,
    browser_cookies_start,
    browser_install,
    browser_job,
    browser_status,
    login_click,
    login_close,
    login_done,
    login_key,
    login_shot,
    login_start,
    login_state,
    login_type,
    refresh_supervisor,
)
from .pages import LANDING_HTML, LIVE_HTML, RAIPLAY_HTML, STREAMERS_HTML, with_nav
from .pages import FRAMETEST_HTML, KEYTEST_HTML, CHANNEL_HTML, HOME_HTML, SEARCH_HTML, ADMIN_HTML, PLAYER_HTML, LOGIN_HTML, TEST_HTML, WASMTEST_HTML, h264_wasm_gz, page


def cards(rows, seen, cur):
    html = []
    for vid, title in rows:
        if not vid or vid == cur or vid in seen:
            continue
        seen.add(vid)
        html.append(
            '<a class="card" href="/watch?v=%s"><img src="https://i.ytimg.com/vi/%s/hqdefault.jpg"><span>%s</span></a>'
            % (vid, vid, title.replace("<", ""))
        )
    return html


def cookie_hdr(name, value, max_age=31536000, strict=False):
    return "%s=%s; Max-Age=%d; Path=/; SameSite=%s; HttpOnly" % (
        name, value, max_age, "Strict" if strict else "Lax")


# pagine HTML (senza accesso si va al login); il resto risponde 401
HTML_PATHS = {"/", "/index.html", "/home", "/youtube", "/live", "/raiplay", "/twitch", "/kick", "/search", "/channel", "/watch", "/test", "/wasmtest", "/keytest", "/frametest"}



# ---- home: la griglia mescolata (ricerche recenti, suggeriti, feed, canali) ----
_more_pool = ThreadPoolExecutor(max_workers=4)
_more_jobs = {}          # (sessione, ricerca) -> (quando, future)
_more_lock = threading.Lock()


def _pick(rows, fresh, old):
    """Alcuni video a caso tra i piu' recenti di un elenco e altri tra i piu' vecchi,
    cosi' la home non mostra sempre i primi della lista."""
    rows = list(rows)
    cut = max(fresh * 2, len(rows) // 4)
    head, tail = rows[:cut], rows[cut:]
    out = random.sample(head, min(fresh, len(head))) + random.sample(tail, min(old, len(tail)))
    random.shuffle(out)
    return out


def _one_of(rows, recent_n=5):
    """Un elemento a caso: meta' delle volte tra i primi, meta' tra i piu' vecchi."""
    if not rows:
        return None
    if len(rows) > recent_n and random.random() < 0.5:
        return random.choice(rows[recent_n:])
    return random.choice(rows[:recent_n])


HOME_SHOWN_MAX = 240     # video gia' mostrati in cima nelle ultime aperture della home


def home_more_html(q, recent, here, watched=()):
    t0 = time.time()
    seen = set()
    found_channels = []  # (cid, name)
    # ricerche recenti: le 2 ultime sempre, piu' 3 a caso tra le piu' vecchie
    older_q = []
    for query in recent:
        if query != q and query not in older_q:
            older_q.append(query)
    shown_q = older_q[:2] + random.sample(older_q[2:], min(3, len(older_q[2:])))
    # video guardati prima su questo browser: uno degli ultimi e uno piu' vecchio
    past = [v for v in watched if v != here]
    seeds = []
    if past:
        seeds.append(random.choice(past[:5]))
        if len(past) > 5:
            seeds.append(random.choice(past[5:]))
    show_personal = use_cookies() and home_feed() == "personal"
    with ThreadPoolExecutor(max_workers=8) as pool:
        # la ricerca appena fatta va in parallelo con il resto (la pagina la sta
        # facendo adesso: la cache la fa fare una volta sola)
        q_future = pool.submit(in_session(search_yt), q) if q else None
        search_futures = {query: pool.submit(in_session(search_yt), query) for query in shown_q}
        related_future = pool.submit(in_session(related_of), here) if here else None
        seed_futures = [pool.submit(in_session(related_of), v) for v in seeds]
        account_future = pool.submit(in_session(account_sections)) if show_personal else None
        account = dict(account_future.result()) if account_future else {}
        # dal proprio account: video simili a un "Mi piace" e a uno della
        # cronologia scelti a caso, anche lontani nel tempo
        for name in ("Mi piace", "Cronologia"):
            got = _one_of(account.get(name) or [], 10)
            if got:
                seed_futures.append(pool.submit(in_session(similar_to), got[0], got[1]))
    for vid, title, kind, url in (q_future.result() if q_future else []):
        if kind == "channel":
            found_channels.append((url or vid, title))
        else:
            seen.add(vid)
    # tutto mescolato a turno, cosi' i suggeriti finiscono in mezzo agli altri video;
    # l'ordine delle fonti cambia ogni volta (i simili al video in corso restano primi)
    sources = []
    for query in shown_q:
        rows = []
        for vid, title, kind, url in search_futures[query].result():
            if kind == "channel":
                found_channels.append((url or vid, title))
            else:
                rows.append((vid, title))
        sources.append(_pick(rows, 4, 4))
    for fut in seed_futures:
        try:
            sources.append(_pick(fut.result(), 3, 3))
        except Exception:
            pass
    if found_channels:
        with ThreadPoolExecutor(max_workers=4) as pool:
            ch_futs = [pool.submit(in_session(channel_videos), cid, cname)
                       for cid, cname in found_channels[:4]]
        for fut in ch_futs:
            try:
                sources.append(_pick(fut.result(), 3, 4))
            except Exception:
                pass
    if account:
        sources.append(_pick(account.get("Iscrizioni") or [], 6, 10))
        sources.append(_pick(account.get("Più tardi") or [], 2, 4))
        sources.append(_pick(account.get("Mi piace") or [], 1, 3))
    random.shuffle(sources)
    here_ids = set()
    if here and related_future:
        rel = related_future.result()
        here_ids = set(v for v, t in rel)
        sources.insert(0, rel)
    mixed = []
    for i in range(max([len(s) for s in sources] or [0])):
        for s in sources:
            if i < len(s):
                mixed.append(s[i])
    # quelli gia' visti in cima nelle ultime aperture vanno in fondo
    sess = cur()
    shown = getattr(sess, "home_shown", None)
    if shown is None:
        shown = sess.home_shown = deque(maxlen=HOME_SHOWN_MAX)
    before = set(shown) - here_ids
    mixed.sort(key=lambda r: r[0] in before)
    out = []
    if mixed:
        if q:
            out.append("<h2>Per te</h2>")
        out.extend(cards(mixed, seen, here))
        shown.extend(vid for vid, title in mixed[:24])
    elif not q:
        out.append('<p style="grid-column:1/-1">nessuna ricerca recente</p>')
    print("home: suggerimenti in %.1f s (%d video, %d gia' visti in fondo)"
          % (time.time() - t0, len(mixed), sum(1 for r in mixed if r[0] in before)), flush=True)
    return "".join(out)


def home_more_start(sid, q, recent, here, watched=()):
    """Comincia la griglia in background mentre la pagina fa la ricerca."""
    now = time.time()
    with _more_lock:
        for k in [k for k, v in _more_jobs.items() if now - v[0] > 120]:
            _more_jobs.pop(k, None)
        _more_jobs[(sid, q)] = (now, _more_pool.submit(in_session(home_more_html), q, list(recent), here, list(watched)))


def home_more_get(sid, q, recent, here, watched=()):
    with _more_lock:
        job = _more_jobs.pop((sid, q), None)
    if job:
        try:
            return job[1].result(timeout=150)
        except Exception as e:
            print("home: suggerimenti non riusciti:", e, flush=True)
    return home_more_html(q, recent, here, watched)

def viewers(n):
    try:
        n = int(n)
    except (TypeError, ValueError):
        return ""
    return "%.1fk" % (n / 1000.0) if n >= 1000 else str(n)


class _HtmlBase:
    """wfile per le pagine HTML quando l'app sta sotto un prefisso: aggiunge il
    prefisso agli indirizzi (ogni pagina si scrive con una sola write)."""

    def __init__(self, raw, base):
        self.raw = raw
        self.base = base

    def write(self, data):
        if isinstance(data, (bytes, bytearray)):
            data = rewrite_html(bytes(data).decode("utf-8", "surrogateescape"), self.base).encode("utf-8", "surrogateescape")
        return self.raw.write(data)

    def __getattr__(self, k):
        return getattr(self.raw, k)


class Handler(BaseHTTPRequestHandler):
    def parse_request(self):
        ok = super().parse_request()
        # prefisso dell'app dietro un reverse proxy ("" sulla radice), vedi basepath.py
        self.base = request_base(self.headers) if ok else ""
        if self.base:
            # dietro un proxy che non toglie il prefisso: /drivetube/watch -> /watch
            self.path = strip_base(self.path, self.base)
        return ok

    def send_response(self, code, message=None):
        self._html = False
        if isinstance(self.wfile, _HtmlBase):
            self.wfile = self.wfile.raw
        super().send_response(code, message)

    def send_header(self, k, v):
        base = getattr(self, "base", "")
        if base:
            kl = k.lower()
            if kl == "location":
                v = with_base(v, base)
            elif kl == "set-cookie":
                v = cookie_path(v, base)
            elif kl == "content-type" and v.startswith("text/html"):
                self._html = True
        super().send_header(k, v)

    def end_headers(self):
        for k, v in getattr(self, "_extra", []):
            self.send_header(k, v)
        html_base = getattr(self, "base", "") if getattr(self, "_html", False) else ""
        if html_base:
            # la pagina riscritta cambia lunghezza: senza Content-Length (HTTP/1.0,
            # la connessione si chiude a fine risposta)
            buf = getattr(self, "_headers_buffer", [])
            buf[:] = [h for h in buf if not h.lower().startswith(b"content-length:")]
        super().end_headers()
        if html_base and self.command != "HEAD":
            self.wfile = _HtmlBase(self.wfile, html_base)

    def add_header(self, k, v):
        if not hasattr(self, "_extra"):
            self._extra = []
        self._extra.append((k, v))

    def redirect(self, where):
        self.send_response(302)
        self.send_header("Location", where)
        self.end_headers()

    def client_ip(self):
        return self.client_address[0] if self.client_address else "?"

    def do_GET(self):
        u = urlparse(self.path)
        path = u.path
        hdr = self.headers.get("Cookie")
        if path == "/favicon.ico":
            self.send_error(404)
            return
        if path == "/health":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")
            return
        if path == "/login":
            self.page_login()
            return
        if path == "/logout":
            self.add_header("Set-Cookie", cookie_hdr("dt_code", "", 0))
            self.add_header("Set-Cookie", cookie_hdr("dt_admin", "", 0, strict=True))
            self.redirect("/login")
            return
        if path == "/admin" or path.startswith("/admin/"):
            self.admin_get(u, path)
            return
        if self.enter(path):
            try:
                self._get(u, parse_qs(u.query), path)
            finally:
                _tls.s = None

    def enter(self, path):
        """Controlla l'accesso e lega la sessione del browser al thread."""
        hdr = self.headers.get("Cookie")
        who = who_is(hdr)
        page = path in HTML_PATHS or not path.startswith(("/stream", "/ctrl", "/buf", "/status", "/dur",
                                                           "/prime", "/ready", "/bye", "/next", "/h264", "/clog"))
        if not who:
            if page:
                self.redirect("/login")
            else:
                self.send_error(401, "serve il codice di accesso")
            return False
        self.who = who
        sid = cookie_value(hdr, "dt_sid")
        if not (len(sid) == 32 and all(c in "0123456789abcdef" for c in sid)):
            sid = secrets.token_hex(16)
            self.add_header("Set-Cookie", cookie_hdr("dt_sid", sid))
        # un codice si usa da un solo browser alla volta: aprire una pagina lo
        # prende (e chiude l'altro); le richieste del player di un browser che
        # l'ha perso vengono rifiutate, cosi' i due schermi non se lo rubano
        with SESSIONS_LOCK:
            owner = OWNER.get(who)
            if owner and owner != sid and not page:
                busy = True
            else:
                busy = False
                OWNER[who] = sid
        if busy:
            body = b"in uso altrove"
            self.send_response(409)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return False
        bind(get_session(sid, who))
        return True

    def _get(self, u, q, path):
        if path not in ("/buf", "/status", "/dur", "/prime", "/ready", "/clog"):
            print("GET", path, flush=True)

        if path == "/home":
            if q.get("q"):
                # vecchi link (e cronologia del browser): la ricerca ora sta in /youtube
                self.redirect("/youtube?q=" + quote(q["q"][0]))
                return
            self.html_out(self.landing())
            return

        if path == "/live":
            self.html_out(self.live_page(q))
            return

        for plat in PLATFORMS:
            if path == plat.path:
                self.streamer_page(plat, q)
                return
            if path == plat.path + "/status":
                favs = plat.favs_from_cookie(cookie_value(self.headers.get("Cookie"), plat.cookie))
                self.json_out(plat.live_status(favs))
                return

        if path == "/raiplay":
            self.html_out(self.raiplay_page(q))
            return


        if path == "/youtube":
            # la pagina arriva subito con la ricerca appena fatta; la griglia mescolata
            # (ricerche recenti, suggeriti, feed, canali) la chiede la pagina a /home/more
            t0 = time.time()
            q = (parse_qs(u.query).get("q") or [""])[0]
            recent = push_recent(q, recent_from_cookie(self.headers.get("Cookie")))
            here = yt_here()
            # i video guardati (solo id, nel cookie del browser) servono a pescare
            # suggerimenti anche da cose viste giorni fa
            watched = push_watched(here, watched_from_cookie(self.headers.get("Cookie")))
            admin = self.who == "admin"
            home_more_start(cur().sid, q, recent, here, watched)
            items = []
            seen = set()
            if q:
                items.append("<h2>Ricerca: %s</h2>" % q.replace("<", ""))
                for vid, title, kind, url in search_yt(q):
                    if kind == "channel":
                        items.append(
                            '<a class="card" href="/channel?id=%s"><span>Canale: %s</span></a>'
                            % (vid, title.replace("<", ""))
                        )
                    else:
                        items.extend(cards([(vid, title)], seen, here))
            items.append(
                '<p id="more" style="grid-column:1/-1;color:#aaa">carico i suggerimenti...</p>'
                '<script>(function(){var m=document.getElementById("more");'
                'fetch("/home/more?q="+encodeURIComponent(%s)).then(function(r){return r.text();}).then(function(h){'
                'var t=document.createElement("div");t.innerHTML=h;while(t.firstChild)m.parentNode.insertBefore(t.firstChild,m);m.remove();'
                '}).catch(function(){m.textContent="suggerimenti non disponibili";});})();</script>'
                % json.dumps(q).replace("</", "<\\/"))
            chips = "".join(
                '<a class="chip" href="/youtube?q=%s">%s</a>' % (quote(row), html.escape(row))
                for row in recent
            )
            # la riga "Continua a guardare" in cima, solo sulla pagina senza ricerca
            top = "" if q else cont_html(self.headers.get("Cookie"))
            # prima il % del modello, poi la barra (il suo CSS contiene dei %)
            body = with_nav(HOME_HTML % ("", top, chips, "".join(items)), "yt", admin)
            print("home: pagina in %.1f s" % (time.time() - t0), flush=True)
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Set-Cookie", recent_cookie_header(recent))
            self.send_header("Set-Cookie", watched_cookie_header(watched))
            self.end_headers()
            self.wfile.write(body.encode("utf-8"))
            return

        if path == "/home/more":
            q = (parse_qs(u.query).get("q") or [""])[0]
            recent = recent_from_cookie(self.headers.get("Cookie"))
            here = yt_here()
            watched = watched_from_cookie(self.headers.get("Cookie"))
            body = home_more_get(cur().sid, q, recent, here, watched).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return

        if path == "/search":
            q = (parse_qs(u.query).get("q") or [""])[0]
            recent = push_recent(q, recent_from_cookie(self.headers.get("Cookie")))
            rows = search_yt(q) if q else []
            items = []
            for row in rows:
                vid, title = row[0], row[1]
                kind = row[2] if len(row) > 2 else 'video'
                safe = title.replace('<', '')
                if kind == 'channel':
                    items.append(
                        '<a class="hit" href="/channel?id=%s"><span>Canale: %s</span></a>' % (vid, safe)
                    )
                else:
                    items.append(
                        '<a class="hit" href="/watch?v=%s"><img src="https://i.ytimg.com/vi/%s/hqdefault.jpg"><span>%s</span></a>'
                        % (vid, vid, safe)
                    )
            body = SEARCH_HTML % (q.replace("<", ""), "".join(items))
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Set-Cookie", recent_cookie_header(recent))
            self.end_headers()
            self.wfile.write(body.encode("utf-8"))
            return

        if path == "/channel":
            cid = (parse_qs(u.query).get("id") or [""])[0]
            rows = channel_videos(cid) if cid else []
            items = []
            for vid, title in rows:
                items.append(
                    '<a class="card" href="/watch?v=%s"><img src="https://i.ytimg.com/vi/%s/hqdefault.jpg"><span>%s</span></a>'
                    % (vid, vid, title.replace("<", ""))
                )
            body = CHANNEL_HTML % ("".join(items) or "<p>nessun video</p>")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body.encode("utf-8"))
            return

        if path == "/watch":
            vid = (parse_qs(u.query).get("v") or [""])[0]
            if not vid or not open_watch(vid):
                self.redirect("/home")
                return
            # un video YouTube lasciato a meta' riparte da dove era rimasto
            sec = cont_pos(self.headers.get("Cookie"), vid)
            self.redirect("/?watch=" + quote(vid) + ("&t=%d" % sec if sec else ""))
            return

        if path == "/next":
            nxt = next_of_current() or []
            for n in nxt:
                if n.get("href"):
                    n["href"] = with_base(n["href"], self.base)
            body = json.dumps(nxt)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(body.encode("utf-8"))
            return

        if path == "/buf":
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(("%d/%d %.2f" % (len(state["v_q"]), V_CAP, state.get("rate") or 0)).encode())
            return

        if path == "/status":
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write((state.get("err") or "").encode("utf-8"))
            return

        if path == "/frametest":
            body = FRAMETEST_HTML.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(body)
            return

        if path == "/keytest":
            body = KEYTEST_HTML.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(body)
            return

        if path == "/test":
            body = TEST_HTML.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if path == "/dur":
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            if state.get("is_live"):
                self.wfile.write(b"-1")
            else:
                self.wfile.write(str(int(state["duration"] or 0)).encode())
            return

        if path == "/title":
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write((state.get("title") or "").encode("utf-8"))
            return

        if path == "/wasmtest":
            body = WASMTEST_HTML.replace("__VER__", VERSION).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if path == "/h264.wasm":
            body = h264_wasm_gz()
            self.send_response(200)
            self.send_header("Content-Type", "application/wasm")
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "max-age=3600")
            self.end_headers()
            self.wfile.write(body)
            return

        if path == "/h264test":
            # qualche secondo di H.264 originale di YouTube, senza ricodifica (Annex-B)
            vid = (q.get("v") or [""])[0].strip()
            url = ("https://www.youtube.com/watch?v=" + vid) if vid else cur().url
            if not url:
                self.send_error(400, "apri prima un video nell'app o indica un id")
                return
            try:
                sec = max(3, min(60, int(float((q.get("sec") or ["20"])[0]))))
            except ValueError:
                sec = 20
            def h264_urls():
                p = run_yt("--no-playlist", "--user-agent", UA,
                           "-f", "bv*[vcodec^=avc1][height<=720]/bv*[vcodec^=avc1]",
                           "--print", "%(width)sx%(height)s %(fps)s fps %(vcodec)s formato %(format_id)s %(protocol)s",
                           "--print", "urls", url,
                    text=True, capture_output=True, timeout=90,
                )
                lines = [x.strip() for x in p.stdout.splitlines() if x.strip()]
                urls = [x for x in lines if x.startswith("http")]
                info = next((x for x in lines if not x.startswith("http")), "?")
                return urls, info, re.sub(r"https?://\S+", "<url>", p.stderr or "")[-300:]

            def h264_start(u):
                ff = subprocess.Popen(
                    ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin",
                     "-user_agent", UA, "-headers", HEADERS, "-t", str(sec), "-i", u,
                     "-map", "0:v:0", "-c:v", "copy", "-bsf:v", "h264_mp4toannexb", "-f", "h264", "-"],
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                )
                first = ff.stdout.read(65536)
                if first:
                    # stderr va svuotato in parallelo, se no ffmpeg puo' bloccarsi
                    threading.Thread(target=ff.stderr.read, daemon=True).start()
                    return ff, first, ""
                ff.wait()
                txt = ff.stderr.read().decode("utf-8", "replace")
                # gli indirizzi googlevideo sono lunghissimi e coprono il motivo dell'errore
                txt = re.sub(r"https?://\S+", "<url>", txt)
                txt = " | ".join(x.strip() for x in txt.splitlines() if x.strip())
                return None, b"", txt[:400]

            ff = first = None
            err = ""
            info = "?"
            for attempt in (1, 2):
                try:
                    urls, info, yerr = h264_urls()
                except Exception as e:
                    urls, yerr = [], str(e)
                if not urls:
                    err = "yt-dlp: nessun formato H.264. " + yerr
                    print("h264test tentativo %d:" % attempt, err, flush=True)
                    continue
                ff, first, ferr = h264_start(urls[0])
                if ff:
                    break
                err = "ffmpeg [" + info + "]: " + (ferr or "nessun dato")
                print("h264test tentativo %d:" % attempt, err, flush=True)
            if not ff:
                body = err.encode("utf-8", "replace")
                self.send_response(502)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.end_headers()
                self.wfile.write(body)
                return
            print("h264test", info, "%ds" % sec, flush=True)
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Fmt", info.encode("ascii", "replace").decode())
            self.end_headers()
            try:
                chunk = first
                while chunk:
                    self.wfile.write(chunk)
                    chunk = ff.stdout.read(65536)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                if ff.poll() is None:
                    ff.kill()
                ff.wait()
            return

        if path == "/prime":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")
            return

        if path == "/ready":
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(b"ok")
            return

        if path in ("/", "/index.html"):
            cfg_changed = apply_settings(self.headers.get("Cookie"))
            watch = (q.get("watch") or [""])[0]
            tpos = (q.get("t") or ["0"])[0]
            if watch and watch != (cur().src or {}).get("watch"):
                open_watch(watch)
            try:
                if float(tpos) > 0:
                    state["seek_base"] = float(tpos)
            except ValueError:
                pass
            if not cur().url:
                self.send_response(302)
                self.send_header("Location", "/home")
                self.end_headers()
                return
            if not state["duration"]:
                sthread(fetch_duration).start()
            cancel_stop()
            try:
                want = float(tpos or 0)
            except ValueError:
                want = 0
            if cfg_changed or not (ffmpeg_alive() and abs(want - now_pos()) < 8):
                new_session(want)
            src = cur().src or {}
            vid = src.get("watch", "")
            body = PLAYER_HTML.replace("__HOME__", src.get("home") or "/home").replace("__THUMB__", json.dumps(src.get("thumb") or "")).replace("__KIND__", src.get("kind") or "yt").replace("__DUR__", str(int(state["duration"] or 0))).replace("__FPS__", str(C("FPS"))).replace("__START__", str(int(float(tpos or 0)))).replace("__CFG__", json.dumps(cur().cfg)).replace("__OPTS__", json.dumps(SETTINGS_UI)).replace("__VER__", VERSION).replace("__VMODE__", str(int(cur().cfg.get("VMODE", 1)))).replace("__LIVE__", "1" if state.get("is_live") else "0").replace("__TITLE__", html.escape(state.get("title") or "drive-tube")).replace("WATCHID", vid).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)
            return

        if path == "/ctrl":
            if "pos" in q:
                cancel_stop()
                want = float(q["pos"][0])
                apply_settings(self.headers.get("Cookie"))
                mode = (q.get("mode") or [""])[0]
                if mode not in ("h264", "mjpeg"):
                    mode = "h264" if cur().cfg.get("VMODE", 1) else "mjpeg"
                new_session(want, mode)
                msg = "seek %.0f %s" % (state["seek_base"], mode)
            elif "pause" in q:
                want = (q.get("want") or [""])[0]
                pause = (not state["paused"]) if want not in ("pause", "play") else want == "pause"
                if pause and state["paused"]:
                    msg = "paused"
                elif not pause and not state["paused"]:
                    msg = "play"
                elif pause:
                    state["seek_base"] = now_pos()
                    state["t_play"] = None
                    state["paused"] = True
                    msg = "paused"
                else:
                    state["paused"] = False
                    state["t_play"] = time.perf_counter()
                    msg = "play"
            else:
                msg = "ok"
            print(msg, flush=True)
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(msg.encode())
            return

        if path == "/clog":
            # righe di diagnosi del player (stato audio ecc.), nel log del server
            m = (parse_qs(u.query).get("m") or [""])[0]
            m = re.sub(r"[\x00-\x1f]", " ", m)[:200]
            if m:
                print("player:", m, flush=True)
            self.send_response(204)
            self.end_headers()
            return
        if path == "/bye":
            arm_stop("pagina chiusa")
            self.send_response(204)
            self.end_headers()
            return

        if path.startswith("/stream.mp3"):
            try:
                with lock:
                    start_ff()
            except Exception as e:
                print("audio err", e, flush=True)
                self.send_error(500, str(e))
                return
            if not state["has_audio"]:
                print("stream audio rifiutato: ffmpeg non avviato", flush=True)
                self.send_error(404, "no audio")
                return
            # un nuovo collegamento audio (anche un ricollegamento del player)
            # annulla lo spegnimento programmato dalla chiusura del precedente
            cancel_stop()
            # Un ricollegamento (il player non ha ricevuto audio per qualche
            # secondo, tipico con poca banda in upload) prima riceveva la coda da
            # dove era arrivata, non da dove era arrivato il player: tutto quello
            # che il collegamento precedente aveva gia' tolto dalla coda (ed era
            # ancora nei buffer di rete o del proxy) spariva, e il player metteva
            # il primo blocco a X. Da li' il suono andava in anticipo sulle
            # immagini di quei secondi, senza che la diagnostica se ne accorgesse.
            # Ora il player dice fin dove ha ricevuto (at, s da X), il server
            # rimanda quel tratto dagli ultimi pezzi mandati e dice da dove
            # riparte lo stream (X-Audio-Offset); il collegamento precedente
            # smette di togliere dati dalla coda.
            bps = C("AUDIO_KBPS") * 1000 / 8.0
            try:
                want = max(0.0, float((q.get("at") or ["0"])[0]))
            except ValueError:
                want = 0.0
            with A_LOCK:
                state["a_conn"] = mine = state.get("a_conn", 0) + 1
                sent_all = state.get("a_sent", 0)
                hist = state["a_hist"]
                start = min(int(round(want * bps)), sent_all)
                replay = []
                if start < sent_all and hist and hist[0][0] <= start:
                    for b0, c in hist:
                        if b0 + len(c) > start:
                            replay.append(c[max(0, start - b0):])
                else:
                    start = sent_all
            offset = start / bps
            self.send_response(200)
            self.send_header("Content-Type", "audio/mpeg")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Audio-Offset", "%.3f" % offset)
            self.end_headers()
            gen = state["gen"]
            sent = 0
            print("audio: player collegato (in coda %d KB%s)" % (
                sum(len(c) for c in list(state["a_q"])) // 1024,
                ", riparte da +%.1fs%s" % (offset, ", %d KB rimandati" % (sum(len(c) for c in replay) // 1024) if replay else "")
                if offset else ""), flush=True)
            try:
                for c in replay:
                    self.wfile.write(c)
                    sent += len(c)
                while state["gen"] == gen:
                    if client_gone(self):
                        print("audio: player scollegato dopo %d KB" % (sent // 1024), flush=True)
                        arm_stop("audio client chiuso")
                        return
                    c = None
                    with A_LOCK:
                        if state.get("a_conn") != mine:
                            print("audio: collegamento sostituito da uno nuovo dopo %d KB" % (sent // 1024), flush=True)
                            return
                        if state["a_q"]:
                            c = state["a_q"].popleft()
                            hist = state["a_hist"]
                            hist.append((state.get("a_sent", 0), c))
                            state["a_sent"] = state.get("a_sent", 0) + len(c)
                            # circa 4 MB: oltre 8 minuti a 64 kbit/s
                            while len(hist) > 1024:
                                hist.popleft()
                    if c is not None:
                        self.wfile.write(c)
                        sent += len(c)
                    elif state.get("ff_done") == gen:
                        print("audio: fine, inviati %d KB" % (sent // 1024), flush=True)
                        return
                    else:
                        time.sleep(0.02)
            except (BrokenPipeError, ConnectionResetError, OSError):
                print("audio: connessione persa dopo %d KB" % (sent // 1024), flush=True)
                arm_stop("audio client via")
            return

        if path.startswith("/stream.h264"):
            # record [lunghezza u32][pts f64][frame Annex-B], uno per frame
            if state["vmode"] != "h264":
                self.send_error(409, "sessione in modalita' %s" % state["vmode"])
                return
            try:
                with lock:
                    start_ff()
            except Exception as e:
                print("video h264 err", e, flush=True)
                self.send_error(500, str(e))
                return
            cancel_stop()
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            gen = state["gen"]
            try:
                while state["gen"] == gen:
                    if client_gone(self):
                        arm_stop("video client chiuso")
                        return
                    if not state["v_q"]:
                        if state.get("ff_done") == gen:
                            return
                        time.sleep(0.01)
                        continue
                    out = []
                    while state["v_q"] and len(out) < 64:
                        out.append(state["v_q"].popleft())
                    self.wfile.write(b"".join(out))
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                arm_stop("video client via")
            return

        if path.startswith("/stream.mjpg"):
            if state["vmode"] != "mjpeg":
                self.send_error(409, "sessione in modalita' %s" % state["vmode"])
                return
            try:
                with lock:
                    start_ff()
            except Exception as e:
                print("video err", e, flush=True)
                self.send_error(500, str(e))
                return
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            gen = state["gen"]
            try:
                while state["gen"] == gen:
                    if client_gone(self):
                        arm_stop("video client chiuso")
                        return
                    if not state["v_q"]:
                        if state.get("ff_done") == gen:
                            return
                        time.sleep(0.01)
                        continue
                    jpg = state["v_q"].popleft()
                    hdr = (
                        b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                        + str(len(jpg)).encode()
                        + b"\r\n\r\n"
                    )
                    self.wfile.write(hdr + jpg + b"\r\n")
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                arm_stop("video client via")
            return

        # indirizzo sconosciuto: si torna alla home
        self.redirect("/home")

    # ---------- pagine di scelta: home, TV, Twitch ----------
    def html_out(self, body, cookies=()):
        data = body.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        for c in cookies:
            self.send_header("Set-Cookie", c)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def landing(self):
        src = cur().src or {}
        hdr = self.headers.get("Cookie")
        rows = cont_html(hdr) + tv_html(hdr)
        resume = ""
        # "Riprendi" solo se quello aperto non e' gia' nelle righe qui sotto
        if cur().url and src.get("watch") and "watch=%s&" % quote(src["watch"]) not in rows \
                and "watch?v=%s\"" % quote(src["watch"]) not in rows:
            title = state.get("title") or {"m3u": "canale TV", "stream": "diretta", "rai": "RaiPlay"}.get(src.get("kind"), "video")
            thumb = src.get("thumb") or ""
            resume = ('<a class="resume" href="/?watch=%s">%s<div><small>Riprendi</small><b>%s</b></div></a>'
                      % (quote(src["watch"]), '<img src="%s" alt="">' % html.escape(thumb) if thumb else "",
                         html.escape(title)))
        return with_nav(LANDING_HTML, "home", self.who == "admin").replace("__RESUME__", resume + rows)

    def live_page(self, q):
        lists = live.m3u_lists()
        lid = (q.get("l") or [""])[0]
        if not any(x["id"] == lid for x in lists):
            lid = lists[0]["id"] if lists else ""
        tabs = "".join('<a href="/live?l=%s"%s>%s</a>' % (quote(x["id"]), ' class="on"' if x["id"] == lid else "",
                                                           html.escape(x["name"]))
                       for x in lists) if len(lists) > 1 else ""
        if not lists:
            body = '<p class="note">Nessuna lista di canali. Aggiungine una dalla pagina admin (sezione "TV in diretta").</p>'
        else:
            rows, err = live.channels(lid)
            now = (cur().src or {}).get("watch", "")
            def card(r):
                w = "tv.%s.%s" % (lid, r["key"])
                pic = ('<img src="%s" loading="lazy" alt="" referrerpolicy="no-referrer">' % html.escape(r["logo"])
                       if r["logo"] else '<div class="ph">%s</div>' % html.escape(r["name"][:2].upper()))
                return ('<a class="ch%s" href="/watch?v=%s" data-n="%s" data-g="%s">%s<span>%s%s</span></a>'
                        % (" now" if w == now else "", w, html.escape(r["name"].lower()), html.escape(r.get("group") or ""),
                           pic, "&#9654; " if r.get("vod") else "", html.escape(r["name"])))
            free = [r for r in rows if not r["geo"]]
            geo = [r for r in rows if r["geo"]]
            out = [tv_html(self.headers.get("Cookie"))]
            if err and not rows:
                out.append('<p class="err">Lista non disponibile: %s</p>' % html.escape(err))
            elif err:
                out.append('<p class="note">Ultimo aggiornamento non riuscito (%s): mostro la lista precedente.</p>' % html.escape(err))
            groups = []
            for r in rows:
                g = r.get("group") or ""
                if g and g not in groups:
                    groups.append(g)
            if 1 < len(groups) <= 60:
                # gruppi della lista (es. "Film", "Serie TV", "Sport") come filtri
                out.append('<div class="lists groups" style="margin-bottom:6px"><a href="#" data-g="" class="on">Tutti</a>%s</div>'
                           % "".join('<a href="#" data-g="%s">%s</a>' % (html.escape(g), html.escape(g)) for g in groups))
            if free:
                out.append('<h2>Canali (%d)</h2><div class="grid">%s</div>' % (len(free), "".join(card(r) for r in free)))
            if geo:
                out.append('<h2>Solo dall\'Italia &#9420; (%d)</h2><p class="note">Questi canali si vedono solo se il '
                           'server ha un indirizzo italiano: da un server all\'estero di solito non partono.</p>'
                           '<div class="grid geo">%s</div>' % (len(geo), "".join(card(r) for r in geo)))
            body = "".join(out)
        return with_nav(LIVE_HTML, "live", self.who == "admin").replace("__LISTS__", tabs).replace("__BODY__", body)

    def streamer_page(self, plat, q):
        """Pagina di Twitch o Kick: preferiti, stato, video salvati di un canale."""
        hdr = self.headers.get("Cookie")
        favs = plat.favs_from_cookie(cookie_value(hdr, plat.cookie))
        add = plat.clean_name((q.get("add") or [""])[0])
        drop = plat.clean_name((q.get("del") or [""])[0])
        if add or drop:
            if add and add not in favs:
                favs.insert(0, add)
            if drop in favs:
                favs.remove(drop)
            self.send_response(302)
            self.send_header("Set-Cookie", cookie_hdr(plat.cookie, plat.favs_cookie(favs)))
            ret = strip_base((q.get("ret") or [""])[0], self.base)
            if not (ret.startswith(plat.path + "?") or ret == plat.path):
                ret = ("%s?c=%s" % (plat.path, add)) if add else plat.path
            self.send_header("Location", ret)
            self.end_headers()
            return
        host = plat.live_url("x")[:-2].split("://", 1)[1]
        body = ""
        why = plat.ready()
        if why:
            body += '<p class="note" style="color:#fc6">%s</p>' % html.escape(why)
        if q.get("add") and not add:
            body += '<p class="note">Nome non valido: usa il nome del canale come appare in %s/<b>nome</b>.</p>' % host
        ch = plat.clean_name((q.get("c") or [""])[0])
        if ch:
            st = plat.live_status([ch]).get(ch, {})
            vods = plat.vods(ch)
            body += '<h2>%s</h2>' % html.escape(ch)
            if st.get("live"):
                body += ('<a class="btn" href="/watch?v=%s.%s">&#9679; Guarda la diretta</a><p class="note">%s</p>'
                         % (plat.live_key, ch, html.escape(st.get("title") or "")))
            elif not why:
                body += '<p class="note">Non in diretta adesso.</p>'
            if ch not in favs:
                body += ('<p><a class="btn" style="background:%s" href="%s?add=%s">+ aggiungi ai preferiti</a></p>'
                         % (plat.color, plat.path, ch))
            if vods:
                body += "<h2>Video salvati</h2>"
                for vid, title, dur in vods:
                    d = "%d:%02d:%02d" % (dur // 3600, dur // 60 % 60, dur % 60) if dur else ""
                    body += ('<a class="vod" href="/watch?v=%s.%s"><b>%s</b><small>%s</small></a>'
                             % (plat.vod_key, quote(vid, safe="~"), html.escape(title), d))
            elif not why:
                body += '<p class="note">Nessun video salvato (o %s non ha risposto).</p>' % plat.name
        if favs:
            body += "<h2>Preferiti</h2><div class=\"grid\">"
            for n in favs:
                pic = plat.preview(n)
                body += ('<div class="card" data-c="%s"><a class="go" href="%s?c=%s"><img %s alt="" loading="lazy">'
                         '<div class="t"><b>%s</b><small>controllo...</small></div></a><span class="badge">...</span>'
                         '<a class="x" href="%s?del=%s" title="togli">&times;</a></div>'
                         % (n, plat.path, n, ('src="%s"' % pic) if pic else "", n, plat.path, n))
            body += "</div>"
        if not ch:
            body += self.explore_html(plat, q, favs)
        page = with_nav(STREAMERS_HTML, plat.live_key if plat is not TWITCH else "tw", self.who == "admin")
        for k, v in (("__LABEL__", plat.name), ("__COLOR__", plat.color), ("__PATH__", plat.path),
                     ("__HOST__", host), ("__LIVEKEY__", plat.live_key), ("__BODY__", body)):
            page = page.replace(k, v)
        self.html_out(page)

    def explore_html(self, plat, q, favs):
        """Dirette disponibili adesso: filtri per lingua e categoria, griglia delle dirette."""
        esc = html.escape
        hdr = self.headers.get("Cookie")
        lang = (q.get("lang") or [cookie_value(hdr, "dt_xlang") or "it"])[0]
        lang = lang if lang in ("it", "all") else "it"
        if q.get("lang"):
            self.add_header("Set-Cookie", cookie_hdr("dt_xlang", lang))
        cat = (q.get("cat") or [""])[0]
        cat = cat if re.match(r"^[a-z0-9-]{1,80}$", cat) else ""
        all_cats = bool(q.get("cats"))

        def link(**kw):
            d = {"cat": cat, "lang": lang}
            d.update(kw)
            return plat.path + "?" + "&".join("%s=%s" % (k, quote(str(v))) for k, v in d.items() if v)

        out = ['<h2>In diretta ora</h2><div class="chips">']
        out.append('<a href="%s"%s>Italiano</a><a href="%s"%s>Tutte le lingue</a><span class="sep"></span>' % (
            esc(link(lang="it")), ' class="on"' if lang == "it" else "",
            esc(link(lang="all")), ' class="on"' if lang == "all" else ""))
        try:
            cats = explore.categories(plat.live_key)
        except Exception as e:
            cats = []
            print("%s, categorie:" % plat.name, e, flush=True)
        out.append('<a href="%s"%s>Tutte</a>' % (esc(link(cat="")), ' class="on"' if not cat else ""))
        shown = cats[:14]
        if cat and cat not in [c["slug"] for c in shown]:
            hit = [c for c in cats if c["slug"] == cat] or [{"slug": cat, "name": cat.replace("-", " ").capitalize()}]
            shown = hit[:1] + shown
        for c in shown:
            out.append('<a href="%s"%s>%s</a>' % (esc(link(cat=c["slug"])), ' class="on"' if c["slug"] == cat else "",
                                                 esc(c["name"])))
        if len(cats) > 14:
            out.append('<a href="%s">altre categorie&hellip;</a>' % esc(link(cats=1)))
        out.append("</div>")
        if all_cats:
            out.append('<div class="cats">')
            for c in cats:
                pic = '<img src="%s" alt="" loading="lazy">' % esc(c["img"]) if c.get("img") else ""
                out.append('<a class="cat" href="%s">%s<span>%s</span></a>' % (esc(link(cat=c["slug"])), pic, esc(c["name"])))
            out.append("</div>")
            return "".join(out)
        try:
            rows = explore.streams(plat.live_key, cat, "" if lang == "all" else lang)
        except Exception as e:
            out.append('<p class="note" style="color:#fca5a5">Elenco delle dirette non disponibile: %s</p>' % esc(str(e)[:200]))
            return "".join(out)
        if not rows:
            out.append('<p class="note">Nessuna diretta%s in questo momento.</p>' % (" in italiano" if lang == "it" else ""))
            return "".join(out)
        out.append('<div class="grid">')
        here = link()
        for r in rows:
            fav = r["ch"] in favs
            pic = 'src="%s"' % esc(r["thumb"]) if r["thumb"] else ""
            out.append(
                '<div class="card live"><a class="go" href="/watch?v=%s.%s"><img %s alt="" loading="lazy">'
                '<div class="t"><b>%s</b><small>%s</small><small class="cat">%s</small></div></a>'
                '<span class="badge">&#9679; %s</span>%s</div>'
                % (plat.live_key, quote(r["ch"]), pic, esc(r["name"]), esc(r["title"]) or "&nbsp;", esc(r["cat"]),
                   viewers(r["viewers"]),
                   "" if fav else '<a class="x add" href="%s?add=%s&ret=%s" title="aggiungi ai preferiti">+</a>'
                   % (plat.path, quote(r["ch"]), quote(here))))
        out.append("</div>")
        return "".join(out)

    def raiplay_page(self, q):
        """RaiPlay: home (dirette, generi, blocchi), ricerca, genere, programma, episodi."""
        qq = (q.get("q") or [""])[0].strip()
        g = (q.get("g") or [""])[0]
        prog = raiplay.norm_path((q.get("p") or [""])[0])
        sel = raiplay.norm_path((q.get("s") or [""])[0])
        esc = html.escape

        def item(c):
            if c["kind"] == "video":
                href = "/watch?v=" + raiplay.video_key(c["path"])
            elif c["kind"] == "live":
                if c["path"] not in raiplay.LIVE_IDS:
                    return ""
                href = "/watch?v=rail." + c["path"]
            else:
                href = "/raiplay?p=" + quote(c["path"])
            pic = '<img src="%s" alt="" loading="lazy">' % esc(c["img"]) if c["img"] else '<div class="ph">%s</div>' % esc(c["title"][:2].upper())
            sub = "<small>%s</small>" % esc(c["sub"]) if c["sub"] else ""
            return '<a class="it%s" href="%s">%s<span>%s%s</span></a>' % (
                " live" if c["kind"] == "live" else "", href, pic, esc(c["title"]), sub)

        def grid(rows, cls="grid"):
            return '<div class="%s">%s</div>' % (cls, "".join(item(c) for c in rows))

        chips = '<div class="chips">%s</div>' % "".join(
            '<a href="/raiplay?g=%s"%s>%s</a>' % (slug, ' class="on"' if slug == g else "", esc(name))
            for name, slug in raiplay.GENRES)
        out = []
        try:
            if qq:
                rows = raiplay.search(qq)
                out.append("<h2>Ricerca: %s</h2>" % esc(qq))
                out.append(grid(rows) if rows else '<p class="note">Nessun programma con questo nome.</p>')
            elif g and g in dict((s, n) for n, s in raiplay.GENRES):
                out.append(chips)
                for title, rows in raiplay.genre(g):
                    out.append(("<h2>%s</h2>" % esc(title) if title else "") + grid(rows))
            elif prog:
                pr = raiplay.programme(prog)
                hero = '<h1>%s</h1><div class="hero">%s<p>%s</p></div>' % (
                    esc(pr["title"]), '<img src="%s" alt="" onerror="this.remove()">' % esc(pr["img"]) if pr["img"] else "", esc(pr["desc"][:600]))
                out.append(hero)
                if pr["film"]:
                    out.append('<a class="btn" href="/watch?v=%s">&#9654; Guarda</a>' % raiplay.video_key(pr["film"]))
                if pr["sets"]:
                    cur_set = sel if sel in [p for _, p in pr["sets"]] else pr["sets"][0][1]
                    if len(pr["sets"]) > 1:
                        out.append('<div class="chips" style="margin-top:12px">%s</div>' % "".join(
                            '<a href="/raiplay?p=%s&s=%s"%s>%s</a>' % (quote(prog), quote(sp), ' class="on"' if sp == cur_set else "", esc(n))
                            for n, sp in pr["sets"]))
                    eps = raiplay.episodes(cur_set)
                    out.append(grid(eps) if eps else '<p class="note">Nessun episodio disponibile.</p>')
                for title, rows in pr["blocks"]:
                    out.append(("<h2>%s</h2>" % esc(title) if title else "") + grid(rows))
                if not pr["film"] and not pr["sets"] and not pr["blocks"]:
                    out.append('<p class="note">Niente da guardare qui.</p>')
            else:
                out.append(chips)
                out.append("<h2>Dirette</h2>" + grid([{"kind": "live", "path": k, "title": n, "sub": "", "img": ""}
                                                       for n, k in raiplay.LIVES], "row"))
                for title, rows in raiplay.home()[:14]:
                    out.append(("<h2>%s</h2>" % esc(title) if title else "") + grid(rows, "row"))
        except Exception as e:
            print("raiplay:", e, flush=True)
            out.append('<p class="note" style="color:#fca5a5">RaiPlay non disponibile: %s</p>' % esc(str(e)[:200]))
        out.append('<p class="note" style="margin-top:20px">Molti contenuti RaiPlay si vedono solo dall\'Italia; '
                   'quelli protetti (DRM) non si possono riprodurre.</p>')
        return with_nav(RAIPLAY_HTML, "rai", self.who == "admin").replace("__Q__", esc(qq)).replace("__BODY__", "".join(out))

    # ---------- login ----------
    def page_login(self, msg="", status=200, admin=False):
        if admin:
            fill = {"__ACTION__": "/admin/login", "__TITLE__": "Admin", "__FIELD__": "password",
                    "__TYPE__": "password", "__PH__": "password admin", "__NOTE__": "",
                    "__LINK__": '<a href="/login">accesso con codice</a>'}
        else:
            note = "" if ACCESS["codes"] else "Nessun codice creato: il proprietario lo crea dalla pagina admin."
            fill = {"__ACTION__": "/login", "__TITLE__": "drive-tube", "__FIELD__": "code",
                    "__TYPE__": "text", "__PH__": "codice di accesso", "__NOTE__": note,
                    "__LINK__": '<a href="/admin">admin</a>'}
        fill["__MSG__"] = html.escape(msg)
        body = LOGIN_HTML
        for k, v in fill.items():
            body = body.replace(k, v)
        body = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def json_out(self, obj, status=200):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    # ---------- admin (GET) ----------
    def admin_get(self, u, path):
        hdr = self.headers.get("Cookie")
        if not ADMIN_PASS:
            body = ("<!doctype html><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
                    "<body style='background:#111;color:#eee;font-family:sans-serif;padding:20px;line-height:1.5'>"
                    "<h1>Pagina admin spenta</h1><p>Per attivarla aggiungi la password admin al servizio sull'EC2:</p>"
                    "<pre style='background:#222;padding:10px'>sudo systemctl edit drive-tube</pre>"
                    "<p>e scrivi:</p><pre style='background:#222;padding:10px'>[Service]\nEnvironment=YT_ADMIN=la-tua-password</pre>"
                    "<p>poi <code>sudo systemctl restart drive-tube</code>.</p></body>").encode("utf-8")
            self.send_response(503)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)
            return
        if not is_admin(hdr):
            if path.startswith("/admin/api/") or path in ("/admin/log", "/admin/report", "/admin/browser/shot"):
                self.json_out({"ok": False, "error": "accesso admin scaduto, ricarica la pagina"}, 403)
            else:
                self.page_login(admin=True)
            return
        if path == "/admin":
            body = (ADMIN_HTML.replace("__VER__", VERSION).replace("__MAXC__", str(MAX_PER_CODE))).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/admin/api/state":
            now = time.time()
            with SESSIONS_LOCK:
                sess = list(SESSIONS.values())
            rows = []
            for x in sorted(sess, key=lambda x: -x.seen):
                ff = x.state.get("ff")
                ff_alive = bool(ff and ff.poll() is None)
                rows.append({
                    "sid": x.sid, "who": x.who,
                    "playing": bool(x.url) and (ff_alive or now - x.seen < 30),
                    "vmode": x.state.get("vmode"), "ff": ff_alive,
                    "seen": now - x.seen, "err": x.state.get("err") or "",
                })
            with ACCESS_LOCK:
                codes = [dict(c) for c in ACCESS["codes"]]
            addrs = [{"if": n, "ip": ip, "hotspot": is_hotspot(n, ip)} for n, ip in local_ipv4()]
            self.json_out({"ok": True, "version": VERSION, "codes": codes, "sessions": rows,
                           "addrs": addrs, "port": PORT, "termux": IS_TERMUX})
            return
        if path == "/admin/api/m3u":
            self.json_out({"ok": True, "lists": live.list_info(), "default": live.DEFAULT_LISTS[0]["url"]})
            return
        if path == "/admin/api/update/check":
            self.json_out(check_update())
            return
        if path == "/admin/api/cookies":
            st = os.stat(COOKIES) if os.path.isfile(COOKIES) else None
            self.json_out({"present": bool(st), "size": st.st_size if st else 0,
                           "mtime": int(st.st_mtime) if st else 0, "mode": cookie_mode(),
                           "feed": home_feed(), "check": dict(COOKIE_CHECK), "browser": browser_status(),
                           "account": login_state()})
            return
        if path == "/admin/api/pot":
            st = pot_status()
            n = ACCESS.get("yt") or {}
            st["net"] = {"label": yt_net_label(n), "client": n.get("client", ""),
                         "ipv4": bool(n.get("ipv4")), "proxy": n.get("proxy", ""),
                         "proxy_ok": proxy_alive(n["proxy"]) if n.get("proxy") else None,
                         "auto": [yt_net_label(dict(o)) for o in (ACCESS.get("yt_ok") or []) if isinstance(o, dict)]}
            self.json_out(st)
            return
        if path == "/admin/api/ytdlp":
            self.json_out(dict(ytdlp_status(force=bool(parse_qs(u.query).get("force"))), full=ytdlp_full_state()))
            return
        if path == "/admin/browser/shot":
            try:
                img, _ = login_shot()
            except Exception as e:
                self.send_error(404, str(e)[:100])
                return
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(img)))
            self.end_headers()
            self.wfile.write(img)
            return
        if path == "/admin/api/browser":
            self.json_out(browser_job())
            return
        if path == "/admin/api/reports":
            self.json_out({"reports": list_reports()})
            return
        if path == "/admin/report":
            rid = (parse_qs(u.query).get("id") or [""])[0]
            text = read_report(rid)
            if text is None:
                self.send_error(404)
                return
            body = text.encode("utf-8", "replace")
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            if parse_qs(u.query).get("dl"):
                self.send_header("Content-Disposition", 'attachment; filename="drive-tube-%s.txt"' % rid)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/admin/log":
            try:
                lines = open(os.path.expanduser("~/yt.log")).read().splitlines()
            except Exception:
                lines = ["log non trovato: ~/yt.log"]
            lines = [x for x in lines if "GET /admin" not in x]
            body = "\n".join(lines[-500:]).encode("utf-8", "replace")
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return
        self.redirect("/admin")

    # ---------- POST ----------
    def do_POST(self):
        path = urlparse(self.path).path
        hdr = self.headers.get("Cookie")
        n = int(self.headers.get("Content-Length") or 0)
        if n > (20000000 if path == "/admin/cookies" else 2000000):
            self.send_error(413)
            return
        raw = self.rfile.read(n)
        if path == "/login":
            self.post_login(raw)
        elif path == "/report":
            if not self.enter(path):
                return
            try:
                try:
                    data = json.loads(raw.decode("utf-8") or "{}")
                except ValueError:
                    data = {}
                data = data if isinstance(data, dict) else {}
                client = data.get("client") if isinstance(data.get("client"), dict) else {}
                self.json_out({"ok": True, "id": save_report(cur(), str(data.get("note") or ""), client)})
            except Exception as e:
                _bprint("segnalazione non salvata:", e, flush=True)
                self.json_out({"ok": False, "error": str(e)}, 500)
            finally:
                _tls.s = None
        elif path == "/admin/login":
            self.post_admin_login(raw)
        elif path == "/admin/cookies":
            if not ADMIN_PASS or not is_admin(hdr):
                self.send_error(403)
                return
            self.post_cookies(raw, anon=parse_qs(urlparse(self.path).query).get("anon") == ["1"])
        elif path.startswith("/admin/api/"):
            if not ADMIN_PASS or not is_admin(hdr):
                self.json_out({"ok": False, "error": "accesso admin scaduto, ricarica la pagina"}, 403)
                return
            try:
                data = json.loads(raw.decode("utf-8") or "{}")
            except ValueError:
                data = {}
            self.admin_api(path[len("/admin/api/"):], data if isinstance(data, dict) else {})
        else:
            self.send_error(404)

    def post_login(self, raw):
        ip = self.client_ip()
        if login_blocked(ip):
            self.page_login("Troppi tentativi sbagliati: riprova tra qualche minuto.", 429)
            return
        code = (parse_qs(raw.decode("utf-8", "replace")).get("code") or [""])[0].strip().lower()
        label = code_label(code)
        if not label:
            login_failed(ip)
            _bprint("accesso negato da", ip, flush=True)
            self.page_login("Codice non valido.", 403)
            return
        _bprint("accesso:", label, "da", ip, flush=True)
        self.add_header("Set-Cookie", cookie_hdr("dt_code", code))
        sid = cookie_value(self.headers.get("Cookie"), "dt_sid")
        if not (len(sid) == 32 and all(c in "0123456789abcdef" for c in sid)):
            self.add_header("Set-Cookie", cookie_hdr("dt_sid", secrets.token_hex(16)))
        self.redirect("/home")

    def post_admin_login(self, raw):
        ip = self.client_ip()
        if not ADMIN_PASS:
            self.redirect("/admin")
            return
        if login_blocked(ip):
            self.page_login("Troppi tentativi sbagliati: riprova tra qualche minuto.", 429, admin=True)
            return
        pw = (parse_qs(raw.decode("utf-8", "replace")).get("password") or [""])[0]
        if not hmac.compare_digest(pw.encode(), ADMIN_PASS.encode()):
            login_failed(ip)
            _bprint("accesso admin negato da", ip, flush=True)
            self.page_login("Password sbagliata.", 403, admin=True)
            return
        _bprint("accesso admin da", ip, flush=True)
        self.add_header("Set-Cookie", cookie_hdr("dt_admin", admin_token(), 30 * 86400, strict=True))
        self.redirect("/admin")

    def admin_api(self, what, data):
        if what.startswith("m3u/"):
            err = ""
            if what == "m3u/add":
                err = live.m3u_add(str(data.get("name") or ""), str(data.get("url") or ""))
            elif what == "m3u/del":
                live.m3u_del(str(data.get("id") or ""))
            elif what == "m3u/reset":
                live.m3u_reset()
            elif what == "m3u/reload":
                rows, err = live.m3u_reload(str(data.get("id") or ""))
            else:
                err = "comando sconosciuto"
            self.json_out({"ok": not err, "error": err, "lists": live.list_info()})
            return
        if what == "code/add":
            label = str(data.get("label") or "").strip()[:40]
            code = str(data.get("code") or "").strip().lower()
            if not label:
                self.json_out({"ok": False, "error": "manca il nome"})
                return
            if code and not (4 <= len(code) <= 40 and all(c.isalnum() or c in "-_" for c in code) and code.isascii()):
                self.json_out({"ok": False, "error": "codice: da 4 a 40 tra lettere, numeri, - e _"})
                return
            with ACCESS_LOCK:
                code = code or new_code()
                if any(c.get("code") == code for c in ACCESS["codes"]):
                    self.json_out({"ok": False, "error": "codice gia' usato"})
                    return
                if label.lower() == "admin" or any((c.get("label") or "").lower() == label.lower() for c in ACCESS["codes"]):
                    self.json_out({"ok": False, "error": "nome gia' usato, scegline un altro"})
                    return
                ACCESS["codes"].append({"label": label, "code": code, "enabled": True, "created": int(time.time())})
                access_save()
            _bprint("admin: nuovo codice per", label, flush=True)
            self.json_out({"ok": True, "code": code})
            return
        if what in ("code/toggle", "code/del"):
            code = str(data.get("code") or "")
            with ACCESS_LOCK:
                hit = [c for c in ACCESS["codes"] if c.get("code") == code]
                if not hit:
                    self.json_out({"ok": False, "error": "codice non trovato"})
                    return
                if what == "code/del":
                    ACCESS["codes"] = [c for c in ACCESS["codes"] if c.get("code") != code]
                else:
                    hit[0]["enabled"] = not hit[0].get("enabled", True)
                access_save()
                label = hit[0].get("label")
                off = what == "code/del" or not hit[0].get("enabled", True)
            if off:
                # chi usava quel codice viene chiuso subito
                with SESSIONS_LOCK:
                    gone = [x for x in SESSIONS.values() if x.who == label and not code_label_any(label)]
                    for x in gone:
                        SESSIONS.pop(x.sid, None)
                for x in gone:
                    close_session(x)
            _bprint("admin:", what, label, flush=True)
            self.json_out({"ok": True})
            return
        if what == "session/stop":
            sid = str(data.get("sid") or "")
            with SESSIONS_LOCK:
                x = SESSIONS.pop(sid, None)
            if x:
                close_session(x)
            self.json_out({"ok": True, "msg": "sessione chiusa" if x else "sessione gia' chiusa"})
            return
        if what == "report/del":
            ok = delete_report(str(data.get("id") or ""))
            self.json_out({"ok": ok, "msg": "segnalazione eliminata" if ok else "", "error": "" if ok else "non trovata"})
            return
        if what == "update/install":
            try:
                new = install_update()
            except Exception as e:
                self.json_out({"ok": False, "error": str(e)}, 500)
                return
            self.json_out({"ok": True, "version": new})
            threading.Thread(target=restart_self, daemon=True).start()
            return
        if what == "ytdlp/full":
            try:
                v = ytdlp_full_install()
                if not IS_TERMUX:
                    v += ", curl_cffi " + pylib_install()
            except Exception as e:
                self.json_out({"ok": False, "error": str(e)[:300]}, 500)
                return
            _bprint("Kick pronto: yt-dlp completo", v, flush=True)
            self.json_out({"ok": True, "version": v})
            return
        if what == "ytdlp/update":
            try:
                v = ytdlp_update()
            except Exception as e:
                _bprint("aggiornamento yt-dlp fallito:", e, flush=True)
                self.json_out({"ok": False, "error": str(e)}, 500)
                return
            _bprint("yt-dlp aggiornato a", v, flush=True)
            self.json_out({"ok": True, "version": v})
            return
        if what == "browser/install":
            try:
                st = browser_install()
            except Exception as e:
                _bprint("installazione browser non riuscita:", e, flush=True)
                self.json_out({"ok": False, "error": str(e)})
                return
            self.json_out({"ok": True, "msg": "browser installato", "browser": st})
            return
        if what.startswith("browser/login/"):
            act = what[len("browser/login/"):]
            try:
                if act == "start":
                    r = login_start()
                elif act == "click":
                    r = login_click(float(data.get("x", 0)), float(data.get("y", 0)))
                elif act == "type":
                    r = login_type(str(data.get("text") or "")[:500])
                elif act == "key":
                    r = login_key(str(data.get("key") or ""))
                elif act == "done":
                    r = login_done()
                    ok = r["check"].get("ok")
                    r = dict(r, msg="accesso salvato: %d cookie dell'account. %s" % (
                        r["kept"], "YouTube riconosce l'account" if ok else (r["check"].get("msg") or "")))
                elif act == "close":
                    login_close()
                    r = {"msg": "browser chiuso"}
                elif act == "refresh":
                    r = account_refresh("a mano") or {"ok": False, "msg": "nessun account collegato (o accesso in corso)"}
                else:
                    raise RuntimeError("azione sconosciuta")
            except Exception as e:
                _bprint("login Google (%s):" % act, e, flush=True)
                self.json_out({"ok": False, "error": str(e)})
                return
            r = r if isinstance(r, dict) else {}
            r.setdefault("ok", True)
            self.json_out(r)
            return
        if what == "browser/cookies":
            started = browser_cookies_start()
            self.json_out({"ok": True, "started": started,
                           "msg": "browser avviato" if started else "c'e' gia' una prova in corso"})
            return
        if what == "cookies/check":
            r = cookies_check()
            self.json_out({"ok": True, "check": r,
                           "msg": {True: "cookie validi: account riconosciuto", False: "cookie NON validi: riesportali"}.get(r["ok"], r["msg"])})
            return
        if what == "cookies/mode":
            mode = data.get("mode")
            if mode not in ("off", "admin", "all"):
                self.json_out({"ok": False, "error": "scelta non valida"})
                return
            with ACCESS_LOCK:
                ACCESS["cookies"] = mode
                access_save()
            feed_cache.clear()
            _bprint("admin: cookie YouTube per", mode, flush=True)
            self.json_out({"ok": True})
            return
        if what == "home_feed/mode":
            mode = data.get("mode")
            if mode not in ("personal", "related"):
                self.json_out({"ok": False, "error": "scelta non valida"})
                return
            with ACCESS_LOCK:
                ACCESS["home_feed"] = mode
                access_save()
            feed_cache.clear()
            _bprint("admin: home feed", mode, flush=True)
            self.json_out({"ok": True})
            return
        if what == "cookies/delete":
            try:
                os.remove(COOKIES)
            except FileNotFoundError:
                pass
            feed_cache.clear()
            _bprint("admin: cookie YouTube cancellati", flush=True)
            self.json_out({"ok": True, "msg": "cookie cancellati"})
            return
        if what == "pot/plugin":
            try:
                where = pot_install_plugin()
            except Exception as e:
                _bprint("plugin PO token non installato:", e, flush=True)
                self.json_out({"ok": False, "error": str(e)}, 500)
                return
            _bprint("plugin PO token installato in", where, flush=True)
            self.json_out({"ok": True, "path": where})
            return
        if what == "pot/server":
            if not pot_install_begin():
                self.json_out({"ok": False, "error": "installazione gia' in corso"}, 409)
                return
            _bprint("admin: installo il server PO token", flush=True)
            self.json_out({"ok": True})
            return
        if what == "pot/test":
            r = pot_test()
            r["net"] = yt_net_label(ACCESS.get("yt") or {})
            self.json_out(r)
            return
        if what == "yt/diagnose":
            self.json_out({"ok": True, "results": yt_diagnose()})
            return
        if what == "yt/net":
            cur_net = dict(ACCESS.get("yt") or {})
            if "client" in data:
                c = str(data.get("client") or "")
                if c and not re.fullmatch(r"[a-z_]{2,30}", c):
                    self.json_out({"ok": False, "error": "client non valido"})
                    return
                cur_net["client"] = c
            if "ipv4" in data:
                cur_net["ipv4"] = bool(data.get("ipv4"))
            if "proxy" in data:
                px = str(data.get("proxy") or "").strip()
                if px and not re.fullmatch(r"(https?|socks5h?|socks4a?)://\S+", px):
                    self.json_out({"ok": False, "error": "proxy non valido: usa http://, https:// o socks5://"})
                    return
                cur_net["proxy"] = px
            with ACCESS_LOCK:
                ACCESS["yt"] = cur_net
                # una scelta fatta a mano vale piu' dell'ultima che ha funzionato
                ACCESS.pop("yt_last", None)
                access_save()
            feed_cache.clear()
            _bprint("admin: rete YouTube ->", yt_net_label(cur_net), flush=True)
            self.json_out({"ok": True, "msg": "salvato: " + yt_net_label(cur_net)})
            return
        if what == "restart":
            _bprint("admin: riavvio", flush=True)
            self.json_out({"ok": True})
            threading.Thread(target=restart_self, daemon=True).start()
            return
        self.json_out({"ok": False, "error": "azione sconosciuta"}, 404)

    def post_cookies(self, raw, anon=False):
        text = raw.decode("utf-8", "replace")
        if "filename=" in text:
            parts = text.split("\r\n\r\n", 1)
            if len(parts) == 2:
                text = parts[1].rsplit("\r\n--", 1)[0]
        if "youtube.com" not in text or "\t" not in text:
            self.send_response(400)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write("file non valido: servono i cookie di youtube.com in formato Netscape".encode("utf-8"))
            return
        text, kept, dropped = cookies_youtube_only(text, anon)
        if not kept:
            self.send_response(400)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write("nel file non ci sono cookie di youtube.com".encode("utf-8"))
            return
        fd = os.open(COOKIES, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(text)
        feed_cache.clear()
        _bprint("admin: cookie tenuti %d (youtube.com%s), scartati %d" % (kept, ", senza account" if anon else "", dropped), flush=True)
        with SESSIONS_LOCK:
            for x in SESSIONS.values():
                x.state["err"] = ""
        _bprint("admin: cookie YouTube caricati", flush=True)
        COOKIE_CHECK.update(t=0, ok=None, msg="")
        threading.Thread(target=cookies_check, daemon=True).start()  # verifica subito i nuovi cookie
        self.redirect("/admin")

    def log_message(self, *a):
        pass


def serve_https():
    # HTTPS facoltativo, su una porta separata: parte solo se trova il certificato.
    # Serve per le API del browser riservate alle pagine sicure (es. WebCodecs).
    cert = os.environ.get("YT_CERT") or os.path.expanduser("~/yt-cert/fullchain.pem")
    key = os.environ.get("YT_KEY") or os.path.expanduser("~/yt-cert/privkey.pem")
    if not (os.path.exists(cert) and os.path.exists(key)):
        print("https spento: certificato non trovato in", os.path.dirname(cert), flush=True)
        return
    port = int(os.environ.get("YT_HTTPS_PORT") or 8443)
    try:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cert, key)
        srv = QuietServer(("0.0.0.0", port), Handler)
        # handshake nel thread della richiesta, non nel ciclo che accetta le connessioni
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True, do_handshake_on_connect=False)
    except Exception as e:
        print("https non avviato:", e, flush=True)
        return
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    _bprint("https://0.0.0.0:%d/" % port, flush=True)


def main():
    _bprint("http://0.0.0.0:%d/" % PORT, flush=True)
    for name, ip in local_ipv4():
        _bprint("  da un altro dispositivo: http://%s:%d/  (%s%s)" % (
            ip, PORT, name, ", hotspot" if is_hotspot(name, ip) else ""), flush=True)
    print("codici attivi: %d, admin %s" % (
        sum(1 for c in ACCESS["codes"] if c.get("enabled", True)),
        "attivo" if ADMIN_PASS else "spento (manca YT_ADMIN)"), flush=True)
    threading.Thread(target=janitor, daemon=True).start()
    threading.Thread(target=pot_supervisor, daemon=True).start()
    threading.Thread(target=yt_autopilot, daemon=True).start()
    start_chunk_proxy()
    threading.Thread(target=refresh_supervisor, daemon=True).start()
    serve_https()
    try:
        QuietServer(("0.0.0.0", PORT), Handler).serve_forever()
    finally:
        stop_all()
