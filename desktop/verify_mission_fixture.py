"""Real Node/Next checks; simulated model proposals only. No network/model calls."""
import json, os, shutil, uuid
from pathlib import Path
from types import SimpleNamespace
from ownerchef import next_mission as m, next_check
from ownerchef.real_document import canonical,digest
base=Path(os.environ['MISSION_FIXTURE_DIR']).resolve()
root=base/'project';root.mkdir()
source=Path.home()/'Documents/Codex/2026-12-31/new-chat-5/work/saz/fixture'
# Reuse installed public dependencies and build configuration, not application or test sources.
for name in ('package.json','package-lock.json','tsconfig.json','next-env.d.ts'):
    shutil.copy2(source/name,root/name)
shutil.copytree(source/'node_modules',root/'node_modules',symlinks=True)
(root/'src/app').mkdir(parents=True)
(root/'tests').mkdir()
(root/'src/app/layout.tsx').write_text('import type { ReactNode } from "react";\nexport default function Layout({children}:{children:ReactNode}) {return <html><body>{children}</body></html>}\n')
(root/'src/app/page.tsx').write_text('export default function Page(){return <p>Mission fixture</p>}\n')
tasks=[]; requirements=[]
for i in range(10):
    path=f'src/f{i}.ts';(root/path).write_text('export const value = 0;\n')
    tasks.append(dict(id=f't{i}',requirement=f'r{i}',path=path,goal='Set value to one',anchor='value = 0',depends_on=[f't{i-3}'] if i>=3 else [],context=[]))
    requirements.append(dict(id=f'r{i}',acceptance='Export value equals one',tests=[f'tests/f{i}.test.ts']))
    (root/f'tests/f{i}.test.ts').write_text(f'import {{test}} from "node:test";\nimport assert from "node:assert/strict";\nimport {{value}} from "../src/f{i}.ts";\ntest("value",()=>assert.equal(value,1));\n')
plan=dict(goal='Ten requirements',requirements=requirements,tasks=tasks)
(base/'plan.json').write_bytes(canonical(plan))
calls=[]
def model(role,packet):
    p=json.loads(packet); calls.append((role,p['task_id']))
    result=dict(before='value = 0',after='value = 1') if role=='mission_edit' else dict(verdict='PASS',candidate_sha256=p['candidate_sha256'],quote=p['edit']['after'],reason='Requested value changed without changing other text.')
    a=canonical(result).decode();return a,dict(thread_id=str(uuid.uuid4()),model=m.codex_sol.MODEL,input_sha256=digest(packet),output_sha256=digest(a.encode()),started_ns=1,ended_ns=2,stdout_sha256="0"*64,usage={"input_tokens":1,"cached_input_tokens":0,"output_tokens":1})
def verify(root,candidate,plan):
    return next_check.check(SimpleNamespace(root=root,candidate=candidate,trust_project=True,diagnostic=False,browser=False,mission=True))
result=m.run(root,base/'run',plan,model,lambda *a:True,verify,budget=24,jobs=3)
print(json.dumps(dict(status=result['status'],completed=len(result['completed']),simulated_calls=len(calls),checks=result.get('verification'),originals_unchanged=all('value = 0' in (root/t['path']).read_text() for t in tasks)),indent=2))
assert result['status']=='PASSED',result.get('reason')
