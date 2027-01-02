"""Explicit local MCP stdio clients; no shell, remote transports or auto-install.

Supports the 2026-07-28 core request metadata and 2025-11-25 handshake. External
servers are trusted local executables, not OS-sandboxed. Their results are
untrusted data and are never accepted as independent verification.
"""
from contextlib import contextmanager
from .process_lifecycle import TerminationUnverified, terminate_group
import json
import os
from pathlib import Path
import re
import select
import subprocess
import sys
import time
from uuid import uuid4
from . import real_document as doc
from .approval_gate import APPROVAL_TTL, approval_matches
from .execution_policy import child_environment, execution_policy
from .tool_registry import ToolRegistry, ToolSpec
from .mcp_server import MODERN, LEGACY, META

MAX_WIRE=32768
MAX_RESULT=8192
TIMEOUT=10
SCHEMA='''CREATE TABLE IF NOT EXISTS mcp_calls (
 id TEXT PRIMARY KEY, plan TEXT NOT NULL, approval TEXT NOT NULL,
 expires_at REAL NOT NULL, consumed_at REAL, status TEXT NOT NULL, receipt TEXT, reason TEXT
);'''

def _json(v): return doc.canonical(v).decode('utf-8')

def _unique(pairs):
    out={}
    for key,value in pairs:
        if key in out: raise ValueError('duplicate JSON key')
        out[key]=value
    return out

def _reject_constant(value): raise ValueError("non-finite JSON number")

def _decode(raw): return json.loads(raw,object_pairs_hook=_unique,parse_constant=_reject_constant)

def config(path=None, *, trusted=False):
    if path is None:
        return {'name':'builtin','command':sys.executable,'args':['-I','-B',str(Path(__file__).with_name('mcp_server.py'))],
                'protocol':MODERN,'allow_tools':['text.sha256','text.stats'],'external':False,'config_path':None}
    if trusted is not True:
        raise ValueError('external MCP requires explicit --trust-local-server (not sandboxed)')
    path=Path(path).expanduser().resolve()
    with path.open('rb') as f: raw=f.read(MAX_WIRE+1)
    if len(raw)>MAX_WIRE: raise ValueError('MCP configuration too large')
    data=_decode(raw)
    if not isinstance(data,dict) or set(data)!={'name','command','args','protocol','allow_tools'}: raise ValueError('invalid MCP configuration')
    name,command,args,protocol,allowed=(data[k] for k in ('name','command','args','protocol','allow_tools'))
    if (not isinstance(name,str) or not re.fullmatch(r'[a-z][a-z0-9_-]{0,30}',name) or name=='builtin' or
        not isinstance(command,str) or not Path(command).is_absolute() or not Path(command).is_file() or not os.access(command,os.X_OK) or
        not isinstance(args,list) or len(args)>16 or any(not isinstance(a,str) or len(a)>1024 or '\x00' in a for a in args) or
        protocol not in {MODERN,LEGACY} or not isinstance(allowed,list) or not allowed or len(allowed)>32 or
        any(not isinstance(n,str) or not re.fullmatch(r'[a-z][a-z0-9_.-]{0,45}',n) for n in allowed) or len(set(allowed))!=len(allowed)):
        raise ValueError('invalid MCP server policy')
    executables = {Path(command).name.lower(), Path(command).resolve().name.lower()}
    if executables & {'sh','bash','zsh','dash','ksh','fish','csh','tcsh','pwsh','powershell','cmd','env','npx','uvx','npm','pip','pip3'}:
        raise ValueError('MCP shell or package launcher is prohibited')
    if any(n.startswith(('python','node','ruby','perl','php','lua','deno','bun')) for n in executables):
        if any(a.startswith(('-c','-e','--eval','--print')) or a == '-p' for a in args):
            raise ValueError('MCP inline interpreter code is prohibited')
    return data|{'external':True,'config_path':str(path),'config_sha256':doc.digest(raw)}

class Client:
    def __init__(self,process,protocol):
        self.process=process; self.protocol=protocol; self.seq=0; self.buffer=b''
    def _send(self,value):
        raw=doc.canonical(value)+b'\n'
        if len(raw)>MAX_WIRE: raise ValueError('MCP request too large')
        fd=self.process.stdin.fileno(); end=time.monotonic()+TIMEOUT
        while raw:
            if not select.select([], [fd], [], max(0,end-time.monotonic()))[1]: raise ValueError('MCP write timeout')
            try: n=os.write(fd,raw)
            except BlockingIOError: continue
            if n<=0: raise ValueError('MCP pipe closed')
            raw=raw[n:]
    def _receive(self):
        fd=self.process.stdout.fileno(); end=time.monotonic()+TIMEOUT
        while b'\n' not in self.buffer:
            if len(self.buffer)>MAX_WIRE or not select.select([fd],[],[],max(0,end-time.monotonic()))[0]: raise ValueError('MCP response limit or timeout')
            part=os.read(fd,4096)
            if not part: raise ValueError('MCP server closed')
            self.buffer+=part
        line,self.buffer=self.buffer.split(b'\n',1)
        if len(line)>MAX_WIRE: raise ValueError('MCP response too large')
        return _decode(line)
    def request(self,method,params=None):
        self.seq+=1; params=dict(params or {})
        if self.protocol==MODERN:
            params['_meta']={META+'protocolVersion':MODERN,META+'clientCapabilities':{},META+'clientInfo':{'name':'BluSil','version':'0.1.0'}}
        self._send({'jsonrpc':'2.0','id':self.seq,'method':method,'params':params})
        result=self._receive()
        # No server-initiated commands, elicitation, sampling or notifications.
        if not isinstance(result,dict) or result.get('jsonrpc')!='2.0' or type(result.get('id')) is not int or result['id']!=self.seq or 'error' in result or not isinstance(result.get('result'),dict):
            raise ValueError('invalid or unsupported MCP response')
        body=result['result']
        if body.get('resultType','complete')!='complete': raise ValueError('MCP requested unsupported follow-up input or task')
        return body
    def discover(self):
        if self.protocol==LEGACY:
            r=self.request('initialize',{'protocolVersion':LEGACY,'capabilities':{},'clientInfo':{'name':'BluSil','version':'0.1.0'}})
            if r.get('protocolVersion')!=LEGACY: raise ValueError('MCP protocol mismatch')
            self._send({'jsonrpc':'2.0','method':'notifications/initialized'})
        else:
            r=self.request('server/discover')
            if MODERN not in r.get('supportedVersions',[]): raise ValueError('MCP protocol mismatch')
        if 'tools' not in r.get('capabilities',{}): raise ValueError('MCP tools unavailable')
        r=self.request('tools/list')
        if r.get('nextCursor') or not isinstance(r.get('tools'),list) or len(r['tools'])>64:
            raise ValueError('MCP paginated or oversized catalog unsupported')
        return r['tools']

@contextmanager
def session(cfg):
    # Empty working directory and restricted env are not OS isolation.
    with child_environment() as (cwd, env):
        p=subprocess.Popen([cfg['command'],*cfg['args']],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,env=env,start_new_session=True,bufsize=0,cwd=cwd)
        try:
            os.set_blocking(p.stdin.fileno(),False)
            yield Client(p,cfg['protocol'])
        finally:
            try:
                for stream in (p.stdin,p.stdout): stream.close()
            finally:
                try: terminate_group(p)
                except TerminationUnverified as exc: raise ValueError('MCP_TERMINATION_UNVERIFIED') from exc


def adapter(cfg,client,tools,name):
    if name not in cfg['allow_tools']: raise ValueError('MCP_TOOL_SCOPE_DENIED')
    matches=[t for t in tools if isinstance(t,dict) and t.get('name')==name]
    if len(matches)!=1: raise ValueError('MCP tool missing or duplicate')
    tool=matches[0]; schema=tool.get('inputSchema',{})
    if not isinstance(schema,dict): raise ValueError("invalid MCP input schema")
    props=schema.get('properties',{})
    required=schema.get("required",[])
    if not isinstance(required,list) or any(not isinstance(k,str) for k in required): raise ValueError("invalid MCP required fields")
    if (schema.get('type')!='object' or not isinstance(props,dict) or set(required)!=set(props) or
        schema.get('additionalProperties') is not False or set(schema)-{'type','properties','required','additionalProperties','$schema'}):
        raise ValueError('unsupported MCP input schema; only closed string/integer objects')
    registry=ToolRegistry(); full='mcp.'+cfg['name']+'.'+name
    def handler(observation,args):
        result=client.request('tools/call',{'name':name,'arguments':args})
        if result.get('isError') is True or not isinstance(result.get('content'),list) or len(doc.canonical(result))>MAX_RESULT:
            raise ValueError('MCP tool reported error or exceeded output limit')
        return result
    registry.register(ToolSpec(full,str(tool.get('description',''))[:300],props,False,handler))
    return registry,full,doc.digest(doc.canonical(tool))


def _row(db,job):
    row=db.execute('SELECT * FROM mcp_calls WHERE id=?',(job,)).fetchone()
    if row is None: raise ValueError('unknown MCP job')
    return row

def status(db,job):
    row=_row(db,job)
    if row['status']=='RUNNING':
        # Unknown in-flight work is not replayable; inspection is not recovery.
        row=dict(row) | {'status':'BLOCKED','reason':'UNRECEIPTED_EXECUTION'}
    plan=_decode(row['plan'])
    return {'id':job,'status':row['status'],'reason':row['reason'],'tool':plan['tool'],'arguments':plan['arguments'],
            'server':plan['config']['name'],'approval':row['approval'] if row['status']=='WAITING_APPROVAL' else None,
            'consumed':row['consumed_at'] is not None,'receipt':_decode(row['receipt']) if row['receipt'] else None,
            'os_sandbox_verified':False,'execution_authority':False}

def plan_call(db,cfg,name,args):
    if name not in cfg['allow_tools']: raise ValueError('MCP_TOOL_SCOPE_DENIED')
    with session(cfg) as client:
        registry,full,descriptor=adapter(cfg,client,client.discover(),name)
        binding=registry.bind(full,args,doc.canonical(cfg))
    job='mcp-'+uuid4().hex
    plan={'config':cfg,'tool':name,'arguments':args,'descriptor_sha256':descriptor,'binding':binding}
    approval=doc.digest(doc.canonical([job,plan,uuid4().hex]))
    with db: db.execute('INSERT INTO mcp_calls(id,plan,approval,expires_at,status) VALUES(?,?,?,?,?)',(job,_json(plan),approval,time.time()+APPROVAL_TTL,'WAITING_APPROVAL'))
    return status(db,job)

def run_call(db,job,approval,*,trusted=False):
    row=_row(db,job)
    if row['status']=='RUNNING':
        with db:
            db.execute("UPDATE mcp_calls SET status='BLOCKED',reason='UNRECEIPTED_EXECUTION' WHERE id=?",(job,))
        return status(db,job)
    if row['status']!='WAITING_APPROVAL' or row['consumed_at'] is not None or not approval_matches(approval,row['approval']) or time.time()>=row['expires_at']:
        raise ValueError('MCP approval missing, expired, mismatched or consumed')
    plan=_decode(row['plan']); cfg=config(plan['config']['config_path'],trusted=trusted)
    if cfg!=plan['config']: raise ValueError('MCP configuration changed; create a new plan')
    # Record the intent and consume approval before starting execution.
    with db: db.execute("UPDATE mcp_calls SET status='RUNNING',consumed_at=? WHERE id=?",(time.time(),job))
    try:
        with session(cfg) as client:
            registry,full,descriptor=adapter(cfg,client,client.discover(),plan['tool'])
            if descriptor!=plan['descriptor_sha256']: raise ValueError('MCP tool schema changed')
            result=registry.invoke(full,plan['arguments'],doc.canonical(cfg),allowed={full},binding=plan['binding'])
        receipt={'tool':full,'tool_call_sha256':plan['binding'],'result_sha256':doc.digest(doc.canonical(result)),
                 'result':result,'result_trust':'untrusted_mcp_output','independent_verification':False,
                 'execution_policy':execution_policy('trusted_external_mcp' if cfg['external'] else 'fixed_fixture')}
        with db: db.execute("UPDATE mcp_calls SET status='COMPLETED_UNVERIFIED',receipt=? WHERE id=?",(_json(receipt),job))
    except (ValueError,OSError,subprocess.SubprocessError,TypeError,KeyError) as exc:
        reason='MCP_TERMINATION_UNVERIFIED' if str(exc)=='MCP_TERMINATION_UNVERIFIED' else 'MCP_CALL_FAILED'
        with db: db.execute("UPDATE mcp_calls SET status='BLOCKED',reason=? WHERE id=?",(reason,job))
    return status(db,job)

def configure(parser):
    sub=parser.add_subparsers(dest='mcp_action',required=True)
    for action in ('list','plan'):
        p=sub.add_parser(action); p.add_argument('--config',type=Path); p.add_argument('--trust-local-server',action='store_true')
        if action=='plan': p.add_argument('tool'); p.add_argument('--args',required=True)
    p=sub.add_parser('run'); p.add_argument('id'); p.add_argument('--approval',required=True); p.add_argument('--trust-local-server',action='store_true')
    sub.add_parser('status').add_argument('id')

def cli(args):
    from .store import state_root,locked,connect
    if args.mcp_action in {'list','plan'}:
        cfg=config(args.config,trusted=args.trust_local_server)
        if args.mcp_action=='list':
            with session(cfg) as client: tools=client.discover()
            return {'server':cfg['name'],'protocol':cfg['protocol'],'tools':[t for t in tools if isinstance(t,dict) and t.get('name') in cfg['allow_tools']], 'metadata_trust':'untrusted_mcp_metadata','os_sandbox_verified':False}
    root=state_root(args.state,create=args.mcp_action=='plan')
    readonly=args.mcp_action=='status'
    with locked(root,read_only=readonly),connect(root,read_only=readonly) as db:
        if args.mcp_action=='plan': return plan_call(db,cfg,args.tool,_decode(args.args))
        if args.mcp_action=='status': return status(db,args.id)
        return run_call(db,args.id,args.approval,trusted=args.trust_local_server)
