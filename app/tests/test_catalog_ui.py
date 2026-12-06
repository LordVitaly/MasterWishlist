"""Behavioral tests for the tree, source cells and dictionary editor."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from PySide6.QtCore import Qt,QItemSelectionModel
from PySide6.QtWidgets import QApplication,QTabWidget,QTextBrowser
from PySide6.QtTest import QTest

from wishlist.database import Database
from wishlist.metadata import import_catalog,plan_catalog,read_catalog
from wishlist.dictionary import apply_dictionary,export_dictionary
from wishlist.ui import MainWindow,ImportWorker
from wishlist.theme import apply_theme
from wishlist.dialogs import GameDialog,ReviewDialog
from wishlist.catalog_dialogs import PreviewDialog,DictionaryEditor,WorkReleasesDialog
from tests.test_metadata import sample,workbook
import threading


class CatalogUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([]);apply_theme(cls.app)
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.db=Database(self.root/'a.db')
        self.path=workbook(self.root/'a.xlsx',[sample(),sample('SH-2','Batsugun Tribute','Nintendo Switch'),sample('SH-3','Collection','PS4',**{'Группа портов / повторов':'Collection','Категория':'Сборник'})])
        import_catalog(self.db,self.path)
        games=self.db.query_games(pack='shmups');self.first=next(g for g in games if g['title']=='Batsugun')
        self.other=next(g for g in games if g['title']=='Batsugun Tribute');self.comp=next(g for g in games if g['title']=='Collection')
        apply_dictionary(self.db,dict(format_version=1,series=[dict(uid='s',title='Серия для проверки',status='confirmed')],
            works=[dict(uid=self.first['work_uid'],series_uid='s',status='confirmed'),
                   dict(uid=self.comp['work_uid'],is_compilation=True,contains=[self.first['work_uid']],status='confirmed')]))
        self.window=MainWindow(self.db,Path(__file__).resolve().parents[1]);self.window.show();self.app.processEvents()
        self.notices=[patch(module,side_effect=lambda parent,title,text,**kw: (_ for _ in ()).throw(AssertionError(str(text))) if kw.get('error') else None) for module in ('wishlist.ui.tell','wishlist.dialogs.tell','wishlist.catalog_dialogs.tell')]
        for notice in self.notices:notice.start()
    def tearDown(self):
        self.window.close();self.app.processEvents()
        for notice in self.notices:notice.stop()
        self.db.close();self.tmp.cleanup()
    def row(self,gid):return next(i for i,r in enumerate(self.window.model.rows) if r['id']==gid)

    def test_tree_ancestry_expand_collapse_and_single_group_cannot_purchase(self):
        self.window.expand_all();rows=self.window.model.rows
        self.assertEqual([r['depth'] for r in rows[:4]],[0,1,1,0])
        self.window.table.selectRow(0);self.assertIsNone(self.window.selected_id());self.assertFalse(self.window.quick_panel.isEnabled())
        compilation_row=next(i for i,r in enumerate(rows) if r['id']==self.comp['id'])
        self.window.table.selectRow(compilation_row);self.assertEqual(self.window.selected_id(),self.comp['id'])
        self.window.select_id(self.comp['id']);self.assertTrue(self.window.quick_panel.isEnabled())
        self.window.collapse_all();self.assertEqual(self.window.model.rowCount(),2)
        self.window.select_id(self.first['id']);self.assertEqual(self.window.selected_id(),self.first['id'])

    def test_prices_tooltips_extra_fields_and_model_never_queries_database(self):
        self.window.expand_all();model=self.window.model;index=self.row(self.first['id'])
        statements=[];self.db.conn.set_trace_callback(statements.append)
        try:
            for row in range(model.rowCount()):
                for col in range(model.columnCount()):model.data(model.index(row,col));model.data(model.index(row,col),Qt.ItemDataRole.ToolTipRole)
        finally:self.db.conn.set_trace_callback(None)
        self.assertEqual(statements,[]);self.assertEqual(model.data(model.index(index,13)),'¥1 000–2 000')
        self.assertIn('example.com',model.data(model.index(index,13),Qt.ItemDataRole.ToolTipRole))
        self.assertIn('Неизвестная колонка',model.data(model.index(index,14),Qt.ItemDataRole.ToolTipRole))
        self.assertEqual(model.data(model.index(0,13)),'По релизам')

    def test_real_series_interleave_with_singletons_and_filter_flattens(self):
        added=self.db.save_game({'title':'Second work','platform':'PS3','region':'JP'},{'wanted':1})
        work=self.db.game(added)
        apply_dictionary(self.db,dict(format_version=1,works=[dict(uid=work['work_uid'],series_uid='s',status='confirmed')]))
        self.window.refresh();roots=self.window.model.sections
        self.assertEqual([r['title'] for r in roots],['Collection','Серия для проверки'])
        self.assertNotIn('Без серии',[r['title'] for r in self.window.model.rows])
        self.window.collapse_all();self.assertEqual(self.window.model.rowCount(),2)
        self.window.select_id(added);self.assertEqual(self.window.selected_id(),added)
        self.window.search.setText('Second work');self.window.search_timer.stop();self.window.refresh()
        self.assertEqual(self.window.model.rowCount(),1);self.window.table.selectRow(0)
        self.assertEqual(self.window.selected_id(),added);self.assertTrue(self.window.quick_panel.isEnabled())

    def test_primary_columns_and_handoff_screen(self):
        from wishlist.handoff_dialog import HandoffDialog
        self.assertFalse(self.window.table.isColumnHidden(13));self.assertTrue(self.window.table.isColumnHidden(14))
        visible=[i for i in range(15) if not self.window.table.isColumnHidden(i)]
        self.assertEqual(set(visible),{0,1,2,3,4,8,9,11,13})
        d=HandoffDialog(self.db,self.window)
        try:self.assertIn('Задание включает весь каталог',d.summary.text())
        finally:d.close()

    def test_search_series_and_pack_filters_preserve_ancestors(self):
        self.window.search.setText('серия для');self.window.search_timer.stop();self.window.refresh()
        self.assertEqual(len(self.window.model.source_rows),2);self.assertEqual(len(self.window.model.sections),1)
        self.assertEqual(self.window.model.sections[0]['series_uid'],'s')
        self.window.pack.setCurrentIndex(self.window.pack.findData('shmups'));self.assertEqual(len(self.window.model.source_rows),2)
        self.window.group_view.setChecked(False);self.assertEqual(self.window.model.rowCount(),2)

    def test_refresh_preserves_multiple_selected_leaves_and_expansion(self):
        self.window.expand_all();selection=self.window.table.selectionModel()
        for gid in (self.first['id'],self.other['id']):
            selection.select(self.window.model.index(self.row(gid),0),QItemSelectionModel.SelectionFlag.Select|QItemSelectionModel.SelectionFlag.Rows)
        self.window.refresh();self.assertEqual(set(self.window.selected_ids()),{self.first['id'],self.other['id']})
        self.assertIn(self.first['work_id'],self.window.model.expanded)

    def test_parent_and_child_selection_deduplicates_mass_actions(self):
        self.window.expand_all();selection=self.window.table.selectionModel()
        for index in (0,1,self.row(self.first['id'])):
            selection.select(self.window.model.index(index,0),QItemSelectionModel.SelectionFlag.Select|QItemSelectionModel.SelectionFlag.Rows)
        self.assertEqual(set(self.window.selected_ids()),{self.first['id'],self.other['id']});self.assertEqual(len(self.window.selected_ids()),2)
        with patch('wishlist.ui.ask',return_value=True):self.window.batch('wanted',1)
        self.assertEqual(self.db.stats()['wishlist'],2)

    def test_card_source_urls_and_compilation_links(self):
        dialog=GameDialog(self.db,self.comp['id'],self.window)
        try:
            tabs=dialog.findChild(QTabWidget);index=next(i for i in range(tabs.count()) if tabs.tabText(i)=='Доп. сведения')
            browser=tabs.widget(index);self.assertIsInstance(browser,QTextBrowser)
            self.assertIn('Состав сборника',browser.toPlainText());self.assertIn('work:',browser.toHtml())
        finally:dialog.close()
        work=WorkReleasesDialog(self.db,self.first['work_uid'],self.window);work.close()

    def test_card_shows_retained_usd_price_and_its_source(self):
        raw=sample(**{'Источник USD':'https://example.com/retained-usd','Проверено USD':'2026-09-28'})
        workbook(self.path,[raw]);import_catalog(self.db,self.path)
        raw.update({'Международная CIB, USD':'—','Источник USD':'','Примечания':'Цена не найдена'})
        workbook(self.path,[raw]);import_catalog(self.db,self.path)
        dialog=GameDialog(self.db,self.first['id'],self.window)
        try:
            tabs=dialog.findChild(QTabWidget)
            browser=tabs.widget(next(i for i in range(tabs.count()) if tabs.tabText(i)=='Доп. сведения'))
            self.assertIn('Сохранённая оценка USD',browser.toPlainText())
            self.assertIn('$12.34',browser.toPlainText())
            self.assertIn('Цена не найдена',browser.toPlainText())
            self.assertIn('href="https://example.com/retained-usd"',browser.toHtml())
        finally:dialog.close()

    def test_manual_dictionary_editor_saves_series_and_contents(self):
        editor=DictionaryEditor(self.db,self.window,self.comp['work_uid'])
        try:
            editor.title.setText('Сборник вручную');editor.series.setCurrentIndex(editor.series.findData('s'));editor.order.setValue(7);editor.save()
            self.assertEqual(editor.result(),1)
            work=next(w for w in export_dictionary(self.db)['works'] if w['uid']==self.comp['work_uid'])
            self.assertEqual((work['title'],work['series_uid'],work['sort_order']),('Сборник вручную','s',7));self.assertTrue(work['locked'])
            self.assertEqual(work['contains'],[self.first['work_uid']])
        finally:editor.close()

    def test_preview_and_worker_read_only(self):
        before=self.db.conn.execute('SELECT count(*) FROM imports').fetchone()[0]
        results=[];errors=[]
        worker=ImportWorker(self.db.path,self.path,'metadata_preview',{'pack_uid':'shmups'},threading.Event())
        worker.completed.connect(results.append);worker.failed.connect(lambda *e:errors.append(e));worker.run()
        self.assertFalse(errors);report,sha=results[0];self.assertEqual(report.games_created,0)
        dialog=PreviewDialog(report,self.window);self.assertEqual(dialog.model.rowCount(),3);dialog.close()
        self.assertEqual(self.db.conn.execute('SELECT count(*) FROM imports').fetchone()[0],before)

    def test_review_labels_metadata_and_disables_copy_picker(self):
        workbook(self.path,[sample(region='JP / US / EU')]);import_catalog(self.db,self.path)
        dialog=ReviewDialog(self.db,self.window)
        try:
            self.assertEqual(dialog.queue_model.rows[0]['source_name'],'Каталог XLSX');self.assertFalse(dialog.copy.isEnabled())
        finally:dialog.close()

    def test_same_named_work_selection_uses_id(self):
        apply_dictionary(self.db,dict(format_version=1,works=[dict(uid='same-name',title='Batsugun',status='confirmed')]))
        wid=self.db.conn.execute("SELECT id FROM works WHERE uid='same-name'").fetchone()[0]
        dialog=GameDialog(self.db,self.first['id'],self.window)
        try:
            dialog.canonical.setCurrentIndex(dialog.canonical.findData(wid));dialog.save()
            self.assertEqual(self.db.game(self.first['id'])['work_id'],wid)
        finally:dialog.close()

    def test_state_restores_expanded_work_and_pack(self):
        self.window.expand_all();self.window.pack.setCurrentIndex(self.window.pack.findData('shmups'))
        self.window.close();self.window=MainWindow(self.db,Path(__file__).resolve().parents[1])
        self.assertEqual(self.window.pack.currentData(),'shmups');self.assertIn(self.first['work_id'],self.window.model.expanded)
