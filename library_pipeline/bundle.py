"""Publish a verified search profile using the same paths in any library folder."""
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

from .storage import file_hash, read, write


def link_or_copy(source, target):
    """Share immutable build artifacts on the same volume when available."""
    try:
        os.link(source, target)
    except OSError:
        shutil.copyfile(source, target)


def publish_bundle(profile, index, vectors, active):
    """Stage all files, then install the activation record after its artifacts."""
    root = profile.directory
    root.mkdir(parents=True, exist_ok=True)
    database = root / 'semantic_index.sqlite'
    target_vectors = profile.active_path.parent / 'vectors'
    ready = read(vectors / 'ready.json')
    manifest = read(vectors / 'manifest.json')
    if ready['status'] != 'ready' or manifest['sqlite_sha256'] != active['sqlite_sha256']:
        raise ValueError('Vectors do not belong to the verified SQLite generation.')
    copying_index = index.resolve() != database.resolve()
    manifest_path = index.parent / 'index_manifest.json'
    index_manifest = read(manifest_path) if copying_index or manifest_path.is_file() else {}
    dataset_version = index_manifest.get('dataset_version')
    release_metadata = {'dataset_version': dataset_version} if dataset_version else {}
    published = {**active, **release_metadata, 'index': database.name,
                 'embedding_dir': target_vectors.relative_to(root).as_posix()}

    with TemporaryDirectory(prefix='.search-publish-', dir=root, ignore_cleanup_errors=True) as temporary:
        stage = Path(temporary)
        prepared = stage / 'vectors'
        prepared.mkdir()
        for name in ready['files']:
            if Path(name).name != name or '\\' in name:
                raise ValueError('Invalid relative vector filename.')
            if name != 'manifest.json':
                link_or_copy(vectors / name, prepared / name)
        write(prepared / 'manifest.json',
              {**manifest, **release_metadata, 'version': 'library-embeddings-2', 'source_sqlite': database.name})
        ready['files']['manifest.json'] = file_hash(prepared / 'manifest.json')
        write(prepared / 'ready.json', {**ready, **release_metadata})

        replacements = []
        if copying_index:
            link_or_copy(index, stage / database.name)
            replacements.append((stage / database.name, database))
            write(stage / 'index_manifest.json', {**index_manifest, 'index_path': database.name, 'kb_dir': '.'})
            replacements.append((stage / 'index_manifest.json', root / 'index_manifest.json'))
        write(stage / 'active.json', published)
        replacements.extend(((prepared, target_vectors),
                             (stage / 'active.json', profile.active_path)))
        installed = []
        try:
            for number, (source, target) in enumerate(replacements):
                backup = stage / f'previous-{number}'
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists():
                    os.replace(target, backup)
                installed.append((source, target, backup))
                os.replace(source, target)
        except OSError:
            for source, target, backup in reversed(installed):
                if target.exists():
                    os.replace(target, source)
                if backup.exists():
                    os.replace(backup, target)
            raise
    return published
