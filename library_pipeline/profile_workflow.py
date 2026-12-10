"""Build and publish a local profile for the library selected by its data folder."""
from pathlib import Path
from uuid import uuid4

from . import embeddings, kb
from .bundle import publish_bundle
from .storage import connection, digest, event, file_hash, read, write, writer_lock

try:
    from .. import build_index
    from ..qwen_search.profiles import contained
except ImportError:
    import build_index
    from qwen_search.profiles import contained


def relative_artifact(path, profile):
    return path.resolve().relative_to(profile.directory).as_posix()


def source_index(kb_dir, profile, snapshot, seed):
    fingerprint = snapshot['fingerprint']
    author_rows = build_index.load_author_period_rows(seed) if seed.is_file() else []
    published = profile.directory / 'semantic_index.sqlite'
    if published.is_file() and (published.parent / 'index_manifest.json').is_file():
        with connection(published) as con:
            metadata = dict(con.execute('SELECT key,value FROM metadata'))
            search_only = kb.has_search_only_layout(con)
        expected_authors = build_index.periods.author_periods_digest(author_rows)
        if (search_only and metadata.get('kb_snapshot_sha256') == fingerprint
                and metadata.get('layer') == 'primary'
                and (not author_rows or metadata.get('author_periods_digest') == expected_authors)):
            return published
    key = digest({'kb': fingerprint, 'schema': build_index.SEMANTIC_INDEX_SCHEMA_VERSION,
                  'dataset': build_index.DATASET_VERSION, 'search_index_layout': kb.SEARCH_INDEX_LAYOUT})
    directory = profile.directory / 'search_profiles' / 'indexes' / key[:32]
    index = directory / 'semantic_index.sqlite'
    receipt = directory / 'ready.json'
    author_digest = build_index.periods.author_periods_digest(author_rows)
    if receipt.exists() and author_rows:
        current = read(directory/'index_manifest.json')['author_periods_digest']
        if current != author_digest:
            key = digest([key, author_digest])
            directory = directory.parent/key[:32]
            index = directory/'semantic_index.sqlite'
            receipt = directory/'ready.json'
    if receipt.exists():
        saved = read(receipt)
        if saved.get('build_key') != key or saved.get('sqlite_sha256') != file_hash(index):
            raise ValueError('Prepared SQLite index changed')
        with connection(index) as con:
            if not kb.has_search_only_layout(con):
                raise ValueError('Prepared SQLite index contains an obsolete search layout')
        return index
    event('building_profile_sqlite')
    build_index.build_semantic_index(kb_dir=kb_dir, index_path=index,
                                     index_manifest_path=directory/'index_manifest.json',
                                     author_period_rows=author_rows, bind_kb_snapshot=True,
                                     portable=True)
    with connection(index) as con:
        if con.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise ValueError('Prepared SQLite failed integrity check')
        if not kb.has_search_only_layout(con):
            raise ValueError('Prepared SQLite index contains an obsolete search layout')
        # The builder already verifies the search index against its KB
        # snapshot. Bind that proof to the snapshot selected by this run.
        projected = con.execute("SELECT value FROM metadata WHERE key='kb_snapshot_sha256'").fetchone()
        if projected is None or projected[0] != fingerprint:
            raise ValueError('Prepared SQLite was built from a different KB snapshot')
    if kb.inventory(kb_dir)['fingerprint'] != fingerprint:
        raise ValueError('KB changed during index preparation')
    write(receipt, {'sqlite_sha256': file_hash(index), 'kb_sha256': fingerprint, 'build_key': key})
    return index


def reusable_vectors(vectors, sha, definition):
    try:
        ready = read(vectors/'ready.json')
        manifest = read(vectors/'manifest.json')
        return (ready['status'] == 'ready' and manifest['sqlite_sha256'] == sha
                and manifest['contract'] == definition
                and {'manifest.json', 'mapping.sqlite', 'vectors.npy'} <= ready['files'].keys()
                and all(file_hash(contained(vectors, name)) == expected
                        for name, expected in ready['files'].items()))
    except (OSError, ValueError, TypeError, KeyError):
        return False


def vector_directory(index, sha, profile):
    definition = profile.embedding.passage_contract
    pending = profile.directory/'search_profiles'/'vectors'/digest([sha, definition])[:32]
    for active in (profile.directory/'search_profiles').glob('*/active.json'):
        try:
            saved = read(active)
            if saved.get('sqlite_sha256') != sha:
                continue
            vectors = contained(profile.directory, saved['embedding_dir'])
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            continue
        if reusable_vectors(vectors, sha, definition):
            return vectors
    legacy = index.parent/'embedding_index.json'
    if profile.embedding.adapter == 'qwen' and legacy.is_file():
        pointer = read(legacy)
        vectors = (legacy.parent / pointer['embedding_dir']).resolve()
        if (pointer.get('sqlite_sha256') == sha and vectors.is_relative_to(profile.directory)
                and reusable_vectors(vectors, sha, definition)):
            return vectors
    if (pending/'ready.json').is_file() and not reusable_vectors(pending, sha, definition):
        return pending.with_name(pending.name + '-' + uuid4().hex[:8])
    return pending


def check_reranker_context(index, profile):
    from transformers import AutoTokenizer
    spec = profile.reranker
    tokenizer = AutoTokenizer.from_pretrained(str(spec.path), local_files_only=True, trust_remote_code=False)
    qwen = spec.adapter == 'qwen'
    if qwen:
        try:
            from ..qwen_search.runtime import format_pair
        except ImportError:
            from qwen_search.runtime import format_pair
    with connection(index) as con:
        cursor = con.execute("SELECT verbatim_text FROM evidence WHERE retrieval_layer='primary'")
        while rows := cursor.fetchmany(128):
            texts = [row['verbatim_text'] for row in rows]
            if qwen:
                tokens = tokenizer([format_pair('search', t) for t in texts],
                                   add_special_tokens=False, truncation=False)['input_ids']
            else:
                tokens = tokenizer([spec.query_prompt+'search']*len(texts), text_pair=texts,
                                   add_special_tokens=True, truncation=False)['input_ids']
            if any(len(ids)>spec.max_tokens for ids in tokens):
                raise ValueError('Some full passages exceed the reranker context. Select a longer context model.')


def prepare_profile(kb_dir, seed, profile, *, device='auto', batch_size=8, reuse_vectors=()):
    name = profile.name.casefold()
    if name in {'cache', 'indexes', 'vectors'}:
        raise ValueError('Reserved search profile name')
    if name == 'qwen' and (profile.embedding.adapter != 'qwen' or profile.reranker.adapter != 'qwen'):
        raise ValueError('Use a different profile name for an alternate model pair.')
    with writer_lock(profile.directory/'search_profiles'/'prepare.lock'):
        return _prepare_profile(kb_dir, seed, profile, device, batch_size, reuse_vectors)


def _prepare_profile(kb_dir, seed, profile, device, batch_size, reuse_vectors):
    try:
        from ..qwen_search.backend import Backend
        from ..qwen_search.validation import run
    except ImportError:
        from qwen_search.backend import Backend
        from qwen_search.validation import run

    contract_hash = profile.contract_hash
    snapshot = kb.inventory(kb_dir)
    index = source_index(kb_dir, profile, snapshot, Path(seed))
    sha = file_hash(index)
    output = vector_directory(index, sha, profile)
    directory = profile.active_path.parent
    context = {'sqlite_sha256': sha, 'scoring_hash': profile.scoring_hash}
    proof = directory/'checks'/(digest(context)[:32]+'.json')
    if not proof.is_file() or read(proof) != context:
        check_reranker_context(index, profile)
        write(proof, context)
    if not (output/'ready.json').exists():
        caches = list(reuse_vectors)
        try:
            before = contained(profile.directory, read(profile.active_path)['embedding_dir'])
        except (OSError, ValueError, TypeError, KeyError):
            before = None
        if before is not None and before != output:
            caches.append(before)
        embeddings.run(index, output, device, batch_size, caches, spec=profile.embedding)

    active = {'version': 1, 'index': relative_artifact(index,profile), 'embedding_dir': relative_artifact(output,profile),
              'sqlite_sha256': sha, 'contract_hash': contract_hash, 'kb_sha256': snapshot['fingerprint']}
    if profile.reference is not None:
        reference_sha = file_hash(profile.reference)
        target = directory/'validation'/digest([sha, contract_hash, reference_sha])[:32]
        run(index, target, profile=profile, staged=active, publish_cutoff=False)
        report = read(target/'report.json')
        if not report['held_out_target_met'] or report['deployment_threshold'] is None:
            raise ValueError('Precision target missed. See the local profile validation report.')
        active.update(threshold=profile.check_cutoff(report['deployment_threshold']),
                      reference_sha256=reference_sha, cutoff_status='validated')
    else:
        backend = Backend(index, profile=profile, staged=active)
        try:
            with connection(index) as con:
                result = backend.collect(con, 'forgiveness', limit=1)
                if not result['candidates']:
                    raise ValueError('Prepared profile cannot retrieve and score a passage')
        finally:
            backend.close()
        active.update(threshold=profile.check_cutoff(profile.manual_cutoff), cutoff_status='manual_unvalidated')
    if kb.inventory(kb_dir)['fingerprint'] != snapshot['fingerprint']:
        raise ValueError('KB changed before profile activation')
    active = publish_bundle(profile, index, output, active)
    event('search_profile_ready', name=profile.name, cutoff_status=active['cutoff_status'])
    return active
