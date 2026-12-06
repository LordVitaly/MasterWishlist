from __future__ import annotations
import json
import logging
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import date
from pathlib import Path
from PySide6.QtCore import (Qt,QTimer,QObject,QEvent,QThread,Signal,Slot,QUrl,QByteArray)
from PySide6.QtGui import QAction,QKeySequence,QDesktopServices
from PySide6.QtWidgets import (QApplication,QMainWindow,QWidget,QVBoxLayout,QHBoxLayout,QLabel,QLineEdit,QPushButton,
    QToolButton,QMenu,QListWidget,QComboBox,QCheckBox,QTableView,QAbstractItemView,QSplitter,QFrame,QGroupBox,
    QButtonGroup,QSpinBox,QFileDialog,QDialog,QProgressBar,QStyle,QScrollArea)
from . import __version__
from .database import Database
from .domain import CONDITIONS,COST_MODES,PRIORITIES,AVAILABILITY,cents,valid_date,ValidationError,ImportCancelled
from .importer import import_csv,ImportReport,ImportOptions
from .models import GameTableModel,COLUMNS
from .catalog import load_catalog
from .dialogs import (GameDialog,GroupDialog,ReviewDialog,MissingDialog,ImportDialog,TextDialog,tell,ask,combo,plain_label)

SCOPES=[('all','Все релизы'),('wishlist','Мастер-вишлист'),('owned','Уже в коллекции'),('not_owned','Ещё в планах'),
        ('core','Ядро'),('high','Очень хочу'),('grail','Граали'),('not_pursuing','Не преследую сейчас'),('duplicates','Дубли')]

class ImportWorker(QObject):
    progressed=Signal(int,int)
    completed=Signal(object)
    failed=Signal(str,str)
    ended=Signal()
    def __init__(self,db_path,path,source,options,cancelled):
        super().__init__();self.db_path=db_path;self.path=path;self.source=source;self.options=options;self.cancelled=cancelled
    @Slot()
    def run(self):
        db=None
        try:
            db=Database(self.db_path)
            if self.source.startswith('handoff_'):
                from .handoff import export_handoff,preview_handoff,import_handoff
                if self.source=='handoff_export':result=export_handoff(db,self.path,self.cancelled.is_set)
                elif self.source=='handoff_preview':result=preview_handoff(db,self.path,self.cancelled.is_set)
                else:result=import_handoff(db,self.path,cancelled=self.cancelled.is_set,**self.options)
            elif self.source in ('metadata','metadata_preview'):
                from .metadata import read_catalog,plan_catalog,import_catalog
                if self.source=='metadata_preview':
                    file=read_catalog(self.path,self.cancelled.is_set)
                    uid=file.info.get('ID каталога') or self.options.get('pack_uid','shmups')
                    _,report=plan_catalog(db,file,uid,self.cancelled.is_set)
                    result=(report,file.sha256)
                else:
                    result=import_catalog(db,self.path,**self.options,progress=self.progressed.emit,cancelled=self.cancelled.is_set)
            elif self.source in ('dictionary','dictionary_preview'):
                from .dictionary import read_dictionary,plan_dictionary,import_dictionary
                if self.source=='dictionary_preview':
                    import hashlib
                    document,blob=read_dictionary(self.path)
                    _,_,report=plan_dictionary(db,document,cancelled=self.cancelled.is_set)
                    result=(report,hashlib.sha256(blob).hexdigest())
                else:result=import_dictionary(db,self.path,**self.options,progress=self.progressed.emit,cancelled=self.cancelled.is_set)
            else:result=import_csv(db,self.path,self.source,self.options,self.progressed.emit,self.cancelled.is_set)
            self.completed.emit(result)
        except ImportCancelled as exc:self.failed.emit(str(exc),'cancelled')
        except Exception as exc:
            import traceback
            logging.exception('Import failed');self.failed.emit(str(exc),traceback.format_exc())
        finally:
            if db:db.close()
            self.ended.emit()

class ImportProgress(QDialog):
    def __init__(self,parent,cancelled):
        super().__init__(parent);self.cancelled=cancelled;self.running=True;self.setWindowTitle('Импорт')
        self.setMinimumWidth(530);self.setWindowModality(Qt.WindowModality.ApplicationModal)
        v=QVBoxLayout(self);self.label=plain_label('Чтение и проверка файла…');v.addWidget(self.label)
        self.bar=QProgressBar();self.bar.setRange(0,0);v.addWidget(self.bar)
        self.cancel=QPushButton('Отменить импорт');self.cancel.clicked.connect(self.request_cancel);v.addWidget(self.cancel)
    def request_cancel(self):
        self.cancelled.set();self.cancel.setEnabled(False);self.label.setText('Отмена: ожидается безопасный откат транзакции…')
    def reject(self):
        if self.running:self.request_cancel()
        else:super().reject()
    @Slot(int,int)
    def progress(self,current,total):
        self.bar.setRange(0,total);self.bar.setValue(current)
        if not self.cancelled.is_set():self.label.setText(f'Обработано строк: {current:,} / {total:,}'.replace(',',' '))
    @Slot()
    def finish(self):
        self.running=False;self.accept()

class MainWindow(QMainWindow):
    CATALOG_ASYNC_THRESHOLD=5000
    def __init__(self,db:Database,resource_root:Path,*,switch_callback=None,managed_root=None):
        super().__init__();self.db=db;self.resource_root=resource_root;self.switch_callback=switch_callback
        self.managed_root=Path(managed_root or db.path.parent).resolve()
        self.sort_key='title';self.sort_desc=False;self.restoring=True
        self._catalog_executor=None;self._catalog_future=None;self._catalog_pending=None;self._catalog_cancel=None
        self._closing=False;self._pending_select_id=None
        self._catalog_timer=QTimer(self);self._catalog_timer.setInterval(40);self._catalog_timer.timeout.connect(self.poll_catalog)
        self.setWindowTitle(f'Master Wishlist · {__version__}'+(' · ДЕМО' if db.settings('demo',False) else ''));self.resize(1430,850)
        self.setWindowIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_DialogApplyButton))
        center=QWidget();self.setCentralWidget(center);outer=QVBoxLayout(center);outer.setContentsMargins(18,16,18,6);outer.setSpacing(14)
        top=QHBoxLayout();top.setSpacing(10);outer.addLayout(top)
        brand=QWidget();brand.setFixedWidth(232);brand_layout=QVBoxLayout(brand);brand_layout.setContentsMargins(0,0,0,0);brand_layout.setSpacing(2)
        label=QLabel('Master Wishlist');label.setObjectName('brandTitle');brand_layout.addWidget(label)
        label=QLabel('Игровая коллекция');label.setObjectName('quietNote');brand_layout.addWidget(label);top.addWidget(brand)
        self.search=QLineEdit();self.search.setObjectName('searchField');self.search.setPlaceholderText('Найти игру…  Ctrl+F');self.search.setClearButtonEnabled(True);self.search.setMinimumWidth(180);top.addWidget(self.search,1)
        self.add_button=QPushButton('+ Игра');self.add_button.setObjectName('primaryButton');self.add_button.clicked.connect(self.add_game);top.addWidget(self.add_button)
        self.import_button=QToolButton();self.import_button.setText('Импорт');self.import_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        import_menu=QMenu(self);self.import_button.setMenu(import_menu);top.addWidget(self.import_button)
        import_menu.addAction('Коллекция PriceCharting · CSV…',lambda:self.import_file('pricecharting'))
        import_menu.addAction('Вишлист · CSV…',lambda:self.import_file('wishlist'))
        import_menu.addAction('Каталог · XLSX…',self.import_catalog_file)
        import_menu.addSeparator();import_menu.addAction('Создать шаблон каталога…',self.catalog_template)
        menu_button=QToolButton();menu_button.setText('Данные и помощь');menu_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu=QMenu(self);menu_button.setMenu(menu);top.addWidget(menu_button)
        for text,fn in [('Резервная копия…',self.backup),('Серии и связи…',self.edit_dictionary),('Экспорт словаря связей…',self.export_dictionary_file),('Импорт словаря связей…',self.import_dictionary_file),('Отсутствующие строки каталогов…',self.missing_metadata),('Экспорт всей базы в CSV + JSON…',self.export),('Открыть папку с базой',self.open_data),
                        ('Открыть папку резервных копий',self.open_backups),('История импортов',self.history),
                        ('Проверить целостность базы',self.check_integrity)]:
            action=menu.addAction(text);action.triggered.connect(fn)
        if switch_callback:
            menu.addSeparator()
            menu.addAction('Открыть другую базу…',self.open_another)
            menu.addAction('Создать новую базу…',self.new_database)
        menu.addSeparator();menu.addAction('Открыть шаблоны CSV',self.open_examples);menu.addAction('Инструкция',self.help);menu.addAction('О программе',self.about)
        middle=QSplitter(Qt.Orientation.Horizontal);middle.setHandleWidth(14);middle.setChildrenCollapsible(False);outer.addWidget(middle,1)
        sidebar=QWidget();sidebar.setObjectName('sidebar');sidebar.setMinimumWidth(206);side=QVBoxLayout(sidebar);side.setContentsMargins(12,14,12,14);side.setSpacing(8)
        label=QLabel('Библиотека');label.setObjectName('sectionLabel');side.addWidget(label)
        self.filters=QListWidget();self.filters.setObjectName('navigation')
        for key,label in SCOPES:self.filters.addItem(label)
        self.filters.setCurrentRow(0);self.filters.setFixedHeight(self.filters.sizeHintForRow(0)*len(SCOPES)+4)
        self.filters.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff);side.addWidget(self.filters)
        side.addSpacing(6)
        self.pack=QComboBox();self.platform=QComboBox();self.region=QComboBox()
        self.cost_view=combo({'total':'Сумма по релизу','min':'Минимум за экземпляр'},'total')
        for title,widget in [('Пак каталога',self.pack),('Платформа',self.platform),('Регион',self.region),('Себестоимость',self.cost_view)]:
            label=QLabel(title);label.setObjectName('sectionLabel');side.addWidget(label);side.addWidget(widget)
        reset=QPushButton('Сбросить фильтры');reset.setObjectName('quietButton');reset.clicked.connect(self.reset_filters);side.addWidget(reset)
        side.addSpacing(6);self.review_button=QPushButton('Проверка и ИИ: 0');self.review_button.setObjectName('quietButton');self.review_button.clicked.connect(self.review);side.insertWidget(2,self.review_button)
        self.missing_button=QPushButton('Нет в выгрузке: 0');self.missing_button.setObjectName('quietButton');self.missing_button.clicked.connect(self.missing);side.addWidget(self.missing_button)
        side.addStretch(1)
        side_scroll=QScrollArea();side_scroll.setWidgetResizable(True);side_scroll.setFrameShape(QFrame.Shape.NoFrame)
        side_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        side_scroll.setMinimumWidth(228);side_scroll.setMaximumWidth(290);side_scroll.setWidget(sidebar)
        middle.addWidget(side_scroll)
        table_panel=QWidget();table_panel.setObjectName('tablePanel');tv=QVBoxLayout(table_panel);tv.setContentsMargins(1,12,1,1);tv.setSpacing(10)
        table_top=QHBoxLayout();table_top.setContentsMargins(14,0,14,0);table_top.setSpacing(12);tv.addLayout(table_top)
        titles=QVBoxLayout();titles.setSpacing(4);self.page_title=QLabel('Все релизы');self.page_title.setObjectName('pageTitle');titles.addWidget(self.page_title)
        self.visible_count=QLabel('');self.visible_count.setObjectName('visibleCount');titles.addWidget(self.visible_count);table_top.addLayout(titles,1)
        self.group_view=QCheckBox('Серии и версии');self.group_view.setToolTip('Одиночные релизы доступны сразу. Развернуть можно серии и игры с несколькими версиями.');self.group_view.setChecked(True);table_top.addWidget(self.group_view)
        self.group_view.toggled.connect(lambda _:self.refresh())
        self.tree_button=QToolButton();self.tree_button.setText('Действия');self.tree_button.setObjectName('quietButton');self.tree_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        tree_menu=QMenu(self);self.tree_button.setMenu(tree_menu);table_top.addWidget(self.tree_button)
        tree_menu.addAction('Развернуть всё',self.expand_all);tree_menu.addAction('Свернуть всё',self.collapse_all);tree_menu.addSeparator()
        tree_menu.addAction('Объединить выбранные…',self.group_selected);tree_menu.addAction('+ Версия выбранной игры',self.add_version)
        tree_menu.addSeparator()
        tree_menu.addAction('Включить в вишлист',lambda:self.batch('wanted',1))
        tree_menu.addAction('Убрать из вишлиста',lambda:self.batch('wanted',0))
        self.table=QTableView();self.table.setObjectName('collectionTable');self.model=GameTableModel(self);self.table.setModel(self.model)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows);self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers);self.table.setAlternatingRowColors(True);self.table.setShowGrid(False)
        self.table.setWordWrap(False);self.table.verticalHeader().setVisible(False);self.table.verticalHeader().setDefaultSectionSize(34)
        self.table.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft|Qt.AlignmentFlag.AlignVCenter)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setSortingEnabled(True);self.table.sortByColumn(1,Qt.SortOrder.AscendingOrder)
        widths=[32,240,130,62,112,100,120,105,52,98,105,100,220,140,260]
        for i,width in enumerate(widths):self.table.setColumnWidth(i,width)
        order=[0,1,2,3,4,13,11,8,9,5,6,7,10,12,14]
        for visual,logical in enumerate(order):self.table.horizontalHeader().moveSection(self.table.horizontalHeader().visualIndex(logical),visual)
        self.column_actions={}
        columns_menu=tree_menu.addMenu('Столбцы')
        for i,(_,label) in enumerate(COLUMNS):
            visible=i in (0,1,2,3,4,13,11,8,9)
            self.table.setColumnHidden(i,not visible)
            action=columns_menu.addAction(label);action.setCheckable(True);action.setChecked(visible)
            action.setEnabled(i!=1);action.toggled.connect(lambda shown,c=i:self.table.setColumnHidden(c,not shown))
            self.column_actions[i]=action
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu);self.table.customContextMenuRequested.connect(self.context_menu)
        self.table.doubleClicked.connect(lambda _:self.edit_game());self.table.installEventFilter(self);self.table.viewport().installEventFilter(self)
        tv.addWidget(self.table,1)
        hint=QLabel('Двойной клик / F2 — раскрыть группу или изменить релиз');hint.setObjectName('quietNote');hint.setContentsMargins(14,0,8,6);tv.addWidget(hint)
        right_panel=QWidget();right_layout=QVBoxLayout(right_panel);right_layout.setContentsMargins(0,0,0,0);right_layout.setSpacing(12);right_layout.addWidget(table_panel,1)
        middle.addWidget(right_panel);middle.setStretchFactor(1,1);middle.setSizes([228,1200])
        quick=QGroupBox('Быстрая покупка');qv=QVBoxLayout(quick)
        qr=QHBoxLayout();qv.addLayout(qr);self.selected_label=plain_label('Выберите релиз в таблице.');qr.addWidget(self.selected_label,1)
        self.conditions=QButtonGroup(self);self.condition_buttons={}
        for condition,text in zip(CONDITIONS,('+ New','+ CIB','+ Boxed','+ Loose','+ Other')):
            button=QPushButton(text);button.setCheckable(True);self.conditions.addButton(button);self.condition_buttons[condition]=button
            button.clicked.connect(lambda checked=False,c=condition:self.choose_condition(c));qr.addWidget(button)
        self.condition_buttons['CIB'].setChecked(True)
        qr=QHBoxLayout();qv.addLayout(qr);qr.addWidget(QLabel('Цена $'))
        self.quick_cost=QLineEdit();self.quick_cost.setPlaceholderText('неизвестно');self.quick_cost.setMaximumWidth(105);self.quick_cost.returnPressed.connect(self.quick_add);qr.addWidget(self.quick_cost)
        self.quick_mode=combo(COST_MODES,'per_unit');self.quick_mode.setMaximumWidth(145);qr.addWidget(self.quick_mode)
        qr.addWidget(QLabel('×'));self.quick_qty=QSpinBox();self.quick_qty.setRange(1,100000);self.quick_qty.setValue(1);self.quick_qty.setMaximumWidth(82);qr.addWidget(self.quick_qty)
        self.quick_date=QLineEdit(date.today().isoformat());self.quick_date.setMaximumWidth(110);self.quick_date.returnPressed.connect(self.quick_add);qr.addWidget(self.quick_date)
        self.quick_button=QPushButton('Добавить в коллекцию');self.quick_button.setObjectName('primaryButton');self.quick_button.clicked.connect(self.quick_add);qr.addWidget(self.quick_button);qr.addStretch(1)
        right_layout.addWidget(quick);self.quick_panel=quick
        self.stats_label=QLabel();self.stats_label.setObjectName('statsLabel');self.stats_label.setWordWrap(True);outer.addWidget(self.stats_label)
        self.statusBar().showMessage(str(self.db.path))
        self.search_timer=QTimer(self);self.search_timer.setInterval(160);self.search_timer.setSingleShot(True);self.search_timer.timeout.connect(self.refresh)
        self.search.textChanged.connect(lambda _:self.search_timer.start())
        self.filters.currentRowChanged.connect(lambda _:self.refresh());self.platform.currentIndexChanged.connect(lambda _:self.refresh());self.region.currentIndexChanged.connect(lambda _:self.refresh())
        self.pack.currentIndexChanged.connect(lambda _:self.refresh())
        self.cost_view.currentIndexChanged.connect(self.cost_changed)
        self.model.sortRequested.connect(self.sort_changed);self.table.selectionModel().selectionChanged.connect(self.selection_changed)
        find=QAction(self);find.setShortcut(QKeySequence.StandardKey.Find);find.triggered.connect(self.focus_search);self.addAction(find)
        new=QAction(self);new.setShortcut(QKeySequence('Ctrl+N'));new.triggered.connect(self.add_game);self.addAction(new)
        edit=QAction(self);edit.setShortcut(QKeySequence('F2'));edit.triggered.connect(self.edit_game);self.addAction(edit)
        self.populate_filters();self.restore_state();self.restoring=False;self.refresh()
    def eventFilter(self,obj,event):
        if obj is self.table.viewport() and event.type()==QEvent.Type.MouseButtonRelease and event.button()==Qt.MouseButton.LeftButton:
            index=self.table.indexAt(event.position().toPoint())
            if index.isValid() and index.column()==1:
                row=self.model.rows[index.row()]
                if row.get('is_group') and event.position().x()-self.table.visualRect(index).left()<30+row.get('depth',0)*20:
                    self.model.toggle(index.row());self.table.selectRow(index.row());return True
        if obj is self.table and event.type()==QEvent.Type.KeyPress and event.key() in (Qt.Key.Key_Left,Qt.Key.Key_Right):
            index=self.table.currentIndex()
            if index.isValid():
                row=self.model.rows[index.row()]
                if row.get('is_group'):
                    opened=row['node_key'] not in self.model.collapsed_sections if row.get('is_series') else row['work_id'] in self.model.expanded
                    if opened!=(event.key()==Qt.Key.Key_Right):self.model.toggle(index.row());self.table.selectRow(index.row())
                    return True
        if obj is self.table and event.type()==QEvent.Type.KeyPress and not event.modifiers():
            keys={Qt.Key.Key_N:'New / Sealed',Qt.Key.Key_C:'CIB',Qt.Key.Key_B:'Boxed / Incomplete',Qt.Key.Key_L:'Loose'}
            if event.key() in keys:self.choose_condition(keys[event.key()]);return True
            if event.key()==Qt.Key.Key_Escape:self.quick_cost.clear();return True
        return super().eventFilter(obj,event)
    def populate_filters(self):
        selected_pack=self.pack.currentData();self.pack.blockSignals(True);self.pack.clear();self.pack.addItem('Все паки','')
        for r in self.db.conn.execute('SELECT uid,title FROM catalog_packs ORDER BY title'):self.pack.addItem(r['title'],r['uid'])
        self.pack.setCurrentIndex(max(0,self.pack.findData(selected_pack)));self.pack.blockSignals(False)
        current_p=self.platform.currentData();current_r=self.region.currentData()
        platforms,regions=self.db.filter_values()
        for widget in (self.platform,self.region):widget.blockSignals(True);widget.clear()
        self.platform.addItem('Все платформы','');self.region.addItem('Все регионы','');self.region.addItem('Не определён','__UNKNOWN__')
        for p in platforms:self.platform.addItem(p,p)
        for r in regions:self.region.addItem(r,r)
        for widget,current in ((self.platform,current_p),(self.region,current_r)):
            ix=widget.findData(current);widget.setCurrentIndex(max(ix,0));widget.blockSignals(False)
    def scope(self):
        return SCOPES[max(0,self.filters.currentRow())][0]
    def refresh(self):
        if self.restoring or self._closing:return
        options=dict(search=self.search.text(),scope=self.scope(),platform=self.platform.currentData() or '',
             region=self.region.currentData() or '',pack=self.pack.currentData() or '',sort=self.sort_key,descending=self.sort_desc)
        if self._catalog_future or self.db.conn.execute('SELECT COUNT(*) FROM games').fetchone()[0]>=self.CATALOG_ASYNC_THRESHOLD:
            self._catalog_pending=(options,self.group_view.isChecked())
            if self._catalog_future:self._catalog_cancel.set()
            else:self.start_catalog()
            self.visible_count.setText('Обновление таблицы… Можно продолжать поиск и менять фильтры.')
            return
        self.apply_catalog(self.db.query_games(**options))
    def start_catalog(self):
        options,grouped=self._catalog_pending;self._catalog_pending=None
        if self._catalog_executor is None:self._catalog_executor=ThreadPoolExecutor(max_workers=1,thread_name_prefix='catalog')
        self._catalog_cancel=threading.Event()
        self._catalog_future=self._catalog_executor.submit(load_catalog,self.db.path,options,grouped,self._catalog_cancel)
        self._catalog_timer.start()
    def poll_catalog(self):
        if self._closing or not self._catalog_future or not self._catalog_future.done():return
        future=self._catalog_future;self._catalog_future=None
        if self._catalog_pending:
            self.start_catalog();return
        self._catalog_timer.stop()
        try:self.apply_catalog(*future.result())
        except Exception as exc:
            logging.exception('Catalog refresh failed');self.visible_count.setText('Не удалось обновить таблицу.')
            tell(self,'Не удалось обновить таблицу',exc,error=True)
    def apply_catalog(self,rows,groups=None,stats=None,review_count=None,missing_count=None):
        from PySide6.QtCore import QItemSelectionModel,QItemSelection
        selected=[self.model.rows[i.row()] for i in self.table.selectionModel().selectedRows()]
        keys={r.get('node_key',('release',r['id'])) for r in selected}
        pending=self._pending_select_id;self._pending_select_id=None
        self.model.grouped=self.group_view.isChecked();self.model.sort_key=self.sort_key;self.model.sort_desc=self.sort_desc
        self.model.set_rows(rows,groups)
        count=len(self.model.groups) if self.model.grouped else len({r['work_id'] for r in rows})
        self.page_title.setText(SCOPES[max(0,self.filters.currentRow())][1])
        self.visible_count.setText(f'Игр: {count:,}   ·   Релизов по фильтру: {len(rows):,}'.replace(',',' '))
        if pending:self.select_id(pending)
        else:
            self.model.reveal_ids({r['id'] for r in selected if r['id'] is not None})
            selection=QItemSelection()
            for i,row in enumerate(self.model.rows):
                if row.get('node_key',('release',row['id'])) in keys:
                    selection.select(self.model.index(i,0),self.model.index(i,self.model.columnCount()-1))
            self.table.selectionModel().select(selection,QItemSelectionModel.SelectionFlag.Select|QItemSelectionModel.SelectionFlag.Rows)
        self.selection_changed()
        s=stats if stats is not None else self.db.stats()
        self.stats_label.setText(f"Вишлист, релизов: {s['wishlist'] or 0:,}   ·   Собрано релизов: {s['owned'] or 0:,}   ·   Ядро: {s['core_owned'] or 0:,} / {s['core_total'] or 0:,}   ·   Граали: {s['grails'] or 0:,}   |   Вся коллекция: {s['owned_releases'] or 0:,} релизов / {s['copies'] or 0:,} экз.".replace(',',' '))
        if review_count is None:review_count=self.db.conn.execute("SELECT COUNT(*) FROM reviews WHERE status='open'").fetchone()[0]
        if missing_count is None:missing_count=len(self.db.missing())
        self.review_button.setText(f'Проверка и ИИ: {review_count}');self.missing_button.setText(f'Нет в выгрузке: {missing_count}')
    def sort_changed(self,key,descending):
        self.sort_key=key;self.sort_desc=descending;self.refresh()
    def cost_changed(self,*_):
        self.model.cost_mode=self.cost_view.currentData();self.model.headerDataChanged.emit(Qt.Orientation.Horizontal,9,9)
        if self.sort_key in ('cost_total','cost_min'):self.sort_key='cost_min' if self.model.cost_mode=='min' else 'cost_total'
        self.refresh()
    def selected_ids(self):
        ids=[]
        for idx in self.table.selectionModel().selectedRows():
            row=self.model.rows[idx.row()]
            ids.extend(r['id'] for r in row['members']) if row.get('is_group') else ids.append(row['id'])
        return list(dict.fromkeys(ids))
    def selected_id(self):
        selected=self.table.selectionModel().selectedRows()
        if len(selected)!=1:return None
        row=self.model.rows[selected[0].row()]
        return row['id'] if not row.get('is_group') else None
    def selection_changed(self,*_):
        gid=self.selected_id();self.quick_panel.setEnabled(gid is not None)
        if gid:
            index=self.table.selectionModel().selectedRows()[0].row();g=self.model.rows[index]
            self.selected_label.setText(f"{g['title']}  |  {g['platform']}  |  {g['region'] or '?'}  |  {g['edition'] or 'Обычное издание'}")
        else:self.selected_label.setText('Выберите один релиз для быстрой покупки.' if self.selected_ids() else 'Выберите релиз в таблице.')
    def choose_condition(self,condition):
        if not self.selected_id():return
        self.condition_buttons[condition].setChecked(True);self.quick_cost.setFocus();self.quick_cost.selectAll()
    def quick_add(self):
        gid=self.selected_id()
        if not gid:return
        try:
            condition=next(c for c,b in self.condition_buttons.items() if b.isChecked())
            data={'condition':condition,'quantity':self.quick_qty.value(),'cost_basis_cents':cents(self.quick_cost.text()),
                  'cost_mode':self.quick_mode.currentData(),'date_purchased':valid_date(self.quick_date.text()),'date_entered':date.today().isoformat()}
            self.db.add_ownership(gid,data);self.quick_cost.clear();self.quick_qty.setValue(1);self.refresh();self.table.setFocus()
            self.statusBar().showMessage('Покупка сохранена. Если строка исчезла, она больше не подходит под фильтр «Ещё в планах».',9000)
        except Exception as exc:tell(self,'Покупка не добавлена',exc,error=True)
    def focus_search(self):self.search.setFocus();self.search.selectAll()
    def reset_filters(self):
        self.pack.setCurrentIndex(0)
        self.restoring=True;self.filters.setCurrentRow(0);self.platform.setCurrentIndex(0);self.region.setCurrentIndex(0);self.search.clear();self.restoring=False;self.refresh()
    def add_game(self):
        dialog=GameDialog(self.db,parent=self)
        if dialog.exec()==QDialog.DialogCode.Accepted:
            self.populate_filters();self.refresh();self.select_id(dialog.saved_id)
    def select_id(self,gid):
        if self._catalog_future:self._pending_select_id=gid
        if self.model.grouped:self.model.reveal(gid)
        for i,g in enumerate(self.model.rows):
            if g['id']==gid:self.table.selectRow(i);self.table.scrollTo(self.model.index(i,1));break
    def edit_game(self):
        selected=self.table.selectionModel().selectedRows()
        if len(selected)==1:
            position=selected[0].row()
            if self.model.toggle(position):
                self.table.selectRow(position);self.selection_changed();return
        gid=self.selected_id()
        if gid:
            GameDialog(self.db,gid,self).exec();self.populate_filters();self.refresh()
    def selected_work(self):
        rows=[self.model.rows[i.row()] for i in self.table.selectionModel().selectedRows()]
        return rows[0] if rows and not any(r.get('is_series') for r in rows) and len({r['work_id'] for r in rows})==1 else None
    def add_version(self):
        row=self.selected_work()
        if not row:
            tell(self,'Выберите игру','Выберите одну игру или её версию в таблице.');return
        dialog=GameDialog(self.db,parent=self,canonical_title=row['canonical_title'],canonical_work_id=row['work_id'])
        if dialog.exec()==QDialog.DialogCode.Accepted:
            self.populate_filters();self.refresh();self.select_id(dialog.saved_id)
    def group_selected(self):
        ids=self.selected_ids()
        if not ids:
            tell(self,'Выберите версии','Выберите релизы или группы через Ctrl / Shift. Можно временно выключить группировку.');return
        first=self.model.rows[self.table.selectionModel().selectedRows()[0].row()]
        dialog=GroupDialog(self.db,first['canonical_title'],self)
        if dialog.exec()==QDialog.DialogCode.Accepted:
            try:self.db.group_games(ids,dialog.title.currentText());self.refresh()
            except Exception as exc:tell(self,'Не удалось объединить',exc,error=True)
    def rename_work(self):
        row=self.selected_work()
        if not row:return
        dialog=GroupDialog(self.db,row['canonical_title'],self,rename=True)
        if dialog.exec()==QDialog.DialogCode.Accepted:
            try:self.db.rename_work(row['work_id'],dialog.title.currentText());self.refresh()
            except Exception as exc:tell(self,'Не удалось переименовать',exc,error=True)
    def context_menu(self,point):
        ids=self.selected_ids()
        if not ids:return
        menu=QMenu(self)
        if self.selected_work():
            menu.addAction('Добавить версию этой игры',self.add_version)
            menu.addAction('Изменить общее название игры…',self.rename_work)
        menu.addAction('Объединить / перенести выбранные версии…',self.group_selected)
        if len(ids)==1:menu.addAction('Редактировать релиз',self.edit_game)
        menu.addAction('Включить в мастер-вишлист',lambda:self.batch('wanted',1))
        menu.addAction('Убрать из мастер-вишлиста',lambda:self.batch('wanted',0))
        priority=menu.addMenu('Приоритет')
        for value,label in PRIORITIES.items():priority.addAction(label,lambda checked=False,v=value:self.batch('priority',v))
        status=menu.addMenu('Статус поиска')
        for value,label in AVAILABILITY.items():status.addAction(label,lambda checked=False,v=value:self.batch('availability_status',v))
        if len(ids)==1:menu.addSeparator();menu.addAction('Удалить пустой релиз…',self.delete_empty)
        menu.exec(self.table.viewport().mapToGlobal(point))
    def batch(self,field,value):
        ids=self.selected_ids()
        if len(ids)>1 and not ask(self,'Несколько релизов',f'Применить изменение к {len(ids)} релизам?'):return
        self.db.batch_wishlist(ids,field,value);self.refresh()
    def delete_empty(self):
        gid=self.selected_id()
        if gid and ask(self,'Удаление пустого релиза','Удалить релиз без экземпляров? Будет создана резервная копия.'):
            try:self.db.backup(automatic=True,label='delete');self.db.delete_empty_game(gid);self.populate_filters();self.refresh()
            except Exception as exc:tell(self,'Не удалено',exc,error=True)
    def import_file(self,source):
        folder=self.db.path.parent/('wishlists' if source=='wishlist' else 'pricecharting')
        folder.mkdir(parents=True,exist_ok=True)
        filename,_=QFileDialog.getOpenFileName(self,'Выбрать CSV',str(folder),'CSV (*.csv *.tsv);;Все файлы (*)')
        if not filename:return
        dialog=ImportDialog(self.db,Path(filename),source,self)
        if dialog.exec()!=QDialog.DialogCode.Accepted:return
        cancelled=threading.Event();progress=ImportProgress(self,cancelled)
        thread=QThread(self);worker=ImportWorker(self.db.path,Path(filename),source,dialog.options(),cancelled);worker.moveToThread(thread)
        results=[];errors=[]
        worker.progressed.connect(progress.progress);worker.completed.connect(results.append);worker.failed.connect(lambda text,detail:errors.append((text,detail)))
        thread.started.connect(worker.run);worker.ended.connect(thread.quit);worker.ended.connect(worker.deleteLater)
        thread.finished.connect(progress.finish)
        thread.start();progress.exec();thread.wait();thread.deleteLater()
        self.populate_filters();self.refresh()
        if results:
            result=results[0];TextDialog('Импорт завершён',result.text(),self).exec()
        elif errors:
            text,detail=errors[0];tell(self,'Импорт отменён' if detail=='cancelled' else 'Импорт не применён',text,error=detail!='cancelled',details='' if detail=='cancelled' else detail)
    def expand_all(self):
        self.model.expand_all();self.selection_changed()
    def collapse_all(self):
        self.model.collapse_all();self.selection_changed()
    def run_catalog_job(self,path,source,options):
        cancelled=threading.Event();progress=ImportProgress(self,cancelled)
        if source.endswith('_preview'):progress.setWindowTitle('Предварительная проверка')
        thread=QThread(self);worker=ImportWorker(self.db.path,path,source,options,cancelled);worker.moveToThread(thread)
        results=[];errors=[]
        worker.progressed.connect(progress.progress);worker.completed.connect(results.append)
        worker.failed.connect(lambda text,detail:errors.append((text,detail)))
        thread.started.connect(worker.run);worker.ended.connect(thread.quit);worker.ended.connect(worker.deleteLater)
        thread.finished.connect(progress.finish);thread.start();progress.exec();thread.wait();thread.deleteLater()
        if errors:
            text,detail=errors[0];tell(self,'Операция отменена' if detail=='cancelled' else 'Операция не применена',text,error=detail!='cancelled',details='' if detail=='cancelled' else detail)
        return results[0] if results else None
    def import_catalog_file(self):
        from .catalog_dialogs import PackDialog,PreviewDialog
        from .catalog_format import file_info
        folder=self.db.path.parent/'metadata';folder.mkdir(exist_ok=True)
        filename,_=QFileDialog.getOpenFileName(self,'Каталог XLSX',str(folder),'Excel (*.xlsx)')
        if not filename:return
        try:info=file_info(filename)
        except Exception as exc:tell(self,'Не удалось прочитать каталог',exc,error=True);return
        if info:options=dict(pack_uid=info['ID каталога'],pack_title=info['Название каталога'])
        else:
            pack=PackDialog(self.db,self)
            if pack.exec()!=QDialog.DialogCode.Accepted:return
            options=dict(pack_uid=pack.pack.currentText().strip(),pack_title=pack.title.text().strip())
        result=self.run_catalog_job(Path(filename),'metadata_preview',options)
        if not result:return
        report,sha=result
        if PreviewDialog(report,self).exec()!=QDialog.DialogCode.Accepted:return
        result=self.run_catalog_job(Path(filename),'metadata',{**options,'expected_sha':sha})
        self.populate_filters();self.refresh()
        if result:TextDialog('Каталог импортирован',result.text(),self).exec()
    def catalog_template(self):
        from .catalog_dialogs import PackDialog
        from .catalog_format import filename,workbook_bytes
        pack=PackDialog(self.db,self);pack.setWindowTitle('Новый каталог');pack.pack.setEditText('');pack.title.clear()
        if pack.exec()!=QDialog.DialogCode.Accepted:return
        try:
            uid=pack.pack.currentText().strip();title=pack.title.text().strip()
            if not title:raise ValidationError('Название каталога обязательно.')
            folder=self.db.path.parent/'metadata';folder.mkdir(exist_ok=True)
            path,_=QFileDialog.getSaveFileName(self,'Шаблон каталога',str(folder/filename(uid)),'Excel (*.xlsx)')
            if path:
                if Path(path).exists():raise ValidationError('Выберите новое имя: существующий каталог не перезаписывается шаблоном.')
                Path(path).write_bytes(workbook_bytes([],uid,title));tell(self,'Шаблон готов',path)
        except Exception as exc:tell(self,'Шаблон не создан',exc,error=True)
    def import_dictionary_file(self):
        from .catalog_dialogs import PreviewDialog
        folder=self.db.path.parent/'dictionaries';folder.mkdir(exist_ok=True)
        filename,_=QFileDialog.getOpenFileName(self,'Словарь связей',str(folder),'JSON (*.json)')
        if not filename:return
        result=self.run_catalog_job(Path(filename),'dictionary_preview',{})
        if not result:return
        report,sha=result
        if PreviewDialog(report,self,dictionary=True).exec()!=QDialog.DialogCode.Accepted:return
        result=self.run_catalog_job(Path(filename),'dictionary',{'expected_sha':sha})
        self.refresh()
        if result:TextDialog('Словарь импортирован',result.text(),self).exec()
    def export_dictionary_file(self):
        from .dictionary import export_dictionary
        folder=self.db.path.parent/'dictionaries';folder.mkdir(exist_ok=True)
        filename,_=QFileDialog.getSaveFileName(self,'Экспорт словаря',str(folder/'catalog_dictionary.json'),'JSON (*.json)')
        if filename:
            try:
                path=Path(filename)
                if path.resolve()==self.db.path or path.suffix.lower()!='.json':raise ValidationError('Выберите отдельный файл .json.')
                temporary=path.with_suffix('.tmp');temporary.write_text(json.dumps(export_dictionary(self.db),ensure_ascii=False,indent=2),'utf-8');temporary.replace(path)
                tell(self,'Словарь сохранён',str(path))
            except Exception as exc:tell(self,'Ошибка экспорта словаря',exc,error=True)
    def edit_dictionary(self):
        from .catalog_dialogs import DictionaryEditor
        work=self.selected_work()
        DictionaryEditor(self.db,self,work.get('work_uid') if work else None).exec();self.refresh()
    def missing_metadata(self):
        from .metadata import missing_catalog
        rows=missing_catalog(self.db)
        TextDialog('Нет в последнем импорте каталога',json.dumps(rows,ensure_ascii=False,indent=2) if rows else 'Отсутствующих строк нет.',self).exec()
    def review(self):
        from .handoff_dialog import HandoffDialog
        HandoffDialog(self.db,self).exec();self.populate_filters();self.refresh()
    def missing(self):MissingDialog(self.db,self).exec();self.refresh()
    def backup(self):
        try:path=self.db.backup();tell(self,'Резервная копия создана',f'База сохранена в:\n{path}\n\nЭту .db-копию можно переносить на другой компьютер.')
        except Exception as exc:tell(self,'Не удалось создать резервную копию',exc,error=True)
    def export(self):
        filename,_=QFileDialog.getSaveFileName(self,'Экспорт всей базы',str(self.db.path.parent/f'collection_export_{date.today().isoformat()}.zip'),'ZIP (*.zip)')
        if filename:
            try:self.db.export_bundle(filename);tell(self,'Экспорт готов','Все таблицы CSV, полный JSON и повторно импортируемый мастер-вишлист сохранены.\n\n'+filename)
            except Exception as exc:tell(self,'Ошибка экспорта',exc,error=True)
    def open_data(self):QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.db.path.parent)))
    def open_backups(self):
        path=self.db.path.parent/'backups';path.mkdir(exist_ok=True);QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
    def open_examples(self):QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.resource_root/'examples')))
    def history(self):
        records=self.db.history();text=[]
        for r in records:
            text.append(f"#{r['id']} · {r['imported_at']} · {r['source']} · {r['filename']}\n"+json.dumps(json.loads(r['report_json']),ensure_ascii=False,indent=2))
        TextDialog('История импортов','\n\n'.join(text) or 'Импортов пока не было.',self).exec()
    def check_integrity(self):
        result=self.db.conn.execute('PRAGMA quick_check').fetchall();foreign=self.db.conn.execute('PRAGMA foreign_key_check').fetchall()
        tell(self,'Проверка базы','\n'.join(r[0] for r in result)+f'\nНарушений внешних ключей: {len(foreign)}',error=bool(foreign) or result[0][0]!='ok')
    def help(self):
        path=self.resource_root/'README_RU.md'
        TextDialog('Инструкция',path.read_text('utf-8') if path.exists() else 'Инструкция находится в README_RU.md в архиве программы.',self).exec()
    def about(self):
        tell(self,'Master Wishlist',f'Версия {__version__}\nЛокальный desktop: Python + PySide6 + SQLite.\nНет аккаунтов, фоновых сетевых запросов и автоматической загрузки цен.\n\nБаза:\n{self.db.path}\n\nСуммы: USD, без конвертации. Цена PC — снимок из последнего CSV, не онлайн-оценка.')
    def open_another(self):
        path,_=QFileDialog.getOpenFileName(self,'Открыть локальную базу SQLite',str(self.db.path.parent),'База SQLite (*.db)')
        if path and self.switch_callback:self.switch_callback(Path(path))
    def new_database(self):
        path,_=QFileDialog.getSaveFileName(self,'Новая база — выберите новый файл',str(self.db.path.parent/'new_collection.db'),'База SQLite (*.db)')
        if path:
            if not Path(path).resolve().is_relative_to(self.managed_root):
                tell(self,'Папка данных','Создайте базу внутри папки data программы:\n'+str(self.managed_root),error=True)
            elif Path(path).exists():tell(self,'Файл уже существует','Для новой базы укажите новое имя. Существующий файл не будет перезаписан.',error=True)
            elif self.switch_callback:self.switch_callback(Path(path))
    def restore_state(self):
        state=self.db.settings('ui',{})
        self.model.expanded=set(state.get('expanded',[]));self.model.collapsed_sections=set(state.get('collapsed_sections',[]))
        self.group_view.setChecked(state.get('grouped',True))
        for widget,key in ((self.platform,'platform'),(self.region,'region'),(self.cost_view,'cost_view'),(self.pack,'pack')):
            ix=widget.findData(state.get(key));widget.setCurrentIndex(max(0,ix))
        scopes=[k for k,_ in SCOPES];scope=state.get('scope','all');self.filters.setCurrentRow(scopes.index(scope) if scope in scopes else 0)
        self.search.setText(state.get('search',''));self.model.cost_mode=self.cost_view.currentData()
        sort=state.get('sort','title');self.sort_key=sort;self.sort_desc=bool(state.get('descending',False))
        keys=[k for k,_ in COLUMNS];column=keys.index(sort) if sort in keys else (9 if sort=='cost_min' else 1)
        self.table.horizontalHeader().setSortIndicator(column,Qt.SortOrder.DescendingOrder if self.sort_desc else Qt.SortOrder.AscendingOrder)
        try:
            if state.get('geometry'):self.restoreGeometry(QByteArray.fromHex(state['geometry'].encode('ascii')))
            if state.get('header') and state.get('header_version')==4:self.table.horizontalHeader().restoreState(QByteArray.fromHex(state['header'].encode('ascii')))
            for i,action in self.column_actions.items():
                action.blockSignals(True);action.setChecked(not self.table.isColumnHidden(i));action.blockSignals(False)
        except (ValueError,TypeError):pass
    def closeEvent(self,event):
        self._closing=True;self._catalog_timer.stop();self._catalog_pending=None
        if self._catalog_cancel:self._catalog_cancel.set()
        if self._catalog_executor:self._catalog_executor.shutdown(wait=True,cancel_futures=True)
        self._catalog_future=None
        self.search_timer.stop()
        try:
            self.db.set_setting('ui',{'search':self.search.text(),'scope':self.scope(),'platform':self.platform.currentData(),'region':self.region.currentData(),
                'cost_view':self.cost_view.currentData(),'sort':self.sort_key,'descending':self.sort_desc,'grouped':self.group_view.isChecked(),'pack':self.pack.currentData(),'expanded':list(self.model.expanded),'collapsed_sections':list(self.model.collapsed_sections),
                'header_version':4,'geometry':bytes(self.saveGeometry().toHex()).decode('ascii'),'header':bytes(self.table.horizontalHeader().saveState().toHex()).decode('ascii')})
        except Exception:logging.exception('Failed to save window settings')
        event.accept()
