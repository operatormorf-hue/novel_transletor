"""Read-only, offline chapter ingestion. HTML never leaves the local parser.

An HTML adapter receives a scrubbed lxml HTML document and its source URL.
It returns a partial chapter record, or None if the page isn't its dialect.
Add site adapters before the generic fallback in HTML_ADAPTERS.
"""
from __future__ import annotations

import hashlib
import json
import re
import stat
import unicodedata
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, LargeZipFile, ZipFile
from zlib import error as ZlibError

from lxml import etree, html

MiB = 1024 * 1024
MAX_FILE = 24 * MiB
MAX_TOTAL = 512 * MiB
MAX_FILES = 10000
MAX_ARCHIVE = 512 * MiB
EXTENSIONS = {".html", ".htm", ".xhtml", ".txt", ".md", ".markdown", ".json"}
MAX_NUMBER = 9999999
SCENE = re.compile(r"(?:[-*#~_=─━◆◇■□●○★☆※＊＋✦✧❖・…‥×〇]\s*){3,}|[◆◇※❖✦✧]")
CHAPTER = re.compile(r"(?:第\s*|розділ\s*|chapter\s*|episode\s*|ep[._ -]*)(\d{1,7})(?!\d)", re.I)
EPISODE_PATH = re.compile(r"/(n[0-9]+[a-z]+)/(\d{1,7})/?$", re.I)
BLANK = re.compile(r"\s+")
BLOCKS = {"p", "div", "section", "blockquote", "li", "article", "h2", "h3", "h4",
          "h5", "h6", "pre", "dd", "dt", "tr", "aside", "figure", "figcaption"}


def _natural(name):
    return [int(x) if x.isdecimal() and len(x) <= 15 else x.casefold()
            for x in re.split(r"(\d{1,15})", name)]


def _number(value):
    if isinstance(value, str):
        value = unicodedata.normalize("NFKC", value).strip()
        if not re.fullmatch(r"\d{1,7}", value):
            return None
        value = int(value)
    return value if type(value) is int and 1 <= value <= MAX_NUMBER else None


def _filename_number(name):
    stem = unicodedata.normalize("NFKC", PurePosixPath(name).stem)
    match = CHAPTER.search(stem) or re.match(r"^\s*(\d{1,7})(?!\d)", stem)
    if not match:
        match = re.search(r"(?:^|[ _.-])(\d{1,7})$", stem)
    return _number(match[1]) if match else None


def _url(raw):
    try:
        parts = urlsplit(raw.strip())
        if parts.scheme in {"http", "https"} and parts.hostname and not parts.username:
            return raw.strip()
    except ValueError:
        pass
    return ""


def _decode(raw, is_html):
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        if is_html:
            charset = re.search(rb"charset\s*=\s*[\"']?([a-zA-Z0-9_-]+)", raw[:4096], re.I)
            if charset:
                codec = charset[1].lower().replace(b"-", b"_")
                if codec in {b"shift_jis", b"sjis", b"windows_31j", b"cp932"}:
                    return raw.decode("cp932")
                if codec == b"euc_jp":
                    return raw.decode("euc_jp")
        raise ValueError("Непідтримуване кодування. Збережіть копію в UTF-8.") from None


def _source_url(document, source):
    options = document.xpath(
        '//link[contains(concat(" ",normalize-space(@rel)," ")," canonical ")]/@href'
        ' | //meta[@property="og:url"]/@content | //base/@href'
    )
    # SingleFile keeps a source URL in a leading comment even without a canonical link.
    for comment in re.findall(r"<!--(.*?)-->", source[:16384], re.S):
        match = re.search(r"\burl\s*:\s*(https?://[^\s<>]+)", comment, re.I)
        if match:
            options.insert(0, match[1])
    return next((u for value in options if (u := _url(value))), "")


def _class(name):
    return f'contains(concat(" ",normalize-space(@class)," ")," {name} ")'


def _first(doc, *queries):
    for query in queries:
        items = doc.xpath(query)
        if items:
            return items[0]
    return None


def _text(doc, *queries):
    node = _first(doc, *queries)
    if node is None:
        return ""
    value = node if isinstance(node, str) else node.text_content()
    return BLANK.sub(" ", value).strip()


def _clean(doc):
    # Attributes and markup never reach the text fields. Keep tails when removing ads.
    discarded = {"script", "style", "noscript", "iframe", "object", "svg", "template",
                 "canvas", "nav", "form", "button", "audio", "video", "select"}
    noise = {"ads", "ad", "adsbygoogle", "advertisement", "advert", "ad-banner",
             "menu", "navigation", "navbar", "sidebar", "p-novel__pager", "novel_bn",
             "novel_bn2", "c-pager", "p-novel__button", "p-novel__ad", "social-share"}
    for el in list(doc.iter(etree.Element)):
        if el is doc or el.getparent() is None:
            continue
        marks = set(el.get("class", "").lower().split()) | {el.get("id", "").lower()}
        if (el.tag in discarded or marks & noise or "hidden" in el.attrib
                or el.get("role") in {"navigation", "banner", "advertisement"}
                or re.search(r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden)\b",
                             el.get("style", ""), re.I)):
            el.drop_tree()
        elif el.tag in {"rp", "rtc"}:
            el.drop_tree()
        elif el.tag == "rt":
            reading = el.text_content().strip()
            el.clear(keep_tail=True)
            el.text = f"《{reading}》" if reading else ""


def _paragraphs(container, kind="body", *, omit_headings=False):
    """Flatten block elements once; preserve inline text, br, ruby and separators."""
    parts, result = [], []

    def flush():
        text = BLANK.sub(" ", "".join(parts)).strip()
        parts.clear()
        if text:
            result.append({"kind": "scene" if SCENE.fullmatch(text) else kind, "text": text})

    def walk(node):
        if not isinstance(node.tag, str):
            return
        tag = node.tag
        if omit_headings and tag in {"header", "footer", "aside", "h1"}:
            return
        if tag == "hr":
            flush()
            result.append({"kind": "scene", "text": "＊　＊　＊"})
            return
        if tag == "br":
            flush()
            return
        if tag in BLOCKS:
            flush()
        if node.text:
            if tag == "pre":
                for line in node.text.splitlines():
                    parts.append(line)
                    flush()
            else:
                parts.append(node.text)
        for child in node:
            walk(child)
            if child.tail:
                parts.append(child.tail)
        if tag in BLOCKS:
            flush()

    walk(container)
    flush()
    return result


def _narou(doc, url):
    """Shared markup used by Narō and Nocturne (legacy and modern)."""
    host = urlsplit(url).hostname or ""
    path = urlsplit(url).path
    episode = EPISODE_PATH.fullmatch(path)
    preface = _class("p-novel__text--preface")
    postscript = _class("p-novel__text--afterword")
    bodyclass = _class("p-novel__text")
    matched = doc.xpath(
        '//*[@id="novel_honbun" or @id="novel_p" or @id="novel_a"'
        f' or {preface} or {postscript} or {bodyclass} or {_class("js-novel-text")}]'
    )
    if not matched:
        matched = doc.xpath(f'//*[{_class("p-novel__body")}]')
    if not (matched or host in {"ncode.syosetu.com", "novel18.syosetu.com"}
            or doc.xpath('//*[@id="novel_info" or @id="novel_ex" or '
                         f'{_class("p-infotop")} or {_class("p-eplist")}]')):
        return None

    chapter_title = _text(doc, '//*[@id="novel_subtitle"]', f'//*[{_class("novel_subtitle")}]',
                          f'//*[{_class("p-novel__title")}]', '//h1')
    work = _text(doc, '//*[@id="novel_title"]', f'//*[{_class("novel_title")}]',
                 f'//*[{_class("p-novel__work-title")}]',
                 f'//*[{_class("c-announce__box")}]//a[1]',
                 f'//*[{_class("contents1")}]//a[1]')
    if episode:
        basepath = "/" + episode[1] + "/"
        work = _text(doc, f'//a[@href="{basepath}" or @href="https://{host}{basepath}"]') or work
    page_title = _text(doc, "//title", '//meta[@property="og:title"]/@content')
    if not work and chapter_title and page_title.endswith(chapter_title):
        work = page_title[:-len(chapter_title)].rstrip(" -–—|｜")
    if not work and " - " in page_title:
        work = page_title.rsplit(" - ", 1)[0]
    label = _text(doc, '//*[@id="novel_no"]', f'//*[{_class("p-novel__number")}]')
    number = _number(episode[2]) if episode else None
    counters = re.search(r"(\d{1,7})\s*(?:/|／|$)", unicodedata.normalize("NFKC", label))
    warnings = []
    if counters:
        shown = _number(counters[1])
        if number and shown and shown != number:
            warnings.append("Номер в адресі не збігається з лічильником розділу.")
        number = number or shown
    data = dict(title=chapter_title or page_title, work_title=work, number=number,
                paragraphs=[], warnings=warnings)
    if not matched:
        info = ("/infotop/" in path or doc.xpath(
            '//*[@id="novel_info" or @id="novel_ex" or '
            f'{_class("p-infotop")} or {_class("p-eplist")} or {_class("p-novel__summary")}]'))
        if info:
            data.update(work_title=work or chapter_title or page_title, number=None, is_info=True)
            warnings.append("Інформаційна сторінка або зміст, а не розділ.")
        else:
            warnings.append("Не знайдено основний текст Narō / Nocturne. Перевірте файл вручну.")
        return data
    found = set(matched)
    for section in matched:
        if any(parent in found for parent in section.iterancestors()):
            continue
        flags = section.get("class", "").split()
        note = section.get("id") in {"novel_p", "novel_a"} or any(
            item in flags for item in ("p-novel__text--preface", "p-novel__text--afterword"))
        data["paragraphs"].extend(_paragraphs(section, "note" if note else "body"))
    return data


def _generic(doc, url):
    body = _first(doc, '//*[@itemprop="articleBody"]', '//*[@id="chapter-content"]',
                  f'//*[{_class("chapter-content")}]', "//article", "//main", "//body")
    title = _text(doc, '//*[@data-chapter-title]/@data-chapter-title', "//h1", "//title")
    return dict(title=title, work_title=_text(doc, '//*[@data-work-title]/@data-work-title',
                '//meta[@name="work_title"]/@content'),
                number=_number(_text(doc, '//*[@data-chapter-number]/@data-chapter-number')),
                paragraphs=_paragraphs(body, omit_headings=True) if body is not None else [],
                warnings=["Універсальний HTML-адаптер: перевірте межі тексту."])


HTML_ADAPTERS = [_narou, _generic]


def _html(source, fetched_url=""):
    if source.count("<") > 200_000:
        raise ValueError("Забагато елементів HTML. Поділіть документ на частини.")
    parser = html.HTMLParser(no_network=True, remove_comments=True, encoding="utf-8")
    try:
        doc = html.document_fromstring(source.encode("utf-8"), parser=parser)
    except etree.ParserError:
        return {"paragraphs": [], "warnings": ["HTML не вдалося розібрати."]}
    if fetched_url:
        title = (_text(doc, "//title", "//h1") + " " + _text(doc, "//h1")).strip().casefold()
        restricted = doc.xpath(
            "//form[.//input[translate(@type,'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz')='password']]"
            " | //*[@id='challenge-form' or @id='age-verification' or @id='age-gate' or @id='paywall']"
        )
        markers = r"just a moment|access denied|sign in|log in|age verification|verify your age|subscription required|captcha|ログイン|年齢確認|アクセス制限|заходьте в акаунт|підтвердження віку"
        paid = re.search(r"""["']isAccessibleForFree["']\s*:\s*(?:false|["']false["'])""", source, re.I)
        rules = " ".join(doc.xpath('//meta[translate(@name,"ROBOTS","robots")="robots"]/@content'))
        if restricted or re.search(markers, title) or paid:
            raise ValueError("Сторінка вимагає входу, підписки або підтвердження доступу.")
        if re.search(r"\b(noai|noarchive)\b", rules, re.I):
            raise ValueError("Сторінка забороняє збереження або використання для ШІ.")
    url = fetched_url or _source_url(doc, source)
    _clean(doc)
    for adapter in HTML_ADAPTERS:
        item = adapter(doc, url)
        if item is not None:
            item["source_url"] = url
            return item
    raise ValueError("Немає відповідного адаптера HTML.")


def _lines(source, markdown=False):
    result = []
    title = ""
    for line in source.splitlines():
        line = line.strip()
        if not line:
            continue
        if not result and not title and markdown and re.match(r"^#{1,6}\s+", line):
            title = line.lstrip("# ").strip()
            continue
        if not result and not title and CHAPTER.match(unicodedata.normalize("NFKC", line)) and len(line) < 120:
            title = line
            continue
        result.append({"kind": "scene" if SCENE.fullmatch(line) else "body", "text": line})
    return {"paragraphs": result, "title": title}


def _structured(source):
    def unique(pairs):
        obj = {}
        for k, v in pairs:
            if k in obj:
                raise ValueError("Повторюваний ключ JSON.")
            obj[k] = v
        return obj

    def invalid_constant(_value):
        raise ValueError("Число поза форматом JSON.")

    root = json.loads(source, object_pairs_hook=unique, parse_constant=invalid_constant)
    default = root.get("work_title", "") if isinstance(root, dict) else ""
    entries = root.get("chapters", [root]) if isinstance(root, dict) else root
    if not isinstance(entries, list) or not entries or len(entries) > MAX_FILES:
        raise ValueError("Очікується непорожній список розділів JSON.")
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("Розділ JSON має бути об’єктом.")
        if any(not isinstance(entry.get(k, ""), str) for k in ("title", "work_title", "source_url")):
            raise ValueError("Назви та адреса в JSON мають бути рядками.")
        raw = entry.get("paragraphs")
        if raw is None and isinstance(entry.get("text"), str):
            raw = entry["text"].splitlines()
        if not isinstance(raw, list) or not isinstance(default, str):
            raise ValueError("Перевірте work_title і список paragraphs у JSON.")
        pars = []
        for p in raw:
            if isinstance(p, str):
                p = {"text": p}
            if not isinstance(p, dict) or not isinstance(p.get("text"), str):
                raise ValueError("Абзац JSON має містити текст.")
            value = p["text"].strip()
            kind = p.get("kind", "scene" if SCENE.fullmatch(value) else "body")
            if kind not in ("body", "note", "scene"):
                raise ValueError("Невідомий вид абзацу JSON.")
            if value:
                pars.append({"text": value, "kind": kind})
        n = _number(entry.get("number"))
        if entry.get("number") is not None and n is None:
            raise ValueError("Неправильний номер розділу JSON.")
        yield dict(number=n, title=entry.get("title", ""), paragraphs=pars,
                   source_url=_url(entry.get("source_url", "")), work_title=entry.get("work_title", default))


def _parse(name, raw, *, fetched_url="", http_charset=""):
    ext = PurePosixPath(name).suffix.lower()
    is_html = ext in {".html", ".htm", ".xhtml"}
    digest = hashlib.sha256(raw).hexdigest()
    codec = {"shift_jis": "cp932", "shift-jis": "cp932", "sjis": "cp932",
             "windows-31j": "cp932", "cp932": "cp932", "euc-jp": "euc_jp",
             "euc_jp": "euc_jp"}.get(http_charset.lower())
    has_bom = raw.startswith((b"\xef\xbb\xbf", b"\xff\xfe", b"\xfe\xff"))
    source = raw.decode(codec) if codec and not has_bom else _decode(raw, is_html)
    if "\0" in source:
        raise ValueError("Файл містить двійкові дані.")
    if is_html:
        items = [_html(source, fetched_url)]
    elif ext == ".json":
        items = _structured(source)
    else:
        items = [_lines(source, ext in {".md", ".markdown"})]
    for item in items:
        warnings = item.setdefault("warnings", [])
        title = item.get("title") or PurePosixPath(name).stem
        number = _number(item.get("number"))
        if not number and not item.get("is_info", False):
            match = CHAPTER.search(unicodedata.normalize("NFKC", title))
            number = (_number(match[1]) if match else None) or _filename_number(name)
        if number is None:
            warnings.append("Номер розділу не визначено.")
        if not any(p["kind"] == "body" for p in item["paragraphs"]):
            warnings.append("Немає основного тексту. Потрібна ручна перевірка.")
        item.update(source_name=name, number=number, title=title, checksum=digest)
        item.setdefault("source_url", "")
        item.setdefault("work_title", "")
        yield item


def parse_web_html(url, raw, charset=""):
    """Reuse offline extraction after the network boundary validates the response."""
    try:
        record = next(_parse("Вебсторінка.html", raw, fetched_url=url, http_charset=charset))
    except (UnicodeError, etree.Error) as exc:
        raise ValueError("Не вдалося розібрати кодування або HTML вебсторінки.") from exc
    if record.get("is_info") or not any(p["kind"] == "body" for p in record["paragraphs"]):
        raise ValueError("За посиланням не знайдено відкритого тексту розділу. Спробуйте точне посилання або локальний HTML.")
    record["source_name"] = url
    return record


def _zip(path):
    if path.stat().st_size > MAX_ARCHIVE:
        raise ValueError("Завеликий ZIP: розділіть архів на частини.")
    with ZipFile(path) as archive:
        entries = archive.infolist()
        if len(entries) > MAX_FILES:
            raise ValueError("У ZIP забагато елементів.")
        seen = set()
        total = 0
        for entry in sorted(entries, key=lambda e: _natural(e.filename)):
            name = entry.filename.replace("\\", "/")
            relative = PurePosixPath(name)
            mode = entry.external_attr >> 16
            if (relative.is_absolute() or ".." in relative.parts or re.match(r"^[a-z]:", name, re.I)
                    or stat.S_ISLNK(mode) or "\0" in entry.orig_filename):
                raise ValueError("Небезпечний шлях або символічне посилання в ZIP.")
            if entry.is_dir() or relative.suffix.lower() not in EXTENSIONS or "__MACOSX" in relative.parts:
                continue
            if str(relative) in seen:
                raise ValueError("Однакові імена файлів у ZIP.")
            seen.add(str(relative))
            total += entry.file_size
            if entry.compress_type not in {ZIP_STORED, ZIP_DEFLATED}:
                raise ValueError("Використайте ZIP зі звичайним стисненням Deflate або без стиснення.")
            if entry.flag_bits & 1:
                raise ValueError("Зашифровані ZIP не підтримуються.")
            if (entry.file_size > MAX_FILE or total > MAX_TOTAL
                    or entry.file_size > max(MiB, 500 * entry.compress_size)):
                raise ValueError("Перевищено ліміт розпакування ZIP.")
            with archive.open(entry) as stream:
                raw = stream.read(MAX_FILE + 1)
                if len(raw) != entry.file_size or stream.read(1):
                    raise ValueError("Неправильний розмір файлу в ZIP.")
            yield name, raw


def _files(path):
    if path.is_symlink():
        raise ValueError("Виберіть сам файл або папку, а не символічне посилання.")
    if not path.is_dir() and path.suffix.lower() == ".zip":
        yield from _zip(path)
        return
    if path.is_dir():
        files = []
        for child in path.rglob("*"):
            if child.suffix.lower() in EXTENSIONS and not child.is_symlink() and child.is_file():
                files.append(child)
                if len(files) > MAX_FILES:
                    raise ValueError("Забагато файлів у папці.")
        files.sort(key=lambda p: _natural(p.relative_to(path).as_posix()))
    elif path.is_file() and path.suffix.lower() in EXTENSIONS:
        files = [path]
    else:
        raise ValueError("Виберіть папку або наявний HTML, ZIP, TXT, Markdown чи JSON.")
    total = 0
    for child in files:
        size = child.stat().st_size
        total += size
        if size > MAX_FILE or total > MAX_TOTAL:
            raise ValueError("Перевищено ліміт імпорту. Розділіть матеріали на частини.")
        with child.open("rb") as handle:
            raw = handle.read(MAX_FILE + 1)
        if len(raw) != size:
            raise ValueError("Файл змінився під час читання. Повторіть імпорт.")
        yield child.relative_to(path).as_posix() if child != path else child.name, raw


def read_sources(path: Path) -> list[dict]:
    """Read a batch atomically in natural filename order. Never write or fetch."""
    chapters, numbers, fingerprints = [], set(), set()
    previous = None
    name = Path(path).name
    try:
        for name, raw in _files(Path(path)):
            for chapter in _parse(name, raw):
                if len(chapters) >= MAX_FILES:
                    raise ValueError("Забагато розділів за раз.")
                n = chapter["number"]
                warnings = chapter["warnings"]
                if n is not None:
                    if n in numbers:
                        warnings.append(f"Дубль номера розділу {n}.")
                    elif previous is not None and n < previous:
                        warnings.append(f"Порушено порядок: {n} після {previous}.")
                    numbers.add(n)
                    previous = n
                if chapter["paragraphs"]:
                    fingerprint = hashlib.sha256(json.dumps(chapter["paragraphs"], sort_keys=True,
                                                             ensure_ascii=False).encode()).digest()
                    if fingerprint in fingerprints:
                        warnings.append("Дубль тексту розділу.")
                    fingerprints.add(fingerprint)
                chapters.append(chapter)
    except json.JSONDecodeError as error:
        raise ValueError(f"{name}: помилка JSON, рядок {error.lineno}, стовпець {error.colno}.") from error
    except (OSError, BadZipFile, LargeZipFile, EOFError, ZlibError, RuntimeError, etree.Error,
            UnicodeError, OverflowError) as error:
        raise ValueError(f"{name}: файл пошкоджений, недоступний або формат не підтримується.") from error
    except ValueError as error:
        raise ValueError(f"{name}: {error}") from error
    if not chapters:
        raise ValueError("Не знайдено файлів із підтримуваним форматом.")
    previous_by_number = {}
    last = None
    for n in sorted(numbers):
        if last is not None and n > last + 1:
            previous_by_number[n] = f"У цій добірці пропущено розділи {last + 1}–{n - 1}."
        last = n
    for chapter in chapters:
        if chapter["number"] in previous_by_number:
            chapter["warnings"].append(previous_by_number[chapter["number"]])
    return chapters
