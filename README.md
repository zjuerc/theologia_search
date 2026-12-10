# Theologia Search

Download the latest release [here](https://github.com/zjuerc/theologia_search/releases/).

Theologia Search finds and ranks cited passages from a local collection of
Christian theological books. It supports [Qwen semantic search](#qwen-semantic-search)
and regular word-based search over a SQLite index. Both return passages you can
trace to their sources.

This folder is the retrieval and application layer. The factual knowledge base
is maintained separately and supplies the source evidence, citations, and
metadata used to build the index.

## 1. Project Overview

### Aim

The project makes a large historical theology collection searchable and brings
passages from different periods into view for comparison.

### Current database

The current primary index contains:

- 66 author-period records.
- 287 indexed source volumes.
- 277 volumes with evidence records.
- 118,242 evidence records.
- 882 registered search terms.
- 5,061 mentioned-author links covering 60 distinct mentioned authors.
- Three historical result groups:
  - Before the Council of Nicaea, up to 325 AD.
  - After the Council of Nicaea and before the Reformation, 326-1516 AD.
  - After the Reformation, 1517 AD and later.

For a complete author and volume listing, see [CATALOG.txt](CATALOG.txt).

### External knowledge base

The source knowledge base is maintained separately in the
[Christian Theology Knowledge Base repository](https://github.com/zjuerc/christianity_knowledge_base).
Download the latest generated KB release from its
[GitHub Releases page](https://github.com/zjuerc/christianity_knowledge_base/releases/latest)
when rebuilding the SQLite index or working with the source evidence.

### What users receive

Users receive ranked evidence passages with source title, author, heading,
snippet, evidence ID, and context actions. The GUI applies the selected result
limit independently within each historical period. Advanced search can
combine concept, author, mentioned author, period, book, and chapter metadata.

The work author and mentioned author are separate concepts. A passage in
Augustine's *City of God* that discusses Origen remains attributed to Augustine
for historical grouping and period classification, while Origen remains
searchable through the Mentioned author field.

The installer contains the searchable index and application resources. It does
not contain the raw knowledge-base repository or original book PDFs.

### Qwen semantic search

Semantic search can find passages that discuss the idea in your query using
different words. When Qwen is available, enter a term, a short phrase, or a
question in the usual search field or pass it to the CLI with `--concept`.
By default, the app uses regular word-based search when the local Qwen models
are missing. The Qwen models work in two stages.

1. **The embedder finds candidate passages.** Each indexed passage has a
   precomputed embedding, a list of numbers that represents its meaning. Qwen
   turns your query into the same kind of embedding and compares it with the
   passage embeddings. This comparison, called *cosine similarity*, gives
   higher scores to vectors that point in similar directions. The app keeps up
   to twice the requested result limit as candidates.
2. **The reranker checks each candidate against the query.** Qwen scores the
   query and full indexed passage together to judge how well the passage
   addresses the query. For a plain concept search, the app drops candidates
   below the relevance cutoff, orders the rest by reranker score, and returns
   up to the requested limit. The reranker only sees the shortlist, so a
   relevant passage can be missed at either stage.

With a GUI limit of `10`, this means up to 20 candidates and up to 10 results
in each historical period. In the CLI, `--limit 10` applies across the whole
search by default. Add `--period-sections` to apply the same limit to each
period. A cutoff can leave a group with fewer results or none at all.

For example, the question `How are faith and good works related?` could
shortlist a passage that describes *obedience as the fruit of faith*. The
reranker can put that passage ahead of one that merely lists the words
*faith* and *works* because the first passage addresses the relationship.
This example illustrates how the search works. Actual results depend on the
indexed passages and any filters you apply.

A **Qwen** score on a result card estimates relevance to the current query.
Open the cited passage in context to check what the author actually argues.
In Advanced Search, a shortlisted passage can also qualify through a metadata
`OR` condition, such as a matching author, and is shown as **Metadata match**
if it falls below the semantic cutoff.

### Search policy

- Regular search uses deterministic query expansion and mechanical grammatical
  variants.
- No generated theological summaries or conclusions are stored.
- An external lexicon may be supplied explicitly for experiments; no bundled lexicon is required.
- SQLite is a generated index and should be rebuilt from the KB rather than
  edited manually.

## 2. Build and Install

Build the Windows x64 installer on `master` using the approved public bundle
under `generated`. See the [installer build instructions](installer/BUILD.md)
for the CPU packaging environment and build command.

Precompiled installers and separately downloadable SQLite datasets are
available on the [Theologia Search GitHub Releases page](https://github.com/zjuerc/theologia_search/releases/latest).

The installer includes the Python and CPU inference runtimes, PySide6 and
Qt, the public SQLite library, and its precomputed vectors. During setup,
select **Download Qwen semantic search** to fetch about 2.4 GB of model files.
With Qwen installed, the Search button uses semantic search automatically.
You can skip the download and use regular search, or rerun setup to add Qwen.

### Licensing

Theologia Search is distributed under the non-commercial terms in
[`license/LICENSE.txt`](license/LICENSE.txt). Third-party font terms and CCEL
copyright information are documented in [`license/THIRD-PARTY-NOTICES.txt`](license/THIRD-PARTY-NOTICES.txt).
The generated SQLite database includes indexed content derived in part from
CCEL editions. Those third-party materials remain subject to their own
licenses and rights.

### Install and distribute

The installer uses a per-user default location under:

```text
%LOCALAPPDATA%/Theologia Search
```

The user can choose another installation directory in the wizard. The installer
creates a Start Menu shortcut and offers an optional Desktop shortcut. It also
registers a normal Windows uninstaller.

Download the setup executable and every numbered setup data file from the
same release. Put them in one folder and run the executable. [Theologia Search releases](https://github.com/zjuerc/theologia_search/releases/latest)

## 3. Using the Installed Qt GUI

The packaged application launches as `TheologiaSearch.exe`. The Python
development launch is described in the next section.

![Theologia Search Qt window with numbered dotted callouts](assets/screenshots/qt_gui_main_dotted.png)

The screenshot uses numbered dotted callouts without overlaid explanatory text.
The numbered areas are:

1. Search field.
2. Result limit. The limit applies independently to each historical section.
3. Search button.
4. Advanced search button.
5. Search history.
6. Historical period sections.
7. A result card with citation, author, heading, quality, and snippet.
8. Full-context action.
9. Application status.

### Search by concept

1. Enter a word, phrase, or question in the Search field, such as `grace` or
   `How are faith and good works related?`.
2. Choose a result limit. A limit of `10` means up to 10 results in each
   historical period.
3. Select Search or press Enter.
4. Read the period columns independently. An empty column means the search
   returned no results for that period with the current query and filters.

### Result details

- **Source** identifies the indexed volume.
- **Author** is the work or evidence author used for historical grouping.
- **Heading** identifies the chapter or section when available.
- **Quality** shows the Qwen reranker score for semantic matches. Regular
  search uses labels for literal, structural, and curated-term matches.
- **Snippet** previews the passage and highlights matching words when present.
- **Read Full Text** opens the surrounding source context from the index.

Search history appears in the left panel. It is saved per Windows user at:

```text
%LOCALAPPDATA%/Theologia Search/gui_search_history.json
```

History is separate from the read-only bundled database. Clearing history does
not change the index.

### Advanced search

Select Advanced to combine metadata fields with a concept search. The available
fields are:

- **Concept or phrase** is the text query to match against indexed passages.
- **Author**: the work or evidence author.
- **Mentioned author**: a person discussed in the evidence, separate from the
  work author.
- **Period**: the historical period of the work author.
- **Book**: source volume or book title.
- **Chapter**: chapter or section heading.

Each metadata field has an `AND` or `OR` connector. `AND` requires the selected
metadata branches to match together. `OR` accepts a row when at least one
branch matches. Text fields use case-insensitive token-substring matching.
Numeric chapter terms use complete-token matching, so chapter `29` does not
match chapter `129`.

Metadata-only searches are supported. The GUI displays historical period
sections independently.

### Reading historical results correctly

Historical grouping follows the work author. Mentioned or discussed authors do
not change the period of the work. For example, Origen can appear in the
Mentioned author field for a passage from Augustine's *City of God*, but the
result remains in the Nicene-to-Reformation grouping because Augustine wrote the
work after Nicaea.

## 4. Python GUI Development and Debugging

### Install GUI dependencies

```powershell
python -m pip install -r ./requirements-gui.txt
```

### Launch the Qt GUI

From this folder:

```powershell
python ./qt_gui.py
```

The Qt GUI and CLI read the library from:

```text
generated/semantic_index.sqlite
generated/index_manifest.json
generated/search_profiles/qwen/
```

For a fresh source checkout, download the data archive from the matching
release and extract it with 7-Zip into the source folder. The archive creates `generated/` with
the SQLite database, the matching manifest, and Qwen vectors. See
[local search setup](LOCAL_SEARCH.md) for the optional models.
[Theologia Search releases](https://github.com/zjuerc/theologia_search/releases/latest)

Both files contain the same embedded `dataset_version`. The version is a
release label, not part of either filename. After downloading or replacing a
dataset, print both values from the repository root:

```powershell
python -c 'import json,sqlite3; m=json.load(open("generated/index_manifest.json",encoding="utf-8")); c=sqlite3.connect("generated/semantic_index.sqlite"); print("Manifest:", m.get("dataset_version")); print("SQLite:", c.execute("select value from metadata where key=''dataset_version''").fetchone()[0])'
```

The two values must match. Do not edit only the manifest to make an unrelated
SQLite file appear valid; the manifest and database must be generated or
distributed as a matched pair.

### Downloading a newer released dataset

1. Download the data archive from the corresponding release.
   [Theologia Search releases](https://github.com/zjuerc/theologia_search/releases/latest)
2. Close Theologia Search and back up your existing `generated/` folder.
3. Extract the archive beside the application so that the database, manifest,
   and vector files come from the same release.
4. Open the manifest and confirm its `dataset_version`.
5. Run the command above and confirm the SQLite value is identical.
6. Check synchronization:

```powershell
python ./check_index_sync.py
```

7. Run the search tests before launching the GUI:

```powershell
python -m unittest discover -s tests -q
```

Alternatively, keep the database elsewhere and pass its full path with the
CLI `--index` option or the Python `index_path` argument. The packaged
installer already includes the SQLite database and does not require this
separate setup step.

### Launch the legacy Tkinter GUI

```powershell
python ./gui.py
```

The Tkinter interface remains available as a fallback. The Qt interface is the
packaged and recommended desktop application.

### Use an external index from Python

The GUI helpers accept an explicit index path. This is useful when the database
is stored outside the repository:

```python
from pathlib import Path
from gui import run_search

output = run_search(
    "grace",
    index_path=Path(r"..\data\semantic_index.sqlite"),
    period_sections=True,
    limit=10,
)
for row in output.results:
    print(row["evidence_id"], row["author"], row["snippet"])
```

For the CLI, use the same external database with `--index`:

```powershell
python ./search.py --index "../data/semantic_index.sqlite" --concept "grace"
```

### Debugging checklist

- **Missing semantic index**: place `semantic_index.sqlite` under `generated/`,
  or pass an explicit external path.
- **Stale manifest**: run `check_index_sync.py` and rebuild the index.
- **SQLite error or damaged index**: replace the database with a fresh build;
  do not patch the SQLite file manually.
- **PySide6 import error**: install `requirements-gui.txt` in the Python
  environment used to launch the GUI.
- **Startup resource error**: confirm the assets, manifest, and database
  paths are beside the source or packaged application.
- **History permission error**: confirm the current Windows user can write to
  `%LOCALAPPDATA%/Theologia Search`.

Run the regression tests with:

```powershell
python -m unittest discover -s tests -q
```

## 5. CLI and Python API

### Basic CLI search

```powershell
python ./search.py --concept "grace" --period-sections --limit 10
```

Useful examples:

```powershell
# Show deterministic expansion in regular search
python ./search.py --concept "relationship between three persons in trinity" --period-sections --cluster-results --show-expansion --limit 10

# Show the active search plan
python ./search.py --concept "animal soul" --show-query-plan

# Filter by work author
python ./search.py --concept "grace" --author "Augustine of Hippo" --limit 10

# Filter by mentioned or discussed author
python ./search.py --concept "doctrine" --mentioned-author "Origen" --limit 10

# Filter by source ID, source title, PDF path, or unique substring
python ./search.py --concept "grace" --source "NPNF1_02" --limit 10

# Filter by heading or outline section
python ./search.py --concept "grace" --section "City of God" --limit 10

# Emit machine-readable JSON Lines
python ./search.py --concept "grace" --period-sections --jsonl --limit 10

# Omit snippets from readable output
python ./search.py --concept "grace" --no-snippet --limit 10

# Add corpus-derived neighboring terms in regular search
python ./search.py --concept "trinity" --cooccurrence-expansion --show-expansion

# Show recurring nearby phrases for human review
python ./search.py --concept "animal soul" --show-discovered-phrases
```

The CLI supports `--source`, `--author`, `--authors`,
`--mentioned-author`, `--mentioned-authors`, `--section`, `--limit`,
`--candidate-limit`, `--period-sections`, `--cluster-results`,
`--show-expansion`, `--show-query-plan`, `--show-discovered-phrases`,
`--cooccurrence-expansion`, `--jsonl`, `--no-snippet`, and
`--rebuild-index`.

With Qwen active, `--show-query-plan` shows the semantic search plan.
The `--candidate-limit`, `--lexicon`, and `--cooccurrence-expansion` options
apply to regular search.

The full combination of advanced metadata fields is available through the Qt
dialog and Python API. The CLI's `--section` option is the direct command-line
heading/chapter filter.

### Python API

The regular search API is in `search.py`:

- `search_concept(...)`: search one concept against a database connection.
- `search_concept_by_period(...)`: return independent period-grouped results.
- `search_advanced(...)`: combine concept and metadata criteria.
- `search_advanced_by_period(...)`: run advanced search independently by period.
- `AdvancedSearchCriteria`: structured concept, author, mentioned-author,
  period, book, chapter, and connector inputs.
- `load_lexicon(...)`: load an optional caller-supplied query expansion file;
  with no path it returns an empty lexicon.
- `validate_advanced_criteria(...)`: validate advanced criteria.
- `configure_search_connection(...)`: configure SQLite search behavior.

Mechanical inflections and irregular grammatical variants are generated by
`common.py` at query time. No morphology configuration or bundled concept
lexicon is loaded during startup. Callers may pass an external lexicon to
`load_lexicon()` and the search functions when experimenting with explicit
retrieval expansions.

Typical integration code:

```python
import json
import sqlite3
from pathlib import Path

import search

index_path = Path("generated/semantic_index.sqlite")
lexicon = search.load_lexicon()
with sqlite3.connect(index_path) as con:
    con.row_factory = sqlite3.Row
    groups, expansion = search.search_concept_by_period(
        con,
        "grace",
        lexicon,
        limit=10,
    )
    for group in groups:
        for row in group["results"]:
            print(json.dumps({
                "period": group["period_id"],
                "evidence_id": row["evidence_id"],
                "author": row["author"],
                "source_title": row["source_title"],
                "heading": row["heading"],
                "snippet": row["snippet"],
                "score": row["concept_score"],
            }, ensure_ascii=False))
```

Result rows preserve source-faithful fields including `evidence_id`,
`source_id`, `source_title`, `pdf_file`, `author`,
`author_period_id`, `author_period_label`, `mentioned_authors`,
`page_number`, `heading`, `outline_path`, `verbatim_text`, and
`snippet`. Diagnostic fields include `concept_score`, `quality_label`,
`quality_grade`, `matched_raw_terms`, `matched_registered_terms`,
`matched_lemmas`, `matched_morphology_forms`,
`matched_term_families`, `raw_phrase_matches`, and
`proximity_matches`.

### Future AI integration

An AI application can use this API as a retrieval and citation layer:

1. Send the user's question or concept to deterministic search.
2. Apply author, mentioned-author, period, book, or chapter filters when known.
3. Pass returned evidence text and citation fields to the AI as context.
4. Require citations using `evidence_id`, author, source title, heading, and
   snippet.

The AI should treat scores as ranking signals, not truth values. It should not
invent claims when no evidence is returned, and it should preserve the
work-author versus mentioned-author distinction.

## 6. Updating the SQLite Index from the External KB

The factual knowledge base is maintained in a separate repository. This
repository reads that KB and creates a generated SQLite retrieval index. The
search project does not edit `christian_kb_*` source files.

### Standard rebuild

Assuming the KB repository is available at a relative path such as
`../knowledge_base`:

```powershell
python ./build_index.py --kb-dir "../knowledge_base"
```

The default output is:

```text
generated/semantic_index.sqlite
generated/index_manifest.json
```

The default layer is `primary`. Other supported layers are:

```powershell
python ./build_index.py --kb-dir "../knowledge_base" --layer extended
python ./build_index.py --kb-dir "../knowledge_base" --layer archival
python ./build_index.py --kb-dir "../knowledge_base" --layer all
```

### Check and synchronize

Check whether the current SQLite index matches the KB:

```powershell
python ./check_index_sync.py --kb-dir "../knowledge_base"
```

Rebuild automatically when the index is missing or stale:

```powershell
python ./check_index_sync.py --kb-dir "../knowledge_base" --sync
```

The check compares schema, builder version, KB generation timestamp, layer,
author-period metadata, and other manifest values. It does not patch the SQLite
file in place.

### After a rebuild

1. Confirm the manifest and evidence counts.
2. Run the full regression suite.
3. Run representative regular and advanced searches.
4. Verify author and mentioned-author behavior.
5. Run `check_index_sync.py` again.
6. For a public release, prepare the approved SQLite and its matching Qwen vectors
   under `generated`. Follow the [installer build instructions](installer/BUILD.md).

When building a newer dataset release, first update the `DATASET_VERSION`
constant in `build_index.py`, for example from `1.0.0` to `1.1.0`:

```python
DATASET_VERSION = "1.1.0"
```

Then rebuild from the external KB:

```powershell
python ./build_index.py --kb-dir "../knowledge_base"
```

The build regenerates the normal paths `generated/semantic_index.sqlite` and
`generated/index_manifest.json`, writing the same configured version into both.
Confirm the two embedded values with the command in the source-checkout
section, run synchronization and regression tests, and rebuild the installer
if the new dataset will be distributed. The runtime checks only that the two
embedded values agree; it does not require a particular version number or a
versioned filename.

Do not manually edit the SQLite database to correct KB attribution or metadata.
Fix the source KB or its builder, rebuild the affected KB data, and then rebuild
the search index.
## Explicit page locations

Displayed names are **PDF file page**, **Header/footer page**, and **Printed book
reference** (pluralized for multiple values). The KB and index manifests store
their definitions in `pagination.display_labels`; SQLite stores the same mapping
in `metadata.pagination_display_labels`. Existing record fields remain compatible.
For a label-only update, run `pagination.py --labels-only` after refreshing the
KB's descriptions. This refuses pagination-row rewrites and never rebuilds indexes.

All `page_number` / `page_start` / `page_end` values are 1-based PDF file
positions. Standard and advanced search responses also expose `page_locations`,
which keeps Header/footer page numbers and printed book references in the margin
separate for every page spanned by the evidence. Result cards, explanations,
context views, and copied context show explicitly labeled numbering systems.
The context window's **Copy citation** button copies these labels with the author,
source, heading, and evidence ID.
Printed book references describe the cited PDF pages; they are not inferred
pinpoints within a passage. The legacy `printed_page_number(s)` extraction
fields remain available but are not used as verified display labels.

After updating the KB's pagination, update an existing index without rebuilding:

```powershell
python .\pagination.py --kb-dir "..\knowledge_base"
python .\check_index_sync.py
```

Alternatively, `check_index_sync.py --sync-pagination` installs only pagination
metadata. The migration requires a compatible existing index, backs it up, and
never rebuilds evidence, terms, or full-text search tables. Repeating it with the
same metadata is a no-op. Future intentional `build_index.py` runs import the
extension automatically. Existing indexes without the extension remain readable
and show printed numbering as unavailable rather than guessing from legacy data.
The optional extension has its own schema version and SHA-256 digest.
