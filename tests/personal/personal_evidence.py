"""Original rows shared by the API and browser checks. Caller owns the read transaction."""

QUERIES = {
    "demo": "SELECT id,body,seal FROM demo ORDER BY id",
    "core_book": "SELECT id,opening,revision,head FROM core_book ORDER BY id",
    "core_journal": "SELECT * FROM core_journal ORDER BY seq",
}


def data_version(db):
    # Only comparable across snapshots on this same connection.
    version, = db.execute("PRAGMA data_version").fetchone()
    if type(version) is not int:
        raise ValueError("MISSING_DATA_VERSION")
    return version
