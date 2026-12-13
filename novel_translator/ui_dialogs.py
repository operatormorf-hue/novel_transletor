"""Ukrainian Qt views. All imported text is displayed as plain text, never HTML."""
from __future__ import annotations

from copy import deepcopy
from functools import wraps
from html import escape

from .ui_qt import Qt, execute
from .ui_qt import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
    QFormLayout, QHBoxLayout, QHeaderView, QInputDialog, QLabel,
    QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QSpinBox,
    QTabWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from .engine import TASKS

ROLE = Qt.ItemDataRole.UserRole
CHECKED = Qt.CheckState.Checked
KINDS = {"body": "Текст", "note": "Примітка", "scene": "Межа сцен"}


def label(text, name=""):
    w = QLabel()
    w.setTextFormat(Qt.TextFormat.PlainText)
    w.setText(str(text))
    w.setWordWrap(True)
    w.setObjectName(name)
    w.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return w


def report(parent, text, title="Не вдалося виконати дію"):
    box = QMessageBox(parent)
    box.setWindowTitle(title)
    box.setTextFormat(Qt.TextFormat.PlainText)
    box.setText(str(text)[:3000])
    box.setIcon(QMessageBox.Icon.Warning)
    execute(box)


def confirm(parent, text, action="Підтвердити"):
    box = QMessageBox(parent)
    box.setWindowTitle("Novel Translator")
    box.setTextFormat(Qt.TextFormat.PlainText)
    box.setText(text)
    ok = box.addButton(action, QMessageBox.ButtonRole.AcceptRole)
    no = box.addButton("Скасувати", QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(no)
    execute(box)
    return box.clickedButton() == ok


def guard(fn):
    """Keep validation errors in Qt dialogs rather than leaking out of signals."""
    @wraps(fn)
    def run(self, *args, **kwargs):
        try:
            return fn(self, *args, **kwargs)
        except Exception as exc:
            report(self, str(exc) or type(exc).__name__)
    return run


def button(title, action, primary=False):
    w = QPushButton(title)
    w.setAutoDefault(False)
    if primary:
        w.setObjectName("primary")
    w.clicked.connect(lambda _checked=False: action())
    return w


def row(*items):
    layout = QHBoxLayout()
    for item in items:
        if item is None:
            layout.addStretch()
        else:
            layout.addWidget(item)
    return layout


def text_box(text="", readonly=False, hint=""):
    w = QPlainTextEdit()
    w.setReadOnly(readonly)
    w.setPlaceholderText(hint)
    w.setPlainText(str(text or ""))
    return w


def spin(value=1, minimum=1, maximum=10000000):
    w = QSpinBox()
    w.setRange(minimum, maximum)
    w.setValue(int(value or minimum))
    return w


def table(columns, stretch=1, multi=False):
    w = QTableWidget(0, len(columns))
    w.setHorizontalHeaderLabels(columns)
    w.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    w.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection if multi
                       else QAbstractItemView.SelectionMode.SingleSelection)
    w.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    w.setShowGrid(False)
    w.verticalHeader().hide()
    w.verticalHeader().setDefaultSectionSize(34)
    w.horizontalHeader().setSectionResizeMode(stretch, QHeaderView.ResizeMode.Stretch)
    w.setAlternatingRowColors(True)
    return w


def cell(text, data=None):
    item = QTableWidgetItem()
    if isinstance(text, int):
        item.setData(Qt.ItemDataRole.DisplayRole, text)
    else:
        item.setText(str(text or ""))
    if data is not None:
        item.setData(ROLE, data)
    if text:
        item.setToolTip("<qt>" + escape(str(text)[:450]) + "</qt>")
    return item


def add_buttons(dialog, accept_text, layout, accept_fn=None):
    buttons = QDialogButtonBox()
    ok = buttons.addButton(accept_text, QDialogButtonBox.ButtonRole.AcceptRole)
    ok.setObjectName("primary")
    buttons.addButton("Скасувати", QDialogButtonBox.ButtonRole.RejectRole)
    buttons.accepted.connect(accept_fn or dialog.accept)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)


def view_text(parent, title, text):
    dialog = QDialog(parent)
    dialog.setWindowTitle(title)
    dialog.resize(800, 570)
    layout = QVBoxLayout(dialog)
    layout.addWidget(text_box(text, True))
    layout.addWidget(button("Закрити", dialog.accept))
    execute(dialog)


class ProjectDialog(QDialog):
    def __init__(self, parent, project=None):
        super().__init__(parent)
        self.resize(740, 590)
        self.setWindowTitle("Картка твору" if project else "Новий твір")
        data = project or {}
        layout = QVBoxLayout(self)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs)
        info = QWidget()
        self.tabs.addTab(info, "Про твір")
        form = QFormLayout(info)
        self.fields = {}
        for key, title in (
            ("title", "Українська назва *"), ("original_title", "Оригінальна назва"),
            ("author", "Автор"), ("code", "N-код або інший ID"),
            ("source_url", "Першоджерело"), ("annotation", "Анотація"),
            ("genres", "Жанри"), ("total", "Кількість розділів"),
            ("finished", "Стан твору"), ("translations", "Наявні переклади"),
        ):
            if key == "total":
                widget = spin(data.get(key, 0), 0)
                widget.setSpecialValueText("Невідомо")
            elif key in ("annotation", "translations"):
                widget = text_box(data.get(key, ""))
                widget.setMinimumHeight(52)
                widget.setMaximumHeight(100)
            else:
                widget = QLineEdit(str(data.get(key) or ""))
            self.fields[key] = widget
            form.addRow(title, widget)
        access = QWidget()
        self.tabs.addTab(access, "Вік і права")
        rights = QVBoxLayout(access)
        rights.addWidget(label(
            "Зафіксуйте фактичний вік, вік тіла після переродження та вік на час подій "
            "для головних персонажів і всіх учасників романтичних та інтимних ліній. "
            "Зовнішність, професія, жанр або R18 не підтверджують вік.", "hint"))
        for key, title, evidence, hint in (
            ("age_ok", "Повноліття всіх зазначених осіб підтверджено", "age_evidence",
             "Хто, у якій сцені, скільки років, джерело: розділ і ID абзацу або документ…"),
            ("rights_ok", "Є дозвіл або інша законна підстава для перекладу", "rights_evidence",
             "Правовласник, обсяг дозволу, дата й джерело. Укажіть умови відкритої публікації окремо…"),
            ("publish_ok", "Окремо підтверджено право на відкриту публікацію", None, None),
        ):
            check = QCheckBox(title)
            check.setChecked(bool(data.get(key)))
            rights.addWidget(check)
            self.fields[key] = check
            if evidence:
                field = text_box(data.get(evidence), hint=hint)
                self.fields[evidence] = field
                rights.addWidget(field)
        rights.addWidget(label("Підтвердження ручні. Нічого не надсилається в мережу.", "hint"))
        self.fields["style"] = text_box(data.get("style"), hint="Звертання, транслітерація, пунктуація, тон…")
        self.tabs.addTab(self.fields["style"], "Стиль")
        prompts = QWidget()
        self.tabs.addTab(prompts, "Промпти")
        p_layout = QVBoxLayout(prompts)
        p_layout.addWidget(label("Додаткові вказівки для кожного типу завдання. "
                                 "Порожнє поле залишає базові інструкції програми.", "hint"))
        self.prompts = {}
        from .ui_qt import QStackedWidget
        prompt_list = QComboBox()
        pages = QStackedWidget()
        for key, title in TASKS.items():
            field = text_box((data.get("prompts") or {}).get(key, ""))
            self.prompts[key] = field
            prompt_list.addItem(title)
            pages.addWidget(field)
        prompt_list.currentIndexChanged.connect(pages.setCurrentIndex)
        p_layout.addWidget(prompt_list)
        p_layout.addWidget(pages)
        add_buttons(self, "Зберегти" if project else "Створити", layout, self.validate)

    def data(self):
        data = {}
        for name, widget in self.fields.items():
            if isinstance(widget, QCheckBox):
                value = widget.isChecked()
            elif isinstance(widget, QSpinBox):
                value = widget.value()
            elif isinstance(widget, QPlainTextEdit):
                value = widget.toPlainText().strip()
            else:
                value = widget.text().strip()
            data[name] = value
        data["prompts"] = {k: w.toPlainText().strip() for k, w in self.prompts.items()
                           if w.toPlainText().strip()}
        return data

    def validate(self):
        data = self.data()
        if not data["title"]:
            self.tabs.setCurrentIndex(0)
            self.fields["title"].setFocus()
            return report(self, "Укажіть хоча б робочу українську назву.")
        if (data["age_ok"] and not data["age_evidence"]) or (
                data["rights_ok"] and not data["rights_evidence"]):
            self.tabs.setCurrentIndex(1)
            return report(self, "Для кожного підтвердження потрібно вказати джерело.")
        if data["publish_ok"] and not data["rights_ok"]:
            self.tabs.setCurrentIndex(1)
            return report(self, "Спершу підтвердьте право на переклад.")
        self.accept()


class ParagraphDialog(QDialog):
    """Edit a copy of a chapter; unchanged row IDs survive insertions/deletions."""
    def __init__(self, parent, record):
        super().__init__(parent)
        self.setWindowTitle("Результат виділення тексту")
        self.resize(790, 580)
        self.record = deepcopy(record)
        root = QVBoxLayout(self)
        self.number = spin(record.get("number"), 0)
        self.number.setSpecialValueText("Без №")
        self.title = QLineEdit(str(record.get("title") or ""))
        root.addLayout(row(label("№"), self.number, label("Назва"), self.title))
        root.addWidget(label("Зміни стосуються лише локальної копії. Подвійний клік відкриє текст абзацу.", "hint"))
        self.rows = table(["Тип", "Оригінал"])
        self.rows.setColumnWidth(0, 145)
        root.addWidget(self.rows)
        self.rows.doubleClicked.connect(lambda _: self.edit())
        for p in record["paragraphs"]:
            self.insert(p, self.rows.rowCount())
        root.addLayout(row(button("Додати", self.add), button("Змінити", self.edit),
                           button("Вилучити", self.remove), None))
        add_buttons(self, "Застосувати", root, self.validate)

    def insert(self, p, i):
        self.rows.insertRow(i)
        self.rows.setItem(i, 0, cell(KINDS.get(p["kind"], p["kind"]), p))
        self.rows.setItem(i, 1, cell(p["text"]))

    def edit(self, adding=False):
        i = self.rows.currentRow()
        if not adding and i < 0:
            return
        p = {"kind": "body", "text": ""} if adding else self.rows.item(i, 0).data(ROLE)
        dialog = QDialog(self)
        dialog.setWindowTitle("Абзац")
        dialog.resize(600, 360)
        layout = QVBoxLayout(dialog)
        combo = QComboBox()
        for key, title in KINDS.items():
            combo.addItem(title, key)
        combo.setCurrentIndex(max(0, combo.findData(p["kind"])))
        editor = text_box(p["text"])
        layout.addWidget(combo)
        layout.addWidget(editor)
        add_buttons(dialog, "Готово", layout)
        if execute(dialog) != QDialog.DialogCode.Accepted:
            return
        text = editor.toPlainText().strip()
        if not text:
            return report(self, "Порожній абзац не збережено.")
        p.update(kind=combo.currentData(), text=text)
        if adding:
            i = self.rows.rowCount() if i < 0 else i + 1
        else:
            self.rows.removeRow(i)
        self.insert(p, i)
        self.rows.selectRow(i)

    def add(self):
        self.edit(True)

    def remove(self):
        i = self.rows.currentRow()
        if i >= 0 and confirm(self, "Вилучити абзац з робочої копії?", "Вилучити"):
            self.rows.removeRow(i)

    def validate(self):
        if not self.number.value() or not self.rows.rowCount():
            return report(self, "Потрібен номер розділу й принаймні один фрагмент.")
        self.record.update(number=self.number.value(), title=self.title.text().strip(),
                           paragraphs=[self.rows.item(i, 0).data(ROLE) for i in range(self.rows.rowCount())])
        self.accept()


class SourcesDialog(QDialog):
    def __init__(self, parent, records):
        super().__init__(parent)
        self.records = records
        self.resize(930, 590)
        self.setWindowTitle("Перегляд перед імпортом")
        layout = QVBoxLayout(self)
        layout.addWidget(label(
            "Перевірте нумерацію. Сторінки без номера чи тексту спочатку не вибрані. "
            "Відкрийте рядок подвійним кліком, щоб переглянути або виправити текст.", "hint"))
        self.rows = table(["Взяти", "№", "Назва розділу", "Абз.", "Джерело", "Зауваження"], 2)
        for i, width in enumerate([65, 72, 220, 52, 185, 230]):
            self.rows.setColumnWidth(i, width)
        self.rows.setRowCount(len(records))
        for i, record in enumerate(records):
            self.refresh(i, record)
        self.rows.doubleClicked.connect(lambda _: self.edit())
        self.details = text_box(readonly=True)
        self.details.setMaximumHeight(115)
        self.rows.itemSelectionChanged.connect(self.inspect)
        layout.addWidget(self.rows)
        layout.addWidget(self.details)
        layout.addLayout(row(button("Переглянути / змінити", self.edit),
                             button("Пронумерувати без номера…", self.number_missing), None))
        add_buttons(self, "Імпортувати позначені", layout, self.validate)
        if records:
            self.rows.selectRow(0)

    def refresh(self, i, record):
        mark = cell("")
        mark.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable
                      | Qt.ItemFlag.ItemIsSelectable)
        mark.setCheckState(CHECKED if record.get("number") and record["paragraphs"]
                           else Qt.CheckState.Unchecked)
        self.rows.setItem(i, 0, mark)
        for j, value in enumerate((record.get("number") or "?", record["title"],
                                   len(record["paragraphs"]), record["source_name"],
                                   "; ".join(record["warnings"])), 1):
            self.rows.setItem(i, j, cell(value))

    def inspect(self):
        i = self.rows.currentRow()
        if i < 0:
            return
        r = self.records[i]
        self.details.setPlainText("\n".join(s for s in [
            r["source_name"], r.get("work_title"), r["source_url"], *r["warnings"],
            *(p["text"][:380] for p in r["paragraphs"][:3])] if s))

    def edit(self):
        i = self.rows.currentRow()
        if i < 0:
            return
        dialog = ParagraphDialog(self, self.records[i])
        if execute(dialog):
            self.records[i] = dialog.record
            self.refresh(i, dialog.record)
            self.inspect()

    def number_missing(self):
        n, ok = QInputDialog.getInt(self, "Нумерація", "Перший номер (у порядку списку)", 1, 1, 10000000)
        if not ok:
            return
        used = {r["number"] for r in self.records if r["number"]}
        for i, r in enumerate(self.records):
            if r["number"] or not r["paragraphs"]:
                continue
            while n in used:
                n += 1
            r["number"] = n
            self.refresh(i, r)
            n += 1

    def validate(self):
        self.selection = [r for i, r in enumerate(self.records)
                          if self.rows.item(i, 0).checkState() == CHECKED]
        if not self.selection:
            return report(self, "Не вибрано жодного розділу.")
        if any(not r["number"] or not r["paragraphs"] for r in self.selection):
            return report(self, "Виправте або зніміть позначки з рядків без номера чи тексту.")
        self.accept()
