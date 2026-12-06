"""Agent exchange regression tests. Only fresh temporary databases and XLSX files."""
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from wishlist.database import Database
from wishlist.domain import ValidationError,ImportCancelled
from wishlist.catalog_format import workbook_bytes,filename
from wishlist.metadata import import_catalog,read_catalog
from wishlist.handoff import export_handoff,preview_handoff,import_handoff,recover_files,digest,fingerprint
from tests.test_metadata import sample,workbook


class HandoffTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.db=Database(self.root/'collection.db')
        self.source=workbook(self.root/'legacy.xlsx',[sample(),sample('SH-2','Other','PS3',region='JP / US',**{'Группа портов / повторов':'Other'})])
        import_catalog(self.db,self.source)
    def tearDown(self):self.db.close();self.tmp.cleanup()
    def package(self):return export_handoff(self.db,self.root/'task.zip')
    def result(self,task,edit=None,decisions=None,dictionary=None):
        with zipfile.ZipFile(task) as z:files={n:z.read(n) for n in z.namelist()}
        if edit:
            from openpyxl import load_workbook
            wb=load_workbook(io.BytesIO(files['shmups_audited.xlsx']));edit(wb)
            out=io.BytesIO();wb.save(out);wb.close();files['shmups_audited.xlsx']=out.getvalue()
        if decisions is not None:files['decisions.json']=json.dumps(decisions).encode()
        if dictionary:
            d=json.loads(files['dictionary.json']);dictionary(d);files['dictionary.json']=json.dumps(d).encode()
        path=self.root/'result.zip'
        with zipfile.ZipFile(path,'w') as z:
            for name,value in files.items():z.writestr(name,value)
        return path
    def decision(self,**kw):return dict(pack_uid='shmups',source_key='SH-2',action='accept',game_uid=None,note='Регион подтверждён.',sources=['https://example.com/source'],**kw)
    def test_format_roundtrip_prices_unknown_extra_and_literal_formula(self):
        raw=sample();raw['Примечания']='=literal';raw['Цена JP от, ¥']='extra original';raw['Издание']='Limited';raw['Тип версии']='port'
        p=self.root/'other_audited.xlsx';p.write_bytes(workbook_bytes([raw],'other','Другой каталог'))
        c=read_catalog(p);self.assertEqual(c.info['ID каталога'],'other');self.assertEqual(c.rows[0]['raw']['Примечания'],'=literal')
        self.assertEqual(c.rows[0]['raw']['Цена JP от, ¥'],'extra original');self.assertEqual(c.rows[0]['payload']['quotes'][0]['low_minor'],1000)
        self.assertEqual(c.rows[0]['payload']['game']['edition'],'Limited Edition')
        r=import_catalog(self.db,p);self.assertEqual(r.need_review,0)
        self.assertEqual(self.db.conn.execute("SELECT title FROM catalog_packs WHERE uid='other'").fetchone()[0],'Другой каталог')
    def test_unknown_format_and_duplicate_headers_rejected(self):
        from openpyxl import load_workbook
        p=self.root/'bad.xlsx';p.write_bytes(workbook_bytes([sample()],'pack','Пак'))
        w=load_workbook(p);w['Сведения']['B2']=2;w.save(p);w.close()
        before=len(list((self.root/'backups').glob('*')))
        with self.assertRaises(ValidationError):import_catalog(self.db,p)
        self.assertEqual(len(list((self.root/'backups').glob('*'))),before)
    def test_preview_is_read_only_and_accept_updates_db_and_xlsx(self):
        task=self.package();path=self.result(task,lambda w:w['Каталог'].__setitem__('D3','JP'),[self.decision()])
        before=fingerprint(self.db);backups=len(list((self.root/'backups').glob('*')))
        report,sha=preview_handoff(self.db,path)
        self.assertEqual(report.accepted,1);self.assertEqual(fingerprint(self.db),before)
        self.assertEqual(len(list((self.root/'backups').glob('*'))),backups)
        self.assertFalse((self.root/'metadata').exists())
        import_handoff(self.db,path,sha)
        self.assertEqual(self.db.stats()['copies'],0);self.assertEqual(len(self.db.reviews()),0)
        curated=read_catalog(self.root/'metadata'/'shmups_audited.xlsx')
        self.assertEqual(curated.rows[1]['payload']['game']['region'],'JP')
        self.assertEqual(self.db.conn.execute('PRAGMA foreign_key_check').fetchall(),[])
        with self.assertRaisesRegex(ValidationError,'уже применён'):import_handoff(self.db,path)
    def test_defer_preserves_queue_and_unresolved_data(self):
        path=self.result(self.package());r=import_handoff(self.db,path)
        self.assertEqual(r.deferred,1);self.assertEqual(len(self.db.query_games()),1)
        self.assertEqual(len(read_catalog(self.root/'metadata'/'shmups_audited.xlsx').rows),2)
    def test_handoff_cannot_clear_prices_with_empty_research(self):
        def edit(wb):
            ws=wb['Каталог'];headers={c.value:c.column for c in ws[1]}
            for name in ('Цена JP от, ¥','Цена JP до, ¥','Цена CIB, $'):
                ws.cell(2,headers[name]).value='—'
            ws.cell(2,headers['Примечания']).value='Новая проверка без найденных цен'
        path=self.result(self.package(),edit)
        import_handoff(self.db,path)
        game=self.db.query_games()[0]
        self.assertEqual(game['jp_price'],'¥1 000–2 000')
        self.assertIn('Сохранённая оценка USD: $12.34',game['extra_info'])
        # The returned source still records the unsuccessful search truthfully.
        raw=read_catalog(self.root/'metadata'/'shmups_audited.xlsx').rows[0]['raw']
        self.assertEqual(raw['Япония: от, JPY'],'—')
    def test_missing_row_invalid_decision_and_unknown_uid_fail_without_writes(self):
        task=self.package();before=fingerprint(self.db)
        bad=self.result(task,lambda w:w['Каталог'].delete_rows(3))
        with self.assertRaises(ValidationError):preview_handoff(self.db,bad)
        invalid=self.decision();invalid['game_uid']='missing';invalid['action']='link'
        bad=self.result(task,lambda w:w['Каталог'].__setitem__('D3','JP'),[invalid])
        with self.assertRaises(ValidationError):import_handoff(self.db,bad)
        self.assertEqual(fingerprint(self.db),before);self.assertFalse((self.root/'metadata').exists())
    def test_database_source_and_preview_changes_reject_result(self):
        path=self.result(self.package());self.db.add_ownership(1,{'condition':'CIB'})
        with self.assertRaisesRegex(ValidationError,'База изменилась'):preview_handoff(self.db,path)
    def test_source_edit_rejects_result(self):
        folder=self.root/'metadata';folder.mkdir();source=folder/'legacy.xlsx';source.write_bytes(self.source.read_bytes())
        path=self.result(self.package());source.write_bytes(b'changed')
        with self.assertRaisesRegex(ValidationError,'XLSX изменился'):preview_handoff(self.db,path)
    def test_newer_curated_source_rows_are_included(self):
        folder=self.root/'metadata';folder.mkdir()
        workbook(folder/'legacy.xlsx',[sample(),sample('NEW','New entry')])
        task=self.package()
        with zipfile.ZipFile(task) as z:
            manifest=json.loads(z.read('manifest.json'))
            self.assertEqual(set(manifest['catalogs'][0]['keys']),{'SH-1','SH-2','NEW'})
    def test_dictionary_changes_return_to_curated_workbook(self):
        wid=self.db.game(1)['work_uid']
        def edit(d):
            d['series']=[dict(uid='series',title='Серия',status='confirmed')]
            d['works']=[dict(uid=wid,title='Новое общее имя',series_uid='series',status='confirmed')]
        path=self.result(self.package(),dictionary=edit);import_handoff(self.db,path)
        raw=read_catalog(self.root/'metadata'/'shmups_audited.xlsx').rows[0]['raw']
        self.assertEqual(raw['Группа портов / повторов'],'Новое общее имя');self.assertEqual(raw['Серия'],'Серия')
        self.assertEqual(self.db.game(1)['canonical_title'],'Новое общее имя')
    def test_manual_identity_is_not_overwritten(self):
        self.db.save_game({**self.db.game(1),'title':'Ручное имя'},{'wanted':True,'notes':'Личное'},1)
        decision=self.decision();decision['source_key']='SH-1'
        path=self.result(self.package(),lambda w:w['Каталог'].__setitem__('B2','Новое имя'),[decision])
        with self.assertRaisesRegex(ValidationError,'Ручные поля'):import_handoff(self.db,path)
        self.assertEqual(self.db.game(1)['title'],'Ручное имя')
    def test_file_failure_rolls_back_database_and_restores_files(self):
        target=self.root/'metadata'/'shmups_audited.xlsx';target.parent.mkdir();target.write_bytes(workbook_bytes([sample(),sample('SH-2','Other','PS3',region='JP / US')],'shmups','Шмапы'))
        original=target.read_bytes();path=self.result(self.package());before=fingerprint(self.db)
        with patch('wishlist.handoff.os.replace',side_effect=PermissionError('Excel opened file')):
            with self.assertRaises(PermissionError):import_handoff(self.db,path)
        self.assertEqual(fingerprint(self.db),before);self.assertEqual(target.read_bytes(),original)
        self.assertFalse((self.root/'handoffs'/'pending.json').exists())
    def test_error_after_replacement_restores_database_and_file(self):
        target=self.root/'metadata'/'shmups_audited.xlsx';target.parent.mkdir();original=workbook_bytes([sample()],'shmups','Шмапы');target.write_bytes(original)
        path=self.result(self.package());before=fingerprint(self.db);real=self.db.set_setting
        def fail(key,value):
            if key.startswith('handoff_applied:'):raise RuntimeError('commit interruption')
            return real(key,value)
        with patch.object(self.db,'set_setting',side_effect=fail):
            with self.assertRaises(RuntimeError):import_handoff(self.db,path)
        self.assertEqual(fingerprint(self.db),before);self.assertEqual(target.read_bytes(),original)
    def test_cancellation_before_write_preserves_data(self):
        path=self.result(self.package());before=fingerprint(self.db)
        with self.assertRaises(ImportCancelled):import_handoff(self.db,path,cancelled=lambda:True)
        self.assertEqual(fingerprint(self.db),before)

    def test_restart_recovery_uses_commit_marker(self):
        folder=self.root/'handoffs'/'recovery';folder.mkdir(parents=True)
        target=self.root/'metadata'/'shmups_audited.xlsx';target.parent.mkdir()
        old=folder/'old.xlsx';old.write_bytes(b'old');new=folder/'new.xlsx';new.write_bytes(b'new')
        entry=dict(target='metadata/shmups_audited.xlsx',old='handoffs/recovery/old.xlsx',new='handoffs/recovery/new.xlsx',old_sha=digest(b'old'),new_sha=digest(b'new'))
        journal=folder.parent/'pending.json'
        # Crash after replacing XLSX, before committing SQLite.
        target.write_bytes(b'new');journal.write_text(json.dumps(dict(job_id='recovery',files=[entry])))
        recover_files(self.db);self.assertEqual(target.read_bytes(),b'old');self.assertFalse(journal.exists())
        # Committed SQLite remains authoritative after an interrupted final cleanup.
        self.db.set_setting('handoff_applied:recovery',True);target.write_bytes(b'old')
        journal.write_text(json.dumps(dict(job_id='recovery',files=[entry])))
        recover_files(self.db);self.assertEqual(target.read_bytes(),b'new')

    def test_resolved_manual_wishlist_and_archived_copy_survive(self):
        oid=self.db.add_ownership(1,dict(condition='CIB',cost_basis_cents=456,local_notes='Личное'))
        self.db.set_active(oid,False);self.db.save_game(self.db.game(1),dict(wanted=1,priority='core',notes='Желание'),1)
        old=self.db.ownership(oid);path=self.result(self.package());import_handoff(self.db,path)
        self.assertEqual(self.db.ownership(oid),old);self.assertEqual(self.db.game(1)['wishlist_notes'],'Желание')


if __name__=='__main__':unittest.main()
