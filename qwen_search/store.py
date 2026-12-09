"""Generation-checked vector loading and derived local search caches."""
from __future__ import annotations

import gzip
import json
import os
from pathlib import Path
import sqlite3
import sys
import uuid
import re

import numpy as np

try:
    from ..library_pipeline.embeddings import EmbeddingStore
    from ..library_pipeline.storage import connection, digest, file_hash, read, write
except ImportError:
    from library_pipeline.embeddings import EmbeddingStore
    from library_pipeline.storage import connection, digest, file_hash, read, write
from .runtime import model_contract
from .profiles import contained

ROOT = Path(__file__).resolve().parents[1]
CACHE_ROOT = ROOT / 'generated/qwen_search'


def atomic_bytes(path, data):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    temporary=path.with_name(path.name+'.'+uuid.uuid4().hex+'.tmp')
    with temporary.open('wb') as stream:
        stream.write(data);stream.flush();os.fsync(stream.fileno())
    os.replace(temporary,path)


class SearchStore:
    def __init__(self, index, *, profile=None, staged=None):
        self.index=Path(index).resolve()
        self.profile=profile
        if profile is None:
            self.pointer_path=self.index.parent/'embedding_index.json'
            pointer=read(self.pointer_path)
            self.output=Path(pointer['embedding_dir']).resolve()
            definition=None
        else:
            self.pointer_path=None if staged is not None else profile.active_path
            pointer=profile.active() if staged is None else staged
            if profile.index(pointer)!=self.index:
                raise ValueError('Index does not match the selected search profile')
            self.output=contained(profile.directory, pointer['embedding_dir'])
            definition=profile.embedding.passage_contract
        self.active=pointer
        self.sha=pointer['sqlite_sha256']
        if not isinstance(self.sha,str) or not re.fullmatch('[0-9a-f]{64}',self.sha):
            raise ValueError('Invalid SQLite generation fingerprint')
        if getattr(sys, 'frozen', False):
            from common import USER_DATA_DIR
            self.directory = USER_DATA_DIR / 'semantic-cache' / self.sha
        else:
            self.directory = (profile.directory / 'search_profiles' / 'cache' / self.sha[:32]
                              if profile else CACHE_ROOT / self.sha)
        self.directory.mkdir(parents=True,exist_ok=True)
        verification=self.directory/('verified-'+digest(definition)[:16]+'.json' if definition else 'verified.json')
        self.vectors=EmbeddingStore(self.index,self.output,verification_cache=verification,definition=definition)
        if self.vectors.manifest['sqlite_sha256']!=self.sha:
            self.vectors.close();raise ValueError('SQLite/vector pointer does not match the verified generation')
        self.pointer_identity=self._identity(self.pointer_path) if self.pointer_path else None
        self.metadata=self._metadata()
        ids=tuple(r['evidence_id'] for r in self.metadata)
        if ids!=self.vectors.evidence_ids:
            self.vectors.close();raise ValueError('Search metadata and vector row IDs differ')
        self.matrix=self.vectors.matrix
        self.evidence_ids=ids
        self.positions={eid:i for i,eid in enumerate(ids)}
        self.contract_hash=profile.contract_hash if profile else digest(model_contract())
        self.query_hash=profile.query_hash if profile else self.contract_hash
        self.scoring_hash=profile.scoring_hash if profile else self.contract_hash
        self.cache=sqlite3.connect(self.directory/'scores.sqlite',timeout=60,check_same_thread=False)
        self.cache.execute('PRAGMA journal_mode=WAL')
        self.cache.execute('CREATE TABLE IF NOT EXISTS queries (key TEXT PRIMARY KEY, vector BLOB NOT NULL)')
        self.cache.execute('CREATE TABLE IF NOT EXISTS pairs (key TEXT NOT NULL,evidence_id TEXT NOT NULL,logit REAL NOT NULL,PRIMARY KEY(key,evidence_id))')
        self.cache.commit()

    @staticmethod
    def _identity(path):
        s=Path(path).stat()
        return [s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns]

    def unchanged(self):
        try:
            return (self.pointer_path is None or self._identity(self.pointer_path)==self.pointer_identity) and all(
                self._identity(path)==stamp for path,stamp in self.vectors.identities.items())
        except OSError:
            return False

    def _metadata(self):
        path=self.directory/'metadata.json.gz';proof=self.directory/'metadata_manifest.json'
        if path.exists() and proof.exists():
            m=read(proof)
            if m.get('source')==self.sha and file_hash(path)==m.get('sha256'):
                return json.loads(gzip.decompress(path.read_bytes()))
        with connection(self.index) as con:
            rows=[dict(row) for row in con.execute('SELECT evidence_id,source_id,source_title,author,mentioned_authors_json,mentioned_authors_text,author_period_id,heading,outline_path FROM evidence ORDER BY evidence_id')]
        data=gzip.compress(json.dumps(rows,ensure_ascii=False,separators=(',',':')).encode('utf-8'),mtime=0)
        atomic_bytes(path,data)
        atomic_bytes(proof,json.dumps({'source':self.sha,'sha256':file_hash(path),'rows':len(rows)},sort_keys=True).encode('utf-8'))
        return rows

    def query_key(self, query):
        return digest({'query':query,'contract':self.query_hash})

    def query_vector(self, query, runtime):
        key=self.query_key(query)
        row=self.cache.execute('SELECT vector FROM queries WHERE key=?',(key,)).fetchone()
        if row:
            vector=np.frombuffer(row[0],dtype=np.float32).copy()
            if vector.shape!=(self.matrix.shape[1],) or not np.isfinite(vector).all() or abs(np.linalg.norm(vector)-1)>1e-5:
                raise ValueError('Corrupt query embedding cache')
            return vector,True
        vector=runtime.encode(query)
        if (vector.dtype!=np.float32 or vector.shape!=(self.matrix.shape[1],)
                or not np.isfinite(vector).all() or abs(np.linalg.norm(vector)-1)>1e-5):
            raise ValueError('Invalid query embedding')
        self.cache.execute('INSERT OR REPLACE INTO queries VALUES (?,?)',(key,vector.tobytes()));self.cache.commit()
        return vector,False

    def logits(self, query, rows, runtime):
        key=digest({'query':query,'contract':self.scoring_hash})
        old=dict(self.cache.execute('SELECT evidence_id,logit FROM pairs WHERE key=?',(key,)))
        missing=[row for row in rows if row['evidence_id'] not in old]
        # Save each bounded inference batch so interrupted validation/search resumes.
        for start in range(0,len(missing),32):
            batch=missing[start:start+32]
            values=runtime.score_many([(query,r['verbatim_text']) for r in batch])
            if len(values)!=len(batch) or not np.isfinite(values).all():raise ValueError('Invalid reranker cache values')
            self.cache.executemany('INSERT OR REPLACE INTO pairs VALUES (?,?,?)',[(key,r['evidence_id'],float(v)) for r,v in zip(batch,values)])
            self.cache.commit();old.update((r['evidence_id'],float(v)) for r,v in zip(batch,values))
        return [old[r['evidence_id']] for r in rows],len(rows)-len(missing)

    def close(self):
        if hasattr(self,'cache'):self.cache.close()
        self.vectors.close()
