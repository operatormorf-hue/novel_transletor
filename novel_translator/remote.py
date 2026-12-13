"""User-initiated fetch of one public HTTPS HTML document, with no credentials."""
from __future__ import annotations

from http.client import HTTPSConnection, HTTPException
import ipaddress
import re
import socket
import ssl
from time import monotonic
from urllib.parse import parse_qsl, quote, unquote, urljoin, urlsplit
from urllib.robotparser import RobotFileParser

from .ingest import parse_web_html

AGENT = "NovelTranslator"
MAX_HTML = 6 * 1024 * 1024
MAX_ROBOTS = 512 * 1024
REDIRECTS = {301, 302, 303, 307, 308}
DOMAIN_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
SENSITIVE_QUERY = re.compile(r"^(?:access[_-]?token|token|auth|authorization|api[_-]?key|key|pass(?:word)?|sig(?:nature)?|session(?:id)?|code|x-amz-.*)$", re.I)
GATE_PATH = re.compile(r"/(?:auth|login|log-in|signin|sign-in|paywall|age(?:[-_]?(?:gate|check|verification)))(?:/|[.?#]|$)", re.I)


def _url(value):
    value = value.strip()
    if not value or len(value) > 4096 or any(ord(ch) < 33 or ord(ch) == 127 for ch in value) or "\\" in value:
        raise ValueError("Укажіть одне коректне HTTPS-посилання.")
    try:
        u = urlsplit(value)
        host = (u.hostname or "").rstrip(".").encode("idna").decode("ascii").lower()
        if (u.scheme != "https" or u.port not in (None, 443) or u.username is not None
                or u.password is not None or "." not in host or len(host) > 253
                or not all(DOMAIN_LABEL.fullmatch(part) for part in host.split("."))
                or not any(ch.isalpha() for ch in host.split(".")[-1])
                or host.endswith((".local", ".localhost", ".internal", ".test", ".onion"))):
            raise ValueError
        keys = parse_qsl(u.query, keep_blank_values=True, max_num_fields=50)
    except (ValueError, UnicodeError):
        raise ValueError("Дозволено лише публічні HTTPS-адреси без логіна та нестандартного порту.") from None
    if host == "syosetu.com" or host.endswith(".syosetu.com"):
        raise ValueError("Narō та Nocturne забороняють механічне отримання текстів. Імпортуйте дозволений локальний HTML.")
    if any(SENSITIVE_QUERY.fullmatch(key) for key, _ in keys) or GATE_PATH.search(unquote(u.path)):
        raise ValueError("Сторінки входу, приватні посилання та джерела з віковим обмеженням не імпортуються напряму.")
    decoded_path = unquote(unquote(u.path or "/"))
    if any(part in (".", "..") for part in decoded_path.split("/")) or chr(92) in decoded_path:
        raise ValueError("Використайте кінцеву адресу сторінки без переходів у шляху.")
    path = quote(u.path or "/", safe="/%:@!$&'()*+,;=-._~")
    query = quote(u.query, safe="/%:@!$&'()*+,;=?-._~")
    target = path + ("?" + query if query else "")
    return host, target, f"https://{host}{target}"


def _public_ip(value):
    ip = ipaddress.ip_address(value)
    if ip.version == 6:
        # Permit global-unicast native addresses, not mapped or transition networks.
        if (ip not in ipaddress.ip_network("2000::/3")
                or ip in ipaddress.ip_network("2002::/16")
                or ip in ipaddress.ip_network("2001::/32")):
            return False
    return ip.is_global and not (ip.is_multicast or ip.is_reserved or ip.is_unspecified
                                 or ip.is_loopback or ip.is_link_local)


def _endpoints(host):
    try:
        rows = socket.getaddrinfo(host, 443, socket.AF_UNSPEC, socket.SOCK_STREAM)
    except OSError:
        raise ValueError("Не вдалося знайти публічну адресу сайту.") from None
    if not rows or any(not _public_ip(address[0]) for _, _, _, _, address in rows):
        raise ValueError("Локальні або приватні мережеві адреси не підтримуються.")
    return list(dict.fromkeys((family, kind, proto, addr) for family, kind, proto, _, addr in rows))


class _PinnedHTTPS(HTTPSConnection):
    def __init__(self, host, deadline):
        super().__init__(host, 443, timeout=8, context=ssl.create_default_context())
        self.deadline = deadline
        self.transport = None

    def connect(self):
        for family, kind, proto, address in _endpoints(self.host)[:3]:
            sock = socket.socket(family, kind, proto)
            try:
                sock.settimeout(_time_left(self.deadline))
                sock.connect(address)  # connect to the checked numeric address, no second DNS resolution
                sock.settimeout(_time_left(self.deadline))
                self.sock = self.transport = self._context.wrap_socket(sock, server_hostname=self.host)
                return
            except ssl.SSLCertVerificationError:
                sock.close()
                raise
            except OSError:
                sock.close()
            except BaseException:
                sock.close()
                raise
        raise OSError("Failed to open a public TLS connection")


def _time_left(deadline):
    seconds = deadline - monotonic()
    if seconds <= 0:
        raise ValueError("Сайт не відповів вчасно.")
    return min(8, seconds)


def _get(host, target, limit, deadline):
    conn = _PinnedHTTPS(host, deadline)
    try:
        conn.request("GET", target, headers={"User-Agent": AGENT + "/0.3",
                     "Accept": "text/html, application/xhtml+xml, text/plain;q=0.8",
                     "Accept-Encoding": "identity", "Connection": "close"})
        with conn.getresponse() as resp:
            status = resp.status
            headers = {k.lower(): v for k, v in resp.getheaders()}
            if status != 200:
                return status, headers, b""
            if headers.get("content-encoding", "identity").lower().strip() != "identity":
                raise ValueError("Сайт повернув стиснену відповідь, яку імпорт не розпаковує.")
            length = headers.get("content-length")
            if length is not None and (not length.isascii() or not length.isdecimal() or len(length) > 8 or int(length) > limit):
                raise ValueError("Сторінка перевищує допустимий розмір або має некоректний заголовок.")
            data = bytearray()
            while len(data) <= limit and not resp.isclosed():
                conn.transport.settimeout(_time_left(deadline))
                block = resp.read1(min(65536, limit + 1 - len(data)))
                if not block:
                    break
                data.extend(block)
            if len(data) > limit or length is not None and len(data) != int(length):
                raise ValueError("Сторінка завелика або її отримано не повністю.")
            return status, headers, bytes(data)
    except (OSError, HTTPException) as exc:
        if isinstance(exc, ssl.SSLCertVerificationError):
            raise ValueError("Не вдалося перевірити сертифікат HTTPS.") from None
        raise ValueError("Не вдалося безпечно отримати сторінку. Можна імпортувати дозволений локальний HTML.") from None
    finally:
        conn.close()


def _robots_match(target, pattern):
    """REP * and final $ without unbounded regular-expression backtracking."""
    anchored = pattern.endswith("$")
    pieces = (pattern[:-1] if anchored else pattern).split("*")
    if not target.startswith(pieces[0]):
        return False
    pos = len(pieces[0])
    if anchored and len(pieces) == 1:
        return target == pieces[0]
    for piece in pieces[1:-1] if anchored else pieces[1:]:
        found = target.find(piece, pos)
        if found < 0:
            return False
        pos = found + len(piece)
    return not anchored or target.endswith(pieces[-1]) and len(target) - len(pieces[-1]) >= pos


def _check_robots(host, target, deadline):
    status, headers, content = _get(host, "/robots.txt", MAX_ROBOTS, deadline)
    if status in {404, 410}:
        return
    if status != 200 or headers.get("content-type", "").lower().split(";")[0].strip() != "text/plain":
        raise ValueError("Не вдалося перевірити правила сайту robots.txt; завантаження зупинено.")
    try:
        lines = content.decode("utf-8-sig").splitlines()
    except UnicodeError:
        raise ValueError("Правила robots.txt не вдалося прочитати.") from None
    robots = RobotFileParser()
    robots.parse(lines)
    # RobotFileParser versions differ in pattern handling. Conservatively also
    # honor wildcard/end-anchored Disallow prefixes, without ignoring its basic result.
    group_agents, records = [], False
    for line in lines:
        key, sep, rule = line.partition("#")[0].partition(":")
        if not sep:
            continue
        key, rule = key.strip().lower(), rule.strip()
        if key == "user-agent":
            if records:
                group_agents, records = [], False
            group_agents.append(rule.lower())
        else:
            records = True
            if (key == "disallow" and ("*" in rule or "$" in rule)
                    and ("*" in group_agents or AGENT.lower() in group_agents)):
                if _robots_match(target, rule) or _robots_match(unquote(target), unquote(rule)):
                    raise ValueError("Сайт забороняє завантаження цього шляху в robots.txt.")
    if not robots.can_fetch(AGENT, target):
        raise ValueError("Сайт забороняє завантаження цього шляху в robots.txt.")
    if robots.crawl_delay(AGENT) or robots.request_rate(AGENT):
        raise ValueError("Сайт задає окремі ліміти для клієнтів. Використайте дозволений локальний HTML.")


def read_url(value):
    """Request one chapter selected by the user and return normal import records."""
    deadline = monotonic() + 22
    host, target, url = _url(value)
    seen = set()
    for _ in range(3):
        if url in seen:
            break
        seen.add(url)
        _check_robots(host, target, deadline)
        status, headers, raw = _get(host, target, MAX_HTML, deadline)
        if status in REDIRECTS and headers.get("location"):
            new_host, target, url = _url(urljoin(url, headers["location"]))
            if new_host != host:
                raise ValueError("Сайт переадресував на інший домен. Перевірте кінцеве публічне посилання вручну.")
            continue
        if status in {401, 403, 429, 451}:
            raise ValueError("Сайт обмежує доступ або частоту запитів. Імпорт не обходить ці обмеження.")
        if status != 200:
            raise ValueError(f"Сайт повернув HTTP {status}. Перевірте посилання на розділ.")
        if re.search(r"\b(noai|noarchive)\b", headers.get("x-robots-tag", ""), re.I):
            raise ValueError("Сторінка забороняє збереження або використання для ШІ.")
        content_type = headers.get("content-type", "")
        if content_type.split(";")[0].strip().lower() not in {"text/html", "application/xhtml+xml"}:
            raise ValueError("Посилання не повертає HTML-сторінку.")
        charset = re.search(r'(?:^|;)\s*charset\s*=\s*["\']?([a-zA-Z0-9_-]+)', content_type, re.I)
        return [parse_web_html(url, raw, charset[1] if charset else "")]
    raise ValueError("Забагато переадресацій або посилання утворює цикл.")
