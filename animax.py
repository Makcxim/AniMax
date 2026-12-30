#!/usr/bin/env python3
import base64
import gzip
import hashlib
import hmac
import html
import http.client
import json
import os
import re
import secrets
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import wait as futures_wait
from datetime import datetime
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import requests as _requests
from anime_parsers_ru import KodikParser, parser_kodik

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")
INDEX_FILE = os.path.join(STATIC_DIR, "index.html")


def load_config() -> dict:
    """config.json (путь - ANIMAX_CONFIG) и переменные окружения поверх него."""
    path = os.environ.get("ANIMAX_CONFIG") or os.path.join(BASE_DIR, "config.json")
    cfg = {}
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            cfg = json.load(f)
    env = {
        "host": os.environ.get("ANIMAX_HOST"),
        "port": os.environ.get("ANIMAX_PORT"),
        "base_path": os.environ.get("ANIMAX_BASE_PATH"),
        "data_dir": os.environ.get("ANIMAX_DATA_DIR"),
        "password": os.environ.get("ANIMAX_PASSWORD") or os.environ.get("ANIME_PASSWORD"),
        "shikimori_nick": os.environ.get("ANIMAX_SHIKIMORI_NICK"),
    }
    cfg.update({k: v for k, v in env.items() if v is not None})
    return cfg


CONFIG = load_config()
HOST = CONFIG.get("host", "127.0.0.1")
PORT = int(CONFIG.get("port", 8790))
PREFIX = "/" + str(CONFIG.get("base_path", "/anime")).strip("/") if str(CONFIG.get("base_path", "/anime")).strip("/") else ""
DEFAULT_NICK = CONFIG.get("shikimori_nick", "")
DATA_DIR = os.path.abspath(CONFIG.get("data_dir") or os.path.join(BASE_DIR, "data"))
os.makedirs(DATA_DIR, exist_ok=True)
DATA_FILE = os.path.join(DATA_DIR, "data.json")
SECRET_FILE = os.path.join(DATA_DIR, ".secret")

ANIME_PASSWORD = CONFIG.get("password", "")
KODIK_TOKEN_FILE = os.path.join(DATA_DIR, "kodik.token")
KODIK_TOKEN = os.environ.get("KODIK_TOKEN") or (open(KODIK_TOKEN_FILE, encoding="utf-8").read().strip() if os.path.exists(KODIK_TOKEN_FILE) else "")

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
SHIKI_BASE = "https://shikimori.io"
ANILIBRIA_BASE = "https://anilibria.top/api/v1"
MIRURO_BASE = "https://miruro.cx"
KODIK_BASE = "https://kodik-api.com"

# Upstream-прокси: через какие исходящие подключения сервер ходит к источникам и проксирует видео.
# Каждое - {"id", "label", "proxy"}: "proxy": null - напрямую с IP сервера, "socks5://host:port" - через SOCKS5.
# Порядок в конфиге = порядок перебора. id "direct" занят: так называется загрузка прямо в браузере.
UPSTREAMS = CONFIG.get("upstreams") or CONFIG.get("exits") or [{"id": "server", "label": "Сервер", "proxy": None}]


def _socks_addr(value):
    if not value:
        return None
    value = str(value)
    if "://" in value:
        scheme, value = value.split("://", 1)
        if scheme.lower() not in ("socks5", "socks5h"):
            raise ValueError(f"upstream: поддерживается только socks5://, а не {scheme}://")
    host, _, port = value.rstrip("/").rpartition(":")
    return (host or "127.0.0.1", int(port))


SOCKS_PROXIES = {u["id"]: _socks_addr(u.get("proxy", u.get("socks"))) for u in UPSTREAMS}
ROUTE_ORDER = [u["id"] for u in UPSTREAMS]
ROUTE_TTL = 86400  # 24 hours

_route_lock = threading.Lock()
_domain_routes = {}  # domain -> (via, expires_ts)

_data_lock = threading.Lock()
# Прочитать, поправить и записать data.json - одним действием: иначе два запроса сразу затирают правки друг друга
_edit_lock = threading.Lock()


def load_or_create_secret() -> bytes:
    if os.path.exists(SECRET_FILE):
        with open(SECRET_FILE, "r", encoding="utf-8") as f:
            val = f.read().strip()
            if val:
                return val.encode("utf-8")
    val = secrets.token_hex(32)
    fd, tmp = tempfile.mkstemp(dir=DATA_DIR, prefix=".secret.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(val)
        os.chmod(tmp, 0o600)
        os.replace(tmp, SECRET_FILE)
    except Exception:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return val.encode("utf-8")


SECRET_KEY = load_or_create_secret()


# --- Пользователи ---
# users.json: ник в нижнем регистре -> {"nick", "salt", "hash", "owner"}, заводит команда "animax.py user <ник>".
# Файла нет - один хозяин, вход по общему паролю. Данные хозяина - в data.json, остальных - в users/<ник>.json.

OWNER = "owner"
USERS_FILE = os.path.join(os.path.dirname(DATA_FILE), "users.json")
USERS_DIR = os.path.join(os.path.dirname(DATA_FILE), "users")
_users = {"mtime": None, "data": {}}


def load_users() -> dict:
    try:
        mtime = os.stat(USERS_FILE).st_mtime_ns
    except FileNotFoundError:
        # Логины были, а файл пропал: вход закрыт всем, а не открыт по старому общему паролю
        return {"": {"nick": "", "salt": "00", "hash": "-"}} if os.path.isdir(USERS_DIR) else {}
    if _users["mtime"] != mtime:
        with open(USERS_FILE, encoding="utf-8") as f:
            _users["data"] = json.load(f)
        _users["mtime"] = mtime
    return _users["data"]


def write_private(path: str, data: dict) -> None:
    """Файл с секретами: целиком или никак, читает только владелец службы."""
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".private.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except Exception:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def password_hash(password: str, salt: str) -> str:
    return hashlib.scrypt(password.encode("utf-8"), salt=bytes.fromhex(salt), n=2 ** 14, r=8, p=1).hex()


def user_save(nick: str, password: str, owner: bool) -> None:
    if nick.lower() == OWNER:
        raise ValueError(f"логин {OWNER} занят: так внутри называется хозяин")
    salt = secrets.token_hex(16)
    owner = owner or bool((load_users().get(nick.lower()) or {}).get("owner"))  # смена пароля роль не меняет
    users = {**{k: u for k, u in load_users().items() if k}, nick.lower(): {"nick": nick, "salt": salt, "hash": password_hash(password, salt), "owner": owner}}
    os.makedirs(USERS_DIR, exist_ok=True)
    write_private(USERS_FILE, users)


def user_login(login: str, password: str):
    """Кто вошёл: OWNER, ник в нижнем регистре или None."""
    users = load_users()
    if not users:
        return OWNER if hmac.compare_digest(password.encode("utf-8"), ANIME_PASSWORD.encode("utf-8")) else None
    key = login.strip().lower()
    u = users.get(key)
    # Для неизвестного логина считается то же самое: по времени ответа не угадать, есть ли он
    digest = password_hash(password, u["salt"] if u else "00" * 16)
    if not u or not hmac.compare_digest(digest, u["hash"]):
        return None
    return OWNER if u.get("owner") else key


def user_entry(user: str) -> dict:
    users = load_users()
    if user == OWNER:
        return next((u for u in users.values() if u.get("owner")), {})
    return users.get(user) or {}


def user_nick(user: str) -> str:
    return user_entry(user).get("nick") or (DEFAULT_NICK if user == OWNER else user)


def data_file(user: str) -> str:
    return DATA_FILE if user == OWNER else os.path.join(USERS_DIR, urllib.parse.quote(user, safe="") + ".json")


def default_data(user: str = OWNER) -> dict:
    return {
        "favorites": [],
        "playlists": {},
        "history": {},
        "watched": {},
        "settings": {"shikimori_nick": DEFAULT_NICK if user == OWNER else user_nick(user)},
    }


def _read_data(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        d = json.load(f)
    if not isinstance(d, dict):
        raise ValueError("в файле данных не словарь")
    return d


def _copy_whole(src: str, dst: str) -> None:
    """Копия появляется целиком или не появляется: обрыв посреди записи не оставит обрезанный файл."""
    shutil.copyfile(src, dst + ".tmp")
    os.replace(dst + ".tmp", dst)


def load_data(user: str = OWNER) -> dict:
    path = data_file(user)
    bak = path + ".bak"
    with _data_lock:
        d = None
        try:
            d = _read_data(path)
        except FileNotFoundError:
            pass
        except ValueError:
            os.replace(path, f"{path}.broken-{int(time.time())}")
        if d is None and os.path.exists(bak):
            # Файла нет или он повреждён - вчерашняя копия, а не пустые данные: их запись стёрла бы историю.
            # Копия не читается прямо сейчас (занята, сбой диска) - ошибка наверх: запрос не выполнится, но ничего не сотрётся
            try:
                d = _read_data(bak)
                _copy_whole(bak, path)
            except ValueError:
                os.replace(bak, f"{bak}.broken-{int(time.time())}")
        base = default_data(user)
        if d is None:
            return base
        for k, v in base.items():
            if k not in d or not isinstance(d[k], type(v)):
                d[k] = v
        return d


def save_data(data: dict, user: str = OWNER) -> None:
    path = data_file(user)
    with _data_lock:
        fd, tmp = tempfile.mkstemp(dir=DATA_DIR, prefix=".data.", suffix=".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            # Раз в сутки прежний файл остаётся копией
            bak = path + ".bak"
            if os.path.exists(path) and (not os.path.exists(bak) or time.time() - os.path.getmtime(bak) > 86400):
                _copy_whole(path, bak)
            os.replace(tmp, path)
        except Exception:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise


# --- Auth & HMAC ---

def make_session_token(user: str = OWNER) -> str:
    # Кусок хэша пароля: сменили пароль - прежние входы с ним перестают действовать
    payload = (f"user:{urllib.parse.quote(user, safe='')}:{user_entry(user)['hash'][:12]}" if load_users()
               else f"ok:{int(time.time())}")
    sig = hmac.new(SECRET_KEY, payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def verify_session_token(token: str) -> bool:
    if not token or "." not in token:
        return False
    payload, sig = token.rsplit(".", 1)
    expected = hmac.new(SECRET_KEY, payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, expected)


def sign_proxy_url(url: str, headers: dict, via: str) -> str:
    clean_headers = {
        k: v for k, v in (headers or {}).items()
        if k.lower() in ("referer", "origin", "user-agent") and v
    }
    obj = {"u": url, "h": clean_headers, "v": via}
    raw = json.dumps(obj, separators=(",", ":"), sort_keys=True).encode("utf-8")
    p = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    sig = hmac.new(SECRET_KEY, p.encode("ascii"), hashlib.sha256).hexdigest()[:32]
    return f"{PREFIX}/api/proxy?p={p}&s={sig}"


def verify_proxy_params(p: str, s: str):
    if not p or not s:
        return None
    expected = hmac.new(SECRET_KEY, p.encode("ascii"), hashlib.sha256).hexdigest()[:32]
    if not hmac.compare_digest(s, expected):
        return None
    pad = "=" * (-len(p) % 4)
    try:
        obj = json.loads(base64.urlsafe_b64decode(p + pad).decode("utf-8"))
        if not isinstance(obj, dict) or "u" not in obj:
            return None
        return obj
    except Exception:
        return None


def make_all_routes(url: str, headers: dict) -> dict:
    routes = {"direct": url}
    for via in ROUTE_ORDER:
        routes[via] = sign_proxy_url(url, headers, via)
    return routes


# --- SOCKS5 + TLS HTTP client ---

def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("SOCKS5 connection closed unexpectedly")
        buf.extend(chunk)
    return bytes(buf)


def socks5_connect(proxy_host: str, proxy_port: int, target_host: str, target_port: int, timeout: float) -> socket.socket:
    sock = socket.create_connection((proxy_host, proxy_port), timeout=timeout)
    sock.settimeout(timeout)
    try:
        # Greeting: VER=5, NMETHODS=1, METHOD=0 (no auth)
        sock.sendall(b"\x05\x01\x00")
        resp = _recv_exact(sock, 2)
        if resp != b"\x05\x00":
            raise ConnectionError(f"SOCKS5 auth failed: {resp!r}")

        # CONNECT with ATYP=3 (domain name resolved by proxy)
        host_bytes = target_host.encode("idna")
        if len(host_bytes) > 255:
            raise ValueError("Host name too long for SOCKS5")
        req = b"\x05\x01\x00\x03" + bytes([len(host_bytes)]) + host_bytes + struct.pack("!H", target_port)
        sock.sendall(req)

        hdr = _recv_exact(sock, 4)
        if hdr[0] != 5 or hdr[1] != 0:
            raise ConnectionError(f"SOCKS5 connect error code: {hdr[1]}")
        atyp = hdr[3]
        if atyp == 1:
            _recv_exact(sock, 4 + 2)
        elif atyp == 3:
            alen = _recv_exact(sock, 1)[0]
            _recv_exact(sock, alen + 2)
        elif atyp == 4:
            _recv_exact(sock, 16 + 2)
        else:
            raise ConnectionError(f"SOCKS5 unknown ATYP: {atyp}")
        return sock
    except Exception:
        sock.close()
        raise


class RoutedHTTPConnection(http.client.HTTPConnection):
    def __init__(self, host, port=None, timeout=15, via=None, use_ssl=False):
        super().__init__(host, port=port, timeout=timeout)
        self.via = via
        self.use_ssl = use_ssl

    def connect(self):
        port = self.port or (443 if self.use_ssl else 80)
        proxy = SOCKS_PROXIES.get(self.via)
        if proxy:
            sock = socks5_connect(proxy[0], proxy[1], self.host, port, self.timeout)
        else:
            sock = socket.create_connection((self.host, port), timeout=self.timeout)
            sock.settimeout(self.timeout)
        if self.use_ssl:
            ctx = ssl.create_default_context()
            sock = ctx.wrap_socket(sock, server_hostname=self.host)
        self.sock = sock


def get_route_order_for_domain(domain: str) -> list:
    now = time.time()
    with _route_lock:
        entry = _domain_routes.get(domain)
        if entry and entry[1] > now:
            preferred = entry[0]
            return [preferred] + [r for r in ROUTE_ORDER if r != preferred]
    return list(ROUTE_ORDER)


def remember_route_for_domain(domain: str, via: str) -> None:
    with _route_lock:
        _domain_routes[domain] = (via, time.time() + ROUTE_TTL)


def open_http_stream(url: str, headers: dict = None, via: str = None, timeout: float = 15, max_redirects: int = 5):
    cur_url = url
    req_headers = {"User-Agent": USER_AGENT, "Accept": "*/*"}
    if headers:
        req_headers.update(headers)

    for _ in range(max_redirects + 1):
        parsed = urllib.parse.urlsplit(cur_url)
        scheme = parsed.scheme.lower()
        if scheme not in ("http", "https"):
            raise ValueError(f"Unsupported scheme: {scheme}")
        host = parsed.hostname
        port = parsed.port or (443 if scheme == "https" else 80)
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query

        conn = RoutedHTTPConnection(host, port=port, timeout=timeout, via=via, use_ssl=(scheme == "https"))
        try:
            conn.request("GET", path, headers=req_headers)
            resp = conn.getresponse()
        except Exception:
            conn.close()
            raise

        if resp.status in (301, 302, 303, 307, 308):
            loc = resp.getheader("Location")
            resp.read()
            conn.close()
            if not loc:
                raise ConnectionError(f"Redirect {resp.status} without Location")
            cur_url = urllib.parse.urljoin(cur_url, loc)
            continue

        return conn, resp, cur_url

    raise ConnectionError("Too many redirects")


def fetch_bytes(url: str, headers: dict = None, via: str = None, timeout: float = 12):
    parsed = urllib.parse.urlsplit(url)
    domain = (parsed.hostname or "").lower()
    routes = [via] if via in SOCKS_PROXIES else get_route_order_for_domain(domain)
    last_err = missing = None
    req_headers = {"Accept-Encoding": "gzip"}
    if headers:
        req_headers.update(headers)

    for r in routes:
        conn = None
        try:
            conn, resp, final_url = open_http_stream(url, headers=req_headers, via=r, timeout=timeout)
            status = resp.status
            raw = resp.read()
            ce = (resp.getheader("Content-Encoding") or "").lower()
            conn.close()
            conn = None
            if ce == "gzip":
                raw = gzip.decompress(raw)
            if 200 <= status < 300:
                if b"<title>Just a moment" in raw[:4096]:
                    last_err = ConnectionError(f"Cloudflare challenge via {r}")
                    continue
                remember_route_for_domain(domain, r)
                return raw, final_url, r
            last_err = ConnectionError(f"HTTP {status} from {url} via {r}")
            if status == 404:
                missing = last_err
        except Exception as e:
            last_err = e
            if conn:
                try:
                    conn.close()
                except Exception:
                    pass
    # Сайт ответил "нет такого" - это ответ, а сбой следующего выхода его не отменяет
    raise missing or last_err or ConnectionError(f"Failed to fetch {url}")


def fetch_text(url: str, headers: dict = None, via: str = None, timeout: float = 12):
    raw, final_url, used_via = fetch_bytes(url, headers=headers, via=via, timeout=timeout)
    return raw.decode("utf-8", errors="replace"), final_url, used_via


def fetch_json(url: str, headers: dict = None, via: str = None, timeout: float = 12):
    text, final_url, used_via = fetch_text(url, headers=headers, via=via, timeout=timeout)
    return json.loads(text), final_url, used_via


# --- M3U8 Rewriter ---

def sign_proxy_prefix(base: str, headers: dict, via: str) -> str:
    """Подписанный префикс: /api/proxyd/<p>/<s>/ + любой хвост. Для DASH: сегменты в манифесте - шаблон ($Number$),
    каждый не подпишешь, а плеер сам дописывает их путь к BaseURL. В подписи - признак d (подпись обычной ссылки
    /api/proxy для префикса не годится) и папка с хостом."""
    parts = urllib.parse.urlsplit(base)
    if parts.scheme not in ("http", "https") or not parts.netloc or not parts.path.endswith("/"):
        raise ValueError("префикс прокси - только папка на хосте")
    clean = {k: v for k, v in (headers or {}).items() if k.lower() in ("referer", "origin", "user-agent") and v}
    raw = json.dumps({"u": base, "h": clean, "v": via, "d": 1}, separators=(",", ":"), sort_keys=True).encode("utf-8")
    p = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    sig = hmac.new(SECRET_KEY, p.encode("ascii"), hashlib.sha256).hexdigest()[:32]
    return f"{PREFIX}/api/proxyd/{p}/{sig}/"


def rewrite_mpd(content: str, base_url: str, headers: dict, via: str) -> str:
    """DASH-манифест через прокси. Абсолютные BaseURL - на подписанный префикс их папки (имя файла, если есть, остаётся
    хвостом); относительные вложенные не трогаем - плеер разрешит их от уже переписанного родителя. Абсолютных нет -
    вставляется папка самого манифеста."""
    def folder(u):
        sp = urllib.parse.urlsplit(u)
        return urllib.parse.urlunsplit((sp.scheme, sp.netloc, sp.path.rsplit("/", 1)[0] + "/", "", ""))

    def absolute(m):
        u = html.unescape(m.group(2).strip())
        sp = urllib.parse.urlsplit(u)
        tail = sp.path.rsplit("/", 1)[1] + (("?" + sp.query) if sp.query else "")
        return f"{m.group(1)}{html.escape(sign_proxy_prefix(folder(u), headers, via) + tail, quote=False)}</BaseURL>"
    out, n = re.subn(r"(<(?:\w+:)?BaseURL\b[^>]*>)\s*(https?://[^<]*)</(?:\w+:)?BaseURL>", absolute, content)
    if n:
        return out
    return re.sub(r"(<(?:\w+:)?MPD\b[^>]*>)", lambda m: m.group(1) + f"<BaseURL>{sign_proxy_prefix(folder(base_url), headers, via)}</BaseURL>", content, count=1)


def rewrite_m3u8(content: str, base_url: str, headers: dict, via: str) -> str:
    out_lines = []
    uri_re = re.compile(r'URI="([^"]+)"')
    for line in content.splitlines():
        s = line.strip()
        if not s:
            out_lines.append(line)
            continue
        if s.startswith("#"):
            if 'URI="' in s:
                def _repl(m):
                    abs_u = urllib.parse.urljoin(base_url, m.group(1))
                    return f'URI="{sign_proxy_url(abs_u, headers, via)}"'
                out_lines.append(uri_re.sub(_repl, line))
            else:
                out_lines.append(line)
        else:
            abs_u = urllib.parse.urljoin(base_url, s)
            out_lines.append(sign_proxy_url(abs_u, headers, via))
    return "\n".join(out_lines) + "\n"


# --- Source 1: Shikimori ---

_EN = "qwertyuiop[]asdfghjkl;'zxcvbnm,.`"
_RU = "йцукенгшщзхъфывапролджэячсмитьбюё"
_TO_RU = str.maketrans(_EN + _EN.upper(), _RU + _RU.upper())
_TO_EN = str.maketrans(_RU + _RU.upper(), _EN + _EN.upper())


def _fuzzy_norm(text: str) -> str:
    text = (text or "").lower().replace("ё", "е").replace("э", "е").replace("й", "и")
    return re.sub(r"[^a-zа-я0-9]+", " ", text).strip()


def _fuzzy_score(query: str, names: list) -> float:
    """Похожесть запроса на название: целиком и по лучшему куску названия той же длины (опечатки, части имени)."""
    import difflib
    q = _fuzzy_norm(query)
    best = 0.0
    for name in names:
        n = _fuzzy_norm(name)
        if not n or not q:
            continue
        if q in n:
            best = max(best, 1.0)
            continue
        best = max(best, difflib.SequenceMatcher(None, q, n).ratio())
        words = n.split()
        for i in range(len(words)):
            for j in range(i + 1, min(len(words), i + len(q.split()) + 2) + 1):
                best = max(best, difflib.SequenceMatcher(None, q, " ".join(words[i:j])).ratio())
    return best


def _search_variants(query: str) -> list:
    """Варианты запроса для неточного поиска: раскладка, обрезанные слова, отдельные слова."""
    q = query.strip()
    out = [q]
    swapped = q.translate(_TO_RU) if re.search(r"[a-z]", q, re.I) and not re.search(r"[а-я]", q, re.I) else q.translate(_TO_EN)
    if re.fullmatch(r"[^а-яА-Я]+", q) and re.search(r"[;',.\[\]`]|[^aeiouy\s]{4,}", q.lower()):
        out.append(q.translate(_TO_RU))
    words = [w for w in re.split(r"\s+", q) if len(w) > 3]
    if words:
        out.append(" ".join(w[:max(3, len(w) - 2)] for w in words))
    out += [w for w in words if len(w) > 4][:2]
    seen, res = set(), []
    for v in out:
        if v and v.lower() not in seen:
            seen.add(v.lower())
            res.append(v)
    return res[:4]


def shiki_search(query: str) -> list:
    """Поиск с опечатками: Shikimori ищет точно, поэтому при малом числе результатов пробуем варианты
    запроса и ранжируем всё по похожести названий."""
    found = {}
    variants = _search_variants(query)
    for i, v in enumerate(variants):
        try:
            items = shiki_get(f"/api/animes?search={urllib.parse.quote(v)}&limit=18&order=popularity", 3600)
        except Exception:
            items = []
        for rank, a in enumerate(items):
            found.setdefault(str(a.get("id")), (a, i, rank))
        if i == 0 and len(found) >= 8:
            break
    res = []
    for a, variant_idx, rank in found.values():
        img = (a.get("image") or {}).get("original") or (a.get("image") or {}).get("preview") or ""
        if img.startswith("/"):
            img = SHIKI_BASE + img
        aired = a.get("aired_on") or ""
        score = _fuzzy_score(query, [a.get("russian"), a.get("name"), a.get("russian", "").translate(_TO_EN)])
        res.append(({
            "id": str(a.get("id")),
            "name": a.get("name") or "",
            "russian": a.get("russian") or a.get("name") or "",
            "poster": img,
            "score": a.get("score") or "",
            "year": aired[:4] if aired else "",
            "episodes": a.get("episodes") or a.get("episodes_aired") or 0,
            "episodes_aired": a.get("episodes_aired") or 0,
            "status": a.get("status") or "",
            "kind": a.get("kind") or "",
        }, score - variant_idx * 0.05 - rank * 0.01))
    res.sort(key=lambda x: -x[1])
    return [r for r, sc in res if sc > 0.35][:18] or [r for r, _ in res][:18]


_FRANCHISE_KINDS = {"TV Сериал", "Фильм", "OVA", "ONA", "Спешл", "ТВ спешл", "TV Special"}


def shiki_franchise(shiki_id: str, user: str = OWNER) -> dict:
    """Порядок просмотра: тайтлы франшизы по дате выхода и мой статус по каждому."""
    data = shiki_get(f"/api/animes/{urllib.parse.quote(str(shiki_id))}/franchise", 6 * 3600)
    mine = {}
    nick = (load_data(user).get("settings") or {}).get("shikimori_nick") or user_nick(user)
    if nick:
        try:
            for r in shiki_rates(shiki_user(nick)["id"]):
                mine[str((r.get("anime") or {}).get("id"))] = {"status": r.get("status"), "episodes": r.get("episodes") or 0}
        except Exception:
            pass
    items = []
    for n in data.get("nodes") or []:
        if n.get("kind") not in _FRANCHISE_KINDS and str(n.get("id")) != str(shiki_id):
            continue
        img = n.get("image_url") or ""
        items.append({"id": str(n.get("id")), "name": n.get("name") or "", "year": n.get("year") or "",
                      "kind": n.get("kind") or "", "poster": img, "date": n.get("date") or 0,
                      "current": str(n.get("id")) == str(shiki_id), "my": mine.get(str(n.get("id")))})
    items.sort(key=lambda x: x["date"] or 9e12)
    return {"items": items}

def shiki_anime_detail(shiki_id: str) -> dict:
    a = shiki_anime(shiki_id)
    img = (a.get("image") or {}).get("original") or ""
    if img.startswith("/"):
        img = SHIKI_BASE + img
    desc = a.get("description") or ""
    desc = re.sub(r"\[/?[^\]]+\]", "", desc).strip()
    known = [{"id": str(shiki_id)}]
    with_genres(known)
    genres = known[0].get("genres") or [g.get("russian") or g.get("name") for g in (a.get("genres") or [])]
    aired = a.get("aired_on") or ""
    return {
        "id": str(a.get("id")),
        "mal_id": str(a.get("id")),
        "name": a.get("name") or "",
        "russian": a.get("russian") or a.get("name") or "",
        "english": (a.get("english") or [None])[0] or a.get("name") or "",
        "poster": img,
        "score": a.get("score") or "",
        "year": aired[:4] if aired else "",
        "episodes": a.get("episodes") or a.get("episodes_aired") or 0,
        "episodes_total": a.get("episodes") or 0,
        "episodes_aired": a.get("episodes_aired") or 0,
        "status": a.get("status") or "",
        "kind": a.get("kind") or "",
        "genres": genres,
        "description": desc,
    }


def shiki_user_list(nick: str, fresh: bool = False) -> dict:
    if fresh:
        for path in [p for p in list(_shiki_cache) if "/anime_rates" in p]:
            _shiki_cache.pop(path, None)
    hit = cached_feed("list:" + nick, 600, lambda: _user_list_build(nick), fresh)
    return {**hit["data"], "genres_pending": with_genres(*hit["data"].values()), "at": hit["at"]}


def _user_list_build(nick: str) -> dict:
    grouped = {"watching": [], "rewatching": [], "planned": [], "on_hold": [], "completed": [], "dropped": []}
    for r in shiki_rates(shiki_user(nick)["id"]):
        st = r.get("status") or "planned"
        card = shiki_card(r.get("anime") or {})
        grouped.setdefault(st, []).append({
            **card,
            "my_score": r.get("score") or 0,
            "episodes_watched": r.get("episodes") or 0,
            "episodes_total": card["episodes"] or card["episodes_aired"],
            "aired_status": card["status"],
            "status": st,
        })
    return grouped


# --- Source 2: Miruro (1:1 port of ani-cli 5.2.4) ---

def miruro_search(query: str) -> list:
    url = f"{MIRURO_BASE}/search?q={urllib.parse.quote(query)}"
    page, _, _ = fetch_text(url)
    m = re.search(r"items:\[(.*?)\],entityItems:", page, re.S)
    if not m:
        return []
    raw_items = m.group(1)
    chunks = re.split(r'\},\{id:"', raw_items)
    results = []
    for idx, ch in enumerate(chunks):
        if idx > 0:
            ch = '{id:"' + ch
        if not ch.endswith("}"):
            ch = ch + "}"
        m_id = re.search(r'^\{id:"([^"]+)"', ch)
        if not m_id:
            continue
        show_id = m_id.group(1)
        m_ext = re.search(r"external_ids:\{(.*?)\},title:\{(.*?)\},format:", ch, re.S)
        if not m_ext:
            continue
        ext_str, title_str = m_ext.group(1), m_ext.group(2)
        m_mal = re.search(r'mal:\["([^"]+)"\]', ext_str)
        m_al = re.search(r'anilist:\["([^"]+)"\]', ext_str)
        m_eng = re.search(r'english:"([^"]+)"', title_str)
        m_rom = re.search(r'romaji:"([^"]*)"', title_str)
        title = (m_eng.group(1) if m_eng else "") or (m_rom.group(1) if m_rom else "")
        results.append({
            "show_id": show_id,
            "mal_id": m_mal.group(1) if m_mal else "",
            "anilist_id": m_al.group(1) if m_al else "",
            "title": title,
        })
    return results


def miruro_episodes(show_id: str) -> list:
    url = f"{MIRURO_BASE}/watch/{urllib.parse.quote(show_id)}/x?ep=1"
    page, _, _ = fetch_text(url)
    nums = set()
    for m in re.finditer(r'(?:[,{;]number:|\.number=)([0-9]+(?:\.[0-9]+)?)', page):
        nums.add(m.group(1))
    return sorted(nums, key=lambda x: float(x))


def miruro_m3u8(playlist: str, base_url: str) -> tuple:
    if "#EXTM3U" not in playlist:
        return [], ""
    lines = [l.rstrip("\r") for l in playlist.splitlines()]
    audio_url = ""
    first_audio = ""
    for line in lines:
        if line.startswith("#EXT-X-MEDIA:") and "TYPE=AUDIO" in line:
            m_uri = re.search(r'URI="([^"]*)"', line)
            if m_uri:
                u = urllib.parse.urljoin(base_url, m_uri.group(1))
                if not first_audio:
                    first_audio = u
                if "DEFAULT=YES" in line:
                    audio_url = u
                    break
    if not audio_url:
        audio_url = first_audio

    variants = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("#EXT-X-STREAM-INF:"):
            m_res = re.search(r"RESOLUTION=[0-9]+x([0-9]+)", line)
            q = f"{m_res.group(1)}p" if m_res else "default"
            j = i + 1
            while j < len(lines) and (not lines[j].strip() or lines[j].startswith("#")):
                j += 1
            if j < len(lines):
                u = urllib.parse.urljoin(base_url, lines[j].strip())
                variants.append((q, u))
            i = j + 1
        else:
            i += 1
    if not variants:
        variants = [("default", base_url)]

    def _q_key(item):
        m = re.match(r"(\d+)", item[0])
        return int(m.group(1)) if m else 0

    variants.sort(key=_q_key, reverse=True)
    return variants, audio_url


def miruro_media(show_id: str, ep: str, mode: str = "sub") -> list:
    url = f"{MIRURO_BASE}/watch/{urllib.parse.quote(show_id)}/x?ep={urllib.parse.quote(str(ep))}"
    page, _, _ = fetch_text(url)
    idx_tracks = page.find("tracks:[")
    if idx_tracks == -1:
        return []
    hoisted = page[:idx_tracks]
    m_tracks = re.search(r"tracks:\[(.*?)\],config:", page[idx_tracks:], re.S)
    if not m_tracks:
        return []
    tracks_raw = m_tracks.group(1)
    wanted = ["dub"] if mode == "dub" else ["ssub", "sub"]
    results = []

    for kind in wanted:
        marker = f'{{track:"{kind}"'
        pos = tracks_raw.find(marker)
        if pos == -1:
            continue
        next_pos = tracks_raw.find('{track:"', pos + len(marker))
        track_chunk = tracks_raw[pos:next_pos] if next_pos != -1 else tracks_raw[pos:]

        prov_chunks = re.split(r'(?=\{provider:")', track_chunk)
        for prov in prov_chunks:
            if not prov.startswith('{provider:"'):
                continue
            sub_link = ""
            sub_candidates = []
            for sm in re.finditer(r'\{[^{}]*(?:language:"(?:en(?:-[^"]+|g)?|[Ee]nglish)"|label:"[Ee]nglish[^"]*")[^}]*\}', prov):
                block = sm.group(0)
                fm = re.search(r'file:"([^"]*)"', block)
                if fm:
                    is_def = bool(re.search(r'[,{]default:true[,}]', block))
                    sub_candidates.append((is_def, fm.group(1)))
            if not sub_candidates:
                vm = re.search(r'subtitles:([a-z])[,}]', prov)
                if vm:
                    vname = vm.group(1)
                    for sm in re.finditer(rf'{re.escape(vname)}\[\d+\]=\{{language:"en[^;]*', hoisted):
                        block = sm.group(0)
                        fm = re.search(r'file:"([^"]*)"', block)
                        if fm:
                            is_def = bool(re.search(r'[,{]default:true[,}]', block))
                            sub_candidates.append((is_def, fm.group(1)))
            if sub_candidates:
                defaults = [u for is_def, u in sub_candidates if is_def]
                sub_link = defaults[-1] if defaults else sub_candidates[0][1]

            srv_chunks = re.split(r'(?=\{server:")', prov)
            for srv in srv_chunks:
                if not srv.startswith('{server:"'):
                    continue
                nm = re.match(r'\{server:"([^"]+)"', srv)
                if not nm:
                    continue
                srv_name = nm.group(1)
                rm = re.search(r'Referer:"([^"]*)"', srv)
                om = re.search(r'Origin:"([^"]*)"', srv)
                refr = rm.group(1) if rm else ""
                origin = om.group(1) if om else ""
                if not origin and refr:
                    m_or = re.match(r"(https?://[^/]+)", refr)
                    if m_or:
                        origin = m_or.group(1)
                hdrs = {}
                if refr:
                    hdrs["Referer"] = refr
                if origin:
                    hdrs["Origin"] = origin

                stm = re.search(r'streams:\[([^\]]*)\]', srv)
                if not stm:
                    continue
                s_chunks = re.split(r'\},\{url:"', stm.group(1))
                for sidx, st in enumerate(s_chunks):
                    if sidx > 0:
                        st = '{url:"' + st
                    um = re.search(r'url:"([^"]+)"', st)
                    if not um:
                        continue
                    s_url = um.group(1)
                    fmt_m = re.search(r'format:"([^"]+)"', st)
                    is_hls = bool(fmt_m and "hls" in fmt_m.group(1))
                    if is_hls:
                        try:
                            pl_text, _, _ = fetch_text(s_url, headers=hdrs, timeout=10)
                            variants, audio_u = miruro_m3u8(pl_text, s_url)
                        except Exception:
                            variants, audio_u = [("auto", s_url)], ""
                        for q, v_url in variants:
                            results.append({
                                "server": srv_name,
                                "quality": q,
                                "hls": True,
                                "urls": make_all_routes(v_url, hdrs),
                                "subtitle": make_all_routes(sub_link, hdrs) if sub_link else None,
                                "audio": make_all_routes(audio_u, hdrs) if audio_u else None,
                            })
                    else:
                        qm = re.search(r'quality:"([^"]+)"', st)
                        q = qm.group(1) if qm else "default"
                        results.append({
                            "server": srv_name,
                            "quality": q,
                            "hls": False,
                            "urls": make_all_routes(s_url, hdrs),
                            "subtitle": make_all_routes(sub_link, hdrs) if sub_link else None,
                            "audio": None,
                        })
        if results:
            break
    return results


# --- Source 3: AniLibria API v1 ---

def anilibria_search(query: str) -> list:
    url = f"{ANILIBRIA_BASE}/app/search/releases?query={urllib.parse.quote(query)}"
    data, _, _ = fetch_json(url)
    if not isinstance(data, list):
        return []
    out = []
    for r in data[:8]:
        name = r.get("name") or {}
        out.append({
            "id": r.get("id"),
            "alias": r.get("alias") or "",
            "title": name.get("main") or name.get("english") or "",
            "english": name.get("english") or "",
            "year": r.get("year") or "",
            "episodes_total": r.get("episodes_total") or 0,
        })
    return out


def anilibria_release(release_id: str) -> dict:
    url = f"{ANILIBRIA_BASE}/anime/releases/{urllib.parse.quote(str(release_id))}"
    r, _, _ = fetch_json(url)
    eps = []
    for e in (r.get("episodes") or []):
        qualities = []
        for label, key in [("1080p", "hls_1080"), ("720p", "hls_720"), ("480p", "hls_480")]:
            u = e.get(key)
            if u:
                qualities.append({"quality": label, "hls": True, "urls": make_all_routes(u, {})})
        op = e.get("opening") or {}
        ed = e.get("ending") or {}
        eps.append({
            "ordinal": e.get("ordinal"),
            "name": e.get("name") or "",
            "opening": {"start": op.get("start"), "stop": op.get("stop")},
            "ending": {"start": ed.get("start"), "stop": ed.get("stop")},
            "streams": qualities,
        })
    return {"id": r.get("id"), "episodes": eps}


# --- Source 4: Kodik ---

def kodik_search(shikimori_id: str = "", title: str = "") -> list:
    params = {"token": KODIK_TOKEN, "with_episodes": "true"}
    if shikimori_id:
        params["shikimori_id"] = str(shikimori_id)
    elif title:
        params["title"] = title
    else:
        return []
    url = f"{KODIK_BASE}/search?{urllib.parse.urlencode(params)}"
    data, _, used_via = fetch_json(url, timeout=12)
    results = []
    for item in (data.get("results") or []):
        link = item.get("link") or ""
        if link.startswith("//"):
            link = "https:" + link
        tr = item.get("translation") or {}
        results.append({
            "id": item.get("id"),
            "title": item.get("title") or "",
            "translation_id": tr.get("id"),
            "translation": tr.get("title") or "Неизвестно",
            "translation_type": tr.get("type") or "",
            "episodes_count": item.get("episodes_count") or 0,
            "quality": item.get("quality") or "",
            "link": link,
            "via": used_via,
        })
    return results


# --- Kodik: озвучки и прямые потоки через AnimeParsers (github.com/YaNesyTortiK/AnimeParsers) ---
# Kodik отдаёт плеер только из России: выходы перебираются как везде, удачный запоминается на сутки.

_kodik_lock = threading.Lock()


class _ProxiedRequests:
    """Подменяет requests внутри parser_kodik: часть его запросов идёт без proxies."""

    def __init__(self, proxy):
        self.proxies = {"http": proxy, "https": proxy} if proxy else None

    def get(self, url, **kw):
        kw.setdefault("proxies", self.proxies)
        kw.setdefault("timeout", 15)
        return _requests.get(url, **kw)

    def post(self, url, **kw):
        kw.setdefault("proxies", self.proxies)
        kw.setdefault("timeout", 15)
        return _requests.post(url, **kw)


_kodik_parsers = {}


def kodik_call(fn):
    global KODIK_TOKEN
    last_err = None
    for via in get_route_order_for_domain("kodikplayer.com"):
        sp = SOCKS_PROXIES[via]
        proxy = f"socks5h://{sp[0]}:{sp[1]}" if sp else None
        with _kodik_lock:
            parser_kodik.requests = _ProxiedRequests(proxy)
            try:
                if not KODIK_TOKEN:
                    KODIK_TOKEN = KodikParser.get_token(proxy=proxy)
                    with open(KODIK_TOKEN_FILE, "w", encoding="utf-8") as f:
                        f.write(KODIK_TOKEN)
                # Парсер живёт между вызовами: в нём кэш страниц плеера и адреса запроса ссылок,
                # без него каждая серия заново скачивает плеер и его скрипт
                parser = _kodik_parsers.get((proxy, KODIK_TOKEN))
                if parser is None:
                    parser = _kodik_parsers[(proxy, KODIK_TOKEN)] = KodikParser(token=KODIK_TOKEN, proxy=proxy, validate_token=False)
                result = fn(parser)
            except Exception as e:
                last_err = e
                continue
            finally:
                parser_kodik.requests = _requests
        remember_route_for_domain("kodikplayer.com", via)
        return result
    raise last_err or ConnectionError("Kodik недоступен")


def kodik_translations(shikimori_id: str, id_type: str = "shikimori") -> list:
    items = kodik_call(lambda p: p.translations(str(shikimori_id), id_type))
    out = []
    for t in items:
        rng = t.get("series_range") or (0, 0)
        out.append({
            "id": str(t.get("id")),
            "title": re.sub(r"\s*\(\d+ эп\.\)$", "", t.get("name") or ""),
            "type": "subtitles" if "убтитр" in (t.get("type") or "") else "voice",
            "episodes": rng[1] if rng else 0,
        })
    return out


def kodik_stream(shikimori_id: str, ep: str, translation_id: str, id_type: str = "shikimori") -> dict:
    link, max_q, segments = kodik_call(lambda p: p.get_link(str(shikimori_id), id_type, int(float(ep or 0)), str(translation_id)))
    streams = []
    for q in (1080, 720, 480, 360):
        if q <= int(max_q):
            url = "https:" + link + f"{q}.mp4:hls:manifest.m3u8"
            streams.append({"quality": f"{q}p", "hls": True, "urls": make_all_routes(url, {})})
    skips = [{"type": "op" if start < 300 else "ed", "start": start, "end": end} for start, end in segments]
    return {"streams": streams, "skips": skips}


def aniskip(mal_id: str, ep: str, duration: str) -> list:
    params = [("types[]", "op"), ("types[]", "ed"), ("episodeLength", str(int(float(duration or 0))))]
    url = f"https://api.aniskip.com/v2/skip-times/{urllib.parse.quote(str(mal_id))}/{urllib.parse.quote(str(ep))}?{urllib.parse.urlencode(params)}"
    try:
        data, _, _ = fetch_json(url)
    except Exception:
        return []
    out = []
    for r in (data.get("results") or []):
        iv = r.get("interval") or {}
        out.append({"type": r.get("skipType") or "op", "start": iv.get("startTime"), "end": iv.get("endTime")})
    return out


# --- Популярность озвучек (просмотры на YummyAnime) и серии, где опенинг новый (MyAnimeList) ---

YUMMY_BASE = "https://api.yani.tv"
MAL_BASE = "https://myanimelist.net"


def voice_views(shiki_id: str) -> list:
    """Сколько раз смотрели каждую озвучку, по убыванию: [{"title", "type", "views"}]."""
    found, _, _ = fetch_json(f"{YUMMY_BASE}/anime?shikimori_ids={shiki_id}", headers=SHIKI_UA)
    out = {}
    for a in found.get("response") or []:
        if str((a.get("remote_ids") or {}).get("shikimori_id")) != str(shiki_id):
            continue
        rows, _, _ = fetch_json(f"{YUMMY_BASE}/anime/{int(a['anime_id'])}/videos", headers=SHIKI_UA)
        for v in rows.get("response") or []:
            kind, _, title = ((v.get("data") or {}).get("dubbing") or "").partition(" ")
            if title.strip():
                key = (title.strip(), "sub" if kind.lower().startswith("субтитр") else "voice")
                out[key] = out.get(key, 0) + int(v.get("views") or 0)
    return [{"title": t, "type": k, "views": n} for (t, k), n in sorted(out.items(), key=lambda x: -x[1])]


def opening_starts(shiki_id: str) -> list:
    """Серии, с которых начинается каждый новый опенинг. Номера аниме на Shikimori и MyAnimeList совпадают."""
    page, _, _ = fetch_text(f"{MAL_BASE}/anime/{shiki_id}", headers=SHIKI_UA)
    a = page.find("Opening Theme")
    if a < 0:
        return [1]
    part = page[a:page.find("Ending Theme", a)]
    return sorted({1, *(int(n) for n in re.findall(r"\(eps?\s*(\d+)", re.sub(r"<script.*?</script>", "", part, flags=re.S)))})


def watch_extra(shiki_id: str) -> dict:
    def get(name, ttl, fn, empty):
        try:
            return cached_feed(f"{name}:{shiki_id}", ttl, lambda: fn(shiki_id))["data"]
        except Exception:
            return empty  # сайт не ответил - без этих данных смотреть можно
    with ThreadPoolExecutor(max_workers=2) as pool:
        voices = pool.submit(get, "voices", 3 * 86400, voice_views, [])
        openings = pool.submit(get, "openings", 7 * 86400, opening_starts, [1])
        return {"voices": voices.result(), "openings": openings.result()}


# --- Единый слой источников: поиск тайтла в источнике по shikimori_id, озвучки, серии, потоки ---
# Порядок источников - по успешности (data.json source_stats), его обновляет POST /api/watch/report.

_lib_locks = {}


def lib_call(module, domain: str, fn):
    """Вызов парсера AnimeParsers через выходы: подменяет requests модуля на запросы через SOCKS."""
    lock = _lib_locks.setdefault(module.__name__, threading.Lock())
    last_err = None
    for via in get_route_order_for_domain(domain):
        sp = SOCKS_PROXIES[via]
        proxy = f"socks5h://{sp[0]}:{sp[1]}" if sp else None
        with lock:
            module.requests = _ProxiedRequests(proxy)
            try:
                result = fn(proxy)
            except Exception as e:
                last_err = e
                continue
            finally:
                module.requests = _requests
        remember_route_for_domain(domain, via)
        return result
    raise last_err or ConnectionError(f"{domain} недоступен")


def _norm(s: str) -> str:
    return re.sub(r"[^a-zа-яё0-9]+", "", (s or "").lower().replace("ё", "е"))


def _eps_list(n) -> list:
    try:
        n = int(n or 0)
    except (TypeError, ValueError):
        n = 0
    return [str(i) for i in range(1, n + 1)]


_meta_cache = {}
_meta_lock = threading.Lock()


def anime_meta(shiki_id: str) -> dict:
    # Источники ищутся параллельно, а Shikimori режет частые запросы: карточку берём один раз под замком.
    with _meta_lock:
        hit = _meta_cache.get(shiki_id)
        if hit and hit[1] > time.time():
            return hit[0]
        for attempt in range(3):
            try:
                meta = media_detail(shiki_id)
                break
            except Exception:
                if attempt == 2:
                    raise
                time.sleep(1.5)
        _meta_cache[shiki_id] = (meta, time.time() + 6 * 3600)
        return meta


def _aired(meta) -> int:
    return int(meta.get("episodes_aired") or 0) or int(meta.get("episodes") or 0) or 1


# Kodik

def kodik_find(meta):
    voices = kodik_translations(meta["id"])
    if not voices:
        return None
    return {"ref": meta["id"], "voices": voices, "episodes": _eps_list(max(v["episodes"] for v in voices) or _aired(meta))}


_kodik_search_cache = {}


def kodik_src_stream(ref, ep, voice):
    res = kodik_stream(ref, ep, voice)
    res["iframe"] = None
    try:
        hit = _kodik_search_cache.get(ref)
        if not hit or hit[1] < time.time():
            hit = _kodik_search_cache[ref] = (kodik_search(ref), time.time() + 3600)
        for item in hit[0]:
            if str(item.get("translation_id")) == str(voice) and item.get("link"):
                res["iframe"] = f"{item['link']}?episode={ep}&only_episode=true"
                break
    except Exception:
        pass
    return res


# AniLibria

def anilibria_find(meta):
    items = []
    for q in (meta.get("russian"), meta.get("name")):
        if q:
            items = anilibria_search(q)
            if items:
                break
    names = {_norm(meta.get("russian")), _norm(meta.get("name")), _norm(meta.get("english"))}
    year = str(meta.get("year") or "")
    pick = None
    for it in items:
        if str(it.get("year")) == year and (_norm(it["title"]) in names or _norm(it["english"]) in names):
            pick = it
            break
    if not pick:
        return None
    rel = anilibria_release(pick["id"])
    eps = [str(e["ordinal"]) for e in rel["episodes"] if e.get("streams")]
    if not eps:
        return None
    return {"ref": pick["id"], "voices": [{"id": "anilibria", "title": "AniLibria", "type": "voice", "episodes": len(eps)}], "episodes": eps}


def anilibria_src_stream(ref, ep, voice):
    rel = anilibria_release(ref)
    for e in rel["episodes"]:
        if str(e["ordinal"]) == str(ep):
            skips = []
            for kind, key in (("op", "opening"), ("ed", "ending")):
                seg = e.get(key) or {}
                if seg.get("start") is not None and seg.get("stop") is not None:
                    skips.append({"type": kind, "start": seg["start"], "end": seg["stop"]})
            return {"streams": e["streams"], "skips": skips, "iframe": None}
    raise ValueError("нет такой серии")


# AnimeGO (плеер Aniboom)

AB_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"

def _animego(proxy):
    from anime_parsers_ru.parser_animego import AnimegoParser
    return AnimegoParser(mirror="animego.me")


def animego_find(meta):
    from anime_parsers_ru import parser_animego

    def run(proxy):
        p = _animego(proxy)
        names = {_norm(meta.get("russian")), _norm(meta.get("name")), _norm(meta.get("english"))} - {""}
        # Полное русское название поиск AnimeGO часто не находит ("Моя геройская академия: Финал"), короткое - находит
        queries = list(dict.fromkeys(q for q in (meta.get("russian"), meta.get("name"), (meta.get("russian") or "").split(":")[0].strip()) if q))
        pick, errs = None, []
        for q in queries:
            try:
                found = p.search(q)
            except Exception as e:
                errs.append(e)  # "ничего не нашлось" - пробуем следующее название
                continue
            pick = next((x for x in found if _norm(x.get("title")) in names or _norm(x.get("original_title")) in names), None)
            if pick:
                break
        bad = [e for e in errs if type(e).__name__ != "NoResults"]
        if not pick and bad:
            raise bad[-1]  # сайт не ответил (из НЛ он отдаёт 500, бывают таймауты) - пусть lib_call попробует другой выход
        if not pick:
            return None
        info = p.get_voices(pick["id"], 1)
        return pick["id"], info

    res = lib_call(parser_animego, "animego.me", run)
    if not res:
        return None
    aid, info = res
    voices, seen = [], set()
    for v in info["voices"]:
        if v["player"] == "AniBoom" and v["translation_id"] not in seen:
            seen.add(v["translation_id"])
            kind = "subtitles" if "субтитр" in v["label"].lower() else "voice"
            voices.append({"id": v["translation_id"], "title": v["label"], "type": kind, "episodes": info.get("total_episodes") or 0})
    if not voices:
        return None
    return {"ref": aid, "voices": voices, "episodes": _eps_list(info.get("total_episodes") or _aired(meta))}


def animego_src_stream(ref, ep, voice):
    from anime_parsers_ru import parser_animego

    def run(proxy):
        p = _animego(proxy)
        info = p.get_voices(ref, int(float(ep)))
        for v in info["voices"]:
            if v["player"] == "AniBoom" and v["translation_id"] == str(voice):
                return v["embed"]
        raise ValueError("нет озвучки в этой серии")

    embed = lib_call(parser_animego, "animego.me", run)
    page, _, _ = fetch_text(embed, headers={"Referer": "https://animego.me/", "Accept-Language": "ru-RU,ru;q=0.9"})
    m = re.search(r'data-parameters="([^"]+)"', page)
    if not m:
        raise ValueError("Aniboom не отдал параметры плеера")
    import html as _html
    params = json.loads(_html.unescape(m.group(1)))
    hdrs = {"Referer": "https://aniboom.one/", "Origin": "https://aniboom.one"}
    hls = json.loads(params["hls"])["src"] if params.get("hls") else None
    if not hls and params.get("sourceEndpoint"):
        # С 2025 года ссылок в странице нет: их отдаёт POST {} на sourceEndpoint (исследование 30.12)
        ep_url = urllib.parse.urljoin(embed, params["sourceEndpoint"])
        for via in get_route_order_for_domain("aniboom.one"):
            sp = SOCKS_PROXIES[via]
            try:
                r = _requests.post(ep_url, json={}, timeout=20, proxies={"https": f"socks5h://{sp[0]}:{sp[1]}"} if sp else None,
                                   headers={"User-Agent": AB_UA, "Referer": embed, "Origin": "https://aniboom.one", "Content-Type": "application/json"})
                hls = ((r.json() or {}).get("hls") or {}).get("src") if r.ok else None
            except Exception:
                hls = None
            if hls:
                remember_route_for_domain("aniboom.one", via)
                break
    streams = [{"quality": "auto", "hls": True, "urls": make_all_routes(hls, hdrs), "subtitle": None}] if hls else []
    return {"streams": streams, "skips": [], "iframe": embed}


# Anime365 (smotret-anime): 100+ переводов, только встроенный плеер сайта

A365 = "https://smotret-anime.app"


def anime365_find(meta):
    # Anime365 показывает видео только по подписке: на странице плеера "Для просмотра видео нужно купить подписку" (150 руб/мес),
    # прямых ссылок без входа нет (data-sources пустой). Проверено 30.12 на "Монологе фармацевта", StudioBand 1080p.
    # Источник виден красным с причиной, а не выбирается и не падает в комнате "все источники недоступны"
    raise ValueError("только по платной подписке Anime365")
    data, _, _ = fetch_json(f"{A365}/api/series?myAnimeListId={urllib.parse.quote(str(meta['mal_id']))}&fields=id,episodes")
    items = data.get("data") or []
    if not items:
        return None
    eps = [e for e in (items[0].get("episodes") or []) if e.get("episodeType") != "preview" and e.get("isActive")]
    if not eps:
        return None
    first, _, _ = fetch_json(f"{A365}/api/episodes/{eps[0]['id']}")
    voices, seen = [], set()
    kinds = {"voice": "voice", "sub": "subtitles"}
    for t in (first.get("data") or {}).get("translations") or []:
        if t.get("typeKind") not in kinds or not t.get("isActive"):
            continue
        key = (t.get("typeKind"), t.get("typeLang"), t.get("authorsSummary"))
        if key in seen:
            continue
        seen.add(key)
        voices.append({"id": "|".join(str(x or "") for x in key),
                       "title": f"{t.get('authorsSummary') or 'Без названия'} ({(t.get('typeLang') or '').upper()})",
                       "type": kinds[t["typeKind"]], "episodes": len(eps)})
    ref = {}
    for e in eps:
        try:
            ref.setdefault(str(int(float(e.get("episodeInt")))), e["id"])
        except (TypeError, ValueError):
            pass
    return {"ref": ref, "voices": voices, "episodes": sorted(ref, key=lambda x: float(x))}


def anime365_src_stream(ref, ep, voice):
    kind, lang, authors = (voice.split("|", 2) + ["", "", ""])[:3]
    data, _, _ = fetch_json(f"{A365}/api/episodes/{ref[str(ep)]}")
    trs = (data.get("data") or {}).get("translations") or []
    pick = next((t for t in trs if t.get("typeKind") == kind and t.get("typeLang") == lang and (t.get("authorsSummary") or "") == authors), None)
    if not pick:
        raise ValueError("нет этого перевода в серии")
    return {"streams": [], "skips": [], "iframe": pick.get("embedUrl")}


# CDNVideoHub (плеер "CVH" у YummyAnime): видео лежат в VK/OK, MP4 до 1080p почти у всех озвучек, бесплатно.
# Каталог по MAL id; лицензионные тайтлы (например "Монолог фармацевта") он не отдаёт. Без Origin сайта-партнёра API отвечает
# forbidden, pub=745 - номер YummyAnime. Ссылки на видео привязаны к адресу, с которого их запросили (srcIp), и к браузерному
# User-Agent: и запрос, и само видео идут через один выход сервера, напрямую из браузера не играет

CVH_API = "https://plapi.cdnvideohub.com/api/v1/player/sv"
CVH_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"}
CVH_HEADERS = {**CVH_UA, "Origin": "https://ru.yummyani.me", "Referer": "https://ru.yummyani.me/", "Accept": "application/json"}
CVH_VIA = CONFIG.get("cvh_exit") or ROUTE_ORDER[0]  # выход, через который и запрос, и видео (config.json "cvh_exit")
CVH_QUALITIES = (("mpeg2kUrl", "1440p"), ("mpegQhdUrl", "1440p"), ("mpegFullHdUrl", "1080p"), ("mpegHighUrl", "720p"),
                 ("mpegMediumUrl", "480p"), ("mpegLowUrl", "360p"))


def cvh_get(path: str):
    data, _, _ = fetch_json(CVH_API + path, headers=CVH_HEADERS, via=CVH_VIA if CVH_VIA in SOCKS_PROXIES else None, timeout=15)
    return data


def cvh_find(meta):
    items = [i for i in (cvh_get(f"/playlist?pub=745&aggr=mali&id={urllib.parse.quote(str(meta['mal_id']))}").get("items") or [])
             if i.get("vkId") and str(i.get("episode") or "").isdecimal()]
    if not items:
        return None
    # Название озвучки - только студия, как у других источников (по нему страница узнаёт ту же озвучку); тип дописывается,
    # только если у студии их несколько. Дубль серии у той же озвучки - берётся первый, серии считаются без дублей
    types = {}
    for i in items:
        types.setdefault(i.get("voiceStudio") or "Без названия", set()).add(i.get("voiceType") or "")
    eps, voices, kinds = {}, {}, {}
    for i in items:
        studio, kind = i.get("voiceStudio") or "Без названия", i.get("voiceType") or ""
        key = f"{studio} ({kind})" if len(types[studio]) > 1 and kind else studio
        eps.setdefault(str(i["episode"]), {}).setdefault(key, str(i["vkId"]))
        voices.setdefault(key, set()).add(str(i["episode"]))
        kinds[key] = "subtitles" if "убтитр" in kind.lower() else "voice"
    order = sorted(voices, key=lambda k: -len(voices[k]))
    return {"ref": {"eps": eps, "kinds": kinds},
            "voices": [{"id": k, "title": k, "type": kinds[k], "episodes": len(voices[k])} for k in order], "episodes": sorted(eps, key=int)}


def cvh_src_stream(ref, ep, voice):
    eps = ref["eps"].get(str(ep)) or {}
    # Пустая озвучка - страница выбрала сама, а этой в серии нет: любая, но озвучка раньше субтитров
    vk = eps.get(voice) if voice else next((v for k, v in eps.items() if ref["kinds"].get(k) != "subtitles"), next(iter(eps.values()), None))
    if not vk:
        raise ValueError("нет этой серии в этой озвучке")
    src = cvh_get(f"/video/{urllib.parse.quote(vk)}").get("sources") or {}
    streams, seen = [], set()
    for key, label in CVH_QUALITIES:
        if src.get(key) and label not in seen:
            seen.add(label)
            streams.append({"quality": label, "hls": False, "urls": {CVH_VIA: sign_proxy_url(src[key], CVH_UA, CVH_VIA)}, "subtitle": None})
    if not streams:
        raise ValueError("CDNVideoHub не отдал видео")
    return {"streams": streams, "skips": [], "iframe": None}


# Veoveo (плеер из агрегатора Kinobox): HLS H.264 до 1080p, все озвучки - дорожками одного потока, есть и лицензионные тайтлы
# ("Монолог фармацевта"). Цепочка (исследование 30.12): номер Кинопоиска из YummyAnime -> fbphdplay.top/api/players (Referer
# kinobox.tv) -> iframe Veoveo с публичным токеном площадки -> из страницы window.REQUEST_HEADERS -> список серий balancer-api ->
# m3u8. Ссылки не привязаны к IP, живут несколько часов. Токен и домены пиратского балансера могут смениться без предупреждения

VEO_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"}
VEO_HLS_HEADERS = {**VEO_UA, "Referer": "https://kurolesya.link/"}
_veo_cache = {}


def _veo_cached(key, ttl, fn):
    hit = _veo_cache.get(key)
    if hit and hit[1] > time.time():
        return hit[0]
    val = fn()
    _veo_cache[key] = (val, time.time() + ttl)
    return val


def kp_by_shiki(shiki_id: str) -> str:
    def get():
        data, _, _ = fetch_json(f"{YUMMY_BASE}/anime?shikimori_ids={urllib.parse.quote(str(shiki_id))}", headers=VEO_UA)
        for a in data.get("response") or []:
            r = a.get("remote_ids") or {}
            if str(r.get("shikimori_id")) == str(shiki_id) and r.get("kp_id"):
                return str(r["kp_id"])
        return ""
    return _veo_cached("kp:" + str(shiki_id), 86400, get)


def veo_episodes(kp: str) -> list:
    """Все серии Veoveo по номеру Кинопоиска (ссылки свежие на 15 минут)."""
    def get():
        players, _, _ = fetch_json(f"https://fbphdplay.top/api/players?kinopoisk={urllib.parse.quote(kp)}", headers={**VEO_UA, "Referer": "https://kinobox.tv/"})
        veo = next((p for p in players.get("data") or [] if str(p.get("type")).lower() == "veoveo" and p.get("iframeUrl")), None)
        if not veo:
            return []
        page, _, _ = fetch_text(veo["iframeUrl"], headers={**VEO_UA, "Referer": "https://kinobox.tv/"})
        m = re.search(r"REQUEST_HEADERS\s*=\s*(\{.*?\})\s*;", page, re.S)
        mid = re.search(r"movie_id=(\d+)", veo["iframeUrl"])
        if not m or not mid:
            raise ValueError("Veoveo поменял страницу плеера")
        hdrs = {**VEO_UA, **json.loads(m.group(1)), "Referer": veo["iframeUrl"]}
        eps, _, _ = fetch_json(f"https://kurolesya.link/balancer-api/proxy/playlists/catalog-api/episodes?content-id={mid.group(1)}", headers=hdrs)
        return eps if isinstance(eps, list) else []
    return _veo_cached("veo:" + kp, 900, get)


def _veo_season(meta, counts: dict, kp: str):
    """Какой сезон Veoveo - это аниме Shikimori. None - сквозная нумерация по всем сезонам: на Shikimori у этой записи Кинопоиска
    одна TV-часть, а сезонов у Veoveo много (One Piece). Иначе номер - сколько TV-частей той же записи Кинопоиска вышло раньше
    (спин-оффы со своим номером, вроде "Вигилантов", и части без номера не считаются), проверенный числом серий. Ошибки Shikimori
    и YummyAnime не глушатся: источник честно не ответит и спросится снова, а не запомнит не тот сезон на 3 часа."""
    seasons = sorted(counts)
    if len(seasons) <= 1:
        return seasons[0] if seasons else 1
    nodes = shiki_get(f"/api/animes/{urllib.parse.quote(str(meta['id']))}/franchise", 6 * 3600).get("nodes") or []
    tv = sorted([n for n in nodes if n.get("kind") in ("TV Сериал", "ONA")], key=lambda n: n.get("date") or 9e12)
    ids = [str(n.get("id")) for n in tv if str(n.get("id")) == str(meta["id"]) or kp_by_shiki(str(n.get("id"))) == kp]
    if len(ids) <= 1:
        # Один сезон содержит весь сериал, а остальные - те же серии по аркам (One Piece: 1-й сезон 1172 серии) - берём его
        big = max(seasons, key=lambda x: counts[x])
        return big if counts[big] * 2 >= sum(counts.values()) else None
    want, aired = int(meta.get("episodes_total") or 0), int(meta.get("episodes_aired") or 0)
    fits = lambda n: any(w and abs(n - w) <= 1 for w in (want, aired))
    idx = ids.index(str(meta["id"])) + 1 if str(meta["id"]) in ids else 0
    # Онгоинг: у Veoveo может быть меньше вышедших серий, чем у Shikimori, - это всё ещё тот сезон, если не больше плана
    ongoing_ok = lambda n: bool(want) and aired < want and 0 < n <= want + 1
    if idx in counts and (not (want or aired) or fits(counts[idx]) or ongoing_ok(counts[idx])):
        return idx
    same = [x for x in seasons if fits(counts[x])]
    if same:
        return min(same, key=lambda x: abs(x - idx))
    if idx in counts:
        return idx
    raise ValueError("не понял, какой это сезон у Veoveo")


def _veo_rows(eps: list, season):
    """[(номер серии для страницы, серия)]: в сезоне - номер серии, сквозная - со смещением прошлых сезонов (пропуски не сдвигают)."""
    key = lambda e: ((e.get("season") or {}).get("order") or 1, e.get("order") or 0)
    rows = sorted(eps, key=key)
    if season is not None:
        return [(str(e.get("order")), e) for e in rows if key(e)[0] == season]
    # Номера у источника уже сквозные и без повторов (One Piece: 2-й сезон с 62-й серии) - берём их; иначе по порядку
    orders = [e.get("order") or 0 for e in rows]
    if len(set(orders)) == len(orders) and all(orders):
        return [(str(n), e) for n, e in zip(orders, rows)]
    return [(str(i + 1), e) for i, e in enumerate(rows)]


def _veo_variants(row) -> list:
    """[(название варианта, m3u8)] серии; вариант parsed.json (часть серий One Piece) раскрывается в его ссылки."""
    out = []
    for v in row.get("episodeVariants") or []:
        fp = v.get("filepath") or ""
        if ".m3u8" in fp:
            out.append((v.get("title") or "", fp))
        elif "parsed.json" in fp:
            try:
                data, _, _ = fetch_json(fp, headers=VEO_HLS_HEADERS, timeout=15)
                out += [(v.get("title") or "", x["link"]) for x in data.get("sources") or [] if x.get("link")]
            except Exception as e:
                print("Veoveo parsed.json:", repr(e)[:120], flush=True)
    return out


def _veo_voice(name: str) -> str:
    """"02. Многоголосый. AniLibria (RUS)" -> "AniLibria"; "05. Оригинал (JPN)" -> "Оригинал (JPN)"."""
    name = re.sub(r"^\d+\.\s*", "", name or "").strip()
    if name.startswith("Оригинал"):
        return name
    name = re.sub(r"\s*\([A-Z]{3}\)$", "", name)
    # Отрезается только тип перед студией ("Многоголосый. ", "Дубляж. "): точку в названии студии (AniLibria.TV) не трогаем
    m = re.match(r"^([А-Яа-яЁё ]*(?:голосый|дубляж|закадровый|субтитры)[А-Яа-яЁё ]*)\.\s*(.+)$", name, re.I)
    return m.group(2).strip() if m else name


def _veo_master_voices(url: str) -> list:
    text, _, _ = fetch_text(url, headers=VEO_HLS_HEADERS, timeout=15)
    out = []
    for name in re.findall(r'#EXT-X-MEDIA:TYPE=AUDIO[^\n]*?NAME="([^"]+)"', text):
        if name not in out:
            out.append(name)
    return out


def veo_find(meta):
    kp = kp_by_shiki(meta["id"])
    if not kp:
        return None
    eps = veo_episodes(kp)
    if not eps:
        return None
    counts = {}
    for e in eps:
        k = (e.get("season") or {}).get("order") or 1
        counts[k] = counts.get(k, 0) + 1
    season = _veo_season(meta, counts, kp)
    pairs = _veo_rows(eps, season)
    order = [n for n, _ in pairs]
    variants = _veo_variants(pairs[0][1]) if pairs else []
    if not variants:
        return None
    # Озвучки - дорожки мастер-плейлиста; дорожек без имени нет смысла показывать - тогда название варианта
    voices, alive, last_err = [], 0, None
    for title, url in variants[:3]:
        try:
            raw = _veo_master_voices(url)
            alive += 1
        except Exception as e:
            last_err = e
            continue  # один мёртвый вариант не делает источник красным
        names = [_veo_voice(n) for n in raw if not re.match(r"^(\d+\.\s*)?(Track \d+|\(Undetermined\).*)$", n)]
        voices += names or ([title] if title and title != "Default" else [])
    if not alive:
        raise last_err  # не ответил ни один: ошибка на 20 с, а не выдуманная озвучка на 3 часа
    voices = list(dict.fromkeys(voices or ["Veoveo"]))
    return {"ref": {"kp": kp, "season": season}, "voices": [{"id": v, "title": v, "type": "voice", "episodes": len(order)} for v in dict.fromkeys(voices)],
            "episodes": order}


def veo_src_stream(ref, ep, voice, retry=True):
    row = next((e for n, e in _veo_rows(veo_episodes(ref["kp"]), ref["season"]) if n == str(ep)), None)
    if not row:
        raise ValueError("нет этой серии")
    # Вариантов серии бывает несколько (разные наборы дорожек): берём тот, где есть выбранная озвучка
    variants = _veo_variants(row)
    if not variants and retry:
        _veo_cache.pop("veo:" + ref["kp"], None)  # протух parsed.json - список серий заново
        return veo_src_stream(ref, ep, voice, retry=False)
    if not variants:
        raise ValueError("Veoveo не отдал поток этой серии")
    dead = 0
    for title, url in variants:
        try:
            names = _veo_master_voices(url)
        except Exception:
            dead += 1
            continue
        hit = next((n for n in names if _veo_voice(n) == voice), None)
        if hit or not voice or title == voice or voice == "Veoveo":
            return {"streams": [{"quality": "Авто", "hls": True, "urls": make_all_routes(url, VEO_HLS_HEADERS), "audio": None, "audio_name": hit}],
                    "skips": [], "iframe": None}
    if dead == len(variants) and retry:
        # Все ссылки серии мертвы - протухли раньше кэша: список серий заново и ещё одна попытка
        _veo_cache.pop("veo:" + ref["kp"], None)
        return veo_src_stream(ref, ep, voice, retry=False)
    if dead == len(variants):
        raise ValueError("Veoveo не отдал поток этой серии")
    raise ValueError("нет этой озвучки в этой серии")


# Collaps в DASH: у него 1080p (VP9 в "dash", AV1 в "dasha"), а в HLS - только 720. Аниме по номеру Кинопоиска, сезон - как у
# Veoveo. Озвучки - дорожки звука одного манифеста (порядок как в audio.names). Ссылки привязаны к User-Agent страницы
# плеера - только через сервер (исследование 30.12)

def collaps_dash_find(meta):
    kp = kp_by_shiki(meta["id"])
    col = collaps_info(f"kp/{kp}") if kp else None
    if not col or not col["seasons"]:
        return None
    season = _veo_season(meta, {k: len(v) for k, v in col["seasons"].items()}, kp)
    eps = col["seasons"].get(season) if season is not None else None
    if not eps:
        return None
    eps = {k: v for k, v in eps.items() if v.get("dash") or v.get("dasha")}
    if not eps:
        return None
    names = []
    for it in eps.values():
        names += [n for n in it["names"] if n not in names and n.lower() != "delete"]
    return {"ref": {"kp": kp, "season": season}, "voices": [{"id": n, "title": n, "type": "voice", "episodes": len(eps)} for n in names] or
            [{"id": "", "title": "Collaps", "type": "voice", "episodes": len(eps)}], "episodes": sorted(eps, key=lambda e: int(e) if e.isdecimal() else 0)}


def collaps_dash_stream(ref, ep, voice):
    it = ((collaps_info(f"kp/{ref['kp']}") or {}).get("seasons", {}).get(ref["season"]) or {}).get(str(ep))
    url = it and (it.get("dash") or it.get("dasha"))
    if not url:
        raise ValueError("нет этой серии в DASH")
    if voice and voice not in it["names"]:
        raise ValueError("нет этой озвучки в этой серии")
    audio = it["names"].index(voice) if voice else None
    hdrs = {**BROWSER_UA, "Referer": "https://api.namy.ws/", "Origin": "https://api.namy.ws"}
    urls = {k: v for k, v in make_all_routes(url, hdrs).items() if k != "direct"}
    return {"streams": [{"quality": "Авто", "hls": False, "dash": True, "urls": urls, "audio": audio}], "skips": [], "iframe": None}


# Aksor (плеер из YummyAnime): статичные DASH-манифесты 1080p H.264 на каждую озвучку, без токенов. Список серий - из API
# YummyAnime (записи "Плеер Aksor"), ссылка - player.aksor.tv/api/video/<hash>. Сегменты отдаются только с Referer плеера,
# поэтому через сервер

AKSOR_HEADERS = {"User-Agent": VEO_UA["User-Agent"], "Referer": "https://player.aksor.tv/"}


def aksor_find(meta):
    found, _, _ = fetch_json(f"{YUMMY_BASE}/anime?shikimori_ids={urllib.parse.quote(str(meta['id']))}", headers=VEO_UA)
    a = next((x for x in found.get("response") or [] if str((x.get("remote_ids") or {}).get("shikimori_id")) == str(meta["id"])), None)
    if not a:
        return None
    rows, _, _ = fetch_json(f"{YUMMY_BASE}/anime/{int(a['anime_id'])}/videos", headers=VEO_UA)
    ref, voices = {}, {}
    for v in rows.get("response") or []:
        d = v.get("data") or {}
        if d.get("player") != "Плеер Aksor" or not str(v.get("number") or "").isdecimal():
            continue
        kind, _, title = (d.get("dubbing") or "").partition(" ")
        title = title.strip() or kind or "Aksor"
        key = title if not kind.lower().startswith("субтитр") else "Субтитры"
        ref.setdefault(str(v["number"]), {}).setdefault(key, str(v.get("iframe_url") or "").rsplit("/", 1)[-1])
        voices.setdefault(key, set()).add(str(v["number"]))
    if not ref:
        return None
    order = sorted(voices, key=lambda k: (k == "Субтитры", -len(voices[k])))
    return {"ref": ref, "voices": [{"id": k, "title": k, "type": "subtitles" if k == "Субтитры" else "voice", "episodes": len(voices[k])} for k in order],
            "episodes": sorted(ref, key=int)}


def aksor_stream(ref, ep, voice):
    eps = ref.get(str(ep)) or {}
    h = eps.get(voice) if voice else next((v for k, v in eps.items() if k != "Субтитры"), next(iter(eps.values()), None))
    if not h:
        raise ValueError("нет этой озвучки в этой серии")
    info, _, _ = fetch_json(f"https://player.aksor.tv/api/video/{urllib.parse.quote(h)}", headers=AKSOR_HEADERS)
    q = info.get("qualities") or {}
    url = next((q[k] for k in ("q4k", "q2k", "q1080", "q720", "q480", "q360") if q.get(k)), None)
    if not url:
        raise ValueError("Aksor не отдал видео")
    url = url.replace(" ", "%20")
    skips = []
    for kind, st, ln in (("op", "opening_start", "opening_length"), ("ed", "ending_start", "ending_length")):
        if (info.get(ln) or 0) > 0:
            skips.append({"type": kind, "start": info.get(st) or 0, "end": (info.get(st) or 0) + info[ln]})
    urls = {k: v for k, v in make_all_routes(url, AKSOR_HEADERS).items() if k != "direct"}
    return {"streams": [{"quality": "1080p" if "1080" in url else "Авто", "hls": False, "dash": True, "urls": urls, "audio": None}], "skips": skips, "iframe": None}


# HiAnime (как в ani-cli 5.1, плеер ZokoAnime находит серию по MAL id)

def _hianime_embed(mal_id, ep, mode):
    url = f"https://zokoanime.video/stream/mal/{mal_id}/{ep}/{mode}"
    page, _, _ = fetch_text(url)
    m = re.search(r'window\.__P="([^"]*)"', page)
    if not m:
        return None, url
    key = b"otaku-embed-v1"
    raw = base64.b64decode(m.group(1))
    return json.loads(bytes(b ^ key[i % len(key)] for i, b in enumerate(raw)).decode("utf-8")), url


def hianime_find(meta):
    voices = []
    for mode, title in (("sub", "Английские субтитры"), ("dub", "Английский дубляж")):
        try:
            data, _ = _hianime_embed(meta["mal_id"], 1, mode)
        except Exception:
            data = None
        if data and data.get("src"):
            voices.append({"id": mode, "title": title, "type": "subtitles" if mode == "sub" else "voice", "episodes": _aired(meta)})
    if not voices:
        return None
    return {"ref": meta["mal_id"], "voices": voices, "episodes": _eps_list(_aired(meta))}


def hianime_src_stream(ref, ep, voice):
    data, embed = _hianime_embed(ref, ep, voice)
    if not data or not data.get("src"):
        raise ValueError("нет серии")
    hdrs = {"Referer": "https://zokoanime.video/", "Origin": "https://zokoanime.video"}
    subs = data.get("subtitles") or []
    sub = next((s for s in subs if s.get("default")), None) or (subs[0] if subs else None)
    skips = []
    for ch in data.get("chapters") or []:
        name = (ch.get("title") or ch.get("label") or "").lower()
        if any(w in name for w in ("intro", "opening", "outro", "ending")):
            skips.append({"type": "op" if ("intro" in name or "opening" in name) else "ed", "start": ch.get("start"), "end": ch.get("end")})
    return {"streams": [{"quality": "auto", "hls": True, "urls": make_all_routes(data["src"], hdrs),
                         "subtitle": make_all_routes(sub["src"], hdrs) if sub else None}],
            "skips": skips, "iframe": embed}


# Miruro (ani-cli 5.2.4)

def miruro_find(meta):
    items = miruro_search(meta.get("name") or meta.get("english"))
    pick = next((x for x in items if str(x.get("mal_id")) == str(meta["mal_id"])), None)
    if not pick:
        return None
    eps = miruro_episodes(pick["show_id"])
    if not eps:
        return None
    voices = [{"id": "sub", "title": "Английские субтитры", "type": "subtitles", "episodes": len(eps)},
              {"id": "dub", "title": "Английский дубляж", "type": "voice", "episodes": len(eps)}]
    return {"ref": pick["show_id"], "voices": voices, "episodes": eps}


def miruro_src_stream(ref, ep, voice):
    streams = miruro_media(ref, ep, voice)
    if not streams:
        raise ValueError("нет потоков")
    return {"streams": [{"quality": s.get("quality"), "hls": s.get("hls"), "urls": s.get("urls"), "subtitle": s.get("subtitle")}
                        for s in streams], "skips": [], "iframe": None}


SOURCES = {
    "kodik": ("Kodik", "ru", kodik_find, kodik_src_stream),
    "anilibria": ("AniLibria", "ru", anilibria_find, anilibria_src_stream),
    "animego": ("AnimeGO (Aniboom)", "ru", animego_find, animego_src_stream),
    "anime365": ("Anime365", "ru", anime365_find, anime365_src_stream),
    "cvh": ("CDNVideoHub (до 1080p)", "ru", cvh_find, cvh_src_stream),
    "veoveo": ("Veoveo (до 1080p)", "ru", veo_find, veo_src_stream),
    "collapsa": ("Collaps (DASH, до 1080p)", "ru", collaps_dash_find, collaps_dash_stream),
    "aksor": ("Aksor (DASH 1080p)", "ru", aksor_find, aksor_stream),
    "hianime": ("HiAnime", "en", hianime_find, hianime_src_stream),
    "miruro": ("Miruro", "en", miruro_find, miruro_src_stream),
}
_found_cache = {}


def source_order(user: str = OWNER) -> list:
    # Что чаще срабатывает - общее для всех (в данных хозяина), язык - свой у каждого
    stats = load_data().get("source_stats") or {}
    lang = (load_data(user).get("settings") or {}).get("source_lang") or "ru"
    base = list(SOURCES)

    def score(src):
        st = stats.get(src) or {}
        ok, fail = st.get("ok", 0), st.get("fail", 0)
        return (SOURCES[src][1] != lang, -(ok + 1) / (ok + fail + 2), -st.get("last_ok", 0), base.index(src))
    return sorted(base, key=score)


def watch_source(src: str, shiki_id: str) -> dict:
    title, lang, find, _ = sources_for(shiki_id)[src]
    key = (src, shiki_id)
    hit = _found_cache.get(key)
    if not hit or hit[1] < time.time():
        try:
            found = find(anime_meta(shiki_id))
            ttl = 3 * 3600 if found else 600
        except Exception as e:
            found = {"error": str(e)[:200]}
            ttl = 20
        _found_cache[key] = (found, time.time() + ttl)
        hit = _found_cache[key]
    found = hit[0]
    if not found:
        return {"id": src, "title": title, "lang": lang, "error": "не нашёл это аниме"}
    if "error" in found:
        return {"id": src, "title": title, "lang": lang, "error": found["error"]}
    return {"id": src, "title": title, "lang": lang, "voices": found["voices"], "episodes": found["episodes"]}


def watch_stream(src: str, shiki_id: str, ep: str, voice: str, auto: bool = False) -> dict:
    res = watch_source(src, shiki_id)
    if "error" in res:
        raise ValueError(res["error"])
    fn, ref = sources_for(shiki_id)[src][3], _found_cache[(src, shiki_id)][0]["ref"]
    try:
        return fn(ref, ep, voice)
    except ValueError as e:
        # Озвучку выбрала сама страница (auto), а в этой серии её нет - любая дорожка серии. Выбранную человеком не подменяем
        if auto and voice and src in ("cvh", "veoveo", "collapsa", "aksor") and "озвучк" in str(e):
            return fn(ref, ep, "")
        raise


def watch_report(src: str, ok: bool) -> None:
    with _edit_lock:
        d = load_data()
        st = d.setdefault("source_stats", {}).setdefault(src, {"ok": 0, "fail": 0})
        st["ok" if ok else "fail"] += 1
        if ok:
            st["last_ok"] = int(time.time())
        save_data(d)


# --- Кино и YouTube: те же страница, плеер, комнаты и история; номер с приставкой вместо номера Shikimori ---
# kp<номер Кинопоиска> - фильм, kp<номер>s<сезон> - сезон сериала; tt<номер IMDb>[s<сезон>] - если номера Кинопоиска нет нигде;
# yt<номер ролика> - ролик YouTube. Поиск фильмов - подсказки IMDb (понимают кириллицу, "дюна" -> Dune), номер Кинопоиска и
# русское название - Wikidata, описание - русская Википедия, рейтинг - rating.kinopoisk.ru. Kodik ищет с нашим токеном только
# аниме, от него - подборки и их данные. Видео - Collaps (почти всё, озвучки - дорожки одного потока, все сезоны) и Kodik
# (только 1 сезон). Ключ kinopoiskapiunofficial.tech в kinopoisk.token, если есть, - поиск и данные самого Кинопоиска поверх.

COLLAPS_BASE = "https://api.namy.ws"
BROWSER_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"}
BOT_UA = {"User-Agent": "AniMax/1.0 (personal watch site)"}
KINO_RE = re.compile(r"^(kp|tt)(\d+)(?:s(\d+))?$")
KP_LINK = re.compile(r"(?:kinopoisk|sspoisk|flicksbar)[\w.-]*/(?:film|series)/(\d+)", re.I)
IMDB_LINK = re.compile(r"imdb\.com/(?:[a-z-]+/)?title/(tt\d+)", re.I)
YT_RE = re.compile(r"^yt([\w-]{11})$")
YT_LINK = re.compile(r"(?:youtube\.com/(?:watch\?(?:[^\s&]*&)*v=|shorts/|live/|embed/)|youtu\.be/)([\w-]{11})", re.I)
YTDLP = os.path.join(BASE_DIR, "yt-dlp")
KP_TOKEN_FILE = os.path.join(DATA_DIR, "kinopoisk.token")
KINO_IDS_FILE = os.path.join(os.path.dirname(DATA_FILE), "kino_ids.json")
# Через какой выход ходить на YouTube (config.json "youtube_exit"): с части серверов он видео не отдаёт. Потоки привязаны к адресу,
# поэтому смотреть только через этот же выход
YT_VIA = CONFIG.get("youtube_exit") or ROUTE_ORDER[0]
IMDB_KINDS = {"feature": "movie", "TV movie": "movie", "TV series": "tv", "TV mini-series": "tv"}
_media_cache = {}
_media_lock = threading.Lock()
# Замок на ключ - из постоянного набора по хешу: не растёт и не исчезает из-под ждущего. Разные ключи редко делят замок
_media_locks = [threading.RLock() for _ in range(256)]
_ytdlp_slots = threading.BoundedSemaphore(2)  # yt-dlp - отдельный процесс на 5-6 с, больше двух сразу не пускаем
KINO_MD_FILE = os.path.join(os.path.dirname(DATA_FILE), "kino_kodik.json")
_kodik_md_lock = threading.Lock()
_kodik_md = {}  # номер Кинопоиска -> данные из подборок Kodik (описание, рейтинг, постер); на диске - чтобы пережить перезапуск


def _cached(key: str, ttl: int, fn):
    """Кэш в памяти: одинаковые запросы ждут один ответ, протухшее выбрасывается, больше 3000 записей не держит."""
    hit = _media_cache.get(key)
    if hit and hit[1] > time.time():
        return hit[0]
    with _media_locks[hash(key) % len(_media_locks)]:
        hit = _media_cache.get(key)
        if hit and hit[1] > time.time():
            return hit[0]
        val = fn()
        with _media_lock:
            now = time.time()
            for k in [k for k, v in _media_cache.items() if v[1] < now][:500]:
                _media_cache.pop(k, None)
            while len(_media_cache) >= 3000:
                _media_cache.pop(next(iter(_media_cache)))
            _media_cache[key] = (val, now + ttl)
        return val


def _try(fn, *a):
    try:
        return fn(*a)
    except Exception as e:
        print("Кино:", fn.__name__, repr(e)[:200], flush=True)
        return None


def kodik_api(endpoint: str, params: dict) -> list:
    data, _, _ = fetch_json(f"{KODIK_BASE}/{endpoint}?{urllib.parse.urlencode({'token': KODIK_TOKEN, **params})}", timeout=15)
    return data.get("results") or []


def kp_api(path: str):
    """Неофициальный API Кинопоиска (kinopoiskapiunofficial.tech): ключ бесплатный, 500 запросов в день, лежит в kinopoisk.token."""
    try:
        with open(KP_TOKEN_FILE, encoding="utf-8") as f:
            token = f.read().strip()
    except FileNotFoundError:
        return None
    if not token:
        return None
    data, _, _ = fetch_json("https://kinopoiskapiunofficial.tech" + path, headers={"X-API-KEY": token, "Accept": "application/json"}, timeout=15)
    return data


def kp_film(kp: str):
    return _cached("kpapi:" + kp, 7 * 86400, lambda: kp_api(f"/api/v2.2/films/{kp}"))


def kp_rating(kp: str) -> str:
    """Рейтинг Кинопоиска из открытого XML (у сайта Кинопоиска капча, а этот адрес отвечает)."""
    def get():
        text, _, _ = fetch_text(f"https://rating.kinopoisk.ru/{kp}.xml", headers=BROWSER_UA, timeout=10)
        for tag in ("kp_rating", "imdb_rating"):
            m = re.search(r"<" + tag + r"[^>]*>([\d.]+)<", text)
            if m and float(m.group(1)) > 0:
                return f"{float(m.group(1)):.1f}"
        return ""
    return _cached("kprate:" + kp, 86400, get)


# Соответствие IMDb -> Кинопоиск хранится на диске бессрочно: один фильм не получит две истории под kp и tt
_kino_ids_lock = threading.Lock()


def kino_ids() -> dict:
    try:
        with open(KINO_IDS_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return {}


def kino_ids_add(pairs: dict) -> None:
    pairs = {tt: kp for tt, kp in pairs.items() if kp}
    with _kino_ids_lock:
        ids = kino_ids()
        fresh = {tt: kp for tt, kp in pairs.items() if ids.get(tt) != kp}
        if not fresh:
            return
        ids.update(fresh)
        tmp = KINO_IDS_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(ids, f)
        os.replace(tmp, KINO_IDS_FILE)
    _try(kino_rename, fresh)


def kino_canon(xid: str) -> str:
    """tt-id фильма, у которого уже известен номер Кинопоиска, - его kp-id (тот же сезон)."""
    m = KINO_RE.match(xid)
    kp = kino_ids().get("tt" + m.group(2)) if m and m.group(1) == "tt" else None
    return f"kp{kp}" + (f"s{m.group(3)}" if m.group(3) else "") if kp else xid


def kino_rename(pairs: dict) -> None:
    """Номер Кинопоиска нашёлся позже (Wikidata не отвечала, когда фильм добавили под tt): история, отметки, избранное и
    очереди переезжают на kp, чтобы у одного фильма не было двух историй. Совпало с уже существующим kp - сливается,
    ничего не теряя. Повторный вызов ничего не меняет, поэтому его же зовёт запуск сервера для всех известных пар."""
    def new_id(xid):
        m = KINO_RE.match(str(xid))
        return f"kp{pairs['tt' + m.group(2)]}" + (f"s{m.group(3)}" if m.group(3) else "") if m and m.group(1) == "tt" and "tt" + m.group(2) in pairs else None
    with _queue_lock:
        q = queue_load()
        moved = False
        for x in q["lists"].values():
            for old in [k for k in x["items"] if new_id(k)]:
                _queue_absorb(x, {**x["items"].pop(old), "id": new_id(old)})
                moved = True
        if moved:
            queue_save(q)
    for user in [OWNER] + [k for k, u in load_users().items() if k and not u.get("owner")]:
        with _edit_lock:
            d = load_data(user)
            hit = False
            for old in [k for k in d.get("history", {}) if new_id(k)]:
                v, nid = d["history"].pop(old), new_id(old)
                if not d["history"].get(nid) or v.get("updated", 0) > d["history"][nid].get("updated", 0):
                    d["history"][nid] = {**v, "id": nid}
                hit = True
            for old in [k for k in d.get("watched", {}) if new_id(k)]:
                v, nid = d["watched"].pop(old), new_id(old)
                d["watched"][nid] = list(dict.fromkeys(list(d["watched"].get(nid) or []) + list(v or [])))
                hit = True
            for lst in [d.get("favorites") or []] + list((d.get("playlists") or {}).values()):
                seen = {str(i.get("id")) for i in lst if isinstance(i, dict)}
                for i in list(lst):
                    nid = isinstance(i, dict) and new_id(i.get("id"))
                    if nid:
                        hit = True
                        if nid in seen:
                            lst.remove(i)
                        else:
                            i["id"] = nid
                            seen.add(nid)
            if hit:
                save_data(d, user)


def wikidata(where: str) -> list:
    """Фильмы из Wikidata: imdb, номер Кинопоиска, русское и английское название, статья русской Википедии, год, жанры."""
    q = ("SELECT ?imdb ?kp ?ru ?en ?wiki (MIN(?d) AS ?date) (GROUP_CONCAT(DISTINCT ?g; separator='|') AS ?genres) WHERE { " + where +
         " OPTIONAL{?i wdt:P345 ?imdb} OPTIONAL{?i wdt:P2603 ?kp} OPTIONAL{?i rdfs:label ?ru FILTER(lang(?ru)='ru')}"
         " OPTIONAL{?i rdfs:label ?en FILTER(lang(?en)='en')} OPTIONAL{?i wdt:P577 ?d}"
         " OPTIONAL{?i wdt:P136 ?gi. ?gi rdfs:label ?g FILTER(lang(?g)='ru')}"
         " OPTIONAL{?wiki schema:about ?i; schema:isPartOf <https://ru.wikipedia.org/>} } GROUP BY ?imdb ?kp ?ru ?en ?wiki")
    data, _, _ = fetch_json("https://query.wikidata.org/sparql?format=json&query=" + urllib.parse.quote(q), headers=BOT_UA, timeout=20)
    out = []
    for b in data["results"]["bindings"]:
        r = {k: v["value"] for k, v in b.items()}
        out.append({"imdb": r.get("imdb", ""), "kp": r.get("kp", ""), "ru": r.get("ru", ""), "en": r.get("en", ""), "wiki": r.get("wiki", ""),
                    "year": r.get("date", "")[:4], "genres": [g for g in r.get("genres", "").split("|") if g][:6]})
    return out


def wd_by_imdb(tts: list) -> dict:
    tts = [t for t in dict.fromkeys(tts) if re.fullmatch(r"tt\d+", t)]
    if not tts:
        return {}
    rows = _cached("wdi:" + ",".join(tts), 7 * 86400, lambda: wikidata("VALUES ?imdb {%s} ?i wdt:P345 ?imdb." % " ".join(f'"{t}"' for t in tts)))
    out = {}
    for r in rows:
        out.setdefault(r["imdb"], r)
    kino_ids_add({tt: r["kp"] for tt, r in out.items()})
    return out


def wd_by_kp(kp: str) -> dict:
    rows = _cached("wdk:" + kp, 7 * 86400, lambda: wikidata('?i wdt:P2603 "%s".' % kp))
    if rows and rows[0]["imdb"]:
        kino_ids_add({rows[0]["imdb"]: kp})
    return rows[0] if rows else {}


def wiki_summary(url: str) -> str:
    title = urllib.parse.unquote(url.rsplit("/wiki/", 1)[-1])
    data, _, _ = fetch_json("https://ru.wikipedia.org/api/rest_v1/page/summary/" + urllib.parse.quote(title, safe=""), headers=BOT_UA, timeout=10)
    return data.get("extract") or ""


def imdb_suggest(q: str) -> list:
    """Подсказки IMDb: быстро и с кириллицей. [{imdb, name, poster, year, kind}] только фильмы и сериалы."""
    key = re.sub(r"\s+", " ", q.strip().lower())[:60]
    data = _cached("imdbs:" + key, 86400, lambda: fetch_json(
        "https://v3.sg.media-imdb.com/suggestion/x/" + urllib.parse.quote(key, safe="") + ".json", headers=BROWSER_UA, timeout=10)[0])
    out = []
    for x in data.get("d") or []:
        if str(x.get("id", "")).startswith("tt") and x.get("q") in IMDB_KINDS:
            img = (x.get("i") or {}).get("imageUrl") or ""
            out.append({"imdb": x["id"], "name": x.get("l") or "", "year": str(x.get("y") or ""), "kind": IMDB_KINDS[x["q"]],
                        "poster": img.replace("._V1_.", "._V1_QL75_UX300_.") if img else ""})
    return out


def _kino_card(xid: str, ru: str, en: str, poster: str, year: str, kind: str, score="", status="released") -> dict:
    return {"id": xid, "media": "kino", "russian": ru or en, "name": en if en != ru else "", "poster": poster, "score": score, "year": year,
            "kind": kind, "status": status, "episodes": 1 if kind == "movie" else 0, "episodes_aired": 1 if kind == "movie" else 0}


def kodik_md(kp: str) -> dict:
    with _kodik_md_lock:
        if not _kodik_md:
            try:
                with open(KINO_MD_FILE, encoding="utf-8") as f:
                    _kodik_md.update(json.load(f))
            except (FileNotFoundError, ValueError):
                pass
            _kodik_md.setdefault("_", {})  # файл прочитан (или его нет) - второй раз не читаем
        return _kodik_md.get(kp) or {}


def kino_card(r: dict) -> dict:
    md = r.get("material_data") or {}
    serial = "serial" in (r.get("type") or "")
    kp = str(r.get("kinopoisk_id"))
    kodik_md(kp)
    keep = ("title", "title_en", "poster_url", "kinopoisk_rating", "imdb_rating", "description", "genres", "all_status", "episodes_total", "episodes_aired")
    with _kodik_md_lock:
        _kodik_md[kp] = {**{k: md[k] for k in keep if md.get(k)}, "year": r.get("year"), "serial": serial}
    return _kino_card(f"kp{kp}" + ("s1" if serial else ""), md.get("title") or r.get("title") or "", md.get("title_en") or r.get("title_orig") or "",
                      md.get("poster_url") or "", str(r.get("year") or ""), "tv" if serial else "movie",
                      md.get("kinopoisk_rating") or md.get("imdb_rating") or "", "ongoing" if md.get("all_status") == "ongoing" else "released")


def kino_cards(rows: list) -> list:
    out, seen = [], set()
    for r in rows:
        if r.get("kinopoisk_id") and r["kinopoisk_id"] not in seen:
            seen.add(r["kinopoisk_id"])
            out.append(kino_card(r))
    return out


def kino_list(section: str, page: int) -> list:
    """Подборки из Kodik. Строка в его ответе - одна озвучка, поэтому берём с запасом и склеиваем по фильму."""
    year = time.localtime().tm_year
    params = {"with_material_data": "true", "limit": 100,
              "types": "foreign-serial,russian-serial" if section == "serials" else "foreign-movie,russian-movie"}
    if section == "new":
        params.update(sort="updated_at", year=f"{year - 1},{year}")
    else:
        params.update(sort="kinopoisk_rating", year=",".join(str(y) for y in range(year - 3, year + 1)))
    rows = kodik_api("list", params)
    if section != "new":
        rows = [r for r in rows if ((r.get("material_data") or {}).get("kinopoisk_votes") or 0) >= 3000]
    cards = kino_cards(rows)[(page - 1) * 30:page * 30]
    with _kodik_md_lock:
        while len(_kodik_md) > 3000:
            _kodik_md.pop(next(iter(_kodik_md)))
        snap = dict(_kodik_md)
    tmp = f"{KINO_MD_FILE}.{threading.get_ident()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(snap, f, ensure_ascii=False)
        os.replace(tmp, KINO_MD_FILE)
    except OSError:
        pass
    return cards


def kino_search(q: str) -> list:
    """Фильмы и сериалы по названию (или ссылке на Кинопоиск/IMDb)."""
    m = KP_LINK.search(q) or IMDB_LINK.search(q)
    if m:
        try:
            d = kino_detail(("kp" if m.group(1).isdecimal() else "") + m.group(1).lower())
        except LookupError:
            return []
        return [_kino_card(d["id"], d["russian"], d["name"], d["poster"], d["year"], d["kind"], d["score"], d["status"])]
    found = _try(kp_api, "/api/v2.1/films/search-by-keyword?" + urllib.parse.urlencode({"keyword": q}))
    if found and found.get("films"):
        tv = ("TV_SERIES", "MINI_SERIES")
        return [_kino_card(f"kp{f['filmId']}" + ("s1" if f.get("type") in tv else ""), f.get("nameRu") or "", f.get("nameEn") or "",
                           f.get("posterUrlPreview") or "", str(f.get("year") or ""), "tv" if f.get("type") in tv else "movie",
                           f.get("rating") if re.fullmatch(r"\d\.\d", str(f.get("rating") or "")) else "")
                for f in found["films"] if f.get("filmId")]
    hits = imdb_suggest(q)
    wd = _try(wd_by_imdb, [h["imdb"] for h in hits]) or {}
    ids = kino_ids()
    kps = [(wd.get(h["imdb"]) or {}).get("kp") or ids.get(h["imdb"]) for h in hits]
    # Рейтинг Кинопоиска - всем карточкам сразу (по сутки в кэше); не успел за 5 с - карточка без звезды
    pool = ThreadPoolExecutor(max_workers=8)
    jobs = {kp: pool.submit(_try, kp_rating, kp) for kp in set(filter(None, kps))}
    futures_wait(list(jobs.values()), timeout=5)
    pool.shutdown(wait=False)
    out = []
    for h, kp in zip(hits, kps):
        w = wd.get(h["imdb"]) or {}
        xid = (f"kp{kp}" if kp else h["imdb"]) + ("s1" if h["kind"] == "tv" else "")
        job = jobs.get(kp)
        score = (job.result() or "") if job and job.done() else ""
        out.append(_kino_card(xid, w.get("ru") or "", h["name"], h["poster"], h["year"], h["kind"], score))
    return out


def _js_json(page: str, key: str):
    """Значение JSON после `key:` в скрипте страницы плеера."""
    m = re.search(r"\b" + key + r"\s*:\s*", page)
    if not m:
        return None
    try:
        return json.JSONDecoder().raw_decode(page, m.end())[0]
    except ValueError:
        return None


def collaps_info(ref: str):
    """Плеер Collaps (ref - "kp/<номер>" или "imdb/tt<номер>"): поток HLS со всеми озвучками дорожками, у сериала - по сезонам.
    Сбой связи - ошибка, а не "фильма нет": пустой ответ кэшируется, ошибка - нет."""
    def get():
        try:
            page, _, _ = fetch_text(f"{COLLAPS_BASE}/embed/{ref}", headers=BROWSER_UA, timeout=15)
        except ConnectionError as e:
            if "HTTP 404" in str(e):
                return None
            raise
        title = re.search(r"<title>([^<]*)", page)
        poster = re.search(r'poster:\s*"([^"]+)"', page)
        out = {"title": html.unescape(title.group(1)).split(" / ")[0].strip() if title else "", "poster": poster.group(1) if poster else "",
               "film": None, "seasons": {}}
        seasons = _js_json(page, "seasons")
        if isinstance(seasons, list):
            for s in seasons:
                if s.get("blocked"):
                    continue
                eps = {str(e.get("episode")): {"hls": e.get("hls"), "dash": e.get("dash"), "dasha": e.get("dasha"),
                                               "names": (e.get("audio") or {}).get("names") or []}
                       for e in s.get("episodes") or [] if e.get("hls") or e.get("dash") or e.get("dasha")}
                if eps:
                    out["seasons"][int(s.get("season") or 1)] = eps
        else:
            hls = re.search(r'hls:\s*"([^"]+)"', page)
            audio = _js_json(page, "audio") or {}
            if hls:
                out["film"] = {"hls": hls.group(1), "names": audio.get("names") or []}
        return out if out["film"] or out["seasons"] else None
    return _cached("collaps:" + ref, 3600, get)


def kino_detail(xid: str) -> dict:
    m = KINO_RE.match(xid)
    if not m:
        raise LookupError("Нет такого фильма")
    imdb = "tt" + m.group(2) if m.group(1) == "tt" else ""
    kp = m.group(2) if m.group(1) == "kp" else kino_ids().get(imdb, "")
    season = int(m.group(3) or 0)
    w = (_try(wd_by_kp, kp) if kp else (_try(wd_by_imdb, [imdb]) or {}).get(imdb)) or {}
    kp, imdb = kp or w.get("kp", ""), imdb or w.get("imdb", "")
    sug = next((h for h in (_try(imdb_suggest, imdb) or []) if h["imdb"] == imdb), {}) if imdb else {}
    k = (_try(kp_film, kp) if kp else None) or {}
    md = kodik_md(kp) if kp else {}
    col = _try(collaps_info, f"kp/{kp}") if kp else None
    if not col and imdb:
        col = _try(collaps_info, f"imdb/{imdb}")
    if not (col or w or sug or k or md):
        raise LookupError("Этого фильма не нашлось ни в одном источнике")
    seasons = sorted(s for s in ((col or {}).get("seasons") or {}) if s > 0)
    serial = bool(k["serial"]) if "serial" in k else sug["kind"] == "tv" if sug else md["serial"] if md else bool(seasons)
    eps = 1
    if serial:
        season = season if season in seasons else (seasons[0] if seasons else season or 1)
        # Collaps не знает сериал - число серий из Kodik (иначе плеер и очередь сочтут его фильмом)
        eps = max(len(((col or {}).get("seasons") or {}).get(season) or {}) or int(md.get("episodes_aired") or md.get("episodes_total") or 0), 1)
    title = re.sub(r"\s*\(\d+ сезон\).*$", "", k.get("nameRu") or md.get("title") or w.get("ru") or (col or {}).get("title") or "")
    en = k.get("nameOriginal") or md.get("title_en") or w.get("en") or sug.get("name") or ""
    desc = k.get("description") or md.get("description") or (_try(wiki_summary, w["wiki"]) if w.get("wiki") else "") or ""
    score = k.get("ratingKinopoisk") or md.get("kinopoisk_rating") or (_try(kp_rating, kp) if kp else "") or md.get("imdb_rating") or ""
    # Сезон, которого нет, заменён первым: отдаём настоящий id, чтобы история и очередь не разошлись
    cid = (f"kp{kp}" if kp else imdb) + (f"s{season}" if serial else "")
    return {"id": cid, "mal_id": "", "media": "kino", "kp": kp, "imdb": imdb, "season": season if serial else 0, "seasons": seasons if serial else [],
            "name": en if en != title else "", "russian": (title or en) + (f": сезон {season}" if serial and len(seasons) > 1 else ""),
            "english": en, "poster": k.get("posterUrl") or md.get("poster_url") or sug.get("poster") or (col or {}).get("poster") or "",
            "score": score, "year": str(k.get("year") or md.get("year") or w.get("year") or sug.get("year") or ""),
            "episodes": eps, "episodes_total": eps, "episodes_aired": eps, "kind": "tv" if serial else "movie",
            "status": "ongoing" if md.get("all_status") == "ongoing" else "released",
            "genres": [g["genre"] for g in k.get("genres") or [] if g.get("genre")] or md.get("genres") or w.get("genres") or [],
            "description": desc}


def kino_franchise(xid: str) -> dict:
    d = kino_detail(xid)
    base = f"kp{d['kp']}" if d["kp"] else d["imdb"]
    return {"items": [{"id": f"{base}s{s}", "name": f"Сезон {s}", "year": "", "kind": "сериал", "poster": d["poster"], "date": s,
                       "current": s == d["season"], "my": None} for s in d["seasons"]] if len(d["seasons"]) > 1 else []}


def collaps_find(meta):
    # Как на странице: сначала по номеру Кинопоиска, нет - по IMDb
    ref, col = "", None
    for ref in [f"kp/{meta['kp']}"] * bool(meta["kp"]) + [f"imdb/{meta['imdb']}"] * bool(meta.get("imdb")):
        col = _try(collaps_info, ref)  # таймаут по одному номеру - пробуем другой
        if col:
            break
    if not col:
        return None
    items = {"1": col["film"]} if meta["kind"] == "movie" and col["film"] else col["seasons"].get(meta["season"]) or {}
    if not items:
        return None
    names = []
    for it in items.values():
        names += [n for n in it["names"] if n not in names and n.lower() != "delete"]
    voices = [{"id": n, "title": n, "type": "voice", "episodes": len(items)} for n in names] or [{"id": "", "title": "Collaps", "type": "voice", "episodes": len(items)}]
    return {"ref": {"ref": ref, "season": meta["season"] if meta["kind"] != "movie" else 0}, "voices": voices,
            "episodes": sorted(items, key=lambda e: int(e) if e.isdecimal() else 0)}


def collaps_stream(ref, ep, voice):
    col = collaps_info(ref["ref"])
    it = col["film"] if not ref["season"] else (col["seasons"].get(ref["season"]) or {}).get(str(ep))
    if not it or not it.get("hls"):
        raise ValueError("Collaps: нет этой серии")
    # Озвучки - дорожки одного потока: страница включает нужную по номеру (имя дорожки в плейлисте кончается номером)
    audio = it["names"].index(voice) if voice in it["names"] else None
    # Куски видео Collaps привязаны к User-Agent, с которым открыли страницу плеера (у любого другого браузера - 410),
    # поэтому только через сервер и с тем же User-Agent, напрямую из браузера нельзя
    urls = {k: v for k, v in make_all_routes(it["hls"], BROWSER_UA).items() if k != "direct"}
    return {"streams": [{"quality": "Авто", "hls": True, "urls": urls, "audio": audio}], "skips": [], "iframe": None}


def kodik_kp_find(meta):
    if not meta["kp"] or meta["kind"] != "movie" and meta["season"] != 1:
        return None  # парсер Kodik открывает только первый сезон и только по номеру Кинопоиска
    voices = kodik_translations(meta["kp"], "kinopoisk")
    if not voices:
        return None
    eps = ["1"] if meta["kind"] == "movie" else _eps_list(max(v["episodes"] for v in voices) or meta["episodes"])
    return {"ref": {"kp": meta["kp"], "film": meta["kind"] == "movie"}, "voices": voices, "episodes": eps}


def kodik_kp_stream(ref, ep, voice):
    return {**kodik_stream(ref["kp"], "0" if ref["film"] else ep, voice, "kinopoisk"), "iframe": None}


def yt_dlp(*args, timeout: int = 60) -> dict:
    sp = SOCKS_PROXIES[YT_VIA]
    cmd = [sys.executable, YTDLP, "-J", "--no-warnings", "--no-playlist"] + (["--proxy", f"socks5://{sp[0]}:{sp[1]}"] if sp else []) + list(args)
    with _ytdlp_slots:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise ValueError("YouTube: " + (r.stderr.strip().splitlines() or ["не ответил"])[-1][:200])
    return json.loads(r.stdout)


def yt_info(vid: str) -> dict:
    """Ролик без лишнего: полный ответ yt-dlp - сотни килобайт. Адрес потока живёт около 6 часов - держим час."""
    def get():
        d = yt_dlp(f"https://www.youtube.com/watch?v={vid}")
        hls = [f["manifest_url"] for f in d.get("formats") or [] if (f.get("protocol") or "").startswith("m3u8") and f.get("manifest_url")]
        return {**{k: d.get(k) for k in ("id", "title", "channel", "uploader", "duration", "upload_date", "description")}, "hls": hls[:1]}
    return _cached("yt:" + vid, 3600, get)


def _dur(sec) -> str:
    sec = int(sec or 0)
    return f"{sec // 3600}:{sec % 3600 // 60:02d}:{sec % 60:02d}" if sec >= 3600 else f"{sec // 60}:{sec % 60:02d}" if sec else ""


def yt_card(e: dict) -> dict:
    vid = e.get("id") or ""
    return {"id": "yt" + vid, "media": "yt", "russian": e.get("title") or "", "name": e.get("channel") or e.get("uploader") or "",
            "poster": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg", "score": "", "year": (e.get("upload_date") or "")[:4],
            "duration": int(e.get("duration") or 0), "sub": " · ".join(x for x in (e.get("channel") or e.get("uploader") or "", _dur(e.get("duration"))) if x),
            "kind": "youtube", "status": "released", "episodes": 1, "episodes_aired": 1}


def yt_search(q: str) -> list:
    m = YT_LINK.search(q)
    if m:
        return [yt_card(yt_info(m.group(1)))]
    found = _cached("yts:" + q.lower(), 3600, lambda: yt_dlp("--flat-playlist", f"ytsearch20:{q}"))
    return [yt_card(e) for e in found.get("entries") or [] if e.get("id") and len(e["id"]) == 11]


def yt_detail(xid: str) -> dict:
    m = YT_RE.match(xid)
    if not m:
        raise LookupError("Нет такого ролика")
    d = yt_info(m.group(1))
    return {**yt_card(d), "id": xid, "mal_id": "", "english": "", "episodes_total": 1, "genres": [], "description": (d.get("description") or "")[:3000]}


def yt_find(meta):
    return {"ref": meta["id"][2:], "voices": [{"id": "", "title": "YouTube", "type": "voice", "episodes": 1}], "episodes": ["1"]}


def yt_stream(ref, ep, voice):
    hls = yt_info(ref).get("hls")
    if not hls:
        _media_cache.pop("yt:" + ref, None)
        raise ValueError("YouTube не дал поток")
    return {"streams": [{"quality": "Авто", "hls": True, "urls": {YT_VIA: sign_proxy_url(hls[0], {}, YT_VIA)}, "audio": None}],
            "skips": [], "iframe": None}


KINO_SOURCES = {"collaps": ("Collaps", "ru", collaps_find, collaps_stream), "kodik": ("Kodik", "ru", kodik_kp_find, kodik_kp_stream)}
YT_SOURCES = {"youtube": ("YouTube", "en", yt_find, yt_stream)}


def media_kind(xid: str) -> str:
    return "yt" if YT_RE.match(xid) else "kino" if KINO_RE.match(xid) else "anime" if xid.isdecimal() else ""


def sources_for(xid: str) -> dict:
    return {"yt": YT_SOURCES, "kino": KINO_SOURCES}.get(media_kind(xid), SOURCES)


def media_detail(xid: str) -> dict:
    kind = media_kind(xid)
    return yt_detail(xid) if kind == "yt" else kino_detail(xid) if kind == "kino" else shiki_anime_detail(xid)


def media_card(xid: str) -> dict:
    """Карточка фильма или ролика для очереди: те же поля, что у аниме, и настоящий id."""
    d = media_detail(xid)
    return {k: d.get(k) for k in ("id", "media", "russian", "name", "poster", "score", "year", "kind", "status", "episodes", "episodes_aired",
                                  "duration", "sub", "kp", "imdb") if d.get(k) not in (None, "")}


def media_link(q: str) -> list:
    """Вставили ссылку на Кинопоиск, IMDb или YouTube в обычный поиск - сразу этот фильм или ролик."""
    if YT_LINK.search(q):
        return yt_search(q)
    if KP_LINK.search(q) or IMDB_LINK.search(q):
        return kino_search(q)
    return []


def link_ids(text: str) -> list:
    """Все ссылки из текста по порядку: аниме Shikimori - номер, фильм - kp<номер> или tt<номер>, ролик - yt<номер>."""
    pats = [(r"/animes/[a-z]*(\d+)", ""), (KP_LINK.pattern, "kp"), (IMDB_LINK.pattern, ""), (YT_LINK.pattern, "yt")]
    found = []
    for pat, pre in pats:
        found += [(m.start(), pre + (m.group(1) if pre == "yt" else m.group(1).lower())) for m in re.finditer(pat, text, re.I)]
    return list(dict.fromkeys(x for _, x in sorted(found)))


# --- Кэш лент: ответ сразу (из памяти или с диска), обновление в фоне ---

CACHE_DIR = os.path.join(DATA_DIR, "cache")
_feeds = {}  # ключ -> {"at": время сборки, "data": ...}
_feeds_busy = set()
_feeds_lock = threading.Lock()
_feeds_build = {}  # ключ -> замок: одну и ту же ленту собирает один запрос, остальные ждут готовую


def _feed_path(key: str) -> str:
    return os.path.join(CACHE_DIR, hashlib.sha1(key.encode("utf-8")).hexdigest()[:20] + ".json.gz")


def _feed_build(key: str, build) -> dict:
    began = time.time()
    data = build()
    hit = {"at": time.time(), "began": began, "data": data}
    tmp = _feed_path(key) + f".{threading.get_ident()}.tmp"
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        with gzip.open(tmp, "wt", encoding="utf-8", compresslevel=5) as f:
            json.dump(hit, f, ensure_ascii=False)
        os.replace(tmp, _feed_path(key))
        # Страниц каталога может набраться много: на диске - за две недели
        for name in os.listdir(CACHE_DIR):
            path = os.path.join(CACHE_DIR, name)
            if name.endswith(".gz") and time.time() - os.path.getmtime(path) > 14 * 86400:
                os.unlink(path)
    except OSError:
        # Лента уже собрана, диск ей не обязателен
        try:
            os.unlink(tmp)
        except OSError:
            pass
    with _feeds_lock:
        _feeds[key] = hit
        # В памяти - последние 60
        for old in sorted(_feeds, key=lambda k: _feeds[k]["at"])[:-60]:
            _feeds.pop(old, None)
    return hit


def cached_feed(key: str, ttl: int, build, fresh: bool = False) -> dict:
    """Готовая лента отдаётся сразу, даже устаревшая: свежая собирается в фоне и придёт к следующему запросу.
    fresh - кнопка "Обновить": собрать сейчас."""
    hit = _feeds.get(key)
    if not hit and os.path.exists(_feed_path(key)):
        try:
            with gzip.open(_feed_path(key), "rt", encoding="utf-8") as f:
                hit = _feeds[key] = json.load(f)
        except Exception:
            hit = None
    with _feeds_lock:
        lock = _feeds_build.setdefault(key, threading.Lock())
    if fresh or not hit:
        came = time.time()
        with lock:
            now = _feeds.get(key)
            # Собрана по нажатию другого запроса или начата вместе с ним; начатая раньше могла взять старые списки
            if now and (not fresh or now.get("began", 0) >= came - 1):
                return now
            try:
                return _feed_build(key, build)
            except Exception:
                if hit:
                    return hit  # Shikimori не ответил на "Обновить" - остаётся прежняя лента
                raise
    if time.time() - hit["at"] > ttl:
        with _feeds_lock:
            start = key not in _feeds_busy
            _feeds_busy.add(key)
        if start:
            def refresh():
                try:
                    with lock:
                        # Пока ждали, могли нажать "Обновить" - его свежую ленту не затираем
                        if _feeds.get(key, hit)["at"] <= hit["at"]:
                            _feed_build(key, build)
                except Exception:
                    pass  # Shikimori недоступен - остаётся прежняя лента
                finally:
                    _feeds_busy.discard(key)
            threading.Thread(target=refresh, daemon=True).start()
    return hit


# --- Жанры и каталог (GraphQL Shikimori: в списках пользователей жанров нет) ---

GENRES_FILE = os.path.join(DATA_DIR, "genres.json")
_genres = {}  # id аниме -> названия жанров
_genres_lock = threading.Lock()
try:
    with open(GENRES_FILE, "r", encoding="utf-8") as _f:
        _genres.update(json.load(_f))
except Exception:
    pass


def shiki_graphql(query: str) -> dict:
    # Теми же выходами по очереди, что и остальные запросы к Shikimori
    domain = urllib.parse.urlsplit(SHIKI_BASE).hostname
    d, last_err = None, None
    for via in get_route_order_for_domain(domain):
        sp = SOCKS_PROXIES[via]
        proxy = {"https": f"socks5h://{sp[0]}:{sp[1]}"} if sp else None
        try:
            r = _requests.post(SHIKI_BASE + "/api/graphql", json={"query": query}, headers=SHIKI_UA, proxies=proxy, timeout=20)
            r.raise_for_status()
            d = r.json()
        except Exception as e:
            last_err = e
            continue
        remember_route_for_domain(domain, via)
        break
    if d is None:
        raise last_err or ConnectionError(f"{domain} недоступен")
    if d.get("errors"):
        raise RuntimeError("Shikimori: " + str(d["errors"][0].get("message"))[:200])
    return d["data"]


def _genres_fill(ids: list) -> None:
    if not _genres_lock.acquire(blocking=False):
        return
    try:
        for i in range(0, len(ids), 50):
            chunk = ids[i:i + 50]
            rows = shiki_graphql('{animes(ids:"%s",limit:50){id genres{russian}}}' % ",".join(chunk))["animes"]
            got = {str(a["id"]): [g["russian"] for g in a.get("genres") or [] if g["russian"] != "Удостоено наград"] for a in rows}
            _genres.update({x: got.get(x, []) for x in chunk})
            time.sleep(0.7)  # у Shikimori предел 90 запросов в минуту
    except Exception:
        pass  # остальные доберём при следующем запросе
    finally:
        try:
            tmp = GENRES_FILE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(_genres, f, ensure_ascii=False)
            os.replace(tmp, GENRES_FILE)
        finally:
            _genres_lock.release()


def with_genres(*lists) -> bool:
    """Дописывает карточкам жанры; неизвестные запрашивает в фоне и возвращает True - ответ ещё неполный."""
    missing = []
    for items in lists:
        for i, c in enumerate(items):
            g = _genres.get(str(c.get("id")))
            if g is None:
                if str(c.get("id")).isdigit():
                    missing.append(str(c["id"]))
            else:
                # Новая карточка, а не правка старой: её в этот момент может отдавать соседний запрос
                items[i] = {**c, "genres": g}
    if missing:
        threading.Thread(target=_genres_fill, args=(list(dict.fromkeys(missing)),), daemon=True).start()
    return bool(missing)


def genre_list() -> list:
    # Идолы, питомцы и прочие редкие темы остаются: фронт показывает жанры первыми, темы - под "ещё"
    rows = shiki_graphql("{genres(entryType: Anime){id russian kind}}")["genres"]
    return [g for g in rows if g["russian"] not in ("Хентай", "Эротика", "Яой", "Юри", "Удостоено наград")]


def catalog(genres: str, status: str, kind: str, order: str, page: int) -> dict:
    args = [f"page:{page}", "limit:40", "censored:true", f"order:{order}"]
    for name, value in (("genre", genres), ("status", status), ("kind", kind)):
        if value:
            args.append(f'{name}:"{value}"')
    rows = shiki_graphql("{animes(%s){id name russian score airedOn{year} kind status episodes episodesAired "
                         "poster{mainUrl} genres{russian}}}" % ",".join(args))["animes"]
    items = [{"id": str(a["id"]), "russian": a.get("russian") or a.get("name") or "", "name": a.get("name") or "",
              "poster": (a.get("poster") or {}).get("mainUrl") or "", "score": a.get("score") or "",
              "year": str((a.get("airedOn") or {}).get("year") or ""), "kind": a.get("kind") or "",
              "status": a.get("status") or "", "episodes": a.get("episodes") or 0,
              "episodes_aired": a.get("episodesAired") or 0,
              "genres": [g["russian"] for g in a.get("genres") or []]} for a in rows]
    return {"items": items, "more": len(rows) == 40}


# --- Главная и друзья с Shikimori ---

_shiki_cache = {}
SHIKI_UA = {"User-Agent": "AniMax personal"}


def shiki_get(path: str, ttl: int = 600):
    hit = _shiki_cache.get(path)
    if hit and hit[1] > time.time():
        return hit[0]
    for attempt in range(3):
        try:
            data, _, _ = fetch_json(SHIKI_BASE + path, headers=SHIKI_UA)
            break
        except ConnectionError as e:
            # У Shikimori предел 5 запросов в секунду: ждём секунду, как он просит, а не показываем ошибку
            if "HTTP 429" not in str(e) or attempt == 2:
                raise
            time.sleep(1.1)
    for old in [k for k, v in list(_shiki_cache.items()) if v[1] < time.time()]:
        _shiki_cache.pop(old, None)
    _shiki_cache[path] = (data, time.time() + ttl)
    return data


def shiki_card(a: dict) -> dict:
    img = (a.get("image") or {}).get("original") or ""
    if img.startswith("/"):
        img = SHIKI_BASE + img
    aired = a.get("aired_on") or ""
    return {"id": str(a.get("id")), "russian": a.get("russian") or a.get("name") or "", "name": a.get("name") or "",
            "poster": img, "score": a.get("score") or "", "year": aired[:4], "kind": a.get("kind") or "",
            "status": a.get("status") or "", "episodes": a.get("episodes") or 0, "episodes_aired": a.get("episodes_aired") or 0}


def shiki_hidden(ids: list) -> list:
    """Аниме, которые Shikimori прячет как цензурные: обычный запрос отвечает 404, GraphQL отдаёт (без постера)."""
    rows = shiki_graphql('{animes(ids:"%s",limit:50,censored:false){%s description}}' % (",".join(ids), GQL_ANIME))["animes"]
    return [_gql_anime(a) for a in rows]


GQL_ANIME = "id name russian score airedOn{date} kind status episodes episodesAired poster{mainUrl}"


def _gql_anime(a: dict) -> dict:
    """Аниме из GraphQL - в том виде, что отдаёт обычный API."""
    return {"id": int(a["id"]), "name": a.get("name"), "russian": a.get("russian"), "score": str(a.get("score") or ""),
            "aired_on": (a.get("airedOn") or {}).get("date"), "kind": a.get("kind"), "status": a.get("status"),
            "episodes": a.get("episodes") or 0, "episodes_aired": a.get("episodesAired") or 0, "description": a.get("description"),
            "image": {"original": (a.get("poster") or {}).get("mainUrl") or ""}}


def shiki_anime(anime_id: str) -> dict:
    path = f"/api/animes/{urllib.parse.quote(str(anime_id))}"
    try:
        return shiki_get(path, 3600)
    except ConnectionError as e:
        rows = shiki_hidden([str(anime_id)]) if "HTTP 404" in str(e) and str(anime_id).isdecimal() else []
        if not rows:
            raise
        _shiki_cache[path] = (rows[0], time.time() + 3600)
        return rows[0]


def shiki_cards(ids: list) -> list:
    rows = shiki_get(f"/api/animes?ids={','.join(ids)}&limit=50", 600)
    known = {str(a["id"]) for a in rows}
    rest = [i for i in ids if i not in known]
    return [shiki_card(a) for a in rows + (shiki_hidden(rest) if rest else [])]


def shiki_user(nick: str) -> dict:
    return shiki_get(f"/api/users/{urllib.parse.quote(nick)}?is_nickname=1", 86400)


def shiki_rates(user_id, ttl: int = 600) -> list:
    out, page = [], 1
    while page < 20:
        chunk = shiki_get(f"/api/users/{user_id}/anime_rates?limit=500&page={page}", ttl)
        out.extend(chunk)
        if len(chunk) < 500:
            break
        page += 1
    known = {str((r.get("anime") or {}).get("id")) for r in out}
    try:
        out.extend(r for r in shiki_rates_hidden(user_id, ttl) if str(r["anime"]["id"]) not in known)
    except Exception as e:
        print("Скрытые аниме из списка не пришли:", repr(e), flush=True)
    return out


def shiki_rates_hidden(user_id, ttl: int = 600) -> list:
    """Обычный список молча пропускает аниме, которые Shikimori прячет как цензурные (например 60168), GraphQL их отдаёт.
    Весь список через GraphQL - десятки запросов, поэтому только 100 последних отметок: то, что смотрят сейчас.
    Ключ кэша с "/anime_rates" - его сбрасывают вместе с обычным списком."""
    key = f"gql/anime_rates/{int(user_id)}"
    hit = _shiki_cache.get(key)
    if hit and hit[1] > time.time():
        return hit[0]
    out = []
    for page in (1, 2):
        rows = shiki_graphql('{userRates(userId:%d,targetType:Anime,limit:50,page:%d,order:{field:updated_at,order:desc})'
                             '{status episodes score updatedAt anime{%s}}}' % (int(user_id), page, GQL_ANIME))["userRates"]
        out += [{"status": r["status"], "episodes": r.get("episodes") or 0, "score": r.get("score") or 0, "updated_at": r.get("updatedAt"),
                 "anime": _gql_anime(r["anime"])} for r in rows if r.get("anime")]
        if len(rows) < 50:
            break
    _shiki_cache[key] = (out, time.time() + ttl)
    return out


def current_season() -> str:
    t = time.localtime()
    names = ("winter", "winter", "winter", "spring", "spring", "spring", "summer", "summer", "summer", "fall", "fall", "fall")
    return f"{names[t.tm_mon - 1]}_{t.tm_year}"


def home_feed(fresh: bool = False, user: str = OWNER) -> dict:
    d = load_data(user)
    cont = sorted(d.get("history", {}).values(), key=lambda x: -x.get("updated", 0))[:20]
    nick = (d.get("settings") or {}).get("shikimori_nick") or user_nick(user)
    try:
        hit = cached_feed("home:" + nick, 600, lambda: _home_build(nick), fresh)
        out = {**hit["data"], "at": hit["at"]}
    except Exception:
        # Shikimori не отвечает или ник с опечаткой - "Продолжить" от него не зависит
        out = {"awaited": [], "watching": [], "ongoing": [], "latest": []}
    pending = with_genres(cont, out["awaited"], out["watching"], out["ongoing"], out["latest"])
    return {**out, "continue": cont, "genres_pending": pending}


def _home_build(nick: str) -> dict:
    out = {"awaited": [], "watching": [], "ongoing": [], "latest": []}
    try:
        for r in shiki_rates(shiki_user(nick)["id"]):
            card = shiki_card(r.get("anime") or {})
            if r.get("status") in ("watching", "rewatching"):
                out["watching"].append({**card, "episodes_watched": r.get("episodes") or 0})
            elif r.get("status") == "planned" and card["status"] in ("ongoing", "released"):
                out["awaited"].append(card)
        out["awaited"].sort(key=lambda c: (c["status"] != "ongoing", -float(c["score"] or 0)))
    except Exception:
        pass
    try:
        latest = [shiki_card(a) for a in shiki_get(f"/api/animes?season={current_season()}&order=popularity&limit=50&kind=tv")]
        ids = {c["id"] for c in latest}
        ongoing = [shiki_card(a) for a in shiki_get("/api/animes?status=ongoing&order=popularity&limit=50")]
        out["latest"] = latest
        out["ongoing"] = [c for c in ongoing if c["id"] not in ids]
    except Exception:
        if not out["awaited"] and not out["watching"]:
            raise  # Shikimori не ответил совсем - пустую ленту не запоминаем
    return out


def social_settings(d: dict) -> dict:
    st = d.setdefault("settings", {})
    st.setdefault("shikimori_nick", DEFAULT_NICK)
    st.setdefault("friends_manual", [])
    st.setdefault("friends_hidden", [])
    st.setdefault("use_shiki_friends", True)
    return st


def social_feed(fresh: bool = False, user: str = OWNER) -> dict:
    d = load_data(user)
    st = social_settings(d)
    # Все, у кого есть логин на сайте, - участники друг у друга, даже если на Shikimori не в друзьях
    site = sorted(u["nick"] for u in load_users().values())
    key = "social:" + json.dumps([st["shikimori_nick"], st["friends_manual"], sorted(st["friends_hidden"]),
                                  st["use_shiki_friends"]] + ([site] if site else []), ensure_ascii=False)
    if fresh:
        for path in [p for p in list(_shiki_cache) if "/anime_rates" in p or "/friends" in p]:
            _shiki_cache.pop(path, None)
    hit = cached_feed(key, 600, lambda: _social_build(st, site), fresh)
    out = {**hit["data"], "settings": st, "at": hit["at"]}
    out["genres_pending"] = with_genres(out["items"])
    return out


def _social_build(st: dict, site: list) -> dict:
    if not (st["shikimori_nick"] or DEFAULT_NICK):
        return {"users": [], "items": [], "settings": st, "error": "Укажи свой ник Shikimori в настройках"}
    me = shiki_user(st["shikimori_nick"] or DEFAULT_NICK)
    users = [{"nick": me["nickname"], "avatar": me.get("avatar") or "", "me": True, "from": "shikimori", "id": me["id"]}]
    hidden = {n.lower() for n in st["friends_hidden"]}
    if st["use_shiki_friends"]:
        for f in shiki_get(f"/api/users/{me['id']}/friends?limit=100", 3600):
            if f["nickname"].lower() not in hidden:
                users.append({"nick": f["nickname"], "avatar": f.get("avatar") or "", "me": False, "from": "shikimori", "id": f["id"]})
    known = {u["nick"].lower() for u in users}
    for nick in [n for n in site if n.lower() not in hidden] + st["friends_manual"]:
        if nick.lower() in known:
            continue
        try:
            u = shiki_user(nick)
        except Exception:
            continue
        known.add(u["nickname"].lower())
        users.append({"nick": u["nickname"], "avatar": u.get("avatar") or "", "me": False,
                      "from": "manual" if nick in st["friends_manual"] else "site", "id": u["id"]})
    items = {}
    # Списки всех участников грузятся одновременно: по очереди выходило около секунды на каждого
    with ThreadPoolExecutor(max_workers=4) as pool:
        rates = list(pool.map(lambda u: shiki_rates(u["id"]), users))
    for u, rows in zip(users, rates):
        for r in rows:
            a = r.get("anime") or {}
            item = items.setdefault(str(a.get("id")), {**shiki_card(a), "rates": {}})
            item["rates"][u["nick"]] = {"status": r.get("status"), "episodes": r.get("episodes") or 0, "score": r.get("score") or 0}
    for u in users:
        u.pop("id", None)
    return {"users": users, "items": list(items.values()), "settings": st}


# --- Запись в Shikimori: вход каждого через OAuth, статусы, просмотренные серии ---
# shikimori.json: {"client": {"id", "secret"}, "tokens": {пользователь: ...}, "pending": {пользователь: {аниме: серия}}}
# Документация: https://shikimori.io/oauth и https://shikimori.io/api/doc/2.0/user_rates

SHIKI_AUTH_FILE = os.path.join(os.path.dirname(DATA_FILE), "shikimori.json")
SHIKI_APP = {"User-Agent": "AniMax"}  # Shikimori просит здесь название приложения
RATE_STATUSES = ("planned", "watching", "rewatching", "completed", "on_hold", "dropped")
_shiki_auth_lock = threading.RLock()
_token_lock = threading.Lock()
_rate_lock = threading.Lock()  # запись в списки по одной: фоновая отправка не перебивает ручное изменение
_push_wake = threading.Event()
_pushed = {}  # (пользователь, аниме) -> (серия, время): конец серии сообщает о ней каждые 10 с


def shiki_auth() -> dict:
    with _shiki_auth_lock:
        try:
            with open(SHIKI_AUTH_FILE, encoding="utf-8") as f:
                db = json.load(f)
        except FileNotFoundError:
            db = {}
        for key in ("client", "tokens", "pending"):
            db.setdefault(key, {})
        return db


def shiki_send(method: str, path: str, token: str = "", **kw):
    """Запрос к Shikimori теми же выходами по очереди, что и остальные. Ответ сервера не разбирается."""
    domain = urllib.parse.urlsplit(SHIKI_BASE).hostname
    headers = {**SHIKI_APP, **({"Authorization": "Bearer " + token} if token else {})}
    last_err = None
    for via in get_route_order_for_domain(domain):
        sp = SOCKS_PROXIES[via]
        proxy = {"https": f"socks5h://{sp[0]}:{sp[1]}"} if sp else None
        try:
            r = _requests.request(method, SHIKI_BASE + path, headers=headers, proxies=proxy, timeout=20, **kw)
        except _requests.RequestException as e:
            last_err = e
            continue
        if r.status_code >= 500 or (r.status_code == 403 and "json" not in r.headers.get("Content-Type", "")):
            last_err = ConnectionError(f"Shikimori ответил {r.status_code}")
            continue
        remember_route_for_domain(domain, via)
        return r
    raise ConnectionError("Shikimori сейчас не отвечает") from last_err


def _token_fields(d: dict) -> dict:
    return {"access": d["access_token"], "refresh": d["refresh_token"], "expires": time.time() + int(d.get("expires_in") or 86400)}


def shiki_connect(user: str, code: str, redirect_uri: str) -> str:
    """Обмен кода на токен после согласия на Shikimori. Возвращает ник подключённого аккаунта."""
    client = shiki_auth()["client"]
    r = shiki_send("POST", "/oauth/token", data={"grant_type": "authorization_code", "client_id": client.get("id"),
                                                 "client_secret": client.get("secret"), "code": code, "redirect_uri": redirect_uri})
    if r.status_code != 200:
        raise PermissionError("Shikimori не принял вход: проверь Client ID, Secret и Redirect URI приложения")
    tok = _token_fields(r.json())
    me = shiki_send("GET", "/api/users/whoami", tok["access"]).json()
    if not me or not me.get("id"):
        raise PermissionError("Shikimori не сказал, чей это аккаунт")
    with _rate_lock, _shiki_auth_lock:  # фоновая отправка в прежний аккаунт сначала закончится
        db = shiki_auth()
        if (db["tokens"].get(user) or {}).get("id") != me["id"]:
            db["pending"].pop(user, None)  # набрано для другого аккаунта
        db["tokens"][user] = {**tok, "id": me["id"], "nick": me["nickname"]}
        write_private(SHIKI_AUTH_FILE, db)
    with _edit_lock:
        d = load_data(user)
        d["settings"]["shikimori_nick"] = me["nickname"]
        save_data(d, user)
    _push_wake.set()
    return me["nickname"]


def shiki_token(user: str) -> dict:
    """Действующий токен. Обновление - под замком: Shikimori просит не обновлять один токен из двух мест сразу."""
    def current():
        t = shiki_auth()["tokens"].get(user)
        if not t or t.get("broken"):
            raise PermissionError("Подключи Shikimori в настройках")
        return t
    t = current()
    if t["expires"] > time.time() + 60:
        return t
    with _token_lock:
        t = current()
        if t["expires"] > time.time() + 60:
            return t  # пока ждали, обновил соседний запрос
        db, was = shiki_auth(), t["refresh"]
        r = shiki_send("POST", "/oauth/token", data={"grant_type": "refresh_token", "client_id": db["client"].get("id"),
                                                     "client_secret": db["client"].get("secret"), "refresh_token": t["refresh"]})
        if r.status_code == 200:
            t.update(_token_fields(r.json()))
        elif r.status_code in (400, 401):
            t["broken"] = True
        else:
            raise ConnectionError(f"Shikimori ответил {r.status_code}")
        with _shiki_auth_lock:
            db = shiki_auth()
            if (db["tokens"].get(user) or {}).get("refresh") != was:
                return current()  # пока ждали ответ, аккаунт подключили заново
            db["tokens"][user] = t
            write_private(SHIKI_AUTH_FILE, db)
        if t.get("broken"):
            raise PermissionError("Вход в Shikimori устарел, подключи его заново в настройках")
        return t


def shiki_call(user: str, method: str, path: str, **kw):
    r = shiki_send(method, path, shiki_token(user)["access"], **kw)
    if r.status_code == 429:
        time.sleep(1.1)
        r = shiki_send(method, path, shiki_token(user)["access"], **kw)
    if r.status_code == 401:
        with _shiki_auth_lock:
            db = shiki_auth()
            if user in db["tokens"]:
                db["tokens"][user]["broken"] = True
                write_private(SHIKI_AUTH_FILE, db)
        raise PermissionError("Shikimori отозвал доступ, подключи его заново в настройках")
    if r.status_code == 429:
        raise ConnectionError("Shikimori просит подождать")
    if r.status_code >= 400:
        raise ValueError(f"Shikimori не принял изменение ({r.status_code})")
    try:
        return r.json() if r.content else None
    except ValueError:
        raise ConnectionError("Shikimori ответил не то") from None  # страница-заглушка вместо данных: повторим позже


def shiki_rate(user: str, anime_id: str):
    """Запись об аниме в списке пользователя или None."""
    rows = shiki_call(user, "GET", f"/api/v2/user_rates?user_id={shiki_token(user)['id']}&target_id={anime_id}&target_type=Anime")
    return next((r for r in rows or [] if str(r.get("target_id")) == str(anime_id)), None)


def shiki_rate_set(user: str, anime_id: str, fields) -> dict:
    """Меняет или создаёт запись в списке, fields=None - убирает аниме из списка."""
    cur = shiki_rate(user, anime_id)
    if fields is None:
        if cur:
            shiki_call(user, "DELETE", f"/api/v2/user_rates/{cur['id']}")
        res = {}
    elif cur:
        res = shiki_call(user, "PATCH", f"/api/v2/user_rates/{cur['id']}", json={"user_rate": fields})
    elif fields == {"score": 0}:
        res = {}
    else:
        if "score" in fields:
            fields = {"status": "completed", **fields}  # оценили то, чего в списке нет, - значит, посмотрели
        res = shiki_call(user, "POST", "/api/v2/user_rates", json={"user_rate": {
            **fields, "user_id": shiki_token(user)["id"], "target_id": int(anime_id), "target_type": "Anime"}})
    # Ленты со списками устарели: следующий запрос соберёт их заново
    for path in [p for p in list(_shiki_cache) if "/anime_rates" in p]:
        _shiki_cache.pop(path, None)
    for key, hit in list(_feeds.items()):
        if key.startswith(("home:", "list:", "social:")):
            hit["at"] = 0
    return {"status": (res or {}).get("status") or "", "episodes": (res or {}).get("episodes") or 0, "score": (res or {}).get("score") or 0}


def shiki_push(user: str, anime_id: str, ep: str) -> None:
    """Серия просмотрена на сайте - поставить её в очередь на отправку. Отправляет фоновый поток, сбой связи не теряет."""
    if not ep.isdecimal() or not anime_id.isdecimal() or user not in shiki_auth()["tokens"]:
        return
    if (load_data(user).get("settings") or {}).get("shiki_sync") is False:
        return
    last = _pushed.get((user, anime_id))
    if last and last[0] == int(ep) and time.time() - last[1] < 6 * 3600:
        return
    _pushed[(user, anime_id)] = (int(ep), time.time())
    with _shiki_auth_lock:
        db = shiki_auth()
        mine = db["pending"].setdefault(user, {})
        mine[anime_id] = max(int(ep), mine.get(anime_id, 0))
        write_private(SHIKI_AUTH_FILE, db)
    _push_wake.set()


def _push_drop(user: str, anime_id: str, ep: str = "") -> None:
    """Отложенная отметка больше не нужна; с ep - только если отложена именно эта серия."""
    _pushed.pop((user, anime_id), None)
    with _shiki_auth_lock:
        db = shiki_auth()
        mine = db["pending"].get(user, {})
        if anime_id in mine and ep in ("", str(mine[anime_id])):
            del mine[anime_id]
            write_private(SHIKI_AUTH_FILE, db)


def _push_one(user: str, anime_id: str, ep: int) -> None:
    """Счётчик серий на Shikimori двигается только вперёд, законченное не трогается."""
    if (load_data(user).get("settings") or {}).get("shiki_sync") is False or anime_id not in shiki_auth()["pending"].get(user, {}):
        return
    a = shiki_anime(anime_id)
    total = a.get("episodes") or 0
    cur = shiki_rate(user, anime_id) or {}
    last = bool(total and ep >= total and a.get("status") == "released")
    if total and ep > total or cur.get("status") == "completed":
        return
    if cur.get("status") in ("watching", "rewatching") and ep <= (cur.get("episodes") or 0) and not (last and cur["status"] == "watching"):
        return
    fields = {"episodes": max(ep, cur.get("episodes") or 0)}
    if cur.get("status") != "rewatching":
        fields["status"] = "completed" if last else "watching"
    shiki_rate_set(user, anime_id, fields)


def _push_loop() -> None:
    while True:
        _push_wake.wait(600)  # не ушло из-за связи - ещё раз через 10 минут
        _push_wake.clear()
        try:
            _push_all()
        except Exception as e:
            print("Отправка на Shikimori:", repr(e), flush=True)


def _push_all() -> None:
    for user, mine in shiki_auth()["pending"].items():
        for anime_id, ep in mine.items():
            try:
                with _rate_lock:
                    _push_one(user, anime_id, ep)
            except (ValueError, KeyError):
                pass  # Shikimori отказал по существу - повторять незачем
            except Exception:
                continue
            with _shiki_auth_lock:
                db = shiki_auth()
                if db["pending"].get(user, {}).get(anime_id) == ep:
                    del db["pending"][user][anime_id]
                    write_private(SHIKI_AUTH_FILE, db)


# --- Аккаунт YouTube: вход каждого через Google, новые видео подписок - в "Кино" и в очереди ---
# youtube.json: {"client": {"id", "secret"}, "tokens": {пользователь: {access, refresh, expires, channel, broken}}}
# Подписки - YouTube Data API (scope youtube.readonly, 1 единица квоты на 50 подписок), новые видео каналов - открытые RSS
# без квоты. "Смотреть позже" Google через API не отдаёт с 2016 года. Приложение в Google Cloud держать "In production":
# в режиме "Testing" вход слетает через 7 дней.

YT_AUTH_FILE = os.path.join(os.path.dirname(DATA_FILE), "youtube.json")
PRIVACY_HTML = """<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>AniMax - конфиденциальность</title><style>body{font:16px/1.5 system-ui,sans-serif;max-width:720px;margin:40px auto;padding:0 16px}</style></head>
<body><h1>AniMax: конфиденциальность</h1>
<p>AniMax - частный сайт для совместного просмотра у нескольких друзей. Вход только по логину, выданному владельцем.</p>
<p>Если вы подключаете YouTube, сайт с правом только на чтение (youtube.readonly) получает список ваших подписок, чтобы
показать новые видео этих каналов вам и друзьям на сайте. Название вашего канала и токен доступа хранятся на сервере сайта
и никому не передаются. Видео, история и подписки нигде не публикуются.</p>
<p>Отключить можно в любой момент: в настройках сайта кнопка "Отключить" удаляет токен и отзывает доступ в Google.
Доступ также отзывается на странице myaccount.google.com/permissions.</p>
<p>AniMax - private watch-together site for a few friends. With read-only YouTube access it reads your subscriptions to show
new videos of those channels on the site. Tokens are stored on the site server only and are never shared. Disconnect in the
site settings or at myaccount.google.com/permissions.</p></body></html>"""
YT_SCOPE = "https://www.googleapis.com/auth/youtube.readonly"
_yt_auth_lock = threading.RLock()
_yt_token_lock = threading.Lock()
_yt_ver = [0]  # растёт при подключении и отключении: начатая до этого сборка ленты собирается заново


def yt_auth() -> dict:
    with _yt_auth_lock:
        try:
            with open(YT_AUTH_FILE, encoding="utf-8") as f:
                db = json.load(f)
        except FileNotFoundError:
            db = {}
        for key in ("client", "tokens"):
            db.setdefault(key, {})
        return db


def google_send(method: str, url: str, token: str = "", **kw):
    """Запрос к Google теми же выходами по очереди, что и остальные."""
    domain = urllib.parse.urlsplit(url).hostname
    headers = {"Authorization": "Bearer " + token} if token else {}
    last_err = None
    for via in get_route_order_for_domain(domain):
        sp = SOCKS_PROXIES[via]
        proxy = {"https": f"socks5h://{sp[0]}:{sp[1]}"} if sp else None
        try:
            r = _requests.request(method, url, headers=headers, proxies=proxy, timeout=20, **kw)
        except _requests.RequestException as e:
            last_err = e
            continue
        if r.status_code >= 500:
            last_err = ConnectionError(f"Google ответил {r.status_code}")
            continue
        remember_route_for_domain(domain, via)
        return r
    raise ConnectionError("Google сейчас не отвечает") from last_err


def yt_connect(user: str, code: str, redirect_uri: str) -> str:
    """Обмен кода на токен после согласия в Google. Возвращает название канала."""
    client = yt_auth()["client"]
    r = google_send("POST", "https://oauth2.googleapis.com/token", data={
        "grant_type": "authorization_code", "client_id": client.get("id"), "client_secret": client.get("secret"),
        "code": code, "redirect_uri": redirect_uri})
    if r.status_code != 200:
        raise PermissionError("Google не принял вход: проверь Client ID, Secret и Redirect URI в Google Cloud")
    d = r.json()
    if not d.get("refresh_token"):
        raise PermissionError("Google не дал постоянный доступ: удали AniMax в myaccount.google.com/permissions и подключи заново")
    tok = {"access": d["access_token"], "refresh": d["refresh_token"], "expires": time.time() + int(d.get("expires_in") or 3600)}
    r = google_send("GET", "https://www.googleapis.com/youtube/v3/channels?part=snippet&mine=true", tok["access"])
    if r.status_code != 200:
        raise PermissionError(f"YouTube не пустил ({r.status_code}): включи YouTube Data API v3 в проекте Google Cloud")
    item = (r.json().get("items") or [{}])[0]  # у аккаунта без своего канала список пустой, подписки при этом есть
    title = (item.get("snippet") or {}).get("title") or "YouTube"
    with _yt_auth_lock:
        db = yt_auth()
        db["tokens"][user] = {**tok, "channel": title}
        write_private(YT_AUTH_FILE, db)
        _yt_ver[0] += 1
    _media_cache.pop("ytsubs:" + user, None)
    return title


def yt_disconnect(user: str) -> None:
    with _yt_auth_lock:
        db = yt_auth()
        t = db["tokens"].pop(user, None)
        write_private(YT_AUTH_FILE, db)
        _yt_ver[0] += 1
    _media_cache.pop("ytsubs:" + user, None)
    if t and t.get("refresh"):
        # Доступ отзывается и в самом Google, а не только забывается здесь
        def revoke():
            google_send("POST", "https://oauth2.googleapis.com/revoke", data={"token": t["refresh"]})
        threading.Thread(target=lambda: _try(revoke), daemon=True).start()


def yt_token(user: str) -> str:
    def current():
        t = yt_auth()["tokens"].get(user)
        if not t or t.get("broken"):
            raise PermissionError("Подключи YouTube в настройках")
        return t
    t = current()
    if t["expires"] > time.time() + 60:
        return t["access"]
    with _yt_token_lock:
        t = current()
        if t["expires"] > time.time() + 60:
            return t["access"]
        client, was = yt_auth()["client"], t["refresh"]
        r = google_send("POST", "https://oauth2.googleapis.com/token", data={
            "grant_type": "refresh_token", "client_id": client.get("id"), "client_secret": client.get("secret"), "refresh_token": t["refresh"]})
        if r.status_code == 200:
            d = r.json()
            t.update(access=d["access_token"], expires=time.time() + int(d.get("expires_in") or 3600))
        elif r.status_code in (400, 401) and _json_or({}, r).get("error") == "invalid_grant":
            t["broken"] = True  # отозван или истёк сам вход; неверный Client Secret хозяина - не повод выкидывать всех
        else:
            raise ConnectionError(f"Google не обновил вход ({r.status_code}): проверь Client ID и Secret в настройках")
        with _yt_auth_lock:
            db = yt_auth()
            if (db["tokens"].get(user) or {}).get("refresh") != was:
                return current()["access"]  # пока ждали ответ, аккаунт подключили заново
            db["tokens"][user] = t
            write_private(YT_AUTH_FILE, db)
        if t.get("broken"):
            raise PermissionError("Вход в YouTube устарел, подключи его заново в настройках")
        return t["access"]


def _json_or(default, r):
    try:
        return r.json()
    except ValueError:
        return default


def yt_subscriptions(user: str) -> list:
    """Каналы, на которые подписан: [{id, title}]. Держим 6 часов."""
    def get():
        out, page = [], ""
        for _ in range(100):  # до 5000 подписок - предел самого YouTube
            was = (yt_auth()["tokens"].get(user) or {}).get("refresh")
            r = google_send("GET", "https://www.googleapis.com/youtube/v3/subscriptions?" + urllib.parse.urlencode(
                {"part": "snippet", "mine": "true", "maxResults": 50, "order": "relevance", **({"pageToken": page} if page else {})}), yt_token(user))
            if r.status_code == 401:
                with _yt_auth_lock:
                    db = yt_auth()
                    # Пока шёл запрос, могли подключиться заново: новый вход старым отказом не ломаем
                    if user in db["tokens"] and db["tokens"][user].get("refresh") == was:
                        db["tokens"][user]["broken"] = True
                        write_private(YT_AUTH_FILE, db)
                raise PermissionError("YouTube отозвал доступ, подключи его заново в настройках")
            if r.status_code != 200:
                raise ConnectionError(f"YouTube не отдал подписки ({r.status_code})")
            d = r.json()
            out += [{"id": s["snippet"]["resourceId"]["channelId"], "title": s["snippet"].get("title") or ""}
                    for s in d.get("items") or [] if (s.get("snippet") or {}).get("resourceId", {}).get("channelId")]
            page = d.get("nextPageToken")
            if not page:
                break
        return out
    return _cached("ytsubs:" + user, 6 * 3600, get)


def yt_channel_feed(channel: str) -> list:
    """Последние 15 видео канала из открытого RSS, без Shorts (у них ссылка /shorts/)."""
    def get():
        # RSS YouTube часто отвечает 503 через раз (замер 27.12: 3 из 6 запросов) - три попытки: напрямую, через НЛ, снова напрямую.
        # Выход через ПК не берём: выключенный ПК - 10 с ожидания на каждый канал. Канала нет (404) - пусто, без повторов
        for attempt, via in enumerate(("ge", "nl", "ge")):
            try:
                text, _, _ = fetch_text("https://www.youtube.com/feeds/videos.xml?channel_id=" + urllib.parse.quote(channel), headers=BROWSER_UA,
                                        via=via if via in SOCKS_PROXIES else None, timeout=8)
                break
            except ConnectionError as e:
                if "HTTP 404" in str(e):
                    return []
                if attempt == 2:
                    raise
                time.sleep(0.5)
        out = []
        for e in re.findall(r"<entry>(.*?)</entry>", text, re.S):
            vid = re.search(r"<yt:videoId>([\w-]{11})</yt:videoId>", e)
            link = re.search(r'<link rel="alternate" href="([^"]+)"', e)
            if not vid or (link and "/shorts/" in link.group(1)):
                continue
            title = re.search(r"<title>(.*?)</title>", e, re.S)
            author = re.search(r"<author>\s*<name>(.*?)</name>", e, re.S)
            pub = re.search(r"<published>([^<]+)</published>", e)
            out.append({"id": vid.group(1), "title": html.unescape(title.group(1)) if title else "",
                        "channel": html.unescape(author.group(1)) if author else "", "published": _iso_ts(pub.group(1)) if pub else 0})
        return out
    return _cached("ytrss:" + channel, 1800, get)


def _ago(ts: float) -> str:
    d = max(0, time.time() - ts)
    return f"{int(d // 3600)} ч назад" if d < 86400 else f"{int(d // 86400)} дн. назад"


def yt_feed_reset() -> None:
    """Подключили или отключили аккаунт - лента собирается заново, а не отдаётся старая из памяти или с диска.
    Сборку, начатую раньше, `yt_feed` сам повторит: он сверяет `_yt_ver`."""
    _feeds.pop("ytfeed", None)
    try:
        os.unlink(_feed_path("ytfeed"))
    except OSError:
        pass


def _rss_safe(channel: str):
    """RSS канала или None. Не ответил - 2 минуты не спрашиваем снова: лента со 100+ подписками не ждёт каждый раз."""
    if _media_cache.get("ytrss_fail:" + channel, (0, 0))[1] > time.time():
        return None
    try:
        return yt_channel_feed(channel)
    except Exception:
        _media_cache["ytrss_fail:" + channel] = (None, time.time() + 120)
        return None


def yt_feed() -> dict:
    for _ in range(3):
        ver = _yt_ver[0]
        out = _yt_feed_build()
        if ver == _yt_ver[0]:
            return out
    return out


def _yt_feed_build() -> dict:
    """Новое в подписках у всех, кто подключил YouTube: у каждого видео - у кого оно в подписках. За 3 недели, до 120 штук.
    Не ответило больше половины каналов - ошибка: остаётся прежняя лента, а не пустая. На всё - не дольше 40 с."""
    db = yt_auth()
    users = [u for u, t in db["tokens"].items() if not t.get("broken")]
    subs, errors = {}, []
    for u in users:
        try:
            subs[u] = yt_subscriptions(u)
        except Exception as e:
            errors.append(f"{user_nick(u)}: {str(e)[:120]}")
    channels = list({c["id"] for cs in subs.values() for c in cs})
    pool = ThreadPoolExecutor(max_workers=8)
    jobs = {pool.submit(_rss_safe, c): c for c in channels}
    done, _ = futures_wait(jobs, timeout=40)
    pool.shutdown(wait=False, cancel_futures=True)
    feeds = {jobs[f]: f.result() for f in done if f.result() is not None}
    if channels and len(feeds) * 2 < len(channels):
        raise ConnectionError(f"YouTube ответил только по {len(feeds)} каналам из {len(channels)}")
    items, since = {}, time.time() - 21 * 86400
    for u, cs in subs.items():
        for c in cs:
            for v in feeds.get(c["id"]) or []:
                if v["published"] < since:
                    continue
                it = items.setdefault(v["id"], {**yt_card({"id": v["id"], "title": v["title"], "channel": v["channel"]}),
                                                "sub": f"{v['channel']} · {_ago(v['published'])}", "published": v["published"], "who": []})
                if user_nick(u) not in it["who"]:
                    it["who"].append(user_nick(u))
    out = sorted(items.values(), key=lambda x: -x["published"])[:120]
    return {"items": out, "people": [user_nick(u) for u in users], "errors": errors}


# --- Очереди: что смотрим, что дальше, кто за ---
# queue.json: {"lists": {id: {"id", "name", "people": [ники], "by", "at", "items": {id аниме: карточка + "by" (кто предложил), "at",
# "votes": {ник: 1 или -1}, "state": из QUEUE_STATES, "ep": сколько серий досмотрено вместе}}}}}

QUEUE_FILE = os.path.join(os.path.dirname(DATA_FILE), "queue.json")
QUEUE_STATES = ("next", "watching", "done", "dropped")
_queue_lock = threading.Lock()


def queue_people() -> list:
    return [u["nick"] for u in load_users().values()] or [user_nick(OWNER)]


def queue_load() -> dict:
    try:
        with open(QUEUE_FILE, encoding="utf-8") as f:
            q = json.load(f)
    except FileNotFoundError:
        q = {}
    if "lists" not in q:
        # Раньше очередь была одна на всех
        items = {aid: {**c, "state": "next", "ep": 0} for aid, c in q.items()}
        q = {"lists": {"all": {"id": "all", "name": "Вместе", "people": queue_people(), "by": user_nick(OWNER), "at": 0, "items": items}}}
    if _queue_merge_dupes(q):
        queue_save(q)
    return q


def _queue_absorb(lst: dict, it: dict) -> None:
    """Карточка из другой очереди - сюда: прогресс дальний, добавлена - когда раньше, голоса - тех, кто здесь."""
    there = lst["items"].setdefault(it["id"], {**it, "votes": {}})
    there["votes"] = {**{n: v for n, v in it["votes"].items() if n in lst["people"]}, **there["votes"]}
    there["at"] = min(there["at"], it["at"])
    rank = {"next": 0, "dropped": 1, "watching": 2, "done": 3}
    if (it["ep"], rank[it["state"]]) > (there["ep"], rank[there["state"]]):
        there.update(state=it["state"], ep=it["ep"])


def queue_personal(x: dict) -> bool:
    """Личная очередь - из одного человека. На неё не действует "одно аниме - одна очередь": своё не забирает из общих."""
    return len(x["people"]) == 1


def _queue_merge_dupes(q: dict) -> bool:
    """Одно аниме - одна общая очередь. Лежит в нескольких - остаётся там, где больше людей, и забирает прогресс остальных."""
    where = {}
    for x in [x for x in q["lists"].values() if not queue_personal(x)]:
        for aid in x["items"]:
            where.setdefault(aid, []).append(x)
    dupes = {aid: ls for aid, ls in where.items() if len(ls) > 1}
    for aid, ls in dupes.items():
        keep = max(ls, key=lambda x: (len(x["people"]), x["items"][aid]["ep"], -x["items"][aid]["at"]))
        for x in ls:
            if x is not keep:
                _queue_absorb(keep, x["items"].pop(aid))
    return bool(dupes)


def queue_save(q: dict) -> None:
    tmp = QUEUE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(q, f, ensure_ascii=False)
    os.replace(tmp, QUEUE_FILE)


def queue_public(user: str) -> dict:
    """Все очереди: свои первыми. Менять любую может каждый, у кого есть логин."""
    nick = user_nick(user)
    with _queue_lock:
        # Чужие личные очереди не показываются: это его список, не общий
        lists = sorted([x for x in queue_load()["lists"].values() if not queue_personal(x) or nick in x["people"]],
                       key=lambda x: (nick not in x["people"], x["at"]))
    for x in lists:
        x["items"] = sorted(x["items"].values(), key=lambda i: -i["at"])
    with_genres(*[x["items"] for x in lists])
    return {"lists": lists, "me": nick, "people": queue_people()}


def queue_edit(user: str, body: dict) -> dict:
    nick = user_nick(user)
    action, aid = body.get("action"), str(body.get("id") or "")
    added, ids, fresh, moved = [], [], [], []
    lid = str(body.get("list") or "")
    if action == "add":
        # Текст со ссылками Shikimori, Кинопоиска, IMDb, YouTube: из чата можно вставить сразу все. В ссылке Shikimori перед номером бывает буква
        ids = list(dict.fromkeys(link_ids(str(body.get("text") or "")) + ([aid] if media_kind(aid) else [])))[:50]
        if not ids:
            raise ValueError("Нет ссылок: вставь ссылку с Shikimori, Кинопоиска, IMDb или YouTube")
        anime = [i for i in ids if i.isdecimal()]
        other = [i for i in ids if not i.isdecimal()][:10]
        cards = {c["id"]: c for c in shiki_cards(anime)} if anime else {}
        # Фильм или ролик - карточка со своей страницы (у YouTube это 5 с, поэтому одновременно)
        with ThreadPoolExecutor(max_workers=4) as pool:
            for i, c in zip(other, pool.map(lambda x: _try(media_card, x), other)):
                if c:
                    cards[i] = c
        added = list({cards[i]["id"]: cards[i] for i in ids if i in cards}.values())
        if not added:
            raise ValueError("Не нашёл ничего по этим ссылкам")
    with _queue_lock:
        q = queue_load()
        if action in ("new", "edit"):
            name = re.sub(r"\s+", " ", str(body.get("name") or "")).strip()[:40]
            if not name:
                raise ValueError("Как назвать очередь?")
            wanted = body.get("people") if isinstance(body.get("people"), list) else []
            people = [n for n in queue_people() if n in wanted]
            if not people:
                raise ValueError("Отметь, кто в очереди")
        if action == "new":
            if len(q["lists"]) >= 30:
                raise ValueError("Очередей уже 30, удали лишние")
            lid = secrets.token_hex(4)
            q["lists"][lid] = {"id": lid, "name": name, "people": people, "by": nick, "at": time.time(), "items": {}}
        lst = q["lists"].get(lid)
        if not lst:
            raise ValueError("Этой очереди уже нет")
        it = lst["items"].get(aid)
        if action == "edit":
            gone = set(lst["people"]) - set(people)
            lst.update(name=name, people=people)
            for i in lst["items"].values():
                i["votes"] = {n: v for n, v in i["votes"].items() if n not in gone}
        elif action == "delete":
            del q["lists"][lid]
        elif action == "add":
            fresh = [c for c in added if c["id"] not in lst["items"]]
            for i, c in enumerate(fresh):
                other = None if queue_personal(lst) else next(
                    (x for x in q["lists"].values() if x is not lst and c["id"] in x["items"] and not queue_personal(x)), None)
                if other:  # одно аниме - одна очередь: из другой переезжает вместе с прогрессом
                    _queue_absorb(lst, other["items"].pop(c["id"]))
                    moved.append(other["name"])
                    continue
                lst["items"][c["id"]] = {**c, "by": nick, "at": time.time() - i / 1000, "votes": {nick: 1}, "state": "next", "ep": 0}
        elif action == "remove":
            lst["items"].pop(aid, None)
        elif action == "move" and it:
            to = q["lists"].get(str(body.get("to") or ""))
            if not to:
                raise ValueError("Этой очереди уже нет")
            if to is not lst:
                _queue_absorb(to, lst["items"].pop(aid))
        elif action == "vote" and it:
            if body.get("vote") in (1, -1):
                it["votes"][nick] = body["vote"]
            else:
                it["votes"].pop(nick, None)
        elif action == "state" and it:
            # step - "на серию вперёд или назад" от того, что на сервере: страница могла отстать
            state, step, total = body.get("state", it["state"]), body.get("step", 0), it.get("episodes") or 0
            if state not in QUEUE_STATES or type(step) is not int or abs(step) > 5000:
                raise ValueError("Такого статуса нет")
            it.update(state=state, ep=min(max(0, it["ep"] + step), total or 5000))
        queue_save(q)
    return {**queue_public(user), "list": lid, "added": len(fresh) - len(moved), "moved": moved, "already": len(added) - len(fresh),
            "missed": len(ids) - len(added)}


def queue_to_shiki(user: str, it: dict, step: int) -> None:
    """Отметил в очереди - то же и на Shikimori, но только у того, кто нажал: чужие списки чужим нажатием не меняются.
    Кто смотрел в комнате, тому серия отмечается сама."""
    if not str(it["id"]).isdecimal():
        return  # фильмы и ролики на Shikimori не отмечаются
    if it["state"] == "done" or it["state"] == "watching" and step >= 0:
        shiki_push(user, it["id"], str(it.get("episodes") or it["ep"]) if it["state"] == "done" else str(it["ep"]))
        return
    if it["state"] not in ("watching", "dropped") or user not in shiki_auth()["tokens"]:
        return
    if (load_data(user).get("settings") or {}).get("shiki_sync") is False:
        return

    def fix():
        try:
            with _rate_lock:
                _push_drop(user, it["id"])
                cur = shiki_rate(user, it["id"]) or {}
                if it["state"] == "dropped" and cur.get("status") not in ("completed", "rewatching", "dropped"):
                    shiki_rate_set(user, it["id"], {"status": "dropped", "episodes": max(it["ep"], cur.get("episodes") or 0)})
                elif it["state"] == "watching" and cur.get("status") == "watching" and cur.get("episodes") == it["ep"] - step:
                    shiki_rate_set(user, it["id"], {"episodes": it["ep"]})  # "+ серия" нажали лишний раз и вернули
        except Exception as e:
            print("Очередь не ушла на Shikimori:", repr(e), flush=True)
    threading.Thread(target=fix, daemon=True).start()


def queue_progress(user: str, body: dict) -> None:
    """Общая очередь сама встаёт на досмотренную серию, когда в комнате смотрят хотя бы двое её людей; гость без логина и ушедший
    на другую страницу не считаются. Личная очередь двигается от любого своего просмотра, и в одиночку."""
    room, aid, ep, me = room_get(str(body.get("room") or "")), str(body.get("id") or ""), str(body.get("ep") or ""), user_nick(user)
    here = {me}
    if room:
        now = time.time()
        with room["cond"]:
            members = {user_nick(m["user"]) for m in room["members"].values()
                       if m.get("user") and not m.get("gone") and not m.get("away") and now - m["seen"] < 60}
            if str(room["state"].get("anime_id")) == aid and me in members:
                here = members
    with _queue_lock:
        if not any(aid in x["items"] and me in x["people"] and (queue_personal(x) or len(here & set(x["people"])) >= 2)
                   for x in queue_load()["lists"].values()):
            return
    fresh = {}
    if body.get("mark_watched") and aid.isdecimal():
        try:
            a = shiki_card(shiki_anime(aid))  # онгоинг мог закончиться с тех пор, как его добавили
            fresh = {k: a[k] for k in ("status", "episodes", "episodes_aired")}
        except Exception:
            pass
    with _queue_lock:
        q = queue_load()
        # Своя личная или общая, где смотрят хотя бы двое её людей: третий в комнате (гость, друг из другой очереди) не мешает
        lists = [x for x in q["lists"].values() if aid in x["items"] and me in x["people"] and (queue_personal(x) or len(here & set(x["people"])) >= 2)]
        changed = False
        for x in lists:
            it = x["items"][aid]
            was = (it["state"], it["ep"])
            if it["state"] in ("next", "dropped"):
                it["state"] = "watching"
            if it["state"] == "watching" and body.get("mark_watched") and ep.isdecimal():
                it.update(fresh, ep=max(it["ep"], int(ep)))
                if it.get("episodes") and it["ep"] >= it["episodes"] and it.get("status") == "released":
                    it["state"] = "done"
            changed = changed or was != (it["state"], it["ep"])
        if changed:
            queue_save(q)


def _iso_ts(s) -> float:
    try:
        return datetime.fromisoformat(str(s)).timestamp()
    except ValueError:
        return 0


def queue_shiki_sync() -> None:
    """Отметки на Shikimori - в очередь. Смотрят вместе, а отмечает обычно кто-то один: очередь встаёт на самую дальнюю
    серию, отмеченную её людьми после того, как аниме попало в очередь. Ещё не начатое становится "смотрим", только если
    начали хотя бы двое. Назад не двигает, досмотренное и брошенное не трогает."""
    with _queue_lock:
        people = {n for x in queue_load()["lists"].values() for n in x["people"]}
    rates = {}
    for n in people:
        try:
            rates[n] = {str((r.get("anime") or {}).get("id")): r for r in shiki_rates(shiki_user(n)["id"], 120)}
        except Exception as e:
            print("Очередь: нет списка Shikimori", n, repr(e), flush=True)
    with _queue_lock:
        q = queue_load()
        changed = False
        for x in q["lists"].values():
            for aid, it in x["items"].items():
                if it["state"] not in ("next", "watching") or not aid.isdecimal():
                    continue
                total = it.get("episodes") or 0
                seen = []
                for n in x["people"]:
                    r = rates.get(n, {}).get(aid)
                    if r and _iso_ts(r.get("updated_at")) > it["at"]:
                        ep = total if r.get("status") == "completed" and total else r.get("episodes") or 0
                        if ep:
                            seen.append(ep)
                if not seen or it["state"] == "next" and len(seen) < min(2, len(x["people"])):
                    continue
                ep = min(max(seen), total or 5000)
                if ep <= it["ep"]:
                    continue
                it.update(state="watching", ep=ep)
                if total and ep >= total and it.get("status") == "released":
                    it["state"] = "done"
                changed = True
        if changed:
            queue_save(q)


def _queue_sync_loop() -> None:
    while True:
        try:
            queue_shiki_sync()
        except Exception as e:
            print("Очередь из Shikimori:", repr(e), flush=True)
        time.sleep(180)


# --- Совместный просмотр: комнаты, гостевой вход по ссылке, события через Server-Sent Events ---
# Комната держит общее состояние (аниме, серия, источник, озвучка, пауза, позиция). Участник шлёт события
# POST /api/room/<id>/event, остальные получают их потоком GET /api/room/<id>/stream. Гость входит по ссылке
# ?room=<id> без пароля, но его сессия годится только для просмотра: сохранять историю, избранное и
# настройки владельца он не может. Комната живёт 6 часов без событий.

ROOM_TTL = 6 * 3600
LEAVE_GRACE = 25  # столько секунд после обрыва связи участник ещё считается в комнате
_rooms = {}
_rooms_lock = threading.Lock()
_rooms_saved_at = 0.0
_rooms_save_lock = threading.Lock()
ROOMS_FILE = os.path.join(os.path.dirname(DATA_FILE), "rooms.json")


def _clean_name(name) -> str:
    """Имя участника видят все: только текст, без разметки, до 24 символов."""
    name = re.sub(r"[<>\"'`&\\/=]", "", str(name or "")).strip()
    return name[:24] or "Гость"


def rooms_save() -> None:
    """Комнаты переживают перезапуск сервера: сохраняется общее состояние, без участников и подписок."""
    global _rooms_saved_at
    with _rooms_save_lock:
        with _rooms_lock:
            data = {k: {"state": dict(r["state"]), "host": r["host"], "host_key": r.get("host_key", ""),
                        "updated": r["updated"]} for k, r in _rooms.items()}
        tmp = ROOMS_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, ROOMS_FILE)
        _rooms_saved_at = time.time()


def rooms_load() -> None:
    try:
        with open(ROOMS_FILE, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return
    now = time.time()
    for rid, r in data.items():
        if now - r.get("updated", 0) > ROOM_TTL:
            continue
        st = dict(r.get("state") or {})
        # Короткий перезапуск (выкладка) - комната продолжает играть, у зрителей ничего не дёргается.
        # Долгий простой - пауза на последней известной позиции, без прибавления времени простоя
        down = now - (st.get("at") or now)
        if st.get("playing") and down < 30:
            st["position"] = st.get("position", 0) + down * st.get("rate", 1)
        else:
            st["playing"] = False  # после перезапуска все стоят, пока кто-то не нажмёт плей
        st["at"] = now
        _rooms[rid] = {"id": rid, "state": st, "members": {}, "host": r.get("host"), "host_key": r.get("host_key", ""), "subs": [],
                       "updated": r.get("updated", now), "cond": threading.Condition()}


def _member_waited(v: dict, now: float) -> bool:
    """Участник, загрузку которого ждёт комната: грузится меньше 30 с, на месте и не отошёл."""
    return (bool(v.get("buffering")) and not v.get("away") and not v.get("gone") and now - v["seen"] < 60
            and now - (v.get("bsince") or now) < 30)


def _room_leader(room: dict, now: float):
    """Ведущий: хозяин, если он на месте, готов и шлёт пульс; иначе первый такой участник по порядку входа."""
    def ok(v):
        return (v.get("conns", 0) > 0 and now - v.get("last_post", v["seen"]) < 6 and not v.get("away")
                and not v.get("failed") and not _member_waited(v, now))
    ms = room["members"]
    host = room.get("host")
    if host in ms and ok(ms[host]):
        return host
    return next((k for k, v in ms.items() if ok(v)), None)


def _room_public(room: dict) -> dict:
    now = time.time()
    st = dict(room["state"])
    # Пока кто-то грузит, общее время стоит: все ждут его
    waiting = any(_member_waited(v, now) for v in room["members"].values())
    if st.get("playing") and st.get("at") and not waiting:
        st["position"] = st.get("position", 0) + (now - st["at"]) * st.get("rate", 1)
    st["at"] = now
    members = [{"id": k, "name": v["name"], "buffering": _member_waited(v, now), "failed": bool(v.get("failed")),
                "away": bool(v.get("away")), "offline": bool(v.get("gone")),
                "quiet": round(now - v.get("last_post", v["seen"]), 1)}
               for k, v in room["members"].items() if now - v["seen"] < 60]
    return {"id": room["id"], "state": st, "members": members, "host": room["host"], "leader": _room_leader(room, now)}


def room_cleanup() -> None:
    now = time.time()
    with _rooms_lock:
        for rid in [k for k, r in _rooms.items() if now - r["updated"] > ROOM_TTL]:
            for q in _rooms[rid]["subs"]:
                q.append(None)
            del _rooms[rid]


def room_create(state: dict, member: str, name: str, rid: str = "", host_key: str = "") -> dict:
    room_cleanup()
    # Владелец может пересоздать пропавшую комнату с прежним id - ссылка у друзей остаётся рабочей
    if not re.fullmatch(r"[\w-]{6,16}", rid or "") or room_get(rid):
        rid = secrets.token_urlsafe(6)
    name = _clean_name(name)
    room = {"id": rid, "state": {**state, "at": time.time()},
            "members": {member: {"name": name, "seen": time.time(), "last_post": time.time()}},
            "host": member, "host_key": host_key[:40], "subs": [], "updated": time.time(), "cond": threading.Condition()}
    with _rooms_lock:
        _rooms[rid] = room
    rooms_save()
    return _room_public(room)


def room_get(rid: str):
    with _rooms_lock:
        return _rooms.get(rid)


def rooms_active() -> list:
    """Комнаты, где сейчас кто-то есть: их видят все с логином и входят одной кнопкой, без ссылки."""
    now = time.time()
    with _rooms_lock:
        rooms = list(_rooms.values())
    out = []
    for r in rooms:
        with r["cond"]:
            names = [v["name"] for v in r["members"].values() if not v.get("gone") and now - v["seen"] < 60]
            st = dict(r["state"])
        if names:
            out.append({"id": r["id"], "anime_id": str(st.get("anime_id") or ""), "title": st.get("title") or "", "poster": st.get("poster") or "",
                        "ep": str(st.get("ep") or ""), "playing": bool(st.get("playing")), "names": names, "updated": r["updated"]})
    return sorted(out, key=lambda x: -x["updated"])


def room_event(rid: str, member: str, name: str, event: dict) -> dict:
    room = room_get(rid)
    if not room:
        raise LookupError("комнаты нет или она закрыта")
    name = _clean_name(name)
    now = time.time()
    kind = event.get("type")
    with room["cond"]:
        prev = room["members"].get(member) or {}
        st = room["state"]
        # Зафиксировать текущую общую позицию до изменения состава ждущих
        st["position"] = _room_public(room)["state"].get("position", 0)
        st["at"] = now
        buffering = bool(event.get("buffering")) if kind == "buffer" else prev.get("buffering", False)
        # Ушедший не возвращается в список "призраком" через собственное событие leave
        if kind == "leave":
            # bye - нажал "Выйти": уходит сразу, даже если его поток ещё не закрылся
            if event.get("bye") or (room["members"].get(member) or {}).get("conns", 0) <= 0:
                room["members"].pop(member, None)
        elif member not in room["members"]:
            pass
        else:
            # Время начала загрузки: застрявшего дольше 30 с комната больше не ждёт
            bsince = (prev.get("bsince") or now) if buffering else None
            failed = bool(event["failed"]) if kind == "buffer" and "failed" in event else prev.get("failed", False)
            away = bool(event["away"]) if kind == "buffer" and "away" in event else prev.get("away", False)
            room["members"][member] = {**prev, "name": name, "seen": now, "last_post": now,
                                       "buffering": buffering and not failed, "bsince": bsince, "failed": failed, "away": away}
        is_member = member in room["members"] and kind not in ("leave", "join")
        sent = event.get("sent")
        # Время отправки в часах сервера: позицию можно пересчитать на любую задержку доставки до 10 с
        fresh = isinstance(sent, (int, float)) and -0.5 <= now - sent < 10
        # Тик принимается только от ведущего, свежий и про текущую серию; и не сразу после чужого действия -
        # иначе отправленный раньше тик вернул бы всех на старое место
        stale_tick = kind == "tick" and (not fresh or sent < room.get("last_act", 0) + 0.3
                                         or member != _room_leader(room, now) or str(event.get("ep")) != str(st.get("ep")))
        # Действия одного участника применяются по порядку отправки: опоздавший запрос не перебивает более новый
        reordered = False
        if kind in ("play", "pause", "seek", "rate") and fresh and is_member:
            m = room["members"][member]
            mark = "rate_sent" if kind == "rate" else "act_sent"  # опоздавшая пауза не старее скорости, это разное
            reordered = sent < m.get(mark, 0)
            if not reordered:
                m[mark] = sent
        if kind in ("play", "pause", "seek", "episode", "source", "rate"):
            room["last_act"] = now
        # Опоздавшее событие от прошлой серии (play/pause/seek/tick/source с другим ep) не возвращает комнату назад
        other_ep = "ep" in event and str(event.get("ep")) != str(st.get("ep")) and kind not in ("episode",)
        fields = {"episode": ("anime_id", "title", "poster", "ep", "src", "voice", "position"),
                  "source": ("src", "voice", "position"), "rate": ("rate",), "skip": ("skip",),
                  "play": ("position",), "pause": ("position",), "seek": ("position",), "tick": ("position",)}.get(kind, ())
        if (kind in ("play", "pause", "seek", "episode", "source", "rate", "tick", "skip") and is_member
                and not stale_tick and not other_ep and not reordered):
            for key in fields:
                if key in event:
                    st[key] = event[key]
            # Позиция измерена отправителем в момент sent (время сервера) - время в пути до сервера не теряется
            if "position" in event and fresh and kind != "pause" and (st.get("playing") or kind == "play"):
                st["position"] = float(event["position"]) + max(0.0, now - sent) * st.get("rate", 1)
            if kind == "play":
                st["playing"] = True
                st["wait"] = ""
            elif kind == "pause":
                st["playing"] = False
                st["wait"] = str(event.get("text") or "")[:200]
            elif kind in ("episode", "source"):
                st["playing"] = bool(event.get("playing", st.get("playing")))
            st["at"] = now
        room["updated"] = now
        pub = _room_public(room)
        out = {"type": kind, "from": member, "name": name, "state": pub["state"], "members": pub["members"],
               "host": pub["host"], "leader": pub["leader"], "text": str(event.get("text") or "")[:500]}
        if event.get("back"):
            out["back"] = True
        for q in room["subs"]:
            q.append(out)
        room["cond"].notify_all()
    # Ожидание загрузки (buffer) тоже пишется: иначе после перезапуска сервера оно засчитается как просмотр
    if kind not in ("join", "leave", "tick", "hb") or now - _rooms_saved_at > 10:
        rooms_save()
    return out


def room_draw(rid: str, member: str, sid: int, points: list, color, clear: bool) -> None:
    """Линия маркера: только пересылка остальным, состояние комнаты и файл комнат не трогает."""
    room = room_get(rid)
    if not room:
        raise LookupError("комнаты нет или она закрыта")
    with room["cond"]:
        if member not in room["members"]:
            return
        for q in room["subs"]:
            q.append({"type": "draw", "from": member, "sid": sid, "p": points, "c": color, "clear": clear})
        room["cond"].notify_all()


def _room_leave_later(room: dict, rid: str, member: str, name: str, gone: float) -> None:
    """Соединение закрылось: обрыв связи и F5 - не выход. Вышел, если не вернулся за LEAVE_GRACE секунд."""
    def check():
        with room["cond"]:
            m = room["members"].get(member)
            if not m or m.get("gone") != gone:
                return
        try:
            room_event(rid, member, name, {"type": "leave"})
        except LookupError:
            pass
    timer = threading.Timer(LEAVE_GRACE, check)
    timer.daemon = True
    timer.start()


def room_stream(handler, rid: str, member: str, name: str, key: str = "") -> None:
    """Держит соединение и отдаёт события комнаты как text/event-stream, пинг после 3 с тишины."""
    room = room_get(rid)
    if not room:
        handler._send_json({"error": "комнаты нет или она закрыта"}, 404)
        return
    name = _clean_name(name)
    q = []
    with room["cond"]:
        room["subs"].append(q)
        if key and key == room.get("host_key") and not handler._is_guest():
            room["host"] = member
        prev = room["members"].get(member) or {}
        back = "gen" in prev  # уже был в комнате: переподключение, а не вход
        gen = prev.get("gen") or object()
        sess = handler._session()
        room["members"][member] = {**prev, "name": name, "user": sess if isinstance(sess, str) else "",
                                   "seen": time.time(), "buffering": prev.get("buffering", False),
                                   "conns": prev.get("conns", 0) + 1, "gen": gen, "gone": None}

    def send(obj):
        handler.wfile.write(("data: " + json.dumps(obj, ensure_ascii=False) + "\n\n").encode("utf-8"))
        handler.wfile.flush()

    # Всё, что пишет в соединение, внутри try: обрыв на заголовках иначе оставлял участника в комнате навсегда
    try:
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream; charset=utf-8")
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("X-Accel-Buffering", "no")
        handler.end_headers()
        handler.close_connection = True
        pub = _room_public(room)
        send({"type": "hello", "state": pub["state"], "members": pub["members"], "host": pub["host"], "leader": pub["leader"]})
        room_event(rid, member, name, {"type": "join", "back": back})
        sent_at = time.time()
        while True:
            with room["cond"]:
                if not q:
                    room["cond"].wait(3)
                items, q[:] = list(q), []
                if member in room["members"]:
                    room["members"][member]["seen"] = time.time()
            for item in items:
                if item is None:
                    return
                if item.get("from") != member or item.get("type") in ("join", "leave"):
                    send(item)
                    sent_at = time.time()
            # Пинг событием, а не комментарием: по нему клиент понимает, что поток жив. Считается от последней отправки,
            # а не от пустой очереди: её будит и собственный пульс участника, который ему не отправляется
            if time.time() - sent_at >= 3:
                send({"type": "ping"})
                sent_at = time.time()
    except (BrokenPipeError, ConnectionResetError, OSError):
        pass
    finally:
        with room["cond"]:
            # Подписки - списки, сравнивать только по идентичности: list.remove убирал первую равную,
            # то есть чужую пустую очередь, и другой участник переставал получать события
            room["subs"][:] = [x for x in room["subs"] if x is not q]
            m = room["members"].get(member)
            gone = None
            # gen другой - вышел по кнопке и вошёл снова, этот поток к новому входу не относится
            if m and m.get("gen") is gen:
                m["conns"] = max(0, m.get("conns", 1) - 1)
                if m["conns"] <= 0:
                    gone = m["gone"] = time.time()
        if gone:
            _room_leave_later(room, rid, member, name, gone)


rooms_load()


def make_guest_token(rid: str) -> str:
    payload = f"guest:{rid}:{int(time.time()) + ROOM_TTL}"
    sig = hmac.new(SECRET_KEY, payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


# --- HTTP Server ---

class AnimeHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        return

    def _pack(self, body: bytes) -> tuple:
        if len(body) < 1400 or "gzip" not in (self.headers.get("Accept-Encoding") or ""):
            return body, False
        return gzip.compress(body, 5), True

    def _send_json(self, obj, status=200, extra_headers=None):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        body, packed = self._pack(body)
        self.send_response(status)
        if packed:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self):
        try:
            body = json.loads(self._raw_body.decode("utf-8")) if self._raw_body else {}
        except ValueError:
            return {}
        return body if isinstance(body, dict) else {}

    def _session(self):
        """OWNER - хозяин, ник в нижнем регистре - друг со своим логином, ("guest", room_id) - гость комнаты,
        None - не вошёл."""
        c_hdr = self.headers.get("Cookie")
        m = None
        if c_hdr:
            c = SimpleCookie()
            try:
                c.load(c_hdr)
                m = c.get("anime_session")
            except Exception:
                m = None
        if m and verify_session_token(m.value):
            payload = m.value.rsplit(".", 1)[0]
            if payload.startswith("guest:"):
                _, rid, exp = payload.split(":", 2)
                if int(exp) > time.time() and room_get(rid):
                    return ("guest", rid)
            elif payload.startswith("user:"):
                _, user, mark = payload.split(":", 2)
                user = urllib.parse.unquote(user)
                if user_entry(user).get("hash", "")[:12] == mark:
                    return user
            elif not load_users():
                # Вход по общему паролю. С логинами он не действует: им пользовались и друзья
                return OWNER
        return OWNER if not ANIME_PASSWORD and not load_users() else None

    def _is_authed(self) -> bool:
        return self._session() is not None

    def _is_guest(self) -> bool:
        return isinstance(self._session(), tuple)

    def _user(self) -> str:
        """Чьи данные отдавать и менять; гостю личное не отдаётся раньше."""
        sess = self._session()
        if sess is None:
            raise PermissionError("Вход устарел")  # пароль сменили посреди запроса
        return sess if isinstance(sess, str) else OWNER

    def _shiki_redirect_uri(self) -> str:
        proto = self.headers.get("X-Forwarded-Proto") or "http"
        return f"{proto}://{self.headers.get('Host')}{PREFIX}/api/shikimori/callback"

    def _redirect(self, url: str) -> None:
        self.send_response(302)
        self.send_header("Location", url)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _shiki_oauth(self, rel: str, qs: dict) -> None:
        """Подключение Shikimori: отправить туда за согласием и принять обратно с кодом."""
        user = self._user()

        def sign(at):
            return hmac.new(SECRET_KEY, f"shiki:{user}:{at}".encode("utf-8"), hashlib.sha256).hexdigest()
        if rel == "/api/shikimori/connect":
            at = int(time.time())
            self._redirect(SHIKI_BASE + "/oauth/authorize?" + urllib.parse.urlencode({
                "client_id": shiki_auth()["client"].get("id") or "", "redirect_uri": self._shiki_redirect_uri(),
                "response_type": "code", "scope": "user_rates", "state": f"{at}.{sign(at)}"}))
            return
        at, _, sig = (qs.get("state") or [""])[0].partition(".")
        try:
            # Согласие начато этим же человеком и недавно: чужую ссылку с кодом подсунуть нельзя
            if not at.isdecimal() or time.time() - int(at) > 900 or not hmac.compare_digest(sig, sign(at)):
                raise PermissionError("Вход устарел, нажми \"Подключить\" ещё раз")
            if not (qs.get("code") or [""])[0]:
                raise PermissionError("Доступ к Shikimori не дан")
            shiki_connect(user, qs["code"][0], self._shiki_redirect_uri())
            note = "ok"
        except Exception as e:
            note = str(e)[:200]
        self._redirect(f"{PREFIX}/?shiki=" + urllib.parse.quote(note))

    def _yt_oauth(self, rel: str, qs: dict) -> None:
        """Подключение YouTube: как у Shikimori - в Google за согласием и обратно с кодом."""
        user = self._user()
        redirect = self._shiki_redirect_uri().replace("/api/shikimori/", "/api/youtube/")

        def sign(at):
            return hmac.new(SECRET_KEY, f"yt:{user}:{at}".encode("utf-8"), hashlib.sha256).hexdigest()
        if rel == "/api/youtube/connect":
            at = int(time.time())
            # offline и consent - чтобы Google каждый раз давал refresh_token, без него вход живёт час
            self._redirect("https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode({
                "client_id": yt_auth()["client"].get("id") or "", "redirect_uri": redirect, "response_type": "code", "scope": YT_SCOPE,
                "access_type": "offline", "prompt": "consent", "include_granted_scopes": "true", "state": f"{at}.{sign(at)}"}))
            return
        at, _, sig = (qs.get("state") or [""])[0].partition(".")
        try:
            if not at.isdecimal() or time.time() - int(at) > 900 or not hmac.compare_digest(sig, sign(at)):
                raise PermissionError("Вход устарел, нажми \"Подключить\" ещё раз")
            if not (qs.get("code") or [""])[0]:
                raise PermissionError("Доступ к YouTube не дан")
            yt_connect(user, qs["code"][0], redirect)
            yt_feed_reset()
            note = "ok"
        except Exception as e:
            note = str(e)[:200]
        self._redirect(f"{PREFIX}/?yt=" + urllib.parse.quote(note) + "#kino")

    def _strip_prefix(self, path: str) -> str:
        if path == PREFIX:
            return "/"
        if path.startswith(PREFIX + "/"):
            return path[len(PREFIX):]
        return path

    def do_GET(self):
        parsed = urllib.parse.urlsplit(self.path)
        rel = self._strip_prefix(parsed.path)
        qs = urllib.parse.parse_qs(parsed.query)

        if PREFIX and parsed.path == PREFIX:
            # Без косой черты в конце относительные ссылки страницы (плеер, иконка) ведут мимо
            self.send_response(302)
            self.send_header("Location", PREFIX + "/" + ("?" + parsed.query if parsed.query else ""))
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if rel == "/privacy":
            # Страница политики для экрана согласия Google: без неё приложение нельзя опубликовать
            body = PRIVACY_HTML.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if rel in ("/", "/index.html"):
            if not os.path.exists(INDEX_FILE):
                self._send_json({"error": "index.html not found"}, 404)
                return
            with open(INDEX_FILE, "rb") as f:
                body = f.read()
            client = {"base": PREFIX, "defaultNick": DEFAULT_NICK,
                      "exits": [{"id": u["id"], "label": u.get("label") or u["id"]} for u in UPSTREAMS]}
            body = body.replace(b"<!--ANIMAX_CONFIG-->", (
                "<script>window.ANIMAX = " + json.dumps(client, ensure_ascii=False) + ";</script>").encode("utf-8"))
            body, packed = self._pack(body)
            self.send_response(200)
            if packed:
                self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if rel in ("/hls.min.js", "/dash.all.min.js"):
            with open(os.path.join(os.path.dirname(INDEX_FILE), rel[1:]), "rb") as f:
                body, packed = self._pack(f.read())
            self.send_response(200)
            if packed:
                self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Type", "text/javascript; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "max-age=604800")
            self.end_headers()
            self.wfile.write(body)
            return

        if rel in ("/icon.png", "/icon-512.png"):
            with open(os.path.join(STATIC_DIR, rel.lstrip("/")), "rb") as f:
                body = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "max-age=604800")
            self.end_headers()
            self.wfile.write(body)
            return

        if rel.startswith("/api/proxyd/"):
            # /api/proxyd/<p>/<s>/<хвост>?<запрос>: подписан префикс, хвост и запрос дописывает плеер DASH
            parts = rel[len("/api/proxyd/"):].split("/", 2)
            info = verify_proxy_params(parts[0], parts[1]) if len(parts) == 3 else None
            tail = urllib.parse.unquote(parts[2]) if len(parts) == 3 else ""
            # Только подпись префикса и только вглубь его папки: без "..", обратных слэшей и абсолютного пути
            if info and (info.get("d") != 1 or not str(info.get("u", "")).endswith("/") or tail.startswith("/") or "\\" in tail
                         or ".." in tail.split("/")):
                info = None
            if not info:
                self._send_json({"error": "invalid signature"}, 403)
                return
            q = urllib.parse.urlsplit(self.path).query
            self._handle_proxy(info["u"] + parts[2] + ("?" + q if q else ""), info.get("h") or {}, info.get("v") or "nl")
            return

        if rel == "/api/proxy":
            p = (qs.get("p") or [""])[0]
            s = (qs.get("s") or [""])[0]
            info = verify_proxy_params(p, s)
            if not info:
                self._send_json({"error": "invalid signature"}, 403)
                return
            self._handle_proxy(info["u"], info.get("h") or {}, info.get("v") or ROUTE_ORDER[0])
            return

        if rel.startswith("/api/room/") and rel.endswith("/join"):
            # Вход по ссылке на комнату: гость получает сессию только на просмотр, владелец остаётся владельцем
            rid = rel.split("/")[3]
            room = room_get(rid)
            if not room:
                self._send_json({"error": "комнаты нет или она закрыта"}, 404)
                return
            headers = {}
            if not isinstance(self._session(), str):
                headers["Set-Cookie"] = (f"anime_session={make_guest_token(rid)}; Path={PREFIX or '/'}; "
                                         f"Max-Age={ROOM_TTL}; HttpOnly; SameSite=Lax; Secure")
            self._send_json(_room_public(room), 200, headers)
            return

        if rel == "/api/me":
            sess = self._session()
            if not sess:
                self._send_json({"authed": False, "accounts": bool(load_users())}, 401)
                return
            if isinstance(sess, tuple):
                self._send_json({"authed": True, "guest": sess[1], "settings": {"shikimori_nick": ""}})
                return
            db = shiki_auth()
            t = db["tokens"].get(sess) or {}
            shiki = {"ready": bool(db["client"].get("id")), "nick": "" if t.get("broken") else t.get("nick") or ""}
            if sess == OWNER:
                shiki["redirect_uri"] = self._shiki_redirect_uri()
            ydb = yt_auth()
            yt = ydb["tokens"].get(sess) or {}
            yt = {"ready": bool(ydb["client"].get("id")), "channel": "" if yt.get("broken") else yt.get("channel") or ""}
            if sess == OWNER:
                yt["redirect_uri"] = self._shiki_redirect_uri().replace("/api/shikimori/", "/api/youtube/")
            self._send_json({"authed": True, "settings": load_data(sess).get("settings", {}), "owner": sess == OWNER,
                             "login": user_nick(sess), "shiki": shiki, "yt": yt})
            return

        if rel.startswith("/api/"):
            if not self._is_authed():
                self._send_json({"error": "unauthorized"}, 401)
                return
            try:
                self._handle_api_get(rel, qs)
            except Exception as e:
                self._send_json({"error": str(e)}, 502)
            return

        self._send_json({"error": "not found"}, 404)

    def do_POST(self):
        # Тело дочитывается всегда, даже если ответом будет отказ: соединение от Caddy общее, и остаток тела
        # пришёлся бы на начало следующего, возможно чужого, запроса
        length = int(self.headers.get("Content-Length") or 0)
        self._raw_body = self.rfile.read(length) if 0 < length <= 2_000_000 else b""
        if length > 2_000_000:
            self.close_connection = True
        parsed = urllib.parse.urlsplit(self.path)
        rel = self._strip_prefix(parsed.path)

        if rel == "/api/login":
            body = self._read_json_body()
            user = user_login(str(body.get("login") or ""), str(body.get("password") or ""))
            if user is None:
                time.sleep(1)  # перебор паролей
                self._send_json({"error": "Неверный логин или пароль" if load_users() else "Неверный пароль"}, 403)
                return
            tok = make_session_token(user)
            cookie = f"anime_session={tok}; Path={PREFIX or '/'}; Max-Age=31536000; HttpOnly; SameSite=Lax; Secure"
            self._send_json({"ok": True}, 200, {"Set-Cookie": cookie})
            return

        if rel == "/api/logout":
            cookie = f"anime_session=; Path={PREFIX or '/'}; Max-Age=0; HttpOnly; SameSite=Lax; Secure"
            self._send_json({"ok": True}, 200, {"Set-Cookie": cookie})
            return

        if rel.startswith("/api/"):
            if not self._is_authed():
                self._send_json({"error": "unauthorized"}, 401)
                return
            try:
                self._handle_api_post(rel)
            except Exception as e:
                self._send_json({"error": str(e)}, 400)
            return

        self._send_json({"error": "not found"}, 404)

    def _handle_api_get(self, rel: str, qs: dict):
        if rel.startswith("/api/room/"):
            parts = rel.split("/")
            rid = parts[3]
            if len(parts) > 4 and parts[4] == "stream":
                member = (qs.get("member") or [""])[0][:40] or secrets.token_hex(4)
                name = (qs.get("name") or ["Гость"])[0][:40]
                room_stream(self, rid, member, name, (qs.get("key") or [""])[0][:40])
                return
            room = room_get(rid)
            self._send_json(_room_public(room) if room else {"error": "комнаты нет"}, 200 if room else 404)
            return

        if self._is_guest():
            # Гостю не видно личное владельца: история, избранное, списки друзей, очередь
            if rel == "/api/data":
                self._send_json({**default_data(), "settings": {"shikimori_nick": ""}})
                return
            if rel.startswith("/api/shikimori/c") or rel.startswith("/api/youtube/") or rel in ("/api/queue", "/api/rooms"):
                self._send_json({"error": "Войди под своим логином"}, 403)
                return
            if rel == "/api/social":
                self._send_json({"users": [], "items": [], "settings": {}, "error": "Войди под своим логином в настройках"})
                return
            if rel == "/api/home":
                feed = home_feed()
                self._send_json({**feed, "continue": [], "watching": [], "awaited": []})
                return
        if rel in ("/api/shikimori/connect", "/api/shikimori/callback"):
            self._shiki_oauth(rel, qs)
            return
        if rel in ("/api/youtube/connect", "/api/youtube/callback"):
            self._yt_oauth(rel, qs)
            return
        if rel == "/api/youtube/feed":
            try:
                self._send_json(cached_feed("ytfeed", 900, yt_feed, bool(qs.get("fresh")))["data"])
            except Exception as e:
                self._send_json({"error": str(e)[:200]}, 502)
            return

        if rel == "/api/queue":
            self._send_json(queue_public(self._user()))
            return

        if rel == "/api/rooms":
            self._send_json({"items": rooms_active()})
            return

        if rel == "/api/search":
            q = (qs.get("q") or [""])[0].strip()
            if not q:
                self._send_json({"items": []})
                return
            try:
                kind = (qs.get("kind") or ["anime"])[0]
                self._send_json({"items": media_link(q) or (kino_search(q) if kind == "kino" else yt_search(q) if kind == "yt" else shiki_search(q))})
            except Exception as e:
                self._send_json({"error": str(e)[:200]}, 502)
            return

        if rel == "/api/kino":
            section = (qs.get("section") or ["popular"])[0]
            section = section if section in ("popular", "new", "serials") else "popular"
            page = (qs.get("page") or ["1"])[0]
            page = min(10, max(1, int(page))) if page.isdecimal() else 1
            q = (qs.get("q") or [""])[0].strip()[:200]
            try:
                items = kino_search(q) if q else cached_feed(f"kino:{section}", 6 * 3600, lambda: kino_list(section, 1) + kino_list(section, 2))["data"][(page - 1) * 30:page * 30]
            except Exception as e:
                self._send_json({"error": str(e)[:200]}, 502)
                return
            self._send_json({"items": items})
            return

        if rel == "/api/yt":
            q = (qs.get("q") or [""])[0].strip()[:200]
            try:
                self._send_json({"items": yt_search(q) if q else []})
            except Exception as e:
                self._send_json({"error": str(e)[:200]}, 502)
            return

        if rel.startswith("/api/anime/") and rel.endswith("/franchise"):
            fid = rel.split("/")[3]
            self._send_json(shiki_franchise(fid, self._user()) if fid.isdecimal() else kino_franchise(fid) if media_kind(fid) == "kino" else {"items": []})
            return

        if rel.startswith("/api/anime/"):
            shiki_id = rel.split("/api/anime/", 1)[1].strip("/")
            try:
                self._send_json(media_detail(shiki_id))
            except (LookupError, ValueError) as e:
                self._send_json({"error": str(e)[:200]}, 404)
            return

        if rel == "/api/shikimori/list":
            nick = (qs.get("nick") or [""])[0].strip()
            if not nick:
                self._send_json({"error": "nick required"}, 400)
                return
            self._send_json(shiki_user_list(nick, bool(qs.get("fresh"))))
            return

        if rel == "/api/sources/kodik":
            shiki_id = (qs.get("shikimori_id") or [""])[0].strip()
            title = (qs.get("title") or [""])[0].strip()
            self._send_json({"items": kodik_search(shiki_id, title)})
            return

        if rel == "/api/home":
            self._send_json(home_feed(bool(qs.get("fresh")), self._user()))
            return

        if rel == "/api/social":
            self._send_json(social_feed(bool(qs.get("fresh")), self._user()))
            return

        if rel == "/api/genres":
            self._send_json({"items": cached_feed("genres", 7 * 86400, genre_list)["data"]})
            return

        if rel == "/api/catalog":
            # Значения уходят в текст запроса к Shikimori - только из известных наборов
            genres = ",".join(x for x in (qs.get("genre") or [""])[0].split(",") if x.isdecimal())[:80]
            status = (qs.get("status") or [""])[0]
            kind = (qs.get("kind") or [""])[0]
            order = (qs.get("order") or ["popularity"])[0]
            status = status if status in ("ongoing", "released", "anons") else ""
            kind = kind if kind in ("tv", "movie", "ova", "ona", "special") else ""
            order = order if order in ("popularity", "ranked", "aired_on", "name") else "popularity"
            page = (qs.get("page") or ["1"])[0]
            page = min(50, max(1, int(page))) if page.isdecimal() else 1
            key = f"catalog:{genres}:{status}:{kind}:{order}:{page}"
            self._send_json(cached_feed(key, 6 * 3600, lambda: catalog(genres, status, kind, order, page))["data"])
            return

        if rel == "/api/watch/extra":
            aid = (qs.get("shikimori_id") or [""])[0]
            self._send_json(watch_extra(aid) if aid.isdecimal() else {"voices": [], "openings": [1]})
            return

        if rel == "/api/watch/sources":
            xid = (qs.get("shikimori_id") or [""])[0].strip()
            srcs = sources_for(xid)
            order = source_order(self._user()) if srcs is SOURCES else list(srcs)
            self._send_json({"order": order, "titles": {k: srcs[k][0] for k in order}})
            return

        if rel == "/api/watch/source":
            src = (qs.get("src") or [""])[0].strip()
            shiki_id = (qs.get("shikimori_id") or [""])[0].strip()
            if src not in sources_for(shiki_id):
                self._send_json({"error": "unknown source"}, 404)
                return
            self._send_json(watch_source(src, shiki_id))
            return

        if rel == "/api/watch/stream":
            src = (qs.get("src") or [""])[0].strip()
            shiki_id = (qs.get("shikimori_id") or [""])[0].strip()
            ep = (qs.get("ep") or ["1"])[0].strip()
            voice = (qs.get("voice") or [""])[0].strip()
            if src not in sources_for(shiki_id):
                self._send_json({"error": "unknown source"}, 404)
                return
            self._send_json(watch_stream(src, shiki_id, ep, voice, (qs.get("auto") or [""])[0] == "1"))
            return

        if rel == "/api/sources/kodik/translations":
            shiki_id = (qs.get("shikimori_id") or [""])[0].strip()
            self._send_json({"items": kodik_translations(shiki_id)})
            return

        if rel == "/api/sources/kodik/stream":
            shiki_id = (qs.get("shikimori_id") or [""])[0].strip()
            ep = (qs.get("ep") or ["1"])[0].strip()
            tr = (qs.get("translation_id") or ["0"])[0].strip()
            self._send_json(kodik_stream(shiki_id, ep, tr))
            return

        if rel == "/api/skip":
            mal_id = (qs.get("mal_id") or [""])[0].strip()
            ep = (qs.get("ep") or ["1"])[0].strip()
            dur = (qs.get("duration") or ["0"])[0].strip()
            self._send_json({"skips": aniskip(mal_id, ep, dur)})
            return

        if rel == "/api/sources/anilibria/search":
            q = (qs.get("q") or [""])[0].strip()
            self._send_json({"items": anilibria_search(q)})
            return

        if rel == "/api/sources/anilibria/release":
            rid = (qs.get("id") or [""])[0].strip()
            self._send_json(anilibria_release(rid))
            return

        if rel == "/api/sources/miruro/search":
            q = (qs.get("q") or [""])[0].strip()
            self._send_json({"items": miruro_search(q)})
            return

        if rel == "/api/sources/miruro/episodes":
            sid = (qs.get("show_id") or [""])[0].strip()
            self._send_json({"episodes": miruro_episodes(sid)})
            return

        if rel == "/api/sources/miruro/media":
            sid = (qs.get("show_id") or [""])[0].strip()
            ep = (qs.get("ep") or ["1"])[0].strip()
            mode = (qs.get("mode") or ["sub"])[0].strip()
            self._send_json({"streams": miruro_media(sid, ep, mode)})
            return

        if rel == "/api/data":
            self._send_json(load_data(self._user()))
            return

        self._send_json({"error": "unknown endpoint"}, 404)

    def _handle_api_post(self, rel: str):
        body = self._read_json_body()
        if rel == "/api/room" and not self._is_guest():
            # Комнату после сбоя мог уже поднять другой участник - входим в неё, а не заводим вторую
            room = room_get(str(body.get("id") or ""))
            if room:
                self._send_json(_room_public(room))
                return
            room = room_create(body.get("state") or {}, str(body.get("member") or "owner")[:40],
                               str(body.get("name") or "Хозяин")[:40], str(body.get("id") or ""), str(body.get("key") or ""))
            self._send_json(room)
            return
        if rel.startswith("/api/room/") and rel.endswith("/event"):
            rid = rel.split("/")[3]
            if body.get("type") == "draw":
                sid, pts, color = body.get("sid"), body.get("p"), body.get("c")
                if ((color is not None and (type(color) is not int or not 0 <= color < 16)) or type(sid) is not int or not 0 < sid < 2 ** 53 or not isinstance(pts, list) or len(pts) > 400
                        or len(pts) % 2 or any(type(x) is not int or not -10000 <= x <= 20000 for x in pts)):
                    self._send_json({"error": "плохое событие"}, 400)
                    return
                try:
                    room_draw(rid, str(body.get("member") or "")[:40], sid, pts, color, body.get("clear") is True)
                except LookupError as e:
                    self._send_json({"error": str(e)}, 404)
                    return
                self._send_json({"ok": True})
                return
            # Мусор не портит комнату: известный тип, участник, конечные числа в разумных пределах
            import math
            kinds = {"play", "pause", "seek", "episode", "source", "rate", "tick", "hb", "buffer", "join", "leave", "skip"}
            pos, rate = body.get("position", 0), body.get("rate", 1)
            if (body.get("type") not in kinds or (body["type"] == "skip" and type(body.get("skip")) is not bool) or not str(body.get("member") or "").strip()
                    or not isinstance(pos, (int, float)) or not math.isfinite(pos) or not 0 <= pos <= 6 * 3600
                    or not isinstance(rate, (int, float)) or not math.isfinite(rate) or not 0.25 <= rate <= 4):
                self._send_json({"error": "плохое событие"}, 400)
                return
            try:
                out = room_event(rid, str(body.get("member") or "")[:40], str(body.get("name") or "Гость")[:40], body)
            except LookupError as e:
                self._send_json({"error": str(e)}, 404)
                return
            self._send_json({"ok": True, "state": out["state"], "members": out["members"], "host": out["host"],
                             "leader": out["leader"]})
            return
        if self._is_guest() and rel != "/api/watch/report":
            self._send_json({"error": "Гость не может это менять"}, 403)
            return
        if rel == "/api/watch/report":
            src = str(body.get("src") or "")
            if src in SOURCES:
                watch_report(src, bool(body.get("ok")))
            self._send_json({"ok": True, "order": source_order(self._user())})
            return

        user = self._user()
        if isinstance(body.get("id"), str) and body["id"].startswith("tt"):
            body["id"] = kino_canon(body["id"])  # плеер открыт под tt, а номер Кинопоиска уже нашёлся
        if rel == "/api/data/progress":
            try:
                queue_progress(user, body)
            except Exception as e:
                print("Очередь не сдвинулась:", repr(e), flush=True)  # историю из-за этого не терять
        if rel == "/api/queue":
            out = queue_edit(user, body)
            if body.get("action") == "state":
                lst = next(x for x in out["lists"] if x["id"] == out["list"])
                for it in lst["items"]:
                    # Поправил очередь, в которой сам не смотришь, - свой Shikimori ни при чём
                    if it["id"] == str(body.get("id")) and user_nick(user) in lst["people"]:
                        queue_to_shiki(user, it, body.get("step", 0))
            self._send_json(out)
            return
        if rel == "/api/shikimori/client" and user == OWNER:
            with _shiki_auth_lock:
                db = shiki_auth()
                db["client"] = {"id": str(body.get("id") or "").strip(), "secret": str(body.get("secret") or "").strip()}
                write_private(SHIKI_AUTH_FILE, db)
            self._send_json({"ok": True})
            return
        if rel == "/api/youtube/client" and user == OWNER:
            with _yt_auth_lock:
                db = yt_auth()
                db["client"] = {"id": str(body.get("id") or "").strip(), "secret": str(body.get("secret") or "").strip()}
                write_private(YT_AUTH_FILE, db)
            self._send_json({"ok": True})
            return
        if rel == "/api/youtube/disconnect":
            yt_disconnect(user)
            yt_feed_reset()
            self._send_json({"ok": True})
            return
        if rel == "/api/shikimori/disconnect":
            with _shiki_auth_lock:
                db = shiki_auth()
                db["tokens"].pop(user, None)
                db["pending"].pop(user, None)
                write_private(SHIKI_AUTH_FILE, db)
            self._send_json({"ok": True})
            return
        if rel == "/api/shikimori/rate":
            aid, status, eps, score = str(body.get("id") or ""), body.get("status"), body.get("episodes"), body.get("score")
            fields = {k: v for k, v in (("status", status), ("episodes", eps), ("score", score)) if v is not None}
            if (not aid.isdecimal() or (status is not None and status not in RATE_STATUSES)
                    or (eps is not None and (type(eps) is not int or not 0 <= eps <= 5000))
                    or (score is not None and (type(score) is not int or not 0 <= score <= 10)) or not (fields or body.get("remove"))):
                self._send_json({"error": "Такое в список Shikimori не записать"}, 400)
                return
            with _rate_lock:
                rate = shiki_rate_set(user, aid, None if body.get("remove") else fields)
                if set(fields) != {"score"}:
                    _push_drop(user, aid)
            self._send_json({"rate": rate})
            return

        with _edit_lock:
            self._post_data(rel, body, user)
        if rel == "/api/data/watched" and not body.get("watched", True):
            _push_drop(user, str(body.get("id") or ""), str(body.get("ep") or ""))
        if rel == "/api/data/progress" and body.get("mark_watched") or rel == "/api/data/watched" and body.get("watched", True):
            shiki_push(user, str(body.get("id") or ""), str(body.get("ep") or ""))

    def _post_data(self, rel: str, body: dict, user: str):
        d = load_data(user)

        if rel == "/api/data/progress":
            aid = str(body.get("id") or "")
            if not aid:
                self._send_json({"error": "id required"}, 400)
                return
            d["history"][aid] = {
                "id": aid,
                "title": body.get("title") or "",
                "poster": body.get("poster") or "",
                "ep": body.get("ep") or 1,
                "time": float(body.get("time") or 0),
                "duration": float(body.get("duration") or 0),
                "source": body.get("source") or "",
                "episodes": body.get("episodes") if isinstance(body.get("episodes"), int) else 0,
                "aired": body.get("aired") if isinstance(body.get("aired"), int) else 0,
                "updated": int(time.time()),
            }
            if body.get("mark_watched"):
                wl = set(d["watched"].get(aid) or [])
                wl.add(str(body.get("ep")))
                d["watched"][aid] = sorted(wl, key=lambda x: float(x) if x.replace(".", "", 1).isdigit() else 0)
            save_data(d, user)
            self._send_json({"ok": True})
            return

        if rel == "/api/data/history/remove":
            d["history"].pop(str(body.get("id") or ""), None)
            save_data(d, user)
            self._send_json({"ok": True})
            return

        if rel == "/api/data/watched":
            aid = str(body.get("id") or "")
            ep = str(body.get("ep") or "")
            watched = bool(body.get("watched", True))
            wl = set(d["watched"].get(aid) or [])
            if watched:
                wl.add(ep)
            else:
                wl.discard(ep)
            d["watched"][aid] = sorted(wl, key=lambda x: float(x) if x.replace(".", "", 1).isdigit() else 0)
            save_data(d, user)
            self._send_json({"ok": True, "watched": d["watched"][aid]})
            return

        if rel == "/api/data/favorite":
            item = body.get("item") or {}
            aid = str(item.get("id") or body.get("id") or "")
            favs = [f for f in d["favorites"] if str(f.get("id")) != aid]
            if body.get("add", True):
                favs.insert(0, item)
            d["favorites"] = favs
            save_data(d, user)
            self._send_json({"ok": True, "favorites": favs})
            return

        if rel == "/api/data/playlist":
            action = body.get("action") or "add"
            name = str(body.get("name") or "").strip()
            if not name:
                self._send_json({"error": "name required"}, 400)
                return
            if action == "delete":
                d["playlists"].pop(name, None)
            elif action == "create":
                d["playlists"].setdefault(name, [])
            elif action == "add":
                item = body.get("item") or {}
                aid = str(item.get("id") or "")
                pl = [x for x in d["playlists"].get(name, []) if str(x.get("id")) != aid]
                pl.insert(0, item)
                d["playlists"][name] = pl
            elif action == "remove":
                aid = str(body.get("id") or "")
                d["playlists"][name] = [x for x in d["playlists"].get(name, []) if str(x.get("id")) != aid]
            save_data(d, user)
            self._send_json({"ok": True, "playlists": d["playlists"]})
            return

        if rel == "/api/data/settings":
            st = social_settings(d)
            if "shikimori_nick" in body:
                nick = str(body.get("shikimori_nick") or "").strip() or user_nick(user)
                linked = (shiki_auth()["tokens"].get(user) or {}).get("nick")
                if linked and nick.lower() != linked.lower():
                    # Иначе на экране был бы один список, а менялся другой
                    self._send_json({"error": f"Подключён Shikimori {linked}. Другой ник - после отключения"}, 400)
                    return
                try:
                    st["shikimori_nick"] = shiki_user(nick)["nickname"]
                except Exception:
                    self._send_json({"error": f"На Shikimori нет пользователя {nick}"}, 400)
                    return
            if "friends_manual" in body:
                manual = []
                for nick in body.get("friends_manual") or []:
                    nick = str(nick).strip()
                    if not nick:
                        continue
                    try:
                        manual.append(shiki_user(nick)["nickname"])
                    except Exception:
                        self._send_json({"error": f"На Shikimori нет пользователя {nick}"}, 400)
                        return
                st["friends_manual"] = list(dict.fromkeys(manual))
            if "friends_hidden" in body:
                st["friends_hidden"] = [str(x).strip() for x in body.get("friends_hidden") or [] if str(x).strip()]
            if "use_shiki_friends" in body:
                st["use_shiki_friends"] = bool(body.get("use_shiki_friends"))
            if "shiki_sync" in body:
                st["shiki_sync"] = bool(body.get("shiki_sync"))
            if "source_lang" in body:
                st["source_lang"] = "en" if body.get("source_lang") == "en" else "ru"
            save_data(d, user)
            self._send_json({"ok": True, "settings": d["settings"]})
            return

        self._send_json({"error": "unknown endpoint"}, 404)

    def _handle_proxy(self, url: str, extra_headers: dict, via: str):
        req_headers = dict(extra_headers)
        rng = self.headers.get("Range")
        if rng:
            req_headers["Range"] = rng

        conn, sent = None, False
        try:
            conn, resp, final_url = open_http_stream(url, headers=req_headers, via=via, timeout=20)
            ct = resp.getheader("Content-Type") or "application/octet-stream"
            is_m3u8 = (
                "mpegurl" in ct.lower()
                or urllib.parse.urlsplit(final_url).path.lower().endswith(".m3u8")
            )
            is_mpd = "dash+xml" in ct.lower() or urllib.parse.urlsplit(final_url).path.lower().endswith(".mpd")
            if is_mpd and 200 <= resp.status < 300:
                raw = resp.read()
                if (resp.getheader("Content-Encoding") or "").lower() == "gzip":
                    raw = gzip.decompress(raw)
                rewritten = rewrite_mpd(raw.decode("utf-8", errors="replace"), final_url, extra_headers, via).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/dash+xml; charset=utf-8")
                self.send_header("Content-Length", str(len(rewritten)))
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                sent = True
                self.wfile.write(rewritten)
                return
            if is_m3u8 and 200 <= resp.status < 300:
                raw = resp.read()
                ce = (resp.getheader("Content-Encoding") or "").lower()
                if ce == "gzip":
                    raw = gzip.decompress(raw)
                text = raw.decode("utf-8", errors="replace")
                rewritten = rewrite_m3u8(text, final_url, extra_headers, via).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/vnd.apple.mpegurl; charset=utf-8")
                self.send_header("Content-Length", str(len(rewritten)))
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                sent = True
                self.wfile.write(rewritten)
                return

            self.send_response(resp.status)
            self.send_header("Content-Type", ct)
            self.send_header("Access-Control-Allow-Origin", "*")
            cl = resp.getheader("Content-Length")
            for h in ("Content-Length", "Content-Range", "Accept-Ranges"):
                val = resp.getheader(h)
                if val:
                    self.send_header(h, val)
            if not cl:
                self.send_header("Connection", "close")
            self.end_headers()
            sent = True

            done = 0
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                    done += len(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    self.close_connection = True
                    break
            if cl and cl.isdecimal() and done < int(cl):
                self.close_connection = True  # источник оборвал тихо: тело короче обещанного, иначе плеер ждал бы остаток вечно
        except Exception as e:
            if sent:
                # Заголовки уже ушли: ошибку в тело видео не дописываем, а рвём соединение - плеер перезапросит кусок
                self.close_connection = True
            else:
                try:
                    self._send_json({"error": f"proxy error: {e}"}, 502)
                except Exception:
                    pass
        finally:
            if conn:
                try:
                    conn.close()
                except Exception:
                    pass


def main():
    if sys.argv[1:2] == ["user"]:
        # animax.py user <ник на Shikimori> [пароль] [--owner]: завести логин или сменить пароль. Без пароля - случайный
        args = [a for a in sys.argv[2:] if a != "--owner"]
        password = args[1] if len(args) > 1 else secrets.token_urlsafe(9)
        user_save(args[0], password, "--owner" in sys.argv)
        print(f"{args[0]} {password}")
        return
    threading.Thread(target=_push_loop, daemon=True).start()
    threading.Thread(target=_queue_sync_loop, daemon=True).start()
    threading.Thread(target=lambda: _try(kino_rename, kino_ids()), daemon=True).start()
    server = ThreadingHTTPServer((HOST, PORT), AnimeHandler)
    server.daemon_threads = True
    print(f"AniMax: http://{HOST}:{PORT}{PREFIX}/", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
