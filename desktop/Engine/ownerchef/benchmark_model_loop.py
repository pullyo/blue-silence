"""Bounded text-only benchmark task loop. Independent verification is external."""
from dataclasses import dataclass
import asyncio
import base64
import hmac
import inspect
from pathlib import PurePosixPath
import re
import time
import unicodedata

from . import codex_sol
from .mcp_bridge import _decode
from .project_sol import _receipt_ok
from .real_document import canonical, digest

ROLE = 'terminal_step'
SCHEMA = 'blusil-terminal-step/v1'
RESULT_SCHEMA = 'blusil-terminal-loop-result/v1'
MAX_INSTRUCTION = 9000
_SHA = re.compile('[0-9a-f]{64}')
_HOLD_REASONS = {'INSUFFICIENT_CONTEXT','UNSAFE_OR_UNAPPROVED','CANNOT_PROCEED','BUDGET_EXHAUSTED'}
_COMMAND_FIELDS = {'action','argv','cwd','timeout_ms','max_output_bytes'}
_RECEIPT_FIELDS = {
    'status','intent_sha256','task_sha256','return_code','stdout','stderr',
    'termination_verified','output_sha256','output_bytes','task_verified','receipt_sha256',
}
_MODEL_RECEIPT_FIELDS = (
    'thread_id','model','started_ns','ended_ns','input_sha256','request_sha256','output_sha256','stdout_sha256','usage',
)


@dataclass(frozen=True)
class Limits:
    max_model_calls: int = 12
    max_commands: int = 8
    deadline_seconds: float = 180
    max_command_timeout_ms: int = 120000
    max_output_bytes: int = 4096
    max_observations: int = 8

    def __post_init__(self):
        bounds = {'max_model_calls': (1,32), 'max_commands': (1,24),
                  'max_command_timeout_ms': (1,120000), 'max_output_bytes': (128,8192),
                  'max_observations': (1,8)}
        if (any(type(getattr(self,k)) is not int or not low <= getattr(self,k) <= high
                for k,(low,high) in bounds.items())
                or type(self.deadline_seconds) not in (int,float)
                or not 0 < self.deadline_seconds <= 1800):
            raise ValueError('TERMINAL_LOOP_LIMITS')


class _Deadline(Exception):
    pass


def _hash(value):
    return type(value) is str and _SHA.fullmatch(value) is not None


def _matches(left,right):
    return _hash(left) and _hash(right) and hmac.compare_digest(left,right)


def _text(value, limit, *, multiline=False):
    if type(value) is not str or not value:
        return False
    try:
        return (len(value.encode('utf-8')) <= limit
                and all(not unicodedata.category(ch).startswith('C')
                        or multiline and ch in '\n\r\t' for ch in value))
    except UnicodeError:
        return False


def _command(value, limits):
    if (type(value) is not dict or set(value) != _COMMAND_FIELDS
            or value['action'] != 'COMMAND' or type(value['argv']) is not list
            or not 1 <= len(value['argv']) <= 32 or any(not _text(s,8192) for s in value['argv'])
            or sum(len(s.encode()) for s in value['argv']) > 9000
            or not _text(value['cwd'],256) or type(value['timeout_ms']) is not int
            or not 1 <= value['timeout_ms'] <= limits.max_command_timeout_ms
            or type(value['max_output_bytes']) is not int
            or not 128 <= value['max_output_bytes'] <= limits.max_output_bytes):
        raise ValueError('TERMINAL_COMMAND_SCHEMA')
    def scoped_path(raw, *, absolute=False, dot=False):
        path=PurePosixPath(raw)
        return (path.is_absolute()==absolute and path.as_posix()==raw and '..' not in path.parts
                and '\\' not in raw and (dot or raw != '.') and raw != '/')

    argv=value['argv']
    if not scoped_path(value['cwd'],dot=True):
        raise ValueError('TERMINAL_COMMAND_SCHEMA')
    if argv[0] in ('list','read','mkdir'):
        if len(argv)!=2 or not scoped_path(argv[1],dot=argv[0]=='list'):
            raise ValueError('TERMINAL_COMMAND_SCHEMA')
    elif argv[0]=='write':
        if len(argv)!=3 or not scoped_path(argv[1]):
            raise ValueError('TERMINAL_COMMAND_SCHEMA')
        raw=base64.b64decode(argv[2],validate=True)
        if base64.b64encode(raw).decode('ascii')!=argv[2]:
            raise ValueError('TERMINAL_COMMAND_SCHEMA')
    elif argv[0]=='run':
        # The trusted broker, not the model or this loop, approves the exact
        # executable. This check only binds the virtual command grammar.
        if len(argv)<2 or not scoped_path(argv[1],absolute=True):
            raise ValueError('TERMINAL_COMMAND_SCHEMA')
    else:
        raise ValueError('TERMINAL_COMMAND_SCHEMA')
    return value


def _proposal(text, limits):
    if not _text(text,codex_sol.MAX_MESSAGE,multiline=True):
        raise ValueError('TERMINAL_PROPOSAL_LIMIT')
    value = _decode(text)
    if type(value) is not dict:
        raise ValueError('TERMINAL_PROPOSAL_SCHEMA')
    action = value.get('action')
    if action == 'COMMAND':
        return _command(value,limits)
    if action == 'DONE' and set(value) == {'action'}:
        return value
    if (action == 'HOLD' and set(value) == {'action','reason'}
            and type(value['reason']) is str and value['reason'] in _HOLD_REASONS):
        return value
    raise ValueError('TERMINAL_PROPOSAL_SCHEMA')


def _async_callable(callback):
    return inspect.iscoroutinefunction(callback) or inspect.iscoroutinefunction(getattr(callback,'__call__',None))


def _discard(task):
    if task.cancelled():
        return
    task.exception()


async def _call(callback, deadline, *args, **kwargs):
    """A trusted async callback must honor cancellation; no next dispatch after uncertainty."""
    remaining = deadline-time.monotonic()
    if remaining <= 0:
        raise _Deadline
    if not _async_callable(callback):
        raise TypeError('TERMINAL_ASYNC_CALLBACK_REQUIRED')
    task = asyncio.create_task(callback(*args,**kwargs))
    try:
        done,_ = await asyncio.wait({task},timeout=remaining)
        if task not in done:
            task.cancel()
            task.add_done_callback(_discard)
            # A brief wait gives cooperative callbacks their cleanup turn.
            # We do not claim that an uncooperative callback was terminated.
            await asyncio.wait({task},timeout=.05)
            raise _Deadline
        if time.monotonic() >= deadline:
            _discard(task)
            raise _Deadline
        if task.cancelled():
            raise _Deadline
        return task.result()
    except asyncio.CancelledError:
        task.cancel()
        task.add_done_callback(_discard)
        raise


def _trim(text, limit=2048):
    raw = text.encode('utf-8')
    if len(raw) <= limit:
        return text,False
    return raw[:limit].decode('utf-8','ignore'),True


def _observation(receipt,intent):
    stdout,a = _trim(receipt['stdout'])
    stderr,b = _trim(receipt['stderr'])
    return {'sequence':intent.sequence,'argv':list(intent.argv),'cwd':intent.cwd,
            'exit_code':receipt['return_code'],'stdout':stdout,'stderr':stderr,'truncated':a or b}


def _packet(instruction, observations, limits, model_calls, command_calls):
    chosen=observations[-limits.max_observations:]
    while True:
        packet={'schema':SCHEMA,'instruction':instruction,'observations':chosen,
                'omitted_observations':len(observations)-len(chosen),
                'remaining_commands':limits.max_commands-command_calls,
                'remaining_model_calls':limits.max_model_calls-model_calls}
        raw=canonical(packet)
        if len(raw) <= codex_sol.MAX_PACKET:
            return raw
        if not chosen:
            raise ValueError('TERMINAL_PACKET_LIMIT')
        chosen=chosen[1:]


def _intent_ok(intent, proposed, task_sha256, sequence):
    try:
        body={'task_sha256':task_sha256,'sequence':sequence,'argv':proposed['argv'],
              'cwd':proposed['cwd'],'timeout_ms':proposed['timeout_ms'],
              'max_output_bytes':proposed['max_output_bytes']}
        return (type(intent.sequence) is int and intent.sequence==sequence
                and type(intent.argv) is tuple and list(intent.argv)==proposed['argv']
                and intent.cwd==proposed['cwd'] and type(intent.timeout_ms) is int
                and intent.timeout_ms==proposed['timeout_ms'] and type(intent.max_output_bytes) is int
                and intent.max_output_bytes==proposed['max_output_bytes']
                and _matches(intent.task_sha256,task_sha256)
                and _matches(intent.intent_sha256,digest(canonical(['terminal-command/v1',body]))))
    except (AttributeError,TypeError,ValueError):
        return False


def _command_receipt_ok(receipt,intent):
    try:
        if (type(receipt) is not dict or set(receipt) != _RECEIPT_FIELDS
                or receipt['status'] not in ('COMPLETED','UNKNOWN','DENIED')
                or not _matches(receipt['intent_sha256'],intent.intent_sha256)
                or not _matches(receipt['task_sha256'],intent.task_sha256)
                or receipt['task_verified'] is not False
                or type(receipt['termination_verified']) is not bool
                or not _hash(receipt['receipt_sha256'])):
            return False
        if receipt['status'] != 'COMPLETED':
            if (receipt['return_code'] is not None or receipt['stdout'] is not None
                    or receipt['stderr'] is not None or receipt['output_sha256'] is not None
                    or receipt['output_bytes'] is not None):
                return False
        else:
            if (receipt['termination_verified'] is not True or type(receipt['return_code']) is not int
                    or not 0 <= receipt['return_code'] <= 255
                    or type(receipt['stdout']) is not str or type(receipt['stderr']) is not str
                    or len(receipt['stdout'])+len(receipt['stderr'])>intent.max_output_bytes
                    or type(receipt['output_bytes']) is not int
                    or not 0 <= receipt['output_bytes'] <= intent.max_output_bytes):
                return False
            raw=canonical({'stdout':receipt['stdout'],'stderr':receipt['stderr']})
            if (len(raw)!=receipt['output_bytes'] or not _matches(receipt['output_sha256'],digest(raw))):
                return False
        return _matches(receipt['receipt_sha256'],digest(canonical(
            {k:v for k,v in receipt.items() if k!='receipt_sha256'})))
    except (TypeError,ValueError,AttributeError,RecursionError):
        return False


async def run(instruction, *, task_sha256, provider, broker, approve, limits=Limits()):
    """Run one bounded public-task loop using injected provider/broker/approval callbacks.

    Only public instruction and bounded observed command output reach the model.
    The model cannot approve execution, receive grants, run any host command, or
    provide a task success verdict. A completed nonzero command is observation;
    unknown completion, cancellation or malformed evidence never triggers replay.
    """
    if (not isinstance(limits,Limits) or not _hash(task_sha256)
            or not _text(instruction,MAX_INSTRUCTION,multiline=True)
            or not instruction.strip()
            or not all(_async_callable(c) for c in (provider,approve,broker.propose,broker.execute))):
        raise ValueError('TERMINAL_LOOP_INPUT')
    # The trusted broker's independently constructed public-task envelope,
    # not a model-supplied ID, binds this exact instruction to command scope.
    try:
        if (not _matches(broker.envelope.task_sha256,task_sha256)
                or not _matches(broker.envelope.instruction_sha256,digest(instruction.encode('utf-8')))):
            raise ValueError('TERMINAL_TASK_BINDING')
    except AttributeError as exc:
        raise ValueError('TERMINAL_TASK_BINDING') from exc
    deadline=time.monotonic()+limits.deadline_seconds
    model_calls=command_calls=0
    model_receipts=[]
    command_receipts=[]
    observations=[]
    threads=set()

    def finish(status,reason):
        body={'schema':RESULT_SCHEMA,'status':status,'reason':reason,
              'task_sha256':task_sha256,'instruction_sha256':digest(instruction.encode('utf-8')),
              'model_calls':model_calls,'command_calls':command_calls,
              'model_receipts':model_receipts,'command_receipts':command_receipts,
              'task_verified':False,'task_success':None,'verification_required':True}
        return body|{'result_sha256':digest(canonical(body))}

    while model_calls < limits.max_model_calls:
        if time.monotonic() >= deadline:
            return finish('BUDGET_EXHAUSTED','LOOP_DEADLINE')
        try:
            packet=_packet(instruction,observations,limits,model_calls,command_calls)
        except (ValueError,TypeError,RecursionError):
            return finish('ERROR','TERMINAL_PACKET_LIMIT')
        model_calls+=1
        try:
            text,receipt=await _call(provider,deadline,ROLE,packet)
        except _Deadline:
            return finish('UNKNOWN','MODEL_DEADLINE_UNCONFIRMED')
        except Exception:
            return finish('ERROR','MODEL_CALLBACK_FAILED')
        try:
            if (not _receipt_ok(receipt,digest(packet),complete=True)
                    or not _text(text,codex_sol.MAX_MESSAGE,multiline=True)
                    or not _matches(receipt.get('request_sha256'),digest(codex_sol._terminal_step_prompt(packet)))
                    or not _matches(receipt['output_sha256'],digest(text.encode('utf-8')))
                    or receipt['thread_id'] in threads
                    or model_receipts and receipt['started_ns'] < model_receipts[-1]['ended_ns']):
                return finish('ERROR','MODEL_RECEIPT_MISMATCH')
            threads.add(receipt['thread_id'])
            model_receipts.append({k:dict(receipt[k]) if k=='usage' else receipt[k] for k in _MODEL_RECEIPT_FIELDS})
            proposed=_proposal(text,limits)
        except (ValueError,TypeError,AttributeError,KeyError,RecursionError):
            return finish('ERROR','MODEL_PROPOSAL_INVALID')

        if proposed['action']=='DONE':
            return finish('AWAITING_INDEPENDENT_VERIFICATION','MODEL_DONE_ONLY')
        if proposed['action']=='HOLD':
            return finish('HELD',proposed['reason'])
        if command_calls >= limits.max_commands:
            return finish('BUDGET_EXHAUSTED','COMMAND_LIMIT')
        if time.monotonic()+proposed['timeout_ms']/1000 >= deadline:
            return finish('BUDGET_EXHAUSTED','COMMAND_DEADLINE_BUDGET')
        try:
            intent=await _call(broker.propose,deadline,argv=proposed['argv'],cwd=proposed['cwd'],
                               timeout_ms=proposed['timeout_ms'],output_limit=proposed['max_output_bytes'])
        except _Deadline:
            return finish('UNKNOWN','BROKER_PROPOSAL_DEADLINE')
        except Exception:
            return finish('HELD','BROKER_PROPOSAL_DENIED')
        if not _intent_ok(intent,proposed,task_sha256,command_calls+1):
            return finish('ERROR','BROKER_INTENT_MISMATCH')
        try:
            grant=await _call(approve,deadline,intent)
        except _Deadline:
            return finish('HELD','OPERATOR_APPROVAL_DEADLINE')
        except Exception:
            return finish('HELD','OPERATOR_APPROVAL_FAILED')
        if grant is None:
            return finish('HELD','OPERATOR_DECLINED')
        # A trusted operator grant is not authority to alter the exact intent.
        if not _intent_ok(intent,proposed,task_sha256,command_calls+1):
            return finish('ERROR','BROKER_INTENT_MISMATCH')
        if time.monotonic()+proposed['timeout_ms']/1000 >= deadline:
            return finish('BUDGET_EXHAUSTED','COMMAND_DEADLINE_BUDGET')
        command_calls+=1
        try:
            command_receipt=await _call(broker.execute,deadline,intent,grant)
        except _Deadline:
            return finish('UNKNOWN','COMMAND_DEADLINE_UNCONFIRMED')
        except Exception:
            return finish('UNKNOWN','BROKER_EXECUTION_UNCONFIRMED')
        if not _command_receipt_ok(command_receipt,intent):
            return finish('UNKNOWN','COMMAND_RECEIPT_MISMATCH')
        # Preserve verified host metadata and the original full receipt hash,
        # but keep raw public tool observations ephemeral, not in final results.
        command_receipts.append({k:v for k,v in command_receipt.items()
                                 if k not in ('stdout','stderr')})
        if command_receipt['status']=='UNKNOWN':
            return finish('UNKNOWN','COMMAND_EXECUTION_UNCONFIRMED')
        if command_receipt['status']=='DENIED':
            return finish('HELD','COMMAND_DENIED')
        observations.append(_observation(command_receipt,intent))
    return finish('BUDGET_EXHAUSTED','MODEL_CALL_LIMIT')
