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
            dict(id=ident,text=text) for ident,text in zip([1,2],['Ранкова станція 2.','Розділ 1.'])])

    def fact(self, n=1, uk='станція'):
        return dict(category='term',original='駅',uk=uk,chapter=n,evidence=[1])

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

    def test_delete_selected_chapters_backs_up_and_invalidates_dependencies(self):
        self.allow()
        self.s.edit_chapter(self.p, 1, 'Окремий розділ', self.s.chapter(self.p, 1)['paragraphs'])
        mixed = self.packet([1, 2])
        independent = self.packet([3])
        knowledge = self.packet([1, 2], task='analyze')
        self.s.apply(self.p, dict(package_id=knowledge, knowledge=[self.fact(n=2)]))
        self.s.approve(self.p, self.s.knowledge(self.p)[0]['id'])
        self.s.apply(self.p, dict(package_id=mixed, translations=[
            dict(id=n, text=f'Переклад {n}') for n in range(1, 5)]))
        other = self.s.create_project({'title': 'Інший твір'})
        self.s.import_chapters(other, [record(1), record(2)])
        copy = self.folder / 'before.sqlite3'
        result = self.s.delete_chapters(self.p, [1, 1], backup_path=copy)
        self.assertEqual(result, dict(deleted=1, packages=2, facts=1, age_reset=False))
        self.assertEqual([c['number'] for c in self.s.list_chapters(self.p)], [2, 3])
        self.assertEqual([c['number'] for c in self.s.list_chapters(other)], [1, 2])
        self.assertEqual(self.s.search(self.p, 'Окремий розділ'), [])
        self.assertFalse(self.s.history(self.p, 1))
        self.assertFalse(self.s.knowledge(self.p))
        self.s.undo(self.p)
        self.assertEqual([c['number'] for c in self.s.list_chapters(self.p)], [2, 3])
        self.assertEqual(self.s.chapter(self.p, 2)['paragraphs'][0]['translation'], '')
        self.assertEqual(self.s.import_chapters(self.p, [record(1)])['added'], [1])
        with self.assertRaises(ValueError):
            self.s.preview(self.p, dict(package_id=mixed, translations=[dict(id=1, text='Стара відповідь')]))
        self.assertFalse(self.s.preview(self.p, dict(package_id=independent, translations=[
            dict(id=1, text='Нова відповідь')]))['duplicate'])
        restored = Store(Store.restore(copy, self.folder/'recovered.sqlite3'))
        try:
            self.assertEqual(restored.chapter(self.p, 1)['paragraphs'][0]['translation'], 'Переклад 1')
            self.assertTrue(restored.knowledge(self.p)[0]['approved'])
        finally:
            restored.close()

    def test_delete_requires_entire_selection_and_backup_success(self):
        path = self.folder / 'copy.sqlite3'
        with self.assertRaises(ValueError):
            self.s.delete_chapters(self.p, [1, 99], backup_path=path)
        self.assertFalse(path.exists())
        path.write_text('unchanged')
        with self.assertRaises(ValueError):
            self.s.delete_chapters(self.p, [1, 2], backup_path=path)
        self.assertEqual(path.read_text(), 'unchanged')
        self.assertEqual([c['number'] for c in self.s.list_chapters(self.p)], [1, 2, 3])
        path = self.folder / 'bulk.sqlite3'
        self.s.delete_chapters(self.p, [1, 3], backup_path=path)
        self.assertEqual([c['number'] for c in self.s.list_chapters(self.p)], [2])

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
                self.s.apply(self.p,dict(package_id=packet,translations=[dict(id=1,text='тест')]))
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
        self.assertEqual(set(files),{'instructions.md','chapters.json','style.md','response_schema.json','manifest.json'})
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
        self.assertTrue(self.s.preview(self.p,response)['warnings'])
        self.s.apply(self.p,response)
        self.s.apply(self.p,dict(package_id=self.packet(task='compare'),issues=[dict(id=1,message='Перевірити.')]))
        qa = self.s.qa(self.p,1)
        self.assertEqual({i['severity'] for i in qa},{'warning','error','review'})
        self.assertIn('числа',str(qa))
        self.assertIn('японського',str(qa))
        with self.assertRaises(ValueError):
            self.s.set_status(self.p,1,STATUSES[8])
        self.s.save_translation(self.p,1,{self.ids()[0]:'Станція 2.'})
        packet = self.s.build_package(self.p,[1],task='fix')
        data = json.loads(packet['chapters.json'])[0]
        self.assertEqual([p['id'] for p in data['paragraphs']],[1])
        self.assertEqual(data['problems'][0]['id'],1)
        self.s.apply(self.p,dict(package_id=json.loads(packet['manifest.json'])['package_id'],
                                 translations=[dict(id=1,text='Розділ 1.')]))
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
        a = dict(package_id=self.packet(task='knowledge'),knowledge=[self.fact()])
        key = self.s.apply(self.p,a)
        self.assertEqual(self.s.apply(self.p,a),key)
        self.assertNotIn('glossary.json',self.s.build_package(self.p,[2]))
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
        a = dict(package_id=self.packet(task='analyze'),summaries=[dict(chapter=1,text='Подорож')])
        path = self.folder/'answer.zip'
        with ZipFile(path,'w') as z:
            z.writestr('summary.json',json.dumps(a))
            z.writestr('knowledge_update.json',json.dumps(dict(package_id=a['package_id'],knowledge=[self.fact()])))
        p2 = self.s.create_project(dict(title='Інший проєкт'))
        with self.assertRaises(ValueError):
            self.s.apply(p2,path)
        self.s.apply(self.p,path)
        for f in self.s.knowledge(self.p):
            self.s.reject(self.p,f['id'])
        self.assertFalse(self.s.knowledge(self.p))
        self.assertIn('Відхилено',str(self.s.facts_history(self.p)))
        self.assertEqual(self.s.search(p2,'朝'),[])
        for member in ('../translation.json','review.json'):
            with ZipFile(path,'w') as z:
                z.writestr('summary.json',json.dumps(a))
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

    def test_task_contracts_and_private_ids(self):
        self.allow()
        for task, fields in dict(translate=['translations'],edit=['translations'],fix=['translations'],
                                 compare=['issues','reviews'],analyze=['knowledge','summaries'],
                                 entities=['knowledge'],knowledge=['knowledge'],age=['knowledge']).items():
            with self.subTest(task=task):
                files = self.s.build_package(self.p,[3,1],task)
                manifest = json.loads(files['manifest.json'])
                self.assertEqual(manifest['schema_version'],2)
                self.assertEqual(manifest['chapters'],[1,3])
                self.assertNotIn(self.p, str(files))
                for ident in self.ids(1)+self.ids(3):
                    self.assertNotIn(ident,str(files))
                schema = json.loads(files['response_schema.json'])
                self.assertEqual(set(schema['properties']),set(fields)|{'package_id'})
                data = json.loads(files['chapters.json'])
                paras = [p for c in data for p in c['paragraphs']]
                self.assertEqual([p['id'] for p in paras],[1,2,3,4])
                for p in paras:
                    self.assertEqual('translation' in p,task in ('compare','edit','fix'))
                self.s.mark_sent(self.p,files)
                denied = {'issues':[dict(id=1,message='Помилка')]} if task != 'compare' else {'knowledge':[self.fact()]}
                with self.assertRaises(ValueError):
                    self.s.apply(self.p,dict(package_id=manifest['package_id'],**denied))

    def test_multi_chapter_mapping_and_staleness(self):
        self.allow()
        self.s.import_chapters(self.p,[record(10)])
        packet = self.packet([10,2])
        answer = dict(package_id=packet,translations=[dict(id=i,text=str(i)) for i in range(1,5)])
        for bad in [0,-1,5,'1',1.0,True,self.ids(2)[0]]:
            with self.subTest(ref=bad), self.assertRaises(ValueError):
                self.s.apply(self.p,dict(package_id=packet,translations=[dict(id=bad,text='Х')]))
        before = self.ids(2) + self.ids(10)
        self.s.apply(self.p,answer)
        self.assertTrue(self.s.preview(self.p,answer)['duplicate'])
        self.assertEqual(before,self.ids(2)+self.ids(10))
        self.assertEqual([p['translation'] for p in self.s.chapter(self.p,10)['paragraphs']],['3','4'])
        self.s.undo(self.p)
        self.s.save_translation(self.p,10,{self.ids(10)[0]:'ручний переклад'})
        with self.assertRaises(ValueError):
            self.s.apply(self.p,answer)
        self.assertFalse(self.s.chapter(self.p,2)['paragraphs'][0]['translation'])

    def test_multi_chapter_evidence_and_reviews(self):
        self.allow()
        packet = self.packet([1,3],'entities')
        for invalid in [self.fact()|dict(evidence=[3]),self.fact()|dict(category='place'),
                        self.fact()|dict(chapter=2),self.fact()|dict(evidence=[5])]:
            with self.assertRaises(ValueError):
                self.s.apply(self.p,dict(package_id=packet,knowledge=[invalid]))
        self.s.apply(self.p,dict(package_id=packet,knowledge=[self.fact(3)|dict(evidence=[2,3])]))
        self.assertEqual(self.s.knowledge(self.p)[0]['evidence'],[self.ids(1)[1],self.ids(3)[0]])
        review = dict(package_id=self.packet([1,3],'compare'),reviews=[dict(id=4,message='Уточнити')])
        self.s.apply(self.p,review)
        self.assertEqual(next(q for q in self.s.qa(self.p,3) if q['severity']=='review')['id'],self.ids(3)[1])

    def test_legacy_packet_import(self):
        self.allow()
        ch = self.s.chapter(self.p,1)
        pid = 'c'*32
        legacy = dict(package_id=pid,schema_version=1,project_id=self.p,task='translate',sha256={},
                      chapters={'1':dict(version=ch['version'],revision=ch['revision'],checksum=ch['checksum'],
                                         content_sha256=ch['fingerprint'],ids=self.ids())})
        with self.s.db:
            self.s.db.execute('INSERT INTO packages VALUES(?,?,?)',(pid,self.p,json.dumps(legacy)))
        self.s.mark_sent(self.p,{'manifest.json':json.dumps(legacy)})
        with self.assertRaises(ValueError):
            self.s.apply(self.p,dict(package_id=pid,translations=[dict(id=1,text='Х')]))
        response = dict(package_id=pid,translations=[dict(id=self.ids()[1],text='З архіву')],
                        knowledge=[self.fact()|dict(evidence=[self.ids()[0]])])
        self.s.apply(self.p,response)
        self.assertEqual(self.s.chapter(self.p,1)['paragraphs'][1]['translation'],'З архіву')
        self.assertTrue(self.s.preview(self.p,response)['duplicate'])
        self.assertTrue(self.s.knowledge(self.p))

    def test_selection_no_side_effects(self):
        before = self.s.db.total_changes
        selected = self.s.selection_text(self.p,[3,1,1])
        self.assertEqual(selected,'1. Глава 1\n\n朝の駅 2\n\n第1章\n\n3. Глава 3\n\n朝の駅 2\n\n第3章\n')
        self.assertEqual(self.s.db.total_changes,before)
        with self.assertRaises(ValueError):
            self.s.selection_text(self.p,[])

    def test_scale(self):
        p = self.s.create_project(dict(title='Масштаб'))
        created = self.s.import_chapters(p,(record(n) for n in range(1,3002)))
        self.assertEqual(len(created['added']),3001)
        self.assertEqual(self.s.search(p,'第3001章'),[3001])
        self.assertEqual(self.s.search(p,'їжа'),[])


if __name__ == '__main__':
    unittest.main()
