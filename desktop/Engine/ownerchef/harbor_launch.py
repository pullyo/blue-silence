"""Trusted, explicit single-run launcher for the optional Harbor agent.

No default run, model invocation or approval is created by importing this module.
The operator pins one public task revision and the exact scope/limits in a
private manifest. The manifest digest identifies an already approved run; it
is not a substitute for obtaining that approval. A private run directory is
claimed before any model call and cannot be reused, including after a crash.
"""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import stat

from .benchmark_model_loop import Limits
from .mcp_bridge import _decode
from .real_document import canonical, digest

_FIELDS = {'schema','run_id','task_id','revision','task_dir','instruction_sha256',
           'config_sha256','scope','limits','total_output_bytes','codex_executable','trusted_linux_vm'}
_HEX = re.compile(r'[0-9a-f]{64}\Z')
_RUN = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}\Z')
_CANARY = re.compile(r'^<!-- harbor-canary [^\r\n]* -->\r?\n')


def _read(path, limit, *, private=False):
    p = Path(path)
    if not p.is_absolute() or p.resolve(strict=True) != p:
        raise ValueError('HARBOR_LAUNCH_PATH_UNTRUSTED')
    fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            raise ValueError('HARBOR_LAUNCH_FILE_UNTRUSTED')
        if private and (info.st_mode & 0o077 or info.st_nlink != 1):
            raise ValueError('HARBOR_LAUNCH_MANIFEST_NOT_PRIVATE')
        if info.st_size > limit: raise ValueError('HARBOR_LAUNCH_FILE_LIMIT')
        with os.fdopen(fd, 'rb', closefd=False) as stream: raw = stream.read(limit+1)
        if len(raw)>limit: raise ValueError('HARBOR_LAUNCH_FILE_LIMIT')
        return raw
    finally:
        os.close(fd)


def _normalize(raw):
    return _CANARY.sub('',raw.decode('utf-8'), count=1).strip()


@dataclass(frozen=True)
class Launch:
    raw: dict
    path: Path
    scope: object
    limits: Limits
    public_instruction: bytes
    public_config: bytes

    def bind_instruction(self, received):
        if type(received) is not str or _normalize(received.encode()) != _normalize(self.public_instruction):
            raise ValueError('HARBOR_PUBLIC_INSTRUCTION_MISMATCH')
        return _normalize(self.public_instruction)

    def claim(self):
        # The manifest parent must be a private, operator-controlled directory.
        parent = self.path.parent
        info = parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError('HARBOR_LAUNCH_STATE_NOT_PRIVATE')
        run = parent / ('run-'+self.raw['run_id'])
        try:
            run.mkdir(mode=0o700)
        except FileExistsError as exc:
            raise ValueError('HARBOR_LAUNCH_RUN_ALREADY_CLAIMED') from exc
        return run


def load_launch(path, expected_sha256):
    from .harbor_worker import CommandScope
    if type(expected_sha256) is not str or not _HEX.fullmatch(expected_sha256):
        raise ValueError('HARBOR_LAUNCH_DIGEST_REQUIRED')
    p=Path(path)
    raw=_read(p,32768,private=True)
    if digest(raw)!=expected_sha256: raise ValueError('HARBOR_LAUNCH_DIGEST_MISMATCH')
    data=_decode(raw)
    if (type(data) is not dict or data.keys()!=_FIELDS or data['schema']!='blusil-harbor-launch/v1'
            or type(data['run_id']) is not str or not _RUN.fullmatch(data['run_id'])
            or any(type(data[k]) is not str or not _HEX.fullmatch(data[k]) for k in ('instruction_sha256','config_sha256'))
            or type(data['task_id']) is not str or not data['task_id'] or type(data['revision']) is not str or not data['revision']
            or type(data['scope']) is not dict or set(data['scope'])!={'workspace_root','read_prefixes','write_prefixes','executables'}
            or any(type(data['scope'][k]) is not list for k in ('read_prefixes','write_prefixes','executables'))
            or type(data['limits']) is not dict
            or set(data['limits'])!={'max_model_calls','max_commands','deadline_seconds','max_command_timeout_ms','max_output_bytes','max_observations'}
            or type(data['total_output_bytes']) is not int or not 128<=data['total_output_bytes']<=1048576
            or data['trusted_linux_vm'] is not True
            or type(data['codex_executable']) is not str or not Path(data['codex_executable']).is_absolute()):
        raise ValueError('HARBOR_LAUNCH_MANIFEST_INVALID')
    scope=CommandScope(data['scope']['workspace_root'],tuple(data['scope']['read_prefixes']),
                       tuple(data['scope']['write_prefixes']),tuple(data['scope']['executables']))
    scope.validate()
    limits=Limits(**data['limits'])
    if data['total_output_bytes'] < limits.max_output_bytes: raise ValueError('HARBOR_LAUNCH_OUTPUT_BUDGET')
    task_dir=Path(data['task_dir'])
    if not task_dir.is_absolute() or task_dir.resolve(strict=True)!=task_dir:
        raise ValueError('HARBOR_LAUNCH_PATH_UNTRUSTED')
    instruction=_read(task_dir/'instruction.md',65536)
    config=_read(task_dir/'task.toml',65536)
    if digest(instruction)!=data['instruction_sha256'] or digest(config)!=data['config_sha256']:
        raise ValueError('HARBOR_LAUNCH_TASK_DIGEST_MISMATCH')
    return Launch(data,p,scope,limits,instruction,config)


def write_receipt(run, report):
    # One private durable receipt; no raw command output / credentials.
    p=run/'receipt.json'
    with p.open('xb') as stream:
        stream.write(canonical(report)+b'\n')
        stream.flush()
        os.fsync(stream.fileno())
    os.chmod(p,0o600)
