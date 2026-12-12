"""Acquisizione dati da YouTube tramite yt-dlp: ricerca, canali, feed personale, suggeriti,
informazioni su un video e URL degli stream. Non dipende da ffmpeg ne' dal player: si puo'
usare da solo per altro."""
import os
import re
import shutil
import subprocess
import tempfile
import time
import threading
from concurrent.futures import ThreadPoolExecutor
from .config import UA, COOKIES, feed_cache
from .context import in_session, print
from .access import ACCESS, ACCESS_LOCK, access_save, use_cookies
from .tools import find_node, ytdlp_bin
from .netutil import active_proxy


# Cookie che identificano l'account Google: senza questi resta solo il "visitatore"
COOKIE_ACCOUNT = re.compile(r"SID|LOGIN_INFO")


def cookies_youtube_only(text, anon=False):
    """Tiene solo i cookie di youtube.com (un export del browser contiene anche
    banca, posta, ecc.), uno per nome (il piu' recente). Con anon=True toglie
    anche quelli dell'account. Ritorna (testo, tenuti, scartati)."""
    best, dropped = {}, 0
    for line in text.splitlines():
        if not line.strip() or (line.startswith("#") and not line.startswith("#HttpOnly_")):
            continue
        p = line.split("\t")
        if len(p) != 7:
            dropped += 1
            continue
        dom = p[0][len("#HttpOnly_"):] if p[0].startswith("#HttpOnly_") else p[0]
        if not (dom == "youtube.com" or dom.endswith(".youtube.com")) or (anon and COOKIE_ACCOUNT.search(p[5])):
            dropped += 1
            continue
        key = (dom.lstrip("."), p[2], p[5])
        exp = int(p[4]) if p[4].isdigit() else 0
        if key in best:
            dropped += 1
            if exp <= best[key][0]:
                continue
        best[key] = (exp, line)
    out = "# Netscape HTTP Cookie File\n" + "".join(v[1] + "\n" for v in best.values())
    return out, len(best), dropped


# Rete verso YouTube, scelta dalla pagina admin: client di YouTube da usare,
# solo IPv4, proxy. Dagli IP dei server YouTube a volte blocca un client o gli
# indirizzi IPv6 ma non gli altri; la diagnosi in admin prova le combinazioni.
YT_VARIANTS = [
    ("", False), ("", True),
    ("tv", False), ("tv", True),
    ("mweb", False), ("web_safari", False), ("web_embedded", False), ("android_vr", True),
]


def yt_net(net=None):
    n = ACCESS.get("yt") if net is None else net
    n = n if isinstance(n, dict) else {}
    out = []
    if n.get("ipv4"):
        out.append("-4")
    if n.get("client"):
        out += ["--extractor-args", "youtube:player_client=" + n["client"]]
    # il proxy (per esempio il tunnel verso casa) si usa solo se e' vivo:
    # se cade si torna da soli all'IP del server
    if n.get("proxy") and active_proxy(n["proxy"]):
        out += ["--proxy", n["proxy"]]
    return out


def yt_net_label(n):
    t = ("client " + n["client"]) if n.get("client") else "client predefiniti"
    if n.get("ipv4"):
        t += ", solo IPv4"
    if n.get("proxy"):
        t += ", proxy"
    return t


def yt_cmd(*args, net=None, cookie_file=None, binary=None):
    """Comando yt-dlp con la rete scelta in admin e, se dato, un file di cookie.
    Per lanciarlo usare run_yt(), che gestisce i cookie in modo sicuro."""
    cmd = [binary or ytdlp_bin()]
    if cookie_file:
        cmd += ["--cookies", cookie_file]
    cmd += yt_net(net)
    # yt-dlp attiva da solo solo Deno: se c'e' soltanto Node va abilitato,
    # altrimenti alcune richieste a YouTube falliscono
    if not shutil.which("deno"):
        node, _ = find_node()
        if node:
            cmd += ["--js-runtimes", "node:" + node]
    cmd += list(args)
    return cmd


# ---- cookie: una copia per ogni yt-dlp, rotazioni riunite in modo sicuro ----
# yt-dlp a fine lavoro riscrive il file dei cookie con i valori che YouTube ha
# ruotato. Con piu' yt-dlp in parallelo (ricerca, feed, info del video...) uno
# poteva sovrascrivere le rotazioni di un altro con valori vecchi, o leggere il
# file mentre veniva scritto; Google, se vede riusare un cookie gia' ruotato,
# puo' chiudere la sessione. Ora ogni yt-dlp lavora su una copia privata e i
# cookie cambiati vengono riuniti nel file principale uno alla volta.
_ck_lock = threading.Lock()
_ck_stats = {"merged": 0, "t": 0.0}


def _ck_parse(text):
    out = {}
    for line in text.splitlines():
        if not line.strip() or (line.startswith("#") and not line.startswith("#HttpOnly_")):
            continue
        f = line.split("\t")
        if len(f) != 7:
            continue
        dom = f[0][len("#HttpOnly_"):] if f[0].startswith("#HttpOnly_") else f[0]
        out[(dom.lstrip("."), f[2], f[5])] = line
    return out


def cookies_write(text):
    """Sostituisce ~/cookies.txt (scrittura atomica, permessi 600, sotto il lucchetto)."""
    with _ck_lock:
        tmp = COOKIES + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, COOKIES)


def cookie_checkout():
    """(testo originale, percorso della copia privata) per un yt-dlp."""
    with _ck_lock:
        with open(COOKIES, encoding="utf-8", errors="replace") as f:
            text = f.read()
    fd, path = tempfile.mkstemp(prefix=".yt-cookies-", suffix=".txt", dir=os.path.dirname(COOKIES) or ".")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    return text, path


def cookie_checkin(original, path):
    """Riunisce nel file principale i cookie che yt-dlp ha cambiato nella copia."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            after = f.read()
    except OSError:
        return
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
    before = _ck_parse(original)
    changed = {k: v for k, v in _ck_parse(after).items() if before.get(k) != v}
    if not changed:
        return
    with _ck_lock:
        try:
            with open(COOKIES, encoding="utf-8", errors="replace") as f:
                master = _ck_parse(f.read())
        except OSError:
            return  # file cancellato dall'admin nel frattempo: non lo si ricrea
        master.update(changed)
        tmp = COOKIES + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("# Netscape HTTP Cookie File\n" + "".join(v + "\n" for v in master.values()))
        os.replace(tmp, COOKIES)
        _ck_stats["merged"] += len(changed)
        quiet = time.time() - _ck_stats["t"] < 600
        _ck_stats["t"] = _ck_stats["t"] if quiet else time.time()
    if not quiet:
        print("cookie YouTube aggiornati da YouTube e salvati (%d valori finora)" % _ck_stats["merged"], flush=True)


def run_yt(*args, net=None, cookies=None, binary=None, **kw):
    """Lancia yt-dlp (come subprocess.run). cookies=None: decide la sessione
    (use_cookies); True/False: forza (per la verifica in admin)."""
    want = use_cookies() if cookies is None else bool(cookies)
    original = path = None
    if want and os.path.isfile(COOKIES):
        try:
            original, path = cookie_checkout()
        except OSError as e:
            print("cookie non leggibili:", e, flush=True)
    try:
        return subprocess.run(yt_cmd(*args, net=net, cookie_file=path, binary=binary), **kw)
    finally:
        if path:
            cookie_checkin(original, path)


# ---- cache degli elenchi: si risponde subito, si aggiorna dietro le quinte ----
# Un elenco gia' caricato (ricerca, feed, canale, suggeriti) si mostra subito anche
# se ha piu' di 10 minuti, e intanto lo si ricarica in background per la volta
# dopo: la home non aspetta piu' yt-dlp per cose che ha gia' visto.
LIST_TTL = 600            # dopo 10 minuti un elenco si ricarica (in background)
LIST_KEEP = 24 * 3600     # oltre un giorno non lo si mostra piu'
_swr_pool = ThreadPoolExecutor(max_workers=3)
_swr_busy = set()
_swr_lock = threading.Lock()
_inflight = {}            # elenchi in caricamento adesso: chi arriva dopo aspetta quello


def cached_list(key, fn, *args):
    now = time.time()
    hit = feed_cache.get(key)
    if hit and now - hit[0] < LIST_TTL:
        return hit[1]
    if hit and hit[1] and now - hit[0] < LIST_KEEP:
        with _swr_lock:
            busy = key in _swr_busy
            _swr_busy.add(key)
        if not busy:
            def refresh():
                try:
                    rows = fn(*args)
                    if rows:
                        feed_cache[key] = (time.time(), rows)
                except Exception as e:
                    print("aggiornamento elenco non riuscito:", e, flush=True)
                finally:
                    with _swr_lock:
                        _swr_busy.discard(key)
            _swr_pool.submit(in_session(refresh))
        return hit[1]
    with _swr_lock:
        ev = _inflight.get(key)
        owner = ev is None
        if owner:
            ev = _inflight[key] = threading.Event()
    if not owner:
        # la stessa richiesta e' gia' partita (es. pagina e griglia della home insieme)
        ev.wait(180)
        hit = feed_cache.get(key)
        return hit[1] if hit else []
    try:
        rows = fn(*args)
        # un elenco vuoto (errore, blocco) si riprova dopo un minuto, non dopo 10
        feed_cache[key] = (time.time() if rows else time.time() - LIST_TTL + 60, rows)
        return rows
    finally:
        with _swr_lock:
            _inflight.pop(key, None)
        ev.set()


def search_yt(q):
    return cached_list(("s", q, use_cookies()), _search_fetch, q)


def _search_fetch(q):
    p = run_yt('--flat-playlist', '--print', '%(id)s\t%(title)s\t%(channel_id)s\t%(url)s', 'ytsearch16:' + q,
        text=True, capture_output=True,
    )
    rows = []
    for line in p.stdout.splitlines():
        parts = line.split('\t')
        if len(parts) < 2:
            continue
        vid, title = parts[0].strip(), parts[1].strip()
        url = parts[3].strip() if len(parts) > 3 else ''
        kind = 'channel' if vid.startswith('UC') or '/channel/' in url or '/@' in url else 'video'
        rows.append((vid, title, kind, url))
    return rows


def flat_rows(url, limit=8, start=1):
    end = start + limit - 1
    return cached_list((url, start, end, use_cookies()), _flat_fetch, url, start, end)


def _flat_fetch(url, start, end):
    try:
        p = run_yt(
                "--flat-playlist",
                "--playlist-start", str(start),
                "--playlist-end", str(end),
                "--print", "%(id)s\t%(title)s",
                url,
            text=True, capture_output=True, timeout=30,
        )
    except Exception as e:
        print("elenco non riuscito:", e, flush=True)
        return []
    rows = []
    for line in p.stdout.splitlines():
        if "\t" not in line:
            continue
        vid, title = line.split("\t", 1)
        vid = vid.strip()
        if len(vid) != 11:
            continue
        rows.append((vid, title.strip()))
    if not rows:
        err = (p.stderr or "")[-200:]
        print("elenco vuoto:", err, flush=True)
        # "Guarda piu' tardi" e "Mi piace" esistono solo per chi e' collegato:
        # se YouTube dice che non esistono, i cookie non valgono piu'
        if use_cookies() and re.search(r"list=(WL|LL)$", url) and "does not exist" in err:
            cookies_invalid("YouTube non riconosce piu' l'account (playlist personali inesistenti)")
    return rows


# ---- verifica dei cookie ----
COOKIE_CHECK = {"t": 0, "ok": None, "msg": ""}


def cookies_invalid(why):
    if COOKIE_CHECK["ok"] is not False:
        print("cookie YouTube NON piu' validi: %s. Riesportali (vedi pagina admin)." % why, flush=True)
    COOKIE_CHECK.update(t=time.time(), ok=False, msg=why)


def cookies_check():
    """Prova a leggere "Guarda piu' tardi" con i cookie: esiste solo per un
    utente collegato. Aggiorna e ritorna COOKIE_CHECK."""
    if not os.path.isfile(COOKIES):
        COOKIE_CHECK.update(t=time.time(), ok=None, msg="nessun file")
        return dict(COOKIE_CHECK)
    try:
        p = run_yt("--flat-playlist", "--playlist-end", "1", "--print", "%(id)s",
                   "https://www.youtube.com/playlist?list=WL", cookies=True,
            text=True, capture_output=True, timeout=60,
        )
    except Exception as e:
        COOKIE_CHECK.update(t=time.time(), ok=None, msg="verifica non riuscita: %s" % e)
        return dict(COOKIE_CHECK)
    err = p.stderr or ""
    if p.returncode == 0 and "does not exist" not in err:
        COOKIE_CHECK.update(t=time.time(), ok=True, msg="account riconosciuto")
    elif "does not exist" in err:
        cookies_invalid("YouTube non riconosce piu' l'account")
    elif "Sign in to confirm" in err or "not a bot" in err:
        COOKIE_CHECK.update(t=time.time(), ok=None, msg="YouTube chiede la verifica anti-bot: non si puo' dire")
    else:
        last = err.strip().splitlines()[-1][:160] if err.strip() else "errore sconosciuto"
        COOKIE_CHECK.update(t=time.time(), ok=None, msg="verifica non riuscita: " + last)
    print("verifica cookie YouTube:", COOKIE_CHECK["msg"], flush=True)
    return dict(COOKIE_CHECK)


def video_meta(vid):
    """(titolo, canale) di un video, da usare per cercare contenuti simili."""
    ck = ("m", vid, use_cookies())
    hit = feed_cache.get(ck)
    if hit and time.time() - hit[0] < 1800:
        return hit[1]
    p = run_yt("--print", "%(title)s\t%(channel)s", "--no-playlist",
               "https://www.youtube.com/watch?v=" + vid,
        text=True, capture_output=True,
    )
    title = chan = ""
    for line in p.stdout.splitlines():
        parts = line.split("\t")
        if parts and parts[0].strip() and parts[0].strip() != "NA":
            title = parts[0].strip()
            chan = parts[1].strip() if len(parts) > 1 and parts[1].strip() != "NA" else ""
            break
    feed_cache[ck] = (time.time(), (title, chan))
    return title, chan


def videos_from_search(query, exclude=None, limit=12):
    """Solo i video (niente canali) da una ricerca, escludendo alcuni id."""
    exclude = exclude or set()
    rows = []
    for r in search_yt(query):
        vid, title = r[0], r[1]
        kind = r[2] if len(r) > 2 else 'video'
        if kind == 'video' and vid and vid not in exclude:
            exclude.add(vid)
            rows.append((vid, title))
        if len(rows) >= limit:
            break
    return rows


def related_of(vid):
    # Su IP datacenter YouTube blocca playlist/mix e pagine canale (youtube:tab);
    # la ricerca invece passa. Cerchiamo video simili dal canale e dal titolo.
    if not vid:
        return []
    return cached_list(("r", vid, use_cookies()), _related_fetch, vid)


def _related_fetch(vid):
    title, chan = video_meta(vid)
    seen = {vid}
    rows = []
    for query in ([chan] if chan else []) + ([title] if title else []):
        rows += videos_from_search(query, seen, 12 - len(rows))
        if len(rows) >= 12:
            break
    return rows


ACCOUNT_SECTIONS = ("Iscrizioni", "Più tardi", "Mi piace", "Cronologia")


def account_sections():
    # elenchi lunghi apposta: la home ne pesca a caso anche i video piu' vecchi,
    # non sempre i primi (sono in cache e si aggiornano in background)
    jobs = [
        ("Iscrizioni", "https://www.youtube.com/feed/subscriptions", 1, 100),
        ("Più tardi", "https://www.youtube.com/playlist?list=WL", 1, 60),
        ("Mi piace", "https://www.youtube.com/playlist?list=LL", 1, 150),
        ("Cronologia", "https://www.youtube.com/feed/history", 1, 80),
    ]
    out = {}
    with ThreadPoolExecutor(max_workers=5) as pool:
        futs = {pool.submit(in_session(flat_rows), url, n, start): name for name, url, start, n in jobs}
        for fut in futs:
            name = futs[fut]
            try:
                rows = fut.result()
            except Exception as e:
                print("elenco home non riuscito:", e, flush=True)
                rows = []
            got = out.setdefault(name, [])
            have = set(v for v, t in got)
            for vid, title in rows:
                if vid not in have:
                    got.append((vid, title))
                    have.add(vid)
    return [(name, out.get(name) or []) for name in ACCOUNT_SECTIONS]


def similar_to(vid, title):
    """Video simili a uno di cui si conosce gia' il titolo (es. da "Mi piace"):
    una sola ricerca, senza chiedere a YouTube i dati del video."""
    if not title:
        return related_of(vid)
    return videos_from_search(title, {vid}, 10)


def channel_videos(cid, name=None):
    if cid.startswith('http'):
        url = cid.rstrip('/') + '/videos'
    elif cid.startswith('@'):
        url = 'https://www.youtube.com/' + cid + '/videos'
    else:
        url = 'https://www.youtube.com/channel/' + cid + '/videos'
    rows = flat_rows(url, 24)
    # pagina canale bloccata dall'IP (youtube:tab): ripieghiamo sulla ricerca
    if not rows and name:
        rows = videos_from_search(name, None, 12)
    return rows


# Client provati in ordine quando YouTube rifiuta lo stream (403) anche con URL
# appena presi: dagli IP dei server capita che un client venga respinto e un
# altro no.
FALLBACK_CLIENTS = ["tv", "web_safari", "mweb", "android_vr"]


def net_with_client(client):
    n = dict(ACCESS.get("yt") or {})
    n["client"] = client
    return n


def _same_net(a, b):
    return ((a.get("client") or "") == (b.get("client") or "")
            and bool(a.get("ipv4")) == bool(b.get("ipv4")))


def fallback_nets(cur_net):
    """Configurazioni (client + IPv4) da provare, una dopo l'altra, quando YouTube
    rifiuta lo stream. Si usano solo quelle che la diagnosi ha trovato valide
    (ACCESS["yt_ok"]), senza la configurazione che sta gia' fallendo; se la
    diagnosi non e' ancora stata fatta si ripiega sull'elenco fisso di client.
    Il proxy salvato resta quello scelto in admin."""
    base = dict(ACCESS.get("yt") or {})
    cur = cur_net or base
    ok = ACCESS.get("yt_ok")
    if isinstance(ok, list) and ok:
        cands = [dict(base, client=o.get("client", ""), ipv4=bool(o.get("ipv4")))
                 for o in ok if isinstance(o, dict)]
    else:
        cands = [net_with_client(c) for c in FALLBACK_CLIENTS]
    return [n for n in cands if not _same_net(n, cur)]


# Ultima configurazione con cui uno stream e' davvero partito (almeno 10 s di
# video). Il video dopo, anche in un'altra sessione o dopo un riavvio, parte da
# quella: prima ogni video ripartiva dalla configurazione normale e, se YouTube
# la rifiutava, rifaceva tutta la catena di 403 e cambi di client (5-7 s di
# yt-dlp per tentativo, quasi un minuto prima di vedere qualcosa). Dura 12 ore;
# se quella configurazione fallisce si torna subito alla normale.
YT_LAST_KEEP = 12 * 3600


def remembered_net():
    """La rete da cui partire per un nuovo video, se diversa da quella normale."""
    m = ACCESS.get("yt_last")
    if not isinstance(m, dict) or time.time() - (m.get("t") or 0) > YT_LAST_KEEP:
        return None
    base = dict(ACCESS.get("yt") or {})
    n = dict(base, client=m.get("client") or "", ipv4=bool(m.get("ipv4")))
    return None if _same_net(n, base) else n


def remember_net(net):
    """Lo stream e' partito con net (None: la configurazione normale)."""
    base = ACCESS.get("yt") or {}
    n = net or base
    with ACCESS_LOCK:
        old = ACCESS.get("yt_last")
        if _same_net(n, base):
            if old is None:
                return
            ACCESS.pop("yt_last", None)
            print("rete YouTube: la configurazione normale funziona di nuovo", flush=True)
        else:
            fresh = isinstance(old, dict) and _same_net(old, n) and time.time() - (old.get("t") or 0) < 3600
            if fresh:
                return
            ACCESS["yt_last"] = {"client": n.get("client") or "", "ipv4": bool(n.get("ipv4")), "t": time.time()}
            if not (isinstance(old, dict) and _same_net(old, n)):
                print("rete YouTube: i prossimi video partono da %s" % yt_net_label(n), flush=True)
        access_save()


def forget_net():
    with ACCESS_LOCK:
        if ACCESS.pop("yt_last", None) is not None:
            access_save()


# ---- un singolo video: informazioni e URL degli stream ----

class StreamError(RuntimeError):
    """yt-dlp non ha dato gli URL. kind: 'bot' (verifica anti-bot), 'none'
    (nessuno stream), 'failed' (altro errore, per esempio formato assente)."""

    def __init__(self, kind, detail):
        super().__init__(detail)
        self.kind = kind


# client di yt-dlp che non accettano cookie: con i cookie yt-dlp li salta e basta
NO_COOKIE_CLIENTS = ("android_vr", "ios", "android")


def stream_urls(page_url, fmt, net=None):
    """URL diretti degli stream (video e, se separato, audio) per il formato
    yt-dlp `fmt`. Solleva StreamError."""
    n = net if net is not None else ACCESS.get("yt")
    client = n.get("client", "") if isinstance(n, dict) else ""
    t0 = time.time()
    p = run_yt("-g", "--no-playlist", "--user-agent", UA, "-f", fmt, page_url, net=net,
        cookies=False if client in NO_COOKIE_CLIENTS else None,
        text=True, capture_output=True,
    )
    # quanto ci mette yt-dlp (PO token e sfida JavaScript compresi) a dare gli URL
    print("yt-dlp stream: %.1f s (%s, %s)" % (time.time() - t0, client or "client predefiniti",
                                              "ok" if p.returncode == 0 else "errore"), flush=True)
    if p.returncode != 0:
        err = p.stderr or ""
        print(err, flush=True)
        kind = "bot" if ("Sign in to confirm" in err or "not a bot" in err) else "failed"
        raise StreamError(kind, err.strip().splitlines()[-1][:200] if err.strip() else "yt-dlp fallito")
    warn = [x for x in (p.stderr or "").splitlines() if x.startswith("WARNING")]
    for x in warn[:4]:
        print("yt-dlp:", x[:220], flush=True)
    lines = [x for x in p.stdout.strip().splitlines() if x.startswith("http")]
    if not lines:
        raise StreamError("none", "nessuno stream")
    return lines


def video_info(page_url):
    """{"duration": secondi (0 se ignota), "is_live": bool, "title": str},
    oppure None se yt-dlp non risponde."""
    p = run_yt("--print", "%(duration)s\t%(is_live)s\t%(live_status)s\t%(title)s", "--no-playlist", page_url,
        text=True, capture_output=True,
    )
    for line in reversed(p.stdout.splitlines()):
        parts = line.strip().split("\t")
        if len(parts) < 2:
            continue
        print("info video:", repr(line.strip()), flush=True)
        title = "\t".join(parts[3:]).strip() if len(parts) > 3 else ""
        live = parts[1].strip().lower() in ("true", "1") or (len(parts) > 2 and parts[2].strip().lower() == "is_live")
        try:
            dur = int(float(parts[0]))
        except ValueError:
            dur = 0
        return {"duration": dur, "is_live": live, "title": "" if title == "NA" else title}
    print("info video non disponibili", (p.stderr or "")[-400:], flush=True)
    return None


def channel_of(page_url):
    """Id del canale (UC...) di un video, o ""."""
    try:
        p = run_yt("--print", "%(channel_id)s", "--no-playlist", page_url,
            text=True, capture_output=True, timeout=20,
        )
    except Exception as e:
        print("canale del video:", e, flush=True)
        return ""
    for line in p.stdout.splitlines():
        if line.strip().startswith("UC"):
            return line.strip()
    return ""
