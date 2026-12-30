# Folio Proof Check

**An experimental offline contents-page reviewer for final PDF proofs.** A late reflow can make a printed table of contents stale while every link still opens a valid page. Folio extracts a selected contents page, compares its printed locators with page numbering and exact title candidates, checks available navigation metadata, and builds a self-contained visual review report. It only reads the PDF; it never repairs, rewrites, uploads, or follows links in it.

## Quick demo

Use Python 3.12+, a locally installed trusted Poppler `pdftotext` executable, and the pinned dependencies.

```sh
python -m venv .venv
# activate the environment for your platform
python -m pip install -r requirements-test.txt
python demo.py demo-output
```

The demo creates three original synthetic PDFs with corresponding JSON and HTML reports in a **new** directory. Open `demo-output/stale.html` in your browser with no service or account. It shows that “Methods” prints locator 3, which displays “Results”; the exact “Methods” title candidate is on physical page 4 with logical label 2. Native rendered strips let the reviewer see the difference directly.

For the independent native Writer example, install LibreOffice using a trusted distribution, then run `python native_writer_demo.py writer-demo-output`. It generates an original DOCX, exports it through LibreOffice, and verifies the resulting four-page PDF, including a stale in-range locator. The optional example creates an isolated LibreOffice profile inside its output directory; it is not part of the source or deliverable. The standard suite is `PYTHONDONTWRITEBYTECODE=1 python test_folio.py`.

## Proof workflow

1. Work locally with a **trusted, non-sensitive proof copy**. Identify the physical (1-based) pages that contain the printed section list, and verify how the printed page numbers map to physical pages.
2. Run the reviewer on the supported text-based proof. For example, if physical pages 2 and 3 contain the TOC, and the PDF has explicit logical page labels:

```sh
python folio.py final-draft.pdf --contents 2,3 --numbering labels \
  --check-footer --expect-links --expect-bookmarks \
  --visuals --format html > separate-proof-report.html
```

Choose `--numbering physical` only if the printed locator is the 1-based physical page. For plain decimal body numbering, `--numbering body --first-body-page 5` maps printed page 1 to physical page 5. The body-start page must be outside the selected contents pages; layouts where printed page 1 is itself a contents page are not currently supported. Unknown front-matter lines remain available for manual review. The footer, internal-link and exact-title-bookmark checks are opt-in because print-only editions may have no electronic navigation or printed folio on chapter openers. Available link/bookmark destinations are still compared even when not required.
3. Open the HTML report locally. Review every **Needs review** row, open the image strips to inspect original printed text and candidate pages, and check every **Text match · visual check** row and all unparsed lines. A text match is never a final approval. Repeated titles, alias headings, unsupported annotations, nonmatching footer text, ambiguous page labels, and missing optional required controls remain visible.
4. Fix the source publication in its original authoring tool; re-export and rerun the same numbering assumptions. Compare report input SHA-256 values to bind each report to its exact edition. Never redirect the report over the input PDF.

For structured review, omit `--format html` to output JSON. Exit 0 means no discrepancy surfaced in the supported checks (**human visual review remains required**), 1 means the reviewer flagged issues or unparsed/omitted evidence, and 2 means the input or extraction is unsupported. Reports with image strips contain actual document text and pixels; keep them private.

## Boundaries

The proof is an original technical prototype, not a production-grade untrusted-PDF sandbox. It reads only regular, text-based, unencrypted PDFs up to 50 MiB and 300 physical pages. Explicit contents pages, one-row-per-title layout, simple contiguous or separated dot leaders/right-aligned locators, and ordinary unrotated/unshifted/uncropped page geometry are supported. Wrapped or multi-column TOCs, title aliases, repeated or overlapping text, missing numbering labels, image-only/OCR pages, unusual fonts/encodings and unsupported link destinations require review; false matches and misses remain possible. Page-level navigation checks do **not** validate exact intra-page targets or fit coordinates. No proof of printing, PDF/A, PDF/UA, regulatory compliance, arbitrary PDF security, or accessibility is implied. Native render strips are bounded (120 rows, 18 MiB encoded image source before base64, 12M pixels per page render); blank-stripe detection is only a conservative heuristic and does not recognize every occluded or invisible heading. There is no automated semantic image verification.

The generated report is static HTML with no remote assets, external links, or scripts; it uses a restrictive Content Security Policy. The local PDF engines and current trusted runtime still must be kept patched. Do not upload confidential client files or use this experimental implementation as a replacement for professional verification.

## License and packaging

Original project source: MIT. External dependencies are separately installed, under their own licenses and notices. Poppler is used as an external CLI, not linked or distributed in this project. pypdf (BSD-3-Clause), pypdfium2 (BSD-3-Clause, Apache-2.0 and bundled dependency licenses), and Pillow (MIT-CMU for the tested distribution) provide runtime libraries; ReportLab (BSD) and python-docx (MIT) are synthetic test/demo dependencies. LibreOffice is an optional separately installed test tool. No fonts, model weights, proprietary program components, third-party sample PDFs, package binaries, or browser are bundled.
