"""Proxy locale che scarica un URL HTTP a pezzi da 10 MB (YouTube rallenta le richieste
lunghe) e riprende da solo se la connessione cade. Generico: non sa nulla di YouTube."""
import urllib.request
import urllib.parse
import re
import secrets
import threading
import time
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from .config import UA
from .context import _tls, print
from .access import ACCESS
from .netutil import QuietServer, active_proxy, open_url


# ================= scaricamento a pezzi da YouTube =================
# ffmpeg scaricherebbe ogni stream con un'unica richiesta HTTP fino alla fine
# del file: YouTube dopo qualche MB rallenta o chiude la connessione, e con i
# video lunghi si vedono blocchi continui. Come fa yt-dlp, si scarica a pezzi
# da 10 MB: ffmpeg legge da questo piccolo proxy locale (solo 127.0.0.1), che
# chiede a YouTube un pezzo alla volta e, se una connessione cade, riprende
# dallo stesso byte senza che ffmpeg se ne accorga.
CHUNK = 10 << 20


_px = {}


_px_lock = threading.Lock()


_px_port = [0]


def px_url(url):
    """URL locale che serve `url` a pezzi; se il proxy non e' partito, `url`."""
    if not _px_port[0] or not url:
        return url
    tok = secrets.token_hex(8)
    now = time.time()
    with _px_lock:
        for k in [k for k, v in _px.items() if now - v["t"] > 6 * 3600]:
            _px.pop(k, None)
        _px[tok] = {"url": url, "t": now, "size": 0, "forbidden": False,
                    "s": getattr(_tls, "s", None), "slow": 0,
                    "ref": True, "chunk": CHUNK, "ok": False}
    return "http://127.0.0.1:%d/%s" % (_px_port[0], tok)


def px_forbidden(urls):
    """True se YouTube ha risposto 403 su uno di questi URL locali."""
    for u in urls or ():
        e = _px.get((u or "").rsplit("/", 1)[-1])
        if e and e["forbidden"]:
            return True
    return False


# Se YouTube risponde 403 gia' al primo pezzo si provano queste varianti, una
# dopo l'altra: (con Referer?, dimensione del pezzo). Un 403 che passa togliendo
# il Referer o chiedendo meno byte dice che l'URL e' buono ma YouTube non gradisce
# la richiesta; se non passa nessuna, l'URL stesso e' rifiutato (PO token, client,
# indirizzo IP diverso da quello che l'ha chiesto).
PX_VARIANTS = [(True, CHUNK), (False, CHUNK), (False, 1 << 20), (False, 256 << 10)]


def _px_nome(ref, chunk):
    return "%s, pezzi da %s" % ("con Referer" if ref else "senza Referer",
                                "%d MB" % (chunk >> 20) if chunk >= (1 << 20) else "%d KB" % (chunk >> 10))


def url_traits(url):
    """Descrizione dell'URL senza dati personali: client, formato, PO token, famiglia
    dell'indirizzo IP per cui vale (mai l'indirizzo, l'id del video o l'URL)."""
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
    g = lambda k: (q.get(k) or [""])[0]
    ip = g("ip")
    return "client=%s itag=%s pot=%s ip=%s%s" % (
        g("c") or "?", g("itag") or "?", "si" if g("pot") else "no",
        "v6" if ":" in ip else ("v4" if ip else "?"), " sabr" if g("sabr") else "")


def _px_get(e, a, b):
    """Una richiesta del pezzo a-b (ridotto alla dimensione scelta per questo stream)."""
    b = min(b, a + e["chunk"] - 1)
    headers = {"User-Agent": UA, "Range": "bytes=%d-%d" % (a, b)}
    if e["ref"]:
        headers["Referer"] = "https://www.youtube.com/"
    proxy = e["proxy"] if "proxy" in e else active_proxy((ACCESS.get("yt") or {}).get("proxy", ""))
    return open_url(e["url"], headers, 20, proxy)


def _px_varianti(e, a, b):
    """Primo pezzo rifiutato con 403: prova le altre varianti e ricorda la prima che passa."""
    prima = _px_nome(e["ref"], e["chunk"])
    for ref, chunk in PX_VARIANTS:
        if (ref, chunk) == (e["ref"], e["chunk"]):
            continue
        e["ref"], e["chunk"] = ref, chunk
        try:
            r = _px_get(e, a, b)
        except urllib.error.HTTPError as x:
            if x.code == 403:
                continue
            return None
        except Exception:
            return None
        e["ok"] = True
        print("stream youtube: 403 %s, passa %s (%s)" % (prima, _px_nome(ref, chunk), url_traits(e["url"])), flush=True)
        return r
    e["ref"], e["chunk"] = PX_VARIANTS[0]
    return None


def _px_open(e, a, b):
    """Apre il pezzo a-b, con 3 tentativi; su 403 si ferma subito (al primo pezzo
    prima prova le varianti). Passa dallo stesso proxy scelto in admin per yt-dlp
    (http, https o socks5): gli URL di YouTube valgono solo per l'indirizzo che li ha chiesti."""
    err = None
    for i in range(3):
        try:
            r = _px_get(e, a, b)
            e["ok"] = True
            return r
        except urllib.error.HTTPError as x:
            if x.code == 403:
                if not e["ok"]:
                    r = _px_varianti(e, a, b)
                    if r is not None:
                        return r
                    print("stream youtube: 403 anche cambiando Referer e dimensione dei pezzi (%s)"
                          % url_traits(e["url"]), flush=True)
                e["forbidden"] = True
                raise
            err = x
        except Exception as x:
            err = x
        time.sleep(1 + i)
    raise err


def probe_url(url, proxy=""):
    """Prova un URL come fara' il player: primo pezzo dal proxy a pezzi, con le sue
    varianti. (True, nota) se si scarica ("nota" dice la variante che serve, vuota se
    basta quella normale); (False, errore) altrimenti."""
    e = {"url": url, "ref": True, "chunk": CHUNK, "ok": False, "forbidden": False, "proxy": proxy}
    try:
        r = _px_open(e, 0, CHUNK - 1)
        try:
            r.read(1 << 20)  # un pezzo vero, non solo i primi byte
        finally:
            r.close()
    except urllib.error.HTTPError as x:
        return False, "HTTP %d (%s)" % (x.code, url_traits(url))
    except Exception as x:
        return False, str(x)[:80]
    if (e["ref"], e["chunk"]) != PX_VARIANTS[0]:
        return True, "solo %s" % _px_nome(e["ref"], e["chunk"])
    return True, ""


SLOW_KBPS = 150  # sotto questa velocita' un pezzo intero da YouTube e' sospetto


def px_speed(e, nbytes, secs):
    """Registra quando YouTube manda un pezzo molto piu' lentamente del normale:
    succede quando rallenta lo stream (di solito yt-dlp da aggiornare)."""
    if nbytes < (1 << 20) or secs <= 0:
        return
    kbps = nbytes / 1024.0 / secs
    if kbps < SLOW_KBPS:
        e["slow"] += 1
        print("stream youtube LENTO: %.0f KB/s (%.1f MB in %.0f s, %d volte) - prova ad aggiornare yt-dlp dall'admin"
              % (kbps, nbytes / 1048576.0, secs, e["slow"]), flush=True)


class ChunkProxy(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_GET(self):
        e = _px.get(self.path.lstrip("/"))
        if not e:
            self.send_error(404)
            return
        _tls.s = e.get("s")  # le righe di log vanno alla sessione che ha aperto lo stream
        try:
            self._serve(e)
        finally:
            _tls.s = None

    def _serve(self, e):
        m = re.match(r"bytes=(\d+)-(\d*)", self.headers.get("Range", ""))
        start = int(m.group(1)) if m else 0
        end = int(m.group(2)) if m and m.group(2) else None
        first = start + e["chunk"] - 1 if end is None else min(start + e["chunk"] - 1, end)
        try:
            r = _px_open(e, start, first)
        except urllib.error.HTTPError as x:
            print("stream youtube: HTTP %d" % x.code, flush=True)
            self.send_error(x.code)  # ffmpeg vede "403 Forbidden" e si riparte
            return
        except Exception as x:
            print("stream youtube:", x, flush=True)
            self.send_error(502)
            return
        mm = re.search(r"/(\d+)\s*$", r.headers.get("Content-Range", ""))
        if mm:
            e["size"] = int(mm.group(1))
        elif not e["size"]:
            mc = re.search(r"[?&]clen=(\d+)", e["url"])
            if mc:
                e["size"] = int(mc.group(1))
        total = e["size"]
        self.close_connection = True
        if not total:
            # dimensione sconosciuta: si passa la risposta cosi' com'e'
            self.send_response(200)
            self.send_header("Content-Type", r.headers.get("Content-Type", "application/octet-stream"))
            self.send_header("Connection", "close")
            self.end_headers()
            try:
                while True:
                    buf = r.read(65536)
                    if not buf:
                        break
                    self.wfile.write(buf)
            except Exception:
                pass
            r.close()
            return
        if start >= total:
            r.close()
            self.send_response(416)
            self.send_header("Content-Range", "bytes */%d" % total)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        last = total - 1 if end is None else min(end, total - 1)
        self.send_response(206 if m else 200)
        self.send_header("Content-Type", r.headers.get("Content-Type", "application/octet-stream"))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(last - start + 1))
        if m:
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, last, total))
        self.send_header("Connection", "close")
        self.end_headers()
        pos = start
        piece_at, piece_from = time.time(), start
        while pos <= last:
            if r is None:
                piece_at, piece_from = time.time(), pos
                try:
                    r = _px_open(e, pos, min(pos + e["chunk"] - 1, last))
                except Exception as x:
                    print("stream youtube: pezzo da %d non riuscito: %s" % (pos, x), flush=True)
                    return  # ffmpeg si riconnette da qui (o riparte con URL nuovi)
            try:
                while pos <= last:
                    buf = r.read(65536)
                    if not buf:
                        break
                    if pos + len(buf) - 1 > last:
                        buf = buf[:last - pos + 1]
                    try:
                        self.wfile.write(buf)
                    except Exception:
                        r.close()
                        return  # ffmpeg ha chiuso (seek, pausa, fine)
                    pos += len(buf)
            except Exception as x:
                print("stream youtube: connessione caduta a %d, riprendo: %s" % (pos, x), flush=True)
            r.close()
            r = None
            px_speed(e, pos - piece_from, time.time() - piece_at)


def start_chunk_proxy():
    try:
        srv = QuietServer(("127.0.0.1", 0), ChunkProxy)
    except Exception as x:
        print("proxy stream non avviato (ffmpeg scarica direttamente):", x, flush=True)
        return
    _px_port[0] = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
