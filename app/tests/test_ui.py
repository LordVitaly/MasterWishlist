"""Qt regression checks. Only temporary databases are used."""
from __future__ import annotations
import importlib.util
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from wishlist.database import Database
from wishlist.importer import ImportOptions,import_csv
from tests.test_core import PC_FIELDS,WISH_FIELDS,pc_row,wish_row
import csv

QT_AVAILABLE=importlib.util.find_spec('PySide6') is not None
if QT_AVAILABLE:
    os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    from wishlist.ui import MainWindow
    from wishlist.theme import apply_theme
    from wishlist.dialogs import GameDialog,OwnershipDialog,ImportDialog,ReviewDialog,MissingDialog

@unittest.skipUnless(QT_AVAILABLE,'PySide6 is not installed in this validation environment')
class UITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication(['master-wishlist-tests']);apply_theme(cls.app)
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.db=Database(self.root/'collection.db')
        self.gid=self.db.save_game({'title':'Puppeteer','platform':'PS3','region':'PAL'},{'wanted':1,'priority':'core'})
        self.window=MainWindow(self.db,Path(__file__).resolve().parents[1]);self.window.show();self.app.processEvents()
        self.patch1=patch('wishlist.ui.tell',side_effect=lambda parent,title,text,**kw: (_ for _ in ()).throw(AssertionError(str(text))) if kw.get('error') else None)
        self.patch2=patch('wishlist.dialogs.tell',side_effect=lambda parent,title,text,**kw: (_ for _ in ()).throw(AssertionError(str(text))) if kw.get('error') else None)
        self.patch1.start();self.patch2.start()
    def tearDown(self):
        self.window.close();self.app.processEvents();self.patch1.stop();self.patch2.stop();self.db.close();self.tmp.cleanup()
    def write_pc(self,row):
        p=self.root/'pc.csv'
        with p.open('w',encoding='utf-8-sig',newline='') as f:
            w=csv.DictWriter(f,PC_FIELDS);w.writeheader();w.writerow(row)
        return p
    def test_main_window_and_model(self):
        self.assertEqual(self.window.model.rowCount(),1);self.assertEqual(self.window.model.columnCount(),15)
        self.assertIn('Puppeteer',self.window.model.data(self.window.model.index(0,1)))
        self.window.table.selectRow(0);self.assertEqual(self.window.selected_id(),self.gid)
        self.assertTrue(self.window.quick_panel.isEnabled())
    def test_group_expand_select_purchase_and_filter(self):
        second=self.db.save_game({'title':'Puppeteer','platform':'PS4','region':'JP'},{'wanted':1})
        self.window.refresh();self.assertEqual(self.window.model.rowCount(),1)
        self.window.table.selectRow(0)
        self.assertEqual(self.window.selected_ids(),[self.gid,second]);self.assertIsNone(self.window.selected_id())
        self.assertFalse(self.window.quick_panel.isEnabled())
        self.window.quick_add();self.assertEqual(self.db.stats()['copies'],0)
        self.window.edit_game();self.assertEqual(self.window.model.rowCount(),3)
        self.window.select_id(second);self.window.quick_cost.setText('12');self.window.quick_add()
        self.assertEqual(self.db.game(second)['qty'],1);self.assertEqual(self.db.game(self.gid)['qty'],0)
        self.window.platform.setCurrentIndex(0)
        self.window.group_view.setChecked(False);self.assertEqual(self.window.model.rowCount(),2)
        self.window.group_view.setChecked(True);self.assertEqual(self.window.model.rowCount(),3)
    def test_game_dialog_move_version_and_add_prefilled_version(self):
        d=GameDialog(self.db,self.gid,self.window)
        d.canonical.setEditText('Общая игра');d.version_kind.setCurrentIndex(d.version_kind.findData('port'));d.save();d.close()
        self.assertEqual(self.db.game(self.gid)['canonical_title'],'Общая игра')
        self.assertEqual(self.db.game(self.gid)['version_kind'],'port')
        d=GameDialog(self.db,parent=self.window,canonical_title='Общая игра')
        d.platform.setEditText('PS4');d.save()
        self.assertEqual(self.db.game(d.saved_id)['work_id'],self.db.game(self.gid)['work_id']);d.close()
    def test_group_model_mixed_values_and_no_queries_per_cell(self):
        other=self.db.save_game({'title':'Puppeteer','platform':'PS4','edition':'Limited','version_kind':'port'},
            {'wanted':1,'priority':'normal','max_comfort_price_cents':100})
        self.db.add_ownership(other,{'condition':'CIB','cost_basis_cents':0})
        self.window.refresh();model=self.window.model
        with patch.object(self.db,'game',side_effect=AssertionError('Per-cell query')):
            for col in range(model.columnCount()):
                model.data(model.index(0,col));model.data(model.index(0,col),Qt.ItemDataRole.ToolTipRole)
        self.assertEqual(model.data(model.index(0,0)),'◐')
        self.assertEqual(model.data(model.index(0,2)),'Разные')
        self.assertEqual(model.data(model.index(0,11)),'Разные')
    def test_background_catalog_uses_latest_request_and_stops_on_close(self):
        from wishlist.catalog import load_catalog
        entered=threading.Event()
        def slow_first(path,options,grouped,cancelled):
            if options['search']=='first':
                entered.set();cancelled.wait(3)
            return load_catalog(path,options,grouped,cancelled)
        self.window.CATALOG_ASYNC_THRESHOLD=0
        with patch('wishlist.ui.load_catalog',side_effect=slow_first):
            self.window.search.setText('first');self.window.search_timer.stop();self.window.refresh()
            self.assertTrue(entered.wait(2))
            self.assertEqual(self.window.model.rowCount(),1)  # Old rows remain usable while loading.
            self.window.search.setText('not found');self.window.search_timer.stop();self.window.refresh()
            for _ in range(300):
                QTest.qWait(10)
                if self.window._catalog_future is None:break
            self.assertIsNone(self.window._catalog_future)
            self.assertEqual(self.window.model.rowCount(),0)
        stopped=threading.Event();closing_started=threading.Event()
        def wait_for_close(path,options,grouped,cancelled):
            closing_started.set();cancelled.wait(3);stopped.set()
        with patch('wishlist.ui.load_catalog',side_effect=wait_for_close):
            self.window.refresh();self.assertTrue(closing_started.wait(2));self.window.close()
            self.assertTrue(stopped.is_set());self.assertFalse(self.window._catalog_timer.isActive())
            QTest.qWait(80)
    def test_quick_zero_price_enter(self):
        self.window.select_id(self.gid);self.window.choose_condition('CIB');self.window.quick_cost.setText('0')
        QTest.keyClick(self.window.quick_cost,Qt.Key.Key_Return);self.app.processEvents()
        self.assertEqual(self.db.game(self.gid)['qty'],1);self.assertEqual(self.db.ownership(1)['cost_basis_cents'],0)
    def test_quick_unknown_price(self):
        self.window.select_id(self.gid);self.window.choose_condition('Loose');self.window.quick_cost.clear();self.window.quick_add()
        self.assertIsNone(self.db.ownership(1)['cost_basis_cents']);self.assertEqual(self.db.ownership(1)['condition'],'Loose')
    def test_game_dialog_save(self):
        d=GameDialog(self.db,parent=self.window);d.title.setText('Blinx');d.platform.setEditText('Xbox');d.save()
        self.assertIsNotNone(d.saved_id);self.assertEqual(self.db.game(d.saved_id)['title'],'Blinx');d.close()
    def test_game_edit_and_ownership_dialog(self):
        d=GameDialog(self.db,self.gid,self.window);d.notes.setPlainText('Manual note');d.save();d.close()
        own=OwnershipDialog(self.db,self.gid,parent=self.window);own.cost.setText('12,50');own.save();own.close()
        self.assertEqual(self.db.game(self.gid)['notes'],'Manual note');self.assertEqual(self.db.ownership(1)['cost_basis_cents'],1250)
    def test_import_preview(self):
        p=self.write_pc(pc_row());d=ImportDialog(self.db,p,'pricecharting',self.window)
        self.assertTrue(d.preview_ok);self.assertEqual(d.row_count,1);self.assertEqual(d.options().id_mode,'conservative');d.close()
    def test_import_preview_rejects_price_guide_and_recovers(self):
        p=self.root/'prices.csv'
        p.write_text('id,product-name,console-name,loose-price,cib-price,new-price\n'
                     '1,Puppeteer,PAL Playstation 3,12.50,25.00,45.99\n',encoding='utf-8')
        d=ImportDialog(self.db,p,'pricecharting',self.window)
        try:
            self.assertFalse(d.preview_ok);self.assertFalse(d.import_button.isEnabled())
            self.assertIn('CSV экспорта вашей коллекции',d.preview.toPlainText())
            d.confirm();self.assertEqual(d.result(),0)
            with p.open('w',encoding='utf-8',newline='') as f:
                w=csv.DictWriter(f,PC_FIELDS);w.writeheader();w.writerow(pc_row())
            d.load_preview()
            self.assertTrue(d.preview_ok);self.assertTrue(d.import_button.isEnabled())
        finally:d.close()
    def test_review_and_missing_dialogs(self):
        p=self.write_pc(pc_row(console='Playstation 3'))
        import_csv(self.db,p,'pricecharting',ImportOptions(id_mode='collection',fuzzy=False))
        d=ReviewDialog(self.db,self.window);self.assertEqual(d.queue_model.rowCount(),1)
        self.assertEqual(d.candidate_model.rowCount(),1);d.close()
        m=MissingDialog(self.db,self.window);self.assertEqual(m.model.rowCount(),0);m.close()
    def test_filter_and_sort(self):
        self.window.search.setText('pupp');self.window.refresh();self.assertEqual(self.window.model.rowCount(),1)
        self.window.search.setText('not found');self.window.refresh();self.assertEqual(self.window.model.rowCount(),0)
        self.window.reset_filters();self.window.sort_changed('qty',True);self.assertEqual(self.window.model.rowCount(),1)
    def test_pending_search_does_not_query_after_window_close(self):
        self.window.search.setText('Search just before closing')
        with patch.object(self.db,'query_games',wraps=self.db.query_games) as query:
            self.window.close()
            QTest.qWait(200)
            query.assert_not_called()
    def test_import_picker_starts_in_data_folders(self):
        for source,folder in [('wishlist','wishlists'),('pricecharting','pricecharting')]:
            with patch('wishlist.ui.QFileDialog.getOpenFileName',return_value=('','')) as picker:
                self.window.import_file(source)
                self.assertEqual(Path(picker.call_args.args[2]),self.db.path.parent/folder)
                self.assertTrue((self.db.path.parent/folder).is_dir())
    def test_new_database_outside_data_is_rejected_before_switch(self):
        with patch('wishlist.ui.QFileDialog.getSaveFileName',return_value=(str(self.root.parent/'outside.db'),'')), \
             patch('wishlist.ui.tell') as notice, patch.object(self.window,'switch_callback') as switch:
            self.window.new_database()
            switch.assert_not_called();notice.assert_called_once()

if __name__=='__main__':unittest.main(verbosity=2)
