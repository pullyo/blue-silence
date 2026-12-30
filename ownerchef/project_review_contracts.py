"""Exact minimal contract prefixes from already approved bounded worker packets."""
import ast
from .real_document import digest

MAX_CONTRACT=2048
MAX_TOTAL=4096


def extract(packets):
    from . import project_sol as sol
    if not 1<=len(packets)<=2:
        raise ValueError('REVIEW_CONTRACT_COUNT')
    result=[]
    for path,packet in sorted(packets.items()):
        sol._check_packet(packet)
        data=sol._decode(packet)
        scope=data.get('scope')
        source=data.get('source')
        if (data.get('path')!=path or type(scope) is not dict or type(source) is not str
            or scope['first']!=scope['definition_first'] or scope['last']!=scope['definition_last']
            or digest(source.encode())!=scope['sha256']):
            raise ValueError('REVIEW_CONTRACT_SCOPE')
        raw=source.encode()
        try:
            nodes=ast.parse(source).body
            if (len(nodes)!=1 or not isinstance(nodes[0],(ast.FunctionDef,ast.AsyncFunctionDef))
                or nodes[0].name!=scope['name'] or nodes[0].lineno!=1
                or nodes[0].col_offset!=0 or ast.get_docstring(nodes[0],clean=False) is None):
                raise ValueError('REVIEW_CONTRACT_DOCSTRING')
            doc=nodes[0].body[0]
            stop=sum(len(line) for line in raw.splitlines(keepends=True)[:doc.end_lineno-1])+doc.end_col_offset
            prefix=raw[:stop].decode()
        except (SyntaxError,ValueError,RecursionError,AttributeError,IndexError) as exc:
            raise ValueError('REVIEW_CONTRACT_DOCSTRING') from exc
        if not 0<len(prefix.encode())<=MAX_CONTRACT:
            raise ValueError('REVIEW_CONTRACT_SIZE')
        sol._scan(prefix)
        result.append({'path':path,'function':scope['name'],'contract':prefix,
                       'contract_sha256':digest(prefix.encode()),
                       'worker_input_sha256':digest(packet)})
    if sum(len(c['contract'].encode()) for c in result)>MAX_TOTAL:
        raise ValueError('REVIEW_CONTRACT_SIZE')
    return result


def verify_shape(contracts,cards):
    from . import project_sol as sol
    if type(contracts) is not list or len(contracts)!=len(cards):
        raise ValueError('REVIEW_CONTRACT_BINDING')
    for c,card in zip(contracts,cards,strict=True):
        if (type(c) is not dict or set(c)!={'path','function','contract','contract_sha256','worker_input_sha256'}
            or c['path']!=card['path'] or c['worker_input_sha256']!=card['input_sha256']
            or type(c['function']) is not str or not c['function'].isidentifier()
            or type(c['contract']) is not str or not 0<len(c['contract'].encode())<=MAX_CONTRACT
            or digest(c['contract'].encode())!=c['contract_sha256']):
            raise ValueError('REVIEW_CONTRACT_BINDING')
        sol._scan(c['contract'])
    if sum(len(c['contract'].encode()) for c in contracts)>MAX_TOTAL:
        raise ValueError('REVIEW_CONTRACT_SIZE')
