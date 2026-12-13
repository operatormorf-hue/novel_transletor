"""Golden path spanning actual fixture ZIP, parser, SQLite, AI interchange and export."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from examples.make_fixture import build
from examples.make_demo_response import synthetic_response
from novel_translator.engine import Store, write_package
from novel_translator.ingest import read_sources


class RoundTripTest(unittest.TestCase):
    def test_complete_local_cycle(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "fiction.zip"
            build(source)
            initial_source_bytes = source.read_bytes()

            store = Store(root / "library.sqlite3")
            self.addCleanup(store.close)
            project = store.create_project({
                "title": "Вісті вітру", "original_title": "風の便り",
                "age_ok": True, "age_evidence": "Синтетична фікстура: Хару 25 років.",
                "rights_ok": True, "rights_evidence": "Власний тестовий текст; відкритої публікації не потрібно.",
                "style": "Пиши українською. Хару — без відмінювання.",
            })
            result = store.import_chapters(project, read_sources(source))
            self.assertEqual(result["added"], [1, 2])
            self.assertEqual(result["missing"], [])
            self.assertEqual(initial_source_bytes, source.read_bytes())
            first = store.chapter(project, 1)
            ids = [p["id"] for p in first["paragraphs"]]
            self.assertEqual(len(ids), len(set(ids)))
            self.assertTrue(any("春《はる》" in p["text"] for p in first["paragraphs"]))
            self.assertTrue(any(p["kind"] == "note" for p in first["paragraphs"]))
            self.assertTrue(any(p["kind"] == "scene" for p in first["paragraphs"]))

            pack = store.build_package(project, [1], task="translate")
            pack_path = root / "package.zip"
            write_package(pack, pack_path)
            store.mark_sent(project, pack)
            with ZipFile(pack_path) as zf:
                self.assertEqual(set(zf.namelist()), set(pack))
                self.assertEqual(json.loads(zf.read("manifest.json")), json.loads(pack["manifest.json"]))

            answer = synthetic_response(json.loads(pack["manifest.json"]), json.loads(pack["chapters.json"]))
            response_file = root / "translation.json"
            response_file.write_text(json.dumps(answer, ensure_ascii=False), encoding="utf-8")
            self.assertFalse(store.preview(project, response_file)["duplicate"])
            self.assertFalse(any(p.get("translation") for p in store.chapter(project, 1)["paragraphs"] if p["kind"] != "scene"))
            store.apply(project, response_file)
            self.assertTrue(store.preview(project, response_file)["duplicate"])
            facts = store.knowledge(project)
            self.assertEqual({f["category"] for f in facts}, {"character", "term", "summary"})
            self.assertFalse(any(f["approved"] for f in facts))
            for fact in facts:
                store.approve(project, fact["id"])
            self.assertTrue(all(f["approved"] for f in store.knowledge(project)))
            self.assertEqual(ids, [p["id"] for p in store.chapter(project, 1)["paragraphs"]])

            qa = store.qa(project, 1)
            self.assertFalse([issue for issue in qa if issue["severity"] == "error"], qa)
            store.set_status(project, 1, "Перевірений")
            second = store.build_package(project, [2], task="translate")
            self.assertIn("Хару", second["characters.json"])
            self.assertIn("Станція Вітру", second["glossary.json"])
            self.assertIn("Хару прибула", second["context.md"])
            output = root / "book.md"
            store.export(project, [1], output, fmt="md")
            self.assertIn("Хару", output.read_text(encoding="utf-8"))
            backup = root / "archive.sqlite3"
            store.backup(backup)
            restored_db = root / "restored.sqlite3"
            Store.restore(backup, restored_db)
            restored = Store(restored_db)
            self.addCleanup(restored.close)
            self.assertEqual(store.chapter(project, 1), restored.chapter(project, 1))
            self.assertEqual(store.knowledge(project), restored.knowledge(project))
            self.assertEqual(initial_source_bytes, source.read_bytes())
