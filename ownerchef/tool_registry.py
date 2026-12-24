"""Trusted, explicitly registered tool adapters; not a grant of authority.

No dynamic imports, shell execution, or discovery of executable files. Callers
must supply a controller-bound call hash and allowlist. The observation is a
bounded immutable byte buffer, never a path chosen by the model.
"""
from dataclasses import dataclass
from io import BytesIO
import json
from pathlib import Path
import re
from typing import Callable
from zipfile import ZipFile

from . import real_document as doc, document_search, file_tools

MAX_ARGS_BYTES = 16384
MAX_RESULT_BYTES = 8192

@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    properties: dict
    read_only: bool
    handler: Callable
    version: int = 1

    def metadata(self):
        return {'name':self.name,'description':self.description,'version':self.version,
                'read_only':self.read_only,'input_schema':{'type':'object','properties':self.properties,
                'required':list(self.properties),'additionalProperties':False}}

class ToolRegistry:
    def __init__(self):
        self._tools = {}

    def register(self, spec):
        if (not isinstance(spec, ToolSpec) or not re.fullmatch(r'[a-z][a-z0-9_.-]{1,79}',spec.name)
            or spec.name in self._tools or type(spec.read_only) is not bool or not callable(spec.handler)
            or not isinstance(spec.properties,dict) or not type(spec.version) is int or spec.version < 1):
            raise ValueError('invalid or duplicate tool registration')
        # Copy the schema to prevent mutation through a returned descriptor.
        properties=json.loads(doc.canonical(spec.properties))
        for name, rule in properties.items():
            if not isinstance(rule,dict) or rule.get('type') not in {'string','integer'} or set(rule)-{'type','maxLength','minimum','maximum'}:
                raise ValueError('unsupported tool schema')
            if any(type(rule[k]) is not int for k in ('maxLength','minimum','maximum') if k in rule):
                raise ValueError('invalid tool schema bounds')
            if rule.get('maxLength',4096)<0 or rule.get('minimum',-2**53)>rule.get('maximum',2**53):
                raise ValueError('invalid tool schema bounds')
        self._tools[spec.name]=ToolSpec(spec.name,spec.description,properties,spec.read_only,spec.handler,spec.version)

    def _get(self,name):
        if not isinstance(name,str) or name not in self._tools:
            raise ValueError('UNKNOWN_TOOL')
        return self._tools[name]

    def catalog(self):
        return json.loads(doc.canonical([self._tools[k].metadata() for k in sorted(self._tools)]))

    def _validate(self,name,args,observation):
        spec=self._get(name)
        if not isinstance(observation,bytes) or len(observation)>doc.MAX_BYTES:
            raise ValueError('invalid observation')
        if not isinstance(args,dict) or args.keys()!=spec.properties.keys():
            raise ValueError('invalid tool arguments')
        for key,rule in spec.properties.items():
            value=args[key]
            if rule['type']=='string':
                if not isinstance(value,str) or len(value.encode('utf-8'))>rule.get('maxLength',4096):
                    raise ValueError('invalid tool string')
            elif type(value) is not int or not rule.get('minimum',-2**53)<=value<=rule.get('maximum',2**53):
                raise ValueError('invalid tool integer')
        if name == "document.search":
            document_search.validate_query(args["query"])
        if len(doc.canonical(args))>MAX_ARGS_BYTES:
            raise ValueError('tool argument limit exceeded')
        return spec

    def bind(self,name,args,observation):
        spec=self._validate(name,args,observation)
        return doc.digest(doc.canonical({'tool':spec.metadata(),'args':args,'observation_sha256':doc.digest(observation)}))

    def invoke(self,name,args,observation,*,allowed,binding):
        if not isinstance(name,str) or not isinstance(allowed,(set,frozenset)) or name not in allowed:
            raise ValueError('TOOL_SCOPE_DENIED')
        spec=self._validate(name,args,observation)
        if not isinstance(binding,str) or self.bind(name,args,observation)!=binding:
            raise ValueError('TOOL_BINDING_MISMATCH')
        # Copy the arguments so a caller cannot mutate them during execution.
        return spec.handler(observation,json.loads(doc.canonical(args)))


def _inspect(original,args):
    counts=doc.texts(doc.read_package(original)[1])
    result={'text_runs':[],'omitted':len(counts),'text_trust':'untrusted_document'}
    for text,n in counts.items():
        if len(result['text_runs'])>=args['limit']:
            break
        entry={'text':text,'matches':n}
        trial=result|{'text_runs':result['text_runs']+[entry],'omitted':result['omitted']-1}
        if len(doc.canonical(trial))>MAX_RESULT_BYTES:
            break
        result=trial
    return result


def _replace(original,args):
    members,parts=doc.read_package(original)
    updated=doc.edit_parts(parts,doc.replacements([(args['before'],args['after'])]))
    buffer=BytesIO()
    with ZipFile(buffer,'w') as z:
        for member in members:
            z.writestr(member,updated.get(member.filename,parts[member.filename]))
    return buffer.getvalue()


def builtin_registry():
    registry=ToolRegistry()
    registry.register(ToolSpec('document.inspect','Read bounded HWPX text runs',{'limit':{'type':'integer','minimum':1,'maximum':64}},True,_inspect))
    registry.register(ToolSpec('document.search','Find literal text in all plain HWPX body paragraphs, including omitted preview entries; return bounded located excerpts',{'query':{'type':'string','maxLength':document_search.MAX_QUERY_BYTES},'limit':{'type':'integer','minimum':1,'maximum':20}},True,document_search.search))
    registry.register(ToolSpec('document.replace','Propose a whole-text replacement on immutable HWPX bytes',{'before':{'type':'string','maxLength':4096},'after':{'type':'string','maxLength':4096}},False,_replace))
    return registry


def file_registry():
    registry=ToolRegistry()
    registry.register(ToolSpec('file.search','Search literal text in the selected UTF-8 file; return line numbers and bounded excerpts',{'query':{'type':'string','maxLength':256},'limit':{'type':'integer','minimum':1,'maximum':20}},True,file_tools.search))
    registry.register(ToolSpec('file.replace','Replace an exact unique text fragment in a copy of the selected file; no code execution',{'before':{'type':'string','maxLength':4096},'after':{'type':'string','maxLength':4096}},False,file_tools.replace))
    return registry


def configure(parser):
    sub=parser.add_subparsers(dest='tool_action',required=True)
    sub.add_parser('list')
    inspect=sub.add_parser('inspect',help='inspect an explicitly selected HWPX without writing')
    inspect.add_argument('source',type=Path)
    inspect.add_argument('--limit',type=int,default=20)
    search=sub.add_parser('search',help='search one explicitly selected HWPX or UTF-8 file without writing')
    search.add_argument('source',type=Path)
    search.add_argument('query')
    search.add_argument('--limit',type=int,default=5)


def cli(args):
    registry=builtin_registry()
    if args.tool_action=='list':
        return {'tools':registry.catalog()+file_registry().catalog(),'execution_authority':False}
    source=args.source.expanduser().resolve()
    plain=args.tool_action=='search' and source.suffix.lower()!='.hwpx'
    if plain:
        registry=file_registry()
    observation=file_tools.source_bytes(source) if plain else doc.source_bytes(source)
    params={'limit':args.limit}
    name='file.search' if plain else 'document.search' if args.tool_action=='search' else 'document.inspect'
    if args.tool_action=='search':
        params['query']=args.query
    binding=registry.bind(name,params,observation)
    return registry.invoke(name,params,observation,allowed={name},binding=binding)
