"""Project KB relationships and provenance into the search index."""
from collections import Counter
import csv
import json
from pathlib import Path
import shutil
import sqlite3
from .storage import canonical, digest, event, file_hash, read, write

SUPPORT_SCHEMA_VERSION = '2.0.0'
SEARCH_INDEX_LAYOUT = 'search-only-v1'
EVIDENCE_LAYERS = {
    'core_primary_evidence': 'primary',
    'extended_evidence': 'extended',
    'archival_evidence': 'archival',
}
PAYLOAD_CATEGORIES = {
    'author_registry', 'author_evidence', 'sections', 'scripture_concordance',
    'term_concordance', 'crossbook_evidence', 'id_redirects',
}
INDEXED_CATEGORIES = {*EVIDENCE_LAYERS, *PAYLOAD_CATEGORIES}

CATEGORIES = {
    'archival_evidence', 'author_evidence', 'core_primary_evidence',
    'crossbook_evidence', 'extended_evidence', 'id_redirects', 'page_blocks',
    'page_locations', 'pages', 'scripture_concordance', 'sections',
    'source_packages_manifest', 'source_registry', 'sources', 'term_catalog',
    'term_concordance', 'term_registry',
}
SUPPORT = {
    'author_registry.json': 'author_registry',
    'author_attribution_reviews.jsonl': 'attribution_reviews',
    'term_requests.json': 'term_requests',
    'term_discovery_anchors.json': 'discovery_anchors',
    'christian_kb_manifest.json': 'manifest',
    'christian_kb_manifest.md': 'documentation',
}
COUNT_KEYS = {
    'core_primary_evidence': 'evidence_primary', 'extended_evidence': 'evidence_extended',
    'archival_evidence': 'evidence_archival', 'author_evidence': 'author_evidence_rows',
    'crossbook_evidence': 'crossbook_rows', 'id_redirects': 'id_redirects',
    'page_blocks': 'page_blocks', 'pages': 'pages', 'sections': 'sections',
    'scripture_concordance': 'scripture_concordance_rows',
    'term_concordance': 'term_concordance_rows', 'term_registry': 'registered_literal_terms',
    'term_catalog': 'literal_terms', 'source_registry': 'sources', 'sources': 'sources',
    'source_packages_manifest': 'sources',
}


def input_members(kb):
    kb = Path(kb).resolve()
    manifest = read(kb / 'christian_kb_manifest.json')
    actual = set(manifest['files'])
    if actual != CATEGORIES:
        raise ValueError(f'Unmapped/missing KB categories: {actual ^ CATEGORIES}')
    members = dict(SUPPORT)
    for category, names in manifest['files'].items():
        for name in names:
            if (not isinstance(name, str) or Path(name).name != name or '\\' in name
                    or ':' in name or name in ('.', '..')):
                raise ValueError('Unsafe KB member: ' + str(name))
            if name in members and members[name] != category:
                raise ValueError('KB member occurs in different categories: ' + name)
            members[name] = category
    for name in members:
        path = kb / name
        if not path.is_file() or not path.resolve().is_relative_to(kb):
            raise ValueError('Missing or external KB member: ' + name)
    return manifest, dict(sorted(members.items()))


def inventory(kb):
    manifest, members = input_members(kb)
    files = {n: {'category': c, 'sha256': file_hash(Path(kb) / n),
                 'bytes': (Path(kb) / n).stat().st_size} for n, c in members.items()}
    return {'manifest': manifest, 'files': files, 'fingerprint': digest(files)}


def freeze(kb, target, expected):
    target = Path(target)
    target.mkdir(parents=True, exist_ok=True)
    for name, meta in expected['files'].items():
        destination = target / name
        if not destination.exists() or file_hash(destination)!=meta['sha256']:
            temporary=destination.with_name(destination.name+'.copying')
            shutil.copyfile(Path(kb)/name,temporary)
            if file_hash(temporary)!=meta['sha256']:raise ValueError('Source changed during snapshot copy: '+name)
            temporary.replace(destination)
        if file_hash(destination) != meta['sha256']:
            raise ValueError('Snapshot copy changed: ' + name)
    if inventory(kb)['fingerprint'] != expected['fingerprint']:
        raise ValueError('KB changed during snapshot creation; retry with a fresh snapshot')
    write(target.parent / 'snapshot.json', expected)


def records(path):
    path = Path(path)
    if path.suffix == '.jsonl':
        with path.open(encoding='utf-8') as stream:
            for line in stream:
                if line.strip():
                    yield json.loads(line)
    elif path.suffix == '.csv':
        with path.open(encoding='utf-8', newline='') as stream:
            yield from csv.DictReader(stream)
    elif path.suffix == '.json':
        value = read(path)
        yield from value if isinstance(value, list) else [value]
    elif path.suffix == '.md':
        yield {'text': path.read_text('utf-8')}
    else:
        raise ValueError('Unsupported public KB input: ' + str(path))


SCHEMA = '''
CREATE TABLE kb_files(path TEXT PRIMARY KEY,category TEXT NOT NULL,sha256 TEXT NOT NULL,
 records INTEGER NOT NULL,disposition TEXT NOT NULL);
CREATE TABLE kb_evidence_catalog(evidence_id TEXT PRIMARY KEY,source_id TEXT NOT NULL,
 layer TEXT NOT NULL,text_sha256 TEXT NOT NULL,author TEXT,attribution_id TEXT,
 file_path TEXT NOT NULL,record_number INTEGER NOT NULL,in_primary INTEGER NOT NULL);
CREATE TABLE kb_authors(canonical_author TEXT PRIMARY KEY,payload_json TEXT NOT NULL);
CREATE TABLE kb_author_aliases(alias_norm TEXT NOT NULL,canonical_author TEXT NOT NULL,
 alias TEXT NOT NULL,PRIMARY KEY(alias_norm,canonical_author)) WITHOUT ROWID;
CREATE TABLE kb_attributions(attribution_id TEXT PRIMARY KEY,source_id TEXT NOT NULL,
 attributed_author TEXT,author_role TEXT,payload_json TEXT NOT NULL);
CREATE TABLE kb_sections(section_id TEXT PRIMARY KEY,source_id TEXT NOT NULL,
 page_start INTEGER,page_end INTEGER,attribution_id TEXT,payload_json TEXT NOT NULL);
CREATE TABLE kb_concordances(kind TEXT NOT NULL,concordance_id TEXT NOT NULL,
 source_id TEXT NOT NULL,lookup TEXT NOT NULL,occurrence_count INTEGER NOT NULL,
 payload_json TEXT NOT NULL,PRIMARY KEY(kind,concordance_id)) WITHOUT ROWID;
CREATE TABLE kb_occurrence_locations(kind TEXT NOT NULL,concordance_id TEXT NOT NULL,
 ordinal INTEGER NOT NULL,evidence_id TEXT NOT NULL,source_id TEXT NOT NULL,
 lookup TEXT NOT NULL,occurrence_count INTEGER NOT NULL,layer TEXT,
 payload_json TEXT NOT NULL,PRIMARY KEY(kind,concordance_id,ordinal)) WITHOUT ROWID;
CREATE TABLE kb_crossbook(crossbook_id TEXT PRIMARY KEY,link_basis TEXT NOT NULL,
 shared_value TEXT NOT NULL,occurrence_count INTEGER NOT NULL,source_count INTEGER NOT NULL,
 payload_json TEXT NOT NULL);
CREATE TABLE kb_crossbook_sources(crossbook_id TEXT NOT NULL,source_id TEXT NOT NULL,
 representative_evidence_id TEXT NOT NULL,occurrence_count INTEGER NOT NULL,payload_json TEXT NOT NULL,
 PRIMARY KEY(crossbook_id,source_id)) WITHOUT ROWID;
CREATE TABLE kb_redirects(old_id TEXT NOT NULL,ordinal INTEGER NOT NULL,
 replacement_evidence_id TEXT NOT NULL,exact_semantic_equivalence INTEGER NOT NULL,
 payload_json TEXT NOT NULL,PRIMARY KEY(old_id,ordinal)) WITHOUT ROWID;
CREATE INDEX kb_catalog_source ON kb_evidence_catalog(source_id,layer);
CREATE INDEX kb_occurrence_lookup ON kb_occurrence_locations(kind,lookup,source_id,evidence_id);
CREATE INDEX kb_occurrence_evidence ON kb_occurrence_locations(evidence_id,kind);
CREATE VIEW kb_crossbook_members AS
 SELECT c.crossbook_id,l.concordance_id,l.ordinal,l.evidence_id,l.source_id,
 l.occurrence_count,e.in_primary,e.layer
 FROM kb_crossbook c JOIN kb_occurrence_locations l INDEXED BY kb_occurrence_lookup
 ON l.lookup=c.shared_value AND l.kind=CASE c.link_basis
 WHEN 'shared_literal_term' THEN 'term'
 WHEN 'shared_explicit_scripture_reference' THEN 'scripture' END
 JOIN kb_evidence_catalog e ON e.evidence_id=l.evidence_id;
CREATE VIEW kb_primary_crossbook_members AS SELECT * FROM kb_crossbook_members WHERE in_primary=1;
'''

REDIRECT_VIEW = '''CREATE VIEW IF NOT EXISTS kb_redirect_targets AS
 SELECT r.*, e.in_primary, e.layer,
 CASE WHEN e.evidence_id IS NOT NULL THEN 'current_evidence'
 WHEN EXISTS(SELECT 1 FROM kb_redirects next WHERE next.old_id=r.replacement_evidence_id)
 THEN 'legacy_redirect' ELSE 'not_in_published_evidence' END AS resolution_status
 FROM kb_redirects r LEFT JOIN kb_evidence_catalog e ON e.evidence_id=r.replacement_evidence_id'''

NATIVE_KEYS = {'core_primary_evidence':'evidence_id','extended_evidence':'evidence_id',
    'archival_evidence':'evidence_id','author_evidence':'attribution_id','sections':'section_id',
    'pages':'page_id','page_blocks':'block_id','crossbook_evidence':'crossbook_id',
    'term_concordance':'term_source_concordance_id','scripture_concordance':'scripture_source_concordance_id',
    'term_registry':'term_registration_id','term_catalog':'lookup_form','source_registry':'source_id',
    'sources':'source_id','source_packages_manifest':'source_id','id_redirects':'old_id',
    'author_registry':'canonical_author'}


def native_identity(category, row):
    if category=='page_locations':return canonical([row['source_id'],row['pdf_page_number']])
    key=NATIVE_KEYS.get(category)
    return str(row[key]) if key and row.get(key) is not None else None


def ensure_crossbook_index(con):
    existing=con.execute("SELECT sql FROM sqlite_master WHERE type='view' AND name='kb_crossbook_members'").fetchone()
    if existing and 'INDEXED BY kb_occurrence_lookup' in existing[0]:return False
    start=SCHEMA.index('CREATE VIEW kb_crossbook_members AS')
    end=SCHEMA.index(';',start)+1
    con.execute('DROP VIEW IF EXISTS kb_crossbook_members')
    con.executescript(SCHEMA[start:end])
    return True


def has_compact_projection(con):
    """Recognize the normalized schema and reject archived source records."""
    version = con.execute(
        "SELECT value FROM metadata WHERE key='kb_support_schema_version'"
    ).fetchone()
    return (
        version is not None and version[0] == SUPPORT_SCHEMA_VERSION
        and con.execute(
            "SELECT 1 FROM sqlite_schema WHERE lower(name)='kb_records'"
            " OR instr(lower(coalesce(sql,'')), 'kb_records') > 0 LIMIT 1"
        ).fetchone() is None
    )


def has_auxiliary_schema(con):
    return con.execute(
        "SELECT 1 FROM sqlite_schema WHERE lower(name) GLOB 'kb_*'"
        " OR lower(tbl_name) GLOB 'kb_*'"
        " OR instr(lower(coalesce(sql,'')), 'kb_') > 0 LIMIT 1"
    ).fetchone() is not None


def has_search_only_layout(con):
    layout = con.execute("SELECT value FROM metadata WHERE key='search_index_layout'").fetchone()
    return layout is not None and layout[0] == SEARCH_INDEX_LAYOUT and not has_auxiliary_schema(con)


def verify_search_index(con, snapshot=None):
    """Verify the searchable layer and its binding to the complete source snapshot."""
    if not has_search_only_layout(con):
        raise ValueError('Expected a search-only SQLite index without auxiliary KB tables.')
    metadata = dict(con.execute('SELECT key,value FROM metadata'))
    evidence = con.execute('SELECT COUNT(*) FROM evidence').fetchone()[0]
    sources = con.execute('SELECT COUNT(*) FROM sources').fetchone()[0]
    if con.execute('SELECT COUNT(*) FROM evidence_fts_docsize').fetchone()[0] != evidence:
        raise ValueError('The full-text index and evidence counts differ.')
    if snapshot is not None:
        if metadata.get('kb_snapshot_sha256') != snapshot['fingerprint']:
            raise ValueError('The search index refers to a different KB snapshot.')
        totals = snapshot['manifest'].get('counts', {})
        if totals.get('sources', sources) != sources:
            raise ValueError('The index and KB source counts differ.')
        layer = metadata.get('layer')
        layers = ('primary', 'extended', 'archival') if layer == 'all' else (layer,)
        sizes = [totals.get('evidence_' + str(selected)) for selected in layers]
        if all(size is not None for size in sizes) and sum(sizes) != evidence:
            raise ValueError('The index and KB evidence counts differ.')
    return {'status': 'passed', 'search_index_layout': SEARCH_INDEX_LAYOUT,
            'evidence': evidence, 'sources': sources}


def add_projection(con, kb, snapshot):
    """Stream KB inputs and store only provenance and category-specific indexes."""
    try:
        from ..common import norm_lookup
    except ImportError:
        from common import norm_lookup
    con.executescript(SCHEMA)
    con.execute(REDIRECT_VIEW)
    counts = Counter()
    for name, meta in snapshot['files'].items():
        category = meta['category']
        count = 0
        indexed = category in INDEXED_CATEGORIES
        for count, row in enumerate(records(Path(kb) / name), 1):
            if not indexed:
                continue
            payload = canonical(row) if category in PAYLOAD_CATEGORIES else None
            sid = row.get('source_id')
            if category in EVIDENCE_LAYERS:
                layer = EVIDENCE_LAYERS[category]
                text = row.get('reader_text') or row.get('verbatim_text') or ''
                con.execute('INSERT INTO kb_evidence_catalog VALUES (?,?,?,?,?,?,?,?,?)',
                    (row['evidence_id'],sid,layer,digest(text),row.get('work_attributed_author'),
                     row.get('attribution_id'),name,count,int(layer=='primary')))
            elif category == 'author_registry':
                author = row['canonical_author']
                con.execute('INSERT INTO kb_authors VALUES (?,?)',(author,payload))
                for alias in sorted({author,*row.get('aliases',[])},key=str.casefold):
                    con.execute('INSERT OR IGNORE INTO kb_author_aliases VALUES (?,?,?)',(norm_lookup(alias),author,alias))
            elif category == 'author_evidence':
                con.execute('INSERT INTO kb_attributions VALUES (?,?,?,?,?)',
                    (row['attribution_id'],sid,row.get('attributed_author'),row.get('author_role'),payload))
            elif category == 'sections':
                con.execute('INSERT INTO kb_sections VALUES (?,?,?,?,?,?)',
                    (row['section_id'],sid,row.get('page_start'),row.get('page_end'),row.get('attribution_id'),payload))
            elif category in ('term_concordance','scripture_concordance'):
                kind = 'term' if category=='term_concordance' else 'scripture'
                cid = row[kind+'_source_concordance_id']
                lookup = row['lookup_form'] if kind=='term' else row['canonical_or_unresolved_key']
                con.execute('INSERT INTO kb_concordances VALUES (?,?,?,?,?,?)',
                    (kind,cid,sid,lookup,int(row['occurrence_count']),payload))
                con.executemany('INSERT INTO kb_occurrence_locations VALUES (?,?,?,?,?,?,?,?,?)',
                    [(kind,cid,i,loc['evidence_id'],sid,lookup,int(loc.get('occurrence_count') or 1),
                      loc.get('retrieval_layer'),canonical(loc)) for i,loc in enumerate(row['evidence_locations'],1)])
            elif category == 'crossbook_evidence':
                if row['link_basis'] not in ('shared_literal_term','shared_explicit_scripture_reference'):
                    raise ValueError('Unknown cross-book basis')
                con.execute('INSERT INTO kb_crossbook VALUES (?,?,?,?,?,?)',
                    (row['crossbook_id'],row['link_basis'],row['shared_value'],row['occurrence_count'],row['source_count'],payload))
                con.executemany('INSERT INTO kb_crossbook_sources VALUES (?,?,?,?,?)',
                    [(row['crossbook_id'],s['source_id'],s['evidence_id'],s['occurrence_count'],canonical(s)) for s in row['source_evidence']])
            elif category == 'id_redirects':
                con.executemany('INSERT INTO kb_redirects VALUES (?,?,?,?,?)',
                    [(row['old_id'],i,eid,int(row.get('exact_semantic_equivalence',False)),payload)
                     for i,eid in enumerate(row.get('replacement_evidence_ids',[]),1)])
        counts[category] += count
        disposition = 'input fingerprint and category-specific indexes' if indexed else 'input fingerprint only'
        con.execute('INSERT INTO kb_files VALUES (?,?,?,?,?)',
                    (name, category, meta['sha256'], count, disposition))
        con.commit()
        event('kb_projection_file',file=name,records=count,category=category)
    for category,key in COUNT_KEYS.items():
        wanted = snapshot['manifest']['counts'].get(key)
        if wanted is not None and counts[category] != wanted:
            raise ValueError(f'KB count mismatch: {category}: {counts[category]} != {wanted}')
    con.executemany('INSERT OR REPLACE INTO metadata VALUES (?,?)',[
        ('kb_snapshot_sha256',snapshot['fingerprint']),('kb_support_schema_version',SUPPORT_SCHEMA_VERSION),
        ('kb_input_file_count',str(len(snapshot['files'])))])
    con.commit()
    return dict(counts)


def verify_search_evidence(r, source, display_text):
    fields = {'verbatim_text':source.get('reader_text') or source.get('verbatim_text') or '',
              'author':display_text(source.get('work_attributed_author')),
              'heading':display_text(source.get('active_heading') or source.get('heading')),
              'outline_path':display_text(source.get('outline_path')), 'source_id':source['source_id'],
              'page_number':source.get('page_number'),
              'page_start':source.get('page_start') or source.get('page_number'),
              'page_end':source.get('page_end') or source.get('page_number'),
              'printed_page_number':display_text(source.get('printed_page_number')),
              'text_role':display_text(source.get('text_role') or source.get('content_role')),
              'text_status':display_text(source.get('text_status'))}
    for key,value in fields.items():
        if key in r.keys() and r[key] != value:
            raise ValueError('Primary projection mismatch: '+r['evidence_id']+' '+key)
    for column,key in [('source_spans_json','source_spans'),('footnote_refs_json','footnote_refs')]:
        if json.loads(r[column]) != (source.get(key) or []):
            raise ValueError('Source metadata mismatch: '+r['evidence_id']+' '+key)
    if 'printed_page_numbers_json' in r.keys() and json.loads(r['printed_page_numbers_json'])!=(source.get('printed_page_numbers') or []):
        raise ValueError('Printed page labels differ: '+r['evidence_id'])
    if 'mentioned_authors_json' in r.keys():
        mentioned=sorted({display_text(a) for a in source.get('mentioned_authors',[]) if display_text(a)},key=str.casefold)
        if json.loads(r['mentioned_authors_json'])!=mentioned:raise ValueError('Mentioned authors differ: '+r['evidence_id'])


def verify_projection(con, kb, snapshot):
    """Independent source comparison, including nonprimary relationship endpoints."""
    try:
        from ..common import display_text, norm_lookup
    except ImportError:
        from common import display_text, norm_lookup
    if not has_compact_projection(con):
        raise ValueError('Expected a normalized KB index without archived source records.')
    counts = Counter()
    identities = {category: set() for category in (*NATIVE_KEYS, 'page_locations')}
    aliases = set()
    files = {r['path']: r for r in con.execute('SELECT * FROM kb_files')}
    if files.keys() != snapshot['files'].keys():
        raise ValueError('Imported file coverage differs from the frozen manifest')
    for name, meta in snapshot['files'].items():
        category = meta['category']
        count = 0
        for count, row in enumerate(records(Path(kb) / name), 1):
            if category in identities:
                identity = native_identity(category, row)
                if identity is None or identity in identities[category]:
                    raise ValueError(f'Missing or duplicate native identity: {name} record {count}')
                identities[category].add(identity)
            if category in EVIDENCE_LAYERS:
                layer = EVIDENCE_LAYERS[category]
                text = row.get('reader_text') or row.get('verbatim_text') or ''
                evidence_id = row['evidence_id']
                actual = con.execute(
                    'SELECT source_id,layer,text_sha256,author,attribution_id,file_path,record_number,in_primary'
                    ' FROM kb_evidence_catalog WHERE evidence_id=?', (evidence_id,)
                ).fetchone()
                expected = (row['source_id'], layer, digest(text), row.get('work_attributed_author'),
                            row.get('attribution_id'), name, count, int(layer == 'primary'))
                if actual is None or tuple(actual) != expected:
                    raise ValueError(f'KB catalog binding differs: {name} record {count}')
                indexed = con.execute('SELECT * FROM evidence WHERE evidence_id=?', (evidence_id,)).fetchone()
                if indexed is not None:
                    verify_search_evidence(indexed, row, display_text)
            elif category == 'author_registry':
                author = row['canonical_author']
                aliases.update((norm_lookup(alias), author) for alias in [author, *row.get('aliases', [])])
        counts[category] += count
        stored = files[name]
        if (stored['category'] != category or stored['records'] != count
                or stored['sha256'] != meta['sha256'] or file_hash(Path(kb) / name) != meta['sha256']):
            raise ValueError('Input binding changed: ' + name)
    if con.execute('SELECT count(*) FROM kb_evidence_catalog').fetchone()[0] != sum(
        counts[category] for category in EVIDENCE_LAYERS
    ):
        raise ValueError('Extra evidence outside the input coverage map')
    checks = {
        'unexpected_search_evidence': 'SELECT count(*) FROM evidence e LEFT JOIN kb_evidence_catalog c USING(evidence_id) WHERE c.evidence_id IS NULL',
        'catalog_sources': 'SELECT count(*) FROM kb_evidence_catalog e LEFT JOIN sources s USING(source_id) WHERE s.source_id IS NULL',
        'occurrence_evidence': 'SELECT count(*) FROM kb_occurrence_locations l LEFT JOIN kb_evidence_catalog e USING(evidence_id) WHERE e.evidence_id IS NULL',
        'crossbook_representatives': 'SELECT count(*) FROM kb_crossbook_sources s LEFT JOIN kb_evidence_catalog e ON e.evidence_id=s.representative_evidence_id WHERE e.evidence_id IS NULL OR e.source_id!=s.source_id',
        'redirect_source_bindings': "SELECT count(*) FROM kb_redirects WHERE replacement_evidence_id IS NOT json_extract(payload_json,'$.replacement_evidence_ids['||(ordinal-1)||']') OR exact_semantic_equivalence!=coalesce(json_extract(payload_json,'$.exact_semantic_equivalence'),0)",
        'evidence_attributions': "SELECT count(*) FROM kb_evidence_catalog e LEFT JOIN kb_attributions a USING(attribution_id) WHERE coalesce(e.attribution_id,'')!='' AND (a.attribution_id IS NULL OR a.source_id!=e.source_id)",
        'section_attributions': "SELECT count(*) FROM kb_sections s LEFT JOIN kb_attributions a USING(attribution_id) WHERE coalesce(s.attribution_id,'')!='' AND (a.attribution_id IS NULL OR a.source_id!=s.source_id)",
        'normalized_concordance_source': "SELECT count(*) FROM kb_concordances WHERE source_id!=json_extract(payload_json,'$.source_id') OR occurrence_count!=json_extract(payload_json,'$.occurrence_count')",
        'normalized_locations': "SELECT count(*) FROM kb_occurrence_locations WHERE evidence_id!=json_extract(payload_json,'$.evidence_id') OR occurrence_count!=coalesce(nullif(json_extract(payload_json,'$.occurrence_count'),0),1)",
        'normalized_attributions': "SELECT count(*) FROM kb_attributions WHERE source_id!=json_extract(payload_json,'$.source_id') OR coalesce(attributed_author,'')!=coalesce(json_extract(payload_json,'$.attributed_author'),'') OR coalesce(author_role,'')!=coalesce(json_extract(payload_json,'$.author_role'),'')",
    }
    layer_row=con.execute("SELECT value FROM metadata WHERE key='layer'").fetchone()
    selected=layer_row[0] if layer_row else 'primary'
    if selected not in ('primary','extended','archival','all'):raise ValueError('Unknown indexed evidence scope')
    predicate='1' if selected=='all' else "c.layer='"+selected+"'"
    checks['indexed_layer_scope']='SELECT count(*) FROM kb_evidence_catalog c LEFT JOIN evidence e USING(evidence_id) WHERE (('+predicate+') AND e.evidence_id IS NULL) OR (NOT ('+predicate+') AND e.evidence_id IS NOT NULL)'
    for label,sql in checks.items():
        bad = con.execute(sql).fetchone()[0]
        if bad:
            raise ValueError(f'Dangling/inconsistent {label}: {bad}')
    # Preserve whole-KB counts, not primary-only counts or only the representative excerpt.
    actual = {(r[0],r[1]):r[2] for r in con.execute('SELECT crossbook_id,source_id,sum(occurrence_count) FROM kb_crossbook_members GROUP BY crossbook_id,source_id')}
    expected = {(r[0],r[1]):r[2] for r in con.execute('SELECT crossbook_id,source_id,occurrence_count FROM kb_crossbook_sources')}
    if actual != expected:
        bad = [key for key in actual.keys()|expected.keys() if actual.get(key)!=expected.get(key)]
        raise ValueError(f'Cross-book complete membership differs: {len(bad)}; {bad[:3]}')
    for r in con.execute('SELECT c.crossbook_id,c.occurrence_count,c.source_count,sum(s.occurrence_count),count(*) FROM kb_crossbook c JOIN kb_crossbook_sources s USING(crossbook_id) GROUP BY c.crossbook_id'):
        if r[1]!=r[3] or r[2]!=r[4]:
            raise ValueError('Cross-book global totals differ: '+r[0])
    if aliases!={(r[0],r[1]) for r in con.execute('SELECT alias_norm,canonical_author FROM kb_author_aliases')}:
        raise ValueError('Author aliases differ from the current registry')
    return {'status':'passed','input_files':len(snapshot['files']),'record_counts':dict(counts),
            'native_record_identities_verified':True,
            'crossbook_and_nonempty_attribution_endpoints_verified':True,'complete_crossbook_membership_verified':True,
            'historical_redirects_preserved_with_explicit_status':True,
            'primary_fields_and_source_metadata_verified':True,
            'redirect_target_status_counts':{r[0]:r[1] for r in con.execute('SELECT resolution_status,count(*) FROM kb_redirect_targets GROUP BY resolution_status')},
            'source_declared_unknown_attributions':con.execute("SELECT count(*) FROM kb_evidence_catalog WHERE coalesce(attribution_id,'')=''").fetchone()[0],
            'redirect_policy':'Preserve original candidate replacements and equivalence flags; historical links are not assertions of semantic equivalence.'}
