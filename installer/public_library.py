"""Check that installer builds use the approved public library."""
import hashlib
import sqlite3
from contextlib import closing
from pathlib import Path
from library_pipeline.kb import has_search_only_layout


PUBLIC_KB_SHA256 = '5b2e8ee1b651babb0d331697afbe15cd11687f4f2284a1a3d98d0d420c3fcb8b'
PUBLIC_SQLITE_SHA256 = '96e384524f8bd742257901ca693c5469ca1bd116ee44c23aa06b21e606012171'


def verify_public_library(index):
    uri = Path(index).resolve().as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True)) as con:
        if not has_search_only_layout(con):
            raise ValueError('Installer builds require a search-only SQLite index without auxiliary KB schema.')
        snapshot = con.execute("SELECT value FROM metadata WHERE key='kb_snapshot_sha256'").fetchone()
        if snapshot != (PUBLIC_KB_SHA256,):
            raise ValueError('Installer builds require the approved public library.')
    with Path(index).open('rb') as stream:
        if hashlib.file_digest(stream, 'sha256').hexdigest() != PUBLIC_SQLITE_SHA256:
            raise ValueError('The database does not match the approved public release.')
