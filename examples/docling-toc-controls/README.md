# Synthetic Docling TOC evaluation controls

A small, original, rights-clear set for evaluating the proposed `document_index` → TOC-entry step in [docling-core #1153](https://github.com/docling-project/docling-core/issues/1153). These are **native DoclingDocument inputs and independent expected ground truth**, not PDFs, a proposed resolver, a claim about Docling's converter, or a representative corpus. The original requester [confirmed](https://github.com/docling-project/docling-core/issues/1153#issuecomment-8306210587) that a stale printed-locator control would be useful and relevant.

| Fixture | Expected behavior |
| --- | --- |
| stale-in-range | Three entries; Methods prints page 4 but its actual heading is on page 3. Target accuracy must not be conflated with title/page extraction accuracy. |
| wrapped-title | Two TOC entries, one spans grid rows 0 and 1. |
| two-columns | Six entries, down the left printed column then the right, rather than row-major interleaving. |
| duplicate-heading | Four entries; the two Summary headings have different physical pages and distinct refs. |
| menu-negative | Refuse a mislabelled menu with leaders and increasing integer prices all within the four-page document range. |

Every case includes `*.docling.json` (native schema 1.13.0, with table cells/boxes, heading refs, pages and provenance) and a separate `*.expected.json` with the oracle. Printed decimal locators map 1:1 to physical pages by explicit synthetic construction; this mapping is deliberately stated in the oracle rather than inventing a page-label field. `locator_disagrees` records inconsistency, not a prescribed implementation status.

## Reproduce

Use an isolated Python 3.12 environment and an official PyPI distribution of `docling-core==2.110.0`. The dependency hash lock records the exact environment resolved for the Linux/Python 3.12 run. You can also consume the committed JSON directly without running Python.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install --only-binary=:all: --require-hashes -r requirements-lock.txt
python generate_controls.py new-fixtures > actual-validation.json
```

The generator creates a **new** directory, checks five original documents with the official native models, saves and reloads each one using the native API with local images disabled, verifies all 15 target references, levels, page numbers and grid row indices, verifies rectangular grid and table cell geometry, and asserts equality of native roundtrip dictionaries. The recorded run is in `validation.json`. There are 4 entry-producing cases with 15 entries, and 1 negative control. No resolver implementation or metrics from a resolver have been run. The expected entry order, true targets, and refusal outcomes are authored ground truth, not an assertion that an inference method has succeeded.

For evaluation, score extracted (title, printed_page) separately from target_ref and level, and count accepted negative tables. Do not use expected data as resolver input. This is a starting control suite only; actual PDFs, conversion/model errors, language coverage, multi-page stitching and other real-layout variation require separate licensed, verified evidence.

AI-assisted, original fictional data; no third-party PDFs, no real student or customer content, no network fetching by the generator. The source and synthetic fixtures follow the repository's MIT license.
