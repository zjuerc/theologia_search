"""Verify the official pinned Qwen files and record local model identities."""
import argparse
from pathlib import Path

try:
    from ..library_pipeline.encoder import MODEL, REVISION
    from ..library_pipeline.storage import file_hash, read, write
except ImportError:
    from library_pipeline.encoder import MODEL, REVISION
    from library_pipeline.storage import file_hash, read, write
from .profiles import safe_error
from .runtime import RERANKER_MODEL, RERANKER_REVISION


TOKENIZER_FILES = {
    'merges.txt': '8831e4f1a044471340f7c0a83d7bd71306a5b867e95fd870f74d0c5308a904d5',
    'tokenizer_config.json': '253153d0738ceb4c668d2eff957714dd2bea0b56de772a9fdccd96cbf517e6a0',
    'vocab.json': 'ca10d7e9fb3ed18575dd1e277a2579c16d108e32f27439684afa0e10b1440910',
}
EMBEDDER_FILES = {
    **TOKENIZER_FILES,
    'config.json': 'b5bf1f51fc45be473a54718cef92448d90a1be001bf9b9a44b8c7f10a19feaa9',
    'config_sentence_transformers.json': '10667c72ddb772627bf1780cb7f86af8e2ae0032b8c243c731172064105c6961',
    'generation_config.json': '28396d421a2108acce96383f6a7de78008f7f1b17f807958f3c14c51dbfb65fb',
    'model.safetensors': '0437e45c94563b09e13cb7a64478fc406947a93cb34a7e05870fc8dcd48e23fd',
    'tokenizer.json': 'def76fb086971c7867b829c23a26261e38d9d74e02139253b38aeb9df8b4b50a',
}
RERANKER_FILES = {
    **TOKENIZER_FILES,
    'config.json': 'd479c427a9ca5295218063d4f9aca4f297ab4ac27487cca7af42c84643d51ef0',
    'generation_config.json': '81051cd3f6e77013827148d0b8a6ead93f8ac390d5ab805f849199f0af6a08db',
    'model.safetensors': '27cd75a405b9c1b46b59abfd88aaa209e6fed2a1972cde9b70e7659537c5e65b',
    'tokenizer.json': 'aeb13307a71acd8fe81861d94ad54ab689df773318809eed3cbe794b4492dae4',
}


def record(folder, name, model, revision, expected):
    files = {}
    for filename, sha in expected.items():
        path = folder/filename
        if not path.is_file() or file_hash(path) != sha:
            raise ValueError(f'{model} has a missing or unexpected {filename}. Download the pinned revision.')
        files[filename] = {'sha256': sha}
    target = folder/name
    if target.exists():
        existing = read(target)
        if (existing['repo_id'] != model or existing['revision'] != revision
                or any(existing['files'].get(f, {}).get('sha256') != v['sha256'] for f, v in files.items())):
            raise ValueError(f'Existing {model} snapshot record differs from the pinned files.')
    else:
        write(target, {'repo_id': model, 'revision': revision, 'checkpoint_dtype': 'bfloat16', 'files': files})
    print(f'Verified {model}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--embedding-dir', type=Path)
    parser.add_argument('--reranker-dir', type=Path)
    args = parser.parse_args()
    try:
        if args.embedding_dir or not args.reranker_dir:
            record(args.embedding_dir or MODEL, 'embedding_snapshot.json',
                   'Qwen/Qwen3-Embedding-0.6B', REVISION, EMBEDDER_FILES)
        if args.reranker_dir or not args.embedding_dir:
            record(args.reranker_dir or RERANKER_MODEL, 'reranker_snapshot.json',
                   'Qwen/Qwen3-Reranker-0.6B', RERANKER_REVISION, RERANKER_FILES)
    except (OSError, ValueError, KeyError) as error:
        parser.error(safe_error(error))


if __name__ == '__main__':
    main()
