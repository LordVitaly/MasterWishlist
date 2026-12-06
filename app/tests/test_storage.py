from __future__ import annotations
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from wishlist.database import Database
from wishlist.domain import ValidationError
from wishlist.storage import (data_directory,prepare_directories,choose_database,
    managed_database,remember_database,migrate_database)


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.app=self.root/'program'/'app';self.app.mkdir(parents=True)
        self.data=self.app.parent/'data';self.legacy=self.root/'legacy'
    def tearDown(self):self.tmp.cleanup()
    def source(self):
        path=self.legacy/'data'/'collection.db'
        db=Database(path)
        gid=db.save_game({'title':'Manual game','platform':'PS3','region':'PAL'},{'wanted':1,'priority':'core'})
        db.add_ownership(gid,{'condition':'CIB','quantity':1,'cost_basis_cents':777})
        db.close();return path
    def test_default_is_program_data_and_self_contained_layout(self):
        self.assertEqual(data_directory(self.app),self.data)
        self.assertEqual(data_directory(self.app.parent,frozen=True),self.data)
        self.assertEqual(choose_database(self.data,self.legacy,self.app),(self.data/'collection.db',None))
        prepare_directories(self.data)
        for name in ('backups','logs','imports/wishlist','imports/pricecharting','wishlists','pricecharting'):
            self.assertTrue((self.data/name).is_dir())
        self.assertFalse(self.legacy.exists())
    def test_migration_preserves_manual_data_and_archives(self):
        source=self.source();original=source.read_bytes()
        (source.parent/'import_files').mkdir();(source.parent/'import_files'/'sample.csv').write_bytes(b'original csv')
        (source.parent/'backups').mkdir();(source.parent/'backups'/'prior.db').write_bytes(b'prior backup')
        target,legacy=choose_database(self.data,self.legacy,self.app)
        self.assertEqual(legacy,source)
        migrate_database(source,target)
        db=Database(target)
        try:
            self.assertEqual(db.game(1)['priority'],'core')
            self.assertEqual(db.ownership(1)['source'],'manual')
            self.assertEqual(db.ownership(1)['cost_basis_cents'],777)
        finally:db.close()
        self.assertEqual(source.read_bytes(),original)
        self.assertEqual((self.data/'imports'/'legacy'/'sample.csv').read_bytes(),b'original csv')
        self.assertEqual((self.data/'backups'/'prior.db').read_bytes(),b'prior backup')
        self.assertEqual(choose_database(self.data,self.legacy,self.app),(target,None))
    def test_never_overwrite_existing_destination(self):
        source=self.source();self.data.mkdir();target=self.data/'collection.db';target.write_bytes(b'keep')
        with self.assertRaises(ValidationError):migrate_database(source,target)
        self.assertEqual(target.read_bytes(),b'keep')
    def test_external_database_is_copied_into_program(self):
        source=self.source();target,origin=managed_database(self.data,source)
        self.assertTrue(target.is_relative_to(self.data));self.assertEqual(origin,source)
        migrate_database(origin,target)
        self.assertEqual(managed_database(self.data,source),(target,None))
        remember_database(self.data,target)
        saved=(self.data/'last_database.txt').read_text('utf-8')
        self.assertFalse(Path(saved).is_absolute())
        self.assertEqual(choose_database(self.data,self.legacy,self.app),(target,None))
    def test_missing_selected_database_not_recreated(self):
        for folder in (self.data,self.legacy):
            folder.mkdir(parents=True,exist_ok=True)
            (folder/'last_database.txt').write_text(str(self.root/'missing.db'),'utf-8')
            with self.assertRaises(ValidationError):choose_database(self.data,self.legacy,self.app)
            (folder/'last_database.txt').unlink()
        self.assertFalse((self.data/'collection.db').exists())
    def test_unknown_schema_not_migrated(self):
        source=self.root/'unknown.db'
        conn=sqlite3.connect(source);conn.execute('CREATE TABLE other(value TEXT)');conn.close()
        target=self.data/'collection.db'
        with self.assertRaises(ValidationError):migrate_database(source,target)
        self.assertFalse(target.exists());self.assertFalse(target.with_suffix('.migrating').exists())
    def test_archive_conflict_does_not_commit_database(self):
        source=self.source();(source.parent/'import_files').mkdir()
        (source.parent/'import_files'/'same.csv').write_text('old','utf-8')
        folder=self.data/'imports'/'legacy';folder.mkdir(parents=True)
        (folder/'same.csv').write_text('other','utf-8')
        with self.assertRaises(ValidationError):migrate_database(source,self.data/'collection.db')
        self.assertFalse((self.data/'collection.db').exists())
        self.assertEqual((folder/'same.csv').read_text('utf-8'),'other')
    def test_import_history_points_to_local_copies_after_migration(self):
        from wishlist.importer import import_csv,ImportOptions
        source=self.source();db=Database(source)
        csv=self.root/'collection.csv'
        csv.write_text('product-name,console-name,include-string,price-in-pennies\n'
                       'Imported game,PAL Playstation 3,Item,1234\n',encoding='utf-8')
        try:import_csv(db,csv,'pricecharting',ImportOptions(fuzzy=False))
        finally:db.close()
        destination=self.data/'collection.db';migrate_database(source,destination)
        db=Database(destination)
        try:
            report=json.loads(db.history()[0]['report_json'])
            for key in ('backup','source_archive'):
                path=Path(report[key]);self.assertTrue(path.is_relative_to(self.data));self.assertTrue(path.is_file())
            self.assertEqual(db.ownership(1)['source'],'manual')
            self.assertEqual(db.ownership(2)['market_price_cents'],1234)
        finally:db.close()
