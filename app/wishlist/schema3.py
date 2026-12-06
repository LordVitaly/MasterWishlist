"""Catalog metadata and stable dictionary identities, schema 3."""
import uuid

TABLES = ('series', 'work_contents', 'catalog_packs', 'catalog_rows',
          'metadata_snapshots', 'price_observations', 'pack_work_groups', 'dictionary_proposals')

DDL = [
    """CREATE TABLE series (
        uid TEXT PRIMARY KEY, title TEXT NOT NULL, norm_title TEXT NOT NULL DEFAULT '', sort_order INTEGER NOT NULL DEFAULT 0,
        sources_json TEXT NOT NULL DEFAULT '[]', locked INTEGER NOT NULL DEFAULT 0 CHECK(locked IN (0,1)))""",
    """CREATE TABLE works_v3 (
        id INTEGER PRIMARY KEY, title TEXT NOT NULL, norm_title TEXT NOT NULL,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        uid TEXT NOT NULL UNIQUE DEFAULT (lower(hex(randomblob(16)))),
        series_uid TEXT REFERENCES series(uid), sort_order INTEGER NOT NULL DEFAULT 0,
        is_compilation INTEGER NOT NULL DEFAULT 0 CHECK(is_compilation IN (0,1)),
        sources_json TEXT NOT NULL DEFAULT '[]', locked INTEGER NOT NULL DEFAULT 0 CHECK(locked IN (0,1)))""",
    "INSERT INTO works_v3(id,title,norm_title,created_at,updated_at) SELECT id,title,norm_title,created_at,updated_at FROM works",
    'DROP TABLE works',
    'ALTER TABLE works_v3 RENAME TO works',
    'CREATE INDEX idx_works_title ON works(norm_title)',
    'CREATE INDEX idx_works_series ON works(series_uid,sort_order)',
    'ALTER TABLE games ADD COLUMN uid TEXT',
    'ALTER TABLE games ADD COLUMN grouping_locked INTEGER NOT NULL DEFAULT 0 CHECK(grouping_locked IN (0,1))',
    'CREATE UNIQUE INDEX idx_games_uid ON games(uid)',
    """CREATE TABLE work_contents (
        compilation_id INTEGER NOT NULL REFERENCES works(id), work_id INTEGER NOT NULL REFERENCES works(id),
        PRIMARY KEY(compilation_id,work_id), CHECK(compilation_id<>work_id))""",
    """CREATE TABLE catalog_packs (
        uid TEXT PRIMARY KEY, title TEXT NOT NULL, last_import_id INTEGER REFERENCES imports(id))""",
    """CREATE TABLE catalog_rows (
        id INTEGER PRIMARY KEY, pack_uid TEXT NOT NULL REFERENCES catalog_packs(uid), source_key TEXT NOT NULL,
        game_id INTEGER REFERENCES games(id) ON DELETE SET NULL,
        status TEXT NOT NULL CHECK(status IN ('linked','pending','ignored')),
        identity_json TEXT NOT NULL DEFAULT '{}', last_seen_import_id INTEGER NOT NULL REFERENCES imports(id),
        current_snapshot_id INTEGER REFERENCES metadata_snapshots(id), latest_snapshot_id INTEGER REFERENCES metadata_snapshots(id),
        UNIQUE(pack_uid,source_key))""",
    'CREATE INDEX idx_catalog_game ON catalog_rows(game_id)',
    """CREATE TABLE metadata_snapshots (
        id INTEGER PRIMARY KEY, row_id INTEGER NOT NULL REFERENCES catalog_rows(id),
        import_id INTEGER NOT NULL REFERENCES imports(id), raw_json TEXT NOT NULL, payload_json TEXT NOT NULL,
        search_text TEXT NOT NULL, created_at TEXT NOT NULL)""",
    'CREATE INDEX idx_snapshots_row ON metadata_snapshots(row_id,id)',
    """CREATE TABLE price_observations (
        id INTEGER PRIMARY KEY, snapshot_id INTEGER NOT NULL REFERENCES metadata_snapshots(id),
        currency TEXT NOT NULL CHECK(currency IN ('JPY','USD')),
        low_minor INTEGER CHECK(low_minor>=0), high_minor INTEGER CHECK(high_minor>=0),
        condition TEXT NOT NULL, offer_type TEXT NOT NULL, source_url TEXT NOT NULL,
        checked_at TEXT NOT NULL, notes TEXT NOT NULL, region TEXT NOT NULL,
        CHECK(low_minor IS NULL OR high_minor IS NULL OR low_minor<=high_minor))""",
    'CREATE INDEX idx_prices_snapshot ON price_observations(snapshot_id,currency)',
    """CREATE TABLE pack_work_groups (
        pack_uid TEXT NOT NULL REFERENCES catalog_packs(uid), group_key TEXT NOT NULL,
        work_id INTEGER NOT NULL REFERENCES works(id), PRIMARY KEY(pack_uid,group_key))""",
    """CREATE TABLE dictionary_proposals (
        kind TEXT NOT NULL, uid TEXT NOT NULL, payload_json TEXT NOT NULL,
        import_id INTEGER NOT NULL REFERENCES imports(id), PRIMARY KEY(kind,uid))""",
]


def migrate(db, *, backup=True):
    if backup:
        db.backup(label='before_schema_3')
    # Rebuilding works removes title uniqueness without modifying dependent IDs.
    db.conn.execute('PRAGMA foreign_keys=OFF')
    try:
        with db.transaction():
            for sql in DDL:
                db.conn.execute(sql)
            for row in db.conn.execute('SELECT id FROM games').fetchall():
                db.conn.execute('UPDATE games SET uid=? WHERE id=?', (uuid.uuid4().hex, row[0]))
            if db.conn.execute('PRAGMA foreign_key_check').fetchone():
                raise ValueError('Нарушены связи базы; миграция отменена.')
            db.conn.execute('PRAGMA user_version=3')
    finally:
        db.conn.execute('PRAGMA foreign_keys=ON')
