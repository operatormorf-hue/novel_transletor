"""Local Ukrainian desktop workbench for Novel Translator."""
from __future__ import annotations

import argparse
from datetime import datetime
from bisect import bisect_left, bisect_right
import json
import os
import re
from pathlib import Path
import sys
from uuid import uuid4

from .ui_qt import Qt, QThread, QTimer, execute
from .ui_qt import QKeySequence, QShortcut
from .ui_qt import (
    QApplication, QComboBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout, QHeaderView,
    QInputDialog, QLineEdit, QMainWindow, QProgressBar, QSplitter, QTabWidget,
    QVBoxLayout, QWidget,
)

from .engine import Store
from .engine_protocol import CATEGORIES, STATUSES, TASKS, new_file, response_data, write_package
from .ingest import read_sources
from .remote import read_url
from .ui_dialogs import (
    ROLE, KINDS, ParagraphDialog, ProjectDialog, SourcesDialog, add_buttons, button,
    cell, confirm, guard, label, report, row, spin, table, text_box, view_text,
)


THEME = """
QWidget {background:#f6f7f4; color:#1e3533; font-size:14px;}
QMainWindow, QDialog {background:#f6f7f4;}
QLabel {background:transparent; padding:2px;}
QLabel#heading {font-size:23px; font-weight:700; color:#173c36;}
QLabel#brand {font-size:18px; font-weight:700; color:#1a584d;}
QLabel#hint {font-size:13px; color:#506661;}
QPushButton {border:1px solid #c3d0c8; background:#fff; border-radius:6px; padding:7px 11px;}
QPushButton:hover {border-color:#246f60; background:#edf6ef;}
QPushButton#primary {background:#176657; color:white; border-color:#176657; font-weight:600;}
QPushButton#primary:hover {background:#0c5448;}
QPushButton:disabled, QPushButton#primary:disabled {color:#82958f; background:#e4ebe7; border-color:#dce3df;}
QLineEdit,QComboBox,QSpinBox,QPlainTextEdit,QTableWidget,QListView {
    background:white; border:1px solid #cfdbd5; border-radius:5px; padding:5px;
    selection-color:#10362f; selection-background-color:#cae9da;}
QLineEdit:focus,QPlainTextEdit:focus,QTableWidget:focus,QComboBox:focus,QPushButton:focus {
    border:1px solid #207963;}
QPlainTextEdit {padding:8px;}
QTableWidget {alternate-background-color:#f5f8f5; padding:2px;}
QTableWidget::item {padding:4px;}
QHeaderView::section {background:#e8efeb; color:#365b52; border:none; padding:7px; font-weight:600;}
QTabWidget::pane {border:none;}
QTabBar::tab {color:#506661; padding:10px; border-bottom:2px solid #d8e1db;}
QTabBar::tab:selected {color:#135b4d; border-bottom:3px solid #176657; font-weight:600;}
QTabBar::tab:disabled {color:#879791;}
QProgressBar {background:#e1eae5; color:#1b3b35; border:none; border-radius:4px;}
QProgressBar::chunk {background:#4f9d7f; border-radius:4px;}
QStatusBar {color:#365b52;}
QSplitter::handle {background:#dde5df;}
"""


def pretty(value):
    return json.dumps(value, indent=2, ensure_ascii=False)


def options(values, all_label=None):
    combo = QComboBox()
    if all_label:
        combo.addItem(all_label, "")
    for code, title in values.items():
        combo.addItem(title, code)
    return combo


def get_target(parent, caption, base, suffix):
    file, _ = QFileDialog.getSaveFileName(
        parent, caption, f"{base}.{suffix}", f"{suffix.upper()} (*.{suffix})",
        options=QFileDialog.Option.DontConfirmOverwrite)
    if not file:
        return None
    p = Path(file)
    if p.suffix.lower() != "." + suffix:
        p = Path(file + "." + suffix)
    if p.exists() or p.is_symlink():
        raise ValueError("Це ім’я вже зайнято. Оберіть нове ім’я: наявні файли не перезаписуємо.")
    return p


class Reader(QThread):
    """Parsing archives must not block interaction or touch the SQLite connection."""
    def __init__(self, path, parent, *, online=False):
        super().__init__(parent)
        self.path = path
        self.online = online
        self.records = []
        self.error = ""

    def run(self):
        try:
            self.records = read_url(self.path) if self.online else read_sources(self.path)
        except Exception as exc:
            self.error = str(exc) or type(exc).__name__


def numbers_text(numbers):
    """Compact ranges remain readable even for 3,000 selected chapters."""
    spans = []
    for n in sorted(set(numbers)):
        if not spans or n > spans[-1][1] + 1:
            spans.append([n, n])
        else:
            spans[-1][1] = n
    return ", ".join(str(a) if a == b else f"{a}–{b}" for a, b in spans)


def parse_ranges(text, available):
    """Reject missing chapters rather than silently producing an incomplete draft."""
    found = set()
    available = sorted(set(available))
    for part in re.split(r"[,;]", text):
        match = re.fullmatch(r"\s*([0-9]{1,10})(?:\s*[-–—]\s*([0-9]{1,10}))?\s*", part)
        if not match:
            raise ValueError("Укажіть номери через кому, наприклад: 1–10, 14.")
        start = int(match[1])
        end = int(match[2] or start)
        if not 1 <= start <= end:
            raise ValueError("Потрібні додатні номери в порядку зростання, наприклад 1–10.")
        # Search sorted imported numbers; never expand a user-provided interval.
        left, right = bisect_left(available, start), bisect_right(available, end)
        if right - left != end - start + 1:
            raise ValueError(f"У вибірці {part.strip()} є неімпортовані номери. Вибір не змінено.")
        found.update(available[left:right])
    return found


class Window(QMainWindow):
    LIBRARY, CHAPTERS, PACK, RESPONSE, KNOWLEDGE, QA, OUTPUT = range(7)

    def __init__(self, store):
        super().__init__()
        self.store = store
        self.pid = None
        self.reader = None
        self.loaded_response = None
        self.active_chapter = None
        self.checked = set()
        self.setWindowTitle("Novel Translator")
        self.resize(1180, 770)
        self.setMinimumSize(900, 580)
        self.setStyleSheet(THEME)
        root = QWidget()
        layout = QVBoxLayout(root)
        layout.setContentsMargins(18, 12, 18, 8)
        self.setCentralWidget(root)
        self.projects = QComboBox()
        self.projects.setMinimumWidth(230)
        self.projects.setMaximumWidth(460)
        self.projects.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.projects.currentIndexChanged.connect(self.switch_project)
        self.settings = button("Картка твору", self.edit_project)
        layout.addLayout(row(label("Novel Translator", "brand"), None, self.projects, self.settings,
                             button("+ Новий твір", self.new_project, True)))
        self.tabs = QTabWidget()
        self.tabs.setUsesScrollButtons(True)
        layout.addWidget(self.tabs)
        self.library_page()
        self.chapters_page()
        self.package_page()
        self.responses_page()
        self.knowledge_page()
        self.qa_page()
        self.output_page()
        self.tabs.currentChanged.connect(self.tab_changed)
        self.shortcuts = []
        for sequence, callback in (
            ("Ctrl+N", self.new_project), ("Ctrl+I", self.import_files),
            ("Ctrl+F", self.focus_search), ("Ctrl+P", lambda: self.goto(self.PACK)),
            ("Ctrl+O", self.open_response), ("Ctrl+E", lambda: self.goto(self.OUTPUT)),
            ("Ctrl+B", self.backup), ("Ctrl+1", lambda: self.goto(self.LIBRARY)),
            ("Ctrl+2", lambda: self.goto(self.CHAPTERS)),
        ):
            shortcut = QShortcut(QKeySequence(sequence), self)
            shortcut.activated.connect(callback)
            self.shortcuts.append(shortcut)
        self.reload_projects()

    def page(self, title):
        page = QWidget()
        self.tabs.addTab(page, title)
        box = QVBoxLayout(page)
        box.setContentsMargins(3, 13, 3, 0)
        box.setSpacing(10)
        return box

    def goto(self, index):
        if not self.tabs.isTabEnabled(index):
            self.statusBar().showMessage("Спершу створіть або відкрийте твір.")
            return
        self.tabs.setCurrentIndex(index)

    def notify(self, message):
        self.statusBar().showMessage(str(message), 15000)

    def library_page(self):
        layout = self.page("Бібліотека")
        layout.addWidget(label("Робочий простір", "heading"))
        self.summary = label("")
        layout.addWidget(self.summary)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(7)
        layout.addWidget(self.progress)
        self.library = table(["ID твору", "Назва", "Автор", "Розділів", "Допуск"])
        self.library.setColumnWidth(0, 120)
        self.library.setColumnWidth(2, 155)
        self.library.setColumnWidth(4, 165)
        self.library.doubleClicked.connect(lambda _: self.open_book())
        layout.addWidget(self.library)
        self.open_selected = button("Відкрити вибраний", self.open_book, True)
        layout.addLayout(row(self.open_selected, button("Відновити з копії…", self.restore), None,
                             button("Гарячі клавіші", self.show_help)))
        layout.addWidget(label(
            "1. Створіть твір і відкрийте «Розділи».   2. Імпортуйте локальні джерела.   "
            "3. Підготуйте пакет і подайте його в чат самостійно.   "
            "4. Перевірте відповідь перед імпортом.", "hint"))

    def open_book(self):
        row_id = self.library.currentRow()
        if row_id >= 0:
            self.projects.setCurrentIndex(self.projects.findData(self.library.item(row_id, 0).data(ROLE)))
            self.goto(self.CHAPTERS)

    def show_help(self):
        view_text(self, "Гарячі клавіші",
                  "Ctrl+N   Новий твір\nCtrl+I   Імпортувати джерело\nCtrl+F   Пошук у розділах\n"
                  "Ctrl+P   Конструктор пакета\nCtrl+O   Відповідь ШІ з файлу\n"
                  "Ctrl+E   Експорт\nCtrl+B   Резервна копія\nCtrl+1   Бібліотека\n"
                  "Ctrl+2   Розділи\n\nВиділення: Ctrl+клік, Shift+клік або Ctrl+A у таблиці. "
                  "Натисніть прапорець біля номера, щоб закріпити розділ у вибірці. "
                  "Прапорці мають пріоритет над виділенням та зберігаються під час пошуку. "
                  "«Додати» включає вказані номери з усього твору, навіть приховані. "
                  "«Додати видимі» додає лише результат поточного фільтра. "
                  "Для нової вибірки натисніть «Очистити». Під час зміни твору вибір скидається.\n\n"
                  "У «Вибірка й завдання» можна зберегти чистий оригінал у TXT або "
                  "підготувати один пакет з одним завданням на всі вибрані розділи.")

    @guard
    def new_project(self):
        dialog = ProjectDialog(self)
        while execute(dialog):
            try:
                pid = self.store.create_project(dialog.data())
            except (ValueError, TypeError) as exc:
                report(dialog, exc)
                continue
            self.reload_projects(pid)
            self.goto(self.CHAPTERS)
            self.notify("Проєкт створено. Імпортуйте файл або папку.")
            break

    @guard
    def edit_project(self, page=0):
        if not self.pid:
            return
        dialog = ProjectDialog(self, self.store.project(self.pid))
        dialog.tabs.setCurrentIndex(page)
        while execute(dialog):
            try:
                self.store.update_project(self.pid, dialog.data())
            except (ValueError, TypeError) as exc:
                report(dialog, exc)
                continue
            self.refresh()
            self.notify("Картку збережено.")
            break

    def reload_projects(self, preferred=None):
        projects = self.store.projects()
        self.projects.blockSignals(True)
        self.projects.clear()
        for p in projects:
            self.projects.addItem(p["title"], p["id"])
        self.projects.setCurrentIndex(max(0, self.projects.findData(preferred)))
        self.projects.blockSignals(False)
        self.switch_project()

    @guard
    def switch_project(self, *_):
        self.pid = self.projects.currentData()
        for i in range(1, self.tabs.count()):
            self.tabs.setTabEnabled(i, bool(self.pid) or i == self.OUTPUT)
        self.settings.setEnabled(bool(self.pid))
        self.open_selected.setEnabled(bool(self.pid))
        self.projects.setEnabled(bool(self.pid))
        self.clear_response()
        self.package_log.clear()
        self.last_packet = None
        self.mark_button.setEnabled(False)
        self.qa_report.clear()
        self.export_log.clear()
        self.checked.clear()
        self.range_input.clear()
        self.task.setCurrentIndex(0)
        self.chapter_data = []
        self.populate_chapters([])
        self.fact_data = []
        self.filter_knowledge()
        self.search.clear()
        self.find_body.clear()
        self.status_filter.setCurrentIndex(0)
        self.k_search.clear()
        self.k_category.setCurrentIndex(0)
        self.k_filter.setCurrentIndex(0)
        self.refresh([])

    def refresh(self, selection=None):
        if selection is None:
            selection = self.selected()
        projects = self.store.projects()
        self.library.setRowCount(len(projects))
        self.library.setSortingEnabled(False)
        for i, p in enumerate(projects):
            has_access = p.get("age_ok") and p.get("rights_ok")
            values = (p.get("code") or p["id"][:8], p["title"], p.get("author"),
                      p.get("total") or "—", "Підтверджено" if has_access else "Потрібна перевірка")
            for j, value in enumerate(values):
                self.library.setItem(i, j, cell(value, p["id"]))
            if p["id"] == self.pid:
                self.library.selectRow(i)
                self.projects.setItemText(self.projects.currentIndex(), p["title"])
        self.library.setSortingEnabled(True)
        self.chapter_data = self.store.list_chapters(self.pid) if self.pid else []
        self.populate_chapters(selection)
        if not self.pid:
            self.summary.setText("Ще немає творів. Створіть проєкт або відновіть бібліотеку з копії.")
            self.progress.setValue(0)
            self.goto(self.LIBRARY)
            return
        p = self.store.project(self.pid)
        counts = [c["status"] for c in self.chapter_data]
        signed = sum(s in STATUSES[8:] for s in counts)
        total = max(p["total"] or 0, len(counts))
        self.progress.setRange(0, max(total, 1))
        self.progress.setValue(signed)
        self.summary.setText(f"{p['title']}   •   Імпортовано: {len(counts)} із {total or '—'}   •   "
                             f"Перевірено: {signed}   •   Потребують виправлень: {counts.count(STATUSES[6])}")
        self.load_knowledge()
        self.tab_changed(self.tabs.currentIndex())

    def chapters_page(self):
        layout = self.page("Розділи")
        self.search = QLineEdit()
        self.search.setPlaceholderText("Номер або назва • Ctrl+F")
        self.find_body = QLineEdit()
        self.find_body.setPlaceholderText("Пошук у тексті • Enter")
        self.status_filter = options({"pending": "Ще не передані", **{s: s for s in STATUSES}}, "Усі статуси")
        self.status_filter.setToolTip("«Ще не передані» охоплює статуси від «Імпортований» до «Готовий до перекладу».")
        self.search.textChanged.connect(self.filter_chapters)
        self.status_filter.currentIndexChanged.connect(self.filter_chapters)
        self.find_body.returnPressed.connect(self.apply_search)
        self.find_body.textChanged.connect(lambda s: self.apply_search() if not s else None)
        layout.addLayout(row(button("Імпорт файлу…", self.import_files, True),
                             button("Папка…", lambda: self.import_files(True)),
                             button("З посилання…", self.import_url), self.search,
                             self.status_filter, self.find_body, button("Знайти", self.apply_search)))
        self.range_input = QLineEdit()
        self.range_input.setPlaceholderText("1–10, 14")
        self.range_input.setMaxLength(4096)
        self.range_input.returnPressed.connect(self.add_range)
        layout.addLayout(row(label("Вибірка"), self.range_input,
                             button("Додати", self.add_range), button("Додати видимі", self.add_visible),
                             button("Очистити", self.clear_selection), button("Як вибрати?", self.show_help)))
        split = QSplitter(Qt.Orientation.Horizontal)
        self.chapters = table(["№", "Розділ", "Статус"], multi=True)
        self.chapters.setColumnWidth(0, 88)
        self.chapters.itemChanged.connect(self.check_chapter)
        self.chapters.setColumnWidth(2, 166)
        self.chapters.itemSelectionChanged.connect(self.on_selection)
        self.chapters.currentCellChanged.connect(lambda *_: self.show_chapter())
        split.addWidget(self.chapters)
        pane = QWidget()
        box = QVBoxLayout(pane)
        box.setContentsMargins(8, 0, 0, 0)
        self.chapter_heading = label("Виберіть розділ", "brand")
        self.chapter_hint = label("", "hint")
        box.addWidget(self.chapter_heading)
        box.addWidget(self.chapter_hint)
        self.paras = table(["Оригінал", "Українською"], 0)
        header = self.paras.horizontalHeader()
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.paras.setWordWrap(True)
        self.paras.doubleClicked.connect(lambda _: self.edit_text())
        box.addWidget(self.paras)
        box.addLayout(row(button("Оригінал…", self.edit_source), button("Переклад…", self.edit_text),
                          button("Історія", self.history), button("ID абзацу", self.copy_id)))
        split.addWidget(pane)
        split.setSizes([430, 675])
        layout.addWidget(split, 1)
        self.selection_note = label("", "hint")
        self.status_set = options({s: s for s in STATUSES})
        self.delete_button = button("Видалити…", self.delete_chapters)
        self.delete_button.setEnabled(False)
        layout.addLayout(row(self.selection_note, None, self.status_set, button("Змінити статус", self.change_status),
                             self.delete_button,
                             button("Перевірити", lambda: self.goto(self.QA)),
                             button("Вибірка й завдання →", lambda: self.goto(self.PACK), True)))

    def focus_search(self):
        self.goto(self.CHAPTERS)
        self.search.setFocus()
        self.search.selectAll()

    @guard
    def add_range(self):
        numbers = parse_ranges(self.range_input.text(), (c["number"] for c in self.chapter_data))
        self.set_checked(self.checked | numbers)
        self.range_input.clear()

    def add_visible(self):
        t = self.chapters
        self.set_checked(self.checked | {t.item(i, 0).data(ROLE) for i in range(t.rowCount())
                                         if not t.isRowHidden(i)})

    def clear_selection(self):
        self.chapters.clearSelection()
        self.range_input.clear()
        self.set_checked(set())

    def set_checked(self, numbers):
        self.checked = set(numbers)
        t = self.chapters
        blocked = t.blockSignals(True)
        for i in range(t.rowCount()):
            item = t.item(i, 0)
            item.setCheckState(Qt.CheckState.Checked if item.data(ROLE) in self.checked
                               else Qt.CheckState.Unchecked)
        t.blockSignals(blocked)
        self.on_selection()

    def check_chapter(self, item):
        if item.column() != 0:
            return
        n = item.data(ROLE)
        if item.checkState() == Qt.CheckState.Checked:
            self.checked.add(n)
        else:
            self.checked.discard(n)
            if not self.checked:
                self.chapters.clearSelection()
        self.on_selection()

    def selected(self):
        return sorted(self.checked) if self.checked else self.highlighted()

    def highlighted(self):
        return sorted(self.chapters.item(i.row(), 0).data(ROLE)
                      for i in self.chapters.selectionModel().selectedRows()
                      if not self.chapters.isRowHidden(i.row()) and self.chapters.item(i.row(), 0))

    def require_selection(self):
        numbers = self.selected()
        if not numbers:
            raise ValueError("Виберіть один чи кілька рядків на вкладці «Розділи».")
        return numbers

    def populate_chapters(self, selection):
        t = self.chapters
        t.blockSignals(True)
        t.setSortingEnabled(False)
        t.clearSelection()
        t.setRowCount(len(self.chapter_data))
        self.checked.intersection_update(c["number"] for c in self.chapter_data)
        for i, c in enumerate(self.chapter_data):
            item = cell(c["number"], c["number"])
            item.setCheckState(Qt.CheckState.Checked if c["number"] in self.checked else Qt.CheckState.Unchecked)
            t.setItem(i, 0, item)
            t.setItem(i, 1, cell(("⚠ " if c.get("warnings") else "") + (c.get("title") or "Без назви")))
            t.setItem(i, 2, cell(c["status"]))
        t.setSortingEnabled(True)
        if not hasattr(self, "sorted_once"):
            self.sorted_once = True
            t.sortItems(0, Qt.SortOrder.AscendingOrder)
        self.body_matches = None
        if self.find_body.text().strip() and self.pid:
            self.body_matches = set(self.store.search(self.pid, self.find_body.text().strip()))
        self.filter_chapters()
        desired = set(selection)
        if self.checked and desired == self.checked:
            desired = {min(desired)}
        from .ui_qt import QItemSelectionModel
        flags = QItemSelectionModel.SelectionFlag
        first = True
        for i in range(t.rowCount()):
            if t.isRowHidden(i) or t.item(i, 0).data(ROLE) not in desired:
                continue
            if first:
                t.setCurrentCell(i, 0, flags.NoUpdate)
                first = False
            t.selectionModel().select(t.model().index(i, 0), flags.Select | flags.Rows)
        if first:
            for i in range(t.rowCount()):
                if not t.isRowHidden(i):
                    t.setCurrentCell(i, 0)
                    t.selectRow(i)
                    break
        t.blockSignals(False)
        self.on_selection()

    @guard
    def apply_search(self):
        query = self.find_body.text().strip()
        self.body_matches = set(self.store.search(self.pid, query)) if self.pid and query else None
        self.filter_chapters()

    def filter_chapters(self, *_):
        q = self.search.text().strip().casefold()
        status = self.status_filter.currentData()
        t = self.chapters
        blocked = t.blockSignals(True)
        for i in range(t.rowCount()):
            n = t.item(i, 0).data(ROLE)
            visible = ((not q or q in t.item(i, 1).text().casefold() or q == str(n))
                       and (not status or t.item(i, 2).text() == status
                            or (status == "pending" and t.item(i, 2).text() in STATUSES[:4]))
                       and (getattr(self, "body_matches", None) is None or n in self.body_matches))
            t.setRowHidden(i, not visible)
            if not visible:
                for j in range(3):
                    t.item(i, j).setSelected(False)
        t.blockSignals(blocked)
        if not blocked:
            self.on_selection()

    def on_selection(self):
        nums = self.selected()
        t = self.chapters
        hidden = sum(t.isRowHidden(i) and t.item(i, 0).data(ROLE) in self.checked
                     for i in range(t.rowCount())) if self.checked else 0
        mode = "Закріплено" if self.checked else "Виділено"
        self.hidden_note = f" • приховано: {hidden}" if hidden else ""
        self.selection_note.setText(f"{mode}: {len(nums)} із {t.rowCount()}" + self.hidden_note)
        self.delete_button.setEnabled(bool(self.pid and nums))
        self.show_chapter()

    @guard
    def show_chapter(self):
        t = self.chapters
        current = t.item(t.currentRow(), 0)
        nums = self.highlighted()
        n = current.data(ROLE) if current and current.data(ROLE) in nums else (nums[0] if nums else None)
        self.active_chapter = None
        self.paras.setRowCount(0)
        if not n or not self.pid:
            self.chapter_heading.setText("Виберіть розділ" if t.rowCount() else "Імпортуйте оригінал")
            self.chapter_hint.setText("Формати: HTML, TXT, Markdown, JSON, ZIP або папка." if not t.rowCount() else "")
            return
        chapter = self.store.chapter(self.pid, n)
        self.active_chapter = chapter
        self.chapter_heading.setText(f"{n}. {chapter['title']}"[:120])
        self.chapter_hint.setText((f"Версія {chapter['version']} • {len(chapter['paragraphs'])} фрагм.   "
                                   + " · ".join(chapter.get("warnings") or []))[:300])
        self.status_set.setCurrentIndex(self.status_set.findData(chapter["status"]))
        self.paras.setRowCount(len(chapter["paragraphs"]))
        for i, p in enumerate(chapter["paragraphs"]):
            prefix = "" if p["kind"] == "body" else f"〔{KINDS.get(p['kind'], p['kind'])}〕 "
            self.paras.setItem(i, 0, cell(prefix + p["text"], p["id"]))
            self.paras.setItem(i, 1, cell(p.get("translation") or ""))
        self.paras.resizeRowsToContents()
        if self.paras.rowCount():
            self.paras.selectRow(0)

    def copy_id(self):
        i = self.paras.currentRow()
        if i >= 0:
            QApplication.clipboard().setText(self.paras.item(i, 0).data(ROLE))
            self.notify("ID абзацу скопійовано.")

    @guard
    def history(self):
        if self.active_chapter:
            events = self.store.history(self.pid, self.active_chapter["number"])
            view_text(self, "Історія розділу", "\n".join(events) or "Немає подій.")

    @guard
    def edit_source(self):
        if not self.active_chapter:
            return
        c = self.active_chapter
        d = ParagraphDialog(self, c)
        if not execute(d):
            return
        if not confirm(self, "Підтверджуєте перевірку оригіналу? Зміни тексту можуть зробити "
                            "переклади окремих абзаців і раніше створені пакети неактуальними.", "Зберегти"):
            return
        r = d.record
        self.store.edit_chapter(self.pid, c["number"], r["title"], r["paragraphs"], new_number=r["number"])
        if c["number"] in self.checked:
            self.checked.remove(c["number"])
            self.checked.add(r["number"])
        self.refresh([r["number"]])

    @guard
    def edit_text(self):
        i = self.paras.currentRow()
        if not self.active_chapter or i < 0:
            return
        p = self.active_chapter["paragraphs"][i]
        n = self.active_chapter["number"]
        d = QDialog(self)
        d.setWindowTitle(f"Розділ {n}, фрагмент {i+1}")
        d.resize(720, 485)
        layout = QVBoxLayout(d)
        layout.addWidget(label(p["id"], "hint"))
        layout.addWidget(text_box(p["text"], True))
        editor = text_box(p.get("translation"), hint="Український переклад")
        layout.addWidget(editor)
        add_buttons(d, "Зберегти переклад", layout)
        while execute(d):
            try:
                self.store.save_translation(self.pid, n, {p["id"]: editor.toPlainText().strip()})
            except ValueError as exc:
                report(d, exc)
                continue
            self.refresh([n])
            self.paras.selectRow(i)
            break

    @guard
    def change_status(self):
        nums = self.require_selection()
        status = self.status_set.currentData()
        if not confirm(self, f"Змінити статус {len(nums)} розд. ({numbers_text(nums)[:180]}) на «{status}»? "
                       "Статус «Перевірений» означає вашу особисту змістову перевірку. "
                       "Зміна статусу нічого не публікує.", "Підтвердити"):
            return
        failed = []
        for n in nums:
            try:
                self.store.set_status(self.pid, n, status)
            except ValueError as e:
                failed.append(f"№ {n}: {e}")
        self.refresh(nums)
        if failed:
            view_text(self, "Не вдалося змінити окремі статуси", "\n".join(failed))
        else:
            self.notify("Статуси оновлено.")

    @guard
    def delete_chapters(self):
        nums = self.require_selection()
        preview = numbers_text(nums)
        if len(preview) > 160:
            preview = preview[:157] + "…"
        if not confirm(self, f"Видалити {len(nums)} розд. ({preview}){self.hidden_note}?\n\n"
                         "З робочої бази зникнуть оригінал, переклад та історія цих розділів. "
                         "Пакети з ними більше не імпортуватимуться; пов’язані знання потребуватимуть "
                         "перевірки. Вихідні файли не зміняться. Спочатку буде створено локальну копію "
                         "всієї бібліотеки.", "Видалити"):
            return
        folder = self.store.path.absolute().parent / "backups"
        folder.mkdir(mode=0o700, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        path = folder / f"before-delete-{stamp}-{uuid4().hex[:8]}.sqlite3"
        result = self.store.delete_chapters(self.pid, nums, backup_path=path)
        self.checked.difference_update(nums)
        self.invalidate_preview()
        if self.last_packet is not None:
            packet_nums = json.loads(self.last_packet["manifest.json"])["chapters"]
            if set(nums).intersection(map(int, packet_nums)):
                self.last_packet = None
                self.mark_button.setEnabled(False)
                self.package_log.setPlainText("Попередній пакет містив видалені розділи. Створіть новий.")
        self.refresh([])
        note = ("\nПідтвердьте вік заново: видалено джерело вікових відомостей."
                if result["age_reset"] else "")
        self.export_log.setPlainText(f"Копія перед видаленням: {path}")
        view_text(self, "Розділи видалено",
                  f"Видалено: {result['deleted']}. Недійсних пакетів: {result['packages']}. "
                  f"Знань на повторну перевірку: {result['facts']}.{note}\n\n"
                  f"Резервна копія: {path}\n"
                  "Щоб відновити копію окремо від поточної бібліотеки: "
                  "«Експорт і копії → Відновити в нову базу…».")

    @guard
    def import_files(self, folder=False):
        if not self.pid or self.reader:
            return self.notify("Спочатку створіть проєкт або зачекайте завершення імпорту.")
        if folder:
            path = QFileDialog.getExistingDirectory(self, "Папка з оригіналами")
        else:
            path, _ = QFileDialog.getOpenFileName(
                self, "Відкрити оригінал", "", "Матеріали (*.html *.htm *.xhtml *.zip *.txt *.md *.markdown *.json);;Усі файли (*)")
        if not path:
            return
        self.start_import(Path(path))

    @guard
    def import_url(self):
        if not self.pid or self.reader:
            return self.notify("Спочатку створіть проєкт або зачекайте завершення імпорту.")
        url, accepted = QInputDialog.getText(
            self, "Імпорт із посилання",
            "Вставте HTTPS-посилання на один відкритий розділ.\n"
            "Використовуйте лише сайти, які дозволяють таке завантаження. Narō та Nocturne: локальний HTML.")
        if accepted and url.strip():
            self.start_import(url.strip(), online=True)

    def start_import(self, source, *, online=False):
        self.reader = Reader(source, self, online=online)
        self.reader.finished.connect(self.review_sources)
        self.centralWidget().setEnabled(False)
        for shortcut in self.shortcuts:
            shortcut.setEnabled(False)
        self.statusBar().showMessage("Отримання HTTPS і розбір HTML…" if online else "Локальне читання та очищення…")
        self.reader.start()

    @guard
    def review_sources(self):
        self.centralWidget().setEnabled(True)
        for shortcut in self.shortcuts:
            shortcut.setEnabled(True)
        reader, self.reader = self.reader, None
        reader.deleteLater()
        self.statusBar().clearMessage()
        if reader.error:
            return report(self, reader.error)
        if not reader.records:
            return report(self, "Не знайдено джерел підтримуваного формату.")
        d = SourcesDialog(self, reader.records)
        while execute(d):
            try:
                result = self.store.import_chapters(self.pid, d.selection)
            except ValueError as exc:
                report(d, exc)
                continue
            self.search.clear()
            self.find_body.clear()
            self.status_filter.setCurrentIndex(0)
            self.refresh(result["added"][:1])
            self.goto(self.CHAPTERS)
            lines = [f"Додано: {len(result['added'])}", "Пропущені номери: " +
                    (numbers_text(result["missing"]) or "немає"),
                    f"Дублікатів: {len(result['duplicates'])}", *map(str, result["duplicates"]),
                    *map(str, result["warnings"])]
            view_text(self, "Результат імпорту", "\n".join(lines))
            break

    def package_page(self):
        layout = self.page("Вибірка й завдання")
        layout.addWidget(label("Вибрані розділи", "heading"))
        self.pack_selection = label("")
        layout.addWidget(self.pack_selection)
        layout.addLayout(row(button("Змінити вибір", lambda: self.goto(self.CHAPTERS)),
                             button("Зберегти оригінал у TXT…", self.save_selection),
                             label("Без ШІ, інструкцій і зміни статусів.", "hint"), None))
        layout.addSpacing(6)
        layout.addWidget(label("Або підготувати одне завдання для ШІ", "brand"))
        self.task = options(TASKS, "Виберіть завдання…")
        self.pack_format = options({"zip": "ZIP-архів", "md": "Один Markdown", "dir": "Окремі файли"})
        self.max_chapters = spin(10, 1, 100000)
        self.max_chars = spin(100000, 1, 100000000)
        self.max_tokens = spin(40000, 1, 100000000)
        layout.addLayout(row(label("Завдання"), self.task, label("Формат"), self.pack_format,
                             None, button("Стиль і промпти", lambda: self.edit_project(2))))
        layout.addLayout(row(label("Ліміти  •  розділи"), self.max_chapters, label("символи"), self.max_chars,
                             label("≈ токени"), self.max_tokens, None))
        self.access_note = label("", "hint")
        layout.addWidget(self.access_note)
        self.mark_button = button("Позначити як переданий", self.mark_sent)
        self.mark_button.setEnabled(False)
        self.create_packet = button("Створити пакет…", self.make_package, True)
        self.create_packet.setEnabled(False)
        self.task.currentIndexChanged.connect(lambda _: self.create_packet.setEnabled(bool(self.task.currentData())))
        layout.addLayout(row(button("Вік і права", lambda: self.edit_project(1)), None, self.mark_button,
                             self.create_packet))
        self.package_log = text_box(readonly=True, hint="Тут з’являться шлях, склад пакета й інструкції.")
        layout.addWidget(self.package_log)
        layout.addWidget(label("Файли залишаються на комп’ютері. Завантажуйте пакет у вибраний чат "
                               "самостійно, лише якщо маєте право передавати матеріали.", "hint"))

    @guard
    def save_selection(self):
        numbers = self.require_selection()
        path = get_target(self, "Зберегти оригінал", f"original-{numbers[0]}-{numbers[-1]}", "txt")
        if path is not None:
            text = self.store.selection_text(self.pid, numbers)
            new_file(path, lambda target: target.write_text(text, encoding="utf-8"))
            self.last_packet = None
            self.mark_button.setEnabled(False)
            self.package_log.setPlainText(f"Оригінал: {path}\nРозділи: {numbers_text(numbers)}")
            self.notify("Вибірку збережено локально. Завдання не створено.")

    @guard
    def make_package(self):
        numbers = self.require_selection()
        task, fmt = self.task.currentData(), self.pack_format.currentData()
        if not task:
            raise ValueError("Спершу виберіть завдання для всього пакета.")
        if fmt == "dir":
            path = QFileDialog.getExistingDirectory(self, "Виберіть порожню папку")
            if not path:
                return
            path = Path(path)
        else:
            path = get_target(self, "Зберегти завдання", f"{task}-{numbers[0]}-{numbers[-1]}", fmt)
            if not path:
                return
        files = self.store.build_package(self.pid, numbers, task, max_chapters=self.max_chapters.value(),
                                         max_chars=self.max_chars.value(), max_tokens=self.max_tokens.value())
        write_package(files, path, fmt)
        self.package_log.setPlainText(f"Збережено: {path}\n\n" + "  ·  ".join(files) +
                                      "\n\n" + files["instructions.md"])
        self.last_packet = files
        self.mark_button.setEnabled(task in ("translate", "fix", "edit"))
        self.notify("Пакет записано. Передайте його вручну, а результат відкрийте у «Відповідях».")

    @guard
    def mark_sent(self):
        if self.last_packet is None:
            return
        manifest = json.loads(self.last_packet["manifest.json"])
        numbers = [int(n) for n in manifest["chapters"]]
        if not confirm(self, "Пакет розділів " + numbers_text(numbers) +
                       " уже передано в чат вручну? Програма нічого не надсилатиме.", "Так, передано"):
            return
        self.store.mark_sent(self.pid, self.last_packet)
        self.mark_button.setEnabled(False)
        self.refresh()
        self.notify("Передавання позначено.")

    def responses_page(self):
        layout = self.page("Відповіді")
        layout.addWidget(label("Результат від мовної моделі", "heading"))
        layout.addLayout(row(button("Відкрити JSON або ZIP…", self.open_response),
                             button("Очистити", self.clear_response),
                             button("Скасувати останній імпорт ШІ", self.undo), None))
        split = QSplitter(Qt.Orientation.Horizontal)
        self.response_editor = text_box(hint="Або вставте сюди JSON, без огорож Markdown…")
        self.response_editor.textChanged.connect(self.invalidate_preview)
        self.response_preview = text_box(readonly=True, hint="Перевірка схеми, змін і суперечностей…")
        split.addWidget(self.response_editor)
        split.addWidget(self.response_preview)
        layout.addWidget(split, 1)
        self.apply_button = button("Застосувати перевірену відповідь", self.apply_response, True)
        self.apply_button.setEnabled(False)
        layout.addLayout(row(button("Перевірити й порівняти", self.preview_response), None, self.apply_button))
        layout.addWidget(label("Нові факти потрапляють на розгляд у «Знання». Вони не замінюють "
                               "затверджені дані без окремої згоди.", "hint"))

    def invalidate_preview(self):
        self.loaded_response = None
        self.apply_button.setEnabled(False)
        self.response_preview.clear()

    def clear_response(self):
        self.response_editor.clear()
        self.invalidate_preview()

    @guard
    def open_response(self):
        if not self.pid:
            return self.notify("Спочатку відкрийте твір.")
        path, _ = QFileDialog.getOpenFileName(self, "Результат ШІ", "", "Результати (*.json *.zip)")
        if not path:
            return
        data = response_data(Path(path))
        self.goto(self.RESPONSE)
        self.response_editor.setPlainText(pretty(data))
        self.preview_response()

    @guard
    def preview_response(self):
        self.invalidate_preview()
        data = response_data(self.response_editor.toPlainText())
        preview = self.store.preview(self.pid, data)
        lines = []
        if preview["duplicate"]:
            lines.append("Цю відповідь уже застосовано.")
        if preview["warnings"]:
            lines += ["ЗАУВАЖЕННЯ", *map(str, preview["warnings"]), ""]
        lines += ["ЗМІНИ", *map(str, preview["changes"])]
        self.response_preview.setPlainText("\n".join(lines))
        self.loaded_response = data
        self.apply_button.setEnabled(not preview["duplicate"])

    @guard
    def apply_response(self):
        if self.loaded_response is None or not self.apply_button.isEnabled():
            return
        if not confirm(self, "Внести переглянуту відповідь у поточний твір? "
                       "Факти залишаться на розгляді.", "Застосувати"):
            return
        self.store.apply(self.pid, self.loaded_response)
        self.invalidate_preview()
        self.response_preview.setPlainText("Зміни збережено. Перевірте «Знання» та «Перевірка».")
        self.refresh()
        self.notify("Відповідь імпортовано.")

    @guard
    def undo(self):
        if not confirm(self, "Скасувати останній застосований імпорт результатів ШІ для цього твору?",
                       "Скасувати імпорт"):
            return
        self.store.undo(self.pid)
        self.invalidate_preview()
        self.refresh()
        self.notify("Імпорт скасовано.")

    def knowledge_page(self):
        layout = self.page("Знання")
        self.k_search = QLineEdit()
        self.k_search.setPlaceholderText("Ім’я, варіант, термін або деталь")
        self.k_category = options(CATEGORIES, "Усі категорії")
        self.k_filter = options({"pending": "На розгляді", "approved": "Затверджені",
                                 "conflict": "Суперечності"}, "Усі записи")
        layout.addLayout(row(self.k_search, self.k_category, self.k_filter,
                             button("Історія змін", self.facts_history)))
        self.k_search.textChanged.connect(self.filter_knowledge)
        self.k_category.currentIndexChanged.connect(self.filter_knowledge)
        self.k_filter.currentIndexChanged.connect(self.filter_knowledge)
        split = QSplitter(Qt.Orientation.Horizontal)
        self.facts = table(["№", "Оригінал", "Категорія", "Стан"])
        for j, width in [(0, 60), (2, 148), (3, 136)]:
            self.facts.setColumnWidth(j, width)
        self.facts.itemSelectionChanged.connect(self.inspect_fact)
        self.fact_text = text_box(readonly=True, hint="Оберіть запис, щоб прочитати деталі та докази.")
        split.addWidget(self.facts)
        split.addWidget(self.fact_text)
        split.setSizes([550, 510])
        layout.addWidget(split, 1)
        self.approve_button = button("Затвердити", lambda: self.decide(True), True)
        self.reject_button = button("Відхилити", lambda: self.decide(False))
        layout.addLayout(row(button("До розділу", self.goto_fact_chapter), None,
                             self.reject_button, self.approve_button))
        layout.addWidget(label("Для хронології виберіть категорію «Хронологія» та сортуйте за номером. "
                               "Вік у картці твору підтверджується окремо.", "hint"))

    def load_knowledge(self):
        self.fact_data = self.store.knowledge(self.pid)
        self.filter_knowledge()

    def filter_knowledge(self, *_):
        selected = self.current_fact()
        keep = selected.get("id") if selected else None
        category, state = self.k_category.currentData(), self.k_filter.currentData()
        q = self.k_search.text().strip().casefold()
        t = self.facts
        t.blockSignals(True)
        t.setSortingEnabled(False)
        t.setRowCount(0)
        for item in getattr(self, "fact_data", []):
            if category and category != item["category"]:
                continue
            if state == "pending" and item["approved"] or state == "approved" and not item["approved"]:
                continue
            if state == "conflict" and not item.get("conflict"):
                continue
            if q and q not in pretty(item).casefold():
                continue
            i = t.rowCount()
            t.insertRow(i)
            status = ("Затверджено" if item["approved"] else
                      "Суперечність" if item.get("conflict") else "На розгляді")
            for j, value in enumerate((item["chapter"], item["original"],
                                       CATEGORIES.get(item["category"], item["category"]), status)):
                t.setItem(i, j, cell(value, item if j == 0 else None))
        t.setSortingEnabled(True)
        if not hasattr(self, "k_sorted"):
            self.k_sorted = True
            t.sortItems(0, Qt.SortOrder.AscendingOrder)
        if t.rowCount():
            i = next((i for i in range(t.rowCount()) if t.item(i, 0).data(ROLE)["id"] == keep), 0)
            t.selectRow(i)
        t.blockSignals(False)
        self.inspect_fact()

    def current_fact(self):
        item = self.facts.item(self.facts.currentRow(), 0)
        return item.data(ROLE) if item else None

    @guard
    def inspect_fact(self):
        data = self.current_fact()
        self.fact_text.clear()
        self.approve_button.setEnabled(bool(data and not data["approved"]))
        self.reject_button.setEnabled(bool(data and not data["approved"]))
        if not data:
            return
        parts = [data["original"], data["uk"], f"Розділ {data['chapter']}   ·   ID: {data['id']}",
                 "Варіанти: " + (", ".join(data.get("aliases", [])) or "—"),
                 "", "Деталі:", pretty(data.get("details", {}))]
        if not data["approved"]:
            previous = [f for f in self.fact_data if f["approved"] and f["category"] == data["category"]
                        and f["original"] == data["original"]]
            if previous:
                parts.extend(["", "Уже затверджено:", *[pretty(f) for f in previous]])
        parts += ["", "Підтвердження:"]
        if data.get("evidence"):
            try:
                chapter = self.store.chapter(self.pid, data["chapter"])
                lookup = {p["id"]: p["text"] for p in chapter["paragraphs"]}
            except ValueError:
                lookup = {}
            for evidence_id in data["evidence"]:
                parts += [evidence_id, lookup.get(evidence_id, "Перевірте ID вручну."), ""]
        else:
            parts.append("Не вказано абзаців-доказів. Перевірте вручну.")
        self.fact_text.setPlainText("\n".join(parts))

    @guard
    def decide(self, approve):
        f = self.current_fact()
        if not f or f["approved"]:
            return
        title = "Затвердити" if approve else "Відхилити"
        warning = "Є суперечність з попередніми даними. " if f.get("conflict") else ""
        if not confirm(self, warning + f"{title} запис «{f['original'][:120]}» для розділу {f['chapter']}?", title):
            return
        action = self.store.approve if approve else self.store.reject
        action(self.pid, f["id"])
        self.refresh()
        self.notify("Рішення збережено.")

    def goto_fact_chapter(self):
        fact = self.current_fact()
        if fact:
            self.search.clear()
            self.find_body.clear()
            self.status_filter.setCurrentIndex(0)
            self.populate_chapters([fact["chapter"]])
            self.goto(self.CHAPTERS)

    @guard
    def facts_history(self):
        view_text(self, "Історія знань і допуску", "\n".join(self.store.facts_history(self.pid)) or "Немає подій.")

    def qa_page(self):
        layout = self.page("Перевірка")
        layout.addWidget(label("Контроль якості", "heading"))
        self.qa_selection = label("")
        layout.addWidget(self.qa_selection)
        layout.addLayout(row(button("Змінити вибір", lambda: self.goto(self.CHAPTERS)),
                             button("Виконати перевірку", self.run_qa, True), None,
                             button("Пакет виправлень", self.fix_packet)))
        self.qa_report = text_box(readonly=True, hint="Виберіть розділи та виконайте структурну перевірку.")
        layout.addWidget(self.qa_report)
        layout.addWidget(label("Відсутність автоматичних зауважень не гарантує правильності перекладу. "
                               "Зміст перевіряє редактор або модель у завданні «Порівняння з оригіналом».", "hint"))

    @guard
    def run_qa(self):
        lines = []
        for n in self.require_selection():
            issues = self.store.qa(self.pid, n)
            lines.append(f"РОЗДІЛ {n}   ·   Зауважень: {len(issues)}")
            for item in issues:
                level = "Помилка" if item["severity"] == "error" else "Увага"
                lines.append(f"  {level}  ·  {item['message']}  ·  {item['id']}")
            lines.append("")
        self.qa_report.setPlainText("\n".join(lines))

    def fix_packet(self):
        self.task.setCurrentIndex(self.task.findData("fix"))
        self.goto(self.PACK)

    def output_page(self):
        layout = self.page("Експорт і копії")
        layout.addWidget(label("Експорт перекладу", "heading"))
        self.export_selection = label("")
        layout.addWidget(self.export_selection)
        self.export_format = options({"md": "Markdown", "txt": "Текст", "html": "HTML", "json": "JSON"})
        layout.addLayout(row(self.export_format, button("Змінити вибір", lambda: self.goto(self.CHAPTERS)),
                             button("Експортувати вибрані…", self.export, True), None))
        layout.addWidget(label("Спершу перегляньте текст і встановіть статус «Перевірений» у «Розділах». "
                               "Експорт створює локальний файл, а не публікацію.", "hint"))
        layout.addSpacing(12)
        layout.addWidget(label("Резервне копіювання", "heading"))
        layout.addWidget(label("Копія охоплює всю бібліотеку, включно з іншими творами, перекладами та історією. "
                               "Зберігайте її приватно. Вихідні файли й уже вивантажені пакети зберігайте окремо.", "hint"))
        layout.addLayout(row(button("Зберегти копію…", self.backup), button("Відновити в нову базу…", self.restore),
                             None))
        self.export_log = text_box(readonly=True)
        layout.addWidget(self.export_log)

    @guard
    def export(self):
        numbers = self.require_selection()
        fmt = self.export_format.currentData()
        path = get_target(self, "Експорт перекладу", f"translation-{numbers[0]}-{numbers[-1]}", fmt)
        if path:
            self.store.export(self.pid, numbers, path, fmt)
            self.export_log.setPlainText(f"Експортовано: {path}\nРозділи: {numbers_text(numbers)}")
            self.notify("Переклад експортовано.")

    @guard
    def backup(self):
        path = get_target(self, "Створити резервну копію всієї бібліотеки", "library-backup", "sqlite3")
        if path:
            self.store.backup(path)
            self.goto(self.OUTPUT)
            self.export_log.setPlainText(f"Копію бібліотеки створено: {path}")
            self.notify("Бібліотеку скопійовано.")

    @guard
    def restore(self):
        file, _ = QFileDialog.getOpenFileName(self, "Виберіть резервну копію", "",
                                              "SQLite (*.sqlite3 *.sqlite *.db);;Усі файли (*)")
        if not file:
            return
        path = get_target(self, "Куди зберегти відновлену бібліотеку?", "restored-library", "sqlite3")
        if not path:
            return
        Store.restore(Path(file), path)
        if confirm(self, f"Відновлено в {path}. Відкрити цю бібліотеку на поточний сеанс? "
                         "Попередня база залишиться на місці.", "Відкрити"):
            recovered = Store(path)
            old = self.store
            self.store = recovered
            old.close()
            self.setWindowTitle(f"Novel Translator · {path}")
            self.reload_projects()
            self.goto(self.LIBRARY)
        import shlex
        view_text(self, "Бібліотеку відновлено",
                  f"Для повторного відкриття відновленої бази:\nnovel-translator --db {shlex.quote(str(path))}")

    @guard
    def tab_changed(self, index):
        if not self.pid:
            return
        nums = self.selected()
        summary = f"Вибрано: {len(nums)}{self.hidden_note}   •   Розділи: {numbers_text(nums) or '—'}"
        if len(summary) > 260:
            summary = summary[:257] + "…"
        self.pack_selection.setText(summary)
        self.export_selection.setText(summary[:260])
        self.qa_selection.setText(summary[:260])
        if index == self.PACK:
            reasons = self.store.eligibility(self.pid, nums[0]) if nums else []
            self.access_note.setText("Переклад, редагування й порівняння: " +
                                    ("; ".join(reasons) if reasons else
                                     "допуск перевіряється для кожного розділу під час формування."))
        if index == self.QA:
            self.qa_report.clear()
            if nums:
                self.run_qa()
        if index == self.KNOWLEDGE:
            self.load_knowledge()

    def closeEvent(self, event):
        if self.reader is not None:
            event.ignore()
            self.notify("Зачекайте завершення читання джерела.")
            return
        super().closeEvent(event)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Локальна бібліотека перекладів")
    parser.add_argument("--db", type=Path, help="Шлях до бази даних SQLite")
    parser.add_argument("--smoke-test", action="store_true", help="Відкрити вікно та вийти без роботи з основною базою")
    args = parser.parse_args(argv)
    if args.smoke_test:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([sys.argv[0]])
    app.setApplicationName("Novel Translator")
    root = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    path = args.db or (":memory:" if args.smoke_test else root / "novel-translator/library.sqlite3")
    try:
        store = Store(path)
    except Exception as exc:
        if args.smoke_test:
            raise
        report(None, f"Не вдалося відкрити базу {path}: {exc}")
        return 1
    win = None
    try:
        win = Window(store)
        win.show()
        if args.smoke_test:
            QTimer.singleShot(120, app.quit)
        return execute(app)
    finally:
        (win.store if win is not None else store).close()


if __name__ == "__main__":
    raise SystemExit(main())
