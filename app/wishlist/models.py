"""Virtual Qt table models: no QTableWidgetItem per catalog cell."""
from __future__ import annotations
import html
from PySide6.QtCore import QAbstractTableModel, Qt, QModelIndex, Signal
from .domain import money, PRIORITIES, AVAILABILITY, VERSION_KINDS
from .grouping import tree_groups, series_sections
from PySide6.QtGui import QColor, QFont
from .theme import COLORS

COLUMNS = [('owned','✓'),('title','Игра / версия'),('platform','Платформа'),('region','Регион'),('edition','Издание'),
           ('priority','Приоритет'),('availability_status','Статус поиска'),('conditions','Состояние'),('qty','Кол-во'),
           ('cost_total','Куплено, $'),('market_total','Цена PC, Σ $'),('max_comfort_price_cents','Комфорт, $'),('notes','Комментарий'),('jp_price','Цена в Японии, ¥'),('extra_info','Доп. сведения')]

class GameTableModel(QAbstractTableModel):
    sortRequested = Signal(str,bool)
    def __init__(self,parent=None):
        super().__init__(parent)
        self.rows=[];self.cost_mode='total';self.expanded=set();self.grouped=True;self.source_rows=[];self.groups=[]
        self.sort_key='title';self.sort_desc=False;self.sections=[];self.collapsed_sections=set()
    def set_rows(self,rows,groups=None):
        self.source_rows=rows
        self.groups=(groups if groups is not None else tree_groups(rows,self.sort_key,self.sort_desc)) if self.grouped else []
        self.sections=series_sections(self.groups,self.sort_key,self.sort_desc)
        self.rebuild()
    def rebuild(self):
        rows=[]
        if self.grouped:
            def append_work(group,depth):
                rows.append({**group,'depth':depth})
                if group.get('is_group') and group['work_id'] in self.expanded:
                    rows.extend({**r,'is_child':True,'depth':depth+1} for r in group['members'])
            for section in self.sections:
                if not section.get('is_series'):
                    append_work(section,0);continue
                rows.append(section)
                if section['node_key'] in self.collapsed_sections:continue
                for group in section['children']:append_work(group,1)
        else:rows=self.source_rows
        self.beginResetModel();self.rows=rows;self.endResetModel()
    def toggle(self,row):
        entry=self.rows[row]
        if not entry.get('is_group'):return False
        if entry.get('is_series'):
            key=entry['node_key']
            if key in self.collapsed_sections:self.collapsed_sections.remove(key)
            else:self.collapsed_sections.add(key)
            self.rebuild();return True
        wid=entry['work_id']
        if wid in self.expanded:self.expanded.remove(wid)
        else:self.expanded.add(wid)
        self.rebuild();return True
    def expand_all(self):
        self.collapsed_sections.clear();self.expanded.update(g['work_id'] for g in self.groups);self.rebuild()
    def collapse_all(self):
        self.expanded.clear();self.collapsed_sections={s['node_key'] for s in self.sections if s.get('is_series')};self.rebuild()
    def reveal(self,gid):
        self.reveal_ids({gid})
    def reveal_ids(self,ids):
        changed=False
        for section in self.sections:
            for group in section.get('children',[section]):
                if any(r['id'] in ids for r in group['members']):
                    self.collapsed_sections.discard(section['node_key']);self.expanded.add(group['work_id']);changed=True
        if changed:self.rebuild()
    def rowCount(self,parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)
    def columnCount(self,parent=QModelIndex()):
        return 0 if parent.isValid() else len(COLUMNS)
    def headerData(self,section,orientation,role=Qt.ItemDataRole.DisplayRole):
        if role==Qt.ItemDataRole.DisplayRole:
            if orientation==Qt.Orientation.Horizontal:
                if section==9 and self.cost_mode=='min': return 'Мин. цена / шт.'
                return COLUMNS[section][1]
            return section+1
    def data(self,index,role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or index.row()>=len(self.rows):return None
        row=self.rows[index.row()];key=COLUMNS[index.column()][0]
        if role==Qt.ItemDataRole.FontRole and row.get('is_group') and key=='title':
            font=QFont();font.setWeight(QFont.Weight.DemiBold);return font
        if role==Qt.ItemDataRole.BackgroundRole and row.get('is_series'):
            return QColor(COLORS['panel'])
        if role==Qt.ItemDataRole.ForegroundRole:
            if key=='owned':return QColor(COLORS['owned'])
            if key in ('extra_info','region','notes','availability_status'):
                return QColor(COLORS['muted'])
        if role==Qt.ItemDataRole.UserRole:return row['id']
        if role==Qt.ItemDataRole.TextAlignmentRole and key in ('qty','cost_total','market_total','max_comfort_price_cents'):
            return Qt.AlignmentFlag.AlignRight|Qt.AlignmentFlag.AlignVCenter
        if role==Qt.ItemDataRole.TextAlignmentRole and key=='owned':
            return Qt.AlignmentFlag.AlignCenter
        if role==Qt.ItemDataRole.ToolTipRole:
            if key in ('jp_price','extra_info'):
                value=row.get('jp_tooltip' if key=='jp_price' else 'extra_info','')
                return '<qt>'+html.escape(value).replace('\n','<br>')+'</qt>'
            if key=='owned' and row.get('is_group'):
                return f"В коллекции {sum(r['qty']>0 for r in row['members'])} из {len(row['members'])} версий по текущему фильтру."
            if key=='title':
                return html.escape(f"Общее название: {row['canonical_title']}\n"+
                    (f"Версий по текущему фильтру: {len(row['members'])}. Двойной клик — раскрыть. Покупки и количество — сумма показанных версий; японские оценки не суммируются."
                     if row.get('is_group') else f"Название релиза: {row.get('release_title',row['title'])}"))
            if key in ('cost_total','market_total'):
                unknown=row['cost_unknown' if key=='cost_total' else 'market_unknown']
                text='Σ — сумма по активным экземплярам с учётом режима цены. Неизвестные цены не считаются нулём.'
                if unknown:text+=f'\nБез цены: {unknown} записей. Знак ≈ означает неполную сумму.'
                if key=='market_total':text+='\nДата последнего импорта: '+str(row['price_imported_at'] or 'нет')
                if self.cost_mode=='min' and key=='cost_total':text+='\nМинимум только среди цен, указанных за экземпляр; суммы за строку не делятся с округлением.'
                return text
            if key=='notes':return html.escape('\n\n'.join(s for s in (row['notes'],row['wishlist_notes']) if s))
            return html.escape(str(self.data(index,Qt.ItemDataRole.DisplayRole) or ''))
        if role!=Qt.ItemDataRole.DisplayRole:return None
        if key=='title':
            indent='    '*row.get('depth',0)
            if row.get('is_group'):
                opened=row['node_key'] not in self.collapsed_sections if row.get('is_series') else row['work_id'] in self.expanded
                return indent+('▼ ' if opened else '▶ ')+row['title']+f"  ({len(row['members'])})"
            if row.get('is_child'):return indent+'↳ '+row['title']
            release=row.get('release_title',row['title'])
            return row['title']+(' · '+release if release!=row['title'] else '')
        if row.get('is_group') and key in ('platform','region','edition','priority','availability_status','max_comfort_price_cents') and row[key] is None:
            return 'Разные'
        if key=='edition':
            kind=row.get('version_kind')
            if row.get('is_group') and kind is None:return 'Разные'
            return ' · '.join(v for v in (VERSION_KINDS.get(kind,'') if kind else '',row['edition']) if v) or '—'
        if key=='owned':
            if row.get('is_group') and row['qty'] and not all(r['qty'] for r in row['members']):return '◐'
            return '✓' if row['qty'] else ''
        if key=='priority':return PRIORITIES.get(row[key],row[key]) if row['wanted'] else '—'
        if key=='availability_status':return AVAILABILITY.get(row[key],row[key]) if row['wanted'] else 'Вне вишлиста'
        if key=='cost_total':
            value=row['cost_min'] if self.cost_mode=='min' else row['cost_total']
            return ('≈ ' if value is not None and row['cost_unknown'] and self.cost_mode=='total' else '')+money(value)
        if key=='market_total':return ('≈ ' if row[key] is not None and row['market_unknown'] else '')+money(row[key])
        if key=='max_comfort_price_cents':return money(row[key])
        if key=='extra_info':return row.get('extra_summary',row.get(key,'')).replace('\n',' · ')[:250]
        if key=='jp_price':return row.get(key,'—')
        if key=='notes':return ' · '.join(s.replace('\n',' ') for s in (row['notes'],row['wishlist_notes']) if s)
        if key=='region':return row[key] or '?'
        if key=='conditions':return row[key].replace(',', ' / ') or '—'
        return row.get(key,'')
    def sort(self,column,order=Qt.SortOrder.AscendingOrder):
        key=COLUMNS[column][0]
        if key=='cost_total' and self.cost_mode=='min':key='cost_min'
        self.sortRequested.emit(key,order==Qt.SortOrder.DescendingOrder)

class DictTableModel(QAbstractTableModel):
    def __init__(self,columns,rows=None,parent=None):
        super().__init__(parent);self.columns=columns;self.rows=rows or []
    def set_rows(self,rows):
        self.beginResetModel();self.rows=rows;self.endResetModel()
    def rowCount(self,parent=QModelIndex()):return 0 if parent.isValid() else len(self.rows)
    def columnCount(self,parent=QModelIndex()):return 0 if parent.isValid() else len(self.columns)
    def headerData(self,section,orientation,role=Qt.ItemDataRole.DisplayRole):
        if role==Qt.ItemDataRole.DisplayRole:
            return self.columns[section][1] if orientation==Qt.Orientation.Horizontal else section+1
    def data(self,index,role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():return None
        value=self.rows[index.row()].get(self.columns[index.column()][0],'')
        if role==Qt.ItemDataRole.DisplayRole:return '' if value is None else str(value)
        if role==Qt.ItemDataRole.ToolTipRole:return html.escape(str(value or ''))
