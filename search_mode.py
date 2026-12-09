"""Resolve the search engine and use the same SQLite library on fallback."""
from dataclasses import dataclass
from functools import partial
from importlib.util import find_spec
import json
import os
from pathlib import Path
import sys


class SearchSetupError(ValueError):
    """The selected search setup needs attention."""


class MissingSetup(SearchSetupError):
    """An optional prerequisite has not been installed or prepared."""


@dataclass(frozen=True)
class SearchSelection:
    index: Path
    profile: object = None
    notice: str = ''

    @property
    def semantic(self):
        return self.profile is not None

    def bind(self, lexical):
        if not self.semantic:
            return lexical
        try:
            from .qwen_search import api
        except ImportError:
            from qwen_search import api
        return partial(getattr(api, lexical.__name__), profile=self.profile)

    def run_gui(self, lexical, con, query, lexicon, **kwargs):
        """Return the search result and any explanation for regular search."""
        try:
            from .search import SemanticSearchError
        except ImportError:
            from search import SemanticSearchError

        try:
            value = self.bind(lexical)(con, query, {} if self.semantic else lexicon, **kwargs)
        except SemanticSearchError as error:
            if not self.semantic or not getattr(sys, 'frozen', False) or requested_mode() != 'auto':
                raise
            value = lexical(con, query, lexicon, **kwargs)
            return value, f'Using regular search. {error}'
        return value, self.notice


def requested_mode():
    mode = os.environ.get('THEOLOGIA_SEARCH_BACKEND', 'auto')
    if mode not in {'auto', 'lexical', 'semantic'}:
        raise SearchSetupError('Set THEOLOGIA_SEARCH_BACKEND to auto, lexical or semantic.')
    return mode


def _profile_selection(index, *, explicit):
    if __package__:
        from .qwen_search.profiles import default_qwen_profile, load_profile
    else:
        from qwen_search.profiles import default_qwen_profile, load_profile

    profile = None if getattr(sys, 'frozen', False) else load_profile()
    if profile is None:
        return index, default_qwen_profile(index.resolve().parent)
    selected = (profile.index(_read(profile.active_path)) if profile.active_path.is_file()
                else profile.directory / 'semantic_index.sqlite')
    if explicit and index.resolve() != selected:
        raise SearchSetupError('The requested index differs from the selected models profile.')
    return selected, profile


def _read(path):
    try:
        with path.open(encoding='utf-8') as file:
            value = json.load(file)
    except FileNotFoundError as error:
        raise MissingSetup(f'{path.name} is missing.') from error
    if not isinstance(value, dict):
        raise SearchSetupError(f'{path.name} must contain a JSON object.')
    return value


def _require_file(path, description):
    if not path.is_file():
        raise MissingSetup(f'{description} is missing.')


def _require_model(spec, *, embedding):
    if spec.adapter == 'qwen':
        name = 'embedding_snapshot.json' if embedding else 'reranker_snapshot.json'
        try:
            receipt = _read(spec.path / name)
        except MissingSetup as error:
            raise MissingSetup(f'The {spec.model} checkpoint setup is missing.') from error
        files = receipt['files']
        if not isinstance(files, dict) or 'model.safetensors' not in files:
            raise SearchSetupError(f'The {spec.model} checkpoint receipt is invalid.')
        for name in files:
            _require_file(_contained(spec.path, name), f'{spec.model} model file {Path(name).name}')
    elif not any(spec.path.rglob('*.safetensors')):
        raise MissingSetup(f'The {spec.model} checkpoint setup is missing.')


def _contained(root, name):
    if __package__:
        from .qwen_search.profiles import contained
    else:
        from qwen_search.profiles import contained
    return contained(root, name)


def _check_semantic_setup(index, profile):
    try:
        active = _read(profile.active_path)
    except MissingSetup as error:
        raise MissingSetup('No semantic vectors and cutoff have been prepared for this library.') from error
    if profile.index(active) != index.resolve():
        raise SearchSetupError('The semantic profile points to a different SQLite library.')
    vectors = _contained(profile.directory, active['embedding_dir'])
    ready = _read(vectors / 'ready.json')
    required = {'manifest.json', 'mapping.sqlite', 'vectors.npy'}
    if not isinstance(ready.get('files'), dict) or not required <= ready['files'].keys():
        raise SearchSetupError('The embedding manifest is incomplete or damaged.')
    for name in ready['files']:
        _require_file(_contained(vectors, name), f'Embedding file {Path(name).name}')
    if 'threshold' not in active:
        raise MissingSetup('The relevance cutoff is missing.')

    dependencies = ['numpy', 'torch', 'transformers']
    if profile.embedding.adapter != 'qwen' or profile.reranker.adapter != 'qwen':
        dependencies.append('sentence_transformers')
    for name in dependencies:
        if find_spec(name) is None:
            raise MissingSetup(f'The {name} Python package is missing.')
    _require_model(profile.embedding, embedding=True)
    _require_model(profile.reranker, embedding=False)
    profile.active()


def _setup_error(error):
    if __package__:
        from .qwen_search.profiles import safe_error
    else:
        from qwen_search.profiles import safe_error
    return SearchSetupError(f'Semantic search setup needs repair. {safe_error(error)}')


def source_index(default):
    """Find the GUI's library before checking whether a query needs a model."""
    index = Path(default)
    if requested_mode() == 'lexical':
        return index
    try:
        return _profile_selection(index, explicit=False)[0]
    except FileNotFoundError:
        if requested_mode() == 'auto':
            return index
        raise SearchSetupError('The selected local search profile is missing.') from None
    except (OSError, ValueError, RuntimeError, TypeError, KeyError, ImportError) as error:
        raise _setup_error(error) from error


def select_search(index, *, explicit=False, text_search=True):
    mode = requested_mode()
    index = Path(index)
    if mode == 'lexical':
        return SearchSelection(index)
    try:
        try:
            index, profile = _profile_selection(index, explicit=explicit)
        except FileNotFoundError as error:
            raise MissingSetup('The selected local search profile is missing.') from error
        if not text_search or not index.is_file():
            return SearchSelection(index)
        _check_semantic_setup(index, profile)
        return SearchSelection(index, profile)
    except MissingSetup as error:
        if mode == 'auto':
            return SearchSelection(index, notice=f'Using regular search. {error}')
        raise SearchSetupError(f'Semantic search is required. {error}') from error
    except (OSError, ValueError, RuntimeError, TypeError, KeyError, ImportError) as error:
        setup_error = _setup_error(error)
        if mode == 'auto' and getattr(sys, 'frozen', False):
            return SearchSelection(index, notice=f'Using regular search. {setup_error}')
        raise setup_error from error
