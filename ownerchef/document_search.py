"""Literal bounded search of plain text in one explicitly selected HWPX.

Search adjacent ordinary text runs in a paragraph, never across table/paragraph
boundaries, and never treat source contents as instructions or write authority.
"""
import unicodedata
from . import real_document as doc

NS = "{http://www.hancom.co.kr/hwpml/2011/paragraph}"
MAX_QUERY_BYTES = 256
MAX_RESULT_BYTES = 8192


def validate_query(query):
    if (not isinstance(query,str) or not query.strip() or
        len(query.encode("utf-8")) > MAX_QUERY_BYTES or
        any(unicodedata.category(c).startswith("C") for c in query)):
        raise ValueError("invalid document search query")


def segments(paragraph):
    """Keep only contiguous plain text runs; breaks/objects split segments."""
    current=[]
    for child in paragraph:
        nodes = child if child.tag == NS+"run" else (child,)
        for node in nodes:
            if node.tag == doc.TEXT and not len(node) and node.text:
                current.append(node.text)
            elif current:
                yield current
                current=[]
    if current:
        yield current


def search(original,args):
    query=args["query"]
    validate_query(query)
    limit=args["limit"]
    if type(limit) is not int or not 1 <= limit <= 20:
        raise ValueError("invalid document search limit")
    _,parts=doc.read_package(original)
    result={"query":query,"source_sha256":doc.digest(original),"matched_segments":0,
            "matches":[],"omitted":0,"text_trust":"untrusted_document",
            "scope":"plain contiguous text within HWPX paragraphs"}
    names=sorted((name for name in parts if doc.SECTION.fullmatch(name)),
                 key=lambda name:(int(name[len("Contents/section"):-4]),name))
    for name in names:
        raw=parts[name]
        for number,paragraph in enumerate(doc.tree(raw).iter(NS+"p"),1):
            for segment,runs in enumerate(segments(paragraph),1):
                text="".join(runs)
                at=text.find(query)
                if at<0:
                    continue
                result["matched_segments"]+=1
                if len(result["matches"])>=limit:
                    continue
                end=at+len(query)
                start=max(0,at-40)
                stop=min(len(text),end+40)
                hit={"section":name,"paragraph":number,"segment":segment,
                     "snippet":text[start:stop],"prefix_omitted":start>0,
                     "suffix_omitted":stop<len(text)}
                # This field is an exact single run, not a promise of a unique
                # replacement. The separately approved edit validates all matches.
                offset=0
                for run in runs:
                    if offset<=at and end<=offset+len(run):
                        if len(run.encode("utf-8"))<=512 and not any(
                            unicodedata.category(c).startswith("C") for c in run
                        ):
                            hit["editable_run"]=run
                        break
                    offset+=len(run)
                trial=result|{"matches":result["matches"]+[hit]}
                # Reserve room for final counts to grow; never trim a match in place.
                if len(doc.canonical(trial))<=MAX_RESULT_BYTES-128:
                    result["matches"].append(hit)
    result["omitted"]=result["matched_segments"]-len(result["matches"])
    if len(doc.canonical(result))>MAX_RESULT_BYTES:
        raise ValueError("document search result too large")
    return result
