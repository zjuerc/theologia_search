"""Frozen-label, grouped validation of the actual production retrieval system."""
from __future__ import annotations

from datetime import datetime, timezone
import math
import os
from pathlib import Path
import re
import time

import numpy as np

try:
    from ..common import DEFAULT_INDEX_PATH
    from ..library_pipeline.storage import connection, digest, file_hash, now, read, write, writer_lock
except ImportError:
    from common import DEFAULT_INDEX_PATH
    from library_pipeline.storage import connection, digest, file_hash, now, read, write, writer_lock
from .backend import Backend
from .profiles import safe_error
from .store import ROOT

SETTINGS=[('global_n5',5,False),('global_n10',10,False),('global_n20',20,False),
          ('period_n5',5,True),('period_n10',10,True),('period_n20',20,True)]
PRIMARY=('global_n20','period_n10')


def interval(successes,total):
    if not total:return None
    z=1.959963984540054;p=successes/total;d=1+z*z/total
    center=(p+z*z/(2*total))/d
    radius=z*math.sqrt(p*(1-p)/total+z*z/(4*total*total))/d
    return [max(0,center-radius),min(1,center+radius)]


def confusion(rows,predictions):
    tp=sum(r['label']==1 and bool(p) for r,p in zip(rows,predictions))
    fp=sum(r['label']==0 and bool(p) for r,p in zip(rows,predictions))
    fn=sum(r['label']==1 and not p for r,p in zip(rows,predictions))
    tn=sum(r['label']==0 and not p for r,p in zip(rows,predictions))
    div=lambda a,b:a/b if b else None
    return {'tp':tp,'fp':fp,'tn':tn,'fn':fn,'precision':div(tp,tp+fp),'recall':div(tp,tp+fn),
            'tpr':div(tp,tp+fn),'tnr':div(tn,tn+fp),'fpr':div(fp,fp+tn),'fnr':div(fn,fn+tp),
            'f1':div(2*tp,2*tp+fp+fn),'accepted_labeled_pairs':tp+fp,
            'precision_interval_95':interval(tp,tp+fp),'recall_interval_95':interval(tp,tp+fn)}


def predict(rows,threshold):
    return [threshold is not None and r['rank_eligible'] and r['score']>=threshold for r in rows]


def choose_cutoff(profiles):
    """One cutoff: maximize TP, requiring nonempty precision >= .90 in both primary modes."""
    values=sorted({r['score'] for rows in profiles.values() for r in rows if r['rank_eligible']})
    choices=[]
    for cut in values:
        counts=[confusion(rows,predict(rows,cut)) for rows in profiles.values()]
        if all(c['precision'] is not None and c['precision']>=.9-1e-12 for c in counts):
            choices.append((sum(c['tp'] for c in counts),-sum(c['fp'] for c in counts),cut))
    return max(choices)[2] if choices else None


def verify_reference(con, path):
    reference=read(path)
    pairs=reference['judgments'];passages={p['passage_id']:p for p in reference['passages']}
    queries={q['query_id']:q for q in reference['queries']}
    if any(not re.fullmatch(r'[A-Za-z0-9_-]+', key) for key in queries):
        raise ValueError('Invalid reference query ID')
    if not pairs or {p['grade'] for p in pairs}!={0,2}:raise ValueError('Reference needs both relevance grades')
    checked={}
    for passage in passages.values():
        eid=passage['evidence_id']
        if eid not in checked:
            row=con.execute('SELECT source_id,verbatim_text FROM evidence WHERE evidence_id=?',(eid,)).fetchone()
            if row is None:raise ValueError('Reference evidence missing: '+eid)
            checked[eid]=(row['source_id'],row['verbatim_text'])
        sid,text=checked[eid]
        if sid!=passage['source_id'] or digest(text)!=passage['evidence_sha256'] or text!=passage['text']:
            raise ValueError('Reference full-text/source binding changed: '+eid)
        if passage['start']!=0 or passage['end']!=len(text):raise ValueError('Reference no longer uses a full block')
    rows=[];seen=set()
    for pair in pairs:
        q=queries[pair['query_id']];p=passages[pair['passage_id']]
        identity=(pair['query_id'],p['evidence_id'])
        if identity in seen:raise ValueError('Duplicate judged query/evidence pair')
        seen.add(identity)
        if pair['grade'] not in (0,2):raise ValueError('Unexpected gold relevance grade')
        rows.append({'pair_id':pair['pair_id'],'query_id':pair['query_id'],'evidence_id':p['evidence_id'],
                     'topic_id':q['topic_id'],'group':q.get('group') or q['topic_id'],
                     'label':int(pair['grade']==2)})
    # Verify no judged parent evidence crosses validation groups.
    membership={}
    for row in rows:membership.setdefault(row['evidence_id'],set()).add(row['group'])
    if any(len(groups)>1 for groups in membership.values()):raise ValueError('Evidence leaks across validation groups')
    if len({row['group'] for row in rows})<2 or {r['query_id'] for r in rows}!=set(queries):
        raise ValueError('Reference needs judged queries in at least two distinct validation groups')
    return reference,rows


def compact(batch):
    return {'query':batch['query'],'limit':batch['limit'],'per_period':batch['per_period'],'criteria':None,
            'groups':batch['groups'],'trace':batch['trace'],
            'candidates':{eid:{k:r[k] for k in ('evidence_id','reranker_score','reranker_logit','embedding_cosine','advanced_filter_matches')}
                          for eid,r in batch['candidates'].items()}}


def profile_batch(maximum,n,per_period):
    if per_period:
        groups=[{**g,'candidate_ids':g['candidate_ids'][:2*n]} for g in maximum['groups']]
    else:
        candidates=maximum['candidates']
        ids=sorted(candidates,key=lambda eid:(-candidates[eid]['embedding_cosine'],eid))[:2*n]
        groups=[{'period_id':'all','period_label':'All periods',
                 'eligible_count':sum(g['eligible_count'] for g in maximum['groups']),'candidate_ids':ids}]
    return {**maximum,'limit':n,'per_period':per_period,'groups':groups}


def profile_rows(batches,gold,n,per_period):
    result=[]
    by_query={}
    for qid,maximum in batches.items():
        batch=profile_batch(maximum,n,per_period)
        ranks={}
        for group in batch['groups']:
            for rank,eid in enumerate(sorted(group['candidate_ids'],key=lambda eid:(-batch['candidates'][eid]['reranker_logit'],eid)),1):
                ranks[eid]=rank
        by_query[qid]=(batch,ranks)
    for label in gold:
        batch,ranks=by_query[label['query_id']]
        eid=label['evidence_id'];rank=ranks.get(eid)
        retrieved=rank is not None
        score=batch['candidates'][eid]['reranker_score'] if retrieved else None
        result.append({**label,'retrieved':retrieved,'reranker_rank':rank,'rank_eligible':retrieved and rank<=n,
                       'score':score,'candidate_miss':not retrieved,'final_rank_miss':retrieved and rank>n})
    return result


def coverage(batches,gold,n,per_period,cutoffs):
    known={}
    for r in gold:known.setdefault(r['query_id'],set()).add(r['evidence_id'])
    total=judged=empty=0
    for qid,maximum in batches.items():
        cut=cutoffs.get(qid)
        groups=Backend.select(profile_batch(maximum,n,per_period),cut) if cut is not None else []
        ids=[r['evidence_id'] for g in groups for r in g['results']]
        total+=len(ids);judged+=sum(eid in known[qid] for eid in ids);empty+=not bool(ids)
    return {'returned':total,'judged_returned':judged,'unjudged_returned':total-judged,'empty_queries':empty,
            'query_count':len(batches),'unjudged_policy':'Not counted as positives or negatives'}


def sweep(rows):
    values=sorted({r['score'] for r in rows if r['rank_eligible']},reverse=True)
    cuts=[None]+values
    points=[{'threshold':c,**confusion(rows,predict(rows,c))} for c in cuts]
    # Reachable operating curve only: never invent acceptance for hard retrieval misses.
    x=np.array([p['fpr'] for p in points]);y=np.array([p['tpr'] for p in points])
    auc=float(np.trapezoid(y,x)) if len(points)>1 else 0.0
    return {'points':points,'reachable_partial_auc':auc,'fpr_range':[0,float(max(x))],
            'tpr_ceiling':float(max(y)),'definition':'Area only under reachable system ROC; candidate and top-N rejections remain rejected.'}


def evaluate(batches,gold):
    features={name:profile_rows(batches,gold,n,period) for name,n,period in SETTINGS}
    groups=sorted({r['group'] for r in gold});folds=[]
    predictions={name:[False]*len(gold) for name,_,_ in SETTINGS}
    held_cuts={}
    for held in groups:
        train=[i for i,r in enumerate(gold) if r['group']!=held];test=[i for i,r in enumerate(gold) if r['group']==held]
        cut=choose_cutoff({name:[features[name][i] for i in train] for name in PRIMARY})
        for name,_,_ in SETTINGS:
            for i in test:predictions[name][i]=predict([features[name][i]],cut)[0]
        for i in test:held_cuts[gold[i]['query_id']]=cut
        folds.append({'held_out_group':held,'training_groups':[g for g in groups if g!=held],
                      'threshold':cut,'training_feasible':cut is not None,
                      'training_pairs':len(train),'held_out_pairs':len(test)})
    deployment=choose_cutoff({name:features[name] for name in PRIMARY})
    summaries={}
    for name,n,period in SETTINGS:
        rows=features[name]
        metrics=confusion(rows,predictions[name])
        calibration=confusion(rows,predict(rows,deployment))
        positives=[r for r in rows if r['label']]
        metrics.update(candidate_missed_positives=sum(r['candidate_miss'] for r in positives),
                       final_rank_missed_positives=sum(r['final_rank_miss'] for r in positives),
                       coverage=coverage(batches,gold,n,period,held_cuts))
        summaries[name]={'n':n,'per_period':period,'held_out':metrics,'calibration':calibration,'roc':sweep(rows)}
    met=all(summaries[name]['held_out']['precision'] is not None and summaries[name]['held_out']['precision']>=.9
            for name in PRIMARY) and all(f['training_feasible'] for f in folds)
    return {'version':1,'reference_pairs':len(gold),'folds':folds,
            'policy':'One cutoff maximizing TP subject to nonempty empirical precision >= .90 in both primary profiles; training groups only.',
            'primary_profiles':list(PRIMARY),'held_out_target_met':met,'deployment_threshold':deployment,
            'profiles':summaries,'label_limit':'Accepted AI reference labels; not independent human validation or full-library precision.',
            'unjudged_policy':'Every non-judged query/passage pair is unjudged, never implicitly negative.'},features


def plot_report(report,output):
    os.environ.setdefault('MPLCONFIGDIR',str(ROOT/'generated/qwen_search/matplotlib'))
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    fig,axes=plt.subplots(1,2,figsize=(11,4.5))
    for name in PRIMARY:
        data=report['profiles'][name];pts=data['roc']['points']
        label='CLI: 20 total' if name=='global_n20' else 'GUI: 10 per period'
        axes[0].plot([p['fpr'] for p in pts],[p['tpr'] for p in pts],label=label)
        points=[p for p in pts if p['precision'] is not None]
        axes[1].plot([p['recall'] for p in points],[p['precision'] for p in points],label=label)
    axes[0].set(xlabel='False positive rate on labeled pairs',ylabel='True positive rate on labeled pairs',xlim=(0,1),ylim=(0,1),title='Reachable whole-system ROC')
    axes[1].set(xlabel='Recall on labeled pairs',ylabel='Precision on labeled pairs',xlim=(0,1),ylim=(0,1),title='Whole-system precision and recall')
    axes[1].axhline(.9,color='gray',linestyle='--',label='90% target')
    for ax in axes:ax.grid(alpha=.25);ax.legend()
    fig.tight_layout();fig.savefig(output/'curves.png',dpi=180);fig.savefig(output/'curves.svg');plt.close(fig)


def _run(index=DEFAULT_INDEX_PATH,output=None, *, profile=None, staged=None, publish_cutoff=False, replay=None):
    output=Path(output) if output else ROOT/'generated/semantic_validation'/datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    output.mkdir(parents=True,exist_ok=True)
    if profile is None or profile.reference is None:
        raise ValueError('Calibration requires a search profile with a labeled reference.')
    backend=Backend(index,profile=profile,staged=staged)
    started=time.perf_counter()
    reference_path=profile.reference
    try:
        with connection(index) as con:
            reference_sha=file_hash(reference_path)
            reference,gold=verify_reference(con,reference_path)
            manifest={'created_at':now(),'sqlite_sha256':backend.store.sha,'contract_hash':backend.store.contract_hash,
                      'reference_sha256':reference_sha,'profiles':SETTINGS,'primary_profiles':PRIMARY,
                      'source_hashes':{p.name:file_hash(p) for p in Path(__file__).parent.glob('*.py')},
                      'policy':'precision>=.90; maximize recovered positive pairs; grouped outer holdout; no settings selected on held-out labels',
                      'full_text_bindings_verified':len({r['evidence_id'] for r in gold})}
            manifest_path=output/'manifest.json'
            for checkpoint in [p for p in (manifest_path if manifest_path.exists() else None,
                                            Path(replay)/'manifest.json' if replay else None) if p]:
                previous=read(checkpoint)
                for key in ('sqlite_sha256','contract_hash','reference_sha256','profiles'):
                    # JSON turns tuples into lists.
                    if digest(previous[key])!=digest(manifest[key]):raise ValueError('Validation resume contract changed: '+key)
            if not manifest_path.exists():write(manifest_path,manifest)
            batches={}
            for number,q in enumerate(reference['queries'],1):
                path=output/'queries'/(q['query_id']+'.json')
                saved=path if path.exists() else Path(replay)/'queries'/path.name if replay else None
                if saved and saved.exists():
                    batch=read(saved)
                    if batch['query']!=q['text'] or batch['trace']['contract_hash']!=backend.store.contract_hash:
                        raise ValueError('Saved query does not match the validation contract')
                else:
                    with backend.lock:batch=compact(backend.collect(con,q['text'],limit=20,per_period=True))
                    write(path,batch)
                batches[q['query_id']]=batch
                elapsed=time.perf_counter()-started
                write(output/'progress.json',{'status':'scoring','completed_queries':number,'total_queries':len(reference['queries']),
                    'elapsed_seconds':elapsed,'last_query':q['query_id'],'updated_at':now()})
                print(f'{number}/{len(reference["queries"])} {q["query_id"]}',flush=True)
        report,features=evaluate(batches,gold)
        report.update(sqlite_sha256=backend.store.sha,contract_hash=backend.store.contract_hash,
                      reference_sha256=reference_sha,elapsed_seconds=time.perf_counter()-started,completed_at=now())
        write(output/'report.json',report);write(output/'labeled_features.json',features)
        write(output/'runtime_audit.json',backend.runtime.audit())
        if not backend.store.unchanged() or file_hash(reference_path)!=reference_sha:
            raise ValueError('Protected source generation or reference changed during validation')
        plot_report(report,output)
        lines=['Production semantic search validation','',f'Reference: {reference_sha}',
               'Precision is measured only on judged reference pairs. Unjudged results are reported separately.',
               'Labels are accepted AI judgments; this is not independent human confirmation.','',
               '| Profile | TP | FP | TN | FN | Precision | Recall | Unjudged returned |',
               '| --- | --- | --- | --- | --- | --- | --- | --- |']
        for name,_,_ in SETTINGS:
            m=report['profiles'][name]['held_out'];pct=lambda x:'undefined' if x is None else f'{100*x:.1f}%'
            lines.append(f'| {name} | {m["tp"]} | {m["fp"]} | {m["tn"]} | {m["fn"]} | {pct(m["precision"])} | {pct(m["recall"])} | {m["coverage"]["unjudged_returned"]} |')
        lines+=['',f'Held-out 90% target met in both primary profiles: {report["held_out_target_met"]}',
                f'All-label calibration threshold: {report["deployment_threshold"]}',
                'ROC plots show reachable curves; fixed retrieval misses are never promoted to positives.']
        (output/'REPORT.md').write_text('\n'.join(lines)+'\n',encoding='utf-8')
        write(output/'progress.json',{'status':'completed','completed_queries':len(reference['queries']),
                                     'total_queries':len(reference['queries']),
                                     'held_out_target_met':report['held_out_target_met'],'updated_at':now()})
        print('Completed '+output.name,flush=True)
        return output
    except BaseException as error:
        write(output/'error.json',{'error':safe_error(error),'updated_at':now()});raise
    finally:backend.close()


def run(index=DEFAULT_INDEX_PATH,output=None, **options):
    output=Path(output) if output else ROOT/'generated/semantic_validation'/datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    output.mkdir(parents=True,exist_ok=True)
    with writer_lock(output/'run.lock'):
        return _run(index,output,**options)
