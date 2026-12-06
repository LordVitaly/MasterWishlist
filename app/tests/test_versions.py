"""Game families, migration and release isolation. All databases are temporary."""
import csv
import json
import sqlite3
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from wishlist.database import Database, SCHEMA, WORK_SCHEMA, WORK_CONSTRAINTS
from wishlist.domain import ValidationError
from wishlist.grouping import group_rows
from wishlist.importer import import_csv, ImportOptions
from wishlist.storage import migrate_database
from tests.test_core import pc_row


def legacy_schema():
    # Version 1 had the same release/copy/import tables, without the family extension.
    return (SCHEMA.replace(WORK_SCHEMA,'').replace(WORK_CONSTRAINTS,'')
            .replace(' work_id INTEGER REFERENCES works(id),\n','')
            .replace(" version_kind TEXT NOT NULL DEFAULT '' CHECK(version_kind IN ('','original','port','remaster','remake','rerelease','other')),\n",''))


class VersionTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.db=Database(self.root/'collection.db')
    def tearDown(self):
        self.db.close();self.tmp.cleanup()
    def game(self,title='Journey',platform='PS3',**fields):
        return self.db.save_game({'title':title,'platform':platform,**fields},{'wanted':1})
    def csv(self,rows):
        path=self.root/'input.csv'
        with path.open('w',encoding='utf-8',newline='') as f:
            writer=csv.DictWriter(f,list(rows[0]));writer.writeheader();writer.writerows(rows)
        return path
    def make_legacy(self):
        first=self.game(region='PAL',pricecharting_id='123')
        second=self.game(platform='PS4',region='JP',edition='Limited')
        own=self.db.add_ownership(first,{'condition':'CIB','quantity':2,'cost_basis_cents':101,'local_notes':'Личное'})
        self.db.alias(first,{'title':'Journey alias','platform':'PS3','region':'PAL'})
        self.db.set_active(own,False)
        # Include both a pending decision and a linked imported copy in the v1 fixture.
        import_csv(self.db,self.csv([pc_row(title='Journey'),pc_row(id='2',title='Another Game')]),
                   'pricecharting',ImportOptions(id_mode='collection',fuzzy=False))
        path=self.root/'legacy'/'v1.db';path.parent.mkdir()
        old=sqlite3.connect(path);old.executescript(legacy_schema()+'\nPRAGMA user_version=1;')
        tables=('settings','games','wishlist','imports','ownership','pc_rows','game_aliases','reviews')
        before={}
        for table in tables:
            columns=[r[1] for r in old.execute(f'PRAGMA table_info({table})')]
            rows=[tuple(r) for r in self.db.conn.execute('SELECT '+','.join(columns)+' FROM '+table)]
            before[table]=(columns,rows)
            old.executemany('INSERT INTO '+table+'('+','.join(columns)+') VALUES('+','.join('?' for _ in columns)+')',rows)
        old.commit();old.close()
        return path,before,first,second
    def test_migration_preserves_all_existing_columns_and_backup(self):
        path,before,first,second=self.make_legacy()
        db=Database(path)
        try:
            self.assertEqual(db.conn.execute('PRAGMA user_version').fetchone()[0],3)
            self.assertEqual(db.game(first)['work_id'],db.game(second)['work_id'])
            for table,(columns,rows) in before.items():
                self.assertEqual([tuple(r) for r in db.conn.execute('SELECT '+','.join(columns)+' FROM '+table)],rows)
            self.assertEqual(db.conn.execute('PRAGMA integrity_check').fetchone()[0],'ok')
            self.assertEqual(db.conn.execute('PRAGMA foreign_key_check').fetchall(),[])
            backups=list((path.parent/'backups').glob('*before_schema_2.db'));self.assertEqual(len(backups),1)
            old=sqlite3.connect(backups[0])
            try:self.assertEqual(old.execute('PRAGMA user_version').fetchone()[0],1)
            finally:old.close()
        finally:db.close()
        db=Database(path);db.close()
        self.assertEqual(len(list((path.parent/'backups').glob('*before_schema_2.db'))),1)
    def test_migration_failure_rolls_back_ddl_and_rows(self):
        path,before,_,_=self.make_legacy()
        with patch.object(Database,'_work_id',side_effect=RuntimeError('Interrupted migration')):
            with self.assertRaises(RuntimeError):Database(path)
        conn=sqlite3.connect(path)
        try:
            self.assertEqual(conn.execute('PRAGMA user_version').fetchone()[0],1)
            self.assertIsNone(conn.execute("SELECT name FROM sqlite_master WHERE name='works'").fetchone())
            self.assertNotIn('work_id',[r[1] for r in conn.execute('PRAGMA table_info(games)')])
            for table,(columns,rows) in before.items():
                self.assertEqual(conn.execute('SELECT '+','.join(columns)+' FROM '+table).fetchall(),rows)
        finally:conn.close()
    def test_external_legacy_copy_can_upgrade_without_changing_original(self):
        path,_,_,_=self.make_legacy();destination=self.root/'copied'/'collection.db'
        migrate_database(path,destination)
        db=Database(destination)
        try:self.assertEqual(len(db.works()),2)
        finally:db.close()
        conn=sqlite3.connect(path)
        try:self.assertEqual(conn.execute('PRAGMA user_version').fetchone()[0],1)
        finally:conn.close()
    def test_ports_editions_group_but_keep_independent_wishlist_and_copies(self):
        first=self.game(region='PAL');second=self.game(platform='PS4',region='JP',edition='Limited')
        self.db.add_ownership(first,{'condition':'CIB','quantity':2,'cost_basis_cents':101})
        self.assertEqual(self.db.game(first)['work_id'],self.db.game(second)['work_id'])
        self.assertEqual(self.db.game(second)['qty'],0)
        self.assertEqual(len(self.db.query_games(scope='not_owned')),1)
        row=group_rows(self.db.query_games())[0]
        self.assertEqual((row['qty'],row['cost_total'],len(row['members'])),(2,202,2))
        self.assertEqual(self.db.stats()['releases'],2)
    def test_explicit_title_and_kind_export_roundtrip_and_protected_repeat(self):
        rows=[{'title':'Journey Remastered','platform':'PS4','canonical_title':'Journey','version_kind':'remaster'},
              {'title':'Journey','platform':'PS3','canonical_title':'Journey','version_kind':'original'}]
        path=self.csv(rows);import_csv(self.db,path,'wishlist',ImportOptions(fuzzy=False))
        self.assertEqual(len(self.db.works()),1)
        self.assertEqual(self.db.game(1)['version_kind'],'remaster')
        bundle=self.db.export_bundle(self.root/'out.zip')
        with zipfile.ZipFile(bundle) as z:
            self.assertEqual(len(json.loads(z.read('all_data.json'))['tables']['works']),1)
            exported=self.root/'export.csv';exported.write_bytes(z.read('master_wishlist.csv'))
        other=Database(self.root/'other.db')
        try:
            import_csv(other,exported,'wishlist',ImportOptions(fuzzy=False))
            self.assertEqual(len(other.works()),1)
            self.assertEqual({r['version_kind'] for r in other.query_games()},{'original','remaster'})
        finally:other.close()
        self.db.group_games([1],'Отдельная игра')
        self.db.save_game({**self.db.game(1),'version_kind':'remake'},{'wanted':1},1)
        import_csv(self.db,path,'wishlist',ImportOptions(fuzzy=False))
        self.assertEqual(self.db.game(1)['canonical_title'],'Отдельная игра')
        self.assertEqual(self.db.game(1)['version_kind'],'remake')
        self.assertEqual(len(self.db.query_games()),2)
    def test_group_split_rename_search_and_rollback(self):
        first=self.game();second=self.game('Journey Remastered','PS4')
        self.assertEqual(len(self.db.works()),2)
        self.db.group_games([first,second],'Путешествие')
        self.assertEqual(len({r['work_id'] for r in self.db.query_games()}),1)
        self.assertEqual(len(self.db.works()),3)  # Stable dictionary identities survive regrouping.
        self.assertEqual(len(self.db.query_games(search='путешествие')),2)
        self.assertEqual(len(self.db.query_games(search='remastered')),1)
        self.db.rename_work(self.db.game(first)['work_id'],'Общее имя')
        self.assertEqual(self.db.game(second)['canonical_title'],'Общее имя')
        self.db.group_games([second],'Самостоятельная версия')
        self.assertEqual(len({r['work_id'] for r in self.db.query_games()}),2)
        with self.assertRaises(ValidationError):self.db.group_games([first,99999],'Откат')
        self.assertEqual(self.db.game(first)['canonical_title'],'Общее имя')
        self.assertNotIn('Откат',[w['title'] for w in self.db.works()])
        self.db.rename_work(self.db.game(first)['work_id'],'Самостоятельная версия')
        self.assertNotEqual(self.db.game(first)['work_id'],self.db.game(second)['work_id'])
    def test_group_prices_unknown_zero_archive_and_sort(self):
        first=self.game();second=self.game(platform='PS4');third=self.game('Other')
        self.db.add_ownership(first,{'condition':'CIB','quantity':3,'cost_basis_cents':0,'market_price_cents':100,'market_mode':'total'})
        self.db.add_ownership(second,{'condition':'Loose','quantity':2})
        archived=self.db.add_ownership(second,{'condition':'CIB','cost_basis_cents':9999})
        self.db.set_active(archived,False)
        self.db.add_ownership(third,{'condition':'CIB','cost_basis_cents':200})
        rows=group_rows(self.db.query_games(),sort='cost_total',descending=True)
        self.assertEqual(rows[0]['title'],'Other')
        group=rows[1]
        self.assertEqual((group['qty'],group['cost_total'],group['cost_unknown'],group['market_total']),(5,0,1,100))
        self.assertEqual(len(group_rows(self.db.query_games(platform='PlayStation 4'))),1)
    def test_invalid_kind_rolls_back_entire_import_and_family(self):
        rows=[{'title':'Valid','platform':'PS3','canonical_title':'Group','version_kind':'original'},
              {'title':'Invalid','platform':'PS4','canonical_title':'Group','version_kind':'invalid'}]
        with self.assertRaises(ValidationError):import_csv(self.db,self.csv(rows),'wishlist',ImportOptions(fuzzy=False))
        self.assertEqual(self.db.query_games(),[]);self.assertEqual(self.db.works(),[])
    def test_family_fk_cannot_be_null_or_dangling(self):
        gid=self.game()
        for value in (None,99999):
            with self.assertRaises(sqlite3.IntegrityError):
                self.db.conn.execute('UPDATE games SET work_id=? WHERE id=?',(value,gid))
    def test_regrouping_keeps_import_links_overrides_and_repeat_prices(self):
        raw=pc_row(title='Journey')
        path=self.csv([raw]);options=ImportOptions(id_mode='collection',fuzzy=False)
        import_csv(self.db,path,'pricecharting',options)
        old=self.db.ownership(1)
        self.db.update_ownership(1,{'local_notes':'Моя покупка','cost_basis_cents':555})
        port=self.game('Journey Remastered','PS4',version_kind='remaster')
        self.db.group_games([1,port],'Общая игра')
        raw['price-in-pennies']='7777'
        import_csv(self.db,self.csv([raw]),'pricecharting',options)
        current=self.db.ownership(1)
        self.assertEqual(current['game_id'],old['game_id'])
        self.assertEqual((current['local_notes'],current['cost_basis_cents'],current['market_price_cents']),('Моя покупка',555,7777))
        self.assertEqual(self.db.game(1)['canonical_title'],'Общая игра')
        self.assertEqual(self.db.game(port)['qty'],0)
        self.assertEqual(self.db.stats()['copies'],1)


if __name__=='__main__':unittest.main()
