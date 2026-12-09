import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from library_pipeline.bundle import publish_bundle
from library_pipeline import model_paths
from library_pipeline.storage import digest, read, write
from qwen_search.profiles import default_qwen_profile
from search_mode import SearchSetupError, select_search


class SearchModeTests(unittest.TestCase):
    def setUp(self):
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.index = self.root/'semantic_index.sqlite'
        self.index.touch()
        environment = patch.dict(os.environ, {'THEOLOGIA_SEARCH_BACKEND': 'auto'})
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop('THEOLOGIA_SEARCH_PROFILE', None)

    def test_missing_profile_uses_regular_search_on_same_database(self):
        selected = select_search(self.index)
        self.assertEqual(selected.index, self.index)
        self.assertFalse(selected.semantic)
        self.assertIn('Using regular search', selected.notice)

    def test_forced_semantic_reports_missing_profile(self):
        with patch.dict(os.environ, {'THEOLOGIA_SEARCH_BACKEND': 'semantic'}):
            with self.assertRaisesRegex(SearchSetupError, 'Semantic search is required'):
                select_search(self.index)

    def test_frozen_search_uses_the_bundled_profile(self):
        with patch('sys.frozen', True, create=True), \
                patch('qwen_search.profiles.load_profile', side_effect=AssertionError), \
                patch('search_mode._check_semantic_setup'):
            selected = select_search(self.index)
        self.assertTrue(selected.semantic)
        self.assertEqual(selected.index, self.index)
        self.assertEqual(selected.profile.name, 'qwen')

    def test_existing_invalid_bundle_reports_repair(self):
        profile = default_qwen_profile(self.root)
        write(profile.active_path, {'index': 'different.sqlite'})
        with self.assertRaisesRegex(SearchSetupError, 'different SQLite library'):
            select_search(self.index)

    def test_missing_models_keeps_explicit_profiles_database(self):
        custom = self.root/'alternate'
        custom.mkdir()
        alternate = custom/'semantic_index.sqlite'
        alternate.touch()
        profile = default_qwen_profile(custom)
        active = {'index': 'semantic_index.sqlite', 'embedding_dir': 'vectors', 'threshold': .5}
        write(profile.active_path, active)
        ready_files = ['manifest.json', 'mapping.sqlite', 'vectors.npy']
        write(custom/'vectors'/'ready.json', {'files': dict.fromkeys(ready_files)})
        for name in ready_files:
            (custom/'vectors'/name).touch()
        with patch('qwen_search.profiles.load_profile', return_value=profile), \
                patch('search_mode.find_spec', return_value=None):
            result = select_search(self.index)
        self.assertEqual(result.index, alternate)
        self.assertIn('Python package is missing', result.notice)

    def test_configured_model_directory_overrides_default(self):
        with patch.object(model_paths, 'ROOT', self.root):
            with patch.dict(os.environ, {'THEOLOGIA_MODELS_DIR': ''}):
                self.assertEqual(model_paths.models_directory(), self.root/'models')
            configured = self.root/'checkpoints'
            with patch.dict(os.environ, {'THEOLOGIA_MODELS_DIR': str(configured)}):
                self.assertEqual(model_paths.models_directory(), configured)


class PublishBundleTests(unittest.TestCase):
    def test_rename_preserves_relative_paths_and_uses_same_vector_bytes(self):
        with TemporaryDirectory() as temporary:
            folder = Path(temporary)
            build = folder/'staging'
            build.mkdir()
            index = build/'semantic_index.sqlite'
            index.write_bytes(b'database')
            write(build/'index_manifest.json', {'index_path': str(index), 'kb_dir': str(build),
                                                'dataset_version': '2.0.0'})
            vectors = build/'vectors'
            vectors.mkdir()
            (vectors/'vectors.npy').write_bytes(b'vectors')
            write(vectors/'manifest.json', {'sqlite_sha256': 'sqlite', 'contract': {'dimension': 768}})
            write(vectors/'ready.json', {'status': 'ready', 'files': {
                'vectors.npy': digest('vectors'), 'manifest.json': 'previous',
            }})
            inactive = folder/'prepared-library'
            profile = SimpleNamespace(directory=inactive,
                                      active_path=inactive/'search_profiles'/'gte'/'active.json')
            publish_bundle(profile, index, vectors, {'version': 1, 'sqlite_sha256': 'sqlite'})
            active = folder/'generated'
            inactive.rename(active)
            binding = read(active/'search_profiles'/'gte'/'active.json')
            self.assertEqual(binding['index'], 'semantic_index.sqlite')
            self.assertEqual(binding['embedding_dir'], 'search_profiles/gte/vectors')
            vector_dir = active/binding['embedding_dir']
            self.assertEqual((vector_dir/'vectors.npy').read_bytes(), b'vectors')
            self.assertEqual(binding['dataset_version'], '2.0.0')
            self.assertEqual(read(vector_dir/'manifest.json')['dataset_version'], '2.0.0')
            self.assertEqual(read(vector_dir/'ready.json')['dataset_version'], '2.0.0')
            self.assertEqual(read(active/'index_manifest.json')['kb_dir'], '.')
