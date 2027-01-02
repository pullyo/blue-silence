"""Narrow real-use Kimchi Master lane: independently recomputed text tools.

Stores evidence of a successful use, not a claim that a skill caused success.
Only explicit human KEEP review can supply bounded advisory recall.
"""
import time
from . import real_document as doc, skill_registry as skills
from .mcp_bridge import _decode

MAX_AGE=30*24*3600
MAX_SCAN=32
SCHEMA="""
CREATE TABLE IF NOT EXISTS skill_memory (
 job TEXT PRIMARY KEY REFERENCES agent_jobs(id), name TEXT NOT NULL,
 revision INTEGER NOT NULL, skill_sha256 TEXT NOT NULL, evidence_sha256 TEXT NOT NULL,
 FOREIGN KEY(name,revision) REFERENCES skill_versions(name,revision)
);
CREATE TABLE IF NOT EXISTS skill_memory_reviews (
 seq INTEGER PRIMARY KEY, job TEXT NOT NULL REFERENCES skill_memory(job),
 decision TEXT NOT NULL CHECK(decision IN ('KEEP','DEFER','DROP')),
 reason TEXT NOT NULL, reviewed_at REAL NOT NULL, expires_at REAL
);
"""


def _proof(db,job):
    from .agent_runtime import _expected
    row=db.execute('SELECT * FROM agent_jobs WHERE id=?',(job,)).fetchone()
    if not row or row['status']!='VERIFIED' or row['consumed_at'] is None:
        raise ValueError('independent skill evidence required')
    plan=_decode(row['plan'])
    if doc.digest(doc.canonical(plan))!=row['plan_sha256'] or plan['source'] is not None:
        raise ValueError('unsupported or changed evidence')
    meta=plan['skill']
    if not meta or meta.get('origin')!='registered' or meta.get('task')!='text':
        raise ValueError('registered text skill required')
    skill=skills.resolve(db,meta,'text')
    calls=plan['calls']
    rows=db.execute('SELECT * FROM agent_steps WHERE job=? ORDER BY ordinal',(job,)).fetchall()
    if not calls or len(calls)!=len(rows) or len(calls)>8:
        raise ValueError('skill evidence incomplete')
    hashes=[]
    for index,(call,step) in enumerate(zip(calls,rows)):
        if (step['ordinal']!=index or step['status']!='VERIFIED' or not step['receipt'] or
            doc.digest(step['receipt'].encode('utf-8'))!=step['receipt_sha256'] or
            call['kind']!='mcp' or call['config']['external'] is not False or
            call['tool'] not in {'mcp.builtin.text.stats','mcp.builtin.text.sha256'} or
            call['tool']!='mcp.builtin.'+call['mcp_name'] or set(call['arguments'])!={'text'}):
            raise ValueError('skill evidence not independently verified')
        receipt=_decode(step['receipt'])
        expected=_expected(call['mcp_name'],call['arguments'])
        if (receipt.get('tool_call_sha256')!=call['binding'] or receipt.get('tool')!=call['tool'] or receipt.get('agent_independent_verification') is not True or
            doc.digest(doc.canonical(receipt.get('result')))!=receipt.get('result_sha256') or
            doc.canonical(receipt['result']['structuredContent'])!=doc.canonical(expected) or
            receipt.get('expected_sha256')!=doc.digest(doc.canonical(expected))):
            raise ValueError('skill evidence mismatch')
        hashes.append(step['receipt_sha256'])
    return skill,doc.digest(doc.canonical([job,row['plan_sha256'],hashes]))


def record(db,job):
    """The durable agent receipts are the journal. Archive eligible references only."""
    try:
        skill,seal=_proof(db,job)
    except (ValueError,KeyError,TypeError,AttributeError):
        return
    db.execute('INSERT OR IGNORE INTO skill_memory VALUES(?,?,?,?,?)',
               (job,skill.name,skill.revision,skill.sha256,seal))


def _revalidate(db,item):
    skill,seal=_proof(db,item['job'])
    if (skill.name,skill.revision,skill.sha256,seal)!=(item['name'],item['revision'],item['skill_sha256'],item['evidence_sha256']):
        raise ValueError('skill evidence changed')
    return skill


def evidence(db,name):
    rows=db.execute("""
        SELECT m.*,r.decision,r.reason,r.reviewed_at,r.expires_at FROM skill_memory m
        LEFT JOIN skill_memory_reviews r ON r.seq=(SELECT max(seq) FROM skill_memory_reviews WHERE job=m.job)
        WHERE m.name=? ORDER BY m.rowid DESC LIMIT ?
    """,(name,MAX_SCAN)).fetchall()
    now=time.time()
    items=[]
    for row in rows:
        try:
            _revalidate(db,row)
            valid=True
        except (ValueError,KeyError,TypeError,AttributeError):
            valid=False
        decision=row['decision'] or 'PENDING'
        items.append({'job':row['job'],'revision':row['revision'],'decision':decision,
                      'reason':row['reason'] or 'INDEPENDENT_EVIDENCE_REVIEW_REQUIRED',
                      'evidence_valid':valid,'expires_at':row['expires_at'],
                      'recall_eligible':valid and decision=='KEEP' and row['reviewed_at'] is not None and row['expires_at'] is not None and row['reviewed_at']<=now<row['expires_at'],
                      'execution_authority':False})
    return items


def review(db,job,decision):
    if decision not in {'keep','defer','drop'}:
        raise ValueError('invalid memory review')
    row=db.execute('SELECT * FROM skill_memory WHERE job=?',(job,)).fetchone()
    if not row:
        raise ValueError('unknown skill evidence')
    if decision=='keep':
        _revalidate(db,row)
    now=time.time()
    reason={'keep':'USER_APPROVED_VERIFIED_USE','defer':'USER_DEFERRED','drop':'USER_DROPPED'}[decision]
    with db:
        db.execute('INSERT INTO skill_memory_reviews(job,decision,reason,reviewed_at,expires_at) VALUES(?,?,?,?,?)',
                   (job,decision.upper(),reason,now,now+MAX_AGE if decision=='keep' else None))
    return {'job':job,'decision':decision.upper(),'reason':reason,'execution_authority':False}


def reviewed_count(db,skill):
    """A bounded fact count, never instructions or automatically elevated authority."""
    if skill.task!='text' or not db.execute("SELECT 1 FROM sqlite_master WHERE name='skill_memory' AND type='table'").fetchone():
        return 0
    return min(3,sum(item['revision']==skill.revision and item['recall_eligible'] for item in evidence(db,skill.name)))
