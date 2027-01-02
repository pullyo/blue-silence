"""Bounded UTF-8 file tools: immutable selected source, never execute code."""
import json
import os
from pathlib import Path
import stat
import tempfile
import unicodedata

from .real_document import canonical, digest

MAX_FILE = 128 * 1024
SUFFIXES = frozenset({'.py', '.txt', '.md', '.json', '.csv', '.toml', '.yaml', '.yml', '.js', '.ts', '.html', '.css'})

def source_bytes(path):
    if path.suffix.lower() not in SUFFIXES:
        raise ValueError('지원하는 UTF-8 텍스트·코드 파일을 선택하세요.')
    # Anchor every component to its already-open directory. Do not resolve
    # symlinks or reopen a checked pathname. O_NONBLOCK avoids FIFO waits even
    # if the final entry changes during the stat/open window.
    path=path.absolute()
    if '..' in path.parts:
        raise ValueError('parent traversal prohibited')
    flags=os.O_RDONLY | os.O_NOFOLLOW
    parent=os.open(path.anchor,flags | os.O_DIRECTORY)
    try:
        for part in path.parts[1:-1]:
            child=os.open(part,flags | os.O_DIRECTORY,dir_fd=parent)
            os.close(parent)
            parent=child
        name=path.name
        selected=os.stat(name,dir_fd=parent,follow_symlinks=False)
        if not stat.S_ISREG(selected.st_mode):
            raise ValueError('ordinary file required')
        leaf=os.open(name,flags | os.O_NONBLOCK,dir_fd=parent)
        with os.fdopen(leaf,'rb') as f:
            before=os.fstat(f.fileno())
            identity=lambda s:(s.st_dev,s.st_ino,s.st_mode,s.st_size,s.st_mtime_ns,s.st_ctime_ns)
            if not stat.S_ISREG(before.st_mode) or identity(selected)!=identity(before):
                raise ValueError('selected file changed')
            if before.st_size>MAX_FILE:
                raise ValueError('file limit exceeded (128 KiB)')
            data=f.read(MAX_FILE+1)
            after=os.fstat(f.fileno())
            final=os.stat(name,dir_fd=parent,follow_symlinks=False)
            if identity(before)!=identity(after) or identity(after)!=identity(final):
                raise ValueError('selected file changed')
    finally:
        os.close(parent)
    decode(data)
    return data

def decode(data):
    if len(data)>MAX_FILE:
        raise ValueError('file limit exceeded (128 KiB)')
    try:
        text=data.decode('utf-8')
    except UnicodeError as exc:
        raise ValueError('UTF-8 file required') from exc
    if any(unicodedata.category(c).startswith('C') and c not in '\n\r\t' for c in text):
        raise ValueError('unsupported control characters')
    return text

def entries(data):
    return [{'line':i,'text':line[:256], 'truncated':len(line)>256}
            for i,line in enumerate(decode(data).splitlines(),1)]

def search(data,args):
    q=args['query']
    if not q.strip() or any(unicodedata.category(c).startswith('C') for c in q):
        raise ValueError('invalid literal query')
    matches=[]
    n=0
    for i,line in enumerate(decode(data).splitlines(),1):
        if q not in line:
            continue
        n+=1
        offset=line.index(q)
        hit={'line':i,'snippet':line[max(0,offset-40):offset+len(q)+40]}
        if len(line.encode('utf-8'))<=512:
            hit['editable_line']=line
        if len(matches)<args['limit'] and len(canonical(matches+[hit]))<=7000:
            matches.append(hit)
    return {'query':q,'source_sha256':digest(data),'matched_lines':n,'matches':matches,
            'omitted':n-len(matches),'text_trust':'untrusted_file'}

def replace(data,args):
    text=decode(data)
    before,after=args['before'],args['after']
    if not before or before==after or before not in text or text.find(before,text.find(before)+1)!=-1:
        raise ValueError('replacement must match exactly once and change text')
    candidate=text.replace(before,after,1).encode('utf-8')
    decode(candidate)
    return candidate

def syntax(data,suffix):
    # compile() only creates a code object; it never imports or runs the file.
    try:
        if suffix=='.py':
            compile(decode(data),'<blusil-candidate>','exec',dont_inherit=True)
            return 'python-compile-only'
        if suffix=='.json':
            json.loads(decode(data))
            return 'json-parse-only'
    except (SyntaxError,ValueError,RecursionError) as exc:
        raise ValueError('FILE_SYNTAX_INVALID') from exc
    return 'not-checked'

def expected(original,args,suffix):
    # Separate verification from the candidate generator; compare exact byte
    # prefix, replacement and suffix, and parse only supported formats.
    before=args['before'].encode('utf-8')
    after=args['after'].encode('utf-8')
    if not before or before==after or before not in original or original.find(before,original.find(before)+1)!=-1:
        raise ValueError('ambiguous replacement')
    prefix,_,suffix_bytes=original.partition(before)
    result=prefix+after+suffix_bytes
    decode(result)
    return result,syntax(result,suffix)

def write_copy(source,output,original,args,candidate):
    wanted,check=expected(original,args,source.suffix.lower())
    if candidate!=wanted or source_bytes(source)!=original:
        raise ValueError('FILE_VERIFICATION_FAILED')
    folder=Path(tempfile.mkdtemp(prefix='blusil-file-',dir=output))
    artifact=folder/source.name
    try:
        with artifact.open('xb') as f:
            f.write(candidate)
        if source_bytes(artifact)!=wanted or source_bytes(source)!=original:
            raise ValueError('FILE_VERIFICATION_FAILED')
    except BaseException:
        artifact.unlink(missing_ok=True)
        folder.rmdir()
        raise
    return {'artifact':str(artifact),'source_sha256':digest(original),
            'output_sha256':digest(candidate),'syntax':check,
            'original_preserved':True,'executed':False,'replacements':1}

def verify_copy(source,output,original,args,proof):
    wanted,check=expected(original,args,source.suffix.lower())
    artifact=Path(proof['artifact'])
    if (artifact.resolve()!=artifact or artifact.name!=source.name or
        artifact.parent.parent!=output or not artifact.parent.name.startswith('blusil-file-') or
        source_bytes(artifact)!=wanted):
        return False
    return proof=={'artifact':str(artifact),'source_sha256':digest(original),
                   'output_sha256':digest(wanted),'syntax':check,'original_preserved':True,
                   'executed':False,'replacements':1}
