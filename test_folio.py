import base64, hashlib, io, json, pathlib, subprocess, sys, tempfile, unittest

from pypdf import PdfReader, PdfWriter
from reportlab.pdfgen.canvas import Canvas

import folio

TITLE_ROWS=[("Introduction","1","intro"),("Methods","2","methods"),("Results","3","results")]

def make_fixture(path, *, stale_locator=False, stale_link=False, stale_bookmark=False,
                 wrong_footer=False, duplicate_heading=False, unsupported_row=False,
                 no_labels=False, duplicate_labels=False, no_links=False, no_bookmarks=False,
                 escaped=False, rotate=False, hidden_heading=False, low_row=False, joined_leaders=False):
    raw=path.with_suffix(".raw.pdf")
    c=Canvas(str(raw),pagesize=(612,792))
    c.setFont("Helvetica-Bold",24)
    c.drawString(70,720,"Contents")
    for k,(title,number,target) in enumerate(TITLE_ROWS):
        y=68 if k==2 and low_row else 646-k*34
        if k==1 and stale_locator:number="3"
        if k==1 and stale_link:target="results"
        if k==1 and escaped:title="<script>alert(1)</script>"
        c.setFont("Helvetica",14)
        if joined_leaders:
            c.drawString(72,y,title+"."*52+number)
        else:
            c.drawString(72,y,title)
            c.drawRightString(539,y,number)
        if not no_links:c.linkRect("",target,(68,y-4,544,y+15),relative=0,thickness=0)
    if unsupported_row:c.drawString(72,515,"Long wrapping entry without folio")
    c.setFont("Helvetica",10)
    c.drawCentredString(306,35,"i")
    c.showPage()
    c.setFont("Helvetica",18);c.drawString(72,720,"Preface")
    c.setFont("Helvetica",10);c.drawCentredString(306,35,"ii")
    c.showPage()
    for j,(title,num,key) in enumerate(TITLE_ROWS):
        c.bookmarkPage(key)
        c.setFont("Helvetica-Bold",23)
        if j==1 and escaped:title="<script>alert(1)</script>"
        c.drawString(72,715,title)
        if j==1 and hidden_heading:
            c.setFillColorRGB(1,1,1);c.rect(65,700,200,45,stroke=0,fill=1);c.setFillColorRGB(0,0,0)
        if j==2 and duplicate_heading:
            c.drawString(72,620,"Methods")
        c.setFont("Helvetica",11);c.drawString(72,680,"Original synthetic body copy for review.")
        c.drawCentredString(306,35,("9" if j==1 and wrong_footer else num))
        c.showPage()
    c.save()
    writer=PdfWriter(clone_from=str(raw))
    if not no_labels:
        writer.set_page_label(0,1,"/r",start=1)
        writer.set_page_label(2,4,"/D",start=1)
        if duplicate_labels: writer.set_page_label(3,3,"/D",start=1)
    if not no_bookmarks:
        for j,(title,num,key) in enumerate(TITLE_ROWS):
            if j==1 and escaped:title="<script>alert(1)</script>"
            writer.add_outline_item(title,4 if j==1 and stale_bookmark else 2+j)
    if rotate:writer.pages[2].rotate(90)
    with path.open("wb") as f:writer.write(f)
    raw.unlink()
    return path

class TestReview(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=pathlib.Path(self.tmp.name)
    def audit(self,**kwargs):
        path=make_fixture(self.root/"review.pdf",**kwargs)
        return folio.review(path,[1],"labels",check_footer=True,expect_links=True,expect_bookmarks=True)
    def test_clean_all_four_checks(self):
        r=self.audit()
        self.assertEqual((r["status"],r["matched_count"],r["review_count"]),("MATCH_REQUIRES_VISUAL",3,0),r)
        self.assertEqual([x["expected_physical_pages"] for x in r["rows"]],[[3],[4],[5]])
        self.assertEqual([x["link_pages"] for x in r["rows"]],[[3],[4],[5]])
        self.assertEqual([x["bookmark_pages"] for x in r["rows"]],[[3],[4],[5]])
        self.assertTrue(all(x["footer_text_matches"] for x in r["rows"]))
    def test_stale_printed_folio(self):
        r=self.audit(stale_locator=True)
        row=r["rows"][1]
        self.assertEqual((r["status"],r["matched_count"],r["review_count"]),("REVIEW",2,1),r)
        self.assertEqual((row["expected_physical_pages"],row["heading_candidate_pages"],row["candidate_labels"]),([5],[4],["2"]))
        self.assertIn("exact title does not occur on printed-locator page",row["issues"])
    def test_stale_link_only(self):
        r=self.audit(stale_link=True)
        row=r["rows"][1]
        self.assertEqual(row["status"],"REVIEW")
        self.assertEqual(row["link_pages"],[5])
        self.assertIn("link target disagrees with printed locator",row["issues"])
    def test_stale_bookmark_only(self):
        row=self.audit(stale_bookmark=True)["rows"][1]
        self.assertEqual(row["status"],"REVIEW")
        self.assertEqual(row["bookmark_pages"],[5])
        self.assertIn("bookmark destination disagrees with printed locator or is ambiguous",row["issues"])
    def test_wrong_visible_footer_despite_metadata(self):
        row=self.audit(wrong_footer=True)["rows"][1]
        self.assertEqual(row["status"],"REVIEW")
        self.assertIs(row["footer_text_matches"],False)
    def test_repeated_title_not_certified(self):
        row=self.audit(duplicate_heading=True)["rows"][1]
        self.assertEqual(row["heading_candidate_pages"],[4,5])
        self.assertIn("title occurs on multiple pages; confirm actual heading",row["issues"])
    def test_unparsed_row_not_silent(self):
        r=self.audit(unsupported_row=True)
        self.assertEqual(r["status"],"REVIEW")
        self.assertTrue(any("wrapping" in x["text"] for x in r["unparsed_contents_lines"]))
    def test_explicit_numbering_no_page_labels(self):
        path=make_fixture(self.root/"review.pdf",no_labels=True)
        with self.assertRaises(folio.Unsupported):
            folio.review(path,[1],"labels")
        r=folio.review(path,[1],"body",first_body_page=3,check_footer=True,expect_links=True,expect_bookmarks=True)
        self.assertEqual(r["status"],"REVIEW")  # Roman contents footer cannot be resolved from body-start fallback.
        self.assertEqual(r["matched_count"],3)
        self.assertTrue(any(x["text"]=="i" for x in r["unparsed_contents_lines"]))
    def test_duplicate_labels_review(self):
        r=self.audit(duplicate_labels=True)
        self.assertEqual(r["status"],"REVIEW")
        self.assertTrue(any("duplicate page label" in i for row in r["rows"] for i in row["issues"]))
    def test_missing_required_navigation_controls(self):
        r=self.audit(no_links=True,no_bookmarks=True)
        self.assertEqual(r["review_count"],3)
        self.assertTrue(all("expected internal link is missing" in x["issues"] and "exact-title bookmark is missing" in x["issues"] for x in r["rows"]))
    def test_navigation_optional_for_print(self):
        path=make_fixture(self.root/"review.pdf",no_links=True,no_bookmarks=True)
        r=folio.review(path,[1],"labels",check_footer=True)
        self.assertEqual(r["status"],"MATCH_REQUIRES_VISUAL")
    def test_html_escaping(self):
        report=self.audit(escaped=True)
        document=folio.html_report(report)
        self.assertNotIn("<script>",document)
        self.assertTrue("&lt;script&gt;" in document,document)
    def test_rotated_geometry_refused(self):
        path=make_fixture(self.root/"review.pdf",rotate=True)
        with self.assertRaisesRegex(folio.Unsupported,"geometry"):
            folio.review(path,[1],"labels")

    def test_native_contiguous_dot_leaders(self):
        r=self.audit(joined_leaders=True)
        self.assertEqual(r["matched_count"],3,r)
        self.assertEqual(r["unparsed_contents_lines"],[])
    def test_low_contents_row_not_silently_excluded(self):
        r=self.audit(low_row=True)
        self.assertEqual(r["matched_count"],3)
        self.assertEqual(len(r["rows"]),3)
        self.assertEqual(r["rows"][2]["title"],"Results")
    def test_visual_strips_pin_actual_physical_pages(self):
        from PIL import Image
        path=make_fixture(self.root/"review.pdf",stale_locator=True)
        r=folio.review(path,[1],"labels",check_footer=True,expect_links=True,expect_bookmarks=True,visuals=True)
        self.assertEqual(r["visual_evidence"]["omitted_rows"],0)
        row=r["visual_evidence"]["rows"][1]
        self.assertEqual([i["physical_page"] for i in row["images"]],[1,5,5,4])
        for im in row["images"]:
            raw=base64.b64decode(im["png_base64"])
            self.assertEqual(hashlib.sha256(raw).hexdigest(),im["sha256"])
            with Image.open(io.BytesIO(raw)) as png:
                png.verify()
        out=folio.html_report(r)
        self.assertIn("Actual rendered proof strips",out)
        self.assertIn("data:image/png;base64,",out)
    def test_visual_blank_hidden_heading_requires_review(self):
        path=make_fixture(self.root/"review.pdf",hidden_heading=True)
        r=folio.review(path,[1],"labels",check_footer=True,expect_links=True,expect_bookmarks=True,visuals=True)
        self.assertEqual(r["status"],"REVIEW")
        self.assertIn("native proof strip nearly uniform; text may not be visible",r["rows"][1]["issues"])
        self.assertEqual((r["matched_count"],r["review_count"]),(2,1))
    def test_html_omitted_proof_evidence_has_overall_review(self):
        from unittest.mock import patch
        path=make_fixture(self.root/"review.pdf")
        with patch.object(folio,"MAX_VISUAL_ROWS",1):
            report=folio.review(path,[1],"labels",check_footer=True,visuals=True)
        self.assertEqual(report["status"],"REVIEW")
        self.assertEqual(report["visual_evidence"]["omitted_rows"],2)
        document=folio.html_report(report)
        self.assertIn("<strong>Overall: Needs review · 2 rows lack complete proof strips</strong>",document)
    def test_cli_exit_codes_and_exact_immutable_input(self):
        clean=make_fixture(self.root/"clean.pdf")
        stale=make_fixture(self.root/"stale.pdf",stale_locator=True)
        source_hash=hashlib.sha256(stale.read_bytes()).hexdigest()
        base=[sys.executable,str(pathlib.Path(folio.__file__)),"--contents","1","--numbering","labels","--check-footer","--expect-links","--expect-bookmarks"]
        for path,expected in ((clean,0),(stale,1),(self.root/"absent.pdf",2)):
            proc=subprocess.run(base+[str(path)],capture_output=True,text=True)
            self.assertEqual(proc.returncode,expected,proc.stderr)
            if expected!=2:
                payload=json.loads(proc.stdout)
                self.assertEqual(payload["input_sha256"],hashlib.sha256(path.read_bytes()).hexdigest())
        self.assertEqual(hashlib.sha256(stale.read_bytes()).hexdigest(),source_hash)

if __name__=="__main__":unittest.main(verbosity=2)
