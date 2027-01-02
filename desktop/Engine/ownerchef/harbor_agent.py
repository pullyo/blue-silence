"""Optional Harbor 0.32.0 custom agent (host-side controller).

Run via Harbor's custom agent import path only with an already approved
private, digest-pinned manifest. Harbor owns task launch and the external
verifier. BluSil does not access verifier or solution files.
"""
import asyncio
from dataclasses import replace
import re
import time

from harbor.agents.base import BaseAgent
from harbor.environments.docker.docker import DockerEnvironment, _sanitize_docker_compose_project_name

from .codex_sol import CodexTransport, MODEL, valid_usage
from .harbor_launch import load_launch, write_receipt
from .harbor_worker import TaskSpec, bind_harbor, run_trial, _bounded_host
from .real_document import digest
from .terminal_codex_provider import TerminalCodexProvider
from .terminal_policy import CommandGrant


async def _container_id(environment):
    if type(environment) is not DockerEnvironment:
        raise ValueError('HARBOR_DOCKER_REQUIRED')
    name=_sanitize_docker_compose_project_name(environment.session_id)
    if not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,127}',name):
        raise ValueError('HARBOR_TRIAL_ID_INVALID')
    rc,out,err=await _bounded_host(
        ['/usr/bin/docker','ps','--no-trunc','--filter','label=com.docker.compose.project='+name,
         '--filter','label=com.docker.compose.service=main','--format','{{.ID}}'],
        None,5000,4096,env={'PATH':'/usr/bin:/bin','HOME':'/nonexistent','DOCKER_HOST':'unix:///var/run/docker.sock'})
    ids=out.decode().splitlines()
    if rc or err or len(ids)!=1 or not re.fullmatch(r'[0-9a-f]{64}',ids[0]):
        raise ValueError('HARBOR_CONTAINER_ID_UNVERIFIED')
    return ids[0]


class BluSilTerminalAgent(BaseAgent):
    def __init__(self,*args,run_config=None,run_config_sha256=None,**kwargs):
        super().__init__(*args,**kwargs)
        if run_config is None or run_config_sha256 is None:
            raise ValueError('HARBOR_APPROVED_RUN_MANIFEST_REQUIRED')
        if self.model_name not in (None,MODEL,'openai/'+MODEL) or self.mcp_servers or self.skills_dir:
            raise ValueError('HARBOR_TERMINAL_MODEL_SCOPE')
        self.launch=load_launch(run_config,run_config_sha256)
        self.manifest_sha256=run_config_sha256

    @staticmethod
    def name(): return 'blusil-terminal-guarded'

    def version(self): return '0.1.0-terminal-path'

    async def setup(self,environment):
        if type(environment) is not DockerEnvironment:
            raise ValueError('HARBOR_DOCKER_REQUIRED')

    async def run(self,instruction,environment,context):
        goal=self.launch.bind_instruction(instruction)
        goal_bytes=goal.encode('utf-8')
        raw=self.launch.raw
        spec=TaskSpec.from_public_metadata(raw['task_id'],raw['revision'],goal_bytes,self.launch.public_config,
            expected_instruction_sha256=digest(goal_bytes),expected_config_sha256=raw['config_sha256'])
        run_dir=self.launch.claim()
        deadline_ns=time.monotonic_ns()+int(self.launch.limits.deadline_seconds*1e9)
        broker=await bind_harbor(environment,spec=spec,scope=self.launch.scope,container_id=await _container_id(environment),
            journal_path=run_dir/'terminal.sqlite',deadline_ns=deadline_ns,max_calls=self.launch.limits.max_commands,
            max_output_bytes=raw['total_output_bytes'],trusted_linux_vm=raw['trusted_linux_vm'])
        # External model is not given container identity, approvals, raw task
        # config, manifest, or the official verifier. Only public task text and
        # bounded observed outputs go through the disabled-tool transport.
        async def approve(intent):
            if intent.task_sha256!=broker.envelope.task_sha256 or time.monotonic_ns()>=deadline_ns:
                return None
            self.launch.scope.check(intent.argv,intent.cwd)
            # This grant is conditional on the operator's preapproved exact
            # task scope and caps, never a model verdict or self-grant.
            return CommandGrant(intent.intent_sha256,deadline_ns,True)
        try:
            transport=CodexTransport(executable=raw['codex_executable'])
            await asyncio.to_thread(transport.authenticate)
            remaining=(deadline_ns-time.monotonic_ns())/1e9
            if remaining<=0: raise ValueError('HARBOR_TERMINAL_DEADLINE')
            report=await run_trial(goal,broker=broker,provider=TerminalCodexProvider(transport),approve=approve,
                                   limits=replace(self.launch.limits,deadline_seconds=remaining))
        finally:
            await broker.close()
        report={'manifest_sha256':self.manifest_sha256,'raw_instruction_sha256':raw['instruction_sha256'],
                'container_isolation_observed':broker.container_isolation_observed,
                'os_sandbox_verified':False,'loop':report}
        write_receipt(run_dir,report)
        usages=[r['usage'] for r in report['loop']['model_receipts']]
        if len(usages)==report['loop']['model_calls'] and usages and all(valid_usage(u) for u in usages):
            context.n_input_tokens=sum(u['input_tokens'] for u in usages)
            context.n_cache_tokens=sum(u['cached_input_tokens'] for u in usages)
            context.n_output_tokens=sum(u['output_tokens'] for u in usages)
        context.metadata=report
        if report['loop']['status']!='AWAITING_INDEPENDENT_VERIFICATION':
            raise RuntimeError('BLUSIL_TERMINAL_'+report['loop']['status'])
