"""Read-only, bounded project scope suggestions; never an execution authorization."""
import posixpath
import re
from pathlib import Path
from . import next_check

WORDS = re.compile(r"[A-Za-z_$][\w$]*|[가-힣]{2,}")
COMMON={'the','and','for','with','from','import','export','const','function','return','code','file','fix','test','update','implement','개선','수정','기능','구현','테스트'}

def terms(text):
    words=set()
    for token in WORDS.findall(text):
        words.add(token.casefold())
        words.update(x.casefold() for x in re.findall(r'[A-Z]?[a-z]+|[A-Z]+(?=[A-Z]|$)',token))
    return {w for w in words if len(w)>1 and w not in COMMON}

def resolve_import(path,ref,known):
    if ref.startswith('@/'): target='src/'+ref[2:]
    elif ref.startswith('.'): target=posixpath.normpath(posixpath.join(posixpath.dirname(path),ref))
    else:return None
    options=[target,*[target+ext for ext in ('.ts','.tsx','.js','.jsx','.css')],
             *[target+'/index'+ext for ext in ('.ts','.tsx','.js','.jsx')]]
    return next((x for x in options if x in known),None)

def discover(root,spec):
    from .next_mission import allowed,read_source
    root=Path(root).resolve(strict=True)
    if type(spec) is not dict or spec.keys()!={'goal','requirements'} or type(spec['goal']) is not str or not 1<=len(spec['goal'].encode())<=1500 or type(spec['requirements']) is not list or not 1<=len(spec['requirements'])<=128:
        raise ValueError('MISSION_DISCOVERY_SCHEMA')
    files={};size=0
    for p in next_check.staged_paths(root):
        name=p.relative_to(root).as_posix()
        if not allowed(name):continue
        if p.stat().st_size>262144:continue
        data=read_source(root,name)
        size+=len(data.encode())
        if len(files)>=2000 or size>32*1024*1024:raise ValueError('MISSION_DISCOVERY_INDEX_LIMIT')
        files[name]=data
    links={}
    for p,data in files.items():
        refs=re.findall(r'''(?:\bfrom\s*|\bimport\s*\(?\s*|\brequire\s*\(\s*)["']([^"']+)["']''',data)
        links[p]=sorted({x for ref in refs if (x:=resolve_import(p,ref,files)) is not None})
    ids=set();suggestions=[];reports=[]
    for r in spec['requirements']:
        if (type(r) is not dict or r.keys()!={'id','acceptance','tests','depends_on'} or type(r['id']) is not str or not re.fullmatch(r'[A-Za-z0-9_-]{1,40}',r['id']) or r['id'] in ids
            or type(r['acceptance']) is not str or type(r['tests']) is not list or type(r['depends_on']) is not list):
            raise ValueError('MISSION_DISCOVERY_REQUIREMENT')
        ids.add(r['id'])
        query=terms(r['acceptance'])|terms(r['id'])
        goal_terms=terms(spec['goal'])
        rank=[]
        for path,data in files.items():
            path_hits=query&terms(path)
            symbols=' '.join(re.findall(r'\b(?:function|class|interface|const|type|CREATE TABLE|CREATE FUNCTION)\s+(\w+)',data,re.I))
            symbol_hits=query&terms(symbols)
            # Content-only match has low weight; omit it alone to avoid
            # incidental comments pulling unrelated code into scope.
            score=4*len(path_hits)+3*len(symbol_hits)+min(2,len(goal_terms & (terms(path)|terms(symbols)))) if path_hits or symbol_hits else 0
            if score:rank.append((score,path,sorted(path_hits|symbol_hits)))
        rank.sort(key=lambda x:(-x[0],x[1]))
        primary=[p for _,p,_ in rank[:8]]
        linked=sorted({dep for p in primary for dep in links[p]}-set(primary))[:8]
        paths=primary+linked
        suggestions.append(dict(r,paths=paths))
        reports.append(dict(id=r['id'],matched=[dict(path=p,score=score,terms=hits) for score,p,hits in rank[:8]],dependency_suggestions=linked,unresolved=not bool(primary)))
    for r in spec['requirements']:
        if not all(type(x) is str and x in ids and x!=r['id'] for x in r['depends_on']):
            raise ValueError('MISSION_DISCOVERY_DEPENDENCY')
    owners={}
    for r in suggestions:
        for path in r['paths']: owners.setdefault(path,[]).append(r['id'])
    overlaps={path:groups for path,groups in owners.items() if len(groups)>1}
    return dict(status='SCOPE_REVIEW_REQUIRED',indexed_files=len(files),overlapping_paths=overlaps,suggested_spec=dict(goal=spec['goal'],requirements=suggestions),evidence=reports,
                limitation='Lexical and direct static imports only; dynamic dependencies and missing feature files require scope review.')
