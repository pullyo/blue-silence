"""Bounded SKILL.md guidance. Skills are data, never plugins or authority."""
from dataclasses import dataclass, replace
from pathlib import Path
import json
import os
import sqlite3
import stat
import re
import unicodedata
from .real_document import digest

MAX_SKILL_BYTES=4096
ROOT=Path(__file__).resolve().parent/'skills'
BUILTIN={'document':'hwpx-edit'}
TASKS=('document','file','text','project')
MAX_REGISTERED=32
MAX_REVISIONS=32
SCHEMA="""
CREATE TABLE IF NOT EXISTS skill_versions (
 name TEXT NOT NULL, revision INTEGER NOT NULL, task TEXT NOT NULL,
 terms TEXT NOT NULL, raw BLOB NOT NULL, sha256 TEXT NOT NULL,
 PRIMARY KEY(name,revision)
);
CREATE TABLE IF NOT EXISTS skill_active (
 name TEXT PRIMARY KEY, revision INTEGER NOT NULL,
 FOREIGN KEY(name,revision) REFERENCES skill_versions(name,revision)
);
"""

@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    body: str
    sha256: str
    task: str | None = None
    revision: int | None = None
    terms: tuple[str, ...] = ()
    verified_uses: int = 0

    def metadata(self):
        result={'name':self.name,'description':self.description,'sha256':self.sha256,'execution_authority':False}
        if self.revision is not None:
            result |= {'task':self.task,'revision':self.revision,'terms':list(self.terms),'origin':'registered'}
        return result


def _read_skill(path):
    path=Path(path).expanduser()
    if path.name!='SKILL.md':
        raise ValueError('select an ordinary SKILL.md file')
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError('select an ordinary SKILL.md file')
        raw=bytearray()
        while len(raw)<=MAX_SKILL_BYTES:
            chunk=os.read(fd,MAX_SKILL_BYTES+1-len(raw))
            if not chunk:
                break
            raw.extend(chunk)
        return bytes(raw)
    finally:
        os.close(fd)


def load_skill(path):
    return _parse(_read_skill(path))


def _parse(raw):
    if not isinstance(raw,bytes) or len(raw)>MAX_SKILL_BYTES:
        raise ValueError('skill exceeds 4096 UTF-8 bytes')
    try:
        text=raw.decode('utf-8').replace('\r\n','\n')
    except UnicodeError as exc:
        raise ValueError('skill must be UTF-8') from exc
    if any(unicodedata.category(c).startswith('C') and c not in '\n\t' for c in text):
        raise ValueError('invalid skill control characters')
    if not text.startswith('---\n') or '\n---\n' not in text[4:]:
        raise ValueError('SKILL.md requires a name and description front matter')
    metadata,body=text[4:].split('\n---\n',1)
    fields={}
    # This deliberately supports only simple single-line metadata; it does not
    # execute YAML tags or interpret permission/command declarations.
    for line in metadata.splitlines():
        match=re.fullmatch(r'(name|description):\s*(.+)',line)
        if match:
            key,value=match.groups()
            if key in fields:
                raise ValueError('duplicate skill metadata')
            fields[key]=value.strip().strip('\"\'')
    name,description=fields.get('name',''),fields.get('description','')
    if not re.fullmatch(r'[a-z][a-z0-9-]{0,63}',name) or not 1<=len(description)<=300 or not body.strip():
        raise ValueError('invalid skill name, description or body')
    return Skill(name,description,body.strip(),digest(raw))


def select_skill(task):
    if task not in BUILTIN:
        raise ValueError('no registered skill for task')
    return load_skill(ROOT/BUILTIN[task]/'SKILL.md')


def catalog():
    return [select_skill(task).metadata()|{'task':task} for task in sorted(BUILTIN)]


def guidance(skill):
    if not isinstance(skill,Skill):
        raise ValueError('invalid skill')
    result=skill.metadata()|{'body':skill.body,'trust':'untrusted_skill_guidance'}
    if skill.verified_uses:
        result['verified_use_advisory']={'reviewed_verified_uses':skill.verified_uses,
                                         'claim':'Prior verified uses, not proof of skill effectiveness.',
                                         'execution_authority':False}
    return result


def _terms(task, terms):
    if task not in TASKS or not isinstance(terms,(tuple,list)) or not 1<=len(terms)<=8:
        raise ValueError('select a valid skill task and 1–8 keywords')
    clean=[]
    for term in terms:
        if (not isinstance(term,str) or not term.strip() or len(term.encode('utf-8'))>80 or
                any(unicodedata.category(c).startswith('C') for c in term)):
            raise ValueError('invalid skill keyword')
        normalized=unicodedata.normalize('NFKC',term).casefold().strip()
        if not normalized or len(normalized.encode('utf-8'))>80:
            raise ValueError('invalid normalized skill keyword')
        clean.append(normalized)
    return tuple(sorted(set(clean)))


def _from_row(row):
    skill=_parse(row['raw'])
    terms=_terms(row['task'],json.loads(row['terms']))
    if skill.name!=row['name'] or skill.sha256!=row['sha256'] or type(row['revision']) is not int or not 1<=row['revision']<=MAX_REVISIONS:
        raise ValueError('SKILL_CHANGED')
    return Skill(skill.name,skill.description,skill.body,skill.sha256,row['task'],row['revision'],terms)


def registered(db):
    rows=db.execute('SELECT v.* FROM skill_versions v JOIN skill_active a ON a.name=v.name AND a.revision=v.revision ORDER BY v.name').fetchmany(MAX_REGISTERED+1)
    if len(rows)>MAX_REGISTERED:
        raise ValueError('registered skill limit exceeded')
    return [_from_row(row) for row in rows]


def planning_catalog(db):
    from .kimchi_skill import reviewed_count
    return [replace(skill,verified_uses=reviewed_count(db,skill)) for skill in registered(db)]


def versions(db,name):
    rows=db.execute('SELECT * FROM skill_versions WHERE name=? ORDER BY revision',(name,)).fetchmany(MAX_REVISIONS+1)
    if len(rows)>MAX_REVISIONS:
        raise ValueError('skill revision limit exceeded')
    return [_from_row(row).metadata() for row in rows]


def register(db,path,task,terms,*,replace=False):
    raw=_read_skill(path)
    skill=_parse(raw)
    terms=_terms(task,terms)
    if skill.name in BUILTIN.values():
        raise ValueError('cannot replace built-in skill')
    history=versions(db,skill.name)
    current=next((s for s in registered(db) if s.name==skill.name),None)
    if current and (current.sha256,current.task,current.terms)==(skill.sha256,task,terms):
        return current.metadata()
    if history and not replace:
        raise ValueError('use --replace to register a new revision')
    if len(history)>=MAX_REVISIONS:
        raise ValueError('skill revision limit exceeded')
    if not history and db.execute('SELECT count(DISTINCT name) FROM skill_versions').fetchone()[0]>=MAX_REGISTERED:
        raise ValueError('registered skill limit exceeded')
    revision=len(history)+1
    with db:
        db.execute('INSERT INTO skill_versions VALUES(?,?,?,?,?,?)',(skill.name,revision,task,json.dumps(terms),raw,skill.sha256))
        db.execute('INSERT INTO skill_active VALUES(?,?) ON CONFLICT(name) DO UPDATE SET revision=excluded.revision',(skill.name,revision))
    return Skill(skill.name,skill.description,skill.body,skill.sha256,task,revision,terms).metadata()


def disable(db,name):
    with db:
        result=db.execute('DELETE FROM skill_active WHERE name=?',(name,))
        if result.rowcount!=1:
            raise ValueError('skill is not active')
    return {'name':name,'status':'DISABLED','execution_authority':False}


def choose(task,request,skills=()):
    """Match only user-specified keyword metadata; ambiguity never picks a winner."""
    if task not in TASKS or not isinstance(request,str):
        raise ValueError('invalid skill selection')
    normalized=unicodedata.normalize('NFKC',request).casefold()
    matches=[]
    for skill in skills:
        if skill.task!=task:
            continue
        hits=sum(bool(re.search(r'(?<![a-z0-9_])'+re.escape(term)+r'(?![a-z0-9_])',normalized))
                 if term.isascii() else term in normalized for term in skill.terms)
        if hits:
            matches.append((hits,skill))
    if matches:
        best=max(score for score,_ in matches)
        winners=[skill for score,skill in matches if score==best]
        return winners[0] if len(winners)==1 else None
    return select_skill(task) if task in BUILTIN else None


def resolve(db,metadata,task):
    if metadata is None:
        return None
    choices=registered(db) if metadata.get('origin')=='registered' else ([select_skill(task)] if task in BUILTIN else [])
    for skill in choices:
        if skill.metadata()==metadata and (skill.task is None or skill.task==task):
            return skill
    raise ValueError('SKILL_CHANGED')


def read_catalog(state):
    """Read registered catalog without creating a missing state or database."""
    from .store import state_root,locked
    path=Path(state).expanduser()
    if not path.exists():
        return []
    root=state_root(path,create=False)
    path=root/'chef.sqlite3'
    if not path.exists():
        return []
    if path.is_symlink():
        raise ValueError('state database cannot be a symbolic link')
    with locked(root,read_only=True):
        db=sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)
        try:
            db.row_factory=sqlite3.Row
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='skill_versions'").fetchone():
                return []
            return planning_catalog(db)
        finally:
            db.close()


def configure(parser):
    sub=parser.add_subparsers(dest='skill_action',required=True)
    sub.add_parser('list')
    show=sub.add_parser('show')
    show.add_argument('task',help='built-in task or active registered skill name')
    inspect=sub.add_parser('inspect',help='inspect an explicitly selected local SKILL.md without executing it')
    inspect.add_argument('path',type=Path)
    add=sub.add_parser('register',help='register a local skill snapshot; never executes scripts')
    add.add_argument('path',type=Path)
    add.add_argument('--task',choices=TASKS,required=True)
    add.add_argument('--keyword',action='append',required=True)
    add.add_argument('--replace',action='store_true')
    sub.add_parser('versions').add_argument('name')
    sub.add_parser('disable').add_argument('name')
    sub.add_parser('evidence').add_argument('name')
    review=sub.add_parser('review')
    review.add_argument('job')
    review.add_argument('--decision',choices=('keep','defer','drop'),required=True)
    search=sub.add_parser('select',help='preview automatic selection without executing')
    search.add_argument('--task',choices=TASKS,required=True)
    search.add_argument('--request',required=True)


def cli(args):
    action=args.skill_action
    if action=='list':
        return {'skills':catalog()+[s.metadata() for s in read_catalog(args.state)],'execution_authority':False}
    if action=='select':
        skill=choose(args.task,args.request,read_catalog(args.state))
        return {'skill':skill.metadata() if skill else None,'execution_authority':False}
    if action=='show':
        if args.task in BUILTIN:
            return guidance(select_skill(args.task))
        for skill in read_catalog(args.state):
            if skill.name==args.task:
                return guidance(skill)
        raise ValueError('unknown active skill')
    if action=='inspect':
        return guidance(load_skill(args.path))
    from .store import state_root,locked,connect
    root=state_root(args.state,create=action=='register')
    with locked(root),connect(root) as db:
        if action=='register':
            return register(db,args.path,args.task,args.keyword,replace=args.replace)
        if action=='versions':
            return {'versions':versions(db,args.name),'execution_authority':False}
        if action=='disable':
            return disable(db,args.name)
        from . import kimchi_skill
        if action=='evidence':
            return {'evidence':kimchi_skill.evidence(db,args.name),'execution_authority':False}
        return kimchi_skill.review(db,args.job,args.decision)
