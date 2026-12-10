"""Validate a prepared PyInstaller payload before Inno Setup runs."""

from __future__ import annotations

from contextlib import closing
import json
import sqlite3
import sys
from pathlib import Path

try:
    from .public_library import verify_public_library
except ImportError:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from public_library import verify_public_library


def main() -> int:
    payload = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("dist/TheologiaSearch")
    resources = payload / "_internal" if (payload / "_internal").is_dir() else payload
    required = [
        payload / "TheologiaSearch.exe",
        resources / "README.txt",
        resources / "assets" / "png",
        resources / "assets" / "fonts",
        resources / "license" / "LICENSE.txt",
        resources / "license" / "THIRD-PARTY-NOTICES.txt",
        resources / "license" / "OFL-Cinzel.txt",
        resources / "license" / "OFL-EBGaramond.txt",
        resources / "license" / "CCEL-Copyright-Policy.txt",
        resources / "generated" / "semantic_index.sqlite",
        resources / "generated" / "index_manifest.json",
        resources / "generated" / "search_profiles" / "qwen" / "active.json",
        resources / "generated" / "search_profiles" / "qwen" / "vectors" / "manifest.json",
        resources / "generated" / "search_profiles" / "qwen" / "vectors" / "mapping.sqlite",
        resources / "generated" / "search_profiles" / "qwen" / "vectors" / "ready.json",
        resources / "generated" / "search_profiles" / "qwen" / "vectors" / "vectors.npy",
        resources / "model-receipts" / "embedding_snapshot.json",
        resources / "model-receipts" / "reranker_snapshot.json",
        resources / "sqlite3.dll",
    ]
    missing = [str(path) for path in required if not path.exists()]
    if missing:
        print("Missing packaged files:")
        print("\n".join(missing))
        return 1
    library = resources / "generated"
    expected_library = {path for path in required if path.is_relative_to(library)}
    extra_library = {path for path in library.rglob("*") if path.is_file()} - expected_library
    if extra_library:
        print("Unexpected packaged library files:")
        print("\n".join(str(path.relative_to(library)) for path in sorted(extra_library)))
        return 1
    if any(payload.rglob("*.safetensors")) or any(payload.rglob("torch_cuda.dll")):
        print("The public installer must contain CPU Torch and download the Qwen checkpoints during setup.")
        return 1
    obsolete_resources = [
        resources / "concept_query_lexicon.json",
        resources / "morphology_terms.json",
        resources / "author_periods.json",
    ]
    present_obsolete = [str(path) for path in obsolete_resources if path.exists()]
    if present_obsolete:
        print("Obsolete packaged resources remain:")
        print("\n".join(present_obsolete))
        return 1
    forbidden_names = {
        "morphology.py",
        "morphology_terms.json",
        "concept_query_lexicon.json",
        "author_periods.json",
    }
    packaged_forbidden = sorted(
        str(path.relative_to(payload))
        for path in payload.rglob("*")
        if path.is_file() and path.name in forbidden_names
    )
    if packaged_forbidden:
        print("Obsolete packaged files remain:")
        print("\n".join(packaged_forbidden))
        return 1

    try:
        verify_public_library(resources / 'generated' / 'semantic_index.sqlite')
    except (sqlite3.Error, ValueError) as error:
        print(error)
        return 1

    manifest = json.loads((resources / "generated" / "index_manifest.json").read_text(encoding="utf-8"))
    uri = (resources / "generated" / "semantic_index.sqlite").resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as con:
        metadata = dict(con.execute("SELECT key, value FROM metadata").fetchall())
        evidence_count = con.execute("SELECT COUNT(*) FROM evidence").fetchone()[0]
        source_count = con.execute("SELECT COUNT(*) FROM sources").fetchone()[0]
        author_count = con.execute("SELECT COUNT(*) FROM author_periods").fetchone()[0]
        con.execute("SELECT author_norm FROM evidence_mentioned_authors LIMIT 1").fetchone()
        tables = {row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        con.execute("SELECT evidence_id FROM evidence LIMIT 1").fetchone()
        pagination = manifest.get("pagination")
        if pagination:
            if "page_locations" not in tables:
                print("Packaged index is missing its pagination extension")
                return 1
            for key, field in [("pagination_schema_version", "schema_version"),
                               ("pagination_sha256", "sha256"), ("pagination_page_count", "page_count")]:
                if metadata.get(key) != str(pagination.get(field)):
                    print(f"Packaged pagination mismatch: {key}")
                    return 1
            if con.execute("SELECT COUNT(*) FROM page_locations").fetchone()[0] != pagination["page_count"]:
                print("Packaged pagination page count mismatch")
                return 1
            if "display_labels" in pagination:
                try:
                    stored_labels = json.loads(metadata.get("pagination_display_labels") or "null")
                except ValueError:
                    stored_labels = None
                if stored_labels != pagination["display_labels"]:
                    print("Packaged pagination label descriptions mismatch")
                    return 1
    manifest_version = manifest.get("dataset_version")
    sqlite_version = metadata.get("dataset_version")
    if manifest.get("search_index_layout") != metadata.get("search_index_layout"):
        print("The packaged index and manifest disagree on the search layout.")
        return 1
    if not manifest_version:
        print("Manifest missing dataset_version")
        return 1
    if not sqlite_version:
        print("SQLite metadata missing dataset_version")
        return 1
    if manifest_version != sqlite_version:
        print(
            "Dataset version mismatch: "
            f"manifest={manifest_version!r}, SQLite={sqlite_version!r}"
        )
        return 1
    profile_dir = resources / "generated" / "search_profiles" / "qwen"
    for path in (profile_dir / "active.json", profile_dir / "vectors" / "manifest.json",
                 profile_dir / "vectors" / "ready.json"):
        if json.loads(path.read_text(encoding="utf-8")).get("dataset_version") != sqlite_version:
            print(f"Packaged search profile version mismatch in {path.name}")
            return 1
    forbidden_tables = {"morphology_forms", "evidence_morphology", "morphology_stats"}
    if tables & forbidden_tables:
        print(f"Obsolete morphology tables remain: {sorted(tables & forbidden_tables)}")
        return 1
    expected = {
        "evidence_count": evidence_count,
        "author_period_count": author_count,
    }
    for key, value in expected.items():
        if manifest.get(key) != value:
            print(f"Manifest mismatch for {key}: {manifest.get(key)!r} != {value!r}")
            return 1
    print(
        f"Package verified: dataset {manifest_version}, {author_count} authors, "
        f"{source_count} volumes, {evidence_count} evidence records"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
