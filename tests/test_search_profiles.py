from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import PropertyMock, patch

from library_pipeline.profile_workflow import vector_directory
from library_pipeline.storage import write
from qwen_search.profiles import ModelSpec, contained, load_profile
from qwen_search.validation import choose_cutoff


class SearchProfileTests(unittest.TestCase):
    def test_profile_rejects_stale_cutoff_and_artifact_escape(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            path = root/'sample.search-profile.local.json'
            write(path, {'version': 1, 'name': 'sample', 'data_dir': 'data',
                         'embedding': {'adapter': 'qwen'}, 'reranker': {'adapter': 'qwen'},
                         'manual_cutoff': 0.45})
            profile = load_profile(path)
            with patch.object(type(profile), 'contract_hash', new_callable=PropertyMock, return_value='profile'):
                write(profile.active_path, {'version': 1, 'contract_hash': 'profile', 'threshold': 0.4,
                                            'index': 'semantic_index.sqlite', 'cutoff_status': 'manual_unvalidated'})
                with self.assertRaisesRegex(ValueError, 'manual cutoff changed'):
                    profile.active()
            with self.assertRaisesRegex(ValueError, 'relative search artifact'):
                contained(profile.directory, '../outside.sqlite')

    def test_same_dimension_checkpoints_use_separate_vector_generations(self):
        from types import SimpleNamespace
        with TemporaryDirectory() as folder:
            root = Path(folder)
            index = root/'semantic_index.sqlite'
            first = SimpleNamespace(adapter='sentence-transformers', passage_contract={'dimension': 768, 'model': 'one'})
            second = SimpleNamespace(adapter='sentence-transformers', passage_contract={'dimension': 768, 'model': 'two'})
            profile = SimpleNamespace(directory=root, embedding=first)
            before = vector_directory(index, 'sqlite', profile)
            self.assertEqual(before, vector_directory(index, 'sqlite', profile))
            profile.embedding = second
            self.assertNotEqual(before, vector_directory(index, 'sqlite', profile))

    def test_raw_reranker_cutoff_can_be_negative(self):
        raw = [{'label': 1, 'score': -1.5, 'rank_eligible': True},
               {'label': 0, 'score': -4.0, 'rank_eligible': True}]
        self.assertEqual(choose_cutoff({'global': raw, 'period': raw}), -1.5)
