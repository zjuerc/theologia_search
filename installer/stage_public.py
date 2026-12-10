"""Validate and stage the public runtime files and the setup download list."""
import argparse
from importlib import metadata
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sys
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
if __package__:
    from .public_library import PUBLIC_KB_SHA256, verify_public_library
else:
    from public_library import PUBLIC_KB_SHA256, verify_public_library

from build_index import DATASET_VERSION
from library_pipeline.embeddings import EmbeddingStore
from library_pipeline.kb import SEARCH_INDEX_LAYOUT
from library_pipeline.storage import connection, file_hash, read, write
from qwen_search.profiles import contained, default_qwen_profile
from search_support.models import verify_snapshot


VECTOR_FILES = ('manifest.json', 'mapping.sqlite', 'vectors.npy')
SNAPSHOTS = (('embedding_snapshot.json', 'embed'), ('reranker_snapshot.json', 'rerank'))
PRIVATE_PATH = re.compile(
    r'(?i)(?<![\w:/\\])(?:[a-z]:[\\/]+|(?:\\{2,}|//)[\w.-]+[\\/]+[\w.$-]+|/[\w.-]+/[\w.-]+)'
)


def check_text(path):
    if PRIVATE_PATH.search(path.read_text(encoding='utf-8')):
        raise ValueError(f'Personal build path in packaged {path.name}.')


def pascal(value):
    return "'" + value.replace("'", "''") + "'"


def stage_models(profile, staging):
    receipts = staging / 'model-receipts'
    receipts.mkdir()
    instructions = []
    for spec, (receipt, prefix) in zip((profile.embedding, profile.reranker), SNAPSHOTS):
        folder = spec.path
        snapshot = verify_snapshot(folder, receipt, spec.model)
        if snapshot['checkpoint_dtype'] != 'bfloat16':
            raise ValueError('Expected the original BF16 Qwen checkpoint.')
        for sequence, (name, entry) in enumerate(snapshot['files'].items()):
            parts = PurePosixPath(name).parts
            if not re.fullmatch(r'[A-Za-z0-9._/-]+', name) or any(part in ('.', '..', '/') for part in parts):
                raise ValueError('Invalid model download path.')
            size = contained(folder, name).stat().st_size
            url = f"https://huggingface.co/{spec.model}/resolve/{snapshot['revision']}/{quote(name)}"
            destination = '/'.join((folder.name, *parts))
            fields = (url, f'{prefix}-{sequence:02}', destination, entry['sha256'])
            instructions.append('  AddModelFile(' + ', '.join([*(pascal(field) for field in fields), str(size)]) + ');')
        target = receipts / receipt
        shutil.copyfile(folder / receipt, target)
        check_text(target)
        fields = ('', receipt, f'{folder.name}/{receipt}', file_hash(target))
        instructions.append('  AddModelFile(' + ', '.join([*(pascal(field) for field in fields), '0']) + ');')
    (staging / 'qwen_downloads.iss').write_text('\n'.join(instructions) + '\n', encoding='ascii')


def stage_library(source, staging):
    index = source / 'semantic_index.sqlite'
    verify_public_library(index)
    profile = default_qwen_profile(source)
    active = profile.active()
    if profile.index(active) != index or active['kb_sha256'] != PUBLIC_KB_SHA256 or active['cutoff_status'] != 'validated':
        raise ValueError('The public Qwen profile must match the public index and have a validated cutoff.')
    vectors = contained(source, active['embedding_dir'])
    manifest_path = source / 'index_manifest.json'
    manifest = read(manifest_path)
    if (manifest.get('search_index_layout') != SEARCH_INDEX_LAYOUT
            or manifest.get('kb_snapshot_sha256') != PUBLIC_KB_SHA256):
        raise ValueError('The public manifest must describe the approved search-only index.')
    ready = read(vectors / 'ready.json')
    if any(item.get('dataset_version') != DATASET_VERSION for item in (manifest, active, ready)):
        raise ValueError(f'Expected public library version {DATASET_VERSION}.')
    with EmbeddingStore(index, vectors, definition=profile.embedding.passage_contract) as store:
        if store.manifest.get('dataset_version') != DATASET_VERSION:
            raise ValueError(f'Expected public Qwen vector version {DATASET_VERSION}.')
        if store.manifest['sqlite_sha256'] != active['sqlite_sha256']:
            raise ValueError('The public profile and vectors refer to different databases.')
        with connection(index) as con:
            ids = tuple(row[0] for row in con.execute('SELECT evidence_id FROM evidence ORDER BY evidence_id'))
        if ids != store.evidence_ids or len(ids) != manifest['evidence_count']:
            raise ValueError('The public index, manifest and vector mapping disagree.')

    data = staging / 'generated'
    data.mkdir()
    target_vectors = contained(data, active['embedding_dir'])
    target_vectors.mkdir(parents=True)
    for path in (manifest_path, profile.active_path, vectors / 'manifest.json', vectors / 'ready.json'):
        check_text(path)
    shutil.copyfile(index, data / index.name)
    shutil.copyfile(manifest_path, data / manifest_path.name)
    shutil.copyfile(profile.active_path, data / profile.active_path.relative_to(source))
    for name in VECTOR_FILES:
        shutil.copyfile(vectors / name, target_vectors / name)
    ready['files'] = {name: ready['files'][name] for name in VECTOR_FILES}
    write(target_vectors / 'ready.json', ready)
    stage_models(profile, staging)
    print(f"Staged public dataset {manifest['dataset_version']} with {len(ids):,} matched vectors", flush=True)


def stage_runtime_notices(staging):
    notices = staging / 'runtime-notices'
    notices.mkdir(exist_ok=True)
    for distribution in metadata.distributions():
        contents = []
        folder = contained(notices, distribution.metadata['Name'])
        for entry in sorted(distribution.files or (), key=str):
            if not any(part.casefold().startswith(('license', 'notice', 'copying')) for part in entry.parts):
                continue
            if not any(part.endswith('.dist-info') for part in entry.parts):
                continue
            path = Path(distribution.locate_file(entry))
            if path.is_file():
                folder.mkdir(exist_ok=True)
                target = folder / f'{len(contents) + 1:03d}-{path.name}'
                shutil.copyfile(path, target)
                contents.append(f'{target.name}  {entry.as_posix()}')
        if contents:
            (folder / 'CONTENTS.txt').write_text('\n'.join(contents) + '\n', encoding='utf-8')
    for name in ('LICENSE.txt', 'LICENSE_PYTHON.txt'):
        path = Path(sys.base_prefix) / name
        if path.is_file():
            shutil.copyfile(path, notices / 'Python-LICENSE.txt')
            break


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('staging', type=Path)
    parser.add_argument('--models-dir', type=Path)
    args = parser.parse_args()
    if args.models_dir:
        os.environ['THEOLOGIA_MODELS_DIR'] = str(args.models_dir.resolve())
    check_text(Path(__file__).resolve().parents[1] / 'CATALOG.txt')
    stage_library(args.source.resolve(), args.staging.resolve())
    stage_runtime_notices(args.staging.resolve())


if __name__ == '__main__':
    main()
