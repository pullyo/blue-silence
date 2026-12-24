"""Bounded SKILL.md guidance. Skills are data, never plugins or authority."""
from dataclasses import dataclass
from pathlib import Path
import re
import unicodedata
from .real_document import digest

MAX_SKILL_BYTES=4096
ROOT=Path(__file__).resolve().parent/'skills'
BUILTIN={'document':'hwpx-edit'}

@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    body: str
    sha256: str

    def metadata(self):
        return {'name':self.name,'description':self.description,'sha256':self.sha256,'execution_authority':False}


def load_skill(path):
    path=Path(path).expanduser()
    if path.name!='SKILL.md' or not path.is_file() or path.is_symlink():
        raise ValueError('select an ordinary SKILL.md file')
    with path.open('rb') as f:
        raw=f.read(MAX_SKILL_BYTES+1)
    if len(raw)>MAX_SKILL_BYTES:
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
    return skill.metadata()|{'body':skill.body,'trust':'untrusted_skill_guidance'}


def configure(parser):
    sub=parser.add_subparsers(dest='skill_action',required=True)
    sub.add_parser('list')
    show=sub.add_parser('show')
    show.add_argument('task',choices=sorted(BUILTIN))
    inspect=sub.add_parser('inspect',help='inspect an explicitly selected local SKILL.md without executing it')
    inspect.add_argument('path',type=Path)


def cli(args):
    if args.skill_action=='list':
        return {'skills':catalog(),'execution_authority':False}
    return guidance(select_skill(args.task) if args.skill_action=='show' else load_skill(args.path))
