"""Manifest-wide, lossless public-KB projection and indexed relationships."""
from collections import Counter
import csv
import itertools
import json
from pathlib import Path
import shutil
import sqlite3
from .storage import canonical, digest, event, file_hash, read, write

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
CREATE TABLE kb_records(file_path TEXT NOT NULL,record_number INTEGER NOT NULL,
 category TEXT NOT NULL,record_id TEXT,source_id TEXT,payload_json TEXT NOT NULL,
 PRIMARY KEY(file_path,record_number)) WITHOUT ROWID;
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
CREATE INDEX kb_records_identity ON kb_records(category,record_id);
CREATE INDEX kb_records_source ON kb_records(category,source_id);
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
CREATE VIEW kb_pages AS SELECT record_id AS page_id,source_id,payload_json FROM kb_records WHERE category='pages';
CREATE VIEW kb_page_blocks AS SELECT record_id AS block_id,source_id,payload_json FROM kb_records WHERE category='page_blocks';
CREATE VIEW kb_source_packages AS SELECT source_id,payload_json FROM kb_records WHERE category='source_packages_manifest';
CREATE VIEW kb_term_registry AS SELECT record_id,payload_json FROM kb_records WHERE category='term_registry';
CREATE VIEW kb_term_catalog AS SELECT record_id,payload_json FROM kb_records WHERE category='term_catalog';
CREATE VIEW kb_attribution_reviews AS SELECT payload_json FROM kb_records WHERE category='attribution_reviews';
'''

REDIRECT_VIEW = '''CREATE VIEW IF NOT EXISTS kb_redirect_targets AS
 SELECT r.*, e.in_primary, e.layer,
 CASE WHEN e.evidence_id IS NOT NULL THEN 'current_evidence'
 WHEN EXISTS(SELECT 1 FROM kb_redirects next WHERE next.old_id=r.replacement_evidence_id)
 THEN 'legacy_redirect' ELSE 'not_in_published_evidence' END AS resolution_status
 FROM kb_redirects r LEFT JOIN kb_evidence_catalog e ON e.evidence_id=r.replacement_evidence_id'''

IDENTITY_KEYS = ('evidence_id', 'crossbook_id', 'attribution_id', 'section_id', 'block_id',
                 'page_id', 'term_source_concordance_id', 'scripture_source_concordance_id',
                 'term_registration_id', 'old_id', 'lookup_form', 'source_id')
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


def refresh_identity_indexes(con, apply=True):
    """Rebuild derived lookup keys without modifying preserved payloads or evidence."""
    changes={}
    for category,key in NATIVE_KEYS.items():
        wanted="CAST(json_extract(payload_json,'$."+key+"') AS TEXT)"
        count=con.execute('SELECT count(*) FROM kb_records WHERE category=? AND record_id IS NOT '+wanted,(category,)).fetchone()[0]
        if count:
            if apply:con.execute('UPDATE kb_records SET record_id='+wanted+' WHERE category=?',(category,))
            changes[category]=count
    wanted="json_array(json_extract(payload_json,'$.source_id'),json_extract(payload_json,'$.pdf_page_number'))"
    count=con.execute("SELECT count(*) FROM kb_records WHERE category='page_locations' AND record_id IS NOT "+wanted).fetchone()[0]
    if count:
        if apply:con.execute("UPDATE kb_records SET record_id="+wanted+" WHERE category='page_locations'")
        changes['page_locations']=count
    categories=[*NATIVE_KEYS,'page_locations']
    predicate='category NOT IN ('+','.join('?' for _ in categories)+') AND record_id IS NOT NULL'
    count=con.execute('SELECT count(*) FROM kb_records WHERE '+predicate,categories).fetchone()[0]
    if count:
        if apply:con.execute('UPDATE kb_records SET record_id=NULL WHERE '+predicate,categories)
        changes['records_without_native_id']=count
    if apply:con.commit()
    return changes


def ensure_crossbook_index(con):
    existing=con.execute("SELECT sql FROM sqlite_master WHERE type='view' AND name='kb_crossbook_members'").fetchone()
    if existing and 'INDEXED BY kb_occurrence_lookup' in existing[0]:return False
    start=SCHEMA.index('CREATE VIEW kb_crossbook_members AS')
    end=SCHEMA.index(';',start)+1
    con.execute('DROP VIEW IF EXISTS kb_crossbook_members')
    con.executescript(SCHEMA[start:end])
    return True


def add_projection(con, kb, snapshot):
    """Stream every public record; normalized indexes never replace raw provenance."""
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
        for count, original in enumerate(records(Path(kb) / name), 1):
            row = original if isinstance(original, dict) else {}
            payload = canonical(original)
            rid = native_identity(category,row)
            sid = row.get('source_id')
            con.execute('INSERT INTO kb_records VALUES (?,?,?,?,?,?)', (name,count,category,rid,sid,payload))
            if category in ('core_primary_evidence','extended_evidence','archival_evidence'):
                layer = {'core_primary_evidence':'primary','extended_evidence':'extended','archival_evidence':'archival'}[category]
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
        con.execute('INSERT INTO kb_files VALUES (?,?,?,?,?)',
                    (name,category,meta['sha256'],count,'lossless records and category-specific indexes'))
        con.commit()
        event('kb_projection_file',file=name,records=count,category=category)
    for category,key in COUNT_KEYS.items():
        wanted = snapshot['manifest']['counts'].get(key)
        if wanted is not None and counts[category] != wanted:
            raise ValueError(f'KB count mismatch: {category}: {counts[category]} != {wanted}')
    con.executemany('INSERT OR REPLACE INTO metadata VALUES (?,?)',[
        ('kb_snapshot_sha256',snapshot['fingerprint']),('kb_support_schema_version','1.0.0'),
        ('kb_input_file_count',str(len(snapshot['files'])))])
    con.commit()
    return dict(counts)


def verify_projection(con, kb, snapshot):
    """Independent source comparison, including nonprimary relationship endpoints."""
    try:
        from ..common import display_text, norm_lookup
    except ImportError:
        from common import display_text, norm_lookup
    counts = Counter()
    if {r[0] for r in con.execute('SELECT path FROM kb_files')}!=set(snapshot['files']):
        raise ValueError('Imported file coverage differs from the frozen manifest')
    for name,meta in snapshot['files'].items():
        stored = con.execute('SELECT record_number,payload_json,record_id FROM kb_records WHERE file_path=? ORDER BY record_number',(name,))
        count = 0
        for count,(original,actual) in enumerate(itertools.zip_longest(records(Path(kb)/name),stored),1):
            if actual is None or actual['record_number']!=count or json.loads(actual['payload_json'])!=original:
                raise ValueError(f'Lossless KB comparison failed: {name} record {count}')
            if isinstance(original,dict) and actual['record_id']!=native_identity(meta['category'],original):
                raise ValueError(f'Native record ID differs: {name} record {count}')
        counts[meta['category']] += count
        f = con.execute('SELECT * FROM kb_files WHERE path=?',(name,)).fetchone()
        if not f or f['records']!=count or f['sha256']!=meta['sha256'] or file_hash(Path(kb)/name)!=meta['sha256']:
            raise ValueError('Input binding changed: '+name)
    if con.execute('SELECT count(*) FROM kb_records').fetchone()[0]!=sum(counts.values()):
        raise ValueError('Extra records outside the input coverage map')
    for category in NATIVE_KEYS:
        duplicate=con.execute('SELECT record_id,count(*) FROM kb_records WHERE category=? GROUP BY record_id HAVING record_id IS NULL OR count(*)>1 LIMIT 1',(category,)).fetchone()
        if duplicate:raise ValueError('Missing/duplicate native identity: '+category+' '+str(tuple(duplicate)))
    checks = {
        'catalog_sources': 'SELECT count(*) FROM kb_evidence_catalog e LEFT JOIN sources s USING(source_id) WHERE s.source_id IS NULL',
        'occurrence_evidence': 'SELECT count(*) FROM kb_occurrence_locations l LEFT JOIN kb_evidence_catalog e USING(evidence_id) WHERE e.evidence_id IS NULL',
        'crossbook_representatives': 'SELECT count(*) FROM kb_crossbook_sources s LEFT JOIN kb_evidence_catalog e ON e.evidence_id=s.representative_evidence_id WHERE e.evidence_id IS NULL OR e.source_id!=s.source_id',
        'redirect_source_bindings': "SELECT count(*) FROM kb_redirects WHERE replacement_evidence_id IS NOT json_extract(payload_json,'$.replacement_evidence_ids['||(ordinal-1)||']') OR exact_semantic_equivalence!=coalesce(json_extract(payload_json,'$.exact_semantic_equivalence'),0)",
        'evidence_attributions': "SELECT count(*) FROM kb_evidence_catalog e LEFT JOIN kb_attributions a USING(attribution_id) WHERE coalesce(e.attribution_id,'')!='' AND (a.attribution_id IS NULL OR a.source_id!=e.source_id)",
        'section_attributions': "SELECT count(*) FROM kb_sections s LEFT JOIN kb_attributions a USING(attribution_id) WHERE coalesce(s.attribution_id,'')!='' AND (a.attribution_id IS NULL OR a.source_id!=s.source_id)",
        'normalized_concordance_source': "SELECT count(*) FROM kb_concordances WHERE source_id!=json_extract(payload_json,'$.source_id') OR occurrence_count!=json_extract(payload_json,'$.occurrence_count')",
        'normalized_locations': "SELECT count(*) FROM kb_occurrence_locations WHERE evidence_id!=json_extract(payload_json,'$.evidence_id') OR occurrence_count!=coalesce(nullif(json_extract(payload_json,'$.occurrence_count'),0),1)",
        'normalized_attributions': "SELECT count(*) FROM kb_attributions WHERE source_id!=json_extract(payload_json,'$.source_id') OR coalesce(attributed_author,'')!=coalesce(json_extract(payload_json,'$.attributed_author'),'') OR coalesce(author_role,'')!=coalesce(json_extract(payload_json,'$.author_role'),'')",
        'catalog_source_and_author': "SELECT count(*) FROM kb_evidence_catalog c JOIN kb_records r ON r.file_path=c.file_path AND r.record_number=c.record_number WHERE c.evidence_id!=json_extract(r.payload_json,'$.evidence_id') OR c.source_id!=json_extract(r.payload_json,'$.source_id') OR coalesce(c.author,'')!=coalesce(json_extract(r.payload_json,'$.work_attributed_author'),'') OR coalesce(c.attribution_id,'')!=coalesce(json_extract(r.payload_json,'$.attribution_id'),'')",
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
    con.create_function('kb_text_sha256',1,digest,deterministic=True)
    bad=con.execute("SELECT count(*) FROM kb_evidence_catalog c JOIN kb_records r ON r.file_path=c.file_path AND r.record_number=c.record_number WHERE c.text_sha256!=kb_text_sha256(coalesce(nullif(json_extract(r.payload_json,'$.reader_text'),''),json_extract(r.payload_json,'$.verbatim_text'),''))").fetchone()[0]
    if bad:raise ValueError(f'Catalog complete-text fingerprint mismatch: {bad}')
    # Preserve whole-KB counts, not primary-only counts or only the representative excerpt.
    actual = {(r[0],r[1]):r[2] for r in con.execute('SELECT crossbook_id,source_id,sum(occurrence_count) FROM kb_crossbook_members GROUP BY crossbook_id,source_id')}
    expected = {(r[0],r[1]):r[2] for r in con.execute('SELECT crossbook_id,source_id,occurrence_count FROM kb_crossbook_sources')}
    if actual != expected:
        bad = [key for key in actual.keys()|expected.keys() if actual.get(key)!=expected.get(key)]
        raise ValueError(f'Cross-book complete membership differs: {len(bad)}; {bad[:3]}')
    for r in con.execute('SELECT c.crossbook_id,c.occurrence_count,c.source_count,sum(s.occurrence_count),count(*) FROM kb_crossbook c JOIN kb_crossbook_sources s USING(crossbook_id) GROUP BY c.crossbook_id'):
        if r[1]!=r[3] or r[2]!=r[4]:
            raise ValueError('Cross-book global totals differ: '+r[0])
    for r in con.execute('SELECT e.*,r.payload_json FROM evidence e JOIN kb_evidence_catalog c USING(evidence_id) JOIN kb_records r ON r.file_path=c.file_path AND r.record_number=c.record_number'):
        source = json.loads(r['payload_json'])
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
    aliases=set()
    for row in con.execute("SELECT payload_json FROM kb_records WHERE category='author_registry'"):
        author=json.loads(row[0]);name=author['canonical_author']
        aliases.update((norm_lookup(alias),name) for alias in [name,*author.get('aliases',[])])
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
