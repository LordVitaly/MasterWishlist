from __future__ import annotations
import csv,io,json,sqlite3,tempfile,unittest,zipfile
from pathlib import Path
from wishlist.database import Database,SCHEMA_VERSION
from wishlist.domain import (cents,money,ValidationError,ImportCancelled,normalize_platform,game_fields,game_key,condition_from_raw)
from wishlist.importer import ImportOptions,import_csv,resolve_review,read_csv_bytes

PC_FIELDS=['id','product-name','console-name','price-in-pennies','include-string','condition-string','sku','notes','cost-basis-in-pennies','quantity','date-entered','date-purchased','grading-company','grading-cert-id','folder']
WISH_FIELDS=['title','platform','region','edition','priority','availability_status','max_comfort_price','notes','pricecharting_id']

def pc_row(id='1',title='Puppeteer',console='PAL Playstation 3',**kwargs):
    d={k:'' for k in PC_FIELDS};d.update({'id':id,'product-name':title,'console-name':console,'price-in-pennies':'4599',
      'include-string':'Item, Box, and Manual','cost-basis-in-pennies':'1200','quantity':'1','date-purchased':'2024-05-04','folder':'On shelf'})
    d.update(kwargs);return d

def wish_row(title='Puppeteer',platform='PS3',region='PAL',**kwargs):
    d={k:'' for k in WISH_FIELDS};d.update(title=title,platform=platform,region=region);d.update(kwargs);return d

class CoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.db=Database(self.root/'data'/'collection.db')
        self.opts=ImportOptions(id_mode='collection',fuzzy=False)
    def tearDown(self):self.db.close();self.tmp.cleanup()
    def csv(self,name,rows,fields=None,encoding='utf-8-sig',delimiter=','):
        p=self.root/name
        fields=fields or list(rows[0])
        with p.open('w',encoding=encoding,newline='') as f:
            w=csv.DictWriter(f,fields,delimiter=delimiter);w.writeheader();w.writerows(rows)
        return p
    def pc(self,rows,options=None):return import_csv(self.db,self.csv('pc.csv',rows,PC_FIELDS),'pricecharting',options or self.opts)
    def wish(self,rows,options=None):return import_csv(self.db,self.csv('wish.csv',rows,WISH_FIELDS),'wishlist',options or ImportOptions(fuzzy=False))
    def counts(self):return tuple(self.db.conn.execute('SELECT COUNT(*) FROM '+t).fetchone()[0] for t in ('games','ownership','imports'))
    def manual(self,title='Puppeteer',region='PAL',**wish):
        return self.db.save_game({'title':title,'platform':'PS3','region':region},{'wanted':1,**wish})
    def test_money_zero_unknown_integer(self):
        self.assertIsNone(cents(''));self.assertEqual(cents('0'),0);self.assertEqual(cents('12,50'),1250)
        self.assertEqual(cents('1.01'),101);self.assertEqual(cents('123',already_cents=True),123)
        self.assertEqual(money(0),'$0.00');self.assertEqual(money(None),'—')
        for bad in ('1.001','nan','-1','1e2','1 000.50','12foo'):
            with self.assertRaises(ValidationError):cents(bad)
    def test_platform_and_region_normalization(self):
        self.assertEqual(normalize_platform('PAL Playstation 3'),('PlayStation 3','PAL'))
        self.assertEqual(normalize_platform('JP Playstation',''),('PlayStation','JP'))
        self.assertEqual(normalize_platform('PS3'),('PlayStation 3',''))
        with self.assertRaises(ValidationError):normalize_platform('JP PS3','PAL')
    def test_edition_is_part_of_release(self):
        a=game_fields({'title':'Robotics;Notes [Limited Edition]','platform':'PS3','region':'JP'})
        b=game_fields({'title':'Robotics;Notes','platform':'PlayStation 3','region':'JP','edition':'Limited'})
        c=game_fields({'title':'Robotics;Notes','platform':'PS3','region':'JP'})
        self.assertEqual(game_key(a),game_key(b));self.assertNotEqual(game_key(a),game_key(c))
    def test_conditions(self):
        self.assertEqual(condition_from_raw('New Item, Box, and Manual'),'New / Sealed')
        self.assertEqual(condition_from_raw('Item, Box, and Manual'),'CIB')
        self.assertEqual(condition_from_raw('Item and Box'),'Boxed / Incomplete')
        self.assertEqual(condition_from_raw('Item'),'Loose');self.assertEqual(condition_from_raw('weird graded slab'),'Other')
    def test_wishlist_collection_owned(self):
        self.wish([wish_row(priority='core')]);r=self.pc([pc_row()])
        self.assertEqual(self.counts()[:2],(1,1));self.assertEqual(self.db.stats()['owned'],1);self.assertEqual(r.rows_matched,1)
    def test_reimport_idempotence_and_price(self):
        self.pc([pc_row()]);r=self.pc([pc_row(**{'price-in-pennies':'9999'})]);self.pc([pc_row(**{'price-in-pennies':'9999'})])
        self.assertEqual(self.counts()[:2],(1,1));self.assertEqual(r.copies_updated,1)
        self.assertEqual(self.db.ownership(1)['market_price_cents'],9999)
    def test_raw_fields_not_lost(self):
        row=pc_row(**{'notes':'日本語; Примечание\nдве строки','sku':'X-55','grading-company':'ABC','grading-cert-id':'123','condition-string':'Нет мануала'})
        self.pc([row]);raw=json.loads(self.db.ownership(1)['raw_json']);self.assertEqual(raw,row)
        self.assertEqual(self.db.ownership(1)['folder'],'On shelf')
    def test_collection_id_is_not_product_id(self):
        self.pc([pc_row(id='999')]);self.assertIsNone(self.db.game(1)['pricecharting_id'])
        self.assertEqual(self.db.ownership(1)['pricecharting_collection_row_id'],'999')
    def test_product_id_is_explicit(self):
        self.wish([wish_row(pricecharting_id='123')]);self.pc([pc_row(id='123',title='Puppeteer English Name')],ImportOptions(id_mode='product',fuzzy=False))
        self.assertEqual(self.counts()[:2],(1,1));self.assertIsNone(self.db.ownership(1)['pricecharting_collection_row_id'])
    def test_known_regions_never_merge(self):
        self.wish([wish_row(region='PAL'),wish_row(region='JP')]);self.pc([pc_row(console='JP Playstation 3')])
        games=self.db.query_games();self.assertEqual(len(games),2)
        self.assertEqual({g['region']:g['qty'] for g in games},{'PAL':0,'JP':1})
    def test_unknown_region_review(self):
        self.wish([wish_row(region='JP')]);r=self.pc([pc_row(console='Playstation 3')]);self.assertEqual(r.need_review,1)
        self.assertEqual(self.db.stats()['owned'],0);review=self.db.reviews()[0]
        resolve_review(self.db,review['id'],'link',1)
        self.assertEqual(self.db.stats()['owned'],1);self.assertEqual(self.db.conn.execute('SELECT COUNT(*) FROM game_aliases').fetchone()[0],1)
    def test_multiple_copies_collection_ids(self):
        self.pc([pc_row(id='1'),pc_row(id='2',**{'include-string':'Item','quantity':'2'})])
        self.assertEqual(self.counts()[:2],(1,2));self.assertEqual(self.db.game(1)['qty'],3)
    def test_duplicate_collection_ids_rollback(self):
        with self.assertRaises(ValidationError):self.pc([pc_row(),pc_row()])
        self.assertEqual(self.counts(),(0,0,0))
    def test_conservative_reimport(self):
        opts=ImportOptions(fuzzy=False)
        row=pc_row()
        self.pc([row],opts);self.pc([{**row,'price-in-pennies':'8000'}],opts)
        self.assertEqual(self.counts()[:2],(1,1));self.assertEqual(self.db.ownership(1)['market_price_cents'],8000)
    def test_changed_fingerprint_review_and_relink(self):
        opts=ImportOptions(fuzzy=False)
        self.pc([pc_row()],opts)
        r=self.pc([pc_row(**{'cost-basis-in-pennies':'1400'})],opts)
        self.assertEqual(r.need_review,1);self.assertEqual(self.counts()[:2],(1,1));self.assertEqual(len(self.db.missing()),1)
        resolve_review(self.db,self.db.reviews()[0]['id'],'link',1,1)
        self.assertEqual(self.db.ownership(1)['cost_basis_cents'],1400);self.assertEqual(len(self.db.missing()),0)
        self.pc([pc_row(**{'cost-basis-in-pennies':'1400'})],opts);self.assertEqual(self.counts()[:2],(1,1))
    def test_cannot_link_two_current_rows_to_one_copy(self):
        opts=ImportOptions(id_mode='product',fuzzy=False)
        self.pc([pc_row()],opts)
        self.pc([pc_row(),pc_row(**{'include-string':'Item'})],opts)
        with self.assertRaises(ValidationError):resolve_review(self.db,self.db.reviews()[0]['id'],'link',1,1)
        self.assertEqual(self.db.game(1)['qty'],1)
    def test_pending_reimport_no_duplicate_queue(self):
        self.wish([wish_row(region='JP')]);self.pc([pc_row(console='Playstation 3')]);self.pc([pc_row(console='Playstation 3',**{'price-in-pennies':'6000'})])
        self.assertEqual(len(self.db.reviews()),1);self.assertEqual(self.counts()[:2],(1,0))
        resolve_review(self.db,self.db.reviews()[0]['id'],'link',1)
        self.assertEqual(self.db.ownership(1)['market_price_cents'],6000)
    def test_ignored_row_stays_ignored(self):
        self.wish([wish_row(region='JP')]);self.pc([pc_row(console='Playstation 3')])
        resolve_review(self.db,self.db.reviews()[0]['id'],'ignore');self.pc([pc_row(console='Playstation 3')])
        self.assertEqual(len(self.db.reviews()),0);self.assertEqual(self.counts()[:2],(1,0))
    def test_preserve_manual_edits(self):
        self.pc([pc_row()]);self.db.update_ownership(1,{'cost_basis_cents':777,'notes':'Моя заметка','local_notes':'Никогда не стереть'})
        self.pc([pc_row(**{'cost-basis-in-pennies':'999','notes':'С сайта','price-in-pennies':'8000','quantity':'3'})])
        own=self.db.ownership(1);self.assertEqual(own['cost_basis_cents'],777);self.assertEqual(own['notes'],'Моя заметка')
        self.assertEqual(own['local_notes'],'Никогда не стереть');self.assertEqual(own['market_price_cents'],8000);self.assertEqual(own['quantity'],3)
        self.assertEqual(json.loads(own['raw_json'])['notes'],'С сайта')
    def test_manual_purchase_then_pc_requires_review(self):
        gid=self.manual();oid=self.db.add_ownership(gid,{'condition':'CIB','quantity':1,'cost_basis_cents':0,'date_purchased':'2026-09-07'})
        self.pc([pc_row()]);self.assertEqual(self.db.game(gid)['qty'],1);self.assertEqual(len(self.db.reviews()),1)
        resolve_review(self.db,self.db.reviews()[0]['id'],'link',gid,oid)
        self.assertEqual(self.db.game(gid)['qty'],1);self.assertEqual(self.db.ownership(oid)['cost_basis_cents'],0)
        self.assertEqual(self.db.ownership(oid)['source'],'manual');self.assertEqual(self.db.ownership(oid)['market_price_cents'],4599)
    def test_transaction_rolls_back_on_later_error(self):
        self.manual(title='Existing')
        before=self.counts()
        with self.assertRaises(ValidationError):self.pc([pc_row(id='1'),pc_row(id='2',title='Bad',**{'quantity':'oops'})])
        self.assertEqual(self.counts(),before)
        self.assertTrue(list((self.db.path.parent/'backups').glob('auto_*.db')))
    def test_cancel_rolls_back(self):
        path=self.csv('pc.csv',[pc_row(id=str(i),title='Game '+str(i)) for i in range(10)],PC_FIELDS)
        count=[0]
        def cancel():count[0]+=1;return count[0]>3
        with self.assertRaises(ImportCancelled):import_csv(self.db,path,'pricecharting',self.opts,cancelled=cancel)
        self.assertEqual(self.counts(),(0,0,0))
    def test_missing_does_not_remove_and_ignore(self):
        self.pc([pc_row('1'),pc_row('2',title='Nier')]);self.pc([pc_row('1')])
        self.assertEqual(self.db.stats()['copies'],2);missing=self.db.missing();self.assertEqual(len(missing),1)
        self.db.dismiss_missing([missing[0]['row_key']]);self.assertEqual(self.db.missing(),[]);self.assertEqual(self.db.stats()['copies'],2)
    def test_archived_not_reactivated(self):
        self.pc([pc_row()]);self.db.set_active(1,False);self.pc([pc_row()])
        self.assertEqual(self.db.ownership(1)['is_active'],0);self.assertEqual(self.db.game(1)['qty'],0)
    def test_wishlist_preserves_notes_priority_and_price(self):
        gid=self.db.save_game({'title':'Puppeteer','platform':'PS3','region':'PAL','notes':'Первое'},
          {'wanted':1,'priority':'core','availability_status':'grail','max_comfort_price_cents':2000,'notes':'Личная заметка'})
        self.wish([wish_row(priority='opportunity',availability_status='active',max_comfort_price='99',notes='Новая заметка')])
        g=self.db.game(gid);self.assertEqual(g['priority'],'core');self.assertEqual(g['availability_status'],'grail');self.assertEqual(g['max_comfort_price_cents'],2000)
        self.assertIn('Личная заметка',g['wishlist_notes']);self.assertIn('Новая заметка',g['wishlist_notes'])
        self.wish([wish_row(notes='Новая заметка')]);self.assertEqual(self.db.game(gid)['wishlist_notes'].count('Новая заметка'),1)
    def test_wishlist_import_after_collection(self):
        self.pc([pc_row()]);self.wish([wish_row(priority='core')]);self.assertEqual(self.counts()[:2],(1,1));self.assertEqual(self.db.stats()['core_owned'],1)
    def test_zero_and_unknown_cost_not_same(self):
        gid=self.manual();self.db.add_ownership(gid,{'condition':'CIB','cost_basis_cents':0,'quantity':1})
        self.db.add_ownership(gid,{'condition':'Loose','cost_basis_cents':None,'quantity':1})
        g=self.db.game(gid);self.assertEqual(g['cost_total'],0);self.assertEqual(g['cost_unknown'],1)
    def test_per_unit_vs_total_cost(self):
        gid=self.manual();self.db.add_ownership(gid,{'condition':'CIB','quantity':3,'cost_basis_cents':101,'cost_mode':'per_unit'})
        self.db.add_ownership(gid,{'condition':'Loose','quantity':2,'cost_basis_cents':501,'cost_mode':'total'})
        self.assertEqual(self.db.game(gid)['cost_total'],804);self.assertEqual(self.db.game(gid)['cost_min'],101)
    def test_csv_encodings_delimiters_multiline(self):
        row=wish_row(notes='Привет, 世界\nЗаметка; продолжение')
        for enc,sep in [('utf-8-sig',','),('utf-16',';')]:
            p=self.csv('w.csv',[row],WISH_FIELDS,enc,sep);rows,heads=read_csv_bytes(p.read_bytes())
            self.assertEqual(rows[0]['notes'],row['notes'])
    def test_bad_csv_rejected(self):
        for blob in [b'title,title\na,b\n',b'title,platform\na,b,c\n',b'title,platform\na\n',b'']:
            with self.assertRaises(ValidationError):read_csv_bytes(blob)
    def test_pc_wrong_format_rejected_without_side_effects(self):
        self.pc([pc_row()])
        before_dump='\n'.join(self.db.conn.iterdump())
        before_files={p.relative_to(self.db.path.parent) for p in self.db.path.parent.rglob('*')}
        invalid_rows=[
            {'id':'2','product-name':'EarthBound','console-name':'Super Nintendo',
             'loose-price':'172.44','cib-price':'429.95','new-price':'530.00'},
            {'product-name':'EarthBound','console-name':'Super Nintendo'},
            {k:v for k,v in pc_row().items() if k!='include-string'},
            {k:v for k,v in pc_row().items() if k!='price-in-pennies'},
        ]
        for row in invalid_rows:
            for mode in ('conservative','collection','product'):
                for contents in ([row],[]):
                    with self.subTest(fields=list(row),mode=mode,empty=not contents):
                        path=self.csv('invalid.csv',contents,list(row))
                        with self.assertRaisesRegex(ValidationError,'CSV.*коллекции'):
                            import_csv(self.db,path,'pricecharting',ImportOptions(id_mode=mode))
                        self.assertEqual('\n'.join(self.db.conn.iterdump()),before_dump)
                        self.assertEqual({p.relative_to(self.db.path.parent) for p in self.db.path.parent.rglob('*')},before_files)
    def test_pc_minimal_collection_unknown_values_and_extra_fields(self):
        row={'product-name':'Puppeteer','console-name':'PAL Playstation 3',
             'include-string':'','price-in-pennies':'','custom-field':'Keep me'}
        path=self.csv('minimal.csv',[row])
        import_csv(self.db,path,'pricecharting',ImportOptions(fuzzy=False))
        own=self.db.ownership(1)
        self.assertEqual(own['quantity'],1);self.assertEqual(own['condition'],'Other')
        self.assertIsNone(own['market_price_cents'])
        self.assertEqual(json.loads(own['raw_json'])['custom-field'],'Keep me')
    def test_pc_empty_collection_still_marks_missing_without_removal(self):
        self.pc([pc_row()])
        path=self.csv('empty.csv',[],PC_FIELDS)
        report=import_csv(self.db,path,'pricecharting',self.opts)
        self.assertEqual(report.rows_read,0);self.assertEqual(len(self.db.missing()),1)
        self.assertEqual(self.db.stats()['copies'],1)
    def test_pc_collection_normalized_headers_and_utf16(self):
        row={' PRODUCT-NAME ':'Puppeteer',' Console-Name ':'PAL Playstation 3',
             ' INCLUDE-STRING ':'Item',' PRICE-IN-PENNIES ':'0'}
        path=self.csv('collection.csv',[row],encoding='utf-16',delimiter=';')
        import_csv(self.db,path,'pricecharting',ImportOptions(fuzzy=False))
        self.assertEqual(self.db.ownership(1)['condition'],'Loose')
        self.assertEqual(self.db.ownership(1)['market_price_cents'],0)
    def test_backup_readable_with_open_wal(self):
        self.manual();backup=self.db.backup();conn=sqlite3.connect(backup)
        self.assertEqual(conn.execute('PRAGMA integrity_check').fetchone()[0],'ok');self.assertEqual(conn.execute('SELECT COUNT(*) FROM games').fetchone()[0],1);conn.close()
    def test_backup_retention_only_automatic(self):
        keep=self.db.backup()
        for _ in range(24):self.db.backup(automatic=True)
        self.assertTrue(keep.exists());self.assertEqual(len(list(keep.parent.glob('auto_*.db'))),20)
    def test_export_complete_and_wishlist_reimport(self):
        self.wish([wish_row(priority='core',max_comfort_price='12.99',notes='日本語')]);self.pc([pc_row()])
        bundle=self.db.export_bundle(self.root/'out.zip')
        with zipfile.ZipFile(bundle) as z:
            data=json.loads(z.read('all_data.json'));self.assertEqual(len(data['tables']['ownership']),1)
            self.assertEqual(data['tables']['wishlist'][0]['max_comfort_price_cents'],1299)
            p=self.root/'roundtrip.csv';p.write_bytes(z.read('master_wishlist.csv'))
        other=Database(self.root/'other.db')
        try:
            import_csv(other,p,'wishlist',ImportOptions(fuzzy=False));self.assertEqual(other.game(1)['max_comfort_price_cents'],1299)
        finally:other.close()
    def test_schema_guard(self):
        p=self.root/'future.db';conn=sqlite3.connect(p);conn.execute('PRAGMA user_version=999');conn.close()
        with self.assertRaises(ValidationError):Database(p)
        p=self.root/'unknown.db';conn=sqlite3.connect(p);conn.execute('CREATE TABLE important(value TEXT)');conn.close()
        with self.assertRaises(ValidationError):Database(p)
    def test_identity_mode_locked(self):
        self.pc([pc_row()])
        with self.assertRaises(ValidationError):self.pc([pc_row()],ImportOptions(id_mode='product'))
    def test_collection_id_release_change_review(self):
        self.pc([pc_row()]);self.pc([pc_row(title='Different Release')])
        self.assertEqual(self.db.game(1)['title'],'Puppeteer');self.assertEqual(len(self.db.reviews()),1)
        with self.assertRaises(ValidationError):resolve_review(self.db,self.db.reviews()[0]['id'],'ignore')
    def test_fuzzy_never_auto(self):
        self.manual(title='Castlevania Symphony of the Night')
        r=self.pc([pc_row(title='Castlevania: Symphony of the Night')],ImportOptions(id_mode='collection',fuzzy=True))
        self.assertEqual(r.need_review,1);self.assertEqual(self.counts()[:2],(1,0))
    def test_alias_used_for_later_source_row(self):
        self.manual(title='Akumajou Dracula X',region='JP')
        # Artificial review generated by an unknown region, then approved as a known alternate spelling.
        self.pc([pc_row(title='Akumajou Dracula X',console='Playstation 3')])
        resolve_review(self.db,self.db.reviews()[0]['id'],'link',1)
        self.pc([pc_row(id='1',title='Akumajou Dracula X',console='Playstation 3'),pc_row(id='2',title='Akumajou Dracula X',console='Playstation 3')])
        self.assertEqual(self.db.game(1)['qty'],2);self.assertEqual(len(self.db.reviews()),0)
    def test_reordered_csv_does_not_duplicate(self):
        rows=[pc_row('1'),pc_row('2',title='Nier')];self.pc(rows);self.pc(list(reversed(rows)));self.assertEqual(self.counts()[:2],(2,2))
    def test_wishlist_separate_resolution_persisted(self):
        self.manual(title='Castlevania Symphony of the Night')
        self.wish([wish_row(title='Castlevania: Symphony of the Night')],ImportOptions(fuzzy=True))
        resolve_review(self.db,self.db.reviews()[0]['id'],'separate')
        self.wish([wish_row(title='Castlevania: Symphony of the Night')],ImportOptions(fuzzy=True))
        self.assertEqual(self.counts()[0],2);self.assertEqual(len(self.db.reviews()),0)
    def test_unicode_search_and_literal_wildcards(self):
        self.manual(title='ИГРА_100% 日本語')
        self.assertEqual(len(self.db.query_games(search='игра_100%')),1)
        self.assertEqual(len(self.db.query_games(search='日本語')),1)
        self.assertEqual(len(self.db.query_games(search="' OR 1=1 --")),0)
    def test_cannot_delete_game_with_archived_copy(self):
        gid=self.manual();oid=self.db.add_ownership(gid,{'condition':'CIB','quantity':1});self.db.set_active(oid,False)
        with self.assertRaises(ValidationError):self.db.delete_empty_game(gid)
    def test_export_cannot_overwrite_database(self):
        self.manual()
        with self.assertRaises(ValidationError):self.db.export_bundle(self.db.path)
        self.assertEqual(self.db.stats()['wishlist'],1)
    def test_wishlist_notes_update_preserves_canonical_search(self):
        gid=self.db.save_game({'title':'Canonical Japanese Name','platform':'PS3','region':'JP','pricecharting_id':'42'}, {'wanted':1})
        self.wish([wish_row(title='Alternate English Name',region='JP',pricecharting_id='42',notes='Wish note')])
        self.assertEqual(self.db.game(gid)['title'],'Canonical Japanese Name')
        self.assertEqual(len(self.db.query_games(search='canonical')),1)
    def test_performance_catalog_3000(self):
        rows=[wish_row(title=f'Unique release {i:05d}') for i in range(3000)]
        self.wish(rows,ImportOptions(fuzzy=True));self.assertEqual(self.db.stats()['wishlist'],3000)
        self.assertEqual(len(self.db.query_games(search='00015')),1)

if __name__=='__main__':unittest.main(verbosity=2)
