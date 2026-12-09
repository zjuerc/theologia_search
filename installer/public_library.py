"""Check that installer builds use the approved public library."""
import hashlib
import sqlite3
from contextlib import closing
from pathlib import Path


PUBLIC_KB_SHA256 = '5b2e8ee1b651babb0d331697afbe15cd11687f4f2284a1a3d98d0d420c3fcb8b'
PUBLIC_SQLITE_SHA256 = 'd2c378cc41aa6ae39ce263a84dbd7bd5de749d047af7f487b807de5692c2152f'


def verify_public_library(index):
    uri = Path(index).resolve().as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True)) as con:
        snapshot = con.execute("SELECT value FROM metadata WHERE key='kb_snapshot_sha256'").fetchone()
        if snapshot != (PUBLIC_KB_SHA256,):
            raise ValueError('Installer builds require the approved public library.')
    with Path(index).open('rb') as stream:
        if hashlib.file_digest(stream, 'sha256').hexdigest() != PUBLIC_SQLITE_SHA256:
            raise ValueError('The database does not match the approved public release.')
