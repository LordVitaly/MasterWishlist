"""Versioned, offline dictionary exchange. Explicit IDs, proposals and manual locks."""
from __future__ import annotations
import hashlib
import json
import uuid
from dataclasses import dataclass, field, asdict
from pathlib import Path

from .domain import ValidationError, VERSION_KINDS, norm, now, json_text
from .metadata import archive_source, check_cancel

KINDS=('series','works','release_links')


def detached_uid(release_uid):
    return uuid.uuid5(uuid.NAMESPACE_URL,'master-wishlist/detached/'+release_uid).hex


@dataclass
class DictionaryReport:
    changed: int = 0
    proposed: int = 0
    protected: int = 0
    import_id: int | None = None
    backup: str = ''
    source_archive: str = ''
    details: list[dict] = field(default_factory=list)

    def text(self):
        return (f'Изменений: {self.changed}\nПредложений: {self.proposed}\n'
                f'Защищено ручных записей: {self.protected}\nBackup: {self.backup or "перед применением"}\n'
                f'Архив: {self.source_archive or "перед применением"}')


def text_id(value):
    if not isinstance(value,str) or not value.strip() or len(value)>200:
        raise ValidationError('ID должен быть непустой строкой не длиннее 200 символов.')
    return value


def export_dictionary(db):
    series=[dict(uid=r['uid'],title=r['title'],sort_order=r['sort_order'],sources=json.loads(r['sources_json']),
                 status='confirmed',locked=bool(r['locked'])) for r in db.conn.execute('SELECT * FROM series ORDER BY uid')]
    contents={}
    for r in db.conn.execute('SELECT a.uid AS owner,b.uid AS child FROM work_contents c JOIN works a ON a.id=c.compilation_id JOIN works b ON b.id=c.work_id'):
        contents.setdefault(r['owner'],[]).append(r['child'])
    works=[dict(uid=r['uid'],title=r['title'],series_uid=r['series_uid'],sort_order=r['sort_order'],
                is_compilation=bool(r['is_compilation']),contains=sorted(contents.get(r['uid'],[])),
                sources=json.loads(r['sources_json']),status='confirmed',locked=bool(r['locked']))
           for r in db.conn.execute('SELECT * FROM works ORDER BY uid')]
    source_refs={}
    for r in db.conn.execute('SELECT game_id,pack_uid,source_key FROM catalog_rows WHERE game_id IS NOT NULL'):
        source_refs.setdefault(r['game_id'],[]).append(dict(pack_uid=r['pack_uid'],source_key=r['source_key']))
    links=[dict(uid=r['uid'],work_uid=r['work_uid'],version_kind=r['version_kind'],
                source_refs=source_refs.get(r['id'],[]),status='confirmed',locked=bool(r['grouping_locked']))
           for r in db.conn.execute('SELECT g.*,w.uid AS work_uid FROM games g JOIN works w ON w.id=g.work_id ORDER BY g.uid')]
    proposals=[dict(kind=r['kind'],entry=json.loads(r['payload_json'])) for r in db.conn.execute('SELECT * FROM dictionary_proposals ORDER BY kind,uid')]
    return dict(format_version=1,series=series,works=works,release_links=links,proposals=proposals)


def read_dictionary(path):
    path=Path(path)
    if path.stat().st_size>128*1024*1024:raise ValidationError('Словарь больше 128 МБ.')
    blob=path.read_bytes()
    def unique_object(pairs):
        result={}
        for k,v in pairs:
            if k in result:raise ValidationError('Повтор JSON-ключа: '+k)
            result[k]=v
        return result
    try:document=json.loads(blob.decode('utf-8-sig'),object_pairs_hook=unique_object)
    except (UnicodeError,json.JSONDecodeError) as exc:raise ValidationError('Некорректный JSON: '+str(exc)) from exc
    return document,blob


def validate_cycles(edges):
    # Iterative topological sort avoids recursion limits for large dictionaries.
    incoming={k:0 for k in edges}
    for children in edges.values():
        for child in children:incoming[child]=incoming.get(child,0)+1
    ready=[k for k,n in incoming.items() if n==0];count=0
    while ready:
        node=ready.pop();count+=1
        for child in edges.get(node,[]):
            incoming[child]-=1
            if incoming[child]==0:ready.append(child)
    if count!=len(incoming):raise ValidationError('Цикл в составе сборников.')


def plan_dictionary(db,document,manual=False,cancelled=None):
    if not isinstance(document,dict) or type(document.get('format_version')) is not int or document['format_version']!=1:
        raise ValidationError('Поддерживается format_version: 1.')
    current=export_dictionary(db)
    existing={kind:{r['uid']:r for r in current[kind]} for kind in KINDS}
    effective={kind:{k:dict(v) for k,v in values.items()} for kind,values in existing.items()}
    report=DictionaryReport();operations=[]
    proposal_entries=document.get('proposals',[])
    if not isinstance(proposal_entries,list):raise ValidationError('proposals должен быть массивом.')
    proposals_by_kind={k:[] for k in KINDS}
    for item in proposal_entries:
        if not isinstance(item,dict) or item.get('kind') not in KINDS or not isinstance(item.get('entry'),dict):
            raise ValidationError('Некорректное предложение словаря.')
        proposals_by_kind[item['kind']].append({**item['entry'],'status':'proposed'})
    for kind in KINDS:
        entries=document.get(kind,[])
        if not isinstance(entries,list):raise ValidationError(kind+' должен быть массивом.')
        seen=set()
        for entry in entries+proposals_by_kind[kind]:
            check_cancel(cancelled)
            if not isinstance(entry,dict):raise ValidationError('Элемент словаря должен быть объектом.')
            entry=dict(entry)
            if kind=='release_links' and not entry.get('uid'):
                ref=entry.get('source_ref')
                if not isinstance(ref,dict):raise ValidationError('Для релиза нужен uid или source_ref.')
                row=db.conn.execute('SELECT g.uid FROM catalog_rows c JOIN games g ON g.id=c.game_id WHERE c.pack_uid=? AND c.source_key=?',(ref.get('pack_uid'),ref.get('source_key'))).fetchone()
                if not row:raise ValidationError('source_ref не связан с релизом. Сначала разрешите очередь импорта.')
                entry['uid']=row[0]
            uid=text_id(entry.get('uid'));status=entry.get('status','proposed')
            if status not in ('confirmed','proposed'):raise ValidationError('status: confirmed или proposed.')
            # An exported active entry and an older proposal may coexist.
            marker=(uid,status)
            if marker in seen or (status=='confirmed' and any(k[0]==uid and k[1]=='confirmed' for k in seen)):
                raise ValidationError(f'Повтор ID в {kind}: {uid}')
            seen.add(marker)
            if kind=='release_links':
                if uid not in existing[kind]:raise ValidationError('Неизвестный ID релиза: '+uid)
                if 'source_ref' in entry:
                    ref=entry['source_ref']
                    if not isinstance(ref,dict):raise ValidationError('Некорректный source_ref.')
                    linked=db.conn.execute('SELECT g.uid FROM catalog_rows c JOIN games g ON g.id=c.game_id WHERE c.pack_uid=? AND c.source_key=?',(ref.get('pack_uid'),ref.get('source_key'))).fetchone()
                    if not linked or linked[0]!=uid:raise ValidationError('uid и source_ref указывают на разные релизы.')
                if 'work_uid' not in entry:raise ValidationError('Для привязки нужен work_uid; null отделяет релиз.')
                if entry['work_uid'] is not None:text_id(entry['work_uid'])
                if entry.get('version_kind','') not in VERSION_KINDS:raise ValidationError('Неизвестный тип версии.')
            else:
                if 'title' in entry and (not isinstance(entry['title'],str) or not entry['title'].strip() or len(entry['title'])>2000):
                    raise ValidationError('Название обязательно, до 2000 символов.')
                if uid not in existing[kind] and not entry.get('title'):raise ValidationError('Для новой записи нужно название.')
                if 'sort_order' in entry and (type(entry['sort_order']) is not int or abs(entry['sort_order'])>2**31):
                    raise ValidationError('Порядок должен быть целым числом.')
                if 'sources' in entry and (not isinstance(entry['sources'],list) or any(not isinstance(x,str) for x in entry['sources'])):
                    raise ValidationError('sources должен быть массивом строк.')
                if kind=='works':
                    if entry.get('series_uid') is not None:text_id(entry['series_uid'])
                    if 'is_compilation' in entry and type(entry['is_compilation']) is not bool:raise ValidationError('is_compilation: true или false.')
                    if 'contains' in entry:
                        if not isinstance(entry['contains'],list):raise ValidationError('contains должен быть массивом ID.')
                        for child in entry['contains']:text_id(child)
                        if len(set(entry['contains']))!=len(entry['contains']):raise ValidationError('Повтор игры в составе сборника.')
            old=existing[kind].get(uid)
            fields={'series':('title','sort_order','sources'),'works':('title','series_uid','sort_order','is_compilation','contains','sources'),
                    'release_links':('work_uid','version_kind')}[kind]
            updates={k:v for k,v in entry.items() if k in fields}
            if kind=='release_links' and updates.get('work_uid') is None and old and old['work_uid']==detached_uid(uid):
                updates['work_uid']=old['work_uid']
            if status=='proposed':action='Предложение';report.proposed+=1
            elif old and old.get('locked') and not manual:action='Защищено';report.protected+=1
            elif old and all(old.get(k)==v for k,v in updates.items()) and not manual:action='Без изменений'
            else:
                action='Применить';report.changed+=1
                value={**(old or {}),**updates,'uid':uid}
                if kind!='release_links':
                    value.setdefault('sort_order',0);value.setdefault('sources',[])
                if kind=='works':
                    value.setdefault('series_uid',None);value.setdefault('is_compilation',False);value.setdefault('contains',[])
                effective[kind][uid]=value
            operations.append((kind,entry,action))
            before={k:old.get(k) for k in updates} if old else None
            report.details.append(dict(kind=kind,id=uid,title=entry.get('title',old.get('title','') if old else ''),action=action,
                                       before=json_text(before),after=json_text(updates)))
    declared={kind:set(existing[kind]) | {entry['uid'] for k,entry,_ in operations if k==kind} for kind in KINDS}
    for kind,entry,_ in operations:
        if kind=='works':
            if entry.get('series_uid') is not None and entry['series_uid'] not in declared['series']:
                raise ValidationError('Неизвестная серия: '+entry['series_uid'])
            if any(child not in declared['works'] for child in entry.get('contains',[])):
                raise ValidationError('Неизвестная игра в составе сборника.')
        if kind=='release_links' and entry.get('work_uid') is not None and entry['work_uid'] not in declared['works']:
            raise ValidationError('Неизвестная игра в привязке релиза.')
    for work in effective['works'].values():
        if work.get('series_uid') is not None and work['series_uid'] not in effective['series']:
            raise ValidationError('Неизвестная или неподтверждённая серия: '+work['series_uid'])
        for child in work.get('contains',[]):
            if child not in effective['works']:raise ValidationError('Неизвестная игра в составе: '+child)
        if work.get('contains') and not work.get('is_compilation'):raise ValidationError('Состав можно задать только сборнику.')
    for link in effective['release_links'].values():
        if link['work_uid'] is not None and link['work_uid'] not in effective['works']:
            raise ValidationError('Неизвестная или неподтверждённая игра: '+link['work_uid'])
    validate_cycles({k:v.get('contains',[]) for k,v in effective['works'].items()})
    return operations,effective,report


def apply_dictionary(db,document,*,manual=False,blob=None,filename='manual_dictionary.json',progress=None,cancelled=None):
    operations,effective,report=plan_dictionary(db,document,manual,cancelled)
    check_cancel(cancelled)
    blob=blob or json.dumps(document,ensure_ascii=False,indent=2).encode('utf-8')
    sha=hashlib.sha256(blob).hexdigest()
    report.backup=str(db.backup(automatic=True,label='dictionary'))
    report.source_archive=archive_source(db,blob,sha,'dictionaries','.json')
    with db.transaction():
        apply_dictionary_rows(db,operations,effective,report,sha,filename,manual,progress,cancelled)
    return report


def apply_dictionary_rows(db,operations,effective,report,sha,filename,manual=False,progress=None,cancelled=None):
    """Shared by standalone dictionary imports and the atomic agent handoff."""
    iid=db.conn.execute('INSERT INTO imports(source,filename,imported_at,sha256,options_json) VALUES(?,?,?,?,?)',
        ('dictionary',filename,now(),sha,json_text({'manual':manual}))).lastrowid
    report.import_id=iid
    for pos,(kind,entry,action) in enumerate(operations,1):
        check_cancel(cancelled)
        uid=entry['uid']
        if action=='Предложение':
            db.conn.execute('INSERT INTO dictionary_proposals VALUES(?,?,?,?) ON CONFLICT(kind,uid) DO UPDATE SET payload_json=excluded.payload_json,import_id=excluded.import_id',(kind,uid,json_text(entry),iid));continue
        if action!='Применить':continue
        value=effective[kind][uid]
        if kind=='series':
            db.conn.execute('INSERT INTO series(uid,title,norm_title,sort_order,sources_json,locked) VALUES(?,?,?,?,?,?) ON CONFLICT(uid) DO UPDATE SET title=excluded.title,norm_title=excluded.norm_title,sort_order=excluded.sort_order,sources_json=excluded.sources_json,locked=excluded.locked',
                (uid,value['title'],norm(value['title']),value['sort_order'],json_text(value['sources']),int(manual)))
        elif kind=='works':
            db.conn.execute('''INSERT INTO works(uid,title,norm_title,created_at,updated_at,series_uid,sort_order,is_compilation,sources_json,locked)
                VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(uid) DO UPDATE SET title=excluded.title,norm_title=excluded.norm_title,
                updated_at=excluded.updated_at,series_uid=excluded.series_uid,sort_order=excluded.sort_order,
                is_compilation=excluded.is_compilation,sources_json=excluded.sources_json,locked=excluded.locked''',
                (uid,value['title'],norm(value['title']),now(),now(),value['series_uid'],value['sort_order'],int(value['is_compilation']),json_text(value['sources']),int(manual)))
        else:
            wid=db.conn.execute('SELECT id FROM works WHERE uid=?',(value['work_uid'],)).fetchone() if value['work_uid'] else None
            if wid:wid=wid[0]
            else:
                title=db.conn.execute('SELECT title FROM games WHERE uid=?',(uid,)).fetchone()[0]
                detached=detached_uid(uid)
                db.conn.execute('INSERT INTO works(uid,title,norm_title,created_at,updated_at,locked) VALUES(?,?,?,?,?,?) ON CONFLICT(uid) DO NOTHING',(detached,title,norm(title),now(),now(),int(manual)))
                wid=db.conn.execute('SELECT id FROM works WHERE uid=?',(detached,)).fetchone()[0]
            db.conn.execute('UPDATE games SET work_id=?,version_kind=?,grouping_locked=?,updated_at=? WHERE uid=?',
                (wid,value.get('version_kind',''),int(manual),now(),uid))
        db.conn.execute('DELETE FROM dictionary_proposals WHERE kind=? AND uid=?',(kind,uid))
        if progress:progress(pos,len(operations))
    # All works exist before writing composition edges (forward references are legal).
    ids={r['uid']:r['id'] for r in db.conn.execute('SELECT id,uid FROM works')}
    for kind,entry,action in operations:
        if kind=='works' and action=='Применить':
            uid=entry['uid'];db.conn.execute('DELETE FROM work_contents WHERE compilation_id=?',(ids[uid],))
            db.conn.executemany('INSERT INTO work_contents VALUES(?,?)',[(ids[uid],ids[c]) for c in effective['works'][uid]['contains']])
    check_cancel(cancelled)
    db.conn.execute('UPDATE imports SET rows_read=?,rows_created=?,report_json=? WHERE id=?',(len(operations),report.changed,json_text(asdict(report)),iid))


def import_dictionary(db,path,progress=None,cancelled=None,expected_sha=None):
    document,blob=read_dictionary(path)
    if expected_sha and hashlib.sha256(blob).hexdigest()!=expected_sha:
        raise ValidationError('Словарь изменился после просмотра. Откройте просмотр заново.')
    return apply_dictionary(db,document,blob=blob,filename=Path(path).name,progress=progress,cancelled=cancelled)
