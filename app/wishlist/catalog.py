"""Read one consistent catalog snapshot in a worker; never share SQLite connections."""
from .database import Database
from .grouping import tree_groups


def load_catalog(path, options, grouped, cancelled):
    db=Database(path)
    try:
        db.conn.set_progress_handler(lambda:int(cancelled.is_set()),1000)
        db.conn.execute('BEGIN')
        rows=db.query_games(**options)
        stats=db.stats()
        reviews=db.conn.execute("SELECT COUNT(*) FROM reviews WHERE status='open'").fetchone()[0]
        missing=len(db.missing())
        db.conn.commit()
    finally:
        db.conn.set_progress_handler(None,0)
        if db.conn.in_transaction:db.conn.rollback()
        # No WAL checkpoint or writes from a background reader.
        db.conn.close()
    groups=tree_groups(rows,options['sort'],options['descending']) if grouped and not cancelled.is_set() else None
    return rows,groups,stats,reviews,missing
