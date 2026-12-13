"""Synthetic acceptance and failure cases for the transactional service."""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

from novel_translator.engine import Store, STATUSES, TASKS, write_package
from novel_translator.engine_protocol import sha


def record(n):
    return dict(number=n, source_name=f'chapter{n}.txt', title=f'Глава {n}',
                checksum=sha(f'source{n}'), work_title='駅', source_url='local',
                paragraphs=[dict(kind='body',text='朝の駅 2'), dict(kind='note',text=f'第{n}章')])


class TestEngine(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.s = Store(self.folder/'data.db')
        self.addCleanup(self.s.close)
        self.p = self.s.create_project(dict(title='Станція', total=4, style='Пиши лаконічно.'))
        self.s.import_chapters(self.p,[record(1),record(2),record(3)])
        self.allowed = dict(age_ok=True,age_evidence='Відомості про вік із тестової картки: 25.',
                            rights_ok=True,rights_evidence='Синтетичний власний матеріал.')

    def allow(self):
        self.s.update_project(self.p, self.allowed)

    def packet(self, numbers=(1,), task='translate'):
        files = self.s.build_package(self.p,numbers,task)
        return json.loads(files['manifest.json'])['package_id']

    def ids(self,n=1):
        return [p['id'] for p in self.s.chapter(self.p,n)['paragraphs']]

    def answer(self):
        return dict(package_id=self.packet(), translations=[
            dict(id=ident,text=text) for ident,text in zip(self.ids(),['Ранкова станція 2.','Розділ 1.'])])

    def fact(self, n=1, uk='станція'):
        return dict(category='term',original='駅',uk=uk,chapter=n,evidence=[self.ids(n)[0]])

    def test_duplicate_gap_order_and_manual_placeholder(self):
        result = self.s.import_chapters(self.p,[record(5),record(1),record(20)|dict(paragraphs=record(2)['paragraphs']),
                                                   dict(number=None,is_info=True,source_name='toc.html')])
        self.assertEqual(result['added'],[5])
        self.assertEqual(result['missing'],[4])
        self.assertEqual(len(result['duplicates']),2)
        self.assertIn('Порядок',str(result['warnings']))
        failed = record(9) | dict(number=None,paragraphs=[],warnings=['Уточніть текст.'])
        num = self.s.import_chapters(self.p,[failed])['added'][0]
        self.allow()
        self.assertTrue(self.s.eligibility(self.p,num))
        self.s.edit_chapter(self.p,num,'Тест',[dict(text='夜')],new_number=4)
        self.assertFalse(self.s.eligibility(self.p,4))
        self.assertEqual(self.s.search(self.p,'夜'),[4])
        self.assertEqual(self.s.search(self.p,'の駅'),[1,2,3,5])

    def test_bad_import_rolls_back(self):
        with self.assertRaises(ValueError):
            self.s.import_chapters(self.p,[record(4),record(-1)])
        self.assertEqual(len(self.s.list_chapters(self.p)),3)

    def test_rights_age_and_model_cannot_escalate(self):
        for task in ('translate','fix','edit','compare'):
            with self.assertRaises(ValueError):
                self.packet(task=task)
        for task in ('analyze','entities','knowledge','age'):
            packet = self.packet(task=task)
            with self.assertRaises(ValueError):
                self.s.apply(self.p,dict(package_id=packet,translations=[dict(id=self.ids()[0],text='тест')]))
        self.s.update_project(self.p,self.allowed|dict(age_evidence='  '))
        self.assertTrue(self.s.eligibility(self.p,1))
        self.allow()
        response = self.answer()
        self.s.update_project(self.p,dict(rights_ok=False))
        with self.assertRaises(ValueError):
            self.s.apply(self.p,response)

    def test_packet_limits_formats_and_checksums(self):
        self.allow()
        for limit in [dict(max_tokens=10),dict(max_chars=500),dict(max_chapters=1)]:
            with self.assertRaises(ValueError):
                self.s.build_package(self.p,[1,2],**limit)
        files = self.s.build_package(self.p,[1,2])
        manifest = json.loads(files['manifest.json'])
        self.assertEqual(len(files),9)
        for k,h in manifest['sha256'].items():
            self.assertEqual(h,sha(files[k]))
        for fmt in ('dir','zip','md'):
            path = self.folder/f'book.{fmt}'
            write_package(files,path,fmt)
            self.assertTrue(path.exists())
            with self.assertRaises(ValueError):
                write_package(files,path,fmt)
        with self.assertRaises(ValueError):
            self.s.mark_sent(self.p,files|{'style.md':'changed'})

    def test_schema_duplicates_order_and_atomicity(self):
        self.allow()
        good = self.answer()
        t = good['translations']
        invalid = ['{', '[]', '{"package_id":"a","package_id":"b"}',
                   good|dict(translations=t+t[:1]),good|dict(translations=t[::-1]),
                   good|dict(knowledge=[self.fact()|dict(approved=True)]),
                   good|dict(knowledge=[self.fact()|dict(evidence=['b'*32])]),
                   good|dict(translations=[dict(id='a'*32,text='unknown')]),
                   good|dict(translations=[dict(id=t[0]['id'],text='    ')]),
                   good|dict(issues=[dict(id='1'*32,message='bad')])]
        for bad in invalid:
            with self.subTest(value=bad), self.assertRaises(ValueError):
                self.s.apply(self.p,bad)
        self.assertTrue(all(not p['translation'] for p in self.s.chapter(self.p,1)['paragraphs']))
        self.assertEqual(self.s.knowledge(self.p),[])
        self.assertEqual(len(self.s.history(self.p,1)),1)

    def test_missing_qa_fix_and_history(self):
        self.allow()
        response = self.answer()
        response['translations'].pop()
        response['translations'][0]['text'] = '日本 3'
        response['issues'] = [dict(id=self.ids()[0],message='Перевірити.')]
        self.assertTrue(self.s.preview(self.p,response)['warnings'])
        self.s.apply(self.p,response)
        qa = self.s.qa(self.p,1)
        self.assertEqual({i['severity'] for i in qa},{'warning','error','review'})
        self.assertIn('числа',str(qa))
        self.assertIn('японського',str(qa))
        with self.assertRaises(ValueError):
            self.s.set_status(self.p,1,STATUSES[8])
        self.s.save_translation(self.p,1,{self.ids()[0]:'Станція 2.'})
        packet = self.s.build_package(self.p,[1],task='fix')
        data = json.loads(packet['chapters.json'])[0]
        self.assertEqual([p['id'] for p in data['paragraphs']],[self.ids()[1]])
        self.s.apply(self.p,dict(package_id=json.loads(packet['manifest.json'])['package_id'],
                                 translations=[dict(id=self.ids()[1],text='Розділ 1.')]))
        self.assertFalse(self.s.qa(self.p,1))
        self.assertGreaterEqual(len(self.s.history(self.p,1)),4)

    def test_source_versions_and_draft_guard(self):
        self.allow()
        old = self.answer()
        ch = self.s.chapter(self.p,1)
        ids = self.ids()
        ch['paragraphs'][0]['text'] = '本文'
        self.s.edit_chapter(self.p,1,ch['title'],ch['paragraphs'])
        self.assertEqual(ids,self.ids())
        with self.assertRaises(ValueError):
            self.s.apply(self.p,old)
        other = self.answer()
        self.s.save_translation(self.p,1,{ids[0]:'Зміна.'})
        with self.assertRaises(ValueError):
            self.s.apply(self.p,other)

    def test_explicit_approval_temporal_context_and_undo(self):
        self.allow()
        a = self.answer() | dict(knowledge=[self.fact()])
        key = self.s.apply(self.p,a)
        self.assertEqual(self.s.apply(self.p,a),key)
        self.assertEqual(self.s.build_package(self.p,[2])['glossary.json'],'[]')
        self.s.approve(self.p,self.s.knowledge(self.p)[0]['id'])
        future = dict(package_id=self.packet([3],'knowledge'),knowledge=[self.fact(3,'вокзал')])
        self.assertIn('Суперечність',str(self.s.preview(self.p,future)))
        self.s.apply(self.p,future)
        pending = next(f for f in self.s.knowledge(self.p) if not f['approved'])
        self.assertTrue(pending['conflict'])
        self.s.approve(self.p,pending['id'])
        earlier = self.s.build_package(self.p,[2])['glossary.json']
        self.assertIn('станція',earlier)
        self.assertNotIn('вокзал',earlier)
        self.assertIn('вокзал',self.s.build_package(self.p,[3])['glossary.json'])
        self.s.undo(self.p)
        self.assertEqual(self.s.knowledge(self.p)[0]['uk'],'станція')
        self.s.undo(self.p)
        self.assertEqual(self.s.knowledge(self.p),[])
        self.assertFalse(self.s.chapter(self.p,1)['paragraphs'][0]['translation'])
        self.assertFalse(self.s.preview(self.p,a)['duplicate'])

    def test_undo_cannot_clobber_edits(self):
        self.allow()
        self.s.apply(self.p,self.answer())
        self.s.save_translation(self.p,1,{self.ids()[0]:'Редактор.'})
        with self.assertRaises(ValueError):
            self.s.undo(self.p)
        self.assertEqual(self.s.chapter(self.p,1)['paragraphs'][0]['translation'],'Редактор.')

    def test_response_zip_and_isolation(self):
        self.allow()
        a = self.answer()
        path = self.folder/'answer.zip'
        with ZipFile(path,'w') as z:
            z.writestr('translation.json',json.dumps(a))
            z.writestr('knowledge_update.json',json.dumps(dict(package_id=a['package_id'],knowledge=[self.fact()])))
        p2 = self.s.create_project(dict(title='Інший проєкт'))
        with self.assertRaises(ValueError):
            self.s.apply(p2,path)
        self.s.apply(self.p,path)
        self.s.reject(self.p,self.s.knowledge(self.p)[0]['id'])
        self.assertFalse(self.s.knowledge(self.p))
        self.assertIn('Відхилено',str(self.s.facts_history(self.p)))
        self.assertEqual(self.s.search(p2,'朝'),[])
        for member in ('../translation.json','review.json'):
            with ZipFile(path,'w') as z:
                z.writestr('translation.json',json.dumps(a))
                z.writestr(member,'{')
            with self.assertRaises(ValueError):
                self.s.apply(self.p,path)
        path.write_bytes(b'PK!')
        with self.assertRaises(ValueError):
            self.s.preview(self.p,path)

    def test_approval_and_safe_output(self):
        self.allow()
        a = self.answer()
        a['translations'][0]['text'] = '<script> 2'
        self.s.apply(self.p,a)
        with self.assertRaises(ValueError):
            self.s.export(self.p,[1],self.folder/'bad.md')
        self.s.set_status(self.p,1,'Перевірений')
        with self.assertRaises(ValueError):
            self.s.set_status(self.p,1,'Опублікований')
        for fmt in ('md','txt','html','json'):
            path = self.folder/f'out.{fmt}'
            self.s.export(self.p,[1],path,fmt)
            self.assertIn('Розділ 1.',path.read_text())
            if fmt=='html':
                self.assertNotIn('<script>',path.read_text())
            with self.assertRaises(ValueError):
                self.s.export(self.p,[1],path,fmt)

    def test_backup_rejects_invalid_db_and_preserves_destination(self):
        other = self.folder/'other.db'
        sqlite3.connect(other).close()
        with self.assertRaises(ValueError):
            Store.restore(other,self.folder/'fresh.db')
        self.assertFalse((self.folder/'fresh.db').exists())
        self.s.backup(self.folder/'copy.db')
        with self.assertRaises(ValueError):
            Store.restore(self.folder/'copy.db',other)
        self.assertEqual(other.read_bytes(), b'')

    def test_age_hold_is_scoped_nonretroactive_and_reviewable(self):
        self.allow()
        sent = self.s.build_package(self.p,[2])
        for kind,scope,blocked in [('子','other',False), ('主','main',True), ('友','intimate',True),
                                   ('音','romantic',True)]:
            age = dict(category='character',original=kind,uk='Тест',chapter=2,
                       details=dict(age_scope=scope,actual_age=25,body_age=17,event_age=21))
            response = dict(package_id=self.packet([2],'age'),knowledge=[age])
            self.s.apply(self.p,response)
            self.assertFalse(self.s.eligibility(self.p,1))
            self.assertEqual(bool(self.s.eligibility(self.p,2)),blocked)
            self.assertEqual(bool(self.s.eligibility(self.p,3)),blocked)
            if blocked:
                with self.assertRaises(ValueError):
                    self.s.mark_sent(self.p,sent)
            self.s.reject(self.p,self.s.knowledge(self.p)[0]['id'])
            self.assertFalse(self.s.eligibility(self.p,2))

    def test_early_database_migrates_and_reopens(self):
        from novel_translator.engine import APP_ID, MIGRATIONS
        file = self.folder/'v1.db'
        old = sqlite3.connect(file)
        old.executescript(MIGRATIONS[0])
        old.execute(f'PRAGMA application_id={APP_ID}')
        old.execute('PRAGMA user_version=1')
        old.execute('INSERT INTO projects VALUES (?,?)',('first',json.dumps(dict(title='Архів'))))
        old.commit()
        old.close()
        migrated = Store(file)
        self.assertEqual(migrated.project('first')['title'],'Архів')
        self.assertEqual(migrated.db.execute('PRAGMA user_version').fetchone()[0],len(MIGRATIONS))
        migrated.close()
        reopened = Store(file)
        self.assertEqual(reopened.search('first','весна'),[])
        reopened.close()

    def test_scale(self):
        p = self.s.create_project(dict(title='Масштаб'))
        created = self.s.import_chapters(p,(record(n) for n in range(1,3002)))
        self.assertEqual(len(created['added']),3001)
        self.assertEqual(self.s.search(p,'第3001章'),[3001])
        self.assertEqual(self.s.search(p,'їжа'),[])


if __name__ == '__main__':
    unittest.main()
