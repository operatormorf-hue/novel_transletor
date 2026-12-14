"""SQLite application service; all public writes are atomic. One Store per UI thread."""
import html
import json
import math
import re
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from .engine_protocol import (CATEGORIES, decode_response, instructions, PROTECTED, STATUSES, TASKS,
                              TRANSLATION_TASKS, as_markdown, dumps, new_file,
                              response_data, response_schema, sha, uid, write_package)

DEFAULTS = dict(title='', original_title='', author='', code='', source_url='', annotation='',
                genres='', total=0, finished='', age_ok=False, age_evidence='', rights_ok=False,
                rights_evidence='', publish_ok=False, translations='', style='', prompts={})
MIGRATIONS = [
    """
    CREATE TABLE projects(pid TEXT PRIMARY KEY, data TEXT NOT NULL);
    CREATE TABLE chapters(
        pid TEXT REFERENCES projects, n INTEGER NOT NULL, title TEXT NOT NULL, status TEXT NOT NULL,
        version INTEGER NOT NULL, checksum TEXT NOT NULL, fingerprint TEXT NOT NULL, source_url TEXT,
        source_name TEXT, warnings TEXT NOT NULL, paragraphs TEXT NOT NULL, revision INTEGER NOT NULL,
        PRIMARY KEY(pid,n));
    CREATE INDEX original_hash ON chapters(pid,checksum);
    CREATE INDEX content_hash ON chapters(pid,fingerprint);
    CREATE TABLE transitions(pid TEXT,n INTEGER, stamp TEXT DEFAULT CURRENT_TIMESTAMP, action TEXT,
                             version INTEGER,status TEXT,snapshot TEXT);
    CREATE INDEX by_chapter ON transitions(pid,n);
    CREATE TABLE packages(id TEXT PRIMARY KEY,pid TEXT REFERENCES projects,manifest TEXT);
    CREATE TABLE batches(id TEXT PRIMARY KEY,pid TEXT REFERENCES projects,digest TEXT,prior TEXT,
                         active INTEGER DEFAULT 1,created TEXT DEFAULT CURRENT_TIMESTAMP);
    CREATE UNIQUE INDEX imported_once ON batches(pid,digest) WHERE active=1;
    CREATE TABLE facts(id TEXT PRIMARY KEY,pid TEXT REFERENCES projects,category TEXT,original TEXT,
                       chapter INTEGER, payload TEXT, state TEXT, batch TEXT REFERENCES batches);
    CREATE INDEX fact_key ON facts(pid,category,original,chapter);
    CREATE TABLE events(pid TEXT,stamp TEXT DEFAULT CURRENT_TIMESTAMP,description TEXT);
    CREATE TABLE issues(pid TEXT,n INTEGER,para TEXT,message TEXT,revision INTEGER,batch TEXT);
    CREATE INDEX by_issue ON issues(pid,n,revision);
    """,
    """
    CREATE VIRTUAL TABLE search_idx USING fts5(pid UNINDEXED,n UNINDEXED,body,tokenize="unicode61");
    INSERT INTO search_idx SELECT pid,n,title||char(10)||paragraphs FROM chapters;
    """,
    """
    ALTER TABLE facts ADD COLUMN decision_order INTEGER NOT NULL DEFAULT 0;
    UPDATE facts SET decision_order=rowid WHERE state='approved';
    CREATE INDEX decision_sequence ON facts(decision_order);
    """,
]
APP_ID = 0x4E54524E
MAX_CHAPTER = 10000000


def _number(n):
    if type(n) is not int or not 1 <= n <= MAX_CHAPTER:
        raise ValueError('Потрібен додатний номер розділу до 10 мільйонів.')
    return n


def _fingerprint(paras):
    return sha(dumps([(p['kind'], p['text']) for p in paras]))


def _clean(paras, old=None):
    old = old or {}
    seen, result = set(), []
    for item in paras:
        text, kind = item['text'].strip(), item.get('kind', 'body')
        if not text or kind not in ('body', 'note', 'scene'):
            raise ValueError('Перевірте вид і непорожній текст усіх фрагментів.')
        ident = item.get('id')
        if ident and (ident in seen or ident not in old):
            raise ValueError('Невідомий або повторний ID фрагмента.')
        ident = ident or uid()
        seen.add(ident)
        prev = old.get(ident, {})
        keep = text == prev.get('text') and kind == prev.get('kind')
        result.append(dict(id=ident, kind=kind, text=text,
                           translation=prev.get('translation', '') if keep else ''))
    return result


def _head(row):
    result = dict(row)
    result['number'] = result.pop('n')
    result['warnings'] = json.loads(result['warnings'])
    if 'paragraphs' in result:
        result['paragraphs'] = json.loads(result['paragraphs'])
    return result


def _small(ch):
    return {key: ch[key] for key in ('number', 'title', 'paragraphs')}


def _validate_db(db):
    if (db.execute('PRAGMA application_id').fetchone()[0] != APP_ID or
            not 1 <= db.execute('PRAGMA user_version').fetchone()[0] <= len(MIGRATIONS)):
        raise ValueError('Невідомий або новіший формат бази Novel Translator.')
    if db.execute('PRAGMA quick_check').fetchone()[0] != 'ok' or db.execute('PRAGMA foreign_key_check').fetchone():
        raise ValueError('Пошкоджена база даних.')
    for table in ('projects', 'chapters', 'transitions', 'batches', 'facts', 'packages', 'issues', 'events'):
        db.execute('SELECT 1 FROM ' + table + ' LIMIT 1')


class Store:
    def __init__(self, path):
        self.path = Path(path)
        if str(path) != ':memory:':
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), timeout=5, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        try:
            self.db.execute('PRAGMA foreign_keys=ON')
            self.db.execute('PRAGMA trusted_schema=OFF')
            v = self.db.execute('PRAGMA user_version').fetchone()[0]
            if v or self.db.execute('SELECT 1 FROM sqlite_master LIMIT 1').fetchone():
                _validate_db(self.db)
            for i, script in enumerate(MIGRATIONS[v:], v+1):
                self.db.executescript(f'BEGIN IMMEDIATE;\n{script}\nPRAGMA application_id={APP_ID};'
                                      f'PRAGMA user_version={i}; COMMIT;')
        except Exception:
            self.db.close()
            raise

    def close(self):
        self.db.close()

    @contextmanager
    def _txn(self):
        self.db.execute('BEGIN IMMEDIATE')
        try:
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def _one(self, query, *args):
        row = self.db.execute(query, args).fetchone()
        if row is None:
            raise ValueError('Запис не знайдено у вибраному проєкті.')
        return row

    def _event(self, pid, msg):
        self.db.execute('INSERT INTO events(pid,description) VALUES(?,?)', (pid, msg))

    def facts_history(self, pid):
        return [f"{r[0]} · {r[1]}" for r in self.db.execute(
            'SELECT stamp,description FROM events WHERE pid=? ORDER BY rowid DESC', (pid,))]

    def history(self, pid, n):
        return [f"{r[0]} · v{r[1]} · {r[2]} · {r[3]}" for r in self.db.execute(
            'SELECT stamp,version,status,action FROM transitions WHERE pid=? AND n=? ORDER BY rowid DESC',
            (pid, n))]

    @staticmethod
    def _project_data(data):
        data = {k: data.get(k, v) for k, v in DEFAULTS.items()}
        if not data['title'].strip():
            raise ValueError('Введіть назву твору.')
        if type(data['total']) is not int or not 0 <= data['total'] <= MAX_CHAPTER:
            raise ValueError('Некоректна кількість розділів.')
        for field in ('age_ok', 'rights_ok', 'publish_ok'):
            if type(data[field]) is not bool:
                raise ValueError('Статус допуску має бути логічним значенням.')
        return dumps(data)

    def create_project(self, data):
        pid = uid()
        with self._txn():
            self.db.execute('INSERT INTO projects VALUES (?,?)', (pid, self._project_data(data)))
        return pid

    def project(self, pid):
        return dict(json.loads(self._one('SELECT data FROM projects WHERE pid=?', pid)[0]), id=pid)

    def projects(self):
        return [dict(json.loads(r[1]), id=r[0]) for r in self.db.execute('SELECT * FROM projects ORDER BY rowid')]

    def update_project(self, pid, data):
        with self._txn():
            old = self.project(pid)
            changed = old | data
            self.db.execute('UPDATE projects SET data=? WHERE pid=?', (self._project_data(changed), pid))
            fields = ['age_ok', 'rights_ok', 'age_evidence', 'rights_evidence', 'publish_ok']
            if any(changed[k] != old[k] for k in fields):
                self._event(pid, 'Ручна перевірка допуску: ' + dumps({k: changed[k] for k in fields}))

    def _log(self, pid, ch, action, snapshot=True):
        n = ch['number']
        self.db.execute('INSERT INTO transitions(pid,n,action,version,status,snapshot) VALUES(?,?,?,?,?,?)',
                        (pid, n, action, ch['version'], ch['status'], dumps(ch) if snapshot else None))
        if snapshot:
            if action != 'Імпорт':
                self.db.execute('DELETE FROM search_idx WHERE pid=? AND n=?', (pid, n))
            body = '\n'.join([ch['title']] + [p['text'] + '\n' + p['translation'] for p in ch['paragraphs']])
            self.db.execute('INSERT INTO search_idx(pid,n,body) VALUES(?,?,?)', (pid, n, body))

    def _save(self, pid, ch, action):
        ch['fingerprint'] = _fingerprint(ch['paragraphs'])
        self.db.execute('''UPDATE chapters SET title=?,status=?,version=?,warnings=?,paragraphs=?,
            fingerprint=?,revision=? WHERE pid=? AND n=?''',
            (ch['title'], ch['status'], ch['version'], dumps(ch['warnings']), dumps(ch['paragraphs']),
             ch['fingerprint'], ch['revision'], pid, ch['number']))
        self._log(pid, ch, action)

    def search(self, pid, query):
        if not query.strip():
            return [c['number'] for c in self.list_chapters(pid)]
        # Exact substring fallback is needed for unsegmented Japanese and inflected Ukrainian.
        quoted = '"' + query.replace('"','""') + '"'
        return [int(r[0]) for r in self.db.execute('''SELECT n FROM search_idx
            WHERE pid=? AND search_idx MATCH ? UNION SELECT n FROM search_idx
            WHERE pid=? AND instr(body,?)>0 ORDER BY 1''', (pid, quoted, pid, query))]

    def list_chapters(self, pid):
        return [_head(r) for r in self.db.execute('''SELECT n,title,status,version,checksum,source_url,
            source_name,warnings,revision FROM chapters WHERE pid=? ORDER BY n''', (pid,))]

    def chapter(self, pid, n):
        return _head(self._one('SELECT * FROM chapters WHERE pid=? AND n=?', pid, _number(n)))

    def import_chapters(self, pid, records):
        result = dict(added=[], duplicates=[], warnings=[], missing=[])
        with self._txn():
            project = self.project(pid)
            existing = list(self.db.execute('SELECT n,checksum,fingerprint FROM chapters WHERE pid=?', (pid,)))
            used, hashes, bodies = ({r[i] for r in existing} for i in range(3))
            records = list(records)
            reserved = {r['number'] for r in records if r.get('number') is not None}
            auto = max(used | {0}) + 1
            prev = 0
            for record in records:
                n, name = record.get('number'), record.get('source_name', '')
                warnings = list(record.get('warnings', []))
                if record.get('is_info'):
                    if not project['original_title']:
                        project['original_title'] = record.get('work_title','')
                    if not project['source_url']:
                        project['source_url'] = record.get('source_url','')
                    result['warnings'].append(f'{name}: інформаційна сторінка, не розділ.')
                    continue
                if n is None:
                    while auto in reserved or auto in used:
                        auto += 1
                    n = auto
                    warnings.append('Номер призначено автоматично. Перевірте перед перекладом.')
                _number(n)
                if n < prev:
                    result['warnings'].append(f'Порядок порушено: {prev} → {n}.')
                prev = n
                paras = _clean(record['paragraphs'])
                if not paras:
                    warnings.append('Немає тексту. Вставте його вручну.')
                checksum = record['checksum']
                content = _fingerprint(paras)
                if n in used or (paras and content in bodies):
                    result['duplicates'].append(f'{name}: №{n} — повтор номера або тексту')
                    continue
                used.add(n)
                bodies.add(content)
                if checksum in hashes:
                    result['warnings'].append(f'№{n}: повтор контрольної суми джерела.')
                hashes.add(checksum)
                status = STATUSES[0 if warnings else 1]
                self.db.execute('INSERT INTO chapters VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                                (pid,n,record.get('title') or f'Розділ {n}', status,1,checksum,content,
                                 record.get('source_url',''), name,dumps(warnings),dumps(paras),1))
                self._log(pid, self.chapter(pid,n), 'Імпорт')
                result['added'].append(n)
                result['warnings'].extend(f'№{n}: {w}' for w in warnings)
                for dest, src in [('original_title','work_title'),('source_url','source_url')]:
                    if not project[dest] and record.get(src):
                        project[dest] = record[src]
            self.db.execute('UPDATE projects SET data=? WHERE pid=?', (self._project_data(project),pid))
            last = max(used | {project['total']})
            for k in range(1, last+1):
                if k not in used:
                    result['missing'].append(k)
                    if len(result['missing']) == 10000:
                        result['warnings'].append('Наведено лише перші 10 000 пропусків.')
                        break
        return result

    def delete_chapters(self, pid, numbers, *, backup_path):
        """Remove the exact selection from one work, only after a verified snapshot."""
        chosen = set(map(_number, numbers))
        if not chosen:
            raise ValueError('Виберіть хоча б один розділ.')
        version = self.db.execute('PRAGMA data_version').fetchone()[0]
        chapters = [self.chapter(pid, n) for n in sorted(chosen)]
        removed_ids = {para['id'] for ch in chapters for para in ch['paragraphs']}
        self.backup(backup_path)
        counts = dict(deleted=len(chosen), packages=0, facts=0, age_reset=False)
        with self._txn():
            if self.db.execute('PRAGMA data_version').fetchone()[0] != version:
                raise ValueError('Бібліотека змінилася в іншому вікні. Нічого не видалено; повторіть після перевірки.')
            for row in self.db.execute('SELECT id,manifest FROM packages WHERE pid=?', (pid,)).fetchall():
                if chosen.intersection(map(int, json.loads(row['manifest'])['chapters'])):
                    self.db.execute('DELETE FROM packages WHERE id=? AND pid=?', (row['id'], pid))
                    counts['packages'] += 1
            for row in self.db.execute(
                    "SELECT id,chapter,category,payload FROM facts WHERE pid=? AND state IN ('approved','pending')", (pid,)).fetchall():
                fact = json.loads(row['payload'])
                if row['chapter'] in chosen or removed_ids.intersection(fact.get('evidence', [])):
                    self.db.execute("UPDATE facts SET state='stale' WHERE pid=? AND id=?", (pid, row['id']))
                    counts['facts'] += 1
                    if row['category'] == 'character' and fact.get('details', {}).get('age_scope') in (
                            'main', 'romantic', 'intimate'):
                        counts['age_reset'] = True
            if counts['age_reset']:
                project = self.project(pid)
                project['age_ok'] = False
                self.db.execute('UPDATE projects SET data=? WHERE pid=?', (self._project_data(project), pid))
            deleted_keys = {str(n) for n in chosen}
            for row in self.db.execute('SELECT id,prior FROM batches WHERE pid=?', (pid,)).fetchall():
                prior = json.loads(row['prior'])
                if deleted_keys.intersection(prior):
                    kept = {key: value for key, value in prior.items() if key not in deleted_keys}
                    self.db.execute('UPDATE batches SET prior=? WHERE pid=? AND id=?',
                                    (dumps(kept), pid, row['id']))
            params = [(pid, n) for n in chosen]
            for table in ('search_idx', 'issues', 'transitions', 'chapters'):
                self.db.executemany(f'DELETE FROM {table} WHERE pid=? AND n=?', params)
            self._event(pid, f"Видалено розділи: {', '.join(map(str, sorted(chosen)))}.")
        return counts

    def edit_chapter(self, pid, n, title, paragraphs, new_number=None):
        with self._txn():
            ch = self.chapter(pid,n)
            new_number = n if new_number is None else _number(new_number)
            paras = _clean(paragraphs, {p['id']: p for p in ch['paragraphs']})
            if not paras:
                raise ValueError('Додайте текст розділу.')
            if new_number != n:
                if self.db.execute('SELECT 1 FROM chapters WHERE pid=? AND n=?',(pid,new_number)).fetchone():
                    raise ValueError('Цей номер уже зайнятий.')
                if self.db.execute('SELECT 1 FROM facts WHERE pid=? AND chapter=?',(pid,n)).fetchone():
                    raise ValueError('Не можна змінити номер після внесення фактів.')
                self.db.execute('DELETE FROM search_idx WHERE pid=? AND n=?', (pid,n))
                for table in ('chapters','transitions','issues'):
                    self.db.execute(f'UPDATE {table} SET n=? WHERE pid=? AND n=?',(new_number,pid,n))
            changed = ch['paragraphs'] != paras or ch['title'] != title or n != new_number
            ch.update(number=new_number, title=title, warnings=[], paragraphs=paras,
                      version=ch['version']+int(changed), revision=ch['revision']+1,
                      status=STATUSES[1] if changed or ch['warnings'] else ch['status'])
            if changed:
                self.db.execute("UPDATE facts SET state='stale' WHERE pid=? AND chapter=? AND state IN ('approved','pending')", (pid,n))
                self._event(pid,f'№{n}: перевірте факти після зміни оригіналу; попередні версії в архіві.')
            self._save(pid,ch,'Ручна перевірка оригіналу')

    def eligibility(self, pid, n):
        p, ch = self.project(pid), self.chapter(pid,n)
        reasons = []
        if not p['age_ok'] or not p['age_evidence'].strip():
            reasons.append('Підтвердьте повноліття всіх відповідних персонажів і вкажіть джерела.')
        if not p['rights_ok'] or not p['rights_evidence'].strip():
            reasons.append('Підтвердьте право на переклад і вкажіть джерело дозволу.')
        for f in self._facts(pid, n, True, characters_only=True):
            d = f['details']
            if d.get('age_scope') not in ('main','romantic','intimate'):
                continue
            ages = [d[k] for k in ('actual_age','body_age','event_age') if k in d]
            if (d.get('age_status', 'confirmed') != 'confirmed'
                    or any(type(age) is not int or age < 18 for age in ages)):
                reasons.append(f"Є невирішений віковий запис: {f['original']} (№{f['chapter']}).")
        if ch['warnings'] or not ch['paragraphs']:
            reasons.append(f'№{n}: потрібна ручна перевірка оригіналу.')
        return reasons

    def _allow(self, pid, n):
        reasons = self.eligibility(pid, n)
        if reasons:
            raise ValueError(' '.join(reasons))

    def _status(self, pid, n, status, action):
        ch = self.chapter(pid,n)
        if ch['status'] != status:
            ch['status'] = status
            self.db.execute('UPDATE chapters SET status=? WHERE pid=? AND n=?',(status,pid,n))
            self._log(pid,ch,action,False)

    def set_status(self, pid, n, status):
        with self._txn():
            i = STATUSES.index(status)
            ch = self.chapter(pid,n)
            if i >= 3:
                self._allow(pid,n)
            if i in (5,7,8,9,10) and any(q['severity']=='error' for q in self.qa(pid,n)):
                raise ValueError('Спершу виправте структурні помилки перекладу.')
            if i >= 9 and (not self.project(pid)['publish_ok'] or STATUSES.index(ch['status']) < 8):
                raise ValueError('Потрібна ручна перевірка і окремий дозвіл на публікацію.')
            self._status(pid,n,status,'Ручне рішення')

    def backup(self, path):
        def copy(p):
            dst = sqlite3.connect(p)
            try:
                self.db.backup(dst)
                _validate_db(dst)
            finally:
                dst.close()
        new_file(path, copy)

    @staticmethod
    def restore(path, new_path):
        # Restore to a fresh path only: never replace the attached or an unrelated DB.
        src = sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro&immutable=1', uri=True)
        try:
            src.execute('PRAGMA trusted_schema=OFF')
            _validate_db(src)
            def copy(p):
                dst = sqlite3.connect(p)
                try:
                    src.backup(dst)
                    _validate_db(dst)
                finally:
                    dst.close()
            new_file(new_path,copy)
        finally:
            src.close()
        return Path(new_path)

    def _facts(self, pid, ceiling, include_pending=False, characters_only=False):
        sql = """SELECT * FROM facts WHERE pid=? AND chapter<=? AND state IN ('approved','pending')"""
        if characters_only:
            sql += " AND category='character'"
        sql += " ORDER BY chapter,decision_order,rowid"

        latest, pending = {}, []
        for row in self.db.execute(sql,(pid,ceiling)):
            f = json.loads(row['payload'])
            f.update(id=row['id'],approved=row['state']=='approved',conflict=False)
            key = (f['category'], f['original'])
            if f['approved']:
                latest[key] = f
            elif include_pending:
                pending.append(f)
        for f in pending:
            old = latest.get((f['category'], f['original']))
            f['conflict'] = bool(old and any(old[k] != f[k] for k in ('uk','details','aliases')))
        return list(latest.values()) + pending

    def knowledge(self, pid):
        return self._facts(pid,MAX_CHAPTER, True)

    def _decide(self, pid, ident, approve):
        with self._txn():
            r = self._one("SELECT * FROM facts WHERE id=? AND pid=? AND state='pending'",ident,pid)
            state = 'approved' if approve else 'rejected'
            self.db.execute('''UPDATE facts SET state=?, decision_order=
                (SELECT coalesce(max(decision_order),0)+1 FROM facts) WHERE id=?''',(state,ident))
            action = 'Затверджено' if approve else 'Відхилено'
            self._event(pid, f"{action} №{r['chapter']}: {r['payload']}")

    def approve(self, pid, ident):
        self._decide(pid,ident,True)

    def reject(self, pid, ident):
        self._decide(pid,ident,False)

    def qa(self, pid, n):
        ch = self.chapter(pid,n)
        found = []
        def issue(ident,msg,level='warning'):
            found.append(dict(id=ident,message=msg,severity=level))
        lexicon = [f for f in self._facts(pid,n) if f['category'] in ('term','character','place','organization','item')]
        seen = set()
        if not ch['paragraphs']:
            issue('', 'Немає оригіналу.', 'error')
        for p in ch['paragraphs']:
            ident, src, uk = p['id'],p['text'],p['translation']
            if not ident or ident in seen:
                issue(ident,'Повторний або відсутній ID.', 'error')
            seen.add(ident)
            if not uk.strip():
                issue(ident,'Немає перекладу.', 'error')
                continue
            if re.search(r'[ぁ-ヿ一-鿿㐀-䶿]',uk):
                issue(ident,'Можливий залишок японського тексту.')
            if re.findall(r'\d+',src) != re.findall(r'\d+',uk):
                issue(ident,'Змінилися числа або дата.')
            for fact in lexicon:
                if (any(name in src for name in [fact['original'],*fact['aliases']])
                        and fact['uk'].casefold() not in uk.casefold()):
                    issue(ident, f"Перевірте назву: {fact['original']} → {fact['uk']}.")
        for r in self.db.execute('''SELECT para,message FROM issues JOIN batches ON batches.id=issues.batch
            WHERE issues.pid=? AND n=? AND revision=? AND active=1''',(pid,n,ch['revision'])):
            issue(r[0], 'Огляд ШІ: '+r[1], 'review')
        return found

    def _translate(self, pid, ch, mapping, action):
        current = {p['id']:p for p in ch['paragraphs']}
        if not mapping or not set(mapping).issubset(current):
            raise ValueError('Порожнє оновлення чи невідомий ID абзацу.')
        for ident, text in mapping.items():
            if not isinstance(text,str):
                raise ValueError('Переклад має бути текстом.')
            current[ident]['translation'] = text.strip()
        ch['revision'] += 1
        ch['status'] = STATUSES[5 if all(p['translation'] for p in current.values()) else 6]
        self._save(pid,ch,action)

    def save_translation(self, pid, n, mapping):
        with self._txn():
            self._allow(pid,n)
            self._translate(pid,self.chapter(pid,n),mapping,'Ручне редагування перекладу')

    def _context(self, pid, first, text):
        # Select the newest approved version AT THE CUTOFF, not the newest ever.
        facts = self._facts(pid,first)
        chars, terms, narrative, style = [], [], [], []
        for f in sorted(facts,key=lambda f:f['chapter'], reverse=True):
            cat = f['category']
            relevant = any(name in text for name in (f['original'], *f['aliases']))
            if cat == 'style':
                style.append(f['uk'])
            elif cat in ('character','term','place','organization','item','ability','magic'):
                if relevant:
                    entry = {k:f[k] for k in ('original','uk','aliases','category','details')}
                    (chars if cat == 'character' else terms).append(entry)
            elif f['chapter'] < first and (relevant or cat in ('summary','event','plot','question','history')):
                narrative.append(f"№{f['chapter']} · {f['original']}: {f['uk']}")
        sample = ''
        prior = self.db.execute('''SELECT paragraphs FROM chapters WHERE pid=? AND n<?
                AND status IN (?,?,?) ORDER BY n DESC LIMIT 1''',(pid,first,*STATUSES[8:])).fetchone()
        if prior:
            sample = '\n\n'.join(p['translation'] for p in json.loads(prior[0]))[-1800:]
        return chars, terms, '\n'.join(reversed(narrative[:12]))[:6000], '\n'.join(style), sample

    def selection_text(self, pid, numbers):
        """Read-only original, without a package, prompt, metadata or internal identifiers."""
        parts = []
        for n in sorted(set(_number(n) for n in numbers)):
            ch = self.chapter(pid, n)
            if not ch['paragraphs']:
                raise ValueError(f'№{n}: відсутній текст розділу.')
            parts.append('\n\n'.join([f"{n}. {ch['title']}", *(p['text'] for p in ch['paragraphs'])]))
        if not parts:
            raise ValueError('Виберіть хоча б один розділ.')
        return '\n\n'.join(parts) + '\n'

    def build_package(self, pid, numbers, task='translate', max_chapters=10, max_chars=100000,
                      max_tokens=40000):
        if task not in TASKS:
            raise ValueError('Невідомий тип завдання.')
        nums = sorted(set(_number(n) for n in numbers))
        if not nums or len(nums)>max_chapters:
            raise ValueError('Перевірте кількість вибраних розділів і ліміт пакета.')
        with self._txn():
            project = self.project(pid)
            chapters, versions, refs = [], {}, {}
            for n in nums:
                if task in PROTECTED:
                    self._allow(pid,n)
                ch = self.chapter(pid,n)
                if not ch['paragraphs']:
                    raise ValueError(f'№{n}: відсутній текст розділу.')
                item = _small(ch)
                if task == 'fix':
                    problems = self.qa(pid,n)
                    bad = {q['id'] for q in problems}
                    item['paragraphs'] = [p for p in item['paragraphs'] if p['id'] in bad]
                    if not item['paragraphs']:
                        continue
                # Store the selected order privately, including sparse fix-only selections.
                versions[str(n)] = dict(version=ch['version'],revision=ch['revision'],
                                        checksum=ch['checksum'],content_sha256=ch['fingerprint'],
                                        ids=[p['id'] for p in item['paragraphs']])
                for para in item['paragraphs']:
                    refs[para['id']] = len(refs) + 1
                    para['id'] = refs[para['id']]
                    if task not in ('edit', 'compare', 'fix'):
                        para.pop('translation', None)
                if task == 'fix':
                    item['problems'] = [q | {'id': refs[q['id']]} for q in problems]
                chapters.append(item)
            if not chapters:
                raise ValueError('Не знайдено проблемних фрагментів.')
            source = '\n'.join(p['text'] for ch in chapters for p in ch['paragraphs'])
            chars,terms,context,style,sample = self._context(pid,nums[0],source)
            packet = uid()
            files = {'instructions.md': instructions(project, task), 'chapters.json': dumps(chapters)}
            if terms and task != 'age':
                files['glossary.json'] = dumps(terms)
            if chars:
                files['characters.json'] = dumps(chars)
            if context and task not in ('age', 'entities'):
                files['context.md'] = context
            style = (project['style']+'\n'+style).strip()
            if style and task in PROTECTED:
                files['style.md'] = style
            if sample and task in TRANSLATION_TASKS:
                files['previous_translation.md'] = sample
            files['response_schema.json'] = dumps(response_schema(packet,task))
            manifest = dict(package_id=packet, schema_version=2, task=task,
                            chapters=[c['number'] for c in chapters],
                            sha256={key:sha(value) for key,value in files.items()})
            files['manifest.json'] = dumps(manifest)
            merged = as_markdown(files)
            tokens = math.ceil(sum(1/3 if c.isascii() else 1 for c in merged))
            if len(merged)>max_chars or tokens>max_tokens:
                raise ValueError(f'Пакет: {len(merged)} символів, ≈{tokens} токенів. Зменште вибір або змініть ліміти.')
            self.db.execute('INSERT INTO packages VALUES(?,?,?)',(packet,pid,dumps(manifest | {'chapters': versions})))
            return files

    def mark_sent(self, pid, files):
        with self._txn():
            manifest = json.loads(files['manifest.json'])
            row = self._one('SELECT manifest FROM packages WHERE id=? AND pid=?',manifest['package_id'],pid)
            stored = json.loads(row[0])
            public = stored
            if stored.get('schema_version') == 2:
                public = stored | {'chapters': sorted(map(int, stored['chapters']))}
            if (public != manifest or set(files) != set(public['sha256']) | {'manifest.json'}
                    or any(sha(files[k]) != v for k,v in public['sha256'].items())):
                raise ValueError('Пакет змінився після формування.')
            for number, info in stored['chapters'].items():
                ch = self.chapter(pid,int(number))
                if manifest['task'] in PROTECTED:
                    self._allow(pid,int(number))
                if ch['revision'] != info['revision']:
                    raise ValueError('Пакет застарів.')
                if manifest['task'] in TRANSLATION_TASKS and STATUSES.index(ch['status']) < 5:
                    self._status(pid,int(number),STATUSES[4],TASKS[manifest['task']])

    def _prepare(self, pid, obj):
        digest = sha(dumps(obj))
        previous = self.db.execute('SELECT id FROM batches WHERE pid=? AND digest=? AND active=1',
                                   (pid,digest)).fetchone()
        if previous:
            return dict(duplicate=True,batch_id=previous[0],changes=[],warnings=['Цю відповідь уже внесено.'])
        packet = json.loads(self._one('SELECT manifest FROM packages WHERE id=? AND pid=?',
                                      obj['package_id'],pid)[0])
        decode_response(obj, packet)
        task = packet['task']
        chapters, owner, changes, warnings, translated, proposed = {}, {}, [], [], {}, []
        for key in sorted(packet['chapters'],key=int):
            n, entry = int(key), packet['chapters'][key]
            ch = self.chapter(pid,n)
            if (ch['version'] != entry['version'] or ch['fingerprint'] != entry['content_sha256']
                    or ch['checksum'] != entry['checksum']
                    or not set(entry['ids']).issubset(p['id'] for p in ch['paragraphs'])):
                raise ValueError(f'№{n}: оригінал змінився. Створіть новий пакет.')
            if task in PROTECTED:
                self._allow(pid,n)
            chapters[n] = ch
            owner.update(dict.fromkeys(entry['ids'],n))
        if obj.get('translations') and task not in TRANSLATION_TASKS:
            raise ValueError('Це не пакет перекладу. Переклади тут не приймаються.')
        ids = [row['id'] for row in obj.get('translations',[])]
        chosen = set(ids)
        if len(chosen) != len(ids) or not chosen.issubset(owner):
            raise ValueError('Повторний або невідомий ID фрагмента.')
        if ids != [i for i in owner if i in chosen]:
            raise ValueError('Змінено порядок абзаців.')
        if ids and len(ids) < len(owner):
            warnings.append(f'Пропущено фрагментів: {len(owner)-len(ids)}. Наявні переклади не буде стерто.')
        for row in obj.get('translations',[]):
            ident, text = row['id'], row['text']
            n = owner[ident]
            if chapters[n]['revision'] != packet['chapters'][str(n)]['revision']:
                raise ValueError('Після створення пакета переклад було змінено. Створіть новий пакет.')
            translated.setdefault(n,{})[ident] = text
            changes.append(f'№{n} · {ident}: {text}')
        entries = list(obj.get('knowledge',[]))
        for row in obj.get('summaries',[]):
            entries.append(dict(category='summary',original=f"Розділ {row['chapter']}",uk=row['text'],
                                chapter=row['chapter'],evidence=[]))
        existing = {(f['category'],f['original']):f for f in self.knowledge(pid) if f['approved']}
        unique = set()
        for record in entries:
            f = dict(details={},aliases=[],evidence=[]) | record
            n = _number(f['chapter'])
            if n not in chapters or any(owner.get(i) is None or owner[i]>n for i in f['evidence']):
                raise ValueError('Доказ або номер розділу не відповідає пакету.')
            f['original'],f['uk'] = f['original'].strip(),f['uk'].strip()
            key = (f['category'],f['original'])
            if (*key,n) in unique:
                raise ValueError('Два оновлення одного факту для того самого розділу.')
            unique.add((*key,n))
            name = f"{CATEGORIES[key[0]]} · {key[1]}"
            old = existing.get(key)
            if old and any(old[k]!=f[k] for k in ('uk','aliases','details')):
                warnings.append(f"Суперечність: {name}. Затверджено: {old['uk']}; пропозиція: {f['uk']}.")
            if not f['evidence']:
                warnings.append('Немає підтверджувальних абзаців: ' + name)
            if f['category']=='character':
                warnings.append(f"{name}: вік і статус перевіряє людина, не модель.")
            if self.db.execute("""SELECT 1 FROM facts WHERE pid=? AND payload=?
                    AND state IN ('pending','approved')""",(pid,dumps(f))).fetchone():
                warnings.append('Тотожний запис уже є: '+name)
                continue
            proposed.append(f)
            changes.append(('Зміна' if old else 'Новий запис')+f' №{n}: '+name+' → '+f['uk']+' · '+dumps(f))
        reports = []
        for key in ('reviews','issues'):
            for r in obj.get(key,[]):
                n = owner.get(r['id'])
                if n is None:
                    raise ValueError('У зауваженні невідомий ID абзацу.')
                if chapters[n]['revision'] != packet['chapters'][str(n)]['revision'] and n not in translated:
                    raise ValueError('Огляд стосується попередньої версії перекладу.')
                reports.append((n,r['id'],r['message']))
                changes.append(f"№{n} · {r['id']} · {r['message']}")
        return dict(duplicate=False,digest=digest,changes=changes,warnings=warnings,task=task,
                    chapters=chapters,translated=translated,proposed=proposed,reports=reports)

    def preview(self, pid, response):
        check = self._prepare(pid,response_data(response))
        return {k:check[k] for k in ('duplicate','changes','warnings')}

    def apply(self, pid, response):
        obj = response_data(response)
        with self._txn():
            data = self._prepare(pid,obj)
            if data['duplicate']:
                return data['batch_id']
            batch = uid()
            affected = set(data['translated']) | {n for n,_,_ in data['reports']}
            if data['task'] in ('analyze','age','entities','knowledge'):
                affected |= {f['chapter'] for f in data['proposed']}
            prior = {str(n):dict(before=data['chapters'][n]) for n in affected}
            self.db.execute('INSERT INTO batches(id,pid,digest,prior) VALUES(?,?,?,?)',
                            (batch,pid,data['digest'],dumps(prior)))
            for n, mapping in data['translated'].items():
                ch = self.chapter(pid,n)
                self._translate(pid,ch,mapping,'Імпорт відповіді · '+batch)
                if data['task']=='edit' and ch['status']==STATUSES[5]:
                    self._status(pid,n,STATUSES[7],'Літературне редагування')
            for f in data['proposed']:
                self.db.execute("INSERT INTO facts VALUES(?,?,?,?,?,?,'pending',?,0)",
                                (uid(),pid,f['category'],f['original'],f['chapter'],dumps(f),batch))
                self._event(pid,'Запропоновано: '+dumps(f))
            for n, ident, message in data['reports']:
                ch = self.chapter(pid,n)
                self.db.execute('INSERT INTO issues VALUES(?,?,?,?,?,?)',
                                (pid,n,ident,message,ch['revision'],batch))
                if any(p['translation'] for p in ch['paragraphs']):
                    self._status(pid,n,STATUSES[6],'Зауваження ШІ')
            for k in prior:
                n = int(k)
                if data['task'] not in PROTECTED and self.chapter(pid,n)['status']==STATUSES[1]:
                    self._status(pid,n,STATUSES[2],'Імпорт аналізу')
                prior[k]['after'] = sha(dumps(self.chapter(pid,n)))
            self.db.execute('UPDATE batches SET prior=? WHERE id=?',(dumps(prior),batch))
            self._event(pid,'Імпортовано пакет '+obj['package_id']+' · '+batch)
            return batch

    def undo(self, pid):
        with self._txn():
            batch = self._one('SELECT * FROM batches WHERE pid=? AND active=1 ORDER BY rowid DESC LIMIT 1',pid)
            prior = json.loads(batch['prior'])
            for n, pair in prior.items():
                if sha(dumps(self.chapter(pid,int(n)))) != pair['after']:
                    raise ValueError('Після імпорту розділ змінено. Скасування не переважить ручні правки.')
            for pair in prior.values():
                self._save(pid,pair['before'],'Скасовано імпорт · '+batch['id'])
            self.db.execute("UPDATE facts SET state='undone' WHERE pid=? AND batch=?", (pid,batch['id']))
            self.db.execute('UPDATE batches SET active=0 WHERE id=?',(batch['id'],))
            self._event(pid,'Скасовано імпорт та пов’язані рішення · '+batch['id'])
            return batch['id']

    def export(self, pid, numbers, path, fmt='md'):
        chapters = []
        project = self.project(pid)
        for n in sorted(set(numbers)):
            self._allow(pid,n)
            ch = self.chapter(pid,n)
            if ch['status'] not in STATUSES[8:] or any(q['severity']=='error' for q in self.qa(pid,n)):
                raise ValueError(f'№{n}: потрібні повний переклад та статус «Перевірений» або вище.')
            chapters.append(dict(number=n,title=ch['title'],version=ch['version'],paragraphs=[
                dict(id=p['id'],kind=p['kind'],text=p['translation']) for p in ch['paragraphs']]))
        if not chapters:
            raise ValueError('Виберіть перевірені розділи.')
        title = project['title']
        if fmt == 'json':
            text = json.dumps(dict(title=title,chapters=chapters),ensure_ascii=False,indent=2)
        elif fmt == 'html':
            esc = html.escape
            text = ('<!doctype html><html lang="uk"><meta charset="utf-8">'
                    f'<title>{esc(title)}</title><body><h1>{esc(title)}</h1>')
            for c in chapters:
                text += f"<section><h2>{c['number']}. {esc(c['title'])}</h2>"
                for p in c['paragraphs']:
                    text += f"""<p class="{p['kind']}">{esc(p['text']).replace(chr(10), '<br>')}</p>"""
                text += '</section>'
            text += '</body></html>'
        elif fmt in ('md','txt'):
            md = fmt=='md'
            def literal(s):
                return re.sub(r'([\\`*_{}\[\]<>#|~])',r'\\\1',s) if md else s
            lines = [('# ' if md else '')+literal(title)]
            for c in chapters:
                lines.append(('## ' if md else '')+str(c['number'])+'. '+literal(c['title']))
                for p in c['paragraphs']:
                    lines.append(('> ' if md and p['kind']=='note' else '')+literal(p['text']))
            text = '\n\n'.join(lines)+'\n'
        else:
            raise ValueError('Непідтримуваний формат експорту.')
        new_file(path,lambda p:p.write_text(text,encoding='utf-8'))
        return Path(path)
