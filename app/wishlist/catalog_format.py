"""Versioned, portable catalog workbook contract shared by every catalog pack.

The desktop application's XLSX reader/writer deliberately uses its pinned openpyxl
runtime. It does not need a document service, Excel installation or online account.
"""
from __future__ import annotations

import io
import re
from datetime import date

from .domain import ValidationError

FORMAT_VERSION = 1
SHEET = 'Каталог'
INFO = 'Сведения'
# Human-facing headers map onto the established snapshot keys. Old imports remain readable.
FIELDS = {
    'ID': 'ID', 'Название': 'Игра / издание', 'Платформа': 'Платформа',
    'Регион': 'Регион / где искать', 'Издание': 'Издание', 'Тип версии': 'Тип версии',
    'Игра': 'Группа портов / повторов', 'Японское название': 'Японское название',
    'Категория': 'Категория', 'Цена JP от, ¥': 'Япония: от, JPY',
    'Цена JP до, ¥': 'Япония: до, JPY', 'Комплект JP': 'Класс комплекта JP',
    'Тип цены JP': 'Тип цены JP', 'Источник JP': 'Источник цены JP',
    'Проверено JP': 'Проверено JP', 'Цена CIB, $': 'Международная CIB, USD',
    'Регион цены USD': 'Регион версии USD', 'Источник USD': 'Источник USD',
    'Проверено USD': 'Проверено USD', 'Источник описания': 'Каталожный источник',
    'Примечания': 'Примечания', 'Уровень проверки': 'Уровень проверки',
}


def pack_id(value):
    if not isinstance(value,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,99}',value):
        raise ValidationError('ID каталога: латинские буквы, цифры, _, . и -.')
    if value.endswith('.') or value.split('.')[0].upper() in {'CON','PRN','AUX','NUL',*(f'COM{i}' for i in range(1,10)),*(f'LPT{i}' for i in range(1,10))}:
        raise ValidationError('Недопустимый ID каталога для имени файла.')
    return value


def filename(uid):
    return pack_id(uid)+'_audited.xlsx'


def read_info(workbook):
    if SHEET not in workbook.sheetnames:return {}
    if INFO not in workbook.sheetnames:raise ValidationError('Для стандартного каталога нужен лист «Сведения».')
    info={}
    for row in workbook[INFO].iter_rows(values_only=True):
        if row and row[0] is not None:
            key=str(row[0]).strip()
            if key in info:raise ValidationError('Повтор поля на листе «Сведения»: '+key)
            info[key]=row[1] if len(row)>1 else None
    if info.get('Версия формата')!=FORMAT_VERSION:
        raise ValidationError('Неподдерживаемая версия формата XLSX. Ожидается 1.')
    pack_id(info.get('ID каталога'))
    if not str(info.get('Название каталога') or '').strip():raise ValidationError('Не заполнено название каталога.')
    return info


def file_info(path):
    from openpyxl import load_workbook
    from pathlib import Path
    if Path(path).stat().st_size>128*1024*1024:raise ValidationError('XLSX больше 128 МБ.')
    wb=load_workbook(path,read_only=True,data_only=True,keep_links=False)
    try:return read_info(wb)
    finally:wb.close()


def workbook_bytes(rows,uid,title):
    """Export source fields, never ownership or a synthetic market price."""
    from openpyxl import Workbook
    from openpyxl.styles import Font,PatternFill,Alignment
    from openpyxl.worksheet.table import Table,TableStyleInfo
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.datavalidation import DataValidation
    pack_id(uid)
    wb=Workbook();ws=wb.active;ws.title=SHEET
    extra=sorted({k for r in rows for k in r if not k.startswith('__') and k not in FIELDS.values()})
    # Avoid losing an unknown source column which uses a new friendly header.
    extra_headers=[('Источник: '+k if k in FIELDS else k) for k in extra]
    headers=list(FIELDS)+extra_headers
    ws.append(headers)
    def safe(cell,value):
        cell.value=value
        if isinstance(value,str):cell.data_type='s'
    for i,raw in enumerate(rows,2):
        for j,key in enumerate([*FIELDS.values(),*extra],1):
            value=raw.get(key)
            if isinstance(value,(dict,list)):
                import json
                value=json.dumps(value,ensure_ascii=False)
            safe(ws.cell(i,j),value)
    ws.freeze_panes='C2';ws.sheet_view.showGridLines=False
    for cell in ws[1]:
        cell.font=Font(name='Calibri',size=11,bold=True,color='FFFFFF')
        cell.fill=PatternFill('solid',fgColor='34465B');cell.alignment=Alignment(wrap_text=True,vertical='center')
    ws.row_dimensions[1].height=34
    for j,h in enumerate(headers,1):
        ws.column_dimensions[get_column_letter(j)].width=48 if h in ('Название','Игра','Примечания') or 'Источник' in h else 22
        if h=='ID':ws.column_dimensions[get_column_letter(j)].width=16
    for row in ws.iter_rows(min_row=2):
        for cell in row:cell.font=Font(name='Calibri',size=11);cell.alignment=Alignment(vertical='top')
    if rows:
        table=Table(displayName='Catalog',ref=f'A1:{get_column_letter(len(headers))}{len(rows)+1}')
        table.tableStyleInfo=TableStyleInfo(name='TableStyleMedium2',showRowStripes=True)
        ws.add_table(table)
        for header in ('Цена JP от, ¥','Цена JP до, ¥','Цена CIB, $'):
            col=headers.index(header)+1
            for row in range(2,len(rows)+2):ws.cell(row,col).number_format='#,##0.00' if '$' in header else '#,##0'
        regions=DataValidation(type='list',formula1='"JP,PAL,NTSC-U,ASIA,KR,OTHER"',allow_blank=True)
        ws.add_data_validation(regions);regions.add(f'D2:D{len(rows)+1}')
    meta=wb.create_sheet(INFO)
    for row in [('Поле','Значение'),('Версия формата',FORMAT_VERSION),('ID каталога',uid),('Название каталога',title),
                ('Сохранено',date.today().isoformat()),('Единица строки','Один конкретный релиз: название, платформа, регион, издание.'),
                ('ID строки','Постоянный текстовый ID. Не менять при сортировке, уточнении названия или цены.'),
                ('Цены','JPY — целые иены. USD — доллары с точностью до цента. Пусто — неизвестно, 0 — бесплатно.'),
                ('Личные данные','Каталог не добавляет покупки и желания. Старые личные колонки сохраняются только как сведения источника.'),
                ('Дополнительные колонки','Разрешены уникальные непустые заголовки. Не переименовывать стандартные колонки.'),
                ('Неопределённость','Не угадывать регион, издание и цену. Сохранить пояснение и источник проверки.')]:meta.append(row)
    meta.column_dimensions['A'].width=28;meta.column_dimensions['B'].width=110
    for row in meta:
        for cell in row:cell.font=Font(name='Calibri',size=11);cell.alignment=Alignment(wrap_text=True,vertical='top')
    for row in range(6,meta.max_row+1):meta.row_dimensions[row].height=32
    stream=io.BytesIO();wb.save(stream);wb.close();return stream.getvalue()
