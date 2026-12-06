"""Catalog previews, source details and a small offline dictionary editor."""
import html
import json
import uuid
from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QDialog,QVBoxLayout,QHBoxLayout,QFormLayout,QLabel,QLineEdit,
    QComboBox,QPushButton,QDialogButtonBox,QTableView,QPlainTextEdit,QSpinBox,QCheckBox,
    QListWidget,QListWidgetItem,QInputDialog,QTextBrowser,QAbstractItemView)

from .dialogs import setup_table,tell,ask,GameDialog
from .models import DictTableModel
from .dictionary import export_dictionary,apply_dictionary
from .metadata import source_items


class PackDialog(QDialog):
    def __init__(self,db,parent=None):
        super().__init__(parent);self.setWindowTitle('Источник каталога');self.resize(530,200)
        layout=QVBoxLayout(self);form=QFormLayout();layout.addLayout(form)
        self.pack=QComboBox();self.pack.setEditable(True)
        packs=[dict(r) for r in db.conn.execute('SELECT * FROM catalog_packs ORDER BY title')]
        for p in packs:self.pack.addItem(p['uid'],p['title'])
        self.pack.setEditText(packs[0]['uid'] if packs else '');self.title=QLineEdit(packs[0]['title'] if packs else '')
        form.addRow('Постоянный ID пака',self.pack);form.addRow('Название',self.title)
        self.pack.currentIndexChanged.connect(lambda i:self.title.setText(self.pack.itemData(i) or ''))
        note=QLabel('Для повторного импорта оставьте прежний ID пака.\nИмя файла и порядок строк могут меняться.');note.setWordWrap(True);layout.addWidget(note)
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Ok|QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText('Отмена')
        buttons.accepted.connect(self.accept);buttons.rejected.connect(self.reject);layout.addWidget(buttons)


class PreviewDialog(QDialog):
    def __init__(self,report,parent=None,dictionary=False,handoff=False):
        super().__init__(parent);self.setWindowTitle('Изменения словаря' if dictionary else 'Изменения каталога');self.resize(1050,700)
        layout=QVBoxLayout(self);summary=QLabel(report.text());summary.setTextFormat(Qt.TextFormat.PlainText);layout.addWidget(summary)
        columns=[('id','ID'),('title','Название'),('action','Действие')]
        columns+= [('before','Было'),('after','Будет'),('reason','Пояснение')] if dictionary or handoff else [('reason','Причина')]
        self.model=DictTableModel(columns,report.details);table=QTableView();setup_table(table,self.model);layout.addWidget(table,1)
        table.setColumnWidth(0,150);table.setColumnWidth(1,300);table.setColumnWidth(2,120)
        detail=QPlainTextEdit();detail.setReadOnly(True);detail.setMaximumHeight(130);layout.addWidget(detail)
        def show_detail():
            selected=table.selectionModel().selectedRows()
            if selected:
                item=report.details[selected[0].row()]
                if handoff:detail.setPlainText('\n'.join(str(label)+': '+str(item[key]) for key,label in [('pack','Каталог'),*columns] if item.get(key) not in (None,'')))
                else:detail.setPlainText(json.dumps(item,ensure_ascii=False,indent=2))
        table.selectionModel().selectionChanged.connect(show_detail)
        note=QLabel('Личные покупки, заметки и желания сохраняются. Спорные строки остаются в очереди проверки.');note.setWordWrap(True);layout.addWidget(note)
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Ok|QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText('Применить изменения')
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText('Отмена')
        buttons.accepted.connect(self.accept);buttons.rejected.connect(self.reject);layout.addWidget(buttons)


def source_browser(db,game,parent):
    browser=QTextBrowser();browser.setOpenLinks(False)
    parts=[]
    for source in game.get('metadata',[]):
        parts.append('<h3>'+html.escape(source['pack_title']+' / '+source['source_key'])+'</h3>')
        if source['last_seen_import_id']!=source['last_import_id']:parts.append('<p>Нет в последнем импорте.</p>')
        if source['status']!='linked':parts.append('<p>Показаны последние принятые сведения; новые данные не применены.</p>')
        parts.append('<table cellpadding="4">')
        for key,value in source_items(source):
            if key.startswith('__') or value is None or value=='':continue
            text=html.escape(str(value)).replace('\n','<br>')
            if isinstance(value,str) and value.startswith(('https://','http://')) and '\n' not in value:
                text='<a href="'+html.escape(value,quote=True)+'">'+text+'</a>'
            parts.append('<tr><td valign="top"><b>'+html.escape(key)+'</b></td><td>'+text+'</td></tr>')
        parts.append('</table>')
    contents=db.conn.execute('SELECT w.uid,w.title FROM work_contents c JOIN works w ON w.id=c.work_id WHERE c.compilation_id=? ORDER BY w.sort_order,w.norm_title',(game['work_id'],)).fetchall()
    if contents:
        parts.append('<h3>Состав сборника</h3>')
        parts.extend('<p><a href="work:'+html.escape(r['uid'],quote=True)+'">'+html.escape(r['title'])+'</a></p>' for r in contents)
    included=db.conn.execute('SELECT w.uid,w.title FROM work_contents c JOIN works w ON w.id=c.compilation_id WHERE c.work_id=?',(game['work_id'],)).fetchall()
    if included:
        parts.append('<h3>Входит в сборники</h3>')
        parts.extend('<p><a href="work:'+html.escape(r['uid'],quote=True)+'">'+html.escape(r['title'])+'</a></p>' for r in included)
    browser.setHtml(''.join(parts) or '<p>Импортированных сведений пока нет.</p>')
    def follow(url):
        if url.scheme()=='work':WorkReleasesDialog(db,url.path(),parent).exec()
        elif url.scheme() in ('http','https'):QDesktopServices.openUrl(url)
    browser.anchorClicked.connect(follow)
    return browser


class WorkReleasesDialog(QDialog):
    def __init__(self,db,uid,parent=None):
        super().__init__(parent);self.setWindowTitle('Релизы игры');self.resize(820,480)
        layout=QVBoxLayout(self)
        work=db.conn.execute('SELECT id,title FROM works WHERE uid=?',(uid,)).fetchone()
        layout.addWidget(QLabel(work['title'] if work else 'Игра не найдена'))
        rows=[dict(r) for r in db.conn.execute('SELECT * FROM games WHERE work_id=? ORDER BY norm_platform,norm_region,norm_title',(work['id'] if work else -1,))]
        model=DictTableModel([('title','Релиз'),('platform','Платформа'),('region','Регион'),('edition','Издание')],rows)
        table=QTableView();setup_table(table,model);layout.addWidget(table);table.setColumnWidth(0,340)
        table.doubleClicked.connect(lambda ix:GameDialog(db,rows[ix.row()]['id'],self).exec())
        if not rows:layout.addWidget(QLabel('Игра есть в справочнике; конкретных релизов пока нет.'))
        close=QPushButton('Закрыть');close.clicked.connect(self.accept);layout.addWidget(close)


class DictionaryEditor(QDialog):
    def __init__(self,db,parent=None,work_uid=None):
        super().__init__(parent);self.db=db;self.pending_series={};self.setWindowTitle('Серии и связи');self.resize(820,760)
        self.document=export_dictionary(db);self.work_map={w['uid']:w for w in self.document['works']}
        self.series_map={s['uid']:s for s in self.document['series']}
        layout=QVBoxLayout(self);form=QFormLayout();layout.addLayout(form)
        self.work=QComboBox();self.work.setEditable(True);self.work.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.work.completer().setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        for w in sorted(self.work_map.values(),key=lambda w:w['title'].casefold()):
            self.work.addItem(w['title']+' · '+w['uid'][:8],w['uid'])
        form.addRow('Игра / сборник',self.work)
        self.title=QLineEdit();form.addRow('Общее название',self.title)
        self.series=QComboBox();self.series.addItem('Без серии',None)
        for s in sorted(self.series_map.values(),key=lambda s:s['title'].casefold()):self.series.addItem(s['title'],s['uid'])
        form.addRow('Серия',self.series)
        row=QHBoxLayout();layout.addLayout(row)
        for text,fn in [('Создать игру',self.new_work),('Создать серию',self.new_series),('Переименовать серию',self.rename_series)]:
            b=QPushButton(text);b.clicked.connect(fn);row.addWidget(b)
        self.order=QSpinBox();self.order.setRange(-1000000,1000000);form.addRow('Порядок части в серии',self.order)
        self.compilation=QCheckBox('Это сборник');form.addRow(self.compilation)
        self.sources=QPlainTextEdit();self.sources.setMaximumHeight(85);form.addRow('Источники связей (по строкам)',self.sources)
        layout.addWidget(QLabel('Состав сборника:'))
        self.contents=QListWidget();layout.addWidget(self.contents,1)
        row=QHBoxLayout();layout.addLayout(row);self.member=QComboBox();self.member.setEditable(True);self.member.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.member.completer().setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        for i in range(self.work.count()):self.member.addItem(self.work.itemText(i),self.work.itemData(i))
        row.addWidget(self.member,1)
        add=QPushButton('Добавить');add.clicked.connect(self.add_member);row.addWidget(add)
        remove=QPushButton('Убрать');remove.clicked.connect(lambda:self.contents.takeItem(self.contents.currentRow()));row.addWidget(remove)
        layout.addWidget(QLabel('Привязка релизов:'))
        self.release_model=DictTableModel([('title','Релиз'),('platform','Платформа'),('region','Регион')])
        self.releases=QTableView();setup_table(self.releases,self.release_model);layout.addWidget(self.releases,1)
        self.releases.setColumnWidth(0,430);self.releases.setColumnWidth(1,190)
        self.releases.doubleClicked.connect(self.edit_release)
        note=QLabel('Двойной клик по релизу открывает редактор его привязки.\nСохранённые здесь связи защищены от последующих импортов словаря.');note.setWordWrap(True);layout.addWidget(note)
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Save|QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText('Отмена')
        buttons.button(QDialogButtonBox.StandardButton.Save).setText('Сохранить связи');buttons.accepted.connect(self.save);buttons.rejected.connect(self.reject);layout.addWidget(buttons)
        self.work.currentIndexChanged.connect(self.load_work)
        if work_uid:self.work.setCurrentIndex(max(0,self.work.findData(work_uid)))
        self.load_work()

    def load_work(self,*_):
        uid=self.work.currentData();w=self.work_map.get(uid,{})
        self.title.setText(w.get('title',''));self.series.setCurrentIndex(max(0,self.series.findData(w.get('series_uid'))))
        self.order.setValue(w.get('sort_order',0));self.compilation.setChecked(w.get('is_compilation',False))
        self.sources.setPlainText('\n'.join(w.get('sources',[])));self.contents.clear()
        for child in w.get('contains',[]):self.append_member(child)
        self.release_model.set_rows([dict(r) for r in self.db.conn.execute('SELECT g.* FROM games g JOIN works w ON w.id=g.work_id WHERE w.uid=? ORDER BY g.norm_title',(uid,))])

    def append_member(self,uid):
        if uid in self.work_map:
            item=QListWidgetItem(self.work_map[uid]['title']);item.setData(Qt.ItemDataRole.UserRole,uid);self.contents.addItem(item)

    def add_member(self):
        if self.member.currentText()!=self.member.itemText(self.member.currentIndex()):return
        uid=self.member.currentData()
        if uid and uid!=self.work.currentData() and uid not in [self.contents.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.contents.count())]:
            self.append_member(uid);self.compilation.setChecked(True)

    def new_work(self):
        title,ok=QInputDialog.getText(self,'Новая игра','Общее название')
        if ok and title.strip():
            uid=uuid.uuid4().hex;self.work_map[uid]={'uid':uid,'title':title.strip()}
            self.work.addItem(title.strip()+' · '+uid[:8],uid);self.work.setCurrentIndex(self.work.count()-1)
            self.member.addItem(title.strip()+' · '+uid[:8],uid)

    def new_series(self):
        title,ok=QInputDialog.getText(self,'Новая серия','Название серии')
        if ok and title.strip():
            uid=uuid.uuid4().hex;self.pending_series[uid]=dict(uid=uid,title=title.strip(),status='confirmed')
            self.series.addItem(title.strip(),uid);self.series.setCurrentIndex(self.series.count()-1)

    def rename_series(self):
        uid=self.series.currentData()
        if not uid:return
        title,ok=QInputDialog.getText(self,'Переименовать серию','Название серии',text=self.series.currentText())
        if ok and title.strip():
            self.pending_series[uid]=dict(uid=uid,title=title.strip(),status='confirmed');self.series.setItemText(self.series.currentIndex(),title.strip())

    def edit_release(self,index):
        gid=self.release_model.rows[index.row()]['id'];GameDialog(self.db,gid,self).exec()
        self.document=export_dictionary(self.db);self.work_map={w['uid']:w for w in self.document['works']};self.load_work()

    def save(self):
        if self.work.currentText()!=self.work.itemText(self.work.currentIndex()):
            tell(self,'Выберите игру','Выберите игру из списка или нажмите «Создать игру».');return
        uid=self.work.currentData()
        if not uid:return
        work=dict(uid=uid,title=self.title.text().strip(),series_uid=self.series.currentData(),sort_order=self.order.value(),
                  is_compilation=self.compilation.isChecked(),contains=[self.contents.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.contents.count())],
                  sources=[s.strip() for s in self.sources.toPlainText().splitlines() if s.strip()],status='confirmed')
        try:
            apply_dictionary(self.db,dict(format_version=1,series=list(self.pending_series.values()),works=[work]),manual=True)
            self.accept()
        except Exception as exc:tell(self,'Связи не сохранены',exc,error=True)
