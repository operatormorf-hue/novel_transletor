"""Network boundaries use controlled responses. No copyrighted or external text is fetched."""
from hashlib import sha256
import socket
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from pathlib import Path

from novel_translator import remote
from novel_translator.engine import Store

HTML = """<html><head><link rel="canonical" href="https://different.example/story"></head>
<body><article data-chapter-number="4"><h1>Лист</h1>
<p>春が来た。</p><p><ruby>風<rt>かぜ</rt></ruby>が吹く。</p></article></body></html>""".encode()
URL = "https://fiction.example/books/4"
MISS = (404, {}, b"")


def page(data=HTML, mime="text/html"):
    return (200, {"content-type": mime}, data)


class RemoteTests(unittest.TestCase):
    def test_https_fetch_parse_preview_store_and_duplicate(self):
        with patch.object(remote, "_get", side_effect=[MISS, page()]) as get:
            records = remote.read_url(URL + "#start")
        self.assertEqual([a.args[1] for a in get.call_args_list], ["/robots.txt", "/books/4"])
        record = records[0]
        self.assertEqual(record["number"], 4)
        self.assertEqual(record["source_url"], URL)
        self.assertEqual(record["checksum"], sha256(HTML).hexdigest())
        self.assertEqual([p["text"] for p in record["paragraphs"]], ["春が来た。", "風《かぜ》が吹く。"])
        with TemporaryDirectory() as temp:
            store = Store(Path(temp) / "chapters.sqlite3")
            try:
                pid = store.create_project({"title": "Синтетичний твір"})
                self.assertEqual(store.list_chapters(pid), [])
                self.assertEqual(store.import_chapters(pid, records)["added"], [4])
                self.assertFalse(store.import_chapters(pid, records)["added"])
                self.assertEqual(store.chapter(pid, 4)["source_url"], URL)
            finally:
                store.close()

    def test_preflight_blocks_unsafe_or_disallowed_urls_without_requests(self):
        urls = [
            "http://fiction.example/a", "file:///tmp/memo", "https://127.0.0.1/a",
            "https://[::1]/a", "https://router.local/a", "https://fiction.example:8443/a",
            "https://alice:key@fiction.example/a", "https://fiction.example/a?access_token=secret",
            "https://fiction.example/login", "https://ncode.syosetu.com/n0000zz/1/",
            "https://novel18.syosetu.com/n0000zz/1/",
            "https://fiction.example/one https://fiction.example/two",
        ]
        with patch.object(remote, "_get") as get:
            for url in urls:
                with self.subTest(url=url), self.assertRaises(ValueError):
                    remote.read_url(url)
            get.assert_not_called()

    def test_dns_rejects_private_and_mixed_answers(self):
        def row(ip):
            family = socket.AF_INET6 if ":" in ip else socket.AF_INET
            address = (ip, 443, 0, 0) if ":" in ip else (ip, 443)
            return (family, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", address)
        for ip in ["10.1.2.3", "169.254.169.254", "127.0.0.1", "::1",
                   "::ffff:127.0.0.1", "2002:7f00:1::", "ff02::1", "fc00::1"]:
            with self.subTest(ip=ip), patch.object(remote.socket, "getaddrinfo",
                    return_value=[row("93.184.215.14"), row(ip)]), self.assertRaisesRegex(ValueError, "приватні"):
                remote._endpoints("fiction.example")

    def test_pinned_connection_uses_checked_address_and_hostname_for_tls(self):
        with patch.object(remote, "_endpoints", return_value=[
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, ("93.184.215.14", 443))
        ]), patch.object(remote.socket, "socket") as sock, patch.object(remote.ssl, "create_default_context") as tls:
            conn = remote._PinnedHTTPS("fiction.example", remote.monotonic() + 2)
            conn.connect()
            sock.return_value.connect.assert_called_once_with(("93.184.215.14", 443))
            tls.return_value.wrap_socket.assert_called_once_with(sock.return_value, server_hostname="fiction.example")

    def test_http_reader_handles_connection_close_and_caps_bytes(self):
        def reading(response, limit):
            deadline = remote.monotonic() + 2
            conn = remote._PinnedHTTPS("fiction.example", deadline)
            client, server = socket.socketpair()
            with client, server:
                conn.sock = conn.transport = client
                server.sendall(response)
                server.shutdown(socket.SHUT_WR)
                with patch.object(remote, "_PinnedHTTPS", return_value=conn):
                    return remote._get("fiction.example", "/chapter/1", limit, deadline)
        head = b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Type: text/html\r\n"
        self.assertEqual(reading(head + b"Content-Length: 8\r\n\r\n<p>X</p>", 8)[2], b"<p>X</p>")
        for payload in [head + b"\r\n" + b"x" * 9,
                        head + b"Content-Length: 9\r\n\r\nxx",
                        head + b"Content-Length: 8\r\n\r\nxx",
                        head + b"Content-Encoding: gzip\r\n\r\nx"]:
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                reading(payload, 8)

    def test_robots_rules_and_failures_prevent_page_fetch(self):
        for resp in [
            page(b"User-agent: *\nDisallow: /books/", "text/plain"),
            page(b"User-agent: *\nDisallow: /books/*/\nDisallow: /*.html$", "text/plain"),
            page(b"User-agent: NovelTranslator\nCrawl-delay: 10", "text/plain"),
            (403, {}, b""),
            (503, {}, b""),
        ]:
            with self.subTest(resp=resp), patch.object(remote, "_get", return_value=resp) as get:
                with self.assertRaises(ValueError):
                    remote.read_url(URL + "/")  # also matches wildcard fixture
                self.assertEqual(get.call_count, 1)

    def test_redirect_same_origin_only_and_rechecks_rules(self):
        url = "https://fiction.example/chapters/4"
        deny = page(b"User-agent: *\nDisallow: /chapters/", "text/plain")
        with patch.object(remote, "_get", side_effect=[MISS, (302, {"location": url}, b""), deny]) as get:
            with self.assertRaisesRegex(ValueError, "robots"):
                remote.read_url(URL)
        self.assertEqual([a.args[1] for a in get.call_args_list], ["/robots.txt", "/books/4", "/robots.txt"])
        with patch.object(remote, "_get", side_effect=[MISS, (302, {"location": url}, b""), MISS, page()]):
            self.assertEqual(remote.read_url(URL)[0]["source_url"], url)
        with patch.object(remote, "_get", side_effect=[MISS, (302, {"location": "https://another.example/4"}, b"")]) as get:
            with self.assertRaisesRegex(ValueError, "домен"):
                remote.read_url(URL)
            self.assertEqual(get.call_count, 2)

    def test_robots_wildcard_keeps_unrelated_chapters_accessible(self):
        robots = page(b"User-agent: *\nDisallow: /books/*?private=1$\nDisallow: /*.pdf$", "text/plain")
        with patch.object(remote, "_get", side_effect=[robots, page()]):
            self.assertEqual(remote.read_url(URL)[0]["number"], 4)

    def test_access_restrictions_and_non_html(self):
        for resp in [
            (403, {}, b""),
            (429, {}, b""),
            page(b"PNG", "image/png"),
            (200, {"content-type": "text/html", "x-robots-tag": "noai"}, HTML),
            page(b'<meta name="ROBOTS" content="noarchive"><p>Text</p>'),
            page(b"<title>Verify your age</title><p>Continue</p>"),
            page(b'<form><input type="password"></form><p>Login</p>'),
            page(b'<script type="application/ld+json">{"isAccessibleForFree": false}</script><p>Preview</p>'),
        ]:
            with self.subTest(resp=resp), patch.object(remote, "_get", side_effect=[MISS, resp]), self.assertRaises(ValueError):
                remote.read_url(URL)

    def test_respects_charset_from_header(self):
        html = '<article data-chapter-number="4"><p>風が吹く。</p></article>'.encode("cp932")
        with patch.object(remote, "_get", side_effect=[MISS, page(html,"text/html; charset=Shift_JIS")]):
            self.assertEqual(remote.read_url(URL)[0]["paragraphs"][0]["text"], "風が吹く。")
