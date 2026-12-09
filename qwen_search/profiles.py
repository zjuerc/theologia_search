"""Local configuration and model identities for the shared semantic search."""
from dataclasses import dataclass
from functools import cached_property, lru_cache
import os
from pathlib import Path
import re
import math

try:
    from ..library_pipeline.model_paths import EMBEDDING_NAME, RERANKER_NAME, QWEN_CAPACITY, QWEN_DIMENSION, models_directory
    from ..library_pipeline.storage import digest, file_hash, read
except ImportError:
    from library_pipeline.model_paths import EMBEDDING_NAME, RERANKER_NAME, QWEN_CAPACITY, QWEN_DIMENSION, models_directory
    from library_pipeline.storage import digest, file_hash, read


PROFILE_ENV = 'THEOLOGIA_SEARCH_PROFILE'
POLICY = 'full-primary-cosine-2n-rerank-v1'
ARTIFACT_SUFFIXES = {'.json', '.safetensors', '.txt', '.model', '.vocab', '.tiktoken', '.jinja'}


def contained(root, name):
    path = Path(name)
    resolved = (root / path).resolve()
    if path.is_absolute() or path.anchor or not resolved.is_relative_to(root.resolve()):
        raise ValueError('Invalid relative search artifact reference')
    return resolved


def safe_error(error):
    """Keep common filesystem errors useful without printing local paths."""
    return re.sub(r'''(?i)(?:[A-Z]:[\\/]|\\\\|(?<!\w)/(?:[^\s'"<>/]+/))[^\r\n'"<>]*''',
                  '[local path]', str(error))


def local_path(base, value):
    return (base / Path(value)).resolve()


def _encoder_module():
    try:
        from ..library_pipeline import encoder
    except ImportError:
        from library_pipeline import encoder
    return encoder


@dataclass(frozen=True)
class ModelSpec:
    adapter: str
    path: Path
    model: str
    max_tokens: int
    dimension: int = 0
    query_prompt: str = ''
    passage_prompt: str = ''

    @cached_property
    def checkpoint(self):
        from importlib.metadata import version
        if not self.path.is_dir():
            raise ValueError(f'Checkpoint for {self.model} is unavailable')
        files = sorted(p for p in self.path.rglob('*') if p.is_file()
                       and p.suffix in ARTIFACT_SUFFIXES
                       and not any(part.startswith('.') for part in p.relative_to(self.path).parts))
        if not any(p.suffix == '.safetensors' for p in files):
            raise ValueError(f'Checkpoint for {self.model} needs local safetensors weights')
        return {'model': self.model, 'adapter': self.adapter, 'adapter_version': 1,
                'checkpoint_sha256': digest({p.relative_to(self.path).as_posix(): file_hash(p) for p in files}),
                'version': version('sentence-transformers'), 'transformers_version': version('transformers'),
                'max_tokens': self.max_tokens, 'parameter_dtype': 'float32', 'truncation': False}

    @cached_property
    def passage_contract(self):
        if self.adapter == 'qwen':
            return _encoder_module().contract(self.path)
        return {**self.checkpoint, 'dimension': self.dimension, 'normalization': 'L2',
                'output_dtype': 'float32', 'passage_prompt': self.passage_prompt}

    @property
    def query_contract(self):
        return {'passage': self.passage_contract, 'query_prompt': self.query_prompt}

    @cached_property
    def score_contract(self):
        if self.adapter == 'qwen':
            from .runtime import RERANKER_REVISION, reranker_contract
            receipt = self.path / 'reranker_snapshot.json'
            saved = read(receipt)
            if saved['revision'] != RERANKER_REVISION or saved['repo_id'] != self.model:
                raise ValueError('Unapproved Qwen reranker snapshot')
            return {**reranker_contract(), 'snapshot_sha256': file_hash(receipt)}
        return {**self.checkpoint, 'query_prompt': self.query_prompt, 'score': 'single relevance logit'}

    def open_encoder(self, device):
        if self.adapter == 'qwen':
            return _encoder_module().QwenEncoder(device, model=self.path)
        from .adapters import SentenceEncoder
        return SentenceEncoder(self, device)

    def passage_tokenizer(self):
        if self.adapter == 'qwen':
            return _encoder_module().tokenizer(self.path)
        from transformers import AutoTokenizer
        return AutoTokenizer.from_pretrained(str(self.path), local_files_only=True, trust_remote_code=False)


def load_model(base, settings, *, embedding):
    adapter = settings['adapter']
    if adapter == 'qwen':
        default = models_directory() / (EMBEDDING_NAME if embedding else RERANKER_NAME)
        return ModelSpec(adapter, local_path(base, settings.get('path', default)), 'Qwen/' + default.name,
                         QWEN_CAPACITY, QWEN_DIMENSION if embedding else 0)
    if adapter != ('sentence-transformers' if embedding else 'cross-encoder'):
        raise ValueError('Unsupported embedding or reranking adapter')
    dimension = settings['dimension'] if embedding else 0
    max_tokens = settings['max_tokens']
    if (type(max_tokens) is not int or max_tokens < 1
            or embedding and (type(dimension) is not int or dimension < 1)):
        raise ValueError('Model dimension and context limit must be positive integers')
    return ModelSpec(adapter, local_path(base, settings['path']), settings['model'], max_tokens, dimension,
                     settings.get('query_prompt', ''), settings.get('passage_prompt', ''))


@dataclass(frozen=True)
class Profile:
    name: str
    directory: Path
    embedding: ModelSpec
    reranker: ModelSpec
    reference: Path | None
    manual_cutoff: float | None

    @property
    def active_path(self):
        return self.directory / 'search_profiles' / self.name / 'active.json'

    @cached_property
    def query_hash(self):
        return digest(self.embedding.query_contract)

    @cached_property
    def scoring_hash(self):
        return digest(self.reranker.score_contract)

    @property
    def contract_hash(self):
        return digest({'query': self.query_hash, 'reranker': self.scoring_hash, 'policy': POLICY})

    def active(self):
        value = read(self.active_path)
        if value.get('version') != 1 or value.get('contract_hash') != self.contract_hash:
            raise ValueError('Search profile has changed. Prepare the selected profile again.')
        self.check_cutoff(value['threshold'])
        if value.get('cutoff_status') not in {'validated', 'manual_unvalidated'}:
            raise ValueError('Invalid relevance cutoff status')
        if self.manual_cutoff is not None and (value.get('cutoff_status') != 'manual_unvalidated'
                                              or value.get('threshold') != self.check_cutoff(self.manual_cutoff)):
            raise ValueError('The manual cutoff changed. Prepare the selected profile again.')
        if self.reference is not None and value.get('reference_sha256') != self.reference_hash:
            raise ValueError('The cutoff reference has changed. Prepare the selected profile again.')
        return value

    @cached_property
    def reference_hash(self):
        return file_hash(self.reference)

    def index(self, active=None):
        return contained(self.directory, (self.active() if active is None else active)['index'])

    def check_cutoff(self, value):
        number = float(value)
        if not math.isfinite(number) or self.reranker.adapter == 'qwen' and not 0 <= number <= 1:
            raise ValueError('Invalid cutoff for the selected reranker score scale')
        return number


@lru_cache(maxsize=8)
def read_profile(path, stamp):
    value = read(path)
    name = value['name']
    if (value.get('version') != 1 or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}', name)
            or name.casefold() in {'cache', 'indexes', 'vectors'}):
        raise ValueError('Invalid search profile version or name')
    base = path.parent
    embedding = load_model(base, value['embedding'], embedding=True)
    reranker = load_model(base, value['reranker'], embedding=False)
    reference = local_path(base, value['reference']) if 'reference' in value else None
    cutoff = value.get('manual_cutoff')
    profile = Profile(name, local_path(base, value['data_dir']), embedding, reranker, reference, cutoff)
    if (reference is None) == (cutoff is None):
        raise ValueError('Set exactly one of reference or manual_cutoff in the search profile')
    if cutoff is not None:
        profile.check_cutoff(cutoff)
    return profile


def load_profile(path=None):
    value = path or os.environ.get(PROFILE_ENV)
    if not value:
        return None
    candidate = Path(value).resolve()
    return read_profile(candidate, candidate.stat().st_mtime_ns)


def default_qwen_profile(directory):
    settings = {'adapter': 'qwen'}
    return Profile('qwen', directory, load_model(directory, settings, embedding=True),
                   load_model(directory, settings, embedding=False), None, None)


def selected_index(default, *, explicit=False):
    profile = load_profile()
    if profile is None:
        return default
    index = profile.index()
    if not index.is_file():
        raise ValueError('Prepared semantic SQLite is missing. Prepare the selected search profile again.')
    if explicit and Path(default).resolve() != index:
        raise ValueError('The requested index differs from the selected search profile')
    return index
