"""SQLite persistence. No Qt and no network code in the data layer."""
from __future__ import annotations
import csv
import io
import json
import os
import sqlite3
import uuid
import zipfile
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Iterator
from .domain import (PRIORITIES, AVAILABILITY, CONDITIONS, COST_MODES, ValidationError,
                     game_fields, game_key, merge_notes, now, quantity, json_text, money_edit, norm, split_edition, VERSION_KINDS)

SCHEMA_VERSION = 3
WORK_SCHEMA = """
CREATE TABLE works (
 id INTEGER PRIMARY KEY, title TEXT NOT NULL, norm_title TEXT NOT NULL UNIQUE,
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
"""
WORK_CONSTRAINTS = """
CREATE INDEX idx_games_work ON games(work_id);
CREATE TRIGGER games_work_insert BEFORE INSERT ON games WHEN NEW.work_id IS NULL
BEGIN SELECT RAISE(ABORT, 'work_id is required'); END;
CREATE TRIGGER games_work_update BEFORE UPDATE OF work_id ON games WHEN NEW.work_id IS NULL
BEGIN SELECT RAISE(ABORT, 'work_id is required'); END;
"""
SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
""" + WORK_SCHEMA + """
CREATE TABLE games (
 id INTEGER PRIMARY KEY, title TEXT NOT NULL, platform TEXT NOT NULL,
 work_id INTEGER REFERENCES works(id),
 version_kind TEXT NOT NULL DEFAULT '' CHECK(version_kind IN ('','original','port','remaster','remake','rerelease','other')),
 region TEXT NOT NULL DEFAULT '', edition TEXT NOT NULL DEFAULT '',
 pricecharting_id TEXT, external_key TEXT, notes TEXT NOT NULL DEFAULT '',
 norm_title TEXT NOT NULL, norm_platform TEXT NOT NULL, norm_region TEXT NOT NULL,
 norm_edition TEXT NOT NULL, search_text TEXT NOT NULL,
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX idx_games_pc ON games(pricecharting_id) WHERE pricecharting_id IS NOT NULL;
CREATE INDEX idx_games_match ON games(norm_title,norm_platform,norm_region,norm_edition);
CREATE INDEX idx_games_platform ON games(norm_platform,norm_region);
CREATE TABLE wishlist (
 game_id INTEGER PRIMARY KEY REFERENCES games(id) ON DELETE CASCADE,
 wanted INTEGER NOT NULL DEFAULT 1 CHECK(wanted IN (0,1)),
 priority TEXT NOT NULL DEFAULT 'normal' CHECK(priority IN ('core','high','normal','opportunity')),
 availability_status TEXT NOT NULL DEFAULT 'no_rush' CHECK(availability_status IN ('active','no_rush','too_expensive','grail','not_pursuing')),
 max_comfort_price_cents INTEGER CHECK(max_comfort_price_cents >= 0), notes TEXT NOT NULL DEFAULT ''
);
CREATE TABLE imports (
 id INTEGER PRIMARY KEY, source TEXT NOT NULL, filename TEXT NOT NULL,
 imported_at TEXT NOT NULL, sha256 TEXT NOT NULL, options_json TEXT NOT NULL,
 rows_read INTEGER NOT NULL DEFAULT 0, rows_matched INTEGER NOT NULL DEFAULT 0,
 rows_created INTEGER NOT NULL DEFAULT 0, rows_review INTEGER NOT NULL DEFAULT 0,
 report_json TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE ownership (
 id INTEGER PRIMARY KEY, game_id INTEGER NOT NULL REFERENCES games(id),
 condition TEXT NOT NULL CHECK(condition IN ('New / Sealed','CIB','Boxed / Incomplete','Loose','Other')),
 quantity INTEGER NOT NULL DEFAULT 1 CHECK(quantity BETWEEN 1 AND 100000),
 cost_basis_cents INTEGER CHECK(cost_basis_cents>=0), market_price_cents INTEGER CHECK(market_price_cents>=0),
 cost_mode TEXT NOT NULL DEFAULT 'per_unit' CHECK(cost_mode IN ('per_unit','total')),
 market_mode TEXT NOT NULL DEFAULT 'per_unit' CHECK(market_mode IN ('per_unit','total')),
 date_purchased TEXT NOT NULL DEFAULT '', date_entered TEXT NOT NULL DEFAULT '',
 source TEXT NOT NULL DEFAULT 'manual', pricecharting_collection_row_id TEXT,
 folder TEXT NOT NULL DEFAULT '', notes TEXT NOT NULL DEFAULT '', local_notes TEXT NOT NULL DEFAULT '',
 condition_notes TEXT NOT NULL DEFAULT '', raw_include_string TEXT NOT NULL DEFAULT '',
 raw_json TEXT NOT NULL DEFAULT '{}', overrides_json TEXT NOT NULL DEFAULT '[]',
 is_active INTEGER NOT NULL DEFAULT 1 CHECK(is_active IN (0,1)),
 price_imported_at TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE INDEX idx_ownership_game ON ownership(game_id,is_active);
CREATE TABLE pc_rows (
 row_key TEXT PRIMARY KEY, ownership_id INTEGER UNIQUE REFERENCES ownership(id),
 raw_id TEXT NOT NULL DEFAULT '', raw_json TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','linked','ignored','superseded')),
 last_seen_import_id INTEGER NOT NULL REFERENCES imports(id),
 missing_ignored INTEGER NOT NULL DEFAULT 0 CHECK(missing_ignored IN (0,1))
);
CREATE INDEX idx_pc_seen ON pc_rows(last_seen_import_id,status);
CREATE TABLE game_aliases (
 id INTEGER PRIMARY KEY, game_id INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
 alias_title TEXT NOT NULL, alias_platform TEXT NOT NULL, alias_region TEXT NOT NULL DEFAULT '',
 alias_edition TEXT NOT NULL DEFAULT '', norm_title TEXT NOT NULL, norm_platform TEXT NOT NULL,
 norm_region TEXT NOT NULL, norm_edition TEXT NOT NULL, source TEXT NOT NULL,
 UNIQUE(game_id,norm_title,norm_platform,norm_region,norm_edition)
);
CREATE INDEX idx_alias_match ON game_aliases(norm_title,norm_platform,norm_region,norm_edition);
CREATE TABLE reviews (
 id INTEGER PRIMARY KEY, source TEXT NOT NULL, row_key TEXT NOT NULL,
 raw_json TEXT NOT NULL, payload_json TEXT NOT NULL, reason TEXT NOT NULL,
 candidates_json TEXT NOT NULL DEFAULT '[]', status TEXT NOT NULL DEFAULT 'open',
 import_id INTEGER NOT NULL REFERENCES imports(id), resolution_json TEXT,
 created_at TEXT NOT NULL, resolved_at TEXT,
 UNIQUE(source,row_key)
);
CREATE INDEX idx_review_status ON reviews(status,source);
""" + WORK_CONSTRAINTS

# One aggregate per query, NOT one ownership query per displayed cell.
BASE_QUERY = """
WITH owned AS (
 SELECT game_id, SUM(quantity) AS qty, COUNT(*) AS own_rows,
 GROUP_CONCAT(DISTINCT condition) AS conditions,
 SUM(CASE WHEN cost_basis_cents IS NOT NULL THEN cost_basis_cents * CASE cost_mode WHEN 'per_unit' THEN quantity ELSE 1 END END) AS cost_total,
 MIN(CASE WHEN cost_mode='per_unit' THEN cost_basis_cents ELSE NULL END) AS cost_min,
 SUM(cost_basis_cents IS NULL) AS cost_unknown,
 SUM(CASE WHEN market_price_cents IS NOT NULL THEN market_price_cents * CASE market_mode WHEN 'per_unit' THEN quantity ELSE 1 END END) AS market_total,
 SUM(market_price_cents IS NULL) AS market_unknown,
 MAX(price_imported_at) AS price_imported_at
 FROM ownership WHERE is_active=1 GROUP BY game_id
)
SELECT g.*, t.title AS canonical_title, t.norm_title AS canonical_sort, t.uid AS work_uid, t.series_uid, t.sort_order AS work_order,
 t.is_compilation, s.title AS series_title, s.sort_order AS series_order,
 COALESCE(w.wanted,0) AS wanted, COALESCE(w.priority,'normal') AS priority,
 COALESCE(w.availability_status,'no_rush') AS availability_status,
 w.max_comfort_price_cents, COALESCE(w.notes,'') AS wishlist_notes,
 COALESCE(o.qty,0) AS qty, COALESCE(o.own_rows,0) AS own_rows,
 COALESCE(o.conditions,'') AS conditions, o.cost_total,o.cost_min,
 COALESCE(o.cost_unknown,0) AS cost_unknown, o.market_total,
 COALESCE(o.market_unknown,0) AS market_unknown, o.price_imported_at
FROM games g JOIN works t ON t.id=g.work_id LEFT JOIN series s ON s.uid=t.series_uid LEFT JOIN wishlist w ON w.game_id=g.id LEFT JOIN owned o ON o.game_id=g.id
"""

EDITABLE_OWN_FIELDS = ('condition','quantity','cost_basis_cents','market_price_cents','cost_mode','market_mode',
                       'date_purchased','date_entered','folder','notes','local_notes','condition_notes','is_active')

class Database:
    def __init__(self, path: str | Path):
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.path), timeout=15, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute('PRAGMA foreign_keys=ON')
        self.conn.execute('PRAGMA busy_timeout=15000')
        version = self.conn.execute('PRAGMA user_version').fetchone()[0]
        original_version = version
        if version > SCHEMA_VERSION:
            self.conn.close()
            raise ValidationError('Эта база создана более новой версией программы. Не открывайте её старой версией.')
        if version == 0:
            tables = self.conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall()
            if tables:
                self.conn.close()
                raise ValidationError('Неизвестная структура базы. Файл оставлен без изменений.')
            try:
                self.conn.executescript('BEGIN IMMEDIATE;\n' + SCHEMA + '\nPRAGMA user_version=2;\nCOMMIT;')
            except Exception:
                if self.conn.in_transaction:
                    self.conn.rollback()
                self.conn.close()
                raise
        if version == 0:version = 2
        if version == 1:
            try:
                self.backup(label='before_schema_2')
                self.conn.executescript('BEGIN IMMEDIATE;\n' + WORK_SCHEMA + """
ALTER TABLE games ADD COLUMN work_id INTEGER REFERENCES works(id);
ALTER TABLE games ADD COLUMN version_kind TEXT NOT NULL DEFAULT ''
 CHECK(version_kind IN ('','original','port','remaster','remake','rerelease','other'));
""")
                for row in self.conn.execute('SELECT id,title,edition FROM games ORDER BY id').fetchall():
                    title = split_edition(row['title'],row['edition'])[0]
                    wid = self._work_id(title)
                    self.conn.execute('UPDATE games SET work_id=? WHERE id=?',(wid,row['id']))
                # executescript would commit the migration early; execute each DDL separately.
                self.conn.execute('CREATE INDEX idx_games_work ON games(work_id)')
                for event in ('INSERT','UPDATE OF work_id'):
                    name = 'insert' if event=='INSERT' else 'update'
                    self.conn.execute(f"CREATE TRIGGER games_work_{name} BEFORE {event} ON games WHEN NEW.work_id IS NULL BEGIN SELECT RAISE(ABORT, 'work_id is required'); END")
                if self.conn.execute('PRAGMA foreign_key_check').fetchone():
                    raise ValidationError('Нарушены связи базы; миграция отменена.')
                self.conn.execute('PRAGMA user_version=2')
                self.conn.commit()
            except BaseException:
                self.conn.rollback();self.conn.close();raise
        if version == 1:version = 2
        if version == 2:
            try:
                from .schema3 import migrate
                migrate(self, backup=bool(original_version))
            except BaseException:
                self.conn.close();raise
        self.conn.execute('PRAGMA journal_mode=WAL')
        self.conn.execute('PRAGMA synchronous=FULL')

    def close(self):
        try:
            self.conn.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        except sqlite3.Error:
            pass
        self.conn.close()

    @contextmanager
    def transaction(self) -> Iterator[None]:
        if self.conn.in_transaction:
            raise RuntimeError('Nested transactions are not allowed')
        self.conn.execute('BEGIN IMMEDIATE')
        try:
            yield
            self.conn.commit()
        except BaseException:
            self.conn.rollback()
            raise

    def settings(self, key: str, default=None):
        row = self.conn.execute('SELECT value FROM settings WHERE key=?',(key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set_setting(self, key: str, value):
        self.conn.execute('INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',(key,json_text(value)))

    def backup(self, *, automatic: bool = False, label: str = '') -> Path:
        if self.conn.in_transaction:
            raise RuntimeError('Create backup before starting transaction')
        folder = self.path.parent / 'backups'
        folder.mkdir(exist_ok=True)
        name = ('auto_' if automatic else 'manual_') + datetime.now().strftime('%Y%m%d_%H%M%S_%f') + (('_'+label) if label else '') + '.db'
        destination = folder / name
        temp = destination.with_suffix('.tmp')
        target = sqlite3.connect(str(temp))
        try:
            self.conn.backup(target)
            if target.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                raise ValidationError('Не удалось проверить резервную копию.')
        except BaseException:
            target.close()
            temp.unlink(missing_ok=True)
            raise
        target.close()
        os.replace(temp,destination)
        if automatic:
            for old in sorted(folder.glob('auto_*.db'), reverse=True)[20:]:
                try:
                    old.unlink()
                except OSError:
                    pass
        return destination

    def game(self, game_id: int) -> dict:
        row = self.conn.execute(BASE_QUERY+' WHERE g.id=?',(game_id,)).fetchone()
        if row is None:
            raise ValidationError('Релиз больше не существует.')
        from .metadata import enrich_rows
        return enrich_rows(self,[dict(row)])[0]

    def works(self) -> list[dict]:
        return [dict(r) for r in self.conn.execute('SELECT * FROM works ORDER BY norm_title')]

    def _work_id(self, title: str) -> int:
        title = str(title or '').strip()
        if not title or len(title)>2000:
            raise ValidationError('Общее название обязательно и не должно превышать 2000 символов.')
        matches = self.conn.execute('SELECT id FROM works WHERE norm_title=?',(norm(title),)).fetchall()
        if len(matches)>1:
            raise ValidationError('Несколько игр с таким названием. Выберите игру по ID в справочнике связей.')
        if matches:return matches[0][0]
        return self.conn.execute('INSERT INTO works(title,norm_title,created_at,updated_at) VALUES(?,?,?,?)',
                                 (title,norm(title),now(),now())).lastrowid

    def group_games(self, ids: list[int], canonical_title: str):
        """Move releases only. Copies, aliases, import decisions and wishlist remain attached."""
        if not ids:
            return
        with self.transaction():
            wid = self._work_id(canonical_title)
            for gid in set(ids):
                if not self.conn.execute('UPDATE games SET work_id=?,grouping_locked=1,updated_at=? WHERE id=?',(wid,now(),gid)).rowcount:
                    raise ValidationError('Релиз больше не существует.')
            self._clean_works()

    def rename_work(self, work_id: int, title: str):
        title = str(title or '').strip()
        if not title or len(title)>2000:
            raise ValidationError('Введите общее название длиной до 2000 символов.')
        with self.transaction():
            try:
                if not self.conn.execute('UPDATE works SET title=?,norm_title=?,locked=1,updated_at=? WHERE id=?',(title,norm(title),now(),work_id)).rowcount:
                    raise ValidationError('Группа больше не существует.')
            except sqlite3.IntegrityError as exc:
                raise ValidationError('Такое общее название уже есть. Используйте объединение версий.') from exc

    def _clean_works(self):
        # Dictionary identities may be referenced even without physical releases.
        pass

    def _version_fields(self, data: dict, old: dict | None = None) -> dict:
        old = old or {}
        kind = data.get('version_kind',old.get('version_kind','')) or ''
        if kind not in VERSION_KINDS:
            raise ValidationError('Неизвестный тип версии.')
        title = str(data.get('canonical_title') or '').strip()
        wid = data.get('work_id')
        if wid is not None:
            if not self.conn.execute('SELECT 1 FROM works WHERE id=?',(wid,)).fetchone():
                raise ValidationError('Общая игра больше не существует.')
        elif title and old.get('canonical_title')==title:wid=old.get('work_id')
        else:wid = self._work_id(title) if title else old.get('work_id')
        if wid is None:
            wid = self._work_id(split_edition(data['title'],data.get('edition',''))[0])
        return {'work_id':wid,'version_kind':kind}

    def _insert_game(self, data: dict, *, allow_duplicate=False) -> int:
        fields = game_fields(data)
        if not allow_duplicate:
            hit = self.conn.execute('SELECT id FROM games WHERE norm_title=? AND norm_platform=? AND norm_region=? AND norm_edition=?',game_key(fields)).fetchone()
            if hit:
                raise ValidationError(f'Такой релиз уже есть (ID {hit[0]}). Найдите его и добавьте экземпляр, а не новую игру.')
        fields.update(created_at=now(),updated_at=now(),uid=uuid.uuid4().hex)
        fields.update(self._version_fields(data))
        names = ','.join(fields)
        try:
            return self.conn.execute(f'INSERT INTO games({names}) VALUES({",".join("?" for _ in fields)})',tuple(fields.values())).lastrowid
        except sqlite3.IntegrityError as exc:
            raise ValidationError('Этот PriceCharting ID уже принадлежит другому релизу.') from exc

    def save_game(self, data: dict, wish: dict, game_id: int | None = None) -> int:
        with self.transaction():
            if game_id is None:
                game_id = self._insert_game(data)
            else:
                old = self.game(game_id)
                fields = game_fields(data)
                other = self.conn.execute('SELECT id FROM games WHERE norm_title=? AND norm_platform=? AND norm_region=? AND norm_edition=? AND id<>?',(*game_key(fields),game_id)).fetchone()
                if other:
                    raise ValidationError(f'Уже существует такой релиз (ID {other[0]}).')
                fields['updated_at'] = now()
                fields.update(self._version_fields(data,old))
                if fields['work_id']!=old['work_id'] or fields['version_kind']!=old['version_kind']:
                    fields['grouping_locked']=1
                try:
                    self.conn.execute('UPDATE games SET '+','.join(k+'=?' for k in fields)+' WHERE id=?',(*fields.values(),game_id))
                except sqlite3.IntegrityError as exc:
                    raise ValidationError('Этот PriceCharting ID уже занят.') from exc
            self._write_wishlist(game_id,wish)
            self._clean_works()
        return game_id

    def _write_wishlist(self, game_id: int, wish: dict):
        priority = wish.get('priority') or 'normal'
        status = wish.get('availability_status') or 'no_rush'
        comfort = wish.get('max_comfort_price_cents')
        if priority not in PRIORITIES or status not in AVAILABILITY:
            raise ValidationError('Неизвестный приоритет или статус вишлиста.')
        if comfort is not None and (not isinstance(comfort,int) or comfort<0 or comfort>10**12):
            raise ValidationError('Некорректная комфортная цена.')
        values = (game_id,int(bool(wish.get('wanted',1))),priority,status,comfort,str(wish.get('notes') or ''))
        self.conn.execute('''INSERT INTO wishlist(game_id,wanted,priority,availability_status,max_comfort_price_cents,notes)
         VALUES(?,?,?,?,?,?) ON CONFLICT(game_id) DO UPDATE SET wanted=excluded.wanted,priority=excluded.priority,
         availability_status=excluded.availability_status,max_comfort_price_cents=excluded.max_comfort_price_cents,notes=excluded.notes''',values)

    def _import_wishlist(self, game_id: int, wish: dict) -> bool:
        """Fill only absent data; nonempty user choices always win. Return conflict flag."""
        existing = self.conn.execute('SELECT * FROM wishlist WHERE game_id=?',(game_id,)).fetchone()
        if not existing:
            self._write_wishlist(game_id,wish)
            return False
        merged = dict(existing)
        conflicts = False
        merged['wanted'] = 1
        for field in ('priority','availability_status','max_comfort_price_cents'):
            value = wish.get(field)
            if value is not None and value != '' and value != existing[field]:
                if existing[field] is None or existing[field] == '':
                    merged[field] = value
                else:
                    conflicts = True
        merged['notes'] = merge_notes(existing['notes'],wish.get('notes'))
        self._write_wishlist(game_id,merged)
        return conflicts

    def _merge_game_details(self, game_id: int, incoming: dict):
        old=dict(self.conn.execute('SELECT * FROM games WHERE id=?',(game_id,)).fetchone())
        merged=merge_notes(old['notes'],incoming.get('notes'))
        external=old['external_key'] or incoming.get('external_key')
        if merged!=old['notes'] or external!=old['external_key']:
            fields=game_fields({**old,'notes':merged})
            self.conn.execute('UPDATE games SET notes=?,external_key=?,search_text=?,updated_at=? WHERE id=?',
                              (merged,external,fields['search_text'],now(),game_id))

    def batch_wishlist(self, ids: list[int], field: str, value):
        if field not in ('wanted','priority','availability_status'):
            raise ValidationError('Неизвестное поле.')
        with self.transaction():
            for gid in ids:
                row = self.conn.execute('SELECT * FROM wishlist WHERE game_id=?',(gid,)).fetchone()
                wish = dict(row) if row else {'wanted':0}
                wish[field] = value
                if field != 'wanted':
                    wish['wanted'] = 1
                self._write_wishlist(gid,wish)

    def ownerships(self, game_id: int) -> list[dict]:
        return [dict(r) for r in self.conn.execute('SELECT * FROM ownership WHERE game_id=? ORDER BY is_active DESC,id',(game_id,))]

    def ownership(self, oid: int) -> dict:
        row = self.conn.execute('SELECT * FROM ownership WHERE id=?',(oid,)).fetchone()
        if not row:
            raise ValidationError('Экземпляр не найден.')
        return dict(row)

    def _validate_ownership(self, values: dict):
        if values.get('condition','Other') not in CONDITIONS:
            raise ValidationError('Неизвестное состояние.')
        values['quantity'] = quantity(values.get('quantity',1))
        for k in ('cost_basis_cents','market_price_cents'):
            v = values.get(k)
            if v is not None and (not isinstance(v,int) or v<0 or v>10**12):
                raise ValidationError('Цена должна быть целым неотрицательным числом центов.')
        for k in ('cost_mode','market_mode'):
            if values.get(k,'per_unit') not in COST_MODES:
                raise ValidationError('Неизвестный способ расчёта цены.')

    def _insert_ownership(self, game_id: int, values: dict, source='manual', raw: dict | None = None, row_id: str | None = None) -> int:
        data = {k:values[k] for k in EDITABLE_OWN_FIELDS if k in values}
        data.setdefault('condition','Other')
        self._validate_ownership(data)
        data.update(game_id=game_id,source=source,created_at=now(),updated_at=now())
        if raw is not None:
            data.update(raw_json=json_text(raw),raw_include_string=raw.get('include-string',''),
                        pricecharting_collection_row_id=row_id,price_imported_at=now())
        # A manually entered purchase keeps its manually entered fields even when explicitly linked later.
        if source == 'manual':
            data['overrides_json'] = json_text([k for k in EDITABLE_OWN_FIELDS if k != 'market_price_cents'])
        return self.conn.execute('INSERT INTO ownership('+','.join(data)+') VALUES('+','.join('?' for _ in data)+')',tuple(data.values())).lastrowid

    def add_ownership(self, game_id: int, values: dict) -> int:
        with self.transaction():
            return self._insert_ownership(game_id,values)

    def update_ownership(self, oid: int, values: dict):
        old = self.ownership(oid)
        data = {k:values[k] for k in EDITABLE_OWN_FIELDS if k in values}
        self._validate_ownership({**old,**data})
        locks = set(json.loads(old['overrides_json']))
        locks.update(k for k in data if data[k] != old[k] and k != 'local_notes')
        data.update(overrides_json=json_text(sorted(locks)),updated_at=now())
        with self.transaction():
            self.conn.execute('UPDATE ownership SET '+','.join(k+'=?' for k in data)+' WHERE id=?',(*data.values(),oid))

    def set_active(self, oid: int, active: bool):
        self.update_ownership(oid,{'is_active':int(active)})

    def _update_imported_ownership(self, oid: int, values: dict, raw: dict, row_id=None) -> int:
        old = self.ownership(oid)
        locks = set(json.loads(old['overrides_json']))
        # Never reactivate an archived copy as a side effect of an import.
        data = {k:v for k,v in values.items() if k in EDITABLE_OWN_FIELDS and k not in locks and k != 'is_active'}
        changed_price = int('market_price_cents' in data and data['market_price_cents'] != old['market_price_cents'])
        self._validate_ownership({**old,**data})
        data.update(raw_json=json_text(raw),raw_include_string=raw.get('include-string',''),
                    pricecharting_collection_row_id=row_id,price_imported_at=now(),updated_at=now())
        self.conn.execute('UPDATE ownership SET '+','.join(k+'=?' for k in data)+' WHERE id=?',(*data.values(),oid))
        return changed_price

    def alias(self, game_id: int, fields: dict, source='manual'):
        fields = game_fields(fields)
        self.conn.execute('''INSERT OR IGNORE INTO game_aliases(game_id,alias_title,alias_platform,alias_region,alias_edition,
         norm_title,norm_platform,norm_region,norm_edition,source) VALUES(?,?,?,?,?,?,?,?,?,?)''',
         (game_id,fields['title'],fields['platform'],fields['region'],fields['edition'],*game_key(fields),source))

    def attach_product_id(self, game_id: int, pid: str | None):
        if not pid:
            return
        old = self.conn.execute('SELECT pricecharting_id FROM games WHERE id=?',(game_id,)).fetchone()[0]
        if old and old != pid:
            raise ValidationError('У выбранного релиза другой PriceCharting ID. Создайте отдельный релиз или исправьте ID вручную.')
        if not old:
            try:
                self.conn.execute('UPDATE games SET pricecharting_id=?,updated_at=? WHERE id=?',(pid,now(),game_id))
            except sqlite3.IntegrityError as exc:
                raise ValidationError('Этот PriceCharting ID уже связан с другим релизом.') from exc

    def query_games(self, *, search='', scope='all', platform='', region='', sort='title', descending=False, pack='') -> list[dict]:
        from .domain import norm
        clauses,params = [],[]
        if search.strip():
            for part in norm(search).split():
                clauses.append("(instr(g.search_text,?)>0 OR instr(lower(COALESCE(w.notes,'')),?)>0 OR instr(t.norm_title,?)>0 OR instr(COALESCE(s.norm_title,''),?)>0 OR EXISTS (SELECT 1 FROM catalog_rows cr JOIN metadata_snapshots ms ON ms.id=cr.current_snapshot_id WHERE cr.game_id=g.id AND instr(ms.search_text,?)>0))")
                params.extend([part]*5)
        scopes = {'wishlist':'COALESCE(w.wanted,0)=1','owned':'COALESCE(o.qty,0)>0',
          'not_owned':'COALESCE(w.wanted,0)=1 AND COALESCE(o.qty,0)=0',
          'core':"w.wanted=1 AND w.priority='core'",'high':"w.wanted=1 AND w.priority='high'",
          'grail':"w.wanted=1 AND w.availability_status='grail'",'not_pursuing':"w.wanted=1 AND w.availability_status='not_pursuing'",
          'duplicates':'COALESCE(o.qty,0)>1'}
        if scope in scopes:
            clauses.append(scopes[scope])
        if pack:
            clauses.append('EXISTS (SELECT 1 FROM catalog_rows cr WHERE cr.game_id=g.id AND cr.pack_uid=?)');params.append(pack)
        if platform:
            clauses.append('g.platform=?');params.append(platform)
        if region:
            clauses.append('g.region=?');params.append('' if region=='__UNKNOWN__' else region)
        sorts={'owned':'qty','title':'g.norm_title','platform':'g.norm_platform','region':'g.norm_region','edition':'g.norm_edition',
               'priority':"CASE w.priority WHEN 'core' THEN 0 WHEN 'high' THEN 1 WHEN 'normal' THEN 2 ELSE 3 END",
               'availability_status':'w.availability_status','conditions':'o.conditions','qty':'qty',
               'cost_total':'o.cost_total','cost_min':'o.cost_min','market_total':'o.market_total','notes':'g.notes',
               'max_comfort_price_cents':'w.max_comfort_price_cents','wanted':'wanted'}
        order=sorts.get(sort,'g.norm_title')
        query=BASE_QUERY+(' WHERE '+' AND '.join(clauses) if clauses else '')+f' ORDER BY {order} '+('DESC' if descending else 'ASC')+',g.id'
        from .metadata import enrich_rows
        rows=enrich_rows(self,[dict(r) for r in self.conn.execute(query,params)])
        if sort in ('jp_price','extra_info'):
            rows.sort(key=lambda r:(r.get(sort+'_sort') is None,r.get(sort+'_sort') or 0,r['id']),reverse=descending)
        return rows

    def stats(self) -> dict:
        return dict(self.conn.execute('''SELECT COUNT(*) AS releases,
         SUM(wanted) AS wishlist,SUM(wanted=1 AND qty>0) AS owned,
         SUM(wanted=1 AND priority='core') AS core_total,
         SUM(wanted=1 AND priority='core' AND qty>0) AS core_owned,
         SUM(wanted=1 AND availability_status='grail') AS grails,
         SUM(qty) AS copies, SUM(qty>0) AS owned_releases,
         SUM(CASE WHEN wanted=1 THEN cost_total END) AS wishlist_cost,
         SUM(CASE WHEN wanted=1 THEN market_total END) AS wishlist_market
         FROM ('''+BASE_QUERY+')').fetchone())

    def filter_values(self) -> tuple[list[str],list[str]]:
        return ([r[0] for r in self.conn.execute('SELECT DISTINCT platform FROM games ORDER BY platform')],
                [r[0] for r in self.conn.execute("SELECT DISTINCT region FROM games WHERE region<>'' ORDER BY region")])

    def reviews(self) -> list[dict]:
        return [dict(r) for r in self.conn.execute("SELECT * FROM reviews WHERE status='open' ORDER BY id")]

    def missing(self) -> list[dict]:
        return [dict(r) for r in self.conn.execute('''SELECT p.row_key,o.id AS ownership_id,g.title,g.platform,g.region,
          o.condition,o.quantity,o.source,p.last_seen_import_id
          FROM pc_rows p JOIN ownership o ON o.id=p.ownership_id JOIN games g ON g.id=o.game_id
          WHERE p.status='linked' AND p.missing_ignored=0 AND o.is_active=1
          AND p.last_seen_import_id < COALESCE((SELECT MAX(id) FROM imports WHERE source='pricecharting'),0)
          ORDER BY g.title''')]

    def dismiss_missing(self, row_keys: list[str], *, deactivate=False):
        with self.transaction():
            for key in row_keys:
                row=self.conn.execute('SELECT ownership_id FROM pc_rows WHERE row_key=?',(key,)).fetchone()
                if row and deactivate:
                    old=self.ownership(row[0]);locks=set(json.loads(old['overrides_json']));locks.add('is_active')
                    self.conn.execute('UPDATE ownership SET is_active=0,overrides_json=?,updated_at=? WHERE id=?',(json_text(sorted(locks)),now(),row[0]))
                self.conn.execute('UPDATE pc_rows SET missing_ignored=1 WHERE row_key=?',(key,))

    def history(self) -> list[dict]:
        return [dict(r) for r in self.conn.execute('SELECT * FROM imports ORDER BY id DESC LIMIT 100')]

    def delete_empty_game(self, gid: int):
        with self.transaction():
            if self.conn.execute('SELECT 1 FROM ownership WHERE game_id=?',(gid,)).fetchone():
                raise ValidationError('Релиз с экземплярами не удаляется. Можно убрать его из вишлиста или архивировать экземпляры.')
            self.conn.execute('DELETE FROM games WHERE id=?',(gid,))
            self._clean_works()

    def export_bundle(self, path: str | Path) -> Path:
        """Lossless JSON + per-table CSV + re-importable wishlist CSV, in one consistent snapshot."""
        path=Path(path).resolve()
        if path==self.path or path.suffix.casefold()!='.zip':
            raise ValidationError('Экспорт должен сохраняться в отдельный файл .zip, не в файл базы.')
        tmp=path.with_name(path.name+'.'+uuid.uuid4().hex+'.tmp')
        from .schema3 import TABLES
        names=('works','games','wishlist','ownership','pc_rows','game_aliases','reviews','imports','settings')+TABLES
        self.conn.execute('BEGIN')
        try:
            tables={n:[dict(r) for r in self.conn.execute('SELECT * FROM '+n)] for n in names}
            wishlist_rows=self.conn.execute('''SELECT g.title,g.platform,g.region,g.edition,w.priority,w.availability_status,
              w.max_comfort_price_cents,w.notes,g.pricecharting_id,g.notes AS game_notes,g.external_key,t.title AS canonical_title,g.version_kind
              FROM wishlist w JOIN games g ON g.id=w.game_id JOIN works t ON t.id=g.work_id WHERE w.wanted=1 ORDER BY t.norm_title,g.norm_title''').fetchall()
            with zipfile.ZipFile(tmp,'w',compression=zipfile.ZIP_DEFLATED) as z:
                z.writestr('all_data.json',json.dumps({'schema_version':SCHEMA_VERSION,'exported_at':now(),'tables':tables},ensure_ascii=False,indent=2))
                for name,rows in tables.items():
                    cols=[r[1] for r in self.conn.execute('PRAGMA table_info('+name+')')]
                    buffer=io.StringIO(newline='');writer=csv.DictWriter(buffer,cols);writer.writeheader();writer.writerows(rows)
                    z.writestr('tables/'+name+'.csv',buffer.getvalue().encode('utf-8-sig'))
                buffer=io.StringIO(newline='')
                fields=['title','platform','region','edition','priority','availability_status','max_comfort_price','notes','pricecharting_id','game_notes','external_key','canonical_title','version_kind']
                writer=csv.DictWriter(buffer,fields);writer.writeheader()
                for row in wishlist_rows:
                    d=dict(row);d['max_comfort_price']=money_edit(d.pop('max_comfort_price_cents'));writer.writerow(d)
                z.writestr('master_wishlist.csv',buffer.getvalue().encode('utf-8-sig'))
                z.writestr('READ_ME.txt','UTF-8 CSV + lossless all_data.json. Raw CSV text may contain spreadsheet formulas; import as TEXT in spreadsheet software.\nmaster_wishlist.csv can be imported back into Master Wishlist.\nFull restore: use the SQLite backup, not a CSV round-trip. All amounts in table CSV are integer cents.\n')
            self.conn.commit()
            os.replace(tmp,path)
        except BaseException:
            self.conn.rollback();tmp.unlink(missing_ok=True);raise
        return path
