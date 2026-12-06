"""Catalog import regressions. The personal database is never opened here."""
import hashlib
import json
import sqlite3
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
from openpyxl import Workbook

from wishlist.database import Database, SCHEMA
from wishlist.domain import ValidationError, ImportCancelled
from wishlist.metadata import (read_catalog, plan_catalog, import_catalog, missing_catalog,
                               JP_LOW, JP_HIGH, USD, yen_range)
from wishlist.importer import resolve_review
from wishlist.storage import migrate_database


def sample(key='SH-1',title='Batsugun',platform='Sega Saturn',region='JP',**extra):
    return {'ID':key,'Платформа':platform,'Игра / издание':title,'Регион / где искать':region,
            'Группа портов / повторов':'Batsugun','Категория':'Основной',JP_LOW:1000,JP_HIGH:2000,
            USD:12.34,'Класс комплекта JP':'CIB','Источник цены JP':'https://example.com/game',
            'Проверено JP':'2026-09-19','Примечания':'Обычная б/у; obi отдельно','Уже есть?':'Да',
            'Приоритет':'Ядро','Неизвестная колонка':'Сохранить',**extra}


def workbook(path,rows,headers=None):
    wb=Workbook();ws=wb.active;ws.title='Мастер'
    headers=headers or list(rows[0])
    ws.append(['Каталог']);ws.append([]);ws.append(headers)
    for row in rows:ws.append([row.get(k) for k in headers])
    wb.save(path);wb.close();return path


class MetadataTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.db=Database(self.root/'collection.db');self.path=self.root/'input.xlsx'
    def tearDown(self):self.db.close();self.tmp.cleanup()
    def load(self,rows):
        workbook(self.path,rows);return import_catalog(self.db,self.path)
    def gid(self,key='SH-1'):
        return self.db.conn.execute('SELECT game_id FROM catalog_rows WHERE source_key=?',(key,)).fetchone()[0]
    def count(self,table):return self.db.conn.execute('SELECT count(*) FROM '+table).fetchone()[0]
    def prices(self):
        return {r['currency']:{k:r[k] for k in ('low_minor','high_minor','condition','offer_type','source_url','checked_at','notes','region')}
                for r in self.db.conn.execute('''SELECT q.* FROM catalog_rows c JOIN price_observations q
                    ON q.snapshot_id=c.current_snapshot_id WHERE c.source_key='SH-1' ''')}
    def tables(self,names):
        return {name:[tuple(r) for r in self.db.conn.execute('SELECT * FROM '+name+' ORDER BY rowid')] for name in names}

    def test_read_preview_and_import_do_not_change_source_or_personal_choices(self):
        workbook(self.path,[sample()]);before=self.path.read_bytes()
        file=read_catalog(self.path);_,preview=plan_catalog(self.db,file)
        self.assertEqual(preview.games_created,1);self.assertEqual(self.count('imports'),0)
        self.assertFalse((self.root/'backups').exists())
        report=import_catalog(self.db,self.path);self.assertEqual(report.games_created,1)
        self.assertEqual(before,self.path.read_bytes());self.assertEqual(self.count('ownership'),0);self.assertEqual(self.count('wishlist'),0)
        g=self.db.game(self.gid());self.assertEqual(g['jp_price'],'¥1 000–2 000')
        self.assertIn('example.com',g['jp_tooltip']);self.assertIn('2026-09-19',g['jp_tooltip'])
        self.assertIn('Неизвестная колонка: Сохранить',g['extra_info'])
        self.assertEqual(self.db.query_games(pack='shmups')[0]['id'],g['id'])
        self.assertEqual(self.db.query_games(search='obi')[0]['id'],g['id'])
        self.assertEqual(self.db.conn.execute("SELECT low_minor FROM price_observations WHERE currency='USD'").fetchone()[0],1234)

    def test_price_search_dash_is_unknown_and_keeps_search_note(self):
        note='Цена JP и USD не найдена при проверке 2026-09-28.'
        workbook(self.path,[sample(**{JP_LOW:'—',JP_HIGH:'—',USD:'—','Примечания':note})])
        parsed=read_catalog(self.path).rows[0]
        self.assertEqual((parsed['raw'][JP_LOW],parsed['raw'][JP_HIGH],parsed['raw'][USD]),('—','—','—'))
        self.assertTrue(all(q['low_minor'] is None and q['high_minor'] is None for q in parsed['payload']['quotes']))
        import_catalog(self.db,self.path)
        self.assertEqual(self.db.game(self.gid())['jp_price'],'—')
        self.assertIn(note,self.db.game(self.gid())['extra_info'])
        self.assertEqual(self.db.conn.execute('SELECT count(*) FROM price_observations WHERE low_minor IS NOT NULL OR high_minor IS NOT NULL').fetchone()[0],0)

    def test_repeat_reorder_rename_and_history_with_manual_protection(self):
        rows=[sample(),sample('SH-2','Batsugun Saturn Tribute','Nintendo Switch')]
        self.load(rows);ids={r['source_key']:r['game_id'] for r in self.db.conn.execute('SELECT * FROM catalog_rows')}
        gid=ids['SH-1'];self.db.group_games([gid],'Моя группа')
        self.db.save_game({**self.db.game(gid),'notes':'Личная заметка'},{'wanted':1,'priority':'core','max_comfort_price_cents':999},gid)
        self.db.add_ownership(gid,{'condition':'CIB','cost_basis_cents':700,'local_notes':'Моя покупка'})
        snapshot_count=self.count('metadata_snapshots');r=import_catalog(self.db,self.path)
        self.assertEqual((r.games_created,r.changed),(0,0));self.assertEqual(self.count('metadata_snapshots'),snapshot_count)
        rows[0][JP_LOW]=0;rows[0][JP_HIGH]=None;rows[0]['Примечания']='Новые данные'
        renamed=self.root/'renamed.xlsx';workbook(renamed,rows[::-1]);r=import_catalog(self.db,renamed)
        self.assertEqual(r.games_created,0);self.assertEqual(self.count('games'),2)
        self.assertEqual(ids,{r['source_key']:r['game_id'] for r in self.db.conn.execute('SELECT * FROM catalog_rows')})
        g=self.db.game(gid);self.assertEqual(g['jp_price'],'от ¥0');self.assertEqual(g['canonical_title'],'Моя группа')
        self.assertEqual((g['notes'],g['priority'],g['max_comfort_price_cents']),('Личная заметка','core',999))
        self.assertEqual(self.db.ownership(1)['local_notes'],'Моя покупка');self.assertGreater(self.count('metadata_snapshots'),snapshot_count)
        rows[0][JP_LOW]=None;self.load(rows);self.assertEqual(self.db.game(gid)['jp_price'],'от ¥0')

    def test_usd_keeps_its_own_source_and_does_not_inherit_jp_offer_type(self):
        self.load([sample(**{'Источник USD':'https://example.com/usd','Тип цены JP':'Японский магазин'})])
        quotes=self.prices()
        self.assertEqual(quotes['USD']['source_url'],'https://example.com/usd')
        self.assertEqual(quotes['USD']['offer_type'],'')
        self.assertEqual(quotes['JPY']['offer_type'],'Японский магазин')

    def test_unknown_prices_retain_entire_observation_and_original_source_history(self):
        self.load([sample(**{'Источник USD':'https://example.com/usd','Проверено USD':'2026-09-19'})])
        prices=self.prices();history=self.tables(('metadata_snapshots','price_observations'))
        for unknown in (None,'—'):
            raw=sample(**{JP_LOW:unknown,JP_HIGH:unknown,USD:unknown,'Проверено JP':'2026-09-28',
                          'Проверено USD':'2026-09-28','Примечания':'Ничего не найдено',
                          'Источник цены JP':'https://example.com/empty','Класс комплекта JP':'Loose'})
            self.load([raw]);self.assertEqual(self.prices(),prices)
            current=self.db.conn.execute('SELECT raw_json FROM metadata_snapshots ORDER BY id DESC LIMIT 1').fetchone()[0]
            self.assertEqual(json.loads(current)[JP_LOW],unknown)
            game=self.db.game(self.gid())
            self.assertEqual(game['jp_price'],'¥1 000–2 000')
            self.assertIn('Сохранённая оценка USD: $12.34',game['extra_info'])
            self.assertIn('Ничего не найдено',game['extra_info'])
            self.assertIn('2026-09-19',game['jp_tooltip'])
        for name,rows in history.items():self.assertEqual(self.tables((name,))[name][:len(rows)],rows)
        before=self.tables(('metadata_snapshots','price_observations'))
        report=import_catalog(self.db,self.path)
        self.assertEqual(report.changed,0);self.assertEqual(self.tables(before),before)

    def test_price_currencies_update_independently_and_range_is_replaced_as_a_whole(self):
        self.load([sample(**{'Проверено USD':'2026-09-19'})]);usd=self.prices()['USD']
        self.load([sample(**{JP_LOW:None,JP_HIGH:500,USD:None,'Проверено JP':'2026-09-28','Класс комплекта JP':'Loose'})])
        self.assertEqual(self.db.game(self.gid())['jp_price'],'до ¥500')
        self.assertEqual(self.prices()['JPY']['condition'],'Loose');self.assertEqual(self.prices()['USD'],usd)
        yen=self.prices()['JPY']
        self.load([sample(**{JP_LOW:None,JP_HIGH:None,USD:0,'Проверено USD':'2026-09-28'})])
        self.assertEqual(self.prices()['JPY'],yen);self.assertEqual(self.prices()['USD']['low_minor'],0)
        self.load([sample(**{JP_LOW:0,JP_HIGH:0,USD:0,'Проверено JP':'2026-09-28','Проверено USD':'2026-09-28'})])
        self.assertEqual(self.db.game(self.gid())['jp_price'],'¥0')

    def test_older_or_undated_prices_cannot_replace_dated_research(self):
        self.load([sample(**{'Проверено JP':'2026-09-28T00:00:00','Проверено USD':'28.09.2026'})])
        prices=self.prices()
        for stamp in ('2026-09-27',None,'неизвестно'):
            self.load([sample(**{JP_LOW:8,JP_HIGH:9,USD:0,'Проверено JP':stamp,'Проверено USD':stamp})])
            self.assertEqual(self.prices(),prices)
        self.load([sample(**{JP_LOW:8,JP_HIGH:9,USD:0,'Проверено JP':'28.09.2026','Проверено USD':'2026-09-28'})])
        self.assertEqual(self.db.game(self.gid())['jp_price'],'¥8–9')
        self.assertEqual(self.prices()['USD']['low_minor'],0)

    def test_price_update_leaves_all_personal_tables_unchanged(self):
        self.load([sample()]);gid=self.gid()
        self.db.group_games([gid],'Ручная группа')
        self.db.save_game({**self.db.game(gid),'title':'Ручное название','notes':'Личное'},
                         {'wanted':1,'priority':'high','notes':'Желание','max_comfort_price_cents':555},gid)
        self.db.add_ownership(gid,{'condition':'CIB','quantity':2,'cost_basis_cents':777,'market_price_cents':888,'local_notes':'Покупка'})
        self.db.update_ownership(1,{'market_price_cents':999})
        self.db.set_active(1,False)
        self.db.alias(gid,{'title':'Alias','platform':'Sega Saturn','region':'JP'},'manual')
        before=self.tables(('games','works','series','work_contents','wishlist','ownership','game_aliases','settings','pack_work_groups'))
        self.load([sample(**{JP_LOW:3,JP_HIGH:4,'Проверено JP':'2026-09-28','Уже есть?':'Нет','Приоритет':'Низкий'})])
        self.assertEqual(self.tables(before),before)
        self.assertEqual(self.db.game(gid)['jp_price'],'¥3–4')

    def test_failed_price_refresh_rolls_back_existing_prices_history_and_decisions(self):
        self.load([sample(),sample('SH-2',region='неизвестно')])
        resolve_review(self.db,self.db.reviews()[0]['id'],'ignore')
        names=[r[0] for r in self.db.conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        before=self.tables(names)
        workbook(self.path,[sample(**{JP_LOW:2}),sample('SH-2',region='неизвестно',**{JP_LOW:3})])
        def fail(*_):raise RuntimeError('Сбой после записи')
        with self.assertRaisesRegex(RuntimeError,'Сбой'):
            import_catalog(self.db,self.path,progress=fail)
        self.assertEqual(self.tables(names),before)

    def test_retained_price_does_not_cross_release_identity(self):
        self.load([sample()]);old_gid=self.gid()
        self.load([sample(platform='Nintendo Switch',**{JP_LOW:None,JP_HIGH:None,USD:None})])
        self.assertEqual(self.db.game(old_gid)['jp_price'],'¥1 000–2 000')
        resolve_review(self.db,self.db.reviews()[0]['id'],'separate')
        self.assertEqual(self.db.game(self.gid())['jp_price'],'—')

    def test_unresolved_row_retains_research_until_binding_is_accepted(self):
        self.load([sample(region='не подтверждён')])
        self.load([sample(region='не подтверждён',**{JP_LOW:'—',JP_HIGH:'—'})])
        resolve_review(self.db,self.db.reviews()[0]['id'],'separate')
        self.assertEqual(self.db.game(self.gid())['jp_price'],'¥1 000–2 000')

    def test_missing_and_returning_never_delete(self):
        self.load([sample(),sample('SH-2','Another')]);gid=self.gid('SH-2')
        self.load([sample()]);self.assertEqual(len(missing_catalog(self.db)),1)
        self.assertIn('Нет в последнем импорте',self.db.game(gid)['extra_info'])
        self.load([sample(),sample('SH-2','Another')]);self.assertEqual(missing_catalog(self.db),[])
        self.assertEqual(self.count('games'),2)

    def test_empty_snapshot_has_missing_without_deleting(self):
        self.load([sample()]);workbook(self.path,[],list(sample()))
        report=import_catalog(self.db,self.path);self.assertEqual(report.missing,1);self.assertEqual(self.count('games'),1)

    def test_invalid_files_leave_no_backups_archives_or_database_rows(self):
        invalid=[[sample(),sample()], [sample(**{JP_LOW:-1})], [sample(**{JP_LOW:1.5})],
                 [sample(**{JP_LOW:3000})], [sample(**{USD:'NaN'})], [sample(**{JP_LOW:'=1+1'})]]
        for rows in invalid:
            with self.subTest(rows=rows):
                workbook(self.path,rows)
                with self.assertRaises(ValidationError):import_catalog(self.db,self.path)
                self.assertEqual(self.count('imports'),0);self.assertEqual(self.count('games'),0)
                self.assertFalse((self.root/'backups').exists());self.assertFalse((self.root/'imports').exists())
        workbook(self.path,[],['Название','Платформа'])
        with self.assertRaises(ValidationError):import_catalog(self.db,self.path)

    def test_cancel_mid_transaction_rolls_back_every_row(self):
        workbook(self.path,[sample(str(i),'Game '+str(i)) for i in range(80)])
        cancelled=[False]
        with self.assertRaises(ImportCancelled):
            import_catalog(self.db,self.path,progress=lambda *_:cancelled.__setitem__(0,True),cancelled=lambda:cancelled[0])
        for table in ('imports','games','catalog_packs','catalog_rows','metadata_snapshots','price_observations'):
            self.assertEqual(self.count(table),0)

    def test_ambiguous_region_reviews_and_ignored_decisions_persist(self):
        self.load([sample(region='JP / US / EU')]);self.assertEqual(self.count('games'),0)
        review=self.db.reviews()[0];self.assertEqual(json.loads(review['payload_json'])['game']['region'],'')
        resolve_review(self.db,review['id'],'ignore');self.load([sample(region='JP / US / EU',**{JP_LOW:2})])
        self.assertEqual(self.db.reviews(),[]);self.assertEqual(self.count('games'),0)

    def test_identity_conflict_keeps_old_snapshot_until_confirmed(self):
        self.load([sample()]);gid=self.gid()
        row=sample(platform='Nintendo Switch',**{JP_LOW:3});self.load([row])
        self.assertEqual(self.db.game(gid)['jp_price'],'¥1 000–2 000');self.assertEqual(self.count('games'),1)
        self.assertEqual(len(self.db.reviews()),1);resolve_review(self.db,self.db.reviews()[0]['id'],'separate')
        new=self.gid();self.assertNotEqual(new,gid);self.assertEqual(self.db.game(new)['jp_price'],'¥3–2 000')
        self.load([row]);self.assertEqual(self.count('games'),2);self.assertEqual(self.db.reviews(),[])
        row['Платформа']='PlayStation 4';self.load([row]);self.assertEqual(len(self.db.reviews()),1)

    def test_existing_release_link_and_review_resolution_create_no_ownership(self):
        gid=self.db.save_game({'title':'Batsugun','platform':'Sega Saturn','region':'JP'},{'wanted':0})
        self.load([sample()]);self.assertEqual(self.gid(),gid)
        self.load([sample(),sample('SH-2',region='не подтверждён')])
        resolve_review(self.db,self.db.reviews()[0]['id'],'link',gid)
        self.assertEqual(self.gid('SH-2'),gid);self.assertEqual(self.count('ownership'),0)
        self.load([sample(),sample('SH-2',region='не подтверждён')]);self.assertEqual(self.count('games'),1)

    def test_same_titles_from_distinct_packs_do_not_merge_work_identity(self):
        self.load([sample()]);workbook(self.path,[sample(platform='PlayStation 4')])
        import_catalog(self.db,self.path,pack_uid='other',pack_title='Другой')
        self.assertEqual(self.count('works'),2)

    def test_duplicate_source_rows_share_release_and_do_not_multiply_prices(self):
        self.load([sample(),sample('SH-2')]);self.assertEqual(self.count('games'),1)
        self.assertEqual(self.db.game(self.gid())['jp_price'],'¥1 000–2 000')

    def test_expected_sha_rejects_changed_file(self):
        workbook(self.path,[sample()]);sha=read_catalog(self.path).sha256
        workbook(self.path,[sample(**{JP_LOW:0})])
        with self.assertRaises(ValidationError):import_catalog(self.db,self.path,expected_sha=sha)
        self.assertEqual(self.count('imports'),0)

    def test_export_and_transfer_keep_metadata_and_archives(self):
        self.load([sample()]);out=self.root/'export.zip';self.db.export_bundle(out)
        with zipfile.ZipFile(out) as z:
            tables=json.loads(z.read('all_data.json'))['tables'];self.assertEqual(len(tables['catalog_rows']),1)
            self.assertEqual(len(tables['price_observations']),2)
        (self.root/'metadata').mkdir();(self.root/'metadata'/'source.xlsx').write_bytes(self.path.read_bytes())
        (self.root/'dictionaries').mkdir();(self.root/'dictionaries'/'a.json').write_text('{}')
        target=self.root/'moved'/'copy.db';migrate_database(self.db.path,target)
        self.assertTrue((target.parent/'metadata'/'source.xlsx').exists());self.assertTrue((target.parent/'dictionaries'/'a.json').exists())
        other=Database(target)
        try:self.assertEqual(other.game(self.gid())['jp_price'],'¥1 000–2 000')
        finally:other.close()

    def test_yen_ranges(self):
        self.assertEqual(yen_range(None,None),'—');self.assertEqual(yen_range(0,0),'¥0')
        self.assertEqual(yen_range(None,100),'до ¥100');self.assertEqual(yen_range(100,None),'от ¥100')


class Schema3Tests(unittest.TestCase):
    def make_v2(self,path):
        db=Database(path);gid=db.save_game({'title':'Test','platform':'PS3'},{'wanted':1})
        db.add_ownership(gid,{'condition':'CIB','local_notes':'ручное','cost_basis_cents':0});db.set_active(1,False)
        target=path.parent/'v2.db';conn=sqlite3.connect(target);conn.executescript(SCHEMA+';PRAGMA user_version=2;')
        before={}
        for table in ('works','games','wishlist','ownership','imports','reviews','pc_rows','game_aliases','settings'):
            cols=[r[1] for r in conn.execute('PRAGMA table_info('+table+')')]
            rows=[tuple(r) for r in db.conn.execute('SELECT '+','.join(cols)+' FROM '+table)]
            before[table]=(cols,rows)
            conn.executemany('INSERT INTO '+table+'('+','.join(cols)+') VALUES('+','.join('?' for _ in cols)+')',rows)
        conn.commit();conn.close();db.close();return target,before

    def test_v2_preserved_and_uid_stable_with_readable_backup(self):
        with tempfile.TemporaryDirectory() as t:
            path,before=self.make_v2(Path(t)/'new.db');db=Database(path)
            for table,(cols,rows) in before.items():self.assertEqual([tuple(r) for r in db.conn.execute('SELECT '+','.join(cols)+' FROM '+table)],rows)
            uid=db.game(1)['uid'];self.assertEqual(db.conn.execute('PRAGMA foreign_key_check').fetchall(),[]);db.close()
            backups=list((path.parent/'backups').glob('*before_schema_3.db'));self.assertEqual(len(backups),1)
            old=sqlite3.connect(backups[0]);self.assertEqual(old.execute('PRAGMA user_version').fetchone()[0],2);old.close()
            db=Database(path);self.assertEqual(db.game(1)['uid'],uid);db.close()

    def test_schema3_failure_leaves_v2_intact(self):
        from wishlist.schema3 import DDL
        with tempfile.TemporaryDirectory() as t:
            path,before=self.make_v2(Path(t)/'new.db')
            with patch('wishlist.schema3.DDL',DDL+['INVALID SQL']):
                with self.assertRaises(sqlite3.Error):Database(path)
            db=sqlite3.connect(path);self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],2)
            for table,(cols,rows) in before.items():self.assertEqual(db.execute('SELECT '+','.join(cols)+' FROM '+table).fetchall(),rows)
            self.assertNotIn('uid',[r[1] for r in db.execute('PRAGMA table_info(games)')]);db.close()
