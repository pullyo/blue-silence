"""Offline opt-in experiment: independent post-test review of 2–4 isolated jobs.

No CLI, no automatic deployment, no acceptance path. A batch is experiment-only,
never confers VERIFIED_BY_REVIEW. Caller must pass an explicitly authenticated
(or offline mock) transport and two independent exact-consent callbacks.
"""
import json
from pathlib import Path
from . import project_sol, project_post_test_review as post
from .real_document import canonical,digest

MAX_ITEMS=4
SCHEMA='''
CREATE TABLE IF NOT EXISTS experiment_batch_review (
 batch TEXT PRIMARY KEY, packet_sha256 TEXT NOT NULL, record TEXT, record_sha256 TEXT
);
CREATE TABLE IF NOT EXISTS experiment_batch_review_jobs (
 job TEXT PRIMARY KEY, batch TEXT NOT NULL REFERENCES experiment_batch_review(batch),
 item_sha256 TEXT NOT NULL
);
'''

def check_scope(values):
    if type(values) is not list or not 2<=len(values)<=MAX_ITEMS:
        raise ValueError('BATCH_REVIEW_SIZE')
    roots=[];jobs=[];threads=set()
    for value in values:
        plan=value['plan']
        if (value['status']!='TESTS_PASSED' or value.get('verification_state')!='REVIEW_REQUIRED'
                or 'risk_review' not in plan or plan.get('verification_first')!='v1'
                or 'bounded_repair' in plan or 'codex_sol' not in plan
                or value.get('post_test_review') is not None or len(plan['write_scope'])!=1
                or len(plan['changes'])!=1 or value['id'] in jobs):
            raise ValueError('BATCH_REVIEW_SCOPE')
        root=Path(plan['root'])
        if not root.is_absolute() or any(root==r or root in r.parents or r in root.parents for r in roots):
            raise ValueError('BATCH_REVIEW_NOT_ISOLATED')
        roots.append(root);jobs.append(value['id'])
        for c in plan['codex_sol']['cards']:
            for a in c['attempts']:
                r=a['receipt']
                if r is None or r['thread_id'] is None:continue
                if r['thread_id'] in threads:raise ValueError('BATCH_REVIEW_WORKER_THREAD_REUSE')
                threads.add(r['thread_id'])


def prepare(values):
    check_scope(values)
    items=[]
    for value in values:
        raw,_=post.packet(value)
        items.append({'item_sha256':digest(raw),'review':json.loads(raw)})
    if len({item['item_sha256'] for item in items})!=len(items):
        raise ValueError('BATCH_REVIEW_DUPLICATE_ITEM')
    batch=digest(canonical(items))
    raw=canonical({'version':'experimental-v1','batch_sha256':batch,'items':items})
    project_sol._check_packet(raw)
    return raw


def validate(values,raw,message,receipt):
    if prepare(values)!=raw:raise ValueError('BATCH_REVIEW_BINDING')
    if not project_sol._receipt_ok(receipt,digest(raw),complete=True):
        raise ValueError('BATCH_REVIEW_RECEIPT')
    if not isinstance(message,str) or digest(message.encode())!=receipt['output_sha256']:
        raise ValueError('BATCH_REVIEW_RECEIPT')
    workers=[a['receipt'] for v in values for c in v['plan']['codex_sol']['cards']
             for a in c['attempts'] if a['receipt'] is not None]
    if (not workers or receipt['thread_id'] in {r['thread_id'] for r in workers}
            or receipt['started_ns']<max(r['ended_ns'] for r in workers)):
        raise ValueError('BATCH_REVIEW_NOT_INDEPENDENT')
    try:out=project_sol._decode(message)
    except (ValueError,RecursionError) as exc:raise ValueError('BATCH_REVIEW_MALFORMED') from exc
    packet=json.loads(raw)
    if (type(out) is not dict or set(out)!={'batch_sha256','results'} or out['batch_sha256']!=packet['batch_sha256']
            or type(out['results']) is not list or len(out['results'])!=len(values)):
        raise ValueError('BATCH_REVIEW_BINDING')
    verdicts=[]
    # Require exact input order and both bindings; do not accept partial results.
    for value,item,result in zip(values,packet['items'],out['results'],strict=True):
        keys={'item_sha256','candidate_sha256','verdict'}
        if (type(result) is not dict or result.get('item_sha256')!=item['item_sha256']
                or result.get('candidate_sha256')!=item['review']['candidate_sha256']):
            raise ValueError('BATCH_REVIEW_BINDING')
        if result.get('verdict')=='PASS' and set(result)==keys:verdicts.append('PASS')
        elif (result.get('verdict')=='FAIL' and set(result) in (keys|{'reason_code'},keys|{'reason_code','affected_path'})
                and type(result.get('reason_code')) is str and result['reason_code'] in post.CODES
                and ('affected_path' not in result or result['affected_path'] in value['plan']['write_scope'])):
            verdicts.append('FAIL')
        else:raise ValueError('BATCH_REVIEW_MALFORMED')
    return verdicts


def run(db,jobs,*,confirm_item,confirm_batch,transport):
    """Explicit one-shot experimental call. A mock transport is used in all tests."""
    from . import project_work as work
    values=[work.status(db,job) for job in jobs]
    raw=prepare(values);parsed=json.loads(raw);tag=parsed['batch_sha256']
    # Both each exact item and their aggregate must be approved.
    for value,item in zip(values,parsed['items'],strict=True):
        if confirm_item(value['id'],canonical(item['review']))!='YES':return None
    if confirm_batch(raw)!='YES':return None
    if [work.status(db,job) for job in jobs]!=values:
        raise ValueError('BATCH_REVIEW_EVIDENCE_CHANGED')
    db.executescript(SCHEMA)
    # Reserve each job atomically. A crashed or unreceipted attempt is not retried.
    with db:
        db.execute('INSERT INTO experiment_batch_review(batch,packet_sha256) VALUES(?,?)',(tag,digest(raw)))
        for job,item in zip(jobs,parsed['items'],strict=True):
            db.execute('INSERT INTO experiment_batch_review_jobs(job,batch,item_sha256) VALUES(?,?,?)',(job,tag,item['item_sha256']))
    rec={'version':'experimental-v1','batch_sha256':tag,'packet_sha256':digest(raw),
         'receipt':None,'response':None,'verdicts':None,'reason':None,'adopted':False}
    try:
        if [work.status(db,job) for job in jobs]!=values:
            raise ValueError('BATCH_REVIEW_EVIDENCE_CHANGED')
        message,receipt,reason,_=project_sol._attempt(transport,'review_batch',raw)
        rec['receipt']=receipt
        if reason is not None:raise ValueError(reason)
        if [work.status(db,job) for job in jobs]!=values:
            raise ValueError('BATCH_REVIEW_EVIDENCE_CHANGED')
        rec['verdicts']=validate(values,raw,message,receipt)
        rec['response']=message
    except (ValueError,OSError) as exc:
        rec['reason']=str(exc) if isinstance(exc,ValueError) else 'BATCH_REVIEW_TRANSPORT_FAILED'
    encoded=canonical(rec).decode()
    with db:
        db.execute('UPDATE experiment_batch_review SET record=?,record_sha256=? WHERE batch=?',(encoded,digest(encoded.encode()),tag))
    return rec


def read(db,jobs):
    """Re-validate a durable experimental record; never alters project status."""
    from . import project_work as work
    values=[work.status(db,job) for job in jobs]
    raw=prepare(values);parsed=json.loads(raw);tag=parsed['batch_sha256']
    row=db.execute('SELECT packet_sha256,record,record_sha256 FROM experiment_batch_review WHERE batch=?',(tag,)).fetchone()
    if not row or row[0]!=digest(raw):raise ValueError('BATCH_REVIEW_RECORD_BINDING')
    bound=db.execute('SELECT job,item_sha256 FROM experiment_batch_review_jobs WHERE batch=?',(tag,)).fetchall()
    if {tuple(x) for x in bound}!={(job,item['item_sha256']) for job,item in zip(jobs,parsed['items'],strict=True)}:
        raise ValueError('BATCH_REVIEW_RECORD_BINDING')
    if row[1] is None:return None
    if digest(row[1].encode())!=row[2]:raise ValueError('BATCH_REVIEW_RECORD_BINDING')
    rec=project_sol._decode(row[1])
    if (type(rec) is not dict or set(rec)!={'version','batch_sha256','packet_sha256','receipt','response','verdicts','reason','adopted'}
            or rec['version']!='experimental-v1' or rec['batch_sha256']!=tag
            or rec['packet_sha256']!=digest(raw) or rec['adopted'] is not False):
        raise ValueError('BATCH_REVIEW_RECORD_BINDING')
    if rec['verdicts'] is not None:
        if rec['reason'] is not None or validate(values,raw,rec['response'],rec['receipt'])!=rec['verdicts']:
            raise ValueError('BATCH_REVIEW_RECORD_BINDING')
    elif rec['response'] is not None or type(rec['reason']) is not str:
        raise ValueError('BATCH_REVIEW_RECORD_BINDING')
    return rec


def preview_states(values,verdicts):
    """Display only non-adopting experiment outcomes, preserving oracle blockers."""
    blockers={'ORACLE_ABSENT','ORACLE_INVENTORY_MISMATCH','ORACLE_SUITE_MISMATCH','ORACLE_INCOMPLETE_PASS'}
    if len(values)!=len(verdicts):raise ValueError('BATCH_REVIEW_BINDING')
    out=[]
    for value,verdict in zip(values,verdicts,strict=True):
        if verdict=='FAIL':out.append('REVIEW_REJECTED_EXPERIMENT_ONLY')
        elif verdict=='PASS':
            out.append('REVIEW_PASSED_ORACLE_INCOMPLETE' if blockers.intersection(value['review_policy']['reasons'])
                       else 'REVIEW_ACCEPTED_EXPERIMENT_ONLY')
        else:raise ValueError('BATCH_REVIEW_MALFORMED')
    return out
