"""Servire drive-tube sotto un sotto-percorso (es. https://casa.duckdns.org/drivetube/).

Con un reverse proxy (Caddy, nginx) che mette l'app sotto un prefisso, il browser
deve chiedere /drivetube/watch, ma le pagine e il codice usano indirizzi assoluti
come /watch. Il prefisso si sa in due modi:
  - YT_BASE_PATH=/drivetube (vale sempre, ha la precedenza);
  - l'intestazione X-Forwarded-Prefix che il proxy aggiunge a ogni richiesta
    (nginx, Traefik, Caddy con header_up), senza configurare niente nell'app.
Con un prefisso il server:
  - accetta le richieste sia con il prefisso (proxy che non lo toglie) sia senza
    (Caddy handle_path, nginx proxy_pass con "/" finale, Traefik StripPrefix);
  - aggiunge il prefisso agli indirizzi nelle pagine HTML in uscita (href, src,
    action, fetch(...), history.replaceState, ...), ai redirect (Location) e al
    Path dei cookie, cosi' non si mescolano con le altre app sullo stesso dominio.
Senza prefisso (installazione sulla radice, il default) non cambia niente.
"""
import os
import re


def _norm(p):
    p = (p or "").strip().strip("/")
    return "/" + p if p else ""


BASE_PATH = _norm(os.environ.get("YT_BASE_PATH"))

# un prefisso accettato dall'intestazione: solo pezzi di percorso semplici, cosi'
# un client che la manda a mano non puo' iniettare niente nelle pagine
_PREFIX_OK = re.compile(r"^(/[A-Za-z0-9._~-]+){1,5}$")


def request_base(headers):
    """Prefisso per questa richiesta: YT_BASE_PATH, se no X-Forwarded-Prefix, se no ""."""
    if BASE_PATH:
        return BASE_PATH
    p = (headers.get("X-Forwarded-Prefix") or "").split(",")[0].strip().rstrip("/")
    return p if len(p) <= 100 and _PREFIX_OK.match(p) and ".." not in p else ""

# primi pezzi degli indirizzi dell'app: solo questi si riscrivono, cosi' un testo
# che comincia per "/" (percorsi RaiPlay, titoli) resta com'e'
ROUTES = ("admin", "buf", "bye", "channel", "clog", "ctrl", "dur", "frametest", "h264", "h264test",
          "health", "home", "index.html", "keytest", "kick", "live", "login", "logout", "next",
          "prime", "raiplay", "ready", "report", "search", "status", "stream", "test", "title",
          "twitch", "wasmtest", "watch", "youtube")

# "/home", '/watch?v=', `/stream.mp3`, "/?watch=..."  dopo una virgoletta
_IN_QUOTES = re.compile(r"""(?<=["'`])/(?=(?:%s)(?![\w-])|\?)"""
                        % "|".join(re.escape(r) for r in sorted(ROUTES, key=len, reverse=True)))
# href="/" (la radice) solo dentro un attributo, non '/' qualsiasi nel JavaScript
_ROOT_ATTR = re.compile(r"""((?:href|src|action)\s*=\s*["'])/(?=["'])""")
_COOKIE_PATH = re.compile(r"(?i)(;\s*Path=)/(?=;|$)")


def _has(path, base):
    return path == base or path.startswith(base + "/") or path.startswith(base + "?")


def with_base(url, base):
    """/watch?v=x -> /drivetube/watch?v=x (solo indirizzi locali, non //host/...)."""
    if base and url.startswith("/") and not url.startswith("//") and not _has(url, base):
        return base + url
    return url


def strip_base(path, base):
    """/drivetube/watch -> /watch; /drivetube -> /; il resto com'e'."""
    if base and _has(path, base):
        path = path[len(base):]
        return path if path.startswith("/") else "/" + path
    return path


def rewrite_html(text, base):
    """Aggiunge il prefisso agli indirizzi dell'app dentro una pagina (o un pezzo) HTML."""
    if not base:
        return text
    text = _IN_QUOTES.sub(lambda m: base + "/", text)
    return _ROOT_ATTR.sub(lambda m: m.group(1) + base + "/", text)


def cookie_path(header, base):
    """Set-Cookie: ...; Path=/; ... -> Path=/drivetube"""
    if not base:
        return header
    return _COOKIE_PATH.sub(lambda m: m.group(1) + base, header)
