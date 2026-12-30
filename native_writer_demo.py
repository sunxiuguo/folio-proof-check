"""Optional live native-export fixture. Requires python-docx and LibreOffice."""
import argparse
import hashlib
import pathlib
import subprocess
import sys
import json
from docx import Document
from docx.enum.text import WD_TAB_ALIGNMENT,WD_TAB_LEADER
from docx.shared import Inches

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("new_path")
    out=pathlib.Path(parser.parse_args().new_path).resolve()
    out.mkdir(exist_ok=False,parents=False)
    d=Document();d.add_heading("Contents",level=0)
    for title,folio in (("Introduction","2"),("Methods","4"),("Results","4")):
        para=d.add_paragraph()
        para.paragraph_format.tab_stops.add_tab_stop(Inches(5.6),WD_TAB_ALIGNMENT.RIGHT,WD_TAB_LEADER.DOTS)
        para.add_run(title+"\t"+folio)
    for title in ("Introduction","Methods","Results"):
        d.add_page_break();d.add_heading(title,level=1);d.add_paragraph("Original synthetic content for native export.")
    source=out/"writer-proof.docx";d.save(source)
    profile=(out/"lo-profile").as_uri()
    subprocess.run(["soffice",f"-env:UserInstallation={profile}","--headless","--convert-to","pdf",
                    "--outdir",str(out),str(source)],check=True,timeout=90)
    path=out/"writer-proof.pdf"
    digest=hashlib.sha256(path.read_bytes()).hexdigest()
    args=[sys.executable,str(pathlib.Path(__file__).with_name("folio.py")),str(path),
          "--contents","1","--numbering","physical","--visuals"]
    for kind in ("json","html"):
        result=subprocess.run(args+["--format",kind],capture_output=True,check=False,timeout=60)
        if result.returncode!=1:raise RuntimeError(result.stderr.decode(errors="replace") or "expected REVIEW")
        (out/("writer-proof."+kind)).write_bytes(result.stdout)
    report=json.loads((out/"writer-proof.json").read_text())
    assert not report["unparsed_contents_lines"],report["unparsed_contents_lines"]
    assert (report["matched_count"],report["review_count"])==(2,1)
    found=report["rows"][1]
    assert found["title"]=="Methods" and found["expected_physical_pages"]==[4] and found["heading_candidate_pages"]==[3],found
    assert hashlib.sha256(path.read_bytes()).hexdigest()==digest
    print("Native Writer proof: 2 text matches, 1 stale locator; input SHA-256",digest)

if __name__=="__main__":main()
