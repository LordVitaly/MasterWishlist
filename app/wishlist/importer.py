"""Transactional CSV import with conservative matching and a persistent review queue.

`id` is never silently promoted to product ID. Identity mode is a user choice.
In conservative/product mode only the price field is excluded from source fingerprints:
changed item details require explicit reconciliation, rather than silently duplicating copies.
"""
from __future__ import annotations
import csv
import hashlib
import io
import json
from collections import defaultdict
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Callable
from .database import Database
from .domain import (ValidationError, ImportCancelled, game_fields, game_key, norm, normalize_platform,
    cents, quantity, condition_from_raw, json_text, now, PRIORITIES, AVAILABILITY, merge_notes, VERSION_KINDS)

try:
    from rapidfuzz import fuzz, process
except ImportError:
    fuzz = process = None

@dataclass
class ImportOptions:
    id_mode: str = 'conservative'  # conservative | collection | product
    default_region: str = ''
    cost_mode: str = 'per_unit'
    market_mode: str = 'per_unit'
    encoding: str = 'auto'
    fuzzy: bool = True

    def validate(self):
        if self.id_mode not in ('conservative','collection','product'):
            raise ValidationError('Неизвестный режим ID.')
        if self.cost_mode not in ('per_unit','total') or self.market_mode not in ('per_unit','total'):
            raise ValidationError('Неизвестный способ расчёта цены.')

@dataclass
class ImportReport:
    source: str
    rows_read: int = 0
    rows_matched: int = 0
    games_created: int = 0
    copies_created: int = 0
    copies_updated: int = 0
    prices_updated: int = 0
    need_review: int = 0
    ignored: int = 0
    retained_choices: int = 0
    unknown_conditions: int = 0
    unknown_regions: int = 0
    missing: int = 0
    wishlist_owned: int = 0
    backup: str = ''
    source_archive: str = ''
    import_id: int = 0

    def text(self) -> str:
        lines = [('Прочитано строк',self.rows_read),('Сопоставлено',self.rows_matched),('Новых релизов',self.games_created),
         ('Новых записей экземпляров',self.copies_created),('Обновлено записей экземпляров',self.copies_updated),
         ('Изменено цен',self.prices_updated),('Нужна ручная проверка',self.need_review),('Ранее пропущено',self.ignored),
         ('Сохранены прежние настройки вишлиста',self.retained_choices),('Неизвестное состояние (Other)',self.unknown_conditions),
         ('Не определён регион',self.unknown_regions),('Нет в последней выгрузке',self.missing),('Желаемых уже собрано',self.wishlist_owned)]
        return '\n'.join(f'{label}: {count:,}'.replace(',', ' ') for label,count in lines)+f'\n\nРезервная копия:\n{self.backup}\n\nОригинал CSV:\n{self.source_archive}'


def read_csv_bytes(blob: bytes, encoding='auto') -> tuple[list[dict],list[str]]:
    if len(blob)>128*1024*1024:
        raise ValidationError('CSV больше 128 МБ. Разделите каталог на несколько файлов.')
    if b'\x00' in blob[:512] and not blob.startswith((b'\xff\xfe',b'\xfe\xff')) and encoding=='auto':
        raise ValidationError('Похоже, это не UTF-8 CSV. Выберите кодировку или экспортируйте CSV UTF-8.')
    if encoding=='auto':
        encoding='utf-16' if blob.startswith((b'\xff\xfe',b'\xfe\xff')) else 'utf-8-sig'
    try:
        text=blob.decode(encoding)
    except (UnicodeError,LookupError) as exc:
        raise ValidationError('Не удалось прочитать кодировку. Выберите UTF-8, UTF-16, Windows-1251, Windows-1252 или CP932 в окне импорта.') from exc
    if not text.strip():
        raise ValidationError('CSV пуст: даже заголовок отсутствует.')
    csv.field_size_limit(1024*1024)
    # Sniff only the header: long notes must not change the selected delimiter.
    first=text.lstrip('\ufeff').splitlines()[0]
    if first.lower().startswith('sep=') and len(first)==5:
        delimiter=first[-1];text=text.split('\n',1)[1] if '\n' in text else ''
    else:
        try:
            delimiter=csv.Sniffer().sniff(first,delimiters=',;\t').delimiter
        except csv.Error:
            delimiter=','
    try:
        reader=csv.DictReader(io.StringIO(text,newline=''),delimiter=delimiter,strict=True)
        headers=[h.strip().lstrip('\ufeff').casefold() for h in (reader.fieldnames or [])]
        if not headers or any(not h for h in headers) or len(set(headers))!=len(headers):
            raise ValidationError('Пустые или повторяющиеся заголовки CSV.')
        reader.fieldnames=headers
        rows=[]
        for row in reader:
            if None in row or any(v is None for v in row.values()):
                raise ValidationError(f'CSV, строка {reader.line_num}: число полей не совпадает с заголовком.')
            if not any(str(v).strip() for v in row.values()):
                continue
            row['__line__']=reader.line_num
            rows.append(row)
            if len(rows)>200000:
                raise ValidationError('В одном импорте допускается не больше 200 000 строк.')
        return rows,headers
    except csv.Error as exc:
        raise ValidationError(f'Повреждённый CSV: {exc}') from exc


def clean_raw(row: dict) -> dict:
    return {k:v for k,v in row.items() if not k.startswith('__')}


def validate_csv_headers(headers: list[str], source: str) -> None:
    """Shared format gate for preview and import, including header-only snapshots.

    A product catalog is not evidence of ownership. Require collection-specific
    columns, but allow unknown values and preserve optional/extra fields.
    """
    if source=='pricecharting':
        required=('product-name','console-name','include-string','price-in-pennies')
    elif source=='wishlist':
        required=('title','platform')
    else:
        raise ValidationError('Неизвестный тип импорта.')
    missing=[h for h in required if h not in headers]
    if missing:
        if source=='pricecharting':
            raise ValidationError('Нужен CSV экспорта вашей коллекции PriceCharting. '
                'Общий прайс-лист и каталог игр здесь не поддерживаются.\n'
                'Отсутствуют обязательные колонки: '+', '.join(missing)+'.\n'
                'Скачайте CSV из раздела вашей коллекции. Ничего не импортировано.')
        raise ValidationError('В CSV отсутствуют обязательные колонки: '+', '.join(missing))


def parse_pc(row: dict, options: ImportOptions) -> dict:
    raw=clean_raw(row)
    platform,region=normalize_platform(raw.get('console-name',''),raw.get('region',''),options.default_region)
    product_id=(raw.get('product-id') or raw.get('pricecharting_id') or '').strip()
    if options.id_mode=='product':
        if product_id and raw.get('id','').strip() and product_id!=raw['id'].strip():
            raise ValidationError('id и product-id противоречат друг другу.')
        product_id=product_id or raw.get('id','').strip()
    game=game_fields({'title':raw.get('product-name',''),'platform':platform,'region':region,
                      'edition':raw.get('edition',''),'pricecharting_id':product_id})
    own={'condition':condition_from_raw(raw.get('include-string','')),
         'quantity':quantity(raw.get('quantity','1')),'cost_mode':options.cost_mode,'market_mode':options.market_mode,
         'cost_basis_cents':cents(raw.get('cost-basis-in-pennies',''),already_cents=True),
         'market_price_cents':cents(raw.get('price-in-pennies',''),already_cents=True),
         'date_purchased':raw.get('date-purchased',''),'date_entered':raw.get('date-entered',''),
         'folder':raw.get('folder',''),'notes':raw.get('notes',''),'condition_notes':raw.get('condition-string','')}
    return {'game':game,'ownership':own,'row_id':raw.get('id','').strip() if options.id_mode=='collection' else None,'options':asdict(options)}


def parse_wishlist(row: dict) -> dict:
    raw=clean_raw(row)
    game=game_fields({**raw,'notes':raw.get('game_notes','')})
    game.update({k:raw[k].strip() for k in ('canonical_title','version_kind') if raw.get(k,'').strip()})
    if game.get('version_kind','') not in VERSION_KINDS:
        raise ValidationError('Неизвестный version_kind. Допустимые значения описаны в README.')
    if len(game.get('canonical_title',''))>2000:
        raise ValidationError('Общее название не должно превышать 2000 символов.')
    priority=raw.get('priority','').strip() or 'normal'
    status=raw.get('availability_status','').strip() or 'no_rush'
    if priority not in PRIORITIES or status not in AVAILABILITY:
        raise ValidationError('priority / availability_status не соответствуют шаблону. Допустимые значения описаны в README.')
    wish={'wanted':1,'priority':priority,'availability_status':status,
          'max_comfort_price_cents':cents(raw.get('max_comfort_price','')),'notes':raw.get('notes','')}
    return {'game':game,'wishlist':wish}

@dataclass
class Match:
    game_id: int | None = None
    reason: str = ''
    candidates: list[int] = field(default_factory=list)

class Matcher:
    def __init__(self, db: Database, fuzzy=True):
        self.db=db;self.fuzzy=fuzzy
        self.games={}
        self.by_key=defaultdict(set);self.by_title_platform=defaultdict(set)
        self.by_platform_region_edition=defaultdict(dict);self.by_pc={}
        self.aliases=defaultdict(set)
        for r in db.conn.execute('SELECT * FROM games'):
            self.add(dict(r))
        # Only suggest fuzzy matches against the pre-existing catalog, not other new rows in the same import.
        self.fuzzy_ids=set(self.games)
        self.fuzzy_groups={key:dict(values) for key,values in self.by_platform_region_edition.items()}
        for a in db.conn.execute('SELECT * FROM game_aliases'):
            self.aliases[tuple(a[k] for k in ('norm_title','norm_platform','norm_region','norm_edition'))].add(a['game_id'])

    def add(self,g: dict):
        self.games[g['id']]=g
        key=game_key(g)
        self.by_key[key].add(g['id'])
        self.by_title_platform[key[:2]].add(g['id'])
        self.by_platform_region_edition[key[1:]][g['id']]=key[0]
        if g['pricecharting_id']:
            self.by_pc[g['pricecharting_id']]=g['id']

    def refresh(self,gid: int):
        self.add(dict(self.db.conn.execute('SELECT * FROM games WHERE id=?',(gid,)).fetchone()))

    def suggested(self, g: dict, limit=8) -> list[int]:
        key=game_key(g)
        choices=self.fuzzy_groups.get(key[1:],{})
        if not choices:
            return []
        if process:
            hits=process.extract(key[0],choices,scorer=fuzz.ratio,score_cutoff=88,limit=limit)
            return [gid for _,_,gid in hits]
        from difflib import SequenceMatcher
        return [gid for _,gid in sorted(((SequenceMatcher(None,key[0],title).ratio(),gid) for gid,title in choices.items()),reverse=True)[:limit]
                if SequenceMatcher(None,key[0],choices[gid]).ratio()>=.88]

    def match(self,g: dict) -> Match:
        key=game_key(g);pid=g.get('pricecharting_id')
        if pid and pid in self.by_pc:
            gid=self.by_pc[pid];old=self.games[gid]
            if (old['norm_platform']!=g['norm_platform'] or
                (old['norm_region'] and g['norm_region'] and old['norm_region']!=g['norm_region']) or
                old['norm_edition']!=g['norm_edition']):
                return Match(reason='ID совпал, но платформа, регион или издание расходятся.',candidates=[gid])
            return Match(game_id=gid)
        hits=self.by_key.get(key,set()) | self.aliases.get(key,set())
        if len(hits)==1:
            gid=next(iter(hits));old=self.games[gid]
            if pid and old['pricecharting_id'] and old['pricecharting_id']!=pid:
                return Match(reason='Название совпало, но PriceCharting ID различаются.',candidates=[gid])
            return Match(game_id=gid)
        if hits:
            return Match(reason='Несколько точных совпадений или конфликт alias.',candidates=sorted(hits))
        unknown=[gid for gid in self.by_title_platform.get(key[:2],set())
                 if self.games[gid]['norm_edition']==key[3] and
                 (not key[2] or not self.games[gid]['norm_region'])]
        if unknown:
            return Match(reason='Название совпадает, но регион не определён. Регион не угадывается.',candidates=sorted(unknown))
        suggestions=self.suggested(g) if self.fuzzy else []
        if suggestions:
            return Match(reason='Похожие названия: требуется подтверждение человека.',candidates=suggestions)
        return Match()


def stage_review(db: Database, source: str, key: str, raw: dict, payload: dict, match: Match, import_id: int):
    # An open item is refreshed, not duplicated. A deliberately ignored item is not reopened.
    db.conn.execute('''INSERT INTO reviews(source,row_key,raw_json,payload_json,reason,candidates_json,import_id,created_at)
     VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(source,row_key) DO UPDATE SET
     raw_json=excluded.raw_json,payload_json=excluded.payload_json,reason=excluded.reason,
     candidates_json=excluded.candidates_json,import_id=excluded.import_id''',
     (source,key,json_text(raw),json_text(payload),match.reason,json_text(match.candidates),import_id,now()))


def import_csv(db: Database, path: str | Path, source: str, options: ImportOptions | None = None,
               progress: Callable[[int,int],None] | None = None, cancelled: Callable[[],bool] | None = None) -> ImportReport:
    options=options or ImportOptions();options.validate()
    if source not in ('pricecharting','wishlist'):
        raise ValidationError('Неизвестный тип импорта.')
    path=Path(path)
    if path.stat().st_size>128*1024*1024:
        raise ValidationError('CSV больше 128 МБ. Разделите каталог на части.')
    blob=path.read_bytes();sha=hashlib.sha256(blob).hexdigest()
    rows,headers=read_csv_bytes(blob,options.encoding)
    validate_csv_headers(headers,source)
    if source=='pricecharting':
        profile={'id_mode':options.id_mode,'default_region':options.default_region}
        previous=db.settings('pc_identity_options')
        if previous is not None and profile != previous:
            raise ValidationError('Режим ID/регион по умолчанию отличается от первого импорта. Это изменит идентичность строк.\n'
                                  'Используйте прежние настройки; для другого аккаунта или переимпорта с другими правилами создайте отдельную базу.')
        if options.id_mode=='collection':
            ids=[str(r.get('id','')).strip() for r in rows]
            if any(not i for i in ids) or len(ids)!=len(set(ids)):
                raise ValidationError('Режим «ID экземпляра» требует уникальные непустые id. Здесь есть повторы/пустые id.\n'
                                      'Ничего не импортировано. Выберите «Не уверен» либо «ID релиза», если это точно известно.')
    report=ImportReport(source=source,rows_read=len(rows))
    report.backup=str(db.backup(automatic=True,label=source))
    archive=db.path.parent/'imports'/source;archive.mkdir(parents=True,exist_ok=True)
    archive_file=archive/(sha+'.csv')
    if not archive_file.exists():
        temp=archive_file.with_suffix('.tmp');temp.write_bytes(blob);temp.replace(archive_file)
    report.source_archive=str(archive_file)
    occurrence=defaultdict(int)
    with db.transaction():
        iid=db.conn.execute('INSERT INTO imports(source,filename,imported_at,sha256,options_json) VALUES(?,?,?,?,?)',
                            (source,path.name,now(),sha,json_text(asdict(options)))).lastrowid
        report.import_id=iid
        matcher=Matcher(db,options.fuzzy)
        old_keys_by_raw=defaultdict(list)
        for p in db.conn.execute("SELECT * FROM pc_rows WHERE status='linked'"):
            old_keys_by_raw[p['raw_id']].append(dict(p))
        for position,row in enumerate(rows,1):
            if cancelled and cancelled():
                raise ImportCancelled('Импорт отменён. Изменения базы отменены целиком.')
            if progress and (position==1 or position%100==0 or position==len(rows)):
                progress(position,len(rows))
            raw=clean_raw(row)
            try:
                payload=parse_pc(row,options) if source=='pricecharting' else parse_wishlist(row)
                resolved_gid=None
                g=payload['game']
                report.unknown_regions+=int(not g['region'])
                if source=='pricecharting':
                    report.unknown_conditions+=int(payload['ownership']['condition']=='Other')
                    if options.id_mode=='collection':
                        key='row:'+raw['id'].strip()
                    else:
                        identity={k:v for k,v in raw.items() if k!='price-in-pennies'}
                        fingerprint=hashlib.sha256(json_text(identity).encode('utf-8')).hexdigest()
                        occurrence[fingerprint]+=1
                        key=options.id_mode+':'+fingerprint+':'+str(occurrence[fingerprint])
                    existing=db.conn.execute('SELECT * FROM pc_rows WHERE row_key=?',(key,)).fetchone()
                    if existing:
                        db.conn.execute('UPDATE pc_rows SET last_seen_import_id=?,missing_ignored=0 WHERE row_key=?',(iid,key))
                        if existing['status'] in ('ignored','superseded'):
                            report.ignored+=1;continue
                        if existing['status']=='pending':
                            review=db.conn.execute("SELECT * FROM reviews WHERE source='pricecharting' AND row_key=?",(key,)).fetchone()
                            stage_review(db,source,key,raw,payload,Match(reason=review['reason'] if review else 'Проверка строки',candidates=json.loads(review['candidates_json']) if review else []),iid)
                            db.conn.execute('UPDATE pc_rows SET raw_json=? WHERE row_key=?',(json_text(raw),key))
                            report.need_review+=1;continue
                        # A stable collection-row ID does not authorize a silent release change.
                        previous_game=parse_pc(json.loads(existing['raw_json']),options)['game']
                        if game_key(previous_game)!=game_key(g) or previous_game.get('pricecharting_id')!=g.get('pricecharting_id'):
                            oid=existing['ownership_id'];gid=db.ownership(oid)['game_id']
                            payload['existing_ownership_id']=oid
                            stage_review(db,source,key,raw,payload,Match(reason='У существующего ID строки изменились данные релиза. Подтвердите привязку к экземпляру.',candidates=[gid]),iid)
                            db.conn.execute("UPDATE pc_rows SET status='pending',raw_json=? WHERE row_key=?",(json_text(raw),key))
                            report.need_review+=1;continue
                        report.prices_updated+=db._update_imported_ownership(existing['ownership_id'],payload['ownership'],raw,payload['row_id'])
                        db.conn.execute('UPDATE pc_rows SET raw_json=? WHERE row_key=?',(json_text(raw),key))
                        report.copies_updated+=1;report.rows_matched+=1;continue
                    db.conn.execute('INSERT INTO pc_rows(row_key,raw_id,raw_json,last_seen_import_id) VALUES(?,?,?,?)',
                                    (key,raw.get('id','').strip(),json_text(raw),iid))
                else:
                    identity=['pid',g['pricecharting_id']] if g['pricecharting_id'] else list(game_key(g))
                    key='wish:'+hashlib.sha256(json_text(identity).encode('utf-8')).hexdigest()
                    prior_review=db.conn.execute('SELECT * FROM reviews WHERE source=? AND row_key=?',(source,key)).fetchone()
                    if prior_review:
                        if prior_review['status']=='ignored':
                            report.ignored+=1;continue
                        if prior_review['status']=='resolved':
                            resolution=json.loads(prior_review['resolution_json'] or '{}')
                            resolved_gid=resolution.get('game_id')
                            if resolved_gid and resolved_gid not in matcher.games:resolved_gid=None
                        if prior_review['status']=='open':
                            stage_review(db,source,key,raw,payload,Match(reason=prior_review['reason'],candidates=json.loads(prior_review['candidates_json'])),iid)
                            report.need_review+=1;continue
                match=Match(game_id=resolved_gid) if resolved_gid else matcher.match(g)
                # Fingerprint change or a manual purchase of the same release may be the same physical copy.
                if source=='pricecharting' and not match.reason:
                    rawid=raw.get('id','').strip()
                    related=[p for p in old_keys_by_raw.get(rawid,[]) if rawid and p['row_key']!=key]
                    other_copies=[]
                    if match.game_id:
                        other_copies=db.conn.execute('''SELECT o.id FROM ownership o
                          WHERE o.game_id=? AND o.is_active=1 AND
                          (o.source='manual' OR ?<>'collection')''',(match.game_id,options.id_mode)).fetchall()
                    if related or other_copies:
                        candidate_ids={db.ownership(p['ownership_id'])['game_id'] for p in related}
                        if match.game_id:
                            candidate_ids.add(match.game_id)
                        match=Match(reason='Возможно, это уже учтённый экземпляр или изменившаяся строка. Привяжите к экземпляру либо явно создайте новый.',candidates=sorted(candidate_ids))
                if match.reason:
                    stage_review(db,source,key,raw,payload,match,iid);report.need_review+=1;continue
                gid=match.game_id
                if gid is None:
                    gid=db._insert_game(g);report.games_created+=1
                else:
                    report.rows_matched+=1
                    db.attach_product_id(gid,g.get('pricecharting_id'))
                if source=='wishlist':
                    report.retained_choices+=int(db._import_wishlist(gid,payload['wishlist']))
                    db._merge_game_details(gid,g)
                else:
                    oid=db._insert_ownership(gid,payload['ownership'],source='pricecharting_import',raw=raw,row_id=payload['row_id'])
                    db.conn.execute("UPDATE pc_rows SET ownership_id=?,status='linked' WHERE row_key=?",(oid,key))
                    report.copies_created+=1
                    report.prices_updated+=int(payload['ownership']['market_price_cents'] is not None)
                matcher.refresh(gid)
            except (ValidationError,ValueError) as exc:
                raise ValidationError(f'CSV, строка {row.get("__line__",position+1)}: {exc}\nВесь импорт отменён; база не изменена.') from exc
        if cancelled and cancelled():
            raise ImportCancelled('Импорт отменён. База не изменена.')
        if source=='pricecharting':
            db.set_setting('pc_identity_options',{'id_mode':options.id_mode,'default_region':options.default_region})
            db.set_setting('pc_import_options',asdict(options))
        report.missing=len(db.missing())
        report.wishlist_owned=db.stats()['owned'] or 0
        db.conn.execute('UPDATE imports SET rows_read=?,rows_matched=?,rows_created=?,rows_review=?,report_json=? WHERE id=?',
                        (report.rows_read,report.rows_matched,report.games_created,report.need_review,json_text(asdict(report)),iid))
    return report


def resolve_review(db: Database, review_id: int, action: str, game_id: int | None = None, ownership_id: int | None = None):
    """Actions: link, separate, ignore. Link may explicitly reuse one existing physical copy."""
    row=db.conn.execute("SELECT * FROM reviews WHERE id=? AND status='open'",(review_id,)).fetchone()
    if not row:
        raise ValidationError('Эта проверка уже завершена.')
    if row['source']=='metadata':
        from .metadata import resolve_catalog_review
        return resolve_catalog_review(db,row,action,game_id)
    payload=json.loads(row['payload_json']);raw=json.loads(row['raw_json']);source=row['source'];key=row['row_key']
    g=payload['game']
    db.backup(automatic=True,label='review')
    with db.transaction():
        if action=='ignore':
            pc=db.conn.execute('SELECT ownership_id FROM pc_rows WHERE row_key=?',(key,)).fetchone() if source=='pricecharting' else None
            if pc and pc['ownership_id']:
                raise ValidationError('У строки уже есть экземпляр. Для неё нужно подтвердить привязку; простое игнорирование скрыло бы конфликт.')
            if source=='pricecharting':
                db.conn.execute("UPDATE pc_rows SET status='ignored' WHERE row_key=?",(key,))
            status='ignored'
        else:
            if action=='separate':
                game_id=db._insert_game(g,allow_duplicate=True)
            elif action!='link' or game_id is None:
                raise ValidationError('Выберите релиз или создание отдельного релиза.')
            db.game(game_id)
            db.attach_product_id(game_id,g.get('pricecharting_id'))
            if source=='wishlist':
                db._import_wishlist(game_id,payload['wishlist'])
                db._merge_game_details(game_id,g)
            else:
                own=payload['ownership']
                current=db.conn.execute('SELECT ownership_id FROM pc_rows WHERE row_key=?',(key,)).fetchone()
                if current['ownership_id'] and ownership_id!=current['ownership_id']:
                    raise ValidationError('У этой исходной строки уже есть экземпляр. Выберите его в списке экземпляров для подтверждения изменения.')
                if ownership_id:
                    old=db.ownership(ownership_id)
                    previous=db.conn.execute("SELECT * FROM pc_rows WHERE ownership_id=?",(ownership_id,)).fetchone()
                    if previous and previous['row_key']!=key:
                        # A copy seen elsewhere in the same/latest snapshot cannot represent TWO rows.
                        if previous['last_seen_import_id']>=row['import_id'] and previous['status']!='superseded':
                            raise ValidationError('Этот экземпляр уже связан с другой строкой текущей/более новой выгрузки. Создайте отдельный экземпляр.')
                        db.conn.execute("UPDATE pc_rows SET ownership_id=NULL,status='superseded' WHERE row_key=?",(previous['row_key'],))
                    if old['game_id']!=game_id:
                        if not current['ownership_id']:
                            raise ValidationError('Выбранный экземпляр принадлежит другому релизу.')
                        db.conn.execute('UPDATE ownership SET game_id=? WHERE id=?',(game_id,ownership_id))
                    db._update_imported_ownership(ownership_id,own,raw,payload.get('row_id'))
                else:
                    ownership_id=db._insert_ownership(game_id,own,source='pricecharting_import',raw=raw,row_id=payload.get('row_id'))
                db.conn.execute("UPDATE pc_rows SET ownership_id=?,status='linked',raw_json=? WHERE row_key=?",(ownership_id,json_text(raw),key))
            if action=='link':
                db.alias(game_id,g,'review')
            status='resolved'
        db.conn.execute('UPDATE reviews SET status=?,resolved_at=?,resolution_json=? WHERE id=?',
                        (status,now(),json_text({'action':action,'game_id':game_id,'ownership_id':ownership_id}),review_id))
