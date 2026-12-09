"""Adapters preserving existing search-call signatures and CLI grouping."""
from __future__ import annotations

from pathlib import Path
import sqlite3

try:
    from .. import search as s
except ImportError:
    import search as s
from .backend import get_backend
from .profiles import safe_error


def index_for(con):
    return Path(next(row[2] for row in con.execute('PRAGMA database_list') if row[1]=='main'))


def backend_for(con, profile):
    index = index_for(con)
    return get_backend(index, profile=profile) if profile is not None else get_backend(index)


def search_concept(con, concept, lexicon=None, *, source_ids=None, authors=None, mentioned_authors=None,
                   section=None, limit=20, candidate_limit=100, include_cooccurrence=False,
                   cluster_results=False, profile=None, **unused):
    try:
        return backend_for(con,profile).search(con,concept,limit=limit,source_ids=source_ids,
                    authors=authors,mentioned_authors=mentioned_authors,section=section,cluster_results=cluster_results)
    except s.SemanticSearchError:raise
    except (OSError,ValueError,RuntimeError,TypeError,KeyError,ImportError,sqlite3.Error) as error:raise s.SemanticSearchError(safe_error(error)) from error


def search_concept_by_period(con, concept, lexicon=None, *, source_ids=None, authors=None, mentioned_authors=None,
                             section=None, limit=20, candidate_limit=100, include_cooccurrence=False,
                             cluster_results=False, include_unclassified=True, profile=None, **unused):
    try:
        return backend_for(con,profile).search(con,concept,limit=limit,per_period=True,source_ids=source_ids,
                    authors=authors,mentioned_authors=mentioned_authors,section=section,
                    cluster_results=cluster_results,include_unclassified=include_unclassified)
    except s.SemanticSearchError:raise
    except (OSError,ValueError,RuntimeError,TypeError,KeyError,ImportError,sqlite3.Error) as error:raise s.SemanticSearchError(safe_error(error)) from error


def search_advanced(con, criteria, lexicon=None, *, limit=20, candidate_limit=100, profile=None, **unused):
    criteria=s.validate_advanced_criteria(criteria)
    if not criteria.concept:return s.search_advanced(con,criteria,{},limit=limit,candidate_limit=candidate_limit)
    try:return backend_for(con,profile).search(con,criteria.concept,limit=limit,criteria=criteria)
    except s.SemanticSearchError:raise
    except (OSError,ValueError,RuntimeError,TypeError,KeyError,ImportError,sqlite3.Error) as error:raise s.SemanticSearchError(safe_error(error)) from error


def search_advanced_by_period(con, criteria, lexicon=None, *, limit=20, candidate_limit=100,
                             include_unclassified=True, profile=None, **unused):
    criteria=s.validate_advanced_criteria(criteria)
    if not criteria.concept:
        period_ids=s.periods.ORDERED_PERIODS if include_unclassified else s.periods.ORDERED_PERIODS[:-1]
        groups=[]
        for pid in period_ids:
            rows,_=s.search_advanced(con,criteria,{},limit=limit,candidate_limit=candidate_limit,
                                     period_filter_id=pid,metadata_per_period_limit=limit)
            if rows or pid!=s.periods.UNCLASSIFIED:
                groups.append({'period_id':pid,'period_label':s.periods.PERIOD_LABELS[pid],'results':rows})
        return groups,None
    try:return backend_for(con,profile).search(con,criteria.concept,limit=limit,per_period=True,
                    criteria=criteria,include_unclassified=include_unclassified)
    except s.SemanticSearchError:raise
    except (OSError,ValueError,RuntimeError,TypeError,KeyError,ImportError,sqlite3.Error) as error:raise s.SemanticSearchError(safe_error(error)) from error
