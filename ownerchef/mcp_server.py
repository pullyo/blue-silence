"""First-party local MCP server for actual offline text computations."""
import hashlib
import json
import sys

MODERN='2026-07-28'
LEGACY='2025-11-25'
META='io.modelcontextprotocol/'
INFO={'name':'blusil-local-text','version':'0.1.0'}
TOOLS=[{'name':n,'description':d,'inputSchema':{'type':'object','properties':{'text':{'type':'string','maxLength':4096}},'required':['text'],'additionalProperties':False}} for n,d in [('text.sha256','Calculate SHA-256 of UTF-8 text'),('text.stats','Count characters, words and UTF-8 bytes')]]

def main():
    for line in sys.stdin.buffer:
        if len(line)>32768:
            return 2
        try:
            req=json.loads(line); method=req['method']; params=req.get('params',{}); rid=req.get('id')
            if rid is None:
                continue
            modern=params.get('_meta',{}).get(META+'protocolVersion')==MODERN
            meta={'_meta':{META+'serverInfo':INFO}} if modern else {}
            cache={'resultType':'complete','ttlMs':0,'cacheScope':'private'} if modern else {}
            if method=='initialize':
                result={'protocolVersion':LEGACY,'capabilities':{'tools':{}},'serverInfo':INFO}
            elif method=='server/discover' and modern:
                result={'supportedVersions':[MODERN,LEGACY],'capabilities':{'tools':{}}}|cache|meta
            elif method=='tools/list':
                result={'tools':TOOLS}|cache|meta
            elif method=='tools/call':
                args=params['arguments']; name=params['name']; text=args.get('text')
                if set(args)!={'text'} or not isinstance(text,str) or len(text.encode('utf-8'))>4096 or name not in {t['name'] for t in TOOLS}:
                    raise ValueError('invalid tool arguments')
                raw=text.encode('utf-8')
                data={'sha256':hashlib.sha256(raw).hexdigest()} if name=='text.sha256' else {'characters':len(text),'words':len(text.split()),'utf8_bytes':len(raw)}
                result={'content':[{'type':'text','text':json.dumps(data)}],'structuredContent':data,'isError':False}|({'resultType':'complete'} if modern else {})|meta
            else:
                raise ValueError('unsupported method')
            response={'jsonrpc':'2.0','id':rid,'result':result}
        except (ValueError,TypeError,KeyError):
            response={'jsonrpc':'2.0','id':locals().get('rid'),'error':{'code':-32602,'message':'Invalid request'}}
        print(json.dumps(response,ensure_ascii=False),flush=True)
    return 0

if __name__=='__main__':
    raise SystemExit(main())
