"""One separately consented independent reviewer after sealed trusted tests."""
import json
from pathlib import Path
from . import project_sol, codex_sol
from .real_document import canonical, digest

CODES={'LOGIC_ERROR','REQUIREMENT_MISMATCH','SCOPE_CONFLICT','MISSING_CONTEXT',
       'REGRESSION_RISK','SAFETY_RISK','OTHER'}

def packet(value):
    plan=value['plan']; proof=value['test_receipt']; policy=value['review_policy']
    base, candidate=project_sol._review_packet(plan,plan['changes'])
    body=json.loads(base)
    evidence={'candidate_sha256':candidate,'plan_sha256':value['plan_sha256'],
              'test_receipt_sha256':policy['test_receipt_sha256'],
              'manifest_sha256':proof['manifest_sha256'],'suite_sha256':proof['suite_sha256'],
              'omitted_sha256':proof['omitted_sha256'],
              'policy_sha256':digest(canonical(policy)),
              'counts':{k:proof[k] for k in ('reported_tests','passed','skipped','failures','errors',
                                            'expected_failures','unexpected_successes')},
              'reason_codes':policy['reasons']}
    if 'bounded_repair' in plan:
        marker=plan['bounded_repair']
        lineage=marker['lineage']
        body['bounded_repair_lineage']={k:lineage[k] for k in ('parent_goal','parent_changes','parent_binding')}
        evidence['lineage_sha256']=digest(canonical(lineage))
    tag=digest(canonical(evidence))
    body['candidate_sha256']=tag
    body['trusted_test_evidence']=evidence
    raw=canonical(body)
    project_sol._check_packet(raw)
    return raw,tag

def _result(value,raw,tag,message,receipt):
    if not project_sol._receipt_ok(receipt,digest(raw),complete=True):
        raise ValueError('REVIEW_RECEIPT_INVALID')
    if not isinstance(message,str) or digest(message.encode())!=receipt['output_sha256']:
        raise ValueError('REVIEW_RECEIPT_INVALID')
    plan=value['plan']
    if 'bounded_repair' in plan:
        marker=plan['bounded_repair']
        workers=marker['lineage']['parent_worker_receipts']+[marker['transport_receipt']]
    else:
        cards=plan['codex_sol']['cards']
        workers=[a['receipt'] for c in cards for a in c['attempts'] if a['receipt'] is not None]
    if (receipt['thread_id'] in {r['thread_id'] for r in workers}
            or receipt['started_ns']<max(r['ended_ns'] for r in workers)):
        raise ValueError('REVIEW_NOT_INDEPENDENT')
    try:
        verdict=project_sol._decode(message)
    except (ValueError,RecursionError) as exc:
        raise ValueError('REVIEW_MALFORMED') from exc
    if type(verdict) is not dict or verdict.get('candidate_sha256')!=tag:
        raise ValueError('REVIEW_BINDING_MISMATCH')
    keys={'candidate_sha256','verdict'}
    if verdict.get('verdict')=='PASS' and set(verdict)==keys:
        return 'PASS'
    if verdict.get('verdict')=='FAIL' and set(verdict) in (keys,keys|{'reason_code'},keys|{'reason_code','affected_path'}):
        if ('reason_code' in verdict and (type(verdict['reason_code']) is not str or verdict['reason_code'] not in CODES)
                or 'affected_path' in verdict and verdict['affected_path'] not in value['plan']['write_scope']):
            raise ValueError('REVIEW_MALFORMED')
        return 'FAIL'
    raise ValueError('REVIEW_MALFORMED')

def read(db,value):
    row=db.execute('SELECT packet_sha256,record,record_sha256 FROM project_post_test_review_evidence WHERE job=?',
                   (value['id'],)).fetchone()
    if not row: return value
    raw,tag=packet(value)
    if row['packet_sha256']!=digest(raw):
        raise ValueError('POST_TEST_REVIEW_BINDING')
    if row['record'] is None:
        return value|{'post_test_review':{'verdict':None,'reason':'REVIEW_ATTEMPT_UNRECEIPTED'}}
    if digest(row['record'].encode())!=row['record_sha256']:
        raise ValueError('POST_TEST_REVIEW_BINDING')
    rec=json.loads(row['record'])
    if (type(rec) is not dict or set(rec)!={'version','packet_sha256','candidate_sha256','receipt','response','verdict','reason'}
            or rec['version']!='v1' or rec['packet_sha256']!=digest(raw) or rec['candidate_sha256']!=tag):
        raise ValueError('POST_TEST_REVIEW_BINDING')
    if rec['verdict'] is not None:
        if _result(value,raw,tag,rec['response'],rec['receipt'])!=rec['verdict'] or rec['reason'] is not None:
            raise ValueError('POST_TEST_REVIEW_BINDING')
        if rec['verdict']=='PASS':
            # An independent review does not erase absent/incomplete oracle
            # evidence. Literal contract is only needed for deterministic lane.
            blockers={'ORACLE_ABSENT','ORACLE_INVENTORY_MISMATCH','ORACLE_SUITE_MISMATCH','ORACLE_INCOMPLETE_PASS'}
            state='REVIEW_PASSED_ORACLE_INCOMPLETE' if blockers.intersection(value['review_policy']['reasons']) else 'VERIFIED_BY_REVIEW'
        else: state='REVIEW_REJECTED'
    else:
        if rec['reason'] is None or rec['response'] is not None:
            raise ValueError('POST_TEST_REVIEW_BINDING')
        state='REVIEW_REQUIRED'
    return value|{'post_test_review':rec,'verification_state':state}

def run(db,job,*,confirm,executable=None,transport=None):
    from . import project_work as work
    value=work.status(db,job)
    if (value['status']!='TESTS_PASSED' or value.get('verification_state')!='REVIEW_REQUIRED'
            or 'risk_review' not in value['plan'] or value.get('post_test_review') is not None):
        raise ValueError('POST_TEST_REVIEW_SCOPE')
    raw,tag=packet(value)
    bounded='bounded_repair' in value['plan']
    if not bounded:
        if confirm((raw,))!='YES': return value
        # Recheck exact source/artifact/test receipt after consent and prior to call.
        current=work.status(db,job)
        if current!=value: raise ValueError('POST_TEST_REVIEW_EVIDENCE_CHANGED')
    with db:
        db.execute('INSERT INTO project_post_test_review_evidence(job,packet_sha256) VALUES(?,?)',
                   (job,digest(raw)))
    rec={'version':'v1','packet_sha256':digest(raw),'candidate_sha256':tag,
         'receipt':None,'response':None,'verdict':None,'reason':None}
    try:
        if bounded:
            # For a bounded repair, a review reservation is consumed even when
            # the separate consent fails. Read back the underlying evidence;
            # only this reservation is allowed to differ.
            if confirm((raw,))!='YES':
                raise ValueError('REPAIR_REVIEW_CONSENT_DECLINED')
            current=work.status(db,job)
            current.pop('post_test_review',None)
            if current!=value:
                raise ValueError('POST_TEST_REVIEW_EVIDENCE_CHANGED')
        if transport is None:
            from .model_connections import _configured_cli
            if _configured_cli({'executable':executable},'codex')!='INSTALLED':
                raise ValueError('CODEX_EXECUTABLE_UNVERIFIED')
            transport=codex_sol.CodexTransport(executable,source=Path(value['plan']['root']))
            transport.authenticate()
        # Stage-3 final hardening: recheck after authentication, immediately
        # prior to the external call. The reservation itself is the only
        # permissible difference from the separately consented evidence.
        current=work.status(db,job)
        current.pop('post_test_review',None)
        if current!=value:
            raise ValueError('POST_TEST_REVIEW_EVIDENCE_CHANGED')
        # Exact one-shot invocation. No implicit retry/fallback.
        message,receipt,reason,_=project_sol._attempt(transport,'review',raw)
        rec['receipt']=receipt
        if reason is not None: raise ValueError(reason)
        rec['verdict']=_result(value,raw,tag,message,receipt)
        rec['response']=message
    except (ValueError,OSError) as exc:
        rec['reason']=str(exc) if isinstance(exc,ValueError) else 'REVIEW_TRANSPORT_FAILED'
    encoded=canonical(rec).decode()
    with db:
        db.execute('UPDATE project_post_test_review_evidence SET record=?,record_sha256=? WHERE job=?',
                   (encoded,digest(encoded.encode()),job))
    return work.status(db,job)
