from __future__ import annotations
import json
from datetime import date
from pathlib import Path
from PySide6.QtCore import Qt,QTimer
from PySide6.QtWidgets import (QDialog,QVBoxLayout,QHBoxLayout,QFormLayout,QLineEdit,QPlainTextEdit,
    QComboBox,QCheckBox,QPushButton,QDialogButtonBox,QLabel,QSpinBox,QTableView,QAbstractItemView,
    QHeaderView,QMessageBox,QSplitter,QGroupBox,QFileDialog,QTabWidget,QWidget)
from .domain import (PRIORITIES,AVAILABILITY,CONDITIONS,COST_MODES,REGIONS,PLATFORM_ALIASES,
    ValidationError,cents,quantity,money,money_edit,valid_date,json_text,VERSION_KINDS)
from .database import Database
from .importer import ImportOptions,read_csv_bytes,resolve_review,validate_csv_headers
from .models import DictTableModel


def tell(parent,title,text,*,error=False,details=''):
    box=QMessageBox(parent);box.setWindowTitle(title);box.setTextFormat(Qt.TextFormat.PlainText)
    box.setText(str(text));box.setIcon(QMessageBox.Icon.Warning if error else QMessageBox.Icon.Information)
    if details:box.setDetailedText(str(details))
    box.exec()

def ask(parent,title,text):
    box=QMessageBox(parent);box.setWindowTitle(title);box.setTextFormat(Qt.TextFormat.PlainText)
    box.setText(str(text));box.setIcon(QMessageBox.Icon.Question)
    box.setStandardButtons(QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No)
    box.setDefaultButton(QMessageBox.StandardButton.No)
    return box.exec()==QMessageBox.StandardButton.Yes

def combo(mapping,current=None,editable=False):
    c=QComboBox();c.setEditable(editable)
    for key,value in mapping.items():c.addItem(value,key)
    if current is not None:
        ix=c.findData(current)
        if ix>=0:c.setCurrentIndex(ix)
        elif editable:c.setEditText(str(current))
    return c

def plain_label(text):
    label=QLabel(str(text));label.setTextFormat(Qt.TextFormat.PlainText);label.setWordWrap(True);return label

def setup_table(table,model):
    table.setModel(model);table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.setAlternatingRowColors(True);table.setShowGrid(False);table.verticalHeader().setVisible(False)
    table.verticalHeader().setDefaultSectionSize(34)
    table.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft|Qt.AlignmentFlag.AlignVCenter)
    table.horizontalHeader().setStretchLastSection(True)
    table.setWordWrap(False)

class OwnershipDialog(QDialog):
    def __init__(self,db:Database,game_id:int,ownership_id=None,parent=None):
        super().__init__(parent);self.db=db;self.game_id=game_id;self.oid=ownership_id
        self.setWindowTitle('Экземпляр — '+db.game(game_id)['title']);self.resize(630,640)
        self.old=db.ownership(ownership_id) if ownership_id else {}
        layout=QVBoxLayout(self);form=QFormLayout();layout.addLayout(form)
        self.condition=combo({c:c for c in CONDITIONS},self.old.get('condition','CIB'));form.addRow('Состояние',self.condition)
        self.qty=QSpinBox();self.qty.setRange(1,100000);self.qty.setValue(self.old.get('quantity',1));form.addRow('Количество',self.qty)
        self.cost=QLineEdit(money_edit(self.old.get('cost_basis_cents')));self.cost.setPlaceholderText('Неизвестно — оставить пустым; 0 допустим');form.addRow('Себестоимость, USD',self.cost)
        self.cost_mode=combo(COST_MODES,self.old.get('cost_mode','per_unit'));form.addRow('Себестоимость указана',self.cost_mode)
        self.market=QLineEdit(money_edit(self.old.get('market_price_cents')));form.addRow('Последняя цена PC, USD',self.market)
        self.market_mode=combo(COST_MODES,self.old.get('market_mode','per_unit'));form.addRow('Цена PC указана',self.market_mode)
        self.purchased=QLineEdit(self.old.get('date_purchased',date.today().isoformat()));self.purchased.setPlaceholderText('ГГГГ-ММ-ДД или пусто');form.addRow('Куплено',self.purchased)
        self.folder=QLineEdit(self.old.get('folder',''));form.addRow('Папка / место',self.folder)
        self.condition_notes=QLineEdit(self.old.get('condition_notes',''));form.addRow('Примечания о состоянии',self.condition_notes)
        self.notes=QPlainTextEdit(self.old.get('notes',''));self.notes.setMaximumHeight(95);form.addRow('Заметки исходной записи',self.notes)
        self.local_notes=QPlainTextEdit(self.old.get('local_notes',''));self.local_notes.setMaximumHeight(95);form.addRow('Личные заметки',self.local_notes)
        self.active=QCheckBox('Экземпляр находится в коллекции');self.active.setChecked(bool(self.old.get('is_active',1)));form.addRow(self.active)
        if self.old:
            locks=json.loads(self.old.get('overrides_json','[]'))
            layout.addWidget(plain_label('Изменённые вручную поля защищены от импорта. Личные заметки не загружаются с сайта.\nИсточник: '+self.old.get('source','')+'; защищённых полей: '+str(len(locks))))
            rawbutton=QPushButton('Показать исходную строку CSV');rawbutton.clicked.connect(self.show_raw);layout.addWidget(rawbutton)
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Save|QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.save);buttons.rejected.connect(self.reject);layout.addWidget(buttons)
    def show_raw(self):
        dialog=TextDialog('Исходная строка CSV',json.dumps(json.loads(self.old.get('raw_json','{}')),ensure_ascii=False,indent=2),self)
        dialog.exec()
    def save(self):
        try:
            purchased=self.purchased.text().strip()
            # Preserve unusual original site date formats unless edited by the user.
            if not self.old or purchased!=self.old.get('date_purchased',''):valid_date(purchased)
            values={'condition':self.condition.currentData(),'quantity':self.qty.value(),'cost_basis_cents':cents(self.cost.text()),
                    'market_price_cents':cents(self.market.text()),'cost_mode':self.cost_mode.currentData(),'market_mode':self.market_mode.currentData(),
                    'date_purchased':purchased,'folder':self.folder.text(),'condition_notes':self.condition_notes.text(),
                    'notes':self.notes.toPlainText(),'local_notes':self.local_notes.toPlainText(),'is_active':int(self.active.isChecked())}
            if self.oid:self.db.update_ownership(self.oid,values)
            else:
                values['date_entered']=date.today().isoformat();self.oid=self.db.add_ownership(self.game_id,values)
            self.accept()
        except Exception as exc:tell(self,'Не удалось сохранить',exc,error=True)

class GroupDialog(QDialog):
    def __init__(self,db,title='',parent=None,*,rename=False):
        super().__init__(parent);self.setWindowTitle('Общее название' if rename else 'Объединить под общим названием');self.resize(540,180)
        layout=QVBoxLayout(self)
        layout.addWidget(plain_label('Новое название применяется ко всей игре.' if rename else
            'Выбранные релизы будут версиями одной игры. Для отделения версии задайте ей новое общее название.'))
        self.title=QComboBox();self.title.setEditable(True);self.title.addItems([r['title'] for r in db.works()]);self.title.setEditText(title)
        layout.addWidget(self.title)
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Save|QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText('Сохранить')
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText('Отмена')
        buttons.accepted.connect(self.accept);buttons.rejected.connect(self.reject);layout.addWidget(buttons)


class GameDialog(QDialog):
    def __init__(self,db:Database,game_id=None,parent=None,*,canonical_title='',canonical_work_id=None):
        super().__init__(parent);self.db=db;self.gid=game_id;self.saved_id=game_id
        self.old=db.game(game_id) if game_id else {};self.canonical_work_id=canonical_work_id
        self.setWindowTitle('Редактирование релиза' if game_id else 'Добавить игру');self.resize(820,740)
        layout=QVBoxLayout(self);tabs=QTabWidget();layout.addWidget(tabs)
        fields=QWidget();form=QFormLayout(fields);tabs.addTab(fields,'Релиз и вишлист')
        self.canonical=QComboBox();self.canonical.setEditable(True);
        works=db.works();counts={}
        for r in works:counts[r['title']]=counts.get(r['title'],0)+1
        for r in works:self.canonical.addItem(r['title']+(' · '+r['uid'][:8] if counts[r['title']]>1 else ''),r['id'])
        selected_work=self.old.get('work_id',canonical_work_id)
        if selected_work is not None:self.canonical.setCurrentIndex(self.canonical.findData(selected_work))
        self.canonical.setEditText(self.old.get('canonical_title',canonical_title));self.canonical.lineEdit().setPlaceholderText('Пусто — взять название релиза')
        self.canonical.setToolTip('Общая игра для портов, ремастеров и изданий. Изменение переносит только этот релиз. Названия одноимённых игр можно уточнить годом.')
        form.addRow('Общее название игры',self.canonical)
        self.title=QLineEdit(self.old.get('title',canonical_title));form.addRow('Название релиза *',self.title)
        self.version_kind=combo(VERSION_KINDS,self.old.get('version_kind',''));form.addRow('Тип версии',self.version_kind)
        self.platform=QComboBox();self.platform.setEditable(True)
        self.platform.addItems(sorted(set(PLATFORM_ALIASES.values())|set(db.filter_values()[0])))
        self.platform.setEditText(self.old.get('platform',''));form.addRow('Платформа *',self.platform)
        self.region=combo({r:r or 'Не определён' for r in REGIONS},self.old.get('region',''),True);form.addRow('Регион',self.region)
        self.edition=QLineEdit(self.old.get('edition',''));self.edition.setPlaceholderText('Пусто — обычное издание');form.addRow('Издание',self.edition)
        self.pid=QLineEdit(self.old.get('pricecharting_id') or '');form.addRow('PriceCharting ID релиза',self.pid)
        self.external=QLineEdit(self.old.get('external_key') or '');form.addRow('Внешний ключ',self.external)
        self.wanted=QCheckBox('Входит в мастер-вишлист');self.wanted.setChecked(bool(self.old.get('wanted',1)));form.addRow(self.wanted)
        self.priority=combo(PRIORITIES,self.old.get('priority','normal'));form.addRow('Приоритет',self.priority)
        self.availability=combo(AVAILABILITY,self.old.get('availability_status','no_rush'));form.addRow('Статус поиска',self.availability)
        self.comfort=QLineEdit(money_edit(self.old.get('max_comfort_price_cents')));form.addRow('Комфортная цена, USD',self.comfort)
        self.notes=QPlainTextEdit(self.old.get('notes',''));self.notes.setMaximumHeight(105);form.addRow('Заметки о релизе',self.notes)
        self.wishnotes=QPlainTextEdit(self.old.get('wishlist_notes',''));self.wishnotes.setMaximumHeight(105);form.addRow('Заметки вишлиста',self.wishnotes)
        if game_id:
            from .catalog_dialogs import source_browser
            tabs.addTab(source_browser(db,self.old,self),'Доп. сведения')
            panel=QWidget();v=QVBoxLayout(panel);tabs.addTab(panel,'Экземпляры')
            v.addWidget(plain_label('Экземпляры сохраняются сразу, независимо от кнопки сохранения полей релиза. Архивные экземпляры не входят в Owned.'))
            self.own_model=DictTableModel([('id','ID'),('condition','Состояние'),('quantity','Кол-во'),('cost','Себестоимость'),('date_purchased','Куплено'),('folder','Папка'),('active','В коллекции')])
            self.own_table=QTableView();setup_table(self.own_table,self.own_model);v.addWidget(self.own_table)
            self.own_table.doubleClicked.connect(lambda _:self.edit_copy())
            row=QHBoxLayout();v.addLayout(row)
            for text,fn in [('Добавить экземпляр',self.add_copy),('Редактировать',self.edit_copy),('Архивировать / вернуть',self.toggle_copy)]:
                button=QPushButton(text);button.clicked.connect(fn);row.addWidget(button)
            alias_panel=QPlainTextEdit();alias_panel.setReadOnly(True)
            aliases=[dict(r) for r in db.conn.execute('SELECT * FROM game_aliases WHERE game_id=?',(game_id,))]
            alias_panel.setPlainText('\n'.join(f"{a['alias_title']} | {a['alias_platform']} | {a['alias_region']} | {a['alias_edition']}" for a in aliases) or 'Пока нет подтверждённых соответствий.')
            tabs.addTab(alias_panel,'Подтверждённые названия')
            self.refresh_copies()
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Save|QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText('Сохранить')
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText('Отмена')
        buttons.accepted.connect(self.save);buttons.rejected.connect(self.reject);layout.addWidget(buttons)
    def refresh_copies(self):
        rows=self.db.ownerships(self.gid)
        for r in rows:r['cost']=money(r['cost_basis_cents'])+(' / шт.' if r['cost_mode']=='per_unit' else ' / строка');r['active']='Да' if r['is_active'] else 'Архив'
        self.own_model.set_rows(rows)
    def selected_copy(self):
        rows=self.own_table.selectionModel().selectedRows()
        return self.own_model.rows[rows[0].row()] if rows else None
    def add_copy(self):
        OwnershipDialog(self.db,self.gid,parent=self).exec();self.refresh_copies()
    def edit_copy(self):
        row=self.selected_copy()
        if row:OwnershipDialog(self.db,self.gid,row['id'],self).exec();self.refresh_copies()
    def toggle_copy(self):
        row=self.selected_copy()
        if row and ask(self,'Изменить статус экземпляра','Вернуть в коллекцию?' if not row['is_active'] else 'Архивировать этот экземпляр? История и исходная строка сохранятся.'):
            self.db.set_active(row['id'],not row['is_active']);self.refresh_copies()
    def save(self):
        try:
            region=self.region.currentData() if self.region.currentIndex()>=0 and self.region.currentText()==self.region.itemText(self.region.currentIndex()) else self.region.currentText()
            data={'title':self.title.text(),'platform':self.platform.currentText(),'region':region or '', 'edition':self.edition.text(),
                  'canonical_title':self.canonical.currentText(),'version_kind':self.version_kind.currentData(),
                  'pricecharting_id':self.pid.text(),'external_key':self.external.text(),'notes':self.notes.toPlainText()}
            index=self.canonical.currentIndex()
            if index>=0 and self.canonical.currentText()==self.canonical.itemText(index):data['work_id']=self.canonical.itemData(index)
            wish={'wanted':self.wanted.isChecked(),'priority':self.priority.currentData(),'availability_status':self.availability.currentData(),
                  'max_comfort_price_cents':cents(self.comfort.text()),'notes':self.wishnotes.toPlainText()}
            self.saved_id=self.db.save_game(data,wish,self.gid);self.accept()
        except Exception as exc:tell(self,'Не удалось сохранить',exc,error=True)

class TextDialog(QDialog):
    def __init__(self,title,text,parent=None):
        super().__init__(parent);self.setWindowTitle(title);self.resize(820,580)
        layout=QVBoxLayout(self);edit=QPlainTextEdit(str(text));edit.setReadOnly(True);layout.addWidget(edit)
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Close);buttons.rejected.connect(self.reject);layout.addWidget(buttons)

class ImportDialog(QDialog):
    def __init__(self,db:Database,path:Path,source:str,parent=None):
        super().__init__(parent);self.db=db;self.path=path;self.source=source
        self.setWindowTitle('Импорт PriceCharting' if source=='pricecharting' else 'Импорт мастер-вишлиста');self.resize(820,720)
        layout=QVBoxLayout(self);layout.addWidget(plain_label(str(path)))
        form=QFormLayout();layout.addLayout(form)
        saved=db.settings('pc_import_options',{}) if source=='pricecharting' else {}
        self.encoding=combo({'auto':'Авто: UTF-8 / UTF-16 с BOM','utf-8-sig':'UTF-8','utf-16':'UTF-16','cp1251':'Windows-1251','cp1252':'Windows-1252','cp932':'Японская CP932'},saved.get('encoding','auto'))
        form.addRow('Кодировка',self.encoding)
        self.idmode=combo({'conservative':'Не уверен — безопасный отпечаток строки','collection':'id — уникальный ID физического экземпляра','product':'id — ID релиза / продукта PriceCharting'},saved.get('id_mode','conservative'))
        self.default_region=combo({r:r or 'Не определять автоматически' for r in REGIONS},saved.get('default_region',''))
        self.costmode=combo(COST_MODES,saved.get('cost_mode','per_unit'));self.marketmode=combo(COST_MODES,saved.get('market_mode','per_unit'))
        if source=='pricecharting':
            form.addRow('Значение колонки id',self.idmode);form.addRow('Регион без префикса JP/PAL',self.default_region)
            form.addRow('Себестоимость в CSV',self.costmode);form.addRow('Рыночная цена в CSV',self.marketmode)
            layout.addWidget(plain_label('Загрузите CSV вашей коллекции PriceCharting. Общий прайс-лист не поддерживается.\n'
            'Все суммы отображаются как USD; конвертации валют нет. Проверьте, относится ли цена к одному экземпляру или ко всей строке с quantity.\n'
            'В режиме «Не уверен» изменение описания строки требует ручной сверки; изменение только цены PC обновляется автоматически. ID не объявляется ID релиза без вашего выбора.'))
            if db.settings('pc_identity_options') is not None:
                self.idmode.setEnabled(False);self.default_region.setEnabled(False)
                layout.addWidget(plain_label('Режим идентификации и регион закреплены первым импортом этой базы. Для другого аккаунта/правил нужна отдельная база.'))
        else:
            layout.addWidget(plain_label('Обязательные колонки: title, platform. Остальные — по шаблону examples/master_wishlist_template.csv.\n'
                'Существующие приоритеты, статусы и комфортные цены сохраняются. Заметки дополняются, а не стираются.'))
        self.fuzzy=QCheckBox('Предлагать похожие названия для ручной проверки');self.fuzzy.setChecked(True);layout.addWidget(self.fuzzy)
        self.preview=QPlainTextEdit();self.preview.setReadOnly(True);layout.addWidget(self.preview,1)
        self.warning=plain_label('');layout.addWidget(self.warning)
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Ok|QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText('Импортировать')
        self.import_button=buttons.button(QDialogButtonBox.StandardButton.Ok)
        buttons.accepted.connect(self.confirm);buttons.rejected.connect(self.reject);layout.addWidget(buttons)
        self.encoding.currentIndexChanged.connect(self.load_preview);self.load_preview()
    def load_preview(self):
        self.preview_ok=False;self.row_count=0
        self.import_button.setEnabled(False)
        try:
            if self.path.stat().st_size>128*1024*1024:raise ValidationError('CSV больше 128 МБ. Разделите файл на части.')
            rows,headers=read_csv_bytes(self.path.read_bytes(),self.encoding.currentData());self.row_count=len(rows)
            validate_csv_headers(headers,self.source)
            text=f'Строк: {len(rows):,}\nКолонки: '+', '.join(headers)+'\n\n'
            if self.source=='pricecharting':
                ids=[r.get('id','').strip() for r in rows];nonempty=[v for v in ids if v]
                text+=f'Пустых id: {len(ids)-len(nonempty)}; повторений непустых id: {len(nonempty)-len(set(nonempty))}.\n\n'
            text+='Первые 3 строки (содержимое CSV):\n'+json.dumps(rows[:3],ensure_ascii=False,indent=2)
            self.preview.setPlainText(text);self.warning.setText('Импорт атомарный: при ошибке или отмене откатывается целиком. Перед началом создаётся backup.');self.preview_ok=True
            self.import_button.setEnabled(True)
        except Exception as exc:self.preview.setPlainText(str(exc));self.warning.setText('Исправьте файл или выберите подходящую кодировку.')
    def confirm(self):
        if not self.preview_ok:return
        if not self.row_count and not ask(self,'Пустой снимок','В файле только заголовок. Все ранее импортированные экземпляры будут показаны как отсутствующие в новой выгрузке, но останутся в коллекции. Продолжить?'):return
        self.accept()
    def options(self):
        return ImportOptions(id_mode=self.idmode.currentData(),default_region=self.default_region.currentData(),
                             cost_mode=self.costmode.currentData(),market_mode=self.marketmode.currentData(),encoding=self.encoding.currentData(),fuzzy=self.fuzzy.isChecked())

class ReviewDialog(QDialog):
    def __init__(self,db:Database,parent=None,source_filter=None):
        super().__init__(parent);self.db=db;self.current=None;self.source_filter=source_filter
        self.setWindowTitle('Нужна ручная проверка');self.resize(1130,850)
        layout=QVBoxLayout(self)
        layout.addWidget(plain_label('Подтвердите релиз и экземпляр для импорта коллекции. Закрытие окна оставит проверку на потом.'))
        self.queue_model=DictTableModel([('id','№'),('source_name','Источник'),('title','Название источника'),('reason','Причина')])
        self.queue=QTableView();setup_table(self.queue,self.queue_model);layout.addWidget(self.queue,2)
        self.queue.setColumnWidth(0,45);self.queue.setColumnWidth(1,110);self.queue.setColumnWidth(2,330)
        self.details=QPlainTextEdit();self.details.setReadOnly(True);self.details.setMaximumHeight(170);layout.addWidget(self.details)
        layout.addWidget(plain_label('Выберите существующий релиз. Похожие названия — подсказки, не подтверждённые совпадения.'))
        self.search=QLineEdit();self.search.setPlaceholderText('Поиск по всему каталогу, в том числе другое написание названия');layout.addWidget(self.search)
        self.candidate_model=DictTableModel([('id','ID'),('title','Существующий релиз'),('platform','Платформа'),('region','Регион'),('edition','Издание'),('qty','Кол-во')])
        self.candidates=QTableView();setup_table(self.candidates,self.candidate_model);layout.addWidget(self.candidates,2)
        self.candidates.setColumnWidth(0,55);self.candidates.setColumnWidth(1,380)
        row=QHBoxLayout();row.addWidget(QLabel('Физический экземпляр:'));self.copy=QComboBox();row.addWidget(self.copy,1);layout.addLayout(row)
        buttons=QHBoxLayout();layout.addLayout(buttons)
        for text,action in [('Связать с выбранным','link'),('Создать отдельный релиз','separate'),('Игнорировать эту строку','ignore')]:
            b=QPushButton(text);b.clicked.connect(lambda checked=False,a=action:self.resolve(a));buttons.addWidget(b)
        close=QPushButton('Закрыть');close.clicked.connect(self.accept);buttons.addWidget(close)
        self.timer=QTimer(self);self.timer.setSingleShot(True);self.timer.setInterval(180);self.timer.timeout.connect(self.show_candidates)
        self.search.textChanged.connect(lambda _:self.timer.start())
        self.queue.selectionModel().selectionChanged.connect(self.select_review)
        self.candidates.selectionModel().selectionChanged.connect(self.select_candidate)
        self.refresh_queue()
    def refresh_queue(self):
        rows=self.db.reviews()
        if self.source_filter=='collection':rows=[r for r in rows if r['source']!='metadata']
        for r in rows:
            r['title']=json.loads(r['payload_json'])['game']['title'];r['source_name']={'pricecharting':'PriceCharting','metadata':'Каталог XLSX','wishlist':'Вишлист'}.get(r['source'],r['source'])
        self.queue_model.set_rows(rows);self.current=None
        if rows:self.queue.selectRow(0)
        else:self.details.setPlainText('Все проверки завершены.');self.candidate_model.set_rows([]);self.copy.clear()
    def select_review(self,*_):
        indexes=self.queue.selectionModel().selectedRows()
        if not indexes:return
        self.current=self.queue_model.rows[indexes[0].row()]
        self.copy.setEnabled(self.current['source']=='pricecharting')
        p=json.loads(self.current['payload_json']);g=p['game']
        self.details.setPlainText(f"{g['title']} | {g['platform']} | {g['region'] or '?'} | {g['edition'] or 'обычное'}\n{self.current['reason']}\n\n"+json.dumps(json.loads(self.current['raw_json']),ensure_ascii=False,indent=2))
        self.search.blockSignals(True);self.search.clear();self.search.blockSignals(False);self.show_candidates()
    def show_candidates(self):
        if not self.current:return
        if self.search.text().strip():rows=self.db.query_games(search=self.search.text())[:200]
        else:
            rows=[]
            for gid in json.loads(self.current['candidates_json']):
                try:rows.append(self.db.game(gid))
                except ValidationError:pass
        self.candidate_model.set_rows(rows);self.copy.clear()
        if rows:self.candidates.selectRow(0)
    def selected_gid(self):
        idx=self.candidates.selectionModel().selectedRows()
        return self.candidate_model.rows[idx[0].row()]['id'] if idx else None
    def select_candidate(self,*_):
        self.copy.clear();self.copy.addItem('Новый экземпляр этого релиза',None)
        gid=self.selected_gid()
        if not gid or not self.current:return
        self.copy.setEnabled(self.current['source']=='pricecharting')
        p=json.loads(self.current['payload_json']);existing=p.get('existing_ownership_id')
        copies=self.db.ownerships(gid)
        if existing and all(r['id']!=existing for r in copies):copies.insert(0,self.db.ownership(existing))
        for r in copies:
            label=f"Уже учтённый #{r['id']} | {r['condition']} ×{r['quantity']} | {money(r['cost_basis_cents'])} | {r['date_purchased']} | {r['folder']}"
            if not r['is_active']:label+=' [АРХИВ]'
            self.copy.addItem(label,r['id'])
        if existing:
            ix=self.copy.findData(existing)
            if ix>=0:self.copy.setCurrentIndex(ix)
    def resolve(self,action):
        if not self.current:return
        gid=self.selected_gid()
        if action=='link' and not gid:
            tell(self,'Выберите релиз','Найдите и выделите существующий релиз.',error=True);return
        if action=='link':
            g=self.db.game(gid)
            msg=f"Связать с «{g['title']}» | {g['platform']} | {g['region'] or '?'} | {g['edition'] or 'обычное'}?\n"
            if self.current['source']=='pricecharting':msg+=('Будет использован уже учтённый экземпляр.' if self.copy.currentData() else 'Будет добавлен НОВЫЙ физический экземпляр.')
        elif action=='separate':msg='Создать отдельный релиз, не связывая его с предложенными совпадениями?'
        else:msg='Игнорировать эту исходную строку при повторном импорте? Она не будет добавлена в коллекцию.'
        if not ask(self,'Подтвердить решение',msg):return
        try:
            resolve_review(self.db,self.current['id'],action,gid,self.copy.currentData() if action=='link' else None)
            self.refresh_queue()
        except Exception as exc:tell(self,'Решение не применено',exc,error=True)

class MissingDialog(QDialog):
    def __init__(self,db:Database,parent=None):
        super().__init__(parent);self.db=db;self.setWindowTitle('Нет в последней выгрузке');self.resize(940,550)
        layout=QVBoxLayout(self);layout.addWidget(plain_label('Эти экземпляры по-прежнему числятся в коллекции. Отсутствие в CSV само по себе ничего не удаляет. Выделение нескольких строк: Ctrl / Shift.'))
        self.model=DictTableModel([('title','Релиз'),('platform','Платформа'),('region','Регион'),('condition','Состояние'),('quantity','Кол-во'),('source','Источник')],db.missing())
        self.table=QTableView();setup_table(self.table,self.model);self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setColumnWidth(0,320);layout.addWidget(self.table)
        row=QHBoxLayout();layout.addLayout(row)
        for text,fn in [('Оставить / не напоминать',lambda:self.apply(False)),('Архивировать выбранные',lambda:self.apply(True)),('Решить позже',self.accept)]:
            b=QPushButton(text);b.clicked.connect(fn);row.addWidget(b)
    def apply(self,deactivate):
        keys=[self.model.rows[x.row()]['row_key'] for x in self.table.selectionModel().selectedRows()]
        if not keys:return
        text=f'Выбрано: {len(keys)}. '+('Убрать из активной коллекции? История сохранится.' if deactivate else 'Оставить экземпляры активными и скрыть уведомление? Новая выгрузка, где строка появится снова, сбросит эту отметку.')
        if ask(self,'Подтверждение',text):
            self.db.backup(automatic=True,label='missing');self.db.dismiss_missing(keys,deactivate=deactivate);self.model.set_rows(self.db.missing())
