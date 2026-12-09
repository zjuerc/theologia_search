"""Durable, resumable, content-bound full-library embeddings and read-only loader."""
from collections import deque
from pathlib import Path
import hashlib
import os
import sqlite3
import threading
import time
import numpy as np
from .storage import ROOT, canonical, connection, digest, event, file_hash, now, read, write
from .encoder import MODEL, DIMENSION, CAPACITY, GPU_LIMIT, QwenEncoder, batches, checked_vectors, contract, tokenizer


def vector_hash(vector):
    return hashlib.sha256(np.asarray(vector,dtype='<f4').tobytes()).hexdigest()


def texts_for(con, rows):
    ids=[r['evidence_id'] for r in rows]
    found={r['evidence_id']:r['verbatim_text'] for r in con.execute(
        'SELECT evidence_id,verbatim_text FROM evidence WHERE evidence_id IN ('+','.join('?' for _ in ids)+')',ids)}
    values=[found[eid] for eid in ids]
    if any(digest(t)!=r['text_sha256'] for r,t in zip(rows,values)):
        raise ValueError('Embedding input text no longer matches its fingerprint')
    return values


def prepare(index, output, model=MODEL, *, spec=None):
    output=Path(output);output.mkdir(parents=True,exist_ok=True)
    sha=file_hash(index);definition=spec.passage_contract if spec else contract(model)
    dimension=definition.get('dimension', DIMENSION)
    capacity=spec.max_tokens if spec else CAPACITY
    manifest_path=output/'manifest.json'
    if manifest_path.exists():
        m=read(manifest_path)
        if m['sqlite_sha256']!=sha or m['contract']!=definition:
            raise ValueError('Embedding snapshot/contract mismatch; choose a new output directory')
        return m
    tok=spec.passage_tokenizer() if spec else tokenizer(model)
    prompt=spec.passage_prompt if spec else ''
    preparing=output/'mapping.preparing.sqlite'
    if preparing.exists():
        preparing.replace(output/('mapping.interrupted-'+str(time.time_ns())+'.sqlite'))
    con=sqlite3.connect(preparing)
    try:
        con.execute('CREATE TABLE documents(row_index INTEGER PRIMARY KEY,evidence_id TEXT UNIQUE NOT NULL,source_id TEXT NOT NULL,text_sha256 TEXT NOT NULL,tokens INTEGER NOT NULL,completed INTEGER NOT NULL DEFAULT 0,vector_sha256 TEXT,provenance TEXT)')
        con.execute('CREATE INDEX documents_content ON documents(text_sha256,completed)')
        count=0;total_tokens=0;maximum=0
        with connection(index) as source:
            cur=source.execute("SELECT evidence_id,source_id,verbatim_text FROM evidence WHERE retrieval_layer='primary' ORDER BY evidence_id")
            while True:
                part=cur.fetchmany(256)
                if not part:break
                texts=[r['verbatim_text'] for r in part]
                if any(not t.strip() for t in texts):raise ValueError('Blank primary evidence')
                lengths=[len(ids) for ids in tok([prompt+t for t in texts],truncation=False,add_special_tokens=True)['input_ids']]
                if max(lengths)>capacity:raise ValueError('Full passage exceeds the embedder context; choose a model with a longer context')
                con.executemany('INSERT INTO documents(row_index,evidence_id,source_id,text_sha256,tokens) VALUES (?,?,?,?,?)',
                    [(count+i,r['evidence_id'],r['source_id'],digest(t),n) for i,(r,t,n) in enumerate(zip(part,texts,lengths))])
                count+=len(part);total_tokens+=sum(lengths);maximum=max(maximum,max(lengths))
                if count%4096==0:event('embedding_token_preflight',completed=count)
        con.commit()
        if not count:raise ValueError('No primary evidence to encode')
        vectors=np.lib.format.open_memmap(output/'vectors.preparing.npy',mode='w+',dtype=np.float32,shape=(count,dimension))
        vectors.flush();del vectors
        m={'version':'library-embeddings-2' if spec else 'library-qwen-embeddings-1',
           'created_at':now(),'sqlite_sha256':sha,
           'source_sqlite':Path(index).name,
           'contract':definition,'contract_sha256':digest(definition),
           'rows':count,'tokens':total_tokens,'maximum_tokens':maximum,
           'cpu_long_documents':con.execute('SELECT count(*) FROM documents WHERE tokens>?',(GPU_LIMIT,)).fetchone()[0]}
        con.close()
        os.replace(preparing,output/'mapping.sqlite')
        os.replace(output/'vectors.preparing.npy',output/'vectors.npy')
        write(manifest_path,m)
        return m
    finally:con.close()


def reuse_verified(index, output, encoder, cache_paths, *, spec=None):
    """Read immutable old checkpoints; content and 32 fresh samples gate each cache."""
    output=Path(output);proofs=[]
    definition=spec.passage_contract if spec else contract()
    dimension=definition.get('dimension', DIMENSION)
    with connection(index) as source:
        con=sqlite3.connect(output/'mapping.sqlite');con.row_factory=sqlite3.Row
        vectors=np.lib.format.open_memmap(output/'vectors.npy',mode='r+')
        current={r['evidence_id']:dict(r) for r in con.execute('SELECT * FROM documents')}
        for cache_path in cache_paths:
            cache=Path(cache_path)
            if not (cache/'manifest.json').exists():continue
            cm=read(cache/'manifest.json')
            receipt=file_hash(cache/'manifest.json')
            proof={'cache':receipt,'accepted':False,'reused':0}
            try:
                if cm['contract']!=definition:raise ValueError('Prior production contract differs')
                ready=read(cache/'ready.json')
                if ready['status']!='ready' or any(
                    file_hash(cache/name)!=ready['files'][name]
                    for name in ('manifest.json','mapping.sqlite','vectors.npy')
                ):
                    raise ValueError('Previous vector generation is incomplete or changed')
                with connection(cache/'mapping.sqlite') as old:
                    old_rows=[dict(r) for r in old.execute('SELECT * FROM documents WHERE completed=1')]
                values=np.load(cache/'vectors.npy',mmap_mode='r',allow_pickle=False)
                eligible=[r for r in old_rows if r['evidence_id'] in current
                    and current[r['evidence_id']]['text_sha256']==r['text_sha256']
                    and not current[r['evidence_id']]['completed']]
                eligible.sort(key=lambda r:(current[r['evidence_id']]['tokens'],r['evidence_id']))
                if not eligible:
                    proof.update(accepted=True,sample_count=0,max_abs=0.);proofs.append(proof);continue
                sample=[eligible[i] for i in sorted(set(np.linspace(0,len(eligible)-1,min(32,len(eligible)),dtype=int)))]
                checked = sample if spec else eligible
                checked_vectors(values[[r['row_index'] for r in checked]],len(checked),dimension)
                maximum=0.;began=time.perf_counter();sample_tokens=0
                for old in sample:
                    row=current[old['evidence_id']]
                    target=encoder
                    if row['tokens']>GPU_LIMIT and encoder.model.device.type=='cuda':
                        target=spec.open_encoder('cpu') if spec else QwenEncoder('cpu')
                    fresh=target.encode(texts_for(source,[row]))[0]
                    maximum=max(maximum,float(np.max(np.abs(fresh-values[old['row_index']]))))
                    sample_tokens+=row['tokens']
                    if target is not encoder:target.close()
                if maximum>1e-5:raise ValueError(f'Numerical compatibility failed: max_abs={maximum}')
                for old in eligible:
                    row=current[old['evidence_id']];vector=np.asarray(values[old['row_index']],dtype=np.float32)
                    vectors[row['row_index']]=vector
                vectors.flush()
                with (output/'vectors.npy').open('r+b') as f:os.fsync(f.fileno())
                for old in eligible:
                    row=current[old['evidence_id']];row['completed']=1
                    con.execute('UPDATE documents SET completed=1,vector_sha256=?,provenance=? WHERE row_index=?',
                        (vector_hash(vectors[row['row_index']]),'verified-cache:'+receipt,
                         row['row_index']))
                con.commit()
                proof.update(accepted=True,reused=len(eligible),sample_count=len(sample),max_abs=maximum,
                             sample_seconds=time.perf_counter()-began,sample_tokens=sample_tokens,
                             vectors_sha256=file_hash(cache/'vectors.npy'),manifest_sha256=file_hash(cache/'manifest.json'))
                event('embedding_cache_accepted',**proof)
            except (KeyError,ValueError,OSError) as error:
                proof['reason']=type(error).__name__ if spec and isinstance(error,OSError) else str(error)
                event('embedding_cache_rejected',**proof)
            proofs.append(proof)
        con.close();del vectors
    write(output/'reuse_audit.json',{'caches':proofs,'reused_rows':sum(p['reused'] for p in proofs)})


def run(index, output, device='auto', batch_size=8, cache_paths=(), *, spec=None):
    output=Path(output);m=prepare(index,output,spec=spec)
    if (output/'ready.json').exists():
        verify(index,output,spec=spec);event('embeddings_already_complete');return
    make_encoder=spec.open_encoder if spec else QwenEncoder
    encoder=make_encoder(device)
    if not (output/'reuse_audit.json').exists():
        reuse_verified(index,output,encoder,cache_paths,spec=spec)
    con=sqlite3.connect(output/'mapping.sqlite');con.row_factory=sqlite3.Row
    con.execute('PRAGMA journal_mode=WAL');con.execute('PRAGMA synchronous=FULL')
    vectors=np.lib.format.open_memmap(output/'vectors.npy',mode='r+')
    if vectors.shape!=(m['rows'],m['contract'].get('dimension', DIMENSION)) or vectors.dtype!=np.float32:
        raise ValueError('Malformed vector checkpoint')
    # An interrupted batch can leave vector bytes, but never a completed row before fsync.
    for row in con.execute('SELECT * FROM documents WHERE completed=1'):
        vector=vectors[row['row_index']]
        if vector_hash(vector)!=row['vector_sha256']:
            raise ValueError('Completed checkpoint vector is corrupted: '+row['evidence_id'])
    pending=[dict(r) for r in con.execute('SELECT * FROM documents WHERE completed=0 ORDER BY tokens,evidence_id')]
    completed=m['rows']-len(pending);initial=completed;started=time.perf_counter()
    progress={'status':'running','completed':completed,'total':m['rows'],'newly_encoded':0,'duplicate_text_reuses':0}
    progress['processed_tokens_since_resume']=0
    remaining_tokens=sum(r['tokens'] for r in pending)
    stop=threading.Event();errors=[];audits=[]
    def heartbeat():
        while not stop.is_set():
            elapsed=time.perf_counter()-started;done=progress['completed']-initial
            processed=progress['processed_tokens_since_resume']
            value={**progress,'updated_at':now(),'seconds':round(elapsed,2),
                   'eta_seconds':round(max(0,remaining_tokens-processed)*elapsed/processed,1) if processed else None}
            write(output/'progress.json',value);event('embedding_progress',**value)
            stop.wait(30)
    thread=threading.Thread(target=heartbeat,daemon=True);thread.start()
    try:
        torch=encoder.torch
        gpu=[r for r in pending if encoder.model.device.type!='cpu' and r['tokens']<=GPU_LIMIT]
        cpu=[r for r in pending if encoder.model.device.type=='cpu' or r['tokens']>GPU_LIMIT]
        with connection(index) as source,(output/'vectors.npy').open('r+b') as durable:
            for target,rows in [('gpu',gpu),('cpu',cpu)]:
                if not rows:continue
                if target=='cpu' and encoder.model.device.type!='cpu':
                    audits.append(encoder.audit());encoder.close();encoder=make_encoder('cpu')
                queue=deque(batches(rows,batch_size))
                while queue:
                    batch=queue.popleft();fresh=[];copies=[];within={}
                    for row in batch:
                        old=con.execute('SELECT row_index FROM documents WHERE text_sha256=? AND completed=1 LIMIT 1',(row['text_sha256'],)).fetchone()
                        if old is not None:copies.append((row,old['row_index']))
                        elif row['text_sha256'] in within:copies.append((row,within[row['text_sha256']]))
                        else:fresh.append(row);within[row['text_sha256']]=row['row_index']
                    try:
                        if fresh:
                            encoded=encoder.encode(texts_for(source,fresh))
                            for row,vector in zip(fresh,encoded):vectors[row['row_index']]=vector
                    except torch.OutOfMemoryError:
                        torch.cuda.empty_cache();errors.append({'device':str(encoder.model.device),'batch':len(batch),'action':'split-or-cpu'})
                        if len(batch)>1:
                            middle=len(batch)//2;queue.appendleft(batch[middle:]);queue.appendleft(batch[:middle])
                        elif encoder.model.device.type!='cpu':cpu.extend(batch)
                        else:raise
                        continue
                    for row,old_index in copies:vectors[row['row_index']]=vectors[old_index]
                    vectors.flush();os.fsync(durable.fileno())
                    con.executemany('UPDATE documents SET completed=1,vector_sha256=?,provenance=? WHERE row_index=?',
                        [(vector_hash(vectors[r['row_index']]),'encoded:'+str(encoder.model.device),r['row_index']) for r in fresh]
                        +[(vector_hash(vectors[r['row_index']]),'identical-text:'+str(i),r['row_index']) for r,i in copies])
                    con.commit()
                    progress['completed']+=len(batch);progress['newly_encoded']+=len(fresh);progress['duplicate_text_reuses']+=len(copies)
                    progress['processed_tokens_since_resume']+=sum(r['tokens'] for r in batch)
        audits.append(encoder.audit())
        if progress['completed']!=m['rows']:raise ValueError('Not all passages completed')
    finally:
        stop.set();thread.join();encoder.close()
        con.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        con.execute('PRAGMA journal_mode=DELETE');con.close();del vectors
        write(output/'runtime_audit.json',{'audits':audits,'oom_retries':errors,'seconds_this_session':time.perf_counter()-started})
    progress['status']='encoded';write(output/'progress.json',{**progress,'updated_at':now()})
    result=verify(index,output,require_ready=False,spec=spec)
    write(output/'ready.json',{'status':'ready','verified_at':now(),'verification':result,
        'files':{n:file_hash(output/n) for n in ('vectors.npy','mapping.sqlite','manifest.json','reuse_audit.json','runtime_audit.json')}})
    event('embedding_complete',rows=m['rows'])


def verify(index, output, require_ready=True, *, spec=None):
    output=Path(output);m=read(output/'manifest.json')
    definition=spec.passage_contract if spec else contract()
    dimension=definition.get('dimension', DIMENSION)
    if file_hash(index)!=m['sqlite_sha256'] or m['contract']!=definition:raise ValueError('SQLite/model contract mismatch')
    if require_ready:
        ready=read(output/'ready.json')
        if ready['status']!='ready':raise ValueError('Embedding store is not ready')
        for name,sha in ready['files'].items():
            if file_hash(output/name)!=sha:raise ValueError('Embedding artifact changed: '+name)
    vectors=np.load(output/'vectors.npy',mmap_mode='r',allow_pickle=False)
    if vectors.shape!=(m['rows'],dimension) or vectors.dtype!=np.float32:raise ValueError('Vector matrix shape/dtype mismatch')
    with connection(index) as source,connection(output/'mapping.sqlite') as mapping:
        actual={r['evidence_id']:(r['source_id'],digest(r['verbatim_text'])) for r in source.execute("SELECT evidence_id,source_id,verbatim_text FROM evidence WHERE retrieval_layer='primary'")}
        rows=mapping.execute('SELECT * FROM documents ORDER BY row_index');count=0;seen=set()
        for row in rows:
            if row['row_index']!=count or not row['completed'] or row['evidence_id'] in seen:
                raise ValueError('Incomplete or duplicate mapping')
            if actual.get(row['evidence_id'])!=(row['source_id'],row['text_sha256']):raise ValueError('Evidence text/source binding mismatch')
            checked_vectors(vectors[count:count+1],1,dimension)
            if vector_hash(vectors[count])!=row['vector_sha256']:raise ValueError('Vector checksum mismatch')
            count+=1;seen.add(row['evidence_id'])
        if count!=len(actual) or count!=m['rows']:raise ValueError('Embedding coverage differs from primary corpus')
    result={'status':'passed','rows':count,'dimension':dimension,'dtype':'float32',
            'source_text_bindings_verified':True,'vector_checksums_verified':True,'normalized':True}
    write(output/'verification.json',result)
    return result


class EmbeddingStore:
    """Read-only matrix/mapping API; initialization verifies the exact source snapshot."""
    def __init__(self,index,output, *, verification_cache=None, definition=None):
        output=Path(output)
        # No writes on the read path, including verification records.
        m=read(output/'manifest.json');ready=read(output/'ready.json')
        definition=contract() if definition is None else definition
        if (ready['status']!='ready' or m['contract']!=definition
                or m['contract_sha256']!=digest(definition)):
            raise ValueError('Incomplete store or incompatible SQLite/model snapshot')
        paths=[Path(index).resolve(),output/'manifest.json',output/'ready.json']
        for name in ready['files']:
            path=(output/name).resolve()
            if not path.is_relative_to(output.resolve()):raise ValueError('Invalid embedding artifact path')
            paths.append(path)
        def identities():
            return {str(p.resolve()):[p.stat().st_dev,p.stat().st_ino,p.stat().st_size,
                    p.stat().st_mtime_ns,p.stat().st_ctime_ns] for p in paths}
        before=identities()
        fingerprint=digest({'identities':before,'ready':ready,'contract':m['contract']})
        cached=False
        if verification_cache and Path(verification_cache).exists():
            try:cached=read(verification_cache).get('fingerprint')==fingerprint
            except (ValueError,OSError):pass
        if not cached:
            if file_hash(index)!=m['sqlite_sha256']:raise ValueError('Incompatible SQLite snapshot')
            for name,sha in ready['files'].items():
                if file_hash(output/name)!=sha:raise ValueError('Corrupt embedding artifact: '+name)
            if identities()!=before:raise ValueError('Embedding generation changed during verification')
            if verification_cache:
                # Optional runtime-owned cache; the default read path still never writes.
                import uuid
                target=Path(verification_cache);target.parent.mkdir(parents=True,exist_ok=True)
                temporary=target.with_name(target.name+'.'+uuid.uuid4().hex)
                write(temporary,{'version':1,'fingerprint':fingerprint,'verified_at':now()})
                os.replace(temporary,target)
        self.identities=before
        self.manifest=m;self.matrix=np.load(output/'vectors.npy',mmap_mode='r',allow_pickle=False)
        if self.matrix.dtype!=np.float32 or self.matrix.shape!=(m['rows'],definition.get('dimension', DIMENSION)):raise ValueError('Malformed vector matrix')
        with connection(output/'mapping.sqlite') as con:
            rows=list(con.execute('SELECT row_index,evidence_id,completed FROM documents ORDER BY row_index'))
        if len(rows)!=m['rows'] or any(r['row_index']!=i or r['completed']!=1 for i,r in enumerate(rows)):
            raise ValueError('Incomplete mapping')
        self.evidence_ids=tuple(r['evidence_id'] for r in rows)
        self._positions={eid:i for i,eid in enumerate(self.evidence_ids)}
        if len(self._positions)!=m['rows']:raise ValueError('Duplicate evidence mapping')

    def vector(self,evidence_id):
        return self.matrix[self._positions[evidence_id]]

    def close(self):
        self.matrix._mmap.close()

    def __enter__(self):
        return self

    def __exit__(self,*args):
        self.close()
