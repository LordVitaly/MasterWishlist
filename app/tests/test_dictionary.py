import copy
import json
import tempfile
import unittest
from pathlib import Path

from wishlist.database import Database
from wishlist.dictionary import apply_dictionary,export_dictionary,plan_dictionary,read_dictionary
from wishlist.domain import ValidationError,ImportCancelled
from wishlist.metadata import import_catalog
from tests.test_metadata import sample,workbook


class DictionaryTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.db=Database(self.root/'a.db')
        self.gid=self.db.save_game({'title':'Game','platform':'PS3'},{'wanted':1})
        self.game=self.db.game(self.gid);self.uid=self.game['work_uid']
        self.db.add_ownership(self.gid,{'condition':'CIB','quantity':2,'local_notes':'Ручное'})
    def tearDown(self):self.db.close();self.tmp.cleanup()
    def apply(self,**entries):return apply_dictionary(self.db,dict(format_version=1,**entries))
    def work(self,**values):return dict(uid=self.uid,status='confirmed',**values)
    def tables(self):
        return {t:[tuple(r) for r in self.db.conn.execute('SELECT * FROM '+t)] for t in ('series','works','games','ownership','work_contents','dictionary_proposals','imports')}

    def test_series_order_rename_search_and_roundtrip_keep_ids_and_copies(self):
        before=self.game['id'];report=self.apply(series=[dict(uid='series-1',title='My Series',status='confirmed')],works=[self.work(title='Part One',series_uid='series-1',sort_order=2,sources=['https://example.com'])])
        self.assertEqual(report.changed,2);g=self.db.query_games(search='my series')[0]
        self.assertEqual((g['id'],g['work_uid'],g['series_title'],g['qty']),(before,self.uid,'My Series',2))
        exported=export_dictionary(self.db);report=apply_dictionary(self.db,exported);self.assertEqual(report.changed,0)
        self.apply(series=[dict(uid='series-1',title='Renamed',status='confirmed')],works=[self.work(title='New Part')])
        self.assertEqual(self.db.game(self.gid)['work_uid'],self.uid);self.assertEqual(self.db.ownership(1)['local_notes'],'Ручное')

    def test_same_title_different_uids_are_independent(self):
        self.apply(works=[dict(uid='another',title='Game',status='confirmed')])
        self.assertEqual(len(self.db.works()),2)
        self.assertNotEqual(self.uid,'another')

    def test_proposed_links_do_not_change_active_tree_and_survive_roundtrip(self):
        self.apply(works=[dict(uid=self.uid,title='Proposal',status='proposed')])
        self.assertEqual(self.db.game(self.gid)['canonical_title'],'Game')
        self.assertEqual(self.db.conn.execute('SELECT count(*) FROM dictionary_proposals').fetchone()[0],1)
        document=export_dictionary(self.db);apply_dictionary(self.db,document)
        self.assertEqual(self.db.game(self.gid)['canonical_title'],'Game')
        self.apply(works=[self.work(title='Accepted')]);self.assertEqual(self.db.conn.execute('SELECT count(*) FROM dictionary_proposals').fetchone()[0],0)

    def test_manual_locks_protect_work_series_and_release_links(self):
        doc=dict(format_version=1,series=[dict(uid='s',title='Manual Series',status='confirmed')],works=[self.work(series_uid='s',title='Manual')])
        apply_dictionary(self.db,doc,manual=True)
        self.db.group_games([self.gid],'Manual release link');g=self.db.game(self.gid)
        r=self.apply(series=[dict(uid='s',title='Overwrite',status='confirmed')],works=[self.work(title='Overwrite')],
                     release_links=[dict(uid=g['uid'],work_uid=self.uid,status='confirmed')])
        self.assertEqual(r.protected,3);self.assertEqual(self.db.game(self.gid)['work_id'],g['work_id'])
        self.assertEqual(self.db.conn.execute('SELECT title FROM series').fetchone()[0],'Manual Series')

    def test_omission_keeps_records_and_explicit_null_detaches(self):
        self.apply(series=[dict(uid='s',title='Series',status='confirmed')],works=[self.work(series_uid='s')])
        self.apply();self.assertEqual(self.db.game(self.gid)['series_uid'],'s')
        self.apply(works=[self.work(series_uid=None)]);self.assertIsNone(self.db.game(self.gid)['series_uid'])
        self.apply(release_links=[dict(uid=self.game['uid'],work_uid=None,status='confirmed')])
        self.assertNotEqual(self.db.game(self.gid)['work_uid'],self.uid);self.assertEqual(self.db.game(self.gid)['qty'],2)
        detached=self.db.game(self.gid)['work_uid'];count=len(self.db.works())
        report=self.apply(release_links=[dict(uid=self.game['uid'],work_uid=None,status='confirmed')])
        self.assertEqual(report.changed,0);self.assertEqual(len(self.db.works()),count);self.assertEqual(self.db.game(self.gid)['work_uid'],detached)

    def test_source_reference_and_version_kind(self):
        p=workbook(self.root/'source.xlsx',[sample()]);import_catalog(self.db,p)
        self.apply(release_links=[dict(source_ref=dict(pack_uid='shmups',source_key='SH-1'),work_uid=self.uid,version_kind='port',status='confirmed')])
        linked=self.db.query_games(pack='shmups')[0];self.assertEqual(linked['work_uid'],self.uid);self.assertEqual(linked['version_kind'],'port')
        self.assertEqual(self.db.game(self.gid)['qty'],2)
        before=self.tables()
        with self.assertRaises(ValidationError):self.apply(release_links=[dict(uid=self.game['uid'],source_ref=dict(pack_uid='shmups',source_key='SH-1'),work_uid=self.uid,status='confirmed')])
        self.assertEqual(before,self.tables())

    def test_compilation_forward_references_and_explicit_remove(self):
        self.apply(works=[dict(uid='comp',title='Collection',is_compilation=True,contains=['child',self.uid],status='confirmed'),dict(uid='child',title='Child',status='confirmed')])
        self.assertEqual(self.db.conn.execute('SELECT count(*) FROM work_contents').fetchone()[0],2)
        self.apply(works=[dict(uid='comp',contains=[],status='confirmed')]);self.assertEqual(self.db.conn.execute('SELECT count(*) FROM work_contents').fetchone()[0],0)

    def test_invalid_references_cycles_duplicates_fail_before_backup(self):
        invalid=[dict(format_version=2),dict(format_version=1,works=[self.work(series_uid='missing')]),
                 dict(format_version=1,works=[self.work(contains=['absent'],is_compilation=True)]),
                 dict(format_version=1,works=[self.work(contains=[self.uid],is_compilation=True)]),
                 dict(format_version=1,works=[self.work(title='A'),self.work(title='B')]),
                 dict(format_version=1,works=[dict(uid='new',title='N',status='proposed')],release_links=[dict(uid=self.game['uid'],work_uid='new',status='confirmed')]),
                 dict(format_version=1,series=[dict(uid='s',title='S',status='confirmed',sort_order=True)])]
        for document in invalid:
            before=self.tables();backups=list((self.root/'backups').glob('*'))
            with self.subTest(document=document):
                with self.assertRaises(ValidationError):apply_dictionary(self.db,document)
                self.assertEqual(before,self.tables());self.assertEqual(backups,list((self.root/'backups').glob('*')))

    def test_cycle_validation_uses_locked_effective_state(self):
        self.apply(works=[dict(uid='a',title='A',is_compilation=True,contains=['b'],status='confirmed'),dict(uid='b',title='B',is_compilation=True,status='confirmed')])
        apply_dictionary(self.db,dict(format_version=1,works=[dict(uid='a',title='Locked A',status='confirmed')]),manual=True)
        before=self.tables()
        with self.assertRaises(ValidationError):self.apply(works=[dict(uid='a',contains=[],status='confirmed'),dict(uid='b',contains=['a'],status='confirmed')])
        self.assertEqual(before,self.tables())

    def test_cancellation_rolls_back_dictionary(self):
        stop=[False];before=self.tables()
        doc=dict(format_version=1,series=[dict(uid='s',title='Series',status='confirmed')],works=[self.work(series_uid='s')])
        with self.assertRaises(ImportCancelled):apply_dictionary(self.db,doc,progress=lambda *_:stop.__setitem__(0,True),cancelled=lambda:stop[0])
        self.assertEqual(before,self.tables())

    def test_duplicate_json_keys_and_unknown_versions(self):
        p=self.root/'bad.json';p.write_text('{"format_version":1,"format_version":2}')
        with self.assertRaises(ValidationError):read_dictionary(p)

    def test_export_includes_empty_works_and_sources(self):
        self.apply(works=[dict(uid='placeholder',title='Future',sources=['source'],status='confirmed')])
        document=export_dictionary(self.db);work=next(w for w in document['works'] if w['uid']=='placeholder')
        self.assertEqual(work['sources'],['source']);self.assertEqual(work['contains'],[])
