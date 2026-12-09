"""Deterministic serialization and read-only source access."""
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import sqlite3


def digest(value):
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def file_hash(path):
    result = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(4*1024*1024), b''): result.update(block)
    return result.hexdigest()


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def write(path, value):
    path = Path(path);path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name+'.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2)+'\n', encoding='utf-8', newline='\n')
    temporary.replace(path)


@contextmanager
def source_connection(path):
    connection = sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro', uri=True)
    connection.row_factory = sqlite3.Row
    try: yield connection
    finally: connection.close()


def save_vectors(path, vectors):
    import numpy as np
    path = Path(path);temporary = path.with_name(path.name+'.tmp')
    with temporary.open('wb') as stream: np.savez_compressed(stream, **vectors)
    temporary.replace(path)


def load_vectors(path):
    import numpy as np
    if not Path(path).exists(): return {}
    with np.load(path, allow_pickle=False) as data: return {key: data[key] for key in data.files}
