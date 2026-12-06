"""A compact offline handoff entry point instead of a raw-record repair console."""
from datetime import datetime
import json
from PySide6.QtWidgets import QDialog,QVBoxLayout,QHBoxLayout,QPushButton,QFileDialog,QTableView,QLabel
from .dialogs import plain_label,setup_table,tell,ReviewDialog
from .models import DictTableModel
from .catalog_dialogs import PreviewDialog


class HandoffDialog(QDialog):
    def __init__(self,db,parent):
        super().__init__(parent);self.db=db;self.main=parent
        self.setWindowTitle('Проверка каталогов с ИИ');self.resize(1000,660)
        layout=QVBoxLayout(self)
        title=QLabel('Передайте проверку агенту');title.setObjectName('pageTitle');layout.addWidget(title)
        layout.addWidget(plain_label('1. Сохраните задание ZIP.  2. Передайте его ИИ-агенту.  3. Загрузите полученный ZIP.\n'
            'В задании: каталоги XLSX, вопросы, существующие релизы, серии и инструкция.\n'
            'Перед применением вы увидите изменения. Программа сохранит результат в базе и курируемых XLSX.'))
        row=QHBoxLayout();layout.addLayout(row)
        export=QPushButton('Сохранить задание для ИИ…');export.setObjectName('primaryButton');export.clicked.connect(self.export);row.addWidget(export)
        load=QPushButton('Загрузить результат ИИ…');load.clicked.connect(self.load);row.addWidget(load);row.addStretch()
        self.summary=plain_label('');layout.addWidget(self.summary)
        self.model=DictTableModel([('pack','Каталог'),('key','ID строки'),('title','Название'),('reason','Что уточнить')])
        table=QTableView();setup_table(table,self.model);table.setColumnWidth(0,110);table.setColumnWidth(1,110);table.setColumnWidth(2,280);layout.addWidget(table,1)
        row=QHBoxLayout();layout.addLayout(row)
        self.manual=QPushButton('Проверить импорт коллекции вручную');self.manual.clicked.connect(self.manual_review);row.addWidget(self.manual)
        row.addStretch();close=QPushButton('Закрыть');close.clicked.connect(self.accept);row.addWidget(close)
        self.refresh()
    def refresh(self):
        records=[]
        for r in self.db.conn.execute("SELECT * FROM reviews WHERE source='metadata' AND status='open' ORDER BY id"):
            pack,key=json.loads(r['row_key']);payload=json.loads(r['payload_json'])
            records.append(dict(pack=pack,key=key,title=payload['game']['title'],reason=r['reason']))
        self.model.set_rows(records)
        packs=self.db.conn.execute('SELECT count(*) FROM catalog_packs').fetchone()[0]
        self.summary.setText(f'Каталогов: {packs}   ·   Строк для уточнения: {len(records)}. Задание включает весь каталог для согласованной проверки.')
        count=self.db.conn.execute("SELECT count(*) FROM reviews WHERE source<>'metadata' AND status='open'").fetchone()[0]
        self.manual.setText(f'Импорт коллекции / вишлиста: {count}');self.manual.setEnabled(count>0)
    def export(self):
        folder=self.db.path.parent/'handoffs';folder.mkdir(exist_ok=True)
        path,_=QFileDialog.getSaveFileName(self,'Сохранить задание',str(folder/('agent_task_'+datetime.now().strftime('%Y%m%d_%H%M%S')+'.zip')),'ZIP (*.zip)')
        if path:
            result=self.main.run_catalog_job(path,'handoff_export',{})
            if result:tell(self,'Задание готово',f'Передайте этот ZIP агенту и попросите выполнить READ_ME.md.\n\n{result}')
    def load(self):
        path,_=QFileDialog.getOpenFileName(self,'Результат работы агента',str(self.db.path.parent/'handoffs'),'ZIP (*.zip)')
        if not path:return
        result=self.main.run_catalog_job(path,'handoff_preview',{})
        if not result:return
        report,sha=result
        preview=PreviewDialog(report,self,handoff=True);preview.setWindowTitle('Результат проверки ИИ')
        if preview.exec()!=QDialog.DialogCode.Accepted:return
        result=self.main.run_catalog_job(path,'handoff_apply',{'expected_sha':sha})
        if result:tell(self,'Результат сохранён',result.text());self.refresh()
    def manual_review(self):
        ReviewDialog(self.db,self,source_filter='collection').exec();self.refresh()
