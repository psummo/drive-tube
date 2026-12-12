"""Riproduzione per sessione: collega youtube (URL e info) a media (ffmpeg), gestisce avvio,
riavvio dopo errori/403, pausa, chiusura e pulizia delle sessioni."""
import os
import subprocess
import time
from collections import deque
from .context import (
    IDLE_CLOSE,
    MAX_PER_CODE,
    MAX_SESSIONS,
    OWNER,
    SESSIONS,
    SESSIONS_LOCK,
    Session,
    _bprint,
    _tls,
    bind,
    cur,
    lock,
    print,
    state,
    sthread,
)
from .config import UA
from .settings import C
from .youtube import (
    fallback_nets,
    forget_net,
    remember_net,
    remembered_net,
    yt_net_label,
    StreamError,
    channel_of,
    channel_videos,
    related_of,
    stream_urls,
    video_info,
)
from .chunkproxy import px_forbidden, px_url
from . import generic, live, raiplay
from .streamers import by_key
from .sources import resolve
from .media import (
    ensure_fifo,
    ffmpeg_cmd,
    pump_audio,
    pump_h264,
    pump_jpegs,
    read_err,
    stop_ff,
    unblock_fifo,
)


def kind():
    return (cur().src or {}).get("kind", "yt")


def platform():
    return by_key((cur().src or {}).get("plat", ""))[0]


def yt_here():
    """Id del video YouTube in riproduzione, o ""."""
    s = cur()
    return s.src.get("watch", "") if kind() == "yt" and s.url else ""


def open_watch(watch):
    """Apre la sorgente indicata da /watch?v= (YouTube, canale TV, Twitch).
    False se non la si riconosce."""
    r = resolve(watch)
    if not r:
        return False
    set_page(r[0], r[1])
    return True


def set_page(url, src=None):
    if src is None:
        src = resolve(url.split("v=")[-1][:11]) if "v=" in url else None
        src = src[1] if src else {"kind": "yt", "watch": ""}
    cur().url = url
    cur().src = src
    state['duration'] = 0
    state['seek_base'] = 0.0
    state['is_live'] = bool(src.get("live"))
    state['title'] = src.get("title", "")
    state['duration'] = src.get("dur") or 0
    # il client di ripiego scelto dopo un 403 valeva per quel video: il
    # successivo riparte dalla configurazione normale (prima restava, e un
    # client che vuole il PO token, come mweb, faceva fallire anche i video dopo)
    state['net'] = None
    state['net_mem'] = False
    state['url_cache'] = None
    sthread(fetch_duration).start()
    new_session(0)


def get_session(sid, who):
    drop = []
    with SESSIONS_LOCK:
        s = SESSIONS.get(sid)
        if s is not None and s.who != who:
            # stesso browser entrato con un altro codice: sessione nuova
            drop.append(SESSIONS.pop(sid))
            s = None
        if s is None:
            mine = sorted((x for x in SESSIONS.values() if x.who == who), key=lambda x: x.seen)
            while len(mine) >= MAX_PER_CODE:
                old = mine.pop(0)
                drop.append(SESSIONS.pop(old.sid))
            others = sorted(SESSIONS.values(), key=lambda x: x.seen)
            while len(others) >= MAX_SESSIONS:
                old = others.pop(0)
                drop.append(SESSIONS.pop(old.sid))
            s = Session(sid, who)
            SESSIONS[sid] = s
            _bprint("nuova sessione", s.tag, "(%d attive)" % len(SESSIONS), flush=True)
        s.seen = time.time()
    for d in drop:
        close_session(d)
    return s


def close_session(s):
    with SESSIONS_LOCK:
        if OWNER.get(s.who) == s.sid and s.sid not in SESSIONS:
            OWNER.pop(s.who, None)
    prev = getattr(_tls, "s", None)
    bind(s)
    try:
        with lock:
            state["gen"] += 1
            stop_ff()
        for path in (s.fifo_v, s.fifo_a):
            try:
                os.remove(path)
            except OSError:
                pass
        print("sessione chiusa", flush=True)
    finally:
        _tls.s = prev


def stop_all():
    with SESSIONS_LOCK:
        all_s = list(SESSIONS.values())
    for s in all_s:
        try:
            close_session(s)
        except Exception:
            pass


def janitor():
    while True:
        time.sleep(60)
        now = time.time()
        with SESSIONS_LOCK:
            old = [x for x in SESSIONS.values()
                   if now - x.seen > IDLE_CLOSE and not (x.state["ff"] and x.state["ff"].poll() is None)]
            for x in old:
                SESSIONS.pop(x.sid, None)
        for x in old:
            close_session(x)


def next_of_current():
    """Cosa proporre dopo: [{"href", "title", "thumb"}]."""
    src = cur().src or {}
    if src.get("kind") == "m3u":
        # gli altri canali della stessa lista, a partire da quello dopo
        rows, _ = live.channels(src["list"], wait=False)
        i = next((n for n, r in enumerate(rows) if r["key"] == src["row"]["key"]), -1)
        geo = src["row"].get("geo")
        order = rows[i + 1:] + rows[:max(i, 0)]
        out = [r for r in order if r.get("geo") == geo] or order
        return [{"href": "/watch?v=tv.%s.%s" % (src["list"], r["key"]), "title": r["name"], "thumb": r["logo"]}
                for r in out[:12]]
    if src.get("kind") == "stream":
        plat, name = platform(), src.get("channel")
        if not plat or not name:
            return []
        return [{"href": "/watch?v=%s.%s" % (plat.vod_key, vid), "title": title, "thumb": ""}
                for vid, title, dur in plat.vods(name)[:8]]
    if src.get("kind") == "rai":
        return [{"href": "/watch?v=" + raiplay.video_key(r["path"]),
                 "title": r["title"] + (" - " + r["sub"] if r["sub"] else ""), "thumb": r["img"]}
                for r in raiplay.next_after(src.get("rai_path", ""))]
    return [{"href": "/watch?v=" + x["id"], "title": x["title"],
             "thumb": "https://i.ytimg.com/vi/%s/hqdefault.jpg" % x["id"], "id": x["id"]}
            for x in _yt_next()]


def _yt_next():
    url = cur().url
    if not url or "v=" not in url:
        return []
    here = url.split("v=")[-1][:11]
    rows = [(vid, title) for vid, title in related_of(here) if vid != here]
    if len(rows) < 4:
        try:
            cid = channel_of(url)
            if cid:
                for vid, title in channel_videos(cid):
                    if vid != here and vid not in [x[0] for x in rows]:
                        rows.append((vid, title))
                    if len(rows) >= 8:
                        break
        except Exception as e:
            print("next canale", e, flush=True)
    return [{"id": vid, "title": title} for vid, title in rows[:8]]


def fetch_duration():
    url = cur().url
    if (state["duration"] or state.get("is_live")) and state.get("title") or not url:
        return
    if kind() == "m3u":
        # canale TV: sempre in diretta, nome dalla lista. Film di una lista
        # senza durata scritta: la chiede ffprobe al file
        src = cur().src or {}
        if not state["duration"] and not state.get("is_live"):
            ua, hdr = live.ff_headers(src["row"]) if src.get("row") else (None, "")
            d = probe_duration(url, ua, hdr)
            if d and cur().url == url:
                state["duration"] = d
                print("duration", d, flush=True)
        return
    if kind() == "stream":
        info = platform().info(url)
    elif kind() == "rai":
        info = generic.info(url)
    else:
        info = video_info(url)
    if cur().url != url or info is None:
        return  # nel frattempo e' stato aperto un altro video, o yt-dlp non ha risposto
    if info["title"]:
        state["title"] = info["title"]
    if info["is_live"]:
        state["is_live"] = True
        print("live stream rilevato", flush=True)
    elif info["duration"]:
        state["duration"] = info["duration"]
        print("duration", state["duration"], flush=True)
    else:
        print("duration sconosciuta", flush=True)


def probe_duration(url, ua=None, headers=""):
    cmd = ["ffprobe", "-v", "error", "-user_agent", ua or UA]
    if headers:
        cmd += ["-headers", headers]
    cmd += ["-protocol_whitelist", "http,https,tcp,tls,crypto,data", "-show_entries", "format=duration",
            "-of", "default=nw=1:nk=1", url]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        return int(float(p.stdout.strip().splitlines()[0]))
    except Exception:
        return 0


def now_pos():
    if state["paused"] or state["t_play"] is None:
        return state["seek_base"]
    return max(0.0, state["seek_base"] + (time.perf_counter() - state["t_play"]))


def h264_height():
    # quella scelta nelle impostazioni (fino a 1080p, il massimo H.264 di YouTube)
    return C("HEIGHT")


def ytdlp_format():
    if state["vmode"] == "h264":
        # solo H.264 (avc1), video e audio separati, fino alla risoluzione scelta
        # In coda gli stream unici (video+audio insieme): alcuni client di
        # ripiego (web_safari) hanno solo quelli, in HLS, e senza queste
        # alternative yt-dlp rispondeva "Requested format is not available"
        h = h264_height()
        return ("bv*[vcodec^=avc1][height<=%d]+ba/bv*[vcodec^=avc1][height<=720]+ba"
                "/b[vcodec^=avc1][height<=%d]/b[vcodec^=avc1][height<=720]" % (h, h))
    return "bv*[height<=720]+ba/bv*+ba/b"


URL_KEEP = 20 * 60   # URL di YouTube riusati per 20 minuti (salti nel video, ricarica della pagina)


def cached_urls(net):
    """URL gia' presi per questo video, formato e rete, se ancora buoni."""
    c = state.get("url_cache")
    if (c and c["url"] == cur().url and c["fmt"] == ytdlp_format() and c["net"] == net
            and time.time() - c["t"] < URL_KEEP):
        return c["urls"]
    return None


def ytdlp_urls(net=None, quiet=False):
    # net: rete/client diversi da quelli salvati (ripiego dopo un 403);
    # quiet: in caso di errore non tocca state["err"] (il client lo leggerebbe
    # e, per esempio, passerebbe a MJPEG mentre si stanno provando altri client)
    k = kind()
    if k == "m3u":
        if (cur().src or {}).get("row", {}).get("vod"):
            return [cur().src["row"]["url"]]
        try:
            v, a = live.stream_of(cur().src["row"], h264_height() if state["vmode"] == "h264" else 720,
                                  state["vmode"] == "h264")
            return [v, a] if a else [v]
        except live.LiveError as e:
            state["err"] = str(e)
            raise RuntimeError(state["err"])
    if k in ("stream", "rai"):
        max_h = h264_height() if state["vmode"] == "h264" else 720
        label = platform().name if k == "stream" else "RaiPlay"
        try:
            if k == "stream":
                return platform().stream_urls(cur().url, max_h)
            return generic.stream_urls(cur().url, max_h)
        except StreamError as e:
            state["err"] = "%s: %s" % (label, e)
            raise RuntimeError(state["err"])
    try:
        # il PO token serve a yt-dlp gia' dalla prima richiesta: se il server
        # bgutil sta partendo (o e' caduto) si aspetta che risponda
        from .potoken import pot_ready
        pot_ready()
        lst = stream_urls(cur().url, ytdlp_format(), net)
        state["url_cache"] = {"url": cur().url, "fmt": ytdlp_format(), "net": net, "t": time.time(), "urls": lst}
        return lst
    except StreamError as e:
        if quiet:
            raise
        if e.kind == "bot":
            state["err"] = "Verifica anti-bot di YouTube: controlla il PO token nella pagina admin."
        elif e.kind == "none":
            state["err"] = "Nessuno stream: video bloccato o non disponibile."
        elif state["vmode"] == "h264":
            # il client passa da solo a MJPEG quando vede questo errore
            state["err"] = "H264 non disponibile per questo video"
        else:
            state["err"] = "yt-dlp fallito. Controlla il log."
        raise RuntimeError(state["err"])


def arm_stop(reason):
    print(reason, "- ffmpeg resta aperto 8s", flush=True)
    state["hold_until"] = time.time() + 8
    def later():
        time.sleep(8)
        with lock:
            due = state.get("hold_until") or 0
            if not due or time.time() + 0.3 < due:
                return
            state["hold_until"] = 0
            state["gen"] += 1
            stop_ff()
            print("ffmpeg spento, nessuno in ascolto", flush=True)
    sthread(later).start()


def cancel_stop():
    if state.get("hold_until"):
        print("ffmpeg tenuto aperto", flush=True)
    state["hold_until"] = 0


def spawn_ff(gen, pos, vsrc, asrc, askip=0):
    ensure_fifo(cur().fifo_v)
    ensure_fifo(cur().fifo_a)
    state["v_made"] = 0
    state["a_read"] = 0
    state["urls"] = (vsrc, asrc)
    src = cur().src or {}
    if kind() == "yt":
        # solo gli stream di YouTube passano dal proxy a pezzi (taglia le
        # connessioni lunghe); dirette HLS e Twitch vanno a ffmpeg cosi' come sono
        # (le playlist HLS no: i pezzi elencati dentro ffmpeg li scarica da se')
        hls = lambda u: ".m3u8" in u or "/manifest/" in u
        pv = vsrc if hls(vsrc) else px_url(vsrc)
        pa = pv if asrc == vsrc else (asrc if hls(asrc) else px_url(asrc))
        opts = {}
    else:
        pv, pa = vsrc, asrc
        ua, hdr = live.ff_headers(src["row"]) if src.get("row") else (None, "")
        opts = {"generic": True, "live": bool(state.get("is_live")), "ua": ua, "headers": hdr}
    state["px_urls"] = (pv, pa)
    tail = deque(maxlen=12)
    p = subprocess.Popen(
        ffmpeg_cmd(pv, pa, pos, **opts),
        stdin=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    state["ff"] = p
    print("ffmpeg %s @ %.1fs url=%d" % (state["vmode"], pos, 1 if asrc == vsrc else 2), flush=True)
    pump = pump_h264 if state["vmode"] == "h264" else pump_jpegs
    threads = [sthread(pump, gen, cur().fifo_v)]
    if asrc:
        threads.append(sthread(pump_audio, gen, cur().fifo_a, askip))
    for t in threads:
        t.start()
    sthread(read_err, p, tail).start()
    sthread(watch_ff, gen, p, pos, threads, tail).start()
    if kind() == "yt":
        sthread(note_net_ok, gen, p).start()


def note_net_ok(gen, p):
    # lo stream e' partito davvero (10 s di video da questo ffmpeg): la rete
    # usata diventa quella da cui partono i prossimi video
    t0 = time.time()
    while time.time() - t0 < 120:
        if state["gen"] != gen or state["ff"] is not p or p.poll() is not None:
            return
        if state["v_made"] >= 300:
            try:
                remember_net(state.get("net"))
            except Exception as e:
                print("rete YouTube non salvata:", e, flush=True)
            return
        time.sleep(1)


def watch_ff(gen, p, pos, threads, tail):
    # Sorveglia ffmpeg. Se si chiude prima della fine del video (YouTube che
    # taglia la connessione, URL scaduto, 403) riparte dal punto esatto in cui
    # si era fermato, senza svuotare le code: il browser non se ne accorge.
    p.wait()
    unblock_fifo(cur().fifo_v)
    unblock_fifo(cur().fifo_a)
    for t in threads:
        while t.is_alive() and state["gen"] == gen:
            t.join(timeout=1)
    with lock:
        if state["gen"] != gen or state["ff"] is not p:
            return
        if state["vmode"] == "h264":
            # tempo dell'ultimo frame arrivato (vale anche tra un riavvio e l'altro)
            mx = state.get("v_maxpts")
            made = max(pos, mx + 1.0 / 30) if mx is not None else pos
        else:
            made = pos + state["v_made"] / float(C("FPS"))
        apos = pos + state["a_read"] * 8.0 / (C("AUDIO_KBPS") * 1000)
        dur = state["duration"] or 0
        rc = p.returncode
        is_live = state.get("is_live")
        if rc == 0 and not is_live and (not dur or made >= dur - 3 or (state["v_made"] == 0 and pos >= dur - 30)):
            state["ff_done"] = gen
            print("ffmpeg finito a %.0fs" % made, flush=True)
            return
        print("ffmpeg interrotto a %.1fs su %ds (codice %s, %d frame)" % (made, dur, rc, state["v_made"]), flush=True)
        for line in list(tail)[-3:]:
            print("  ff:", line[:240], flush=True)
        if made - pos >= 10:
            state["fails"] = 0
        else:
            state["fails"] = state.get("fails", 0) + 1
        fails = state["fails"]
        if fails >= 6:
            if kind() == "yt":
                state["err"] = "403 dopo %d tentativi: YouTube interrompe lo stream" % fails
            elif any("403" in line for line in tail):
                state["err"] = "Il canale rifiuta la connessione (403): probabilmente si vede solo dall'Italia"
            else:
                state["err"] = "Lo stream si interrompe di continuo (%d tentativi)" % fails
            print(state["err"], flush=True)
            return
        urls = state.get("urls")
        state["ff"] = None
        forbidden = any("403" in line for line in tail) or px_forbidden(state.get("px_urls"))
        if forbidden:
            state["url_cache"] = None
        cur_net = state.get("net")
        if forbidden and state.get("net_mem") and kind() == "yt":
            # la configurazione ricordata non va piu': si torna subito alla
            # normale, e da li' la solita catena di ripiego
            print("403 con %s (ricordata): torno alla configurazione normale" % yt_net_label(cur_net), flush=True)
            state["net"] = cur_net = None
            state["net_mem"] = False
            state["fails"] = fails = 1
            forget_net()
    time.sleep(min(fails, 5) + 0.5)
    if forbidden or fails >= 2 or not urls:
        # 403: lo stesso URL verrebbe rifiutato di nuovo, se ne prendono di
        # nuovi subito; dal secondo 403 di fila si prova un altro client
        cands = [(cur_net, False)]
        if forbidden and fails >= 2 and kind() == "yt":
            cands = [(n, True) for n in fallback_nets(cur_net)[fails - 2:]]
        lst = None
        for net, alt in cands:
            try:
                lst = ytdlp_urls(net, quiet=alt)
            except Exception as e:
                print("riavvio fallito%s: %s" % (" con " + yt_net_label(net) if alt else "", e), flush=True)
                continue
            if alt:
                print("403: provo %s" % yt_net_label(net), flush=True)
                state["net"] = net
            break
        if not lst:
            if forbidden and fails >= 2 and kind() == "yt":
                # nessun client di ripiego ha dato URL: prima il player restava a
                # girare senza dire niente
                state["err"] = ("YouTube rifiuta lo stream (403) con tutte le configurazioni valide provate. Riprova tra qualche "
                                "minuto; se succede spesso controlla PO token e cookie nella pagina admin.")
                print(state["err"], flush=True)
            return
        state["err"] = ""
        urls = (lst[0], lst[1] if len(lst) > 1 else lst[0])
    with lock:
        if state["gen"] != gen or state["ff"] is not None:
            return
        start, askip = made, int(max(0.0, apos - made) * C("AUDIO_KBPS") * 1000 / 8)
        if apos < made - 0.05:
            # audio rimasto indietro rispetto al video (succede quando la rete si
            # interrompe): prima si ripartiva dal video e il tratto di audio
            # mancante spariva, cosi' da li' in poi il suono andava in anticipo
            # sulle immagini. Ora si riparte dall'audio e il video gia' mandato
            # si scarta (H.264: per tempo; MJPEG: contando i frame)
            start, askip = apos, 0
            if state["vmode"] == "h264":
                state["v_dedupe"] = state.get("v_maxpts")
            else:
                state["v_drop"] = int(round((made - apos) * C("FPS")))
        print("riparto da %.1fs (video a %.1fs, audio a %.1fs)" % (start, made, apos), flush=True)
        spawn_ff(gen, start, urls[0], urls[1], askip)


def start_ff():
    # una sola partenza per sessione: un secondo /stream.mp3 (o un ffmpeg gia'
    # finito) non deve svuotare le code ne' rilanciare ffmpeg
    gen = state["gen"]
    if state.get("ff_gen") == gen:
        # un'altra richiesta (di solito /stream.h264) sta gia' avviando ffmpeg e
        # durante yt-dlp ha lasciato il lock: si aspetta che abbia finito. Prima
        # si tornava subito e /stream.mp3 rispondeva "no audio": al primo video
        # di ogni sessione si vedeva l'immagine senza suono
        t0 = time.time()
        while (state.get("ff_started") != gen and state.get("ff_gen") == gen
               and state["gen"] == gen and time.time() - t0 < 90):
            lock.release()
            time.sleep(0.05)
            lock.acquire()
        return
    stop_ff()
    state["ff_gen"] = gen
    state["fails"] = 0
    state["v_maxpts"] = None
    state["v_dedupe"] = None
    state["v_drop"] = 0
    pos = int(now_pos())
    net = state.get("net")
    mem = False
    if net is None and kind() == "yt":
        net = remembered_net()
        if net:
            state["net"] = net
            state["net_mem"] = mem = True
            print("parto da %s (l'ultima che ha funzionato)" % yt_net_label(net), flush=True)
    lock.release()
    try:
        # un salto nel video (o la pagina ricaricata) non chiede di nuovo gli URL
        # a YouTube: yt-dlp costa ogni volta diversi secondi. Se nel frattempo
        # sono scaduti, il 403 li fa riprendere subito (watch_ff)
        try:
            urls = (cached_urls(net) if kind() == "yt" else None) or ytdlp_urls(net, quiet=bool(mem))
        except Exception as e:
            if not mem:
                raise
            # la configurazione ricordata non da' piu' gli URL: si riprova
            # subito con quella normale e la si dimentica
            print("%s (ricordata) non va (%s): uso la configurazione normale" % (yt_net_label(net), e), flush=True)
            forget_net()
            net = None
            urls = ytdlp_urls(None)
            lock.acquire()
            if state["gen"] == gen:
                state["net"] = None
                state["net_mem"] = False
            lock.release()
    except Exception:
        lock.acquire()
        if state["gen"] == gen:
            state["ff_gen"] = -1
        raise
    lock.acquire()
    if state["gen"] != gen:
        return
    vsrc = urls[0]
    asrc = urls[1] if len(urls) > 1 else urls[0]
    state["has_audio"] = True
    state["seek_base"] = float(pos)
    state["t_play"] = time.perf_counter()
    state["paused"] = False
    state["err"] = ""
    spawn_ff(gen, pos, vsrc, asrc)
    state["ff_started"] = gen


def new_session(pos=None, vmode=None):
    with lock:
        if vmode in ("h264", "mjpeg"):
            state["vmode"] = vmode
        if pos is not None:
            state["seek_base"] = max(0.0, pos)
        state["t_play"] = None
        state["paused"] = False
        state["err"] = ""
        state["gen"] += 1
        stop_ff()
