import hashlib
import json
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

from examples.make_fixture import HTML, build
from novel_translator import ingest
from novel_translator.ingest import read_sources


class SourceTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)

    def source(self, filename, text):
        path = self.base / filename
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(text.encode() if isinstance(text, str) else text)
        return path

    def archive(self, entries, compression=ZIP_DEFLATED):
        path = self.base / "sample.zip"
        with ZipFile(path, "w", compression=compression) as archive:
            for name, content in entries:
                archive.writestr(name, content)
        return path

    def test_original_zip_and_two_html_dialects(self):
        path = self.base / "synthetic.zip"
        build(path)
        raw = path.read_bytes()
        a, b = read_sources(path)
        self.assertEqual(path.read_bytes(), raw)
        self.assertEqual(list(self.base.iterdir()), [path])
        self.assertEqual([a["number"], b["number"]], [1, 2])
        self.assertEqual([a["work_title"], b["work_title"]], ["風の便り"] * 2)
        self.assertEqual([a["title"], b["title"]], ["夜明け", "手紙"])
        self.assertEqual(a["checksum"], hashlib.sha256(HTML["01.html"].encode()).hexdigest())
        self.assertEqual(a["source_url"], "https://ncode.syosetu.com/n0000zz/1/")
        self.assertEqual(b["source_url"], "https://ncode.syosetu.com/n0000zz/2/")
        self.assertEqual([p["kind"] for p in a["paragraphs"]], ["note", "body", "body", "scene", "body"])
        self.assertEqual([p["kind"] for p in b["paragraphs"]], ["body", "body", "note"])
        self.assertIn("春《はる》", a["paragraphs"][1]["text"])
        self.assertEqual(a["paragraphs"][2]["text"], "「朝の列車はまだですか」")
        self.assertNotIn("広告", str(a))
        self.assertNotIn("void 0", str(b))
        self.assertFalse(a["warnings"] or b["warnings"])

    def test_nocturne_offline_nominal_counter_and_inline_elements(self):
        path = self.source("11.html", """
            <meta property="og:url" content="https://novel18.syosetu.com/n1122xx/12/">
            <div class="p-novel__number">１１/１５</div>
            <h1 class="p-novel__title">手紙</h1>
            <div class="p-novel__text p-novel__text--preface">前書き</div>
            <div class="p-novel__text"><p>ひ<span>か</span>り<span hidden>no</span>。</p>
            <p>一<br>二</p><hr><p>三</p></div><div id="novel_a">後書き</div>""")
        rec, = read_sources(path)
        self.assertEqual(rec["number"], 12)
        self.assertIn("лічильником", " ".join(rec["warnings"]))
        self.assertEqual([p["text"] for p in rec["paragraphs"]],
                         ["前書き", "ひかり。", "一", "二", "＊　＊　＊", "三", "後書き"])

    def test_info_not_auto_chapter_and_blocked_page(self):
        info, = read_sources(self.source("1.html", '<h1>遠い山</h1><div class="p-eplist">目次</div>'))
        self.assertIsNone(info["number"])
        self.assertTrue(info["is_info"])
        self.assertEqual(info["work_title"], "遠い山")
        self.assertFalse(info["paragraphs"])
        blocked, = read_sources(self.source("2.html", """
            <link rel="canonical" href="https://novel18.syosetu.com/n1234az/2/">
            <main>確認してください<form>Enter</form></main>"""))
        self.assertEqual(blocked["number"], 2)
        self.assertFalse(blocked["paragraphs"])
        self.assertTrue(blocked["warnings"])
        self.assertNotIn("Enter", str(blocked))

    def test_recursive_natural_order_duplicates_and_missing(self):
        self.source("故事/10.txt", "星")
        self.source("故事/2.txt", "星")
        self.source("故事/3.md", "# 第3話\n「夜。」\n---\n次の朝。")
        self.source("ignore.png", b"binary")
        records = read_sources(self.base)
        self.assertEqual([item["number"] for item in records], [2, 3, 10])
        self.assertEqual(records[1]["title"], "第3話")
        self.assertEqual(records[1]["paragraphs"][1]["kind"], "scene")
        self.assertIn("Дубль", str(records[2]["warnings"]))
        self.assertIn("4–9", str(records[2]["warnings"]))

    def test_structured_json_and_order(self):
        data = {"work_title": "霧", "chapters": [
            {"title": "灯", "number": 3, "paragraphs": ["海", {"text": "筆者", "kind": "note"}]},
            {"number": 1, "text": "山\n川"},
            {"number": 1, "title": "別", "paragraphs": ["日"]}]}
        records = read_sources(self.source("book.json", json.dumps(data)))
        self.assertEqual([r["number"] for r in records], [3, 1, 1])
        self.assertEqual(records[0]["work_title"], "霧")
        self.assertEqual(records[0]["paragraphs"][1], {"text": "筆者", "kind": "note"})
        self.assertEqual(len(records[1]["paragraphs"]), 2)
        self.assertIn("порядок", str(records[1]["warnings"]))
        self.assertIn("Дубль", str(records[2]["warnings"]))
        self.assertEqual(records[0]["checksum"], records[2]["checksum"])

    def test_invalid_json_rejected(self):
        for bad in ["{", "[]", '{"paragraphs": ["x"], "number":false}', '{"paragraphs":[null]}',
                    '{"paragraphs": [], "paragraphs": []}', '{"chapters":[{"number":0,"text":"x"}]}',
                    '{"number": NaN, "text":"x"}', '{"paragraphs":[{"text":"x","kind":"etc"}]}']:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                read_sources(self.source("bad.json", bad))

    def test_universal_fallback_and_number(self):
        source = """<html><link rel="canonical" href="javascript:alert(1)">
                     <h1>第５話　旅</h1><main><nav>skip</nav>
                     <p>A<script>skip</script>B<img src="file:///etc/passwd"></p>
                     <footer>skip</footer><p>星</p></main></html>"""
        rec, = read_sources(self.source("page.htm", source))
        self.assertEqual(rec["number"], 5)
        self.assertEqual(rec["source_url"], "")
        self.assertEqual([p["text"] for p in rec["paragraphs"]], ["AB", "星"])
        self.assertTrue(rec["warnings"])

    def test_legacy_charset_and_bom(self):
        source = '<meta charset="Shift_JIS"><div id="novel_honbun"><p>犬です。</p></div>'
        rec, = read_sources(self.source("chapter-12.html", source.encode("cp932")))
        self.assertEqual(rec["paragraphs"][0]["text"], "犬です。")
        self.assertEqual(rec["number"], 12)
        rec, = read_sources(self.source("03.txt", "光".encode("utf-16")))
        self.assertEqual(rec["paragraphs"][0]["text"], "光")

    def test_extension_adapter(self):
        def synthetic(doc, url):
            return dict(title="Демо", number=8, paragraphs=[dict(kind="body", text="Лист")])
        with patch.object(ingest, "HTML_ADAPTERS", [synthetic, *ingest.HTML_ADAPTERS]):
            rec, = read_sources(self.source("a.html", "<body>x</body>"))
            self.assertEqual((rec["title"], rec["number"]), ("Демо", 8))

    def test_zip_bad_crc_truncation_empty_and_traversal(self):
        for name in ["../outside.md", "/tmp/outside.txt", r"..\outside.html", "D:/outside.md"]:
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "Небезпечний"):
                read_sources(self.archive([("1.txt", "雪"), (name, "空")]))
        with self.assertRaises(ValueError):
            read_sources(self.source("truncated.zip", b"PK\x03\x04"))
        with self.assertRaises(ValueError):
            read_sources(self.archive([("cover.png", "image")]))
        path = self.archive([("1.txt", "testliteral")], compression=ZIP_STORED)
        path.write_bytes(path.read_bytes().replace(b"testliteral", b"testliteraX"))
        with self.assertRaises(ValueError):
            read_sources(path)

    def test_zip_symlink_and_bounds(self):
        link = ZipInfo("link.txt")
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        with self.assertRaises(ValueError):
            read_sources(self.archive([(link, "outside")]))
        with patch.object(ingest, "MAX_FILE", 5), self.assertRaises(ValueError):
            read_sources(self.archive([("large.txt", "123456")]))
        with patch.object(ingest, "MAX_TOTAL", 9), self.assertRaises(ValueError):
            read_sources(self.archive([("1.txt", "12345"), ("2.txt", "67890")]))
        with patch.object(ingest, "MAX_FILES", 1), self.assertRaises(ValueError):
            read_sources(self.archive([("1.txt", "1"), ("2.txt", "2")]))
        with self.assertRaises(ValueError):
            read_sources(self.archive([("huge.txt", b"a" * (ingest.MiB * 2))]))

    def test_unknown_format_bad_encoding_or_absent_text(self):
        with self.assertRaises(ValueError):
            read_sources(self.source("no.csv", "x"))
        with self.assertRaises(ValueError):
            read_sources(self.source("invalid.txt", b"\xff\xab\xfd"))
        blank, = read_sources(self.source("unknown.html", ""))
        self.assertIsNone(blank["number"])
        self.assertTrue(blank["warnings"])
        self.assertFalse(blank["paragraphs"])


if __name__ == "__main__":
    unittest.main()
