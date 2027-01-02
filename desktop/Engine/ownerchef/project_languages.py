"""Opt-in read-only multilingual static facts; never authorize execution."""
import json
from pathlib import Path, PurePosixPath
import stat
import subprocess
import time
import tomllib

from .real_document import canonical, digest

_ROOT = Path(__file__).resolve().parents[1]
_RUST_RELEASE = _ROOT / 'native/blusil-language-rust/target/release/blusil-language-rust'
_RUST_VERSION = 'syn-3.0.10'
_MAX_FILES = 64
_MAX_TOTAL = 4 * 1024 * 1024
_MAX_OUTPUT = 1024 * 1024
_MAX_REPORT = 256 * 1024
_ANALYSIS_SECONDS = 12
_MAX_FACTS = 128
_MAX_DEPTH = 16
_UNKNOWN = ('UNKNOWN_RUNTIME_DEPENDENCIES', 'UNKNOWN_UNINDEXED_FILES_OR_ASSETS')
_PARSER_CODES = {
    'AST_FACT_LIMIT', 'MACRO_OR_INCLUDE_UNKNOWN', 'CONDITIONAL_CFG_UNKNOWN',
    'PATH_ATTRIBUTE_UNRESOLVED', 'ALIAS_RESOLUTION_UNKNOWN', 'GLOB_RESOLUTION_UNKNOWN',
    'UNSUPPORTED_IMPORT_TREE', 'EXTERN_CRATE_UNRESOLVED', 'ATTRIBUTE_EXPANSION_UNKNOWN',
    'LOCAL_SCOPE_OR_OMITTED_IMPORT_UNKNOWN', 'PARSE_ERROR',
}
_SYMBOL_KINDS = {'function','struct','enum','trait','type','const','static'}


def _ident(value):
    return type(value) is str and value.isidentifier() and len(value.encode('utf-8')) <= 128


def _names(values):
    return type(values) is list and len(values) <= _MAX_DEPTH and all(_ident(x) for x in values)


def _binary():
    path = _RUST_RELEASE
    try:
        if path.resolve() != path:
            return None
        mode = path.lstat().st_mode
        if not stat.S_ISREG(mode) or not mode & 0o111 or path.stat().st_size > 32*1024*1024:
            return None
        return digest(path.read_bytes())
    except (OSError, ValueError, RuntimeError):
        return None


def _validate_facts(value):
    fields = {'schema','parser_version','status','modules','imports','symbols','unknowns'}
    if (type(value) is not dict or set(value) != fields or value['schema'] != 'blusil-rust-ast/v1'
            or value['parser_version'] != _RUST_VERSION or value['status'] not in ('PARSED','PARSE_ERROR')
            or any(type(value[k]) is not list for k in ('modules','imports','symbols','unknowns'))
            or sum(len(value[k]) for k in ('modules','imports','symbols')) > _MAX_FACTS
            or any(type(x) is not str or x not in _PARSER_CODES for x in value['unknowns'])):
        raise ValueError('LANGUAGE_PARSER_RESPONSE')
    if value['status'] == 'PARSE_ERROR':
        if any(value[k] for k in ('modules','imports','symbols')) or value['unknowns'] != ['PARSE_ERROR']:
            raise ValueError('LANGUAGE_PARSER_RESPONSE')
    for fact in value['modules']:
        if (type(fact) is not dict or set(fact) != {'module','name','inline','conditional','path_attr'}
                or not _names(fact['module']) or not _ident(fact['name'])
                or any(type(fact[k]) is not bool for k in ('inline','conditional','path_attr'))):
            raise ValueError('LANGUAGE_PARSER_RESPONSE')
    for fact in value['imports']:
        flags = ('glob','alias','absolute','conditional')
        if (type(fact) is not dict or set(fact) != {'module','path',*flags}
                or not _names(fact['module']) or not _names(fact['path'])
                or not fact['path'] and not fact['glob']
                or any(type(fact[k]) is not bool for k in flags)):
            raise ValueError('LANGUAGE_PARSER_RESPONSE')
    for fact in value['symbols']:
        if (type(fact) is not dict or set(fact) != {'module','name','kind'}
                or not _names(fact['module']) or not _ident(fact['name'])
                or fact['kind'] not in _SYMBOL_KINDS):
            raise ValueError('LANGUAGE_PARSER_RESPONSE')
    return value


def _parse(source, timeout):
    # Fixed trusted helper, no target repository path, environment, commands or configuration.
    result = subprocess.run([str(_RUST_RELEASE)], cwd=_RUST_RELEASE.parent, env={},
                            input=source, capture_output=True, timeout=timeout, check=False)
    if result.returncode or not 0 < len(result.stdout) <= _MAX_OUTPUT:
        raise ValueError('LANGUAGE_PARSER_RESPONSE')
    return _validate_facts(json.loads(result.stdout))


def _crate_root(files):
    manifests = sorted(p for p in files if PurePosixPath(p).name == 'Cargo.toml')
    roots = [p for p in ('src/lib.rs','src/main.rs') if p in files]
    if manifests != ['Cargo.toml'] or len(roots) != 1:
        return None
    try:
        config = tomllib.loads(files['Cargo.toml'].decode('utf-8'))
    except (ValueError, UnicodeError):
        return None
    if (type(config.get('package')) is not dict or 'workspace' in config
            or 'bin' in config or 'example' in config or 'test' in config or 'bench' in config
            or any(k in config['package'] for k in ('autobins','autolib'))
            or 'lib' in config and (
                type(config['lib']) is not dict or config['lib'].get('path','src/lib.rs') != 'src/lib.rs'
                or roots != ['src/lib.rs'])):
        return None
    return roots[0]


def _resolve(files, facts):
    unknown = {'UNKNOWN_PATH_EXPRESSIONS_AND_REEXPORTS','IMPORTED_SYMBOL_BINDINGS_UNVERIFIED'}
    if 'build.rs' in files:
        unknown.add('BUILD_SCRIPT_NOT_EXECUTED')
    root = _crate_root(files)
    if root is None or root not in facts or facts[root]['status'] != 'PARSED':
        unknown.add('CUSTOM_OR_MULTICRATE_LAYOUT_UNKNOWN')
        return [], unknown
    namespace = {(): root}
    contexts = {root: ()}
    queue = [root]
    ambiguous = set()
    edges = set()
    while queue:
        path = queue.pop(0)
        prefix = contexts[path]
        base = PurePosixPath(path).parent if path == root or PurePosixPath(path).name == 'mod.rs' else PurePosixPath(path).with_suffix('')
        for fact in facts[path]['modules']:
            if fact['conditional'] or fact['path_attr']:
                # No feature resolution or #[path] interpretation (including traversal).
                continue
            key = prefix + tuple(fact['module']) + (fact['name'],)
            if key in namespace:
                ambiguous.add(key)
                unknown.add('AMBIGUOUS_MODULE')
                continue
            if fact['inline']:
                namespace[key] = path
                continue
            directory = base.joinpath(*fact['module'])
            candidates = [str(directory/(fact['name']+'.rs')),
                          str(directory/fact['name']/'mod.rs')]
            matches = [p for p in candidates if p in files]
            if len(matches) != 1:
                unknown.add('AMBIGUOUS_MODULE' if matches else 'UNRESOLVED_MODULE')
                ambiguous.add(key)
                continue
            target = matches[0]
            if target not in facts or facts[target]['status'] != 'PARSED':
                unknown.add('UNRESOLVED_MODULE_PARSE')
                ambiguous.add(key)
                continue
            if target in contexts:
                ambiguous.add(key)
                ambiguous.add(contexts[target])
                unknown.add('MODULE_CONTEXT_AMBIGUOUS')
                continue
            namespace[key] = target
            contexts[target] = key
            queue.append(target)
            edges.add((path,target,'literal_mod'))
    # If a namespace prefix is ambiguous, never use the first observed path.
    # This is intentionally conservative even for unrelated descendants.
    if ambiguous:
        uncertain_files = {p for key,p in namespace.items()
                           if any(key[:len(a)] == a for a in ambiguous)}
        edges = {edge for edge in edges if edge[0] not in uncertain_files and edge[1] not in uncertain_files}
    if set(facts)-set(contexts):
        unknown.add('UNMAPPED_RUST_FILE')
    for path, prefix in contexts.items():
        if any(prefix[:len(a)] == a for a in ambiguous):
            continue
        for fact in facts[path]['imports']:
            if fact['conditional'] or fact['absolute']:
                unknown.add('EXTERNAL_OR_UNRESOLVED_IMPORT')
                continue
            pieces = list(fact['path'])
            start = prefix + tuple(fact['module'])
            if pieces and pieces[0] == 'crate':
                start = ()
                pieces.pop(0)
            elif pieces and pieces[0] == 'self':
                pieces.pop(0)
            elif pieces and pieces[0] == 'super':
                while pieces and pieces[0] == 'super' and start:
                    start = start[:-1]
                    pieces.pop(0)
                if pieces and pieces[0] == 'super':
                    unknown.add('EXTERNAL_OR_UNRESOLVED_IMPORT')
                    continue
            else:
                unknown.add('EXTERNAL_OR_UNRESOLVED_IMPORT')
                continue
            if any(start[:len(a)] == a for a in ambiguous):
                unknown.add('EXTERNAL_OR_UNRESOLVED_IMPORT')
                continue
            # A literal prefixed import may name an item after its module. Use
            # the longest *known* module prefix only; never infer bare aliases.
            if len(pieces) > 1 and pieces[-1] == 'self':
                pieces.pop()
            full = start + tuple(pieces)
            if any(full[:len(a)] == a for a in ambiguous):
                unknown.add('EXTERNAL_OR_UNRESOLVED_IMPORT')
                continue
            target = next((namespace[full[:n]] for n in range(len(full),len(start),-1)
                           if full[:n] in namespace), None)
            if target is None:
                unknown.add('EXTERNAL_OR_UNRESOLVED_IMPORT')
                continue
            if target != path:
                edges.add((path,target,'prefixed_use_module_hint'))
    return [{'source':a,'target':b,'basis':c} for a,b,c in sorted(edges)],unknown


def _empty(paths, status, unknown):
    return {'status':status, 'parser':None, 'files':[], 'edges':[],
            'indexed_file_count':len(paths), 'unknowns':sorted(set(_UNKNOWN)|set(unknown)),
            'execution_authority':False}


def _rust(project):
    paths = sorted(p for p in project.files if p.endswith('.rs'))
    if not paths:
        return _empty(paths,'NO_FILES',())
    binary = _binary()
    if binary is None:
        return _empty(paths,'NOT_TESTED',('PARSER_UNAVAILABLE',))
    if len(paths) > _MAX_FILES or sum(len(project.files[p]) for p in paths) > _MAX_TOTAL:
        return _empty(paths,'NOT_TESTED',('ANALYSIS_BUDGET_EXCEEDED',))
    facts, records = {}, []
    unknown = set(_UNKNOWN)
    deadline = time.monotonic() + _ANALYSIS_SECONDS
    for path in paths:
        source = project.files[path]
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            unknown.add('ANALYSIS_TIME_BUDGET_EXCEEDED')
            value = None
        else:
            try:
                value = _parse(source, min(3, remaining))
            except (OSError, ValueError, TypeError, UnicodeError, RecursionError, subprocess.TimeoutExpired):
                value = None
        if value is None:
            unknown.add('PARSER_FAILED')
            records.append({'path':path,'source_sha256':digest(source),'status':'NOT_TESTED'})
        else:
            facts[path] = value
            unknown.update(value['unknowns'])
            records.append({'path':path,'source_sha256':digest(source),
                            'status':value['status'],'facts':value})
    if _binary() != binary:
        return _empty(paths,'NOT_TESTED',('PARSER_IDENTITY_CHANGED',))
    edges, unresolved = _resolve(project.files, facts)
    unknown.update(unresolved)
    row = {'status':'PARSED_WITH_UNKNOWNS' if any(v['status']=='PARSED' for v in facts.values()) else 'NOT_TESTED',
           'parser':{'version':_RUST_VERSION,'sha256':binary,'protocol':'blusil-rust-ast/v1'},
           'files':records,'edges':edges,'indexed_file_count':len(paths),
           'unknowns':sorted(unknown),'execution_authority':False}
    if len(canonical(row)) > _MAX_REPORT:
        return _empty(paths,'NOT_TESTED',('ANALYSIS_OUTPUT_BUDGET_EXCEEDED',))
    return row


def analyze(project, *, languages='all'):
    """Return optional language facts, separate from the Python execution graph."""
    if languages not in ('all','rust','typescript'):
        raise ValueError('choose rust, typescript or all')
    result = {}
    if languages in ('all','rust'):
        result['rust'] = _rust(project)
    if languages in ('all','typescript'):
        paths = sorted(p for p in project.files if p.endswith(('.ts','.tsx')))
        # No configured, independently verified TypeScript AST provider. Node's
        # type-stripping or syntax check alone is not an AST dependency parser.
        result['typescript'] = _empty(paths,'NOT_TESTED' if paths else 'NO_FILES',
                                      ('PARSER_UNAVAILABLE',) if paths else ())
    body = {'schema':'blusil-static-languages/v1','snapshot_sha256':project.snapshot_sha256,
            'languages':result,'dependency_basis':'bounded static AST facts; incomplete; never execution authority',
            'execution_authority':False}
    return body | {'report_sha256':digest(canonical(body))}
