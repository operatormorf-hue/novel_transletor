"""Exercise real offscreen widgets against a temporary SQLite library."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
try:
    from novel_translator import ui
except ModuleNotFoundError as exc:
    if exc.name not in ("PySide2", "PySide6"):
        raise
    raise unittest.SkipTest("Для тестів вікна потрібен PySide6 або PySide2.") from exc

from examples.make_fixture import build
from examples.make_demo_response import synthetic_response
from novel_translator.ui_dialogs import ProjectDialog, SourcesDialog, ParagraphDialog


class DesktopTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = ui.QApplication.instance() or ui.QApplication(["novel-translator-test"])

    def setUp(self):
        obj = tempfile.TemporaryDirectory()
        self.addCleanup(obj.cleanup)
        self.root = Path(obj.name)
        self.db = ui.Store(self.root / "data.sqlite3")
        self.addCleanup(self.db.close)
        self.messages = []
        for mod in (ui, __import__("novel_translator.ui_dialogs", fromlist=["report"])):
            mock = patch.object(mod, "report", side_effect=lambda _, msg, *args: self.messages.append(str(msg)))
            mock.start()
            self.addCleanup(mock.stop)
        self.win = ui.Window(self.db)
        self.win.show()
        self.addCleanup(self.win.close)
        self.app.processEvents()

    def fixture(self):
        d = ProjectDialog(self.win)
        d.fields["title"].setText("Тестовий твір")
        for key in ("age", "rights"):
            d.fields[key + "_ok"].setChecked(True)
            d.fields[key + "_evidence"].setPlainText("Власна синтетична історія про 25-річну героїню.")
        d.validate()
        pid = self.db.create_project(d.data())
        self.win.reload_projects(pid)
        path = self.root / "chapters.zip"
        build(path)
        records = ui.read_sources(path)
        sources = SourcesDialog(self.win, records)
        sources.validate()
        self.db.import_chapters(pid, sources.selection)
        self.win.refresh([1])
        self.win.goto(self.win.CHAPTERS)
        self.app.processEvents()
        self.assertEqual(self.messages, [])
        return pid

    def test_pane_filter_editor_project_isolation(self):
        w = self.win
        self.assertFalse(w.tabs.isTabEnabled(w.PACK))
        pid = self.fixture()
        self.assertEqual(w.selected(), [1])
        self.assertEqual(w.paras.rowCount(), 5)
        d = ParagraphDialog(w, w.active_chapter)
        d.validate()
        self.assertEqual(d.record["paragraphs"], self.db.chapter(pid, 1)["paragraphs"])
        w.chapters.selectAll()
        self.assertEqual(w.selected(), [1, 2])
        w.search.setText("2")
        self.assertEqual(w.selected(), [2])
        w.search.clear()
        self.assertEqual(w.selected(), [2])
        w.response_editor.setPlainText('{"package_id":')
        w.preview_response()
        self.assertTrue(self.messages)
        self.assertFalse(w.apply_button.isEnabled())
        other = self.db.create_project({"title": "Окрема бібліотека"})
        w.reload_projects(other)
        self.assertEqual(w.response_editor.toPlainText(), "")
        self.assertEqual(w.selected(), [])
        self.assertEqual(w.paras.rowCount(), 0)

    def test_ranges(self):
        self.assertEqual(ui.parse_ranges("1–3, 5, 3-4, 8", range(1, 9)), {1, 2, 3, 4, 5, 8})
        for spec in ("", "1,", "x", "1-9999999999", "1-2", "4—3", "0"):
            with self.assertRaises(ValueError, msg=spec):
                ui.parse_ranges(spec, [1, 3, 4])

    def test_persistent_selection_and_two_output_paths(self):
        pid = self.fixture()
        w = self.win
        w.clear_selection()
        self.assertEqual(w.selected(), [])
        w.status_filter.setCurrentIndex(w.status_filter.findData("pending"))
        w.search.setText("1")
        w.add_visible()
        self.assertEqual(w.selected(), [1])
        w.search.setText("2")
        self.assertEqual(w.selected(), [1])
        self.assertIn("приховано: 1", w.selection_note.text())
        w.add_visible()
        self.assertEqual(w.selected(), [1, 2])
        w.search.clear()
        w.chapters.item(0, 0).setCheckState(ui.Qt.CheckState.Unchecked)
        self.assertEqual(w.selected(), [2])
        w.range_input.setText("1–2, 2")
        w.add_range()
        w.refresh()
        self.assertEqual(w.selected(), [1, 2])
        w.goto(w.PACK)
        self.assertFalse(w.create_packet.isEnabled())
        self.assertIn("1–2", w.pack_selection.text())
        with patch.object(ui, "get_target", return_value=self.root / "original.txt"):
            w.save_selection()
        self.assertIsNone(w.last_packet)
        self.assertEqual((self.root / "original.txt").read_text(), self.db.selection_text(pid, [1, 2]))
        self.assertFalse(w.mark_button.isEnabled())
        w.task.setCurrentIndex(w.task.findData("translate"))
        self.assertTrue(w.create_packet.isEnabled())
        with patch.object(ui, "get_target", return_value=self.root / "both.zip"):
            w.create_packet.click()
        self.assertEqual(self.messages, [])
        self.assertEqual(json.loads(w.last_packet["manifest.json"])["chapters"], [1, 2])
        self.assertTrue(all(c["status"] == "Очищений" for c in self.db.list_chapters(pid)))
        w.reload_projects(self.db.create_project({"title": "Новий проєкт"}))
        self.assertEqual(w.checked, set())
        self.assertEqual(w.selected(), [])
        self.assertFalse(w.create_packet.isEnabled())

    def test_delete_button_confirms_and_backs_up_the_whole_selection(self):
        pid = self.fixture()
        w = self.win
        w.set_checked({1, 2})
        w.search.setText("1")
        self.assertTrue(w.delete_button.isEnabled())
        backups = self.root / "backups"
        with patch.object(ui, "confirm", return_value=False) as confirm:
            w.delete_button.click()
        self.assertIn("приховано: 1", confirm.call_args.args[1])
        self.assertFalse(backups.exists())
        self.assertEqual(len(self.db.list_chapters(pid)), 2)
        with patch.object(ui, "confirm", return_value=True), patch.object(ui, "view_text") as result:
            w.delete_button.click()
        self.assertEqual(w.selected(), [])
        self.assertFalse(w.delete_button.isEnabled())
        self.assertEqual(self.db.list_chapters(pid), [])
        self.assertTrue((self.root / "chapters.zip").exists())
        copies = list(backups.glob("before-delete-*.sqlite3"))
        self.assertEqual(len(copies), 1)
        self.assertIn(str(copies[0]), result.call_args.args[2])
        with ui.Store(copies[0]).db as copied:
            self.assertEqual(copied.execute("SELECT count(*) FROM chapters").fetchone()[0], 2)
        copied.close()
        self.assertEqual(self.messages, [])

    def test_url_import_uses_explicit_dialog_and_existing_preview_worker(self):
        w = self.win
        pid = self.db.create_project({"title": "Тест URL"})
        w.reload_projects(pid)
        with patch.object(ui.QInputDialog, "getText", return_value=("https://fiction.example/story", False)):
            with patch.object(w, "start_import") as start:
                w.import_url()
                start.assert_not_called()
        with patch.object(ui.QInputDialog, "getText", return_value=(" https://fiction.example/story ", True)):
            with patch.object(w, "start_import") as start:
                w.import_url()
                start.assert_called_once_with("https://fiction.example/story", online=True)
        with patch.object(ui, "read_url", return_value=[{"title": "Лист"}]) as fetch:
            worker = ui.Reader("https://fiction.example/story", w, online=True)
            worker.run()
        fetch.assert_called_once_with("https://fiction.example/story")
        self.assertEqual(worker.records, [{"title": "Лист"}])
        self.assertEqual(self.db.list_chapters(pid), [])  # preview worker does not save

    @patch("novel_translator.ui.confirm", return_value=True)
    def test_widget_workflow(self, _confirm):
        pid = self.fixture()
        w = self.win
        w.goto(w.PACK)
        w.task.setCurrentIndex(w.task.findData("translate"))
        pack = self.root / "first.zip"
        with patch.object(ui, "get_target", return_value=pack):
            w.make_package()
        self.assertTrue(pack.is_file(), self.messages)
        self.assertEqual(self.db.chapter(pid, 1)["status"], "Очищений")
        w.mark_button.click()
        self.assertEqual(self.db.chapter(pid, 1)["status"], "Переданий ШІ")
        data = synthetic_response(json.loads(w.last_packet["manifest.json"]), json.loads(w.last_packet["chapters.json"]))
        w.goto(w.RESPONSE)
        w.response_editor.setPlainText(json.dumps(data, ensure_ascii=False))
        w.preview_response()
        self.assertTrue(w.apply_button.isEnabled(), self.messages)
        self.assertIn("Хару", w.response_preview.toPlainText())
        self.assertFalse(self.db.knowledge(pid))
        w.response_editor.insertPlainText(" ")
        self.assertFalse(w.apply_button.isEnabled())
        w.preview_response()
        w.apply_button.click()
        self.assertFalse(self.db.knowledge(pid))
        w.goto(w.PACK)
        w.task.setCurrentIndex(w.task.findData("analyze"))
        with patch.object(ui, "get_target", return_value=self.root / "analysis.zip"):
            w.make_package()
        data = synthetic_response(json.loads(w.last_packet["manifest.json"]), json.loads(w.last_packet["chapters.json"]))
        w.goto(w.RESPONSE)
        w.response_editor.setPlainText(json.dumps(data, ensure_ascii=False))
        w.preview_response()
        self.assertTrue(w.apply_button.isEnabled(), self.messages)
        w.apply_button.click()
        self.assertEqual(len(self.db.knowledge(pid)), 3, self.messages)
        w.goto(w.KNOWLEDGE)
        w.k_filter.setCurrentIndex(w.k_filter.findData("pending"))
        self.assertEqual(w.facts.rowCount(), 3)
        for remaining in [2, 1, 0]:
            w.approve_button.click()
            self.assertEqual(w.facts.rowCount(), remaining, self.messages)
        w.goto(w.QA)
        self.assertIn("Зауважень:", w.qa_report.toPlainText())
        w.goto(w.CHAPTERS)
        w.status_set.setCurrentIndex(w.status_set.findData("Перевірений"))
        w.change_status()
        w.goto(w.OUTPUT)
        out = self.root / "book.md"
        with patch.object(ui, "get_target", return_value=out):
            w.export()
        self.assertIn("Хару", out.read_text())
        backup = self.root / "copy.sqlite3"
        with patch.object(ui, "get_target", return_value=backup):
            w.backup()
        self.assertTrue(backup.is_file())
        self.assertEqual(self.messages, [])
