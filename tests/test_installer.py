import hashlib
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from common import SemanticSearchError
from installer.public_library import PUBLIC_KB_SHA256, verify_public_library
from installer.stage_public import check_text
from library_pipeline.kb import SEARCH_INDEX_LAYOUT
from search_mode import SearchSelection, select_search


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class InstallerDefinitionTests(unittest.TestCase):
    def test_packaging_definitions_include_runtime_payload(self):
        spec = (PROJECT_ROOT / "installer" / "TheologiaSearch.spec").read_text(encoding="utf-8")
        iss = (PROJECT_ROOT / "installer" / "TheologiaSearch.iss").read_text(encoding="utf-8")
        build_script = (PROJECT_ROOT / "installer" / "build_installer.ps1").read_text(encoding="utf-8")
        verifier = (PROJECT_ROOT / "installer" / "verify_package.py").read_text(encoding="utf-8")
        self.assertIn('transformers.models.qwen3.modeling_qwen3', spec)
        self.assertIn('generated', build_script)
        self.assertIn('semantic_index.sqlite', verifier)
        self.assertNotIn('morphology_terms.json', spec)
        self.assertNotIn('concept_query_lexicon.json', spec)
        self.assertNotIn('author_periods.json', spec)
        self.assertIn('assets', spec)
        self.assertIn('console=False', spec)
        self.assertIn('PrivilegesRequired=lowest', iss)
        self.assertIn('Theologia Search Setup', iss)
        self.assertIn('--self-test', build_script)
        self.assertIn('--self-test-semantic', build_script)
        self.assertIn('DiskSpanning=yes', iss)
        self.assertIn('dataset_version', verifier)
        self.assertIn('obsolete_resources', verifier)
        self.assertNotIn('morphology_config_digest', verifier)
        self.assertIn('evidence_mentioned_authors', verifier)

    def test_packaged_source_statistics_match_manifest(self):
        library = os.environ.get("THEOLOGIA_TEST_LIBRARY_DIR")
        if not library:
            self.skipTest("Set THEOLOGIA_TEST_LIBRARY_DIR to test a release library.")
        data = Path(library)
        database, manifest_path = data / "semantic_index.sqlite", data / "index_manifest.json"
        if not database.is_file() or not manifest_path.is_file():
            self.fail("The release library is missing its SQLite file or index manifest.")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        verify_public_library(database)
        with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as con:
            sqlite_version = con.execute(
                "SELECT value FROM metadata WHERE key = 'dataset_version'"
            ).fetchone()[0]
            self.assertEqual(manifest["evidence_count"], con.execute("SELECT COUNT(*) FROM evidence").fetchone()[0])
            self.assertEqual(manifest["author_period_count"], con.execute("SELECT COUNT(*) FROM author_periods").fetchone()[0])
            self.assertEqual(manifest["dataset_version"], sqlite_version)
            self.assertGreaterEqual(con.execute("SELECT COUNT(*) FROM sources").fetchone()[0], 287)
            tables = {row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            self.assertFalse({name for name in tables if name.startswith("kb_")})
            self.assertNotIn("morphology_forms", tables)
            self.assertNotIn("evidence_morphology", tables)
            self.assertNotIn("morphology_stats", tables)

    def test_public_gate_requires_approved_database_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "library.sqlite"
            with closing(sqlite3.connect(path)) as con, con:
                con.execute("CREATE TABLE metadata(key, value)")
                con.execute("INSERT INTO metadata VALUES ('kb_snapshot_sha256', ?)", (PUBLIC_KB_SHA256,))
                con.execute("INSERT INTO metadata VALUES ('search_index_layout', ?)", (SEARCH_INDEX_LAYOUT,))
                con.execute("CREATE TABLE evidence(author)")
                con.execute("INSERT INTO evidence VALUES ('Public Author')")
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            with patch("installer.public_library.PUBLIC_SQLITE_SHA256", digest):
                verify_public_library(path)
                with closing(sqlite3.connect(path)) as con, con:
                    con.execute("INSERT INTO evidence VALUES ('Unapproved Author')")
                with self.assertRaisesRegex(ValueError, "does not match the approved public release"):
                    verify_public_library(path)
            with closing(sqlite3.connect(path)) as con, con:
                con.execute("CREATE TABLE kb_occurrence_locations(payload_json TEXT)")
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            with patch("installer.public_library.PUBLIC_SQLITE_SHA256", digest):
                with self.assertRaisesRegex(ValueError, "without auxiliary KB schema"):
                    verify_public_library(path)

    def test_public_staging_rejects_absolute_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "receipt.json"
            for value in (r"Q:\local\scratch", r"\\machine\share\file", "/home/example/project"):
                with self.subTest(value=value):
                    path.write_text(json.dumps({"path": value}), encoding="utf-8")
                    with self.assertRaisesRegex(ValueError, "Personal build path"):
                        check_text(path)
            for value in ("generated/search_profiles/qwen", "https://huggingface.co/Qwen/model"):
                with self.subTest(value=value):
                    path.write_text(json.dumps({"path": value}), encoding="utf-8")
                    check_text(path)

    def test_installed_auto_mode_falls_back_on_invalid_setup(self):
        with tempfile.TemporaryDirectory() as directory, patch("sys.frozen", True, create=True):
            index = Path(directory) / "library.sqlite"
            index.touch()
            with patch.dict("os.environ", {"THEOLOGIA_SEARCH_BACKEND": "auto"}):
                with patch("search_mode._check_semantic_setup", side_effect=ValueError("bad model")):
                    selection = select_search(index)
            self.assertEqual(selection.index, index)
            self.assertFalse(selection.semantic)
            self.assertIn("Using regular search", selection.notice)

    def test_installed_auto_mode_retries_regular_search_after_model_load_failure(self):
        selection = SearchSelection(Path("library.sqlite"), profile=object())

        def lexical(connection, query, lexicon):
            self.assertEqual(connection, "open public index")
            return query, lexicon

        with patch("sys.frozen", True, create=True), patch.dict("os.environ", {"THEOLOGIA_SEARCH_BACKEND": "auto"}):
            with patch.object(SearchSelection, "bind", return_value=self.failing_semantic_search):
                result, notice = selection.run_gui(lexical, "open public index", "forgiveness", {"regular": True})
        self.assertEqual(result, ("forgiveness", {"regular": True}))
        self.assertIn("checkpoint could not load", notice)

    @staticmethod
    def failing_semantic_search(*args, **kwargs):
        raise SemanticSearchError("checkpoint could not load")


if __name__ == "__main__":
    unittest.main()
