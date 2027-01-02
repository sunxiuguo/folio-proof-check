"""Original synthetic DoclingDocument TOC controls; no source PDF, crawl or model."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from docling_core.types.doc import (
    BoundingBox,
    DocItemLabel,
    DoclingDocument,
    ProvenanceItem,
    Size,
    TableCell,
    TableData,
)
from docling_core.types.doc.common.reference import RefItem

WIDTH, HEIGHT = 612, 792


def prov(page: int, box: BoundingBox, text: str = "") -> ProvenanceItem:
    return ProvenanceItem(page_no=page, bbox=box, charspan=(0, len(text)))


def bbox(l: int, t: int, r: int, b: int) -> BoundingBox:
    return BoundingBox(l=l, t=t, r=r, b=b)


def document(name: str, pages: int):
    d = DoclingDocument(name=name)
    for p in range(1, pages + 1):
        d.add_page(p, Size(width=WIDTH, height=HEIGHT))
    # The TOC is inserted first in reading order by the caller.
    return d


def add_index(d: DoclingDocument, grid: list[list[str]], edges: list[tuple[int, int]]):
    cells = [
        TableCell(
            text=v, bbox=bbox(edges[c][0], 90 + r * 18, edges[c][1], 105 + r * 18),
            start_row_offset_idx=r, end_row_offset_idx=r + 1,
            start_col_offset_idx=c, end_col_offset_idx=c + 1,
        )
        for r, row in enumerate(grid)
        for c, v in enumerate(row)
    ]
    return d.add_table(
        TableData(num_rows=len(grid), num_cols=len(edges), table_cells=cells),
        label=DocItemLabel.DOCUMENT_INDEX,
        prov=prov(1, bbox(edges[0][0], 90, edges[-1][1], 105 + (len(grid) - 1) * 18)),
    )


def add_headings(d: DoclingDocument, headings: list[tuple[str, int, int]]):
    out = {}
    for title, page, level in headings:
        h = d.add_heading(title, level=level, prov=prov(page, bbox(48, 50, 550, 74), title))
        out[(title, page)] = h.self_ref
    return out


def make_case(name, grid, edges, headings, entries, notes, negative=False, minimum_pages=1):
    d = document(name, max([minimum_pages] + [p for _, p, _ in headings]))
    table = add_index(d, grid, edges)
    refs = add_headings(d, headings)
    oracle = {
        "schema": 1,
        "case": name,
        "source": "original synthetic native DoclingDocument, not converted PDF",
        "table_ref": table.self_ref,
        "page_numbering": {"kind": "identity", "note": "Printed logical decimal locators map 1:1 to physical pages by fixture construction; not a native PageItem page-label field."},
        "expected": "refuse" if negative else "entries",
        "notes": notes,
        "entries": [],
    }
    for title, printed, page, level, rows, column in entries:
        oracle["entries"].append({
            "title": title, "printed_page": str(printed), "level": level,
            "target_ref": refs[(title, page)], "target_physical_page": page,
            "locator_disagrees": printed != page,
            "grid_rows": rows, "printed_column": column,
        })
    return d, oracle


def cases():
    single = [(48, 450), (475, 560)]
    yield make_case("stale-in-range", [
        ["Introduction", "2"], ["Methods", "4"], ["Results", "4"],
    ], single, [("Introduction", 2, 1), ("Methods", 3, 1), ("Results", 4, 1)], [
        ("Introduction", 2, 2, 1, [0], 0), ("Methods", 4, 3, 1, [1], 0),
        ("Results", 4, 4, 1, [2], 0),
    ], "Printed Methods locator still points inside document, but exact heading is on page 3. Entry correctness and target correctness are separate.")
    yield make_case("wrapped-title", [
        ["Field observations and supervised practice during", ""],
        ["the winter field session", "2"],
        ["Summary", "3"],
    ], single, [("Field observations and supervised practice during the winter field session", 2, 1), ("Summary", 3, 1)], [
        ("Field observations and supervised practice during the winter field session", 2, 2, 1, [0, 1], 0),
        ("Summary", 3, 3, 1, [2], 0),
    ], "Two native grid rows represent one printed entry; upper row has no page number.")
    yield make_case("two-columns", [
        ["North trail", "2", "South trail", "5"],
        ["Forest survey", "3", "River survey", "6"],
        ["Hill notes", "4", "Marsh notes", "7"],
    ], [(48, 235), (240, 275), (330, 515), (520, 560)],
        [("North trail", 2, 1), ("Forest survey", 3, 1), ("Hill notes", 4, 1),
         ("South trail", 5, 1), ("River survey", 6, 1), ("Marsh notes", 7, 1)],
        [("North trail", 2, 2, 1, [0], 0), ("Forest survey", 3, 3, 1, [1], 0), ("Hill notes", 4, 4, 1, [2], 0),
         ("South trail", 5, 5, 1, [0], 1), ("River survey", 6, 6, 1, [1], 1), ("Marsh notes", 7, 7, 1, [2], 1)],
        "Reading order is down left column then down right; row-major yields page sequence 2,5,3,6,4,7.")
    yield make_case("duplicate-heading", [
        ["Part A", "2"], ["Summary", "3"], ["Part B", "4"], ["Summary", "5"],
    ], single, [("Part A", 2, 1), ("Summary", 3, 2), ("Part B", 4, 1), ("Summary", 5, 2)], [
        ("Part A", 2, 2, 1, [0], 0), ("Summary", 3, 3, 2, [1], 0),
        ("Part B", 4, 4, 1, [2], 0), ("Summary", 5, 5, 2, [3], 0),
    ], "The two identical titles require page-aware target resolution. Level oracle comes from fictional document outline.")
    yield make_case("menu-negative", [
        ["Mint tea ............", "2"], ["Berry soda ............", "3"], ["Spiced juice ............", "4"],
    ], single, [("Cafe menu", 1, 1), ("Opening hours", 2, 1), ("Contact details", 3, 1)], [],
        "Food/drink names with dot leaders and increasing integer prices are deliberately mislabelled document_index. No exact heading target; all prices are in range of the four physical pages, so an out-of-range locator is not a shortcut; refuse.",
        negative=True, minimum_pages=4)


def check(d: DoclingDocument, oracle: dict):
    table = RefItem(cref=oracle["table_ref"]).resolve(d)
    assert table.label == DocItemLabel.DOCUMENT_INDEX
    assert len(table.data.grid) == table.data.num_rows
    assert all(len(row) == table.data.num_cols for row in table.data.grid)
    assert all(c.bbox and c.bbox.l < c.bbox.r and c.bbox.t < c.bbox.b for c in table.data.table_cells)
    assert all(c.bbox.l >= 0 and c.bbox.r <= WIDTH and c.bbox.t >= 0 and c.bbox.b <= HEIGHT for c in table.data.table_cells)
    for item in oracle["entries"]:
        target = RefItem(cref=item["target_ref"]).resolve(d)
        assert target.text == item["title"]
        assert target.level == item["level"]
        assert target.prov[0].page_no == item["target_physical_page"]
        assert all(0 <= row < table.data.num_rows for row in item["grid_rows"])
        assert item["locator_disagrees"] == (int(item["printed_page"]) != item["target_physical_page"])
    assert (oracle["expected"] == "refuse") == (len(oracle["entries"]) == 0)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("output", type=Path)
    args = ap.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    summary = []
    for d, oracle in cases():
        check(d, oracle)
        base = args.output / oracle["case"]
        native = base.with_suffix(".docling.json")
        expected = base.with_suffix(".expected.json")
        d.save_as_json(native, sort_keys=True)
        expected.write_text(json.dumps(oracle, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        loaded = DoclingDocument.load_from_json(native, allow_local_images=False)
        assert loaded.export_to_dict() == d.export_to_dict()
        check(loaded, json.loads(expected.read_text()))
        summary.append({"case": oracle["case"], "entries":len(oracle["entries"]), "expected":oracle["expected"],
                        "native_sha256":hashlib.sha256(native.read_bytes()).hexdigest(),
                        "oracle_sha256":hashlib.sha256(expected.read_bytes()).hexdigest()})
    print(json.dumps({"schema":"DoclingDocument", "version":d.version, "actual_cases":len(summary),
                      "native_roundtrip_pass":len(summary), "resolver_tested":False,"cases":summary},indent=2))


if __name__ == "__main__":
    main()
