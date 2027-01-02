"""Bounded local model tool selection and exact, single-use agent plans.

Models propose only registry names and typed arguments. The controller alone
binds observations and approves, records and invokes actions. No arbitrary
commands, model-selected files, installation, or remote provider calls.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import time
import unicodedata
from uuid import uuid4
from . import real_document as doc, mcp_bridge as mcp, file_tools
from .approval_gate import APPROVAL_TTL, approval_matches
from .document_execution import DocumentController
from .document_advisor import CONFIG, document_entries
from . import skill_registry as skills
from .skill_registry import guidance
from .tool_registry import builtin_registry, file_registry

MAX_INPUT=8000
MAX_OUTPUT=8192
MAX_CALLS=8
MAX_ROUNDS=3
MAX_PRIOR_BYTES=2048
SCHEMA="""
CREATE TABLE IF NOT EXISTS agent_jobs(
 id TEXT PRIMARY KEY, plan TEXT NOT NULL, plan_sha256 TEXT NOT NULL,
 approval TEXT NOT NULL, expires_at REAL NOT NULL, consumed_at REAL,
 status TEXT NOT NULL, reason TEXT, document_job TEXT, verification TEXT
);
CREATE TABLE IF NOT EXISTS agent_steps(
 job TEXT NOT NULL REFERENCES agent_jobs(id), ordinal INTEGER NOT NULL,
 status TEXT NOT NULL, child_id TEXT, receipt TEXT, receipt_sha256 TEXT,
 PRIMARY KEY(job,ordinal)
);
"""

def _json(value): return doc.canonical(value).decode('utf-8')

def _valid_request(request, *, strict=False):
    from .intent_router import validate_request
    validate_request(request, strict=strict)

def infer_local(payload,*,config=None):
    if not isinstance(payload,bytes) or len(payload)>MAX_INPUT:
        raise ValueError('agent input limit exceeded')
    try:
        if config is None:
            with CONFIG.open('rb') as f: raw=f.read(8193)
            if len(raw)>8192: raise ValueError('model configuration too large')
            cfg=mcp._decode(raw)
        else:
            cfg=config
        python,model=Path(cfg['python']),Path(cfg['model'])
        if not python.is_absolute() or not python.is_file() or not model.is_absolute() or not model.is_dir():
            raise ValueError('local model paths unavailable')
    except (OSError, KeyError, TypeError, json.JSONDecodeError) as exc:
        raise ValueError('local model configuration unavailable') from exc
    env={k:os.environ[k] for k in ('HOME','PATH','LANG','TMPDIR') if k in os.environ}
    env.update(HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1')
    try:
        if os.environ.get("BLUSIL_STOP_FILE"):
            from .codex_sol import _process
            from types import SimpleNamespace
            rc,stdout,_ = _process([str(python),'-I','-B',str(Path(__file__).with_name('agent_advisor_mlx.py')),str(model)],
                                   cwd=Path(__file__).parent,payload=payload,timeout=120,env=env,limit=MAX_OUTPUT+65536)
            run=SimpleNamespace(returncode=rc,stdout=stdout)
        else:
            run=subprocess.run([str(python),'-I','-B',str(Path(__file__).with_name('agent_advisor_mlx.py')),str(model)],
                           input=payload,capture_output=True,timeout=120,env=env,check=False)
    except subprocess.TimeoutExpired as exc: raise ValueError('local tool selector timed out') from exc
    if run.returncode==3:raise ValueError('전문 모델 답변이 완결되지 않았거나 길이 제한을 넘었습니다. 요청을 작게 나누어 다시 시도하세요.')
    if run.returncode!=0: raise ValueError('local tool selector failed: '+str(run.returncode))
    if len(run.stdout)>MAX_OUTPUT: raise ValueError('model output limit exceeded')
    return run.stdout.decode('utf-8')

def parse_selection(raw):
    if not isinstance(raw,str) or len(raw.encode('utf-8'))>MAX_OUTPUT:
        raise ValueError('invalid or oversized tool proposal')
    fence=re.fullmatch(r"```json[ \t]*\r?\n(.*?)\r?\n```",raw.strip(),re.DOTALL)
    try: result=mcp._decode(fence.group(1) if fence else raw)
    except (json.JSONDecodeError,UnicodeError) as exc: raise ValueError('model returned invalid JSON') from exc
    if not isinstance(result,dict): raise ValueError('invalid tool selection')
    if set(result)=={'clarify'}:
        val=result['clarify']
        if (not isinstance(val,str) or not val.strip() or len(val.encode('utf-8'))>600
            or any(unicodedata.category(c).startswith('C') for c in val)):
            raise ValueError('invalid clarification')
        return result
    if set(result)!={'calls'} or not isinstance(result['calls'],list) or not 1<=len(result['calls'])<=MAX_CALLS:
        raise ValueError('plan must contain 1–8 calls')
    for c in result['calls']:
        if not isinstance(c,dict) or set(c)!={'tool','arguments'} or not isinstance(c['tool'],str) or not isinstance(c['arguments'],dict):
            raise ValueError('invalid exact tool call')
    if len({doc.canonical(c) for c in result['calls']})!=len(result['calls']):
        raise ValueError('duplicate tool call')
    return result

def _cfgs(config_path, trusted):
    configs=[mcp.config()]
    if config_path is not None:
        configs.append(mcp.config(config_path,trusted=trusted))
    return configs

def _is_document(source):
    return source is not None and Path(source).suffix.lower()=='.hwpx'

def _read_source(source):
    return doc.source_bytes(source) if _is_document(source) else file_tools.source_bytes(source)

def _catalog(source_data, allow_edit, configs, source=None):
    choices={}
    if source_data is not None:
        kind="document" if _is_document(source) else "file"
        registry=builtin_registry() if kind=="document" else file_registry()
        for meta in registry.catalog():
            if not meta['read_only'] and not allow_edit: continue
            choices[meta['name']]={'registry':registry, 'metadata':meta, 'kind':kind}
    for cfg in configs:
        with mcp.session(cfg) as client:
            tools=client.discover()
            for name in cfg['allow_tools']:
                registry,full,descriptor=mcp.adapter(cfg,client,tools,name)
                if full in choices: raise ValueError('duplicate tool name')
                meta=registry.catalog()[0]
                choices[full]={'registry':registry,'metadata':meta,'kind':'mcp','config':cfg,
                               'mcp_name':name,'descriptor_sha256':descriptor}
    return choices

def _payload(request,choices,source_data,skill,prior=None,source=None):
    entries=(document_entries(doc.read_package(source_data)[1]) if _is_document(source)
             else file_tools.entries(source_data)) if source_data is not None else []
    packet={'request':request,
            'tools':[v['metadata']|{'metadata_trust':'untrusted_mcp_descriptor' if v['kind']=='mcp' else 'registered_local_tool'} for v in choices.values()],
            'document_observation':[],'omitted_entries':len(entries),
            'skill_guidance':guidance(skill) if skill else None,
            'prior_results':prior['results'] if prior else None}
    observation_key='document_observation' if _is_document(source) or source is None else 'file_observation'
    if observation_key=='file_observation':
        packet[observation_key]=packet.pop('document_observation')
        packet['file_type']=Path(source).suffix.lower()
    if len(doc.canonical(packet))>MAX_INPUT: raise ValueError('tool catalog exceeds 8000-byte selection budget')
    for entry in entries:
        candidate=packet|{observation_key:packet[observation_key]+[entry],
                          'omitted_entries':packet['omitted_entries']-1}
        if len(doc.canonical(candidate))>MAX_INPUT: break
        packet=candidate
    return doc.canonical(packet)

def build_plan(request,*,source=None,output=None,config_path=None,trusted=False,infer=infer_local,prior=None,registered_skills=()):
    _valid_request(request)
    inherited = source is None and prior is not None and prior.get('source') is not None
    inherited_output = inherited and output is None
    if inherited:
        source=prior['source']
        if inherited_output:
            output=prior.get('output')
    source=Path(source).expanduser().resolve() if source is not None else None
    output=Path(output).expanduser().resolve() if output is not None else None
    if inherited and str(source)!=prior['source']:
        raise ValueError('STALE_OBSERVATION')
    if inherited_output and prior.get('output') is not None and str(output)!=prior['output']:
        raise ValueError('STALE_OBSERVATION')
    if output is not None and (source is None or not output.is_dir()):
        raise ValueError('an explicit source and existing output directory are required')
    original=_read_source(source) if source else None
    if inherited and doc.digest(original)!=prior.get('source_sha256'):
        raise ValueError('STALE_OBSERVATION')
    task='document' if _is_document(source) else 'file' if source is not None else 'text'
    skill=skills.choose(task,request,registered_skills)
    configs=_cfgs(config_path,trusted)
    choices=_catalog(original,output is not None,configs,source)
    selected=parse_selection(infer(_payload(request,choices,original,skill,prior,source)))
    if 'clarify' in selected:
        return {'status':'CLARIFY','question':selected['clarify'],'execution_authority':False}
    if prior:
        anchor=prior['anchor']
        if anchor['round']>MAX_ROUNDS or anchor['calls_used']+len(selected['calls'])>MAX_CALLS:
            raise ValueError('AGENT_CHAIN_BUDGET_EXCEEDED')
        if any(_call_key(c) in anchor['seen'] for c in selected['calls']):
            raise ValueError('REPEATED_TOOL_CALL')
    calls=[]
    pairs=[]
    for c in selected['calls']:
        name,args=c['tool'],c['arguments']
        if name not in choices: raise ValueError('UNKNOWN_OR_OUT_OF_SCOPE_TOOL')
        if calls and calls[-1]['tool']=='file.replace':
            raise ValueError('file replacement must be the final single edit')
        if pairs and name!='document.replace':
            raise ValueError('document replacements must be a final contiguous group')
        v=choices[name]; observation=original if v['kind'] in {'document','file'} else doc.canonical(v['config'])
        binding=v['registry'].bind(name,args,observation)
        step={'tool':name,'arguments':args,'kind':v['kind'],'binding':binding}
        if v['kind']=='mcp':
            step|={'config':v['config'],'mcp_name':v['mcp_name'],'descriptor_sha256':v['descriptor_sha256']}
        elif name=='file.replace':
            file_tools.expected(original,args,source.suffix.lower())
        elif name=='document.replace':
            pairs.append((args['before'],args['after']))
        calls.append(step)
    document_plan=doc.preview(source,pairs,output) if pairs else None
    if original is not None and (_read_source(source)!=original or
            (document_plan and document_plan['source_sha256']!=doc.digest(original))):
        raise ValueError('STALE_OBSERVATION')
    return {'schema':'blusil-agent-plan/v1','request':request,'source':str(source) if source else None,
            'source_sha256':doc.digest(original) if original is not None else None,'output':str(output) if output else None,
            'skill':skill.metadata() if skill else None,'calls':calls,'document_plan':document_plan,
            'lineage':prior['anchor'] if prior else None}

def _call_key(call):
    return doc.digest(doc.canonical({'tool':call['tool'],'arguments':call['arguments']}))


def _expected(name,args):
    text=args['text']
    if name=='text.sha256':
        return {'sha256':hashlib.sha256(text.encode('utf-8')).hexdigest()}
    if name=='text.stats':
        return {'characters':len(text),'words':len(text.split()),'utf8_bytes':len(text.encode('utf-8'))}
    raise ValueError('no independent verifier for tool')

class AgentController:
    def __init__(self,db,root,progress=None):
        self.db,self.root=db,root
        self.progress=progress or (lambda kind,payload:None)

    def _row(self,job):
        r=self.db.execute('SELECT * FROM agent_jobs WHERE id=?',(job,)).fetchone()
        if r is None: raise ValueError('unknown agent job')
        return r

    def _steps(self,job):
        return self.db.execute('SELECT * FROM agent_steps WHERE job=? ORDER BY ordinal',(job,)).fetchall()

    def _block(self,job,reason):
        with self.db:
            self.db.execute("UPDATE agent_jobs SET status='BLOCKED',reason=?,verification=NULL WHERE id=?",(reason,job))
            self.db.execute("UPDATE agent_steps SET status='BLOCKED' WHERE job=? AND status='RUNNING'",(job,))
        return self.status(job)

    @staticmethod
    def _bulk_count(plan):
        document=plan['document_plan']
        if document and any(change['matches']>1 for change in document['changes']):
            return document['matches']
        return None

    def _result(self,job,row,plan):
        result={'id':job,'status':row['status'],'reason':row['reason'],'request':plan['request'],
                'source':plan['source'],'source_sha256':plan['source_sha256'],'output':plan['output'],'skill':plan['skill'],
                'approval':row['approval'] if row['status']=='WAITING_APPROVAL' else None,
                'consumed':row['consumed_at'] is not None,'plan_sha256':row['plan_sha256'],
                'document_job':row['document_job'],'lineage':plan.get('lineage'),'verification':mcp._decode(row['verification']) if row['verification'] else None,
                'steps':[],'execution_authority':False,'os_sandbox_verified':False}
        document=plan['document_plan']
        if document:
            result['document_matches']=document['matches']
            result['required_all_matches']=self._bulk_count(plan)
            counts={change['before']:change['matches'] for change in document['changes']}
        for s in self._steps(job):
            c=plan['calls'][s['ordinal']]
            result['steps'].append({'id':'call-'+str(s['ordinal']+1),'tool':c['tool'],'arguments':c['arguments'],
                                    'binding':c['binding'],'status':s['status'],'child_id':s['child_id'],
                                    'receipt':mcp._decode(s['receipt']) if s['receipt'] else None})
            if document and c['tool']=='document.replace':
                result['steps'][-1]['matches']=counts[c['arguments']['before']]
        return result

    def status(self,job):
        row=self._row(job); plan=mcp._decode(row['plan'])
        def invalid(reason):
            effective=dict(row) | {'status':'BLOCKED','reason':reason,'verification':None}
            return self._result(job,effective,plan)
        if doc.digest(doc.canonical(plan))!=row['plan_sha256']:
            # Do not expose or execute a tampered plan. Inspection is read-only.
            raise ValueError('PLAN_MISMATCH')
        if row['status']=='RUNNING':
            return invalid('UNRECEIPTED_EXECUTION')
        if row['status'] in {'VERIFIED','VERIFIED_STRUCTURE','COMPLETED_READ_ONLY','COMPLETED_UNVERIFIED'}:
            saved=self._steps(job)
            if [s['ordinal'] for s in saved]!=list(range(len(plan['calls']))):
                return invalid('RECEIPT_MISMATCH')
            for s,call in zip(saved,plan['calls']):
                if (s['status'] not in {'VERIFIED','COMPLETED_READ_ONLY','COMPLETED_UNVERIFIED'} or
                    not s['receipt'] or doc.digest(s['receipt'].encode('utf-8'))!=s['receipt_sha256']):
                    return invalid('RECEIPT_MISMATCH')
                receipt=mcp._decode(s['receipt'])
                if not isinstance(receipt,dict) or receipt.get('tool_call_sha256',receipt.get('binding'))!=call['binding']:
                    return invalid('RECEIPT_MISMATCH')
                if call['tool']!='document.replace':
                    if doc.digest(doc.canonical(receipt.get('result')))!=receipt.get('result_sha256'):
                        return invalid('RECEIPT_MISMATCH')
                if call['tool']=='file.search':
                    data=receipt.get('result')
                    if (s['status']!='COMPLETED_READ_ONLY' or not isinstance(data,dict) or
                        data.get('source_sha256')!=plan['source_sha256'] or data.get('query')!=call['arguments']['query']):
                        return invalid('RECEIPT_MISMATCH')
                if call['tool']=='file.replace':
                    try:
                        good=(s['status']=='VERIFIED' and receipt.get('agent_independent_verification') is True and
                              file_tools.verify_copy(Path(plan['source']),Path(plan['output']),self._source(plan),call['arguments'],receipt['result']))
                    except (ValueError,OSError,KeyError,TypeError):
                        good=False
                    if not good: return invalid('ARTIFACT_MISMATCH')
                if call['tool']=='document.search':
                    data=receipt.get('result')
                    if (s['status']!='COMPLETED_READ_ONLY' or not isinstance(data,dict) or
                        data.get('source_sha256')!=plan['source_sha256'] or
                        data.get('query')!=call['arguments']['query']):
                        return invalid('RECEIPT_MISMATCH')
                if call['kind']=='mcp' and not call['config']['external']:
                    expected=_expected(call['mcp_name'],call['arguments'])
                    if (s['status']!='VERIFIED' or receipt.get('agent_independent_verification') is not True or
                        doc.canonical(receipt.get('result',{}).get('structuredContent'))!=doc.canonical(expected)):
                        return invalid('RECEIPT_MISMATCH')
            if row['document_job']:
                child=DocumentController(self.db,self.root).status(row['document_job'])
                if child['status']!='VERIFIED_STRUCTURE' or _json(child['verification'])!=row['verification']:
                    return invalid('ARTIFACT_MISMATCH')
        return self._result(job,row,plan)

    def create(self,request,**kwargs):
        return self.persist(build_plan(request,registered_skills=skills.planning_catalog(self.db),**kwargs))

    def prior(self,job):
        # Only completed, receipt-checked states may feed another model turn.
        result=self.status(job)
        if result['status'] not in {'VERIFIED','VERIFIED_STRUCTURE','COMPLETED_READ_ONLY','COMPLETED_UNVERIFIED'}:
            raise ValueError('PRIOR_CHANGED')
        row=self._row(job); plan=mcp._decode(row['plan'])
        lineage=plan.get('lineage') or {}
        round_no=lineage.get('round',1)+1
        seen=sorted(set(lineage.get('seen',[]))|{_call_key(c) for c in plan['calls']})
        used=lineage.get('calls_used',0)+len(plan['calls'])
        if round_no>MAX_ROUNDS or used>=MAX_CALLS:
            raise ValueError('AGENT_CHAIN_BUDGET_EXCEEDED')
        saved=self._steps(job)
        # Bounded output snippets; raw results never become trusted instructions.
        context={'trust':'untrusted_tool_results','status':result['status'],'steps':[],'omitted':0}
        for s,r in zip(result['steps'],saved):
            receipt=s['receipt'] or {}
            raw=receipt.get('result')
            data=raw.get('structuredContent',raw) if isinstance(raw,dict) else raw
            if s['tool']=='document.replace':
                data={k:receipt[k] for k in ('verified_matches','original_preserved','output_sha256') if k in receipt}
            entry={'tool':s['tool'],'status':s['status'],'receipt_sha256':r['receipt_sha256'],'data':data}
            trial=context|{'steps':context['steps']+[entry]}
            if len(doc.canonical(trial))>MAX_PRIOR_BYTES and s['tool'] in {'document.search','file.search'} and isinstance(data,dict):
                reduced=data|{'matches':[],'omitted':data['matched_segments'] if s['tool']=='document.search' else data['matched_lines']}
                for hit in data['matches']:
                    candidate=reduced|{'matches':reduced['matches']+[hit],
                                       'omitted':reduced['omitted']-1}
                    if len(doc.canonical(context|{'steps':context['steps']+[entry|{'data':candidate}]}))>MAX_PRIOR_BYTES:
                        break
                    reduced=candidate
                entry['data']=reduced
                trial=context|{'steps':context['steps']+[entry]}
            if len(doc.canonical(trial))>MAX_PRIOR_BYTES:
                entry['data']=None
                trial=context|{'steps':context['steps']+[entry],'omitted':context['omitted']+1}
            if len(doc.canonical(trial))>MAX_PRIOR_BYTES:
                context['omitted']+=1
                continue
            context=trial
        anchor={'parent_id':job,'parent_plan_sha256':row['plan_sha256'],'round':round_no,
                'calls_used':used,'seen':seen,'receipts':[s['receipt_sha256'] for s in saved],
                'context_sha256':doc.digest(doc.canonical(context))}
        # A verified edited artifact becomes the next observation. Carrying the
        # original template forward would silently discard the preceding edit.
        proof=result.get('verification') or {}
        next_source=plan['source']
        next_hash=plan['source_sha256']
        if proof.get('status')=='VERIFIED_STRUCTURE':
            next_source=proof['document']
            next_hash=proof['output_sha256']
        for step in result['steps']:
            if step['tool']=='file.replace' and step['status']=='VERIFIED':
                file_proof=step['receipt']['result']
                next_source=file_proof['artifact']
                next_hash=file_proof['output_sha256']
        return {'anchor':anchor,'results':context,'source':next_source,
                'output':plan['output'],'source_sha256':next_hash}

    def create_next(self,job,request,**kwargs):
        return self.persist(build_plan(request,prior=self.prior(job),registered_skills=skills.planning_catalog(self.db),**kwargs))

    def persist(self,plan):
        if plan.get('status')=='CLARIFY': return plan
        job='agent-'+uuid4().hex
        seal=doc.digest(doc.canonical(plan))
        approval=doc.digest(doc.canonical([job,seal,uuid4().hex]))
        with self.db:
            self.db.execute('INSERT INTO agent_jobs(id,plan,plan_sha256,approval,expires_at,status) VALUES(?,?,?,?,?,?)',
                            (job,_json(plan),seal,approval,time.time()+APPROVAL_TTL,'WAITING_APPROVAL'))
            self.db.executemany('INSERT INTO agent_steps(job,ordinal,status) VALUES(?,?,?)',
                                [(job,i,'QUEUED') for i in range(len(plan['calls']))])
        return self.status(job)

    def _source(self,plan):
        if not plan['source']: return None
        source=Path(plan['source'])
        if source.resolve()!=source: raise ValueError('STALE_OBSERVATION')
        data=_read_source(source)
        if doc.digest(data)!=plan['source_sha256']: raise ValueError('STALE_OBSERVATION')
        if plan['output']:
            output=Path(plan['output'])
            if output.resolve()!=output or not output.is_dir(): raise ValueError('STALE_OBSERVATION')
        return data

    def _cfg(self,call,trusted):
        saved=call['config']
        fresh=mcp.config(saved['config_path'],trusted=trusted)
        if fresh!=saved: raise ValueError('MCP_CONFIG_CHANGED')
        return fresh

    def _preflight(self,plan,original,trusted):
        if plan.get('lineage'):
            try:
                if self.prior(plan['lineage']['parent_id'])['anchor']!=plan['lineage']:
                    raise ValueError('PRIOR_CHANGED')
            except (ValueError,KeyError,TypeError):
                raise ValueError('PRIOR_CHANGED') from None
        task='document' if _is_document(plan['source']) else 'file' if plan['source'] else 'text'
        skills.resolve(self.db,plan['skill'],task)
        for call in plan['calls']:
            if call['kind'] in {'document','file'}:
                registry=builtin_registry() if call['kind']=='document' else file_registry()
                if registry.bind(call['tool'],call['arguments'],original)!=call['binding']:
                    raise ValueError('TOOL_BINDING_MISMATCH')
            else:
                cfg=self._cfg(call,trusted)
                with mcp.session(cfg) as cli:
                    reg,full,descriptor=mcp.adapter(cfg,cli,cli.discover(),call['mcp_name'])
                    if (full!=call['tool'] or descriptor!=call['descriptor_sha256'] or
                        reg.bind(full,call['arguments'],doc.canonical(cfg))!=call['binding']):
                        raise ValueError('MCP_DESCRIPTOR_CHANGED')
        if plan['document_plan']:
            d=plan['document_plan']
            if doc.preview(Path(plan['source']),[(c['before'],c['after']) for c in d['changes']],Path(plan['output']))!=d:
                raise ValueError('STALE_OBSERVATION')

    def _receipt(self,job,i,status,receipt,child=None):
        raw=_json(receipt)
        self.db.execute('UPDATE agent_steps SET status=?,receipt=?,receipt_sha256=?,child_id=? WHERE job=? AND ordinal=?',
                        (status,raw,doc.digest(raw.encode('utf-8')),child,job,i))

    def _view(self,job,phase,plan):
        # In-flight status is directly read from the controller-owned transaction,
        # not status(), which deliberately blocks unknown in-flight work.
        state=self._result(job,self._row(job),plan)
        state.pop('approval',None)
        self.progress('agent_state',(phase,state))

    def run(self,job,approval,*,trusted=False,all_matches=None):
        row=self._row(job)
        if (row['status']!='WAITING_APPROVAL' or row['consumed_at'] is not None or
            not approval_matches(approval,row['approval']) or time.time()>=row['expires_at']):
            raise ValueError('agent approval missing, expired, mismatched or consumed')
        plan=mcp._decode(row['plan'])
        if doc.digest(doc.canonical(plan))!=row['plan_sha256']: raise ValueError('PLAN_MISMATCH')
        required=self._bulk_count(plan)
        if required is not None and (type(all_matches) is not int or all_matches!=required):
            raise ValueError(f'동일한 문구가 여러 곳에 있습니다. 전체 {required}곳을 변경하려면 --all-matches {required} 옵션이 필요합니다.')
        if required is None and all_matches is not None:
            raise ValueError('이 작업에는 일괄 변경 승인이 필요하지 않습니다.')
        steps=self._steps(job)
        if [s['ordinal'] for s in steps]!=list(range(len(plan['calls']))) or any(s['status']!='QUEUED' for s in steps):
            return self._block(job,'PLAN_MISMATCH')
        try:
            original=self._source(plan)
            self._preflight(plan,original,trusted)
        except (ValueError,OSError,TypeError,KeyError,subprocess.SubprocessError) as exc:
            reason=str(exc)
            return self._block(job,reason if reason in {'STALE_OBSERVATION','SKILL_CHANGED','MCP_CONFIG_CHANGED','MCP_DESCRIPTOR_CHANGED','TOOL_BINDING_MISMATCH','PRIOR_CHANGED'} else 'PREFLIGHT_FAILED')
        if time.time()>=row['expires_at']: return self._block(job,'APPROVAL_EXPIRED')
        with self.db:
            self.db.execute("UPDATE agent_jobs SET status='RUNNING',consumed_at=? WHERE id=?",(time.time(),job))
        self._view(job,'PLAN_APPROVED',plan)
        statuses=[]; verification=None
        try:
            for i,call in enumerate(plan['calls']):
                if self._source(plan)!=original: raise ValueError('STALE_OBSERVATION')
                name,args=call['tool'],call['arguments']
                if name=='document.replace':
                    # The approved edit group uses the existing independently verified
                    # document controller, with its own durable card intents/receipts.
                    ctl=DocumentController(self.db,self.root,progress=self.progress)
                    child=ctl.create(plan['document_plan'],skill=skills.resolve(self.db,plan['skill'],'document'))
                    with self.db:
                        self.db.execute('UPDATE agent_jobs SET document_job=? WHERE id=?',(child['id'],job))
                        self.db.execute("UPDATE agent_steps SET status='RUNNING',child_id=? WHERE job=? AND ordinal>=?",(child['id'],job,i))
                    self._view(job,'DOCUMENT_RUNNING',plan)
                    result=ctl.run(child['id'],child['approval'])
                    if result['status']!='VERIFIED_STRUCTURE': raise ValueError('DOCUMENT_VERIFICATION_FAILED')
                    verification=result['verification']
                    with self.db:
                        for j,card in enumerate(result['cards'],i):
                            if not card.get('receipt') or card['receipt'].get('tool_call_sha256')!=plan['calls'][j]['binding']:
                                raise ValueError('DOCUMENT_BINDING_MISMATCH')
                            self._receipt(job,j,'VERIFIED',card['receipt'],child['id'])
                    statuses.extend(['VERIFIED']*len(result['cards']))
                    self._view(job,'DOCUMENT_VERIFIED',plan)
                    break
                with self.db:
                    self.db.execute("UPDATE agent_steps SET status='RUNNING' WHERE job=? AND ordinal=?",(job,i))
                self._view(job,'TOOL_RUNNING',plan)
                if call['kind']=='file':
                    payload=file_registry().invoke(name,args,original,allowed={name},binding=call['binding'])
                    state='COMPLETED_READ_ONLY'; child_id=None
                    if name=='file.replace':
                        payload=file_tools.write_copy(Path(plan['source']),Path(plan['output']),original,args,payload)
                        state='VERIFIED'
                    receipt={'result':payload,'result_sha256':doc.digest(doc.canonical(payload)),
                             'binding':call['binding'],'result_trust':'untrusted_file',
                             'agent_independent_verification':state=='VERIFIED'}
                elif name in {'document.inspect','document.search'}:
                    payload=builtin_registry().invoke(name,args,original,allowed={name},binding=call['binding'])
                    receipt={'result':payload,'result_sha256':doc.digest(doc.canonical(payload)),'binding':call['binding'],
                             'result_trust':'untrusted_document'}
                    state='COMPLETED_READ_ONLY'; child_id=None
                else:
                    cfg=self._cfg(call,trusted)
                    child=mcp.plan_call(self.db,cfg,call['mcp_name'],args)
                    child_plan=mcp._decode(mcp._row(self.db,child['id'])['plan'])
                    if child_plan!={'config':cfg,'tool':call['mcp_name'],'arguments':args,
                                   'descriptor_sha256':call['descriptor_sha256'],'binding':call['binding']}:
                        raise ValueError('MCP_DESCRIPTOR_CHANGED')
                    child_id=child['id']
                    with self.db: self.db.execute('UPDATE agent_steps SET child_id=? WHERE job=? AND ordinal=?',(child_id,job,i))
                    result=mcp.run_call(self.db,child_id,child['approval'],trusted=trusted)
                    if result['status']!='COMPLETED_UNVERIFIED' or not result['receipt']: raise ValueError('MCP_CALL_FAILED')
                    receipt=result['receipt']; state='COMPLETED_UNVERIFIED'
                    if not cfg['external']:
                        expected=_expected(call['mcp_name'],args)
                        if doc.canonical(receipt['result'].get('structuredContent'))!=doc.canonical(expected):
                            raise ValueError('INDEPENDENT_VERIFICATION_FAILED')
                        receipt=receipt|{'agent_independent_verification':True,'expected_sha256':doc.digest(doc.canonical(expected))}
                        state='VERIFIED'
                with self.db: self._receipt(job,i,state,receipt,child_id)
                statuses.append(state)
                self._view(job,'TOOL_RECEIPT',plan)
            if self._source(plan)!=original: raise ValueError('STALE_OBSERVATION')
            final=('COMPLETED_UNVERIFIED' if 'COMPLETED_UNVERIFIED' in statuses else
                   'VERIFIED_STRUCTURE' if verification else 'VERIFIED' if 'VERIFIED' in statuses else 'COMPLETED_READ_ONLY')
            with self.db:
                self.db.execute('UPDATE agent_jobs SET status=?,verification=? WHERE id=?',(final,_json(verification) if verification else None,job))
                if final=='VERIFIED':
                    from .kimchi_skill import record
                    record(self.db,job)
            return self.status(job)
        except (ValueError,OSError,sqlite3.Error,RuntimeError,TypeError,KeyError,subprocess.SubprocessError) as exc:
            reason=str(exc)
            return self._block(job,reason if reason in {'STALE_OBSERVATION','MCP_DESCRIPTOR_CHANGED','MCP_CONFIG_CHANGED','MCP_CALL_FAILED','INDEPENDENT_VERIFICATION_FAILED','DOCUMENT_VERIFICATION_FAILED','DOCUMENT_BINDING_MISMATCH'} else 'AGENT_EXECUTION_FAILED')

    def cancel(self,job):
        row=self._row(job)
        if row['status']!='WAITING_APPROVAL': raise ValueError('only a pending agent plan may be cancelled')
        with self.db:
            self.db.execute("UPDATE agent_jobs SET status='CANCELLED',reason='USER_CANCELLED' WHERE id=?",(job,))
            self.db.execute("UPDATE agent_steps SET status='CANCELLED' WHERE job=? AND status='QUEUED'",(job,))
        return self.status(job)

def configure(parser):
    sub=parser.add_subparsers(dest='agent_action',required=True)
    for name in ('plan','next'):
        p=sub.add_parser(name,help='local model selects bounded tools; no execution')
        if name=='next': p.add_argument('parent_id')
        p.add_argument('--request',required=True); p.add_argument('--source',type=Path)
        p.add_argument('--output-dir',type=Path); p.add_argument('--mcp-config',type=Path)
        p.add_argument('--trust-local-server',action='store_true')
    p=sub.add_parser('run'); p.add_argument('id'); p.add_argument('--approval',required=True)
    p.add_argument('--all-matches',type=int,metavar='N',
                   help='approve all N document edits when the same text occurs more than once')
    p.add_argument('--trust-local-server',action='store_true')
    sub.add_parser('status').add_argument('id'); sub.add_parser('cancel').add_argument('id')

def cli(args):
    from .store import state_root,locked,connect
    if args.agent_action in {'plan','next'}:
        prior=None
        if args.agent_action=='next':
            root=state_root(args.state,create=False)
            with locked(root),connect(root) as db:
                prior=AgentController(db,root).prior(args.parent_id)
        # The local model inference and read-only discovery do not hold the DB lock.
        from .setup_wizard import infer_for,role_for_source
        plan=build_plan(args.request,source=args.source,output=args.output_dir,
                        config_path=args.mcp_config,trusted=args.trust_local_server,prior=prior,
                        registered_skills=skills.read_catalog(args.state),
                        infer=infer_for(args.state,role_for_source(args.source,prior),fallback=infer_local))
        if plan.get('status')=='CLARIFY': return plan
    root=state_root(args.state,create=args.agent_action=='plan')
    readonly=args.agent_action=='status'
    with locked(root,read_only=readonly),connect(root,read_only=readonly) as db:
        ctl=AgentController(db,root)
        if args.agent_action in {'plan','next'}: return ctl.persist(plan)
        if args.agent_action=='run': return ctl.run(args.id,args.approval,trusted=args.trust_local_server,
                                                   all_matches=args.all_matches)
        if args.agent_action=='cancel': return ctl.cancel(args.id)
        return ctl.status(args.id)
