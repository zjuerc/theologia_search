"""Cosine-first retrieval; Boolean predicates and reranker-only final ranking."""
from __future__ import annotations

import atexit
from dataclasses import replace
from functools import lru_cache
from pathlib import Path
import threading
import time
import sqlite3

import numpy as np

try:
    from .. import search as s
except ImportError:
    import search as s
from .runtime import QwenRuntime, probabilities
from .store import SearchStore
from .profiles import load_profile, safe_error

def top_indices(scores, positions, count):
    """Rows are in evidence-ID order; row position is the deterministic tie-break."""
    positions=np.asarray(positions,dtype=np.int64)
    if count<1 or not len(positions):return positions[:0]
    return positions[np.lexsort((positions,-np.asarray(scores)[positions]))[:count]]


def groups_for(rows, per_period, include_unclassified=True):
    if not per_period:return [('all','All periods',np.arange(len(rows),dtype=np.int64))]
    ids=s.periods.ORDERED_PERIODS if include_unclassified else s.periods.ORDERED_PERIODS[:-1]
    memberships={pid:[] for pid in ids}
    for i,row in enumerate(rows):
        pid=row.get('author_period_id') or s.periods.UNCLASSIFIED
        if pid in memberships:memberships[pid].append(i)
    return [(pid,s.periods.PERIOD_LABELS[pid],np.asarray(memberships[pid],dtype=np.int64)) for pid in ids]


def make_plan(query, trace):
    plan=s.QueryExpansion(concept=query,direct_terms=[],expanded_terms=[],raw_query_terms=s.token_list(query),
            mechanical_variants={},raw_phrases=[],variant_phrases=[],fts_terms=[],expansion_sources={},
            morphology_terms=[],morphology_forms={},morphology_families={})
    plan.retrieval_plan=trace
    return plan


class Backend:
    def __init__(self, index=None, *, store=None, runtime=None, profile=None, staged=None):
        self.profile=profile
        self.store=store or SearchStore(index, profile=profile, staged=staged)
        if runtime is None and profile is not None:
            from .adapters import ProfileRuntime
            runtime=ProfileRuntime(profile)
        self.runtime=runtime or QwenRuntime()
        self.lock=threading.RLock()
        self.mask_cache={}
        self.closed=False

    def cutoff(self):
        if self.profile is not None:
            return self.profile.check_cutoff(self.store.active['threshold'])
        raise s.SemanticSearchError('Semantic search requires a prepared profile.')

    def _eligibility(self, criteria, source_ids, authors, mentioned_authors, section):
        rows=self.store.metadata
        if criteria:
            key=('advanced',criteria.author,criteria.mentioned_author,criteria.period_id,criteria.book,criteria.chapter,criteria.connectors)
        else:
            key=('ordinary',tuple(sorted(source_ids or [])),tuple(authors or []),tuple(mentioned_authors or []),section)
        if key in self.mask_cache:return self.mask_cache[key]
        if criteria and not any(getattr(criteria,k) for k in s.ADVANCED_CONNECTOR_FIELDS):
            mask=np.ones(len(rows),dtype=bool)
        elif criteria:
            mask=np.fromiter((s.evaluate_advanced_fields(criteria,{'concept':True,**s.advanced_metadata_matches(row,criteria)[0]})
                              for row in rows),dtype=bool,count=len(rows))
        elif not (source_ids or authors or mentioned_authors or section):
            mask=np.ones(len(rows),dtype=bool)
        else:
            @lru_cache(maxsize=None)
            def author_ok(author):return s.author_matches(author,authors or [])
            @lru_cache(maxsize=None)
            def mentioned_ok(value):return s.mentioned_author_matches({'mentioned_authors_json':value},mentioned_authors or [])
            mask=np.fromiter(((not source_ids or row['source_id'] in source_ids)
                    and author_ok(row.get('author'))
                    and mentioned_ok(row.get('mentioned_authors_json') or '[]')
                    and s.section_matches(row,section) for row in rows),dtype=bool,count=len(rows))
        if len(self.mask_cache)>=16:self.mask_cache.clear()
        self.mask_cache[key]=mask
        return mask

    def collect(self, con, query, *, limit=20, per_period=False, criteria=None, source_ids=None,
                authors=None, mentioned_authors=None, section=None, include_unclassified=True):
        """Collect exactly the production candidate pool, without threshold tuning."""
        if not isinstance(limit,int) or isinstance(limit,bool) or limit<1:
            raise s.SemanticSearchError('Result limit must be a positive integer')
        query=s.display_text(query)
        if not query:raise s.SemanticSearchError('Type a search query first.')
        if criteria:criteria=s.validate_advanced_criteria(criteria)
        started=time.perf_counter()
        eligible=self._eligibility(criteria,source_ids,authors,mentioned_authors,section)
        positions=np.flatnonzero(eligible)
        if len(positions):vector,cached=self.store.query_vector(query,self.runtime)
        else:vector,cached=None,False
        embedded=time.perf_counter()
        similarities=np.zeros(len(self.store.metadata),dtype=np.float32)
        if len(positions)==len(self.store.metadata) and len(positions):
            similarities=np.asarray(self.store.matrix@vector,dtype=np.float32)
        elif len(positions):
            similarities[positions]=self.store.matrix[positions]@vector
        if not np.isfinite(similarities).all():raise ValueError('Nonfinite cosine similarities')
        groups=[];selected=[]
        for pid,label,positions in groups_for(self.store.metadata,per_period,include_unclassified):
            positions=positions[eligible[positions]]
            pool=top_indices(similarities,positions,2*limit)
            ids=[self.store.evidence_ids[int(i)] for i in pool]
            groups.append({'period_id':pid,'period_label':label,'eligible_count':len(positions),'candidate_ids':ids})
            selected.extend(ids)
        retrieved=time.perf_counter()
        fetched={}
        for start in range(0,len(selected),500):
            ids=selected[start:start+500]
            fetched.update((row['evidence_id'],dict(row)) for row in con.execute(
                'SELECT * FROM evidence WHERE evidence_id IN ('+','.join('?' for _ in ids)+')',ids))
        if len(fetched)!=len(selected):raise ValueError('Candidate evidence is missing from SQLite')
        candidate_rows=[fetched[eid] for eid in selected]
        logits,reused=self.store.logits(query,candidate_rows,self.runtime)
        qwen=self.profile is None or self.profile.reranker.adapter=='qwen'
        values=probabilities(logits) if qwen else logits
        score_model='Qwen' if qwen else self.profile.reranker.model
        candidates={}
        for row,logit,score in zip(candidate_rows,logits,values):
            eid=row['evidence_id'];i=self.store.positions[eid]
            base_criteria=criteria or s.AdvancedSearchCriteria(concept=query)
            matches,exact=s.advanced_metadata_matches(row,base_criteria)
            result=s._metadata_only_result(row,base_criteria,matches,exact)
            result.update(retrieval_layer='qwen_semantic' if self.profile is None else 'model_semantic',
                          score_version='qwen-official-1' if qwen else 'model-reranker-1',
                          score_type='qwen_yes_no_probability' if qwen else 'reranker_logit',
                          score_model=score_model,
                          concept_score=float(score),reranker_score=float(score),reranker_logit=float(logit),
                          embedding_cosine=float(similarities[i]),concept_query=query,quality_grade=None,
                          quality_label='Semantic match',match_quality='semantic',
                          score_breakdown={'qwen_reranker' if qwen else 'reranker':float(score)},
                          advanced_query_mode='concept' if criteria else '',advanced_filter_matches=matches)
            candidates[eid]=result
        ended=time.perf_counter()
        trace={'backend':'qwen3_embedding_then_reranker' if self.profile is None else 'embedding_then_reranker',
               'query':query,'expansion_applied':False,
               'grouping':'period' if per_period else 'global','limit':limit,'candidate_cap_per_group':2*limit,
               'sqlite_sha256':self.store.sha,'contract_hash':self.store.contract_hash,'groups':groups,
               'candidate_count':len(selected),'query_embedding_reused':cached,'reranker_scores_reused':reused,
               'timing_seconds':{'encoding':embedded-started,'cosine_and_selection':retrieved-embedded,
                                 'fetch_and_rerank':ended-retrieved,'total':ended-started}}
        return {'query':query,'limit':limit,'per_period':per_period,'criteria':criteria,'groups':groups,
                'candidates':candidates,'trace':trace}

    @staticmethod
    def select(batch, threshold):
        groups=[]
        criteria=batch['criteria']
        for group in batch['groups']:
            results=[]
            for cosine_rank,eid in enumerate(group['candidate_ids'],1):
                row=dict(batch['candidates'][eid])
                semantic=row['reranker_score']>=threshold
                matches={**row['advanced_filter_matches'],'concept':semantic}
                accepted=s.evaluate_advanced_fields(criteria,matches) if criteria else semantic
                if not accepted:continue
                row.update(semantic_cutoff=float(threshold),semantic_pass=bool(semantic),
                           acceptance_reason='semantic' if semantic else 'metadata_or',
                           quality_label='Semantic match' if semantic else 'Metadata match',
                           match_quality='semantic' if semantic else 'metadata',cosine_rank=cosine_rank,
                           advanced_concept_match=bool(semantic),advanced_filter_matches=matches)
                model=row.get('score_model','Qwen')
                row['match_reasons']=[f'{model} reranker {row["reranker_score"]:.6f}; cutoff {threshold:.6f}']
                if not semantic:row['match_reasons'].append('Accepted by a metadata OR condition')
                row['match_reasons'].extend(row.get('advanced_filter_reasons') or [])
                results.append(row)
            results.sort(key=lambda row:(-row['reranker_logit'],row['evidence_id']))
            results=results[:batch['limit']]
            for rank,row in enumerate(results,1):row['final_rank']=rank
            if results or group['period_id']!=s.periods.UNCLASSIFIED:
                groups.append({'period_id':group['period_id'],'period_label':group['period_label'],'results':results})
        return groups

    def search(self, con, query, *, cutoff=None, cluster_results=False, **kwargs):
        with self.lock:
            if self.closed:raise s.SemanticSearchError('The search generation changed; retry the search.')
            threshold=self.cutoff() if cutoff is None else cutoff
            batch=self.collect(con,query,**kwargs)
            groups=self.select(batch,threshold)
            for group in groups:
                group['results']=s.attach_page_locations(con,group['results'])
                if cluster_results and group['results']:
                    terms={};rows=group['results']
                    for start in range(0,len(rows),400):
                        terms.update(s.fetch_evidence_terms(con,[r['evidence_id'] for r in rows[start:start+400]]))
                    annotated=[dict(r,matched_registered_terms=sorted(terms.get(r['evidence_id'],{})),
                         matched_term_idf={term:meta['idf'] for term,meta in terms.get(r['evidence_id'],{}).items()}) for r in rows]
                    s.apply_clusters(annotated)
                    for row,annotation in zip(rows,annotated):
                        row.update(cluster_id=annotation['cluster_id'],cluster_label=annotation['cluster_label'])
            trace={**batch['trace'],'semantic_cutoff':threshold}
            plan=make_plan(query,trace)
            # Optional display diagnostics run only on the already selected rows.
            for group in groups:
                for row in group['results']:
                    anchors=[word for word in plan.raw_query_terms if word in s.token_list(row['verbatim_text'])]
                    row['discovered_phrases']=s.discovered_phrases_for_row(
                        row.get('heading') or '',row['verbatim_text'],plan,[],{word:[word] for word in anchors})
            rows=groups if kwargs.get('per_period') else (groups[0]['results'] if groups else [])
            return rows,plan

    def close(self):
        self.closed=True
        self.runtime.close();self.store.close()


_backends={}
_registry_lock=threading.RLock()


def get_backend(index, *, profile=None):
    path=Path(index).resolve()
    if profile is None:
        profile=load_profile()
    if profile is None:
        raise s.SemanticSearchError('Set THEOLOGIA_SEARCH_PROFILE to a prepared local profile.')
    key=(path, profile.active_path)
    with _registry_lock:
        backend=_backends.get(key)
        if backend and (not backend.store.unchanged() or backend.profile!=profile):
            with backend.lock:backend.close()
            del _backends[key];backend=None
        if backend is None:
            try:backend=Backend(path,profile=profile)
            except (OSError,ValueError,KeyError,ImportError,sqlite3.Error) as error:
                raise s.SemanticSearchError(f'Cannot initialize semantic search: {safe_error(error)}. See LOCAL_SEARCH.md for setup.') from error
            _backends[key]=backend
        return backend


def close_backends():
    with _registry_lock:
        for backend in _backends.values():
            with backend.lock:backend.close()
        _backends.clear()


atexit.register(close_backends)
