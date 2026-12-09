# Local search libraries and model profiles

The source CLI, Qt, and Tk try Qwen automatically. Missing local model files,
packages, vectors, or a cutoff result in regular search of the same SQLite
library. When existing semantic files fail validation, the app reports the
repair needed. The packaged Windows app uses CPU Qwen automatically when both
models are installed. Rerun Windows setup to add or repair the models. If
Qwen is unavailable, the installed app uses regular search and displays why.

## Install the search library

Extract all parts of the matching data archive beside the source code.
Keep the SQLite file, manifest, and Qwen profile together in `generated/`.

```text
generated/
  semantic_index.sqlite
  index_manifest.json
  search_profiles/qwen/active.json
  search_profiles/qwen/vectors/
```

Close the app before replacing an existing library.
`python build_index.py --kb-dir <kb-directory>` can build a library for
regular search.

## Set up Qwen

Install the optional model dependencies with
`python -m pip install -r requirements-semantic.txt`. Store local checkpoints
under `models`, or set `THEOLOGIA_MODELS_DIR` to the folder that contains
both checkpoint directories.

```powershell
hf download Qwen/Qwen3-Embedding-0.6B --revision 97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3 --local-dir models/Qwen3-Embedding-0.6B
hf download Qwen/Qwen3-Reranker-0.6B --revision e61197ed45024b0ed8a2d74b80b4d909f1255473 --local-dir models/Qwen3-Reranker-0.6B
python -m qwen_search.record_snapshots
```

Use `THEOLOGIA_SEARCH_BACKEND=lexical` to explicitly choose regular search
and `THEOLOGIA_SEARCH_BACKEND=semantic` to require a prepared semantic
profile. The default setting is `auto`.

## Prepare and select another model pair

Install `sentence-transformers>=5.7,<6` in the same Python environment for
the alternate adapters. Download compatible local safetensors checkpoints.
Create a file named `gte.search-profile.local.json` beside `generated`:

```json
{
  "version": 1,
  "name": "gte",
  "data_dir": "generated",
  "embedding": {
    "adapter": "sentence-transformers",
    "model": "Alibaba-NLP/gte-modernbert-base",
    "path": "models/gte-modernbert-base",
    "dimension": 768,
    "max_tokens": 8192
  },
  "reranker": {
    "adapter": "cross-encoder",
    "model": "Alibaba-NLP/gte-reranker-modernbert-base",
    "path": "models/gte-reranker-modernbert-base",
    "max_tokens": 8192
  },
  "manual_cutoff": 0.0
}
```

Paths are relative to the profile file. Either model entry can be replaced
with `{"adapter": "qwen"}`. Use the name `qwen` for the default Qwen pair.
Set the query and passage prompts explicitly for alternate models that
require them.

```powershell
python prepare_library.py all --kb-dir <kb-directory> --profile gte.search-profile.local.json
$env:THEOLOGIA_SEARCH_PROFILE = "gte.search-profile.local.json"
python search.py --concept forgiveness --limit 10
python qt_gui.py
```

The preparation command builds SQLite when the KB changes. An embedder swap
generates compatible vectors. A reranker swap can reuse the same SQLite and
vectors. Each pair needs its own cutoff. The example uses an unvalidated
cutoff on the CrossEncoder logit scale. To calibrate from judgments, replace
`manual_cutoff` with `reference` pointing to a local full-block reference
JSON containing queries, passages, and judgments. Clear
`THEOLOGIA_SEARCH_PROFILE` to select the default Qwen pair again.

## Search behavior

Semantic search embeds the original query, takes up to twice the requested
limit by cosine similarity, and reranks full passages. The cutoff can leave
fewer results than requested. The GUI limits each historical period
independently. CLI `--limit N` applies to the whole result list by default
and applies per period with `--period-sections`.

Advanced Search keeps its AND/OR and metadata-only behavior. An author or
book OR condition can accept a retrieved passage below the semantic cutoff.
The index and vectors preserve full passages.
