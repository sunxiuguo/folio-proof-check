#!/usr/bin/env python3
"""Offline, read-only review of supported, text-based PDF contents pages."""
from __future__ import annotations
import argparse
import base64
import collections
import dataclasses
import hashlib
import html
import json
import math
import pathlib
import re
import subprocess
import sys
import unicodedata
import xml.etree.ElementTree as ET

from pypdf import PdfReader
from pypdf.generic import ArrayObject, IndirectObject, NameObject

MAX_BYTES = 50 * 1024 * 1024
MAX_PAGES = 300
MAX_XML = 80 * 1024 * 1024
MAX_VISUAL_ROWS = 120
MAX_VISUAL_BYTES = 18 * 1024 * 1024

class Unsupported(ValueError):
    pass

def norm(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())

def local(tag):
    return tag.rsplit("}", 1)[-1]

@dataclasses.dataclass(frozen=True)
class Word:
    text: str
    left: float
    top: float
    right: float
    bottom: float

@dataclasses.dataclass
class Line:
    words: list[Word]

    @property
    def top(self):
        return min(w.top for w in self.words)

    @property
    def bottom(self):
        return max(w.bottom for w in self.words)

    @property
    def left(self):
        return min(w.left for w in self.words)

    @property
    def right(self):
        return max(w.right for w in self.words)

    @property
    def text(self):
        return " ".join(w.text for w in self.words)

    @property
    def middle(self):
        return (self.top + self.bottom) / 2

@dataclasses.dataclass
class Sheet:
    width: float
    height: float
    lines: list[Line]

    def body_lines(self):
        return [line for line in self.lines if line.top >= 0.04*self.height and line.bottom <= 0.88*self.height]

    def footer_lines(self):
        return [line for line in self.lines if line.top >= 0.88*self.height]


def extract_native(data):
    # Read the input PDF via a native text engine; no URL requests, no JavaScript.
    try:
        result = subprocess.run(["pdftotext", "-bbox-layout", "-enc", "UTF-8", "-", "-"], input=data,
                                capture_output=True, timeout=45, check=False)
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        raise Unsupported("Poppler pdftotext is missing or timed out") from exc
    if result.returncode or not result.stdout or len(result.stdout) > MAX_XML:
        raise Unsupported("Native extraction failed or exceeds the extraction limit")
    try:
        root = ET.fromstring(result.stdout)
    except ET.ParseError as exc:
        raise Unsupported("Malformed native extraction") from exc
    sheets = []
    for element in root.iter():
        if local(element.tag) != "page":
            continue
        width, height = float(element.attrib["width"]), float(element.attrib["height"])
        if not all(math.isfinite(v) and v>0 for v in (width,height)):
            raise Unsupported("Invalid PDF page size")
        rows = []
        for line in element.iter():
            if local(line.tag) != "line":
                continue
            words=[]
            for w in line:
                if local(w.tag)!="word" or not (w.text or "").strip():
                    continue
                coords=[float(w.attrib[k]) for k in ("xMin","yMin","xMax","yMax")]
                if not all(math.isfinite(v) for v in coords):
                    raise Unsupported("Invalid word geometry")
                words.append(Word(w.text,*coords))
            if words:
                rows.append(Line(sorted(words,key=lambda w:w.left)))
        # Poppler can place a right-aligned folio in a separate block; merge only
        # near-identical baselines with disjoint horizontal extents. Single-column
        # selected contents pages are the supported geometry; columns need review.
        merged=[]
        for line in sorted(rows,key=lambda line:(line.middle,line.left)):
            if merged and abs(merged[-1].middle-line.middle)<=2 and (
                line.left>=merged[-1].right-0.25 or merged[-1].left>=line.right-0.25):
                merged[-1]=Line(sorted(merged[-1].words+line.words,key=lambda w:w.left))
            else:
                merged.append(line)
        sheets.append(Sheet(width,height,merged))
    return sheets

LOCATOR = re.compile(r"^(?:[1-9][0-9]{0,5}|[ivxlcdmIVXLCDM]{1,12}|[A-Z]-[1-9][0-9]{0,4})$")
LEADER = re.compile(r"(?:[.·…]\s*){2,}$")
JOINED_ROW = re.compile(r"^(.+?)(?:[.·…]\s*){2,}("+LOCATOR.pattern[1:-1]+r")$")
EMBEDDED_LOCATOR = re.compile(r"(?:[.·…]\s*){2,}"+LOCATOR.pattern[1:-1]+r"(?=\s+\S)")
HEADER = {"contents","table of contents","continued","contents continued","table of contents continued"}

def parse_contents(sheet,footer_label):
    rows, unknown=[], []
    for line in sheet.lines:
        text=line.text.strip()
        if line.top>=sheet.height*.88 and footer_label is not None and norm(text)==norm(footer_label):
            continue
        if norm(text).strip(":") in HEADER: 
            continue
        words=line.words
        if EMBEDDED_LOCATOR.search(text):
            unknown.append("[possible multiple entries on one line] "+text)
            continue
        joined=JOINED_ROW.fullmatch(text)
        if joined:
            title_text=joined.group(1).rstrip()
            if title_text:
                rows.append((title_text,joined.group(2),line))
                continue
        if len(words)<2 or not LOCATOR.fullmatch(words[-1].text):
            unknown.append(text)
            continue
        if any(LOCATOR.fullmatch(words[k].text)
               and words[k].left-words[k-1].right>=12
               and words[k+1].left-words[k].right>=12
               for k in range(1,len(words)-1)):
            unknown.append("[possible multi-column line] "+text)
            continue
        title_text=" ".join(w.text for w in words[:-1]).rstrip()
        leader=LEADER.search(title_text)
        gap=words[-1].left-words[-2].right
        if leader:
            title_text=title_text[:leader.start()].rstrip()
        elif gap<12:
            unknown.append(text)
            continue
        if not title_text:
            unknown.append(text)
            continue
        rows.append((title_text,words[-1].text,line))
    return rows, unknown

def ref_key(obj):
    if isinstance(obj,IndirectObject):
        return obj.idnum,obj.generation
    ref=getattr(obj,"indirect_reference",None)
    return (ref.idnum,ref.generation) if ref is not None else None

def deref(obj):
    return obj.get_object() if hasattr(obj,"get_object") else obj

def page_geometry_ok(p,s):
    media=list(map(float,p.mediabox)); crop=list(map(float,p.cropbox))
    return (int(p.get("/Rotate",0))%360==0 and media[:2]==[0,0] and crop==media
            and abs(media[2]-s.width)<.1 and abs(media[3]-s.height)<.1)

def destination_page(dest,reader,refs):
    dest=deref(dest)
    if isinstance(dest,ArrayObject):
        if not dest:
            return None
        return refs.get(ref_key(dest[0]))
    if isinstance(dest,(str,NameObject)):
        key=str(dest)
        named=reader.named_destinations
        target=named.get(key) or named.get(key.lstrip("/"))
        if target is not None:
            try:
                n=reader.get_destination_page_number(target)
                return n+1 if isinstance(n,int) and 0<=n<len(reader.pages) else None
            except Exception:
                return None
    return None

def linked_targets(reader,page,line,sheet,refs):
    targets=[]; unsupported=0
    for annot_ref in reader.pages[page-1].get("/Annots",[]) or []:
        ann=deref(annot_ref)
        if ann.get("/Subtype")!="/Link": continue
        rect=ann.get("/Rect")
        if not rect or len(rect)!=4:
            unsupported+=1; continue
        x0,y0,x1,y1=map(float,rect)
        left,right=min(x0,x1),max(x0,x1)
        top,bottom=sheet.height-max(y0,y1),sheet.height-min(y0,y1)
        if right<line.left or left>line.right or bottom<line.top or top>line.bottom:
            continue
        if ann.get("/A") and ann.get("/Dest"): 
            unsupported+=1;continue
        if ann.get("/A"):
            action=deref(ann["/A"])
            if action.get("/S")!="/GoTo" or action.get("/Next"):
                unsupported+=1;continue
            dest=action.get("/D")
        else: dest=ann.get("/Dest")
        target=destination_page(dest,reader,refs) if dest is not None else None
        if target is None: unsupported+=1
        else: targets.append(target)
    return sorted(set(targets)),unsupported

def bookmark_index(reader):
    index=collections.defaultdict(list)
    def walk(entries):
        for e in entries:
            if isinstance(e,list):
                walk(e); continue
            title=getattr(e,"title",None)
            if not title: continue
            try:
                n=reader.get_destination_page_number(e)
                page=n+1 if isinstance(n,int) and 0<=n<len(reader.pages) else None
            except Exception:
                page=None
            index[norm(title)].append(page)
    walk(reader.outline)
    return index

def review(pdf,contents,numbering,first_body_page=None,check_footer=False,expect_links=False,expect_bookmarks=False,visuals=False):
    path=pathlib.Path(pdf)
    if not path.is_file() or path.stat().st_size>MAX_BYTES:
        raise Unsupported("Select an existing PDF no larger than 50 MiB")
    data=path.read_bytes()
    digest=hashlib.sha256(data).hexdigest()
    import io
    reader=PdfReader(io.BytesIO(data),strict=True)
    if reader.is_encrypted:
        raise Unsupported("Encrypted inputs are not supported")
    n=len(reader.pages)
    if n>MAX_PAGES or n<1:
        raise Unsupported("Supported documents have 1–300 pages")
    if not contents or min(contents)<1 or max(contents)>n:
        raise Unsupported("Contents pages must be valid, 1-based physical pages")
    toc=set(contents)
    if numbering=="labels":
        if "/PageLabels" not in reader.trailer["/Root"]:
            raise Unsupported("No explicit PDF page labels; choose physical numbering or a verified body start")
        labels=list(reader.page_labels)
    elif numbering=="body":
        if first_body_page is None or first_body_page not in range(1,n+1) or first_body_page in toc:
            raise Unsupported("Supply a valid physical first-body-page outside the contents")
        labels=[str(i-first_body_page+1) if i>=first_body_page else None for i in range(1,n+1)]
    elif numbering=="physical":
        labels=[str(i) for i in range(1,n+1)]
    else:
        raise Unsupported("Numbering must be selected explicitly")
    if any(label is not None and not isinstance(label,str) for label in labels) or len(labels)!=n:
        raise Unsupported("Unsupported page labels")
    sheets=extract_native(data)
    if len(sheets)!=n or not all(page_geometry_ok(p,s) for p,s in zip(reader.pages,sheets)):
        raise Unsupported("Native page geometry mismatch; rotated/cropped/origin-shifted pages require manual review")
    refs={ref_key(p):i for i,p in enumerate(reader.pages,1) if ref_key(p) is not None}
    try:
        bookmarks=bookmark_index(reader)
        bookmark_error=False
    except Exception:
        bookmarks={}; bookmark_error=True
    page_index=collections.defaultdict(list)
    actual=collections.defaultdict(list)
    for i,(label,sheet) in enumerate(zip(labels,sheets),1):
        if i in toc: continue
        if label is not None: page_index[norm(label)].append(i)
        for ln in sheet.body_lines():
            k=norm(ln.text)
            if k and i not in actual[k]: actual[k].append(i)
    rows=[]; unparsed=[]
    for i in sorted(toc):
        parsed,unknown=parse_contents(sheets[i-1],labels[i-1])
        unparsed.extend({"contents_page":i,"text":t} for t in unknown)
        # An empty contents page may be image-only or unsupported.
        if not parsed: unparsed.append({"contents_page":i,"text":"[No supported contents entries extracted]"})
        for title,folio,line in parsed:
            issues=[]
            target_pages=page_index[norm(folio)]
            matches=actual[norm(title)]
            intended=target_pages[0] if len(target_pages)==1 else None
            if len(target_pages)==0: issues.append("printed locator has no page under selected numbering")
            elif len(target_pages)>1: issues.append("duplicate page label; confirm manually")
            elif intended not in matches: issues.append("exact title does not occur on printed-locator page")
            if not matches: issues.append("heading not found as a separate text line")
            elif len(matches)>1: issues.append("title occurs on multiple pages; confirm actual heading")
            footer=None
            if check_footer and intended is not None:
                footer=any(norm(ln.text)==norm(folio) for ln in sheets[intended-1].footer_lines())
                if not footer: issues.append("printed locator not confirmed by a standalone footer text line")
            links,bad=linked_targets(reader,i,line,sheets[i-1],refs)
            if bad: issues.append("unresolved or unsupported intersecting link annotation")
            if expect_links and not links: issues.append("expected internal link is missing")
            if links and (len(links)!=1 or intended is None or links[0]!=intended):
                issues.append("link target disagrees with printed locator")
            bm=bookmarks.get(norm(title),[])
            if bookmark_error: issues.append("bookmarks could not be read")
            if expect_bookmarks and not bm: issues.append("exact-title bookmark is missing")
            if bm and (len(bm)!=1 or intended is None or bm[0]!=intended): issues.append("bookmark destination disagrees with printed locator or is ambiguous")
            rows.append({"contents_page":i,"title":title,"printed_locator":folio,
                         "source_rect":[line.left,line.top,line.right,line.bottom],
                         "expected_physical_pages":target_pages,"heading_candidate_pages":matches,
                         "candidate_labels":[labels[p-1] for p in matches],
                         "link_pages":links,"bookmark_pages":bm,"footer_text_matches":footer,
                         "status":"REVIEW" if issues else "MATCH_REQUIRES_VISUAL",
                         "issues":issues})
    counts=collections.Counter(row["status"] for row in rows)
    result={"schema":1,"input_sha256":digest,"physical_pages":n,
            "numbering":numbering,"contents_pages":sorted(toc),
            "check_footer":check_footer,"expect_links":expect_links,"expect_bookmarks":expect_bookmarks,
            "status":"REVIEW" if unparsed or counts["REVIEW"] or not rows else "MATCH_REQUIRES_VISUAL",
            "matched_count":counts["MATCH_REQUIRES_VISUAL"],"review_count":counts["REVIEW"],
            "unparsed_contents_lines":unparsed,"rows":rows,
            "limitations":"Text-layer and metadata review only; a match always requires visual confirmation. Page-level link/bookmark target observations do not validate destination coordinates or view. Visually confirm every heading and printed folio, including hidden/occluded text, typographic hierarchy, wrapping, multiple columns, title aliases, and all unparsed lines. Never certify print or accessibility from this result."}


    if visuals:
        result["visual_evidence"] = render_visual_evidence(data,sheets,rows)
        for visual in result["visual_evidence"]["rows"]:
            row=rows[visual["row_index"]]
            if any(im["near_uniform"] and im["label"] in ("Printed contents entry","Exact title text location on expected page","Alternate title candidate") for im in visual["images"]):
                row["status"]="REVIEW"
                row["issues"].append("native proof strip nearly uniform; text may not be visible")
        if result["visual_evidence"]["omitted_rows"] or any(x["status"]=="REVIEW" for x in rows):
            result["status"]="REVIEW"
        result["matched_count"]=sum(x["status"]=="MATCH_REQUIRES_VISUAL" for x in rows)
        result["review_count"]=sum(x["status"]=="REVIEW" for x in rows)
    return result

def render_visual_evidence(data,sheets,rows):
    """Actual rendered PDF strips, not repainted text. Bounded and local."""
    import io
    import pypdfium2 as pdfium
    doc=pdfium.PdfDocument(data)
    scale=1.3
    images=collections.OrderedDict()
    rows_out=[]
    total=0
    def crop(page,rect,label):
        nonlocal total
        if page not in images:
            native=doc[page-1]
            try:
                if native.get_width()*native.get_height()*scale*scale > 12_000_000:
                    raise Unsupported("Page too large for safe visual evidence")
                bitmap=native.render(scale=scale)
                try:
                    images[page]=bitmap.to_pil().copy()
                finally:bitmap.close()
                if len(images)>3:
                    _,old=images.popitem(last=False);old.close()
            finally:native.close()
        image=images[page]
        x0,y0,x1,y1=rect
        box=(max(0,math.floor(x0*scale)),max(0,math.floor(y0*scale)),
             min(image.width,math.ceil(x1*scale)),min(image.height,math.ceil(y1*scale)))
        if box[2]<=box[0] or box[3]<=box[1]:
            raise Unsupported("Invalid evidence crop geometry")
        clipped=image.crop(box)
        try:
            clipped.thumbnail((1000,300))
            low,high=clipped.convert("L").getextrema()
            near_uniform=(high-low)<=8
            stream=io.BytesIO();clipped.save(stream,format="PNG",optimize=True)
            raw=stream.getvalue()
        finally:clipped.close()
        if total+len(raw)>MAX_VISUAL_BYTES:
            raise Unsupported("Visual evidence exceeds report size limit")
        total+=len(raw)
        return {"physical_page":page,"label":label,"sha256":hashlib.sha256(raw).hexdigest(),
                "png_base64":base64.b64encode(raw).decode("ascii"),"near_uniform":near_uniform}
    try:
        for idx,row in enumerate(rows[:MAX_VISUAL_ROWS]):
            source=row["contents_page"]
            sheet=sheets[source-1]
            x0,y0,x1,y1=row["source_rect"]
            set_out=[]
            try:
                set_out.append(crop(source,(x0-12,y0-9,x1+12,y1+9),"Printed contents entry"))
                expected=row["expected_physical_pages"]
                if len(expected)==1:
                    page=expected[0];sh=sheets[page-1]
                    lines=[ln for ln in sh.body_lines() if norm(ln.text)==norm(row["title"])]
                    if lines:
                        ln=lines[0]
                        box=(max(0,ln.left-12),ln.top-12,min(sh.width,ln.right+12),ln.bottom+12)
                        label="Exact title text location on expected page"
                    else:
                        box=(0,0,sh.width,sh.height*.28);label="Upper expected page (matching title not found)"
                    set_out.append(crop(page,box,label))
                    set_out.append(crop(page,(0,sh.height*.88,sh.width,sh.height),"Expected page footer"))
                candidates=row["heading_candidate_pages"]
                if len(candidates)==1 and candidates!=expected:
                    page=candidates[0];sh=sheets[page-1]
                    ln=next(ln for ln in sh.body_lines() if norm(ln.text)==norm(row["title"]))
                    set_out.append(crop(page,(ln.left-12,ln.top-12,ln.right+12,ln.bottom+12),"Alternate title candidate"))
                rows_out.append({"row_index":idx,"images":set_out,"error":None})
            except Unsupported as exc:
                rows_out.append({"row_index":idx,"images":set_out,"error":str(exc)})
                break
        omitted_rows=len(rows)-sum(x["error"] is None for x in rows_out)
        return {"rows":rows_out,"omitted_rows":omitted_rows,
                "notice":"These are native-rendered crops of the provided PDF. Inspect them yourself; images are not checked by OCR or a human. They can contain sensitive document text, so keep the report private."}
    finally:
        for image in images.values():image.close()
        doc.close()

def html_report(report):
    e=lambda x:html.escape(str(x))
    title="Folio proof · contents review"
    def state_label(status):
        return "Needs review" if status=="REVIEW" else "Text match · visual check"
    def count_label(n,singular,plural):
        return f"{n} {singular if n==1 else plural}"
    stats=" · ".join([count_label(report["matched_count"],"text match","text matches"),
                      count_label(report["review_count"],"row to review","rows to review"),
                      count_label(len(report["unparsed_contents_lines"]),"unparsed line","unparsed lines")])
    omitted=(report.get("visual_evidence") or {}).get("omitted_rows",0)
    summary_status="Overall: "+state_label(report["status"])
    if omitted:
        summary_status+=" · "+count_label(omitted,"row lacks complete proof strips","rows lack complete proof strips")
    out=["<!doctype html><html lang=en><meta charset=utf-8><meta http-equiv=Content-Security-Policy content=\"default-src 'none'; img-src data:; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'\"><meta name=viewport content='width=device-width,initial-scale=1'><title>"+title+"</title>",
         "<style>body{background:#f8f7f3;color:#1b2727;font:16px/1.5 system-ui;margin:clamp(12px,5vw,64px);max-width:1200px}h1{font-size:clamp(25px,4vw,43px);letter-spacing:-.04em}small{color:#5c6b68}table{border-collapse:collapse;width:100%;background:white}th,td{padding:12px;text-align:left;border-bottom:1px solid #dedfd8;vertical-align:top}th{background:#e2e8de}tr.review td:first-child{color:#9a381b;font-weight:bold} .scroll{overflow-x:auto} code{overflow-wrap:anywhere} .summary{font-size:22px}p.warn{padding:12px;border-left:3px solid #a6672c;background:#f2ebdd} ol{overflow-wrap:anywhere} details{margin:18px 0;padding:14px;background:white;border:1px solid #dedfd8;border-radius:7px} summary{cursor:pointer;font-weight:650} figure{margin:12px 0} figure img{display:block;max-width:100%;height:auto;border:1px solid #dfdfd8} figcaption{font-size:14px;color:#465552}.table-hint{display:none}.scroll:focus{outline:2px solid #6b837b;outline-offset:2px}@media(max-width:640px){.table-hint{display:block;font-size:14px;color:#465552}table{min-width:680px}th,td{padding:9px}}</style>",
         "<h1>"+title+"</h1><small>READ-ONLY · PDF TEXT AND METADATA · NEVER A PRINT CERTIFICATE</small>",
         "<p class=summary><strong>"+e(summary_status)+"</strong><br>"+e(stats)+"</p>",
         "<p class=warn>"+e(report["limitations"])+"</p><p>Input SHA-256: <code>"+e(report["input_sha256"])+"</code></p>",
         "<p class=table-hint>Scroll the table sideways to review all columns. Rendered proof strips appear below.</p><div class=scroll role=region aria-label=\"Scrollable review table\" tabindex=0><table><thead><tr><th>Status</th><th>Contents page &amp; entry</th><th>Printed locator → physical page</th><th>Title candidate pages / labels</th><th>Link / bookmark physical pages</th><th>Review notes</th></tr></thead><tbody>"]
    for row in report["rows"]:
        cell=lambda val:"<td>"+e(val)+"</td>"
        out+=["<tr class="+("review" if row["status"]=="REVIEW" else "match")+">",cell(state_label(row["status"])),cell(str(row["contents_page"])+": "+row["title"]),cell(row["printed_locator"]+" → "+str(row["expected_physical_pages"])),cell(str(row["heading_candidate_pages"])+" / "+str(row["candidate_labels"])),cell(str(row["link_pages"])+" / "+str(row["bookmark_pages"])),cell("; ".join(row["issues"]) or "Exact text evidence; visual review still required"),"</tr>"]
    out+=["</tbody></table></div>"]
    visual=report.get("visual_evidence")
    if visual:
        out+=["<h2>Actual rendered proof strips</h2><p class=warn>"+e(visual["notice"])+"</p>"]
        for record in visual["rows"]:
            row=report["rows"][record["row_index"]]
            out+=["<details"+(" open" if row["status"]=="REVIEW" else "")+"><summary>"+e(row["title"])+" · "+e(state_label(row["status"]))+"</summary>"]
            for im in record["images"]:
                # Data is generated only from native raster output, never PDF HTML/JS.
                out+=["<figure><figcaption>"+e(im["label"])+" — physical page "+e(im["physical_page"])+"</figcaption><img alt='"+e(im["label"])+"' src='data:image/png;base64,"+e(im["png_base64"])+"'></figure>"]
            if record["error"]:out+=["<p class=warn>"+e(record["error"])+"</p>"]
            out+=["</details>"]
        if visual["omitted_rows"]:
            out+=["<p class=warn>"+e(visual["omitted_rows"])+" rows lack complete rendered proof; inspect them manually.</p>"]
    out+=["<h2>Unparsed lines — inspect every item</h2><ol>"]
    out.extend("<li>Page "+e(x["contents_page"])+": "+e(x["text"])+"</li>" for x in report["unparsed_contents_lines"])
    out+=["</ol></html>"]
    return "".join(out)

def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "source-image-audit":
        from folio_image import main as image_main
        return image_main(argv[1:])
    p=argparse.ArgumentParser(description=__doc__, epilog="Optional image check: %(prog)s source-image-audit --help")
    p.add_argument("pdf");p.add_argument("--contents",required=True,help="comma-separated physical page numbers, e.g. 2,3")
    p.add_argument("--numbering",choices=["labels","physical","body"],required=True)
    p.add_argument("--first-body-page",type=int)
    p.add_argument("--check-footer",action="store_true");p.add_argument("--expect-links",action="store_true");p.add_argument("--expect-bookmarks",action="store_true")
    p.add_argument("--format",choices=["json","html"],default="json")
    p.add_argument("--visuals",action="store_true",help="Include bounded native PDF rendering as proof strips; keep report private")
    args=p.parse_args(argv)
    try:
        pages=[int(x) for x in args.contents.split(",")]
        result=review(args.pdf,pages,args.numbering,args.first_body_page,args.check_footer,args.expect_links,args.expect_bookmarks,args.visuals)
    except Exception as exc:
        print("Input or extraction requires manual review: "+str(exc),file=sys.stderr);return 2
    print(json.dumps(result,ensure_ascii=False,indent=2) if args.format=="json" else html_report(result))
    return 1 if result["status"]=="REVIEW" else 0

if __name__=="__main__":
    raise SystemExit(main())
