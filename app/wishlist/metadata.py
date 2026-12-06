"""Read-only XLSX catalog ingestion. Source snapshots never write personal choices."""
from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
from dataclasses import dataclass, field, asdict
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlsplit

from .domain import ValidationError, ImportCancelled, game_fields, game_key, norm, now, json_text
from .importer import Matcher, Match, stage_review

REQUIRED = ('ID', 'Платформа', 'Игра / издание')
JP_LOW, JP_HIGH = 'Япония: от, JPY', 'Япония: до, JPY'
USD = 'Международная CIB, USD'
QUOTE_FIELDS = ('currency','low_minor','high_minor','condition','offer_type','source_url','checked_at','notes','region')
DISPLAY_ORDER=('Японское название','Категория','Примечания','Уровень проверки','Регион / где искать',JP_LOW,JP_HIGH,'Класс комплекта JP','Комплектность цены JP','Тип цены JP','Источник цены JP','Проверено JP',USD,'Регион версии USD','Источник USD','Проверено USD','Каталожный источник','Поиск в Японии','eBay: завершённые')


def display_items(raw):
    keys=[k for k in DISPLAY_ORDER if k in raw]+[k for k in raw if k not in DISPLAY_ORDER and not k.startswith('__')]
    return [(k,raw[k]) for k in keys if raw[k] is not None and raw[k]!='']


@dataclass
class CatalogFile:
    blob: bytes
    sha256: str
    rows: list[dict]
    filename: str
    info: dict = field(default_factory=dict)


@dataclass
class CatalogReport:
    rows_read: int = 0
    games_created: int = 0
    rows_matched: int = 0
    changed: int = 0
    need_review: int = 0
    ignored: int = 0
    missing: int = 0
    import_id: int | None = None
    backup: str = ''
    source_archive: str = ''
    details: list[dict] = field(default_factory=list)

    def text(self):
        return (f'Строк источника: {self.rows_read}\nНовых релизов: {self.games_created}\n'
                f'Сопоставлено: {self.rows_matched}\nИзменены метаданные: {self.changed}\n'
                f'На проверку: {self.need_review}\nИгнорировано: {self.ignored}\n'
                f'Нет в последнем файле: {self.missing}\n'
                f'Backup: {self.backup or "будет создан перед импортом"}\n'
                f'Архив: {self.source_archive or "будет сохранён перед импортом"}')


def check_cancel(cancelled):
    if cancelled and cancelled():
        raise ImportCancelled('Импорт отменён. Изменения базы отменены целиком.')


def scalar(value):
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value


def amount(value, currency):
    if value is None or value == '':
        return None
    if isinstance(value, str) and value.strip() == '—':
        return None
    try:
        if isinstance(value, bool):raise ValueError()
        number = Decimal(str(value).replace('\xa0', '').replace(' ', '').replace(',', '.'))
        scaled = number * (100 if currency == 'USD' else 1)
        if not scaled.is_finite() or scaled < 0 or scaled > 10**12 or scaled != scaled.to_integral_value():
            raise ValueError()
        return int(scaled)
    except (InvalidOperation, ValueError):
        raise ValidationError(f'Некорректная цена {currency}: {value!r}') from None


def source_region(value):
    value = norm(value)
    return {'jp':'JP', 'japan':'JP', 'ntsc-j':'JP', 'us':'NTSC-U', 'usa':'NTSC-U',
            'us/ntsc':'NTSC-U', 'usa/ntsc':'NTSC-U', 'north america/ntsc':'NTSC-U',
            'ntsc-u/c':'NTSC-U', 'ntsc-u':'NTSC-U', 'eu':'PAL', 'eu/pal':'PAL',
            'pal':'PAL', 'asia':'ASIA', 'kr':'KR', 'other':'OTHER'}.get(value, '')


def parse_row(raw):
    region_text = str(raw.get('Регион / где искать') or '')
    region = source_region(region_text)
    platform = str(raw['Платформа']).strip()
    reason = ''
    composite = {'famicom / nes':('Famicom','NES'),
                 'super famicom / snes':('Super Famicom','Super Nintendo'),
                 'master system / mark iii':('Sega Mark III','Sega Master System')}
    if norm(platform) in composite:
        variants = composite[norm(platform)]
        if region:platform = variants[0 if region=='JP' else 1]
        else:reason = 'Платформа и регион источника неоднозначны.'
    if norm(platform)=='mega drive / genesis':platform='Sega Genesis / Mega Drive'
    if not region:
        reason = reason or 'Регион источника не подтверждён. Уточните привязку релиза.'
    g = game_fields({'title':raw['Игра / издание'], 'platform':platform, 'region':region,'edition':raw.get('Издание','')})
    from .domain import VERSION_KINDS
    kind=raw.get('Тип версии') or ''
    if kind not in VERSION_KINDS:
        kind=next((k for k,v in VERSION_KINDS.items() if v==kind),None)
    if kind is None:raise ValidationError('Неизвестный тип версии.')
    g['version_kind']=kind
    category = str(raw.get('Категория') or '')
    if category in ('Проверить издание','Вариант / LE','Промо / редкий вариант') and not g['edition']:
        reason = reason or 'Издание требует уточнения по источнику.'
    quotes=[]
    for currency,low_key,high_key,suffix in [('JPY',JP_LOW,JP_HIGH,'JP'),('USD',USD,USD,'USD')]:
        low,high=amount(raw.get(low_key),currency),amount(raw.get(high_key),currency)
        if low is not None and high is not None and low>high:
            raise ValidationError(f'{currency}: нижняя цена больше верхней.')
        quotes.append(dict(currency=currency,low_minor=low,high_minor=high,
            condition=str(raw.get('Класс комплекта JP') or raw.get('Комплектность цены JP') or 'Не определено') if currency=='JPY' else 'CIB',
            offer_type=str(raw.get('Тип цены JP') or '') if currency=='JPY' else '',
            source_url=str(raw.get('Источник цены JP' if currency=='JPY' else 'Источник USD') or ''),
            checked_at=str(raw.get('Проверено '+suffix) or ''),notes=str(raw.get('Примечания') or ''),
            region=region_text if currency=='JPY' else str(raw.get('Регион версии USD') or '')))
    return dict(game=g, group=str(raw.get('Группа портов / повторов') or g['title']).strip(),
                is_compilation=category=='Сборник', reason=reason, quotes=quotes)


def read_catalog(path, cancelled=None):
    path=Path(path)
    if path.stat().st_size>128*1024*1024:raise ValidationError('XLSX больше 128 МБ.')
    blob=path.read_bytes()
    try:
        with zipfile.ZipFile(io.BytesIO(blob)) as z:
            if sum(i.file_size for i in z.infolist())>512*1024*1024:
                raise ValidationError('Содержимое XLSX больше 512 МБ.')
        from openpyxl import load_workbook
        wb=load_workbook(io.BytesIO(blob),read_only=True,data_only=True,keep_links=False)
        formulas=load_workbook(io.BytesIO(blob),read_only=True,data_only=False,keep_links=False)
        try:
            from .catalog_format import SHEET,FIELDS,read_info
            info=read_info(wb);sheet=SHEET if info else 'Мастер'
            if sheet not in wb.sheetnames:raise ValidationError('Нет листа «Каталог» или прежнего листа «Мастер».')
            ws=wb[sheet];fw=formulas[sheet]
            ws.reset_dimensions();fw.reset_dimensions()
            headers=None;rows=[];ids=set()
            for line,(cells,fcells) in enumerate(zip(ws.iter_rows(),fw.iter_rows()),1):
                check_cancel(cancelled)
                values=[scalar(c.value) for c in cells]
                if headers is None:
                    names=[str(v or '').strip() for v in values]
                    if info:names=[FIELDS.get(n,n.removeprefix('Источник: ')) for n in names]
                    if all(h in names for h in REQUIRED):
                        while names and not names[-1]:names.pop()
                        if any(not n for n in names) or len(set(names))!=len(names):
                            raise ValidationError('Пустые или повторяющиеся заголовки колонок.')
                        headers=names
                    elif line>50:break
                    continue
                if not any(v is not None and v!='' for v in values):continue
                raw={h:(values[i] if i<len(values) else None) for i,h in enumerate(headers)}
                raw['__sheet__']=sheet;raw['__line__']=line
                raw['__formulas__']={headers[i]:c.value for i,c in enumerate(fcells[:len(headers)]) if c.data_type=='f'}
                for h in REQUIRED:
                    if raw[h] is None or not str(raw[h]).strip():
                        raise ValidationError(f'Строка {line}: не заполнено «{h}».')
                key=str(raw['ID']).strip()
                if key in ids:raise ValidationError(f'Строка {line}: повтор ID {key}.')
                ids.add(key)
                for h in (*REQUIRED,JP_LOW,JP_HIGH,USD):
                    if h in raw['__formulas__'] and raw.get(h) is None:
                        raise ValidationError(f'Строка {line}: нет сохранённого результата формулы «{h}». Пересчитайте XLSX в редакторе.')
                try:payload=parse_row(raw)
                except (ValueError,TypeError) as exc:raise ValidationError(f'Строка {line}: {exc}') from exc
                rows.append(dict(key=key,raw=raw,payload=payload))
            if headers is None:raise ValidationError('Не найдены заголовки: '+', '.join(REQUIRED))
            return CatalogFile(blob,hashlib.sha256(blob).hexdigest(),rows,path.name,info)
        finally:
            wb.close();formulas.close()
    except (zipfile.BadZipFile,KeyError) as exc:
        raise ValidationError('Не удалось прочитать XLSX: '+str(exc)) from exc


def metadata_content(raw):
    return json_text({k:v for k,v in raw.items() if k!='__line__'})


def identity(payload):
    return json_text(list(game_key(payload['game'])))


def quote_date(value):
    """Compare research days, including Excel's ISO datetimes and Russian dates."""
    value=str(value or '').strip()
    try:return date.fromisoformat(value[:10])
    except ValueError:
        try:return datetime.strptime(value,'%d.%m.%Y').date()
        except ValueError:return None


def effective_quote(incoming, previous):
    """Keep a complete previous observation unless a usable replacement exists."""
    if not previous or all(previous[k] is None for k in ('low_minor','high_minor')):
        return incoming
    if all(incoming[k] is None for k in ('low_minor','high_minor')):
        return previous
    old_day,new_day=quote_date(previous['checked_at']),quote_date(incoming['checked_at'])
    if old_day and (new_day is None or new_day<old_day):return previous
    # A one-sided range is a new observation, not half of the previous range.
    return incoming


def plan_catalog(db, catalog, pack_uid='shmups', cancelled=None):
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,99}',pack_uid):
        raise ValidationError('ID пака: латинские буквы, цифры, _, . и -.')
    previous={r['source_key']:dict(r) for r in db.conn.execute('SELECT * FROM catalog_rows WHERE pack_uid=?',(pack_uid,))}
    snapshots={r['id']:metadata_content(json.loads(r['raw_json'])) for r in db.conn.execute('SELECT m.id,m.raw_json FROM metadata_snapshots m JOIN catalog_rows c ON c.latest_snapshot_id=m.id WHERE c.pack_uid=?',(pack_uid,))}
    matcher=Matcher(db,True);actions=[];report=CatalogReport(rows_read=len(catalog.rows))
    seen=set();planned_new={}
    pending={r['row_key']:dict(r) for r in db.conn.execute("SELECT row_key,reason,candidates_json FROM reviews WHERE source='metadata' AND status='open'")}
    for row in catalog.rows:
        check_cancel(cancelled)
        key=row['key'];seen.add(key);old=previous.get(key);payload=row['payload']
        match=Match();action='create'
        if old and old['status']=='ignored':action='ignore'
        elif old and old['status']=='pending':
            prior=pending.get(json_text([pack_uid,key]),{})
            action='review';match=Match(reason=prior.get('reason') or payload['reason'] or 'Ожидает подтверждения привязки.',candidates=json.loads(prior.get('candidates_json','[]')) or ([old['game_id']] if old['game_id'] else []))
        elif old and old['game_id']:
            match=Match(game_id=old['game_id']);action='link'
            if old['identity_json']!=identity(payload):
                action='review';match=Match(reason='У прежнего ID строки изменились данные релиза. Подтвердите привязку.',candidates=[old['game_id']])
        else:
            match=matcher.match(payload['game'])
            if match.reason or payload['reason']:
                action='review';match=Match(reason=match.reason or payload['reason'],candidates=match.candidates or ([match.game_id] if match.game_id else []))
            elif match.game_id:action='link'
        reuse=None
        if action=='create':
            normalized=tuple(game_key(payload['game']))
            if normalized in planned_new:action='reuse';reuse=planned_new[normalized]
            else:planned_new[normalized]=key
        changed=bool(old and snapshots.get(old['latest_snapshot_id'])!=metadata_content(row['raw']))
        report.games_created+=action=='create';report.rows_matched+=action in ('link','reuse')
        report.need_review+=action=='review';report.ignored+=action=='ignore';report.changed+=changed
        actions.append(dict(**row,old=old,action=action,match=match,reuse=reuse))
        report.details.append(dict(id=key,title=payload['game']['title'],action={'create':'Новый','reuse':'Сопоставлен с новой строкой','link':'Изменён' if changed else 'Сопоставлен','review':'На проверку','ignore':'Игнорируется'}[action],reason=match.reason))
    missing=set(previous)-seen;report.missing=len(missing)
    report.details.extend(dict(id=k,title='',action='Нет в файле',reason='Запись сохранится') for k in sorted(missing))
    return actions,report


def archive_source(db,blob,sha,source,suffix):
    folder=db.path.parent/'imports'/source;folder.mkdir(parents=True,exist_ok=True)
    path=folder/(sha+suffix)
    if not path.exists():
        temporary=path.with_suffix('.tmp');temporary.write_bytes(blob);temporary.replace(path)
    return path.relative_to(db.path.parent).as_posix()


def work_for_row(db,pack_uid,payload):
    key=norm(payload['group'])
    hit=db.conn.execute('SELECT work_id FROM pack_work_groups WHERE pack_uid=? AND group_key=?',(pack_uid,key)).fetchone()
    if hit:return hit[0]
    wid=db.conn.execute('INSERT INTO works(title,norm_title,created_at,updated_at,is_compilation) VALUES(?,?,?,?,?)',
                       (payload['group'],key,now(),now(),int(payload['is_compilation']))).lastrowid
    db.conn.execute('INSERT INTO pack_work_groups VALUES(?,?,?)',(pack_uid,key,wid))
    return wid


def new_catalog_game(db,pack_uid,payload,allow_duplicate=False):
    return db._insert_game({**payload['game'],'work_id':work_for_row(db,pack_uid,payload)},allow_duplicate=allow_duplicate)


def import_catalog(db,path,pack_uid=None,pack_title=None,progress=None,cancelled=None,expected_sha=None):
    catalog=read_catalog(path,cancelled)
    if catalog.info:
        if pack_uid and pack_uid!=catalog.info['ID каталога']:raise ValidationError('ID каталога не совпадает с листом «Сведения».')
        pack_uid=catalog.info['ID каталога'];pack_title=catalog.info['Название каталога']
    pack_uid=pack_uid or 'shmups';pack_title=pack_title or 'Шмапы'
    if expected_sha and catalog.sha256!=expected_sha:raise ValidationError('Файл изменился после предварительного просмотра. Откройте просмотр заново.')
    actions,report=plan_catalog(db,catalog,pack_uid,cancelled)
    if not pack_title.strip():raise ValidationError('Название пака обязательно.')
    check_cancel(cancelled)
    report.backup=str(db.backup(automatic=True,label='metadata'))
    report.source_archive=archive_source(db,catalog.blob,catalog.sha256,'metadata','.xlsx')
    with db.transaction():
        apply_catalog_rows(db,catalog,actions,report,pack_uid,pack_title,progress,cancelled)
    return report


def apply_catalog_rows(db,catalog,actions,report,pack_uid,pack_title,progress=None,cancelled=None):
    """Caller validates, backs up and owns the transaction."""
    # Read accepted observations in bulk. For an unresolved new row there is no
    # accepted snapshot yet; retain its latest research only for the same identity.
    previous_prices={}
    for row in db.conn.execute('''SELECT c.id AS row_id,m.payload_json,q.* FROM catalog_rows c
        JOIN metadata_snapshots m ON m.id=COALESCE(c.current_snapshot_id,c.latest_snapshot_id)
        JOIN price_observations q ON q.snapshot_id=m.id WHERE c.pack_uid=?''',(pack_uid,)):
        previous_prices[(row['row_id'],row['currency'])]=(identity(json.loads(row['payload_json'])),
                                                       {k:row[k] for k in QUOTE_FIELDS})
    iid=db.conn.execute('INSERT INTO imports(source,filename,imported_at,sha256,options_json) VALUES(?,?,?,?,?)',
        ('metadata',catalog.filename,now(),catalog.sha256,json_text({'pack_uid':pack_uid}))).lastrowid
    report.import_id=iid
    db.conn.execute('INSERT INTO catalog_packs(uid,title,last_import_id) VALUES(?,?,?) ON CONFLICT(uid) DO UPDATE SET title=excluded.title,last_import_id=excluded.last_import_id',(pack_uid,pack_title.strip(),iid))
    created_by_key={}
    report.games_created=0;report.rows_matched=0;report.need_review=0
    for pos,item in enumerate(actions,1):
        check_cancel(cancelled)
        raw,payload,old=item['raw'],item['payload'],item['old'];action=item['action'];match=item['match']
        gid=old['game_id'] if old else None
        if action=='create':
            gid=new_catalog_game(db,pack_uid,payload);created_by_key[item['key']]=gid;report.games_created+=1
        elif action=='reuse':gid=created_by_key[item['reuse']];report.rows_matched+=1
        elif action=='link':gid=match.game_id;report.rows_matched+=1
        elif action=='review':report.need_review+=1
        status='ignored' if action=='ignore' else 'pending' if action=='review' else 'linked'
        rid=old['id'] if old else db.conn.execute('INSERT INTO catalog_rows(pack_uid,source_key,game_id,status,last_seen_import_id) VALUES(?,?,?,?,?)',(pack_uid,item['key'],gid,status,iid)).lastrowid
        latest=old['latest_snapshot_id'] if old else None
        previous=db.conn.execute('SELECT raw_json FROM metadata_snapshots WHERE id=?',(latest,)).fetchone() if latest else None
        if not previous or metadata_content(json.loads(previous[0]))!=metadata_content(raw):
            latest=db.conn.execute('INSERT INTO metadata_snapshots(row_id,import_id,raw_json,payload_json,search_text,created_at) VALUES(?,?,?,?,?,?)',
                (rid,iid,json_text(raw),json_text(payload),norm(' '.join(str(v or '') for k,v in raw.items() if not k.startswith('__'))),now())).lastrowid
            for q in payload['quotes']:
                prior_identity,prior=previous_prices.get((rid,q['currency']),(None,None))
                accepted=effective_quote(q,prior if prior_identity==identity(payload) else None)
                db.conn.execute('INSERT INTO price_observations(snapshot_id,currency,low_minor,high_minor,condition,offer_type,source_url,checked_at,notes,region) VALUES(?,?,?,?,?,?,?,?,?,?)',
                                (latest,*(accepted[k] for k in QUOTE_FIELDS)))
        db.conn.execute('UPDATE catalog_rows SET game_id=?,status=?,last_seen_import_id=?,latest_snapshot_id=? WHERE id=?',(gid,status,iid,latest,rid))
        if status=='linked':
            db.conn.execute('UPDATE catalog_rows SET current_snapshot_id=?,identity_json=? WHERE id=?',(latest,identity(payload),rid))
        elif status=='pending':
            stage_review(db,'metadata',json_text([pack_uid,item['key']]),raw,{**payload,'catalog_row_id':rid},match,iid)
            # A newly detected conflict on a previously accepted binding needs a new decision.
            if old and old['status']=='linked':
                db.conn.execute("UPDATE reviews SET status='open',resolution_json=NULL,resolved_at=NULL WHERE source='metadata' AND row_key=?",(json_text([pack_uid,item['key']]),))
        if progress and (pos%50==0 or pos==len(actions)):progress(pos,len(actions))
    check_cancel(cancelled)
    db.conn.execute('UPDATE imports SET rows_read=?,rows_matched=?,rows_created=?,rows_review=?,report_json=? WHERE id=?',
        (report.rows_read,report.rows_matched,report.games_created,report.need_review,json_text(asdict(report)),iid))


def resolve_catalog_review(db,review,action,game_id=None):
    payload=json.loads(review['payload_json']);rid=payload['catalog_row_id']
    row=db.conn.execute('SELECT * FROM catalog_rows WHERE id=?',(rid,)).fetchone()
    if not row:raise ValidationError('Строка источника больше не существует.')
    if action not in ('ignore','link','separate'):raise ValidationError('Неизвестное решение.')
    if action=='link' and not db.conn.execute('SELECT 1 FROM games WHERE id=?',(game_id,)).fetchone():
        raise ValidationError('Выберите существующий релиз.')
    db.backup(automatic=True,label='metadata_review')
    with db.transaction():
        if action=='ignore':
            db.conn.execute("UPDATE catalog_rows SET status='ignored' WHERE id=?",(rid,))
        else:
            if action=='separate':game_id=new_catalog_game(db,row['pack_uid'],payload,True)
            db.conn.execute("UPDATE catalog_rows SET game_id=?,status='linked',identity_json=?,current_snapshot_id=latest_snapshot_id WHERE id=?",(game_id,identity(payload),rid))
            db.alias(game_id,payload['game'],source='metadata')
        db.conn.execute('UPDATE reviews SET status=?,resolution_json=?,resolved_at=? WHERE id=?',
            ('ignored' if action=='ignore' else 'resolved',json_text({'game_id':game_id,'action':action}),now(),review['id']))


def yen_range(low,high):
    def yen(x):return '¥'+f'{x:,}'.replace(',',' ')
    if low is None and high is None:return '—'
    if low is None:return 'до '+yen(high)
    if high is None:return 'от '+yen(low)
    return yen(low) if low==high else yen(low)+'–'+f'{high:,}'.replace(',',' ')


def source_items(source):
    """Show carried-forward observations separately from the unmodified source."""
    return source.get('retained_price_items',[])+display_items(source['raw'])


def enrich_rows(db,rows):
    """Two bulk reads. The Qt model only consumes these ready-made values."""
    by_id={r['id']:r for r in rows}
    for r in rows:r.update(jp_price='—',jp_price_sort=None,jp_tooltip='',extra_info='',extra_info_sort='',extra_summary='',metadata=[])
    if not rows:return rows
    records=db.conn.execute('''SELECT c.*,p.title AS pack_title,p.last_import_id,m.raw_json,m.payload_json,m.created_at,
      q.low_minor,q.high_minor,q.condition,q.offer_type,q.source_url,q.checked_at,q.notes AS quote_notes,q.region,
      u.low_minor AS usd_low,u.high_minor AS usd_high,u.source_url AS usd_source,u.checked_at AS usd_checked,
      u.condition AS usd_condition,u.notes AS usd_notes,u.region AS usd_region
      FROM catalog_rows c JOIN catalog_packs p ON p.uid=c.pack_uid
      JOIN metadata_snapshots m ON m.id=c.current_snapshot_id
      LEFT JOIN price_observations q ON q.snapshot_id=m.id AND q.currency='JPY'
      LEFT JOIN price_observations u ON u.snapshot_id=m.id AND u.currency='USD'
      WHERE c.game_id IN (SELECT value FROM json_each(?))''',(json_text(list(by_id)),))
    for item in records:
        if item['game_id'] not in by_id:continue
        d=dict(item);d['raw']=json.loads(d.pop('raw_json'));d['retained_price_items']=[]
        incoming={q['currency']:q for q in json.loads(d.pop('payload_json')).get('quotes',[])}
        for currency,low,high,checked,url,condition,notes,region in (
            ('JPY',d['low_minor'],d['high_minor'],d['checked_at'],d['source_url'],d['condition'],d['quote_notes'],d['region']),
            ('USD',d['usd_low'],d['usd_high'],d['usd_checked'],d['usd_source'],d['usd_condition'],d['usd_notes'],d['usd_region'])):
            q=incoming.get(currency)
            if q and (low is not None or high is not None) and (low,high,checked)!=(q['low_minor'],q['high_minor'],q['checked_at']):
                from .domain import money_edit
                price=yen_range(low,high) if currency=='JPY' else '$'+money_edit(low if low is not None else high)
                d['retained_price_items'].extend([
                    ('Сохранённая оценка '+currency,price+' — в новом файле нет замены с подходящей датой'),
                    ('Дата сохранённой оценки '+currency,checked or 'Неизвестна'),
                    ('Источник сохранённой оценки '+currency,url or 'Не указан'),
                    ('Комплект / регион сохранённой оценки '+currency,f'{condition} / {region}'),
                    ('Пояснение сохранённой оценки '+currency,notes or '—')])
        by_id[d['game_id']]['metadata'].append(d)
    for r in rows:
        extras=[];summaries=[];tips=[];prices=[];values=[]
        for d in r['metadata']:
            raw=d['raw'];flags=[]
            if d['last_seen_import_id']!=d['last_import_id']:flags.append('Нет в последнем импорте')
            if d['status']=='pending':flags.append('Новая версия строки ожидает проверки; показаны прежние сведения')
            if d['status']=='ignored':flags.append('Обновления этой строки игнорируются')
            prefix=f"{d['pack_title']} / {d['source_key']}"+(' — '+'; '.join(flags) if flags else '')
            extras.append(prefix+'\n'+'\n'.join(f'{k}: {v}' for k,v in source_items(d)))
            summaries.append(' · '.join(flags+[str(raw[k]) for k in ('Категория','Японское название','Примечания') if raw.get(k)]))
            price=yen_range(d['low_minor'],d['high_minor'])
            if price!='—':prices.append((price,d['condition']))
            values.extend(v for v in (d['low_minor'],d['high_minor']) if v is not None)
            try:shop=urlsplit(d['source_url']).hostname or 'Не указан'
            except ValueError:shop='Не указан'
            tips.append(f"{prefix}\n{price}\nМагазин / сайт: {shop}\nКомплектность: {d['condition']}\n"
                        f"Тип цены: {d['offer_type'] or 'Не указан'}\nПроверено: {d['checked_at'] or 'Дата неизвестна'}\n"
                        f"Импортировано: {d['created_at']}\nИсточник: {d['source_url'] or 'Не указан'}\n{d['quote_notes']}")
        unique=list(dict.fromkeys(prices))
        r['jp_price']=unique[0][0] if len(unique)==1 else 'Несколько оценок' if unique else '—'
        r['jp_price_sort']=min(values) if values else None
        r['jp_tooltip']='\n\n'.join(tips);r['extra_info']='\n\n'.join(extras)
        r['extra_info_sort']=norm(r['extra_info']);r['extra_summary']=' · '.join(summaries)
    return rows


def missing_catalog(db):
    return [dict(r) for r in db.conn.execute('''SELECT c.source_key,p.title AS pack_title,g.title,g.platform,c.status
        FROM catalog_rows c JOIN catalog_packs p ON p.uid=c.pack_uid LEFT JOIN games g ON g.id=c.game_id
        WHERE c.last_seen_import_id<>p.last_import_id ORDER BY p.title,c.source_key''')]
