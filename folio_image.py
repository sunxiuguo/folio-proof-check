"""Read-only, explicitly paired source PNG / PDF image-object color semantics audit."""
from __future__ import annotations
import argparse
import hashlib
import io
import json
import math
import re
from pathlib import Path
import struct
import zlib

from PIL import Image, ImageCms
from pypdf import PdfReader
from pypdf.generic import ContentStream, DecodedStreamObject, IndirectObject, NameObject, StreamObject, NumberObject, FloatObject, BooleanObject, DictionaryObject

MAX_PDF = 50 * 1024 * 1024
MAX_PNG = 16 * 1024 * 1024
MAX_ICC = 1024 * 1024
MAX_PIXELS = 1_000_000
MAX_PAGES = 120
MAX_CONTENT = 64 * 1024
MAX_XOBJECTS = 2000
TOLERANCE = 1


class Unverified(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise Unverified(message)


def read_bounded(path, limit):
    path = Path(path)
    require(path.is_file(), "Input must be a regular local file.")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    require(0 < len(data) <= limit, "Input exceeds the size limit or is empty.")
    return data


def dimensions(width, height):
    require(type(width) is int and type(height) is int and width > 0 and height > 0
            and width * height <= MAX_PIXELS, "Invalid dimensions or pixel limit exceeded.")
    return width, height


def obj(value):
    return value.get_object() if isinstance(value, IndirectObject) else value


def pdf_name(value, expected):
    return isinstance(value, NameObject) and value == expected


def default_rgb_range(value):
    value = obj(value)
    return isinstance(value, list) and len(value) == 6 and all(isinstance(v, (NumberObject, FloatObject)) for v in value) and value == [0,1,0,1,0,1]


def raw_stream(stream, limit):
    """Bound raw and decoded bytes; pinned pypdf exposes raw stream data as _data."""
    require(isinstance(stream, StreamObject), "Expected an explicit PDF stream.")
    require(not any(key in stream for key in ("/DecodeParms", "/F", "/FFilter", "/FDecodeParms")),
            "Stream predictors or external file streams are unsupported.")
    raw = stream._data
    require(isinstance(raw, bytes) and len(raw) <= MAX_PDF, "Invalid or oversized encoded stream.")
    filters = obj(stream.get("/Filter"))
    if filters is None:
        require(len(raw) <= limit, "Decoded stream exceeds its limit.")
        return raw
    require(pdf_name(filters, "/FlateDecode") or (isinstance(filters, list) and len(filters) == 1 and pdf_name(filters[0], "/FlateDecode")),
            "Only unfiltered or simple lossless Flate streams are supported.")
    decoder = zlib.decompressobj()
    decoded = decoder.decompress(raw, limit + 1)
    require(len(decoded) <= limit and decoder.eof and not decoder.unconsumed_tail and not decoder.unused_data,
            "Incomplete, trailing or oversized Flate data.")
    return decoded


def profile(data):
    require(isinstance(data, bytes) and 128 <= len(data) <= MAX_ICC,
            "An explicit bounded ICC profile is required.")
    require(struct.unpack_from(">I", data)[0] == len(data) and data[36:40] == b"acsp"
            and data[16:20] == b"RGB " and data[8] in (2,4)
            and data[12:16] in (b"scnr",b"mntr",b"prtr",b"spac")
            and data[20:24] in (b"XYZ ",b"Lab "), "Expected a complete RGB ICC v2/v4 input-capable profile.")
    result = ImageCms.ImageCmsProfile(io.BytesIO(data))
    require(ImageCms.isIntentSupported(result, ImageCms.Intent.RELATIVE_COLORIMETRIC,
                                       ImageCms.Direction.INPUT) == 1,
            "ICC profile does not support an explicit relative-colorimetric input transform.")
    return result


def source_png(data):
    require(len(data) >= 33 and data[:8] == b"\x89PNG\r\n\x1a\n" and data[8:16] == b"\0\0\0\rIHDR",
            "Source must be a PNG with a valid IHDR.")
    width, height, depth, kind = struct.unpack_from(">IIBB", data, 16)
    size = dimensions(width, height)
    require(depth == 8 and kind == 2, "Source PNG must contain 8-bit RGB samples without alpha.")
    # Fail closed on duplicate/conflicting declarations and trailing PNG bytes.
    position, chunks, profiles = 8, 0, 0
    while position+12 <= len(data):
        length, chunk = struct.unpack_from(">I4s", data, position)
        position += 12 + length
        chunks += 1
        require(position <= len(data) and chunks <= 2000, "Malformed or excessive PNG chunks.")
        require(all(65 <= c <= 90 or 97 <= c <= 122 for c in chunk) and 65 <= chunk[2] <= 90,
                "Malformed PNG chunk type.")
        require(not (65 <= chunk[0] <= 90) or chunk in (b"IHDR", b"PLTE", b"IDAT", b"IEND"),
                "Unknown critical PNG chunk.")
        require(chunk != b"IHDR" or chunks == 1, "Duplicate PNG header.")
        require(chunk not in (b"sRGB", b"tRNS", b"acTL"), "Conflicting, transparent or animated PNG declarations.")
        # PNG 3rd edition cICP has priority over iCCP. HDR mastering and
        # light-level declarations are outside our SDR transform scope.
        require(chunk not in (b"cICP", b"mDCv", b"cLLi"), "PNG cICP or HDR color declarations are unsupported.")
        profiles += chunk == b"iCCP"
        if chunk == b"IEND":
            require(length == 0 and position == len(data) and profiles == 1,
                    "Expected exactly one ICC declaration and no trailing PNG bytes.")
            break
    else:
        raise Unverified("Missing complete PNG end marker.")
    with Image.open(io.BytesIO(data)) as check:
        check.verify()
    with Image.open(io.BytesIO(data)) as image:
        require(image.format == "PNG" and image.mode == "RGB" and image.size == size
                and not getattr(image, "is_animated", False) and "transparency" not in image.info
                and "srgb" not in image.info,
                "Animated, transparent or conflicting PNG color declarations are unsupported.")
        icc = image.info.get("icc_profile")
        profile(icc)
        return image.copy(), icc


def target_xobject(reader, page_no, name):
    require(not reader.is_encrypted and reader.pdf_header == "%PDF-1.7", "Only unencrypted PDF 1.7 is supported.")
    root = reader.trailer["/Root"]
    require(not any(k in root for k in ("/OutputIntents", "/OCProperties", "/Version")),
            "Catalog output intent, optional content or version override is unsupported.")
    require(1 <= len(reader.pages) <= MAX_PAGES and 1 <= page_no <= len(reader.pages),
            "Invalid physical page or page limit exceeded.")
    page = reader.pages[page_no-1]
    require(not any(k in page for k in ("/Group", "/OutputIntents", "/Annots")),
            "Page transparency, output intent or annotations are unsupported.")
    media_raw = obj(page.get("/MediaBox"))
    crop_raw = obj(page.get("/CropBox", media_raw))
    require(all(isinstance(box, list) and len(box) == 4 and all(isinstance(v, (NumberObject, FloatObject)) for v in box)
                for box in (media_raw, crop_raw)), "Page boxes must contain four PDF numeric coordinates.")
    rotation = obj(page.get("/Rotate", NumberObject(0)))
    unit = obj(page.get("/UserUnit", NumberObject(1)))
    require(isinstance(rotation, NumberObject) and isinstance(unit, (NumberObject, FloatObject)),
            "Malformed page rotation or user unit.")
    bounds = [float(v) for v in media_raw]
    crop = [float(v) for v in crop_raw]
    require(all(math.isfinite(v) for v in bounds+crop) and bounds == crop and bounds[:2] == [0,0]
            and bounds[2] > 0 and bounds[3] > 0 and rotation == 0 and unit == 1,
            "Cropped, shifted, rotated or scaled page coordinates are unsupported.")
    resources = obj(page.get("/Resources")) or {}
    xobjects = obj(resources.get("/XObject")) or {}
    require(name in xobjects, "The specified XObject name is not in the selected page resources.")
    reference = xobjects.raw_get(NameObject(name))
    require(isinstance(reference, IndirectObject), "An indirect standalone image XObject is required.")
    key = (reference.idnum, reference.generation)
    references = total = 0
    for candidate_page in reader.pages:
        res = obj(candidate_page.get("/Resources")) or {}
        mapping = obj(res.get("/XObject")) or {}
        total += len(mapping)
        require(total <= MAX_XOBJECTS, "PDF XObject resource limit exceeded.")
        for resource_name in mapping:
            item = mapping.raw_get(resource_name)
            require(pdf_name(obj(item).get("/Subtype"), "/Image"), "Form or other nested XObjects are unsupported.")
            if isinstance(item, IndirectObject) and (item.idnum, item.generation) == key:
                references += 1
    require(references == 1, "The specified image object is reused or aliased in page resources.")
    contents = obj(page.get("/Contents"))
    require(isinstance(contents, StreamObject), "One explicit page content stream is required.")
    bounded = DecodedStreamObject()
    content_bytes = raw_stream(contents, MAX_CONTENT)
    bounded.set_data(content_bytes)
    operations = ContentStream(bounded, reader).operations
    require(len(operations) <= 64, "Page content exceeds the supported operation count.")
    # ContentStream's dictionary parsing can collapse duplicate keys even when
    # PdfReader is strict. Accept only the exact literal Span/MCID marker form.
    # Compare the parsed MCIDs to this raw lexical list and reject any leftover
    # dictionaries; comments/encoded keys inside markers are outside this scope.
    marked = any(operator in (b"BDC", b"EMC") for _, operator in operations)
    mcid_tokens = []
    if marked:
        pattern = rb"/Span[\x00\t\n\f\r ]*<<[\x00\t\n\f\r ]*/MCID[\x00\t\n\f\r ]+([0-9]{1,10})[\x00\t\n\f\r ]*>>[\x00\t\n\f\r ]*BDC"
        mcid_tokens = [int(m.group(1)) for m in re.finditer(pattern, content_bytes)]
        remainder = re.sub(pattern, b"", content_bytes)
        require(b"<<" not in remainder and b">>" not in remainder
                and len(mcid_tokens) == sum(op == b"BDC" for _, op in operations),
                "Unsupported or malformed marked-content dictionary.")
    stack, draws, rectangles = [], set(), []
    identity = (1, 1, 0, 0)
    matrix = identity
    active_span = None
    seen_mcids = set()
    for operands, operator in operations:
        if operator == b"BDC":
            require(active_span is None and not stack and matrix == identity and len(operands) == 2
                    and pdf_name(operands[0], "/Span") and type(operands[1]) is DictionaryObject
                    and len(operands[1]) == 1 and NameObject("/MCID") in operands[1],
                    "Only non-nested inline Span/MCID image markers are supported.")
            mcid = operands[1].raw_get(NameObject("/MCID"))
            require(isinstance(mcid, NumberObject) and 0 <= mcid <= 2147483647 and mcid not in seen_mcids
                    and len(seen_mcids) < len(mcid_tokens) and mcid == mcid_tokens[len(seen_mcids)],
                    "Malformed, duplicate or ambiguous marked-content ID.")
            seen_mcids.add(mcid)
            active_span = len(draws)
        elif operator == b"EMC":
            require(not operands and active_span is not None and not stack and matrix == identity
                    and len(draws) == active_span + 1,
                    "Expected one image within a balanced Span/MCID marker.")
            active_span = None
        elif operator == b"q" and not operands:
            stack.append(matrix)
        elif operator == b"Q" and not operands:
            require(stack, "Unbalanced graphics state.")
            matrix = stack.pop()
        elif operator == b"cm" and len(operands) == 6 and all(isinstance(v, (NumberObject, FloatObject)) for v in operands):
            values = [float(v) for v in operands]
            xscale, shear1, shear2, yscale, x, y = values
            require(matrix == identity and all(math.isfinite(v) for v in values)
                    and shear1 == shear2 == 0 and xscale > 0 and yscale > 0,
                    "Composed, rotated, reflected or sheared image transforms are unsupported.")
            matrix = xscale, yscale, x, y
        elif operator == b"ri" and len(operands) == 1 and pdf_name(operands[0], "/RelativeColorimetric"):
            pass  # PDF's default intent is RelativeColorimetric; only this override is accepted.
        elif operator == b"Do" and len(operands) == 1 and isinstance(operands[0], NameObject) and operands[0] in xobjects:
            resource_name = operands[0]
            item = xobjects.raw_get(resource_name)
            require(isinstance(item, IndirectObject), "Each standalone image must be indirect.")
            item_key = (item.idnum, item.generation)
            require(item_key not in draws, "Repeated or aliased image drawing is unsupported.")
            draws.add(item_key)
            xscale, yscale, x, y = matrix
            require(x >= 0 and y >= 0 and x+xscale <= bounds[2] and y+yscale <= bounds[3],
                    "Image placement crosses the page boundary.")
            rect = (x, y, x+xscale, y+yscale)
            require(not any(rect[0] < r[2] and rect[2] > r[0] and rect[1] < r[3] and rect[3] > r[1]
                            for r in rectangles), "Overlapping standalone image placements are unsupported.")
            rectangles.append(rect)
        else:
            raise Unverified("Only standalone image drawing is supported; no inline images, forms, or other paint operations.")
    require(not stack and active_span is None and key in draws,
            "Expected exactly one drawing of the specified image, with balanced graphics state and markers.")
    image = obj(reference)
    require(pdf_name(image.get("/Subtype"), "/Image") and not any(k in image for k in
            ("/Mask", "/SMask", "/ImageMask", "/Matte", "/Alternates", "/OC", "/SMaskInData", "/OPI")),
            "Masks, transparency, alternates or optional image content are unsupported.")
    interpolate = image.get("/Interpolate", BooleanObject(False))
    require(isinstance(interpolate, BooleanObject) and interpolate.value is False,
            "Image interpolation or malformed interpolation flag is unsupported.")
    require(pdf_name(image.get("/Intent", NameObject("/RelativeColorimetric")), "/RelativeColorimetric"),
            "Only the default or explicit relative-colorimetric rendering intent is supported.")
    require(isinstance(image.get("/BitsPerComponent"), NumberObject) and image.get("/BitsPerComponent") == 8, "Only 8-bit RGB PDF image samples are supported.")
    width, height = image.get("/Width"), image.get("/Height")
    # pypdf NumberObject subclasses int, unlike BoolObject or FloatObject.
    require(isinstance(width, NumberObject) and isinstance(height, NumberObject), "Image dimensions must be integers.")
    size = dimensions(int(width), int(height))
    require("/Decode" not in image or default_rgb_range(image["/Decode"]),
            "Non-default image Decode is unsupported.")
    color = obj(image.get("/ColorSpace"))
    require(isinstance(color, list) and len(color) == 2 and pdf_name(color[0], "/ICCBased"),
            "An explicit ICCBased RGB color space is required.")
    icc_stream = obj(color[1])
    require(isinstance(icc_stream, StreamObject) and isinstance(icc_stream.get("/N"), NumberObject) and icc_stream.get("/N") == 3
            and pdf_name(icc_stream.get("/Alternate", NameObject("/DeviceRGB")), "/DeviceRGB")
            and ("/Range" not in icc_stream or default_rgb_range(icc_stream["/Range"])),
            "Unsupported ICCBased component count, alternate or range.")
    icc = raw_stream(icc_stream, MAX_ICC)
    profile(icc)
    pixels = raw_stream(image, size[0]*size[1]*3)
    require(len(pixels) == size[0]*size[1]*3, "Decoded pixel data length does not match RGB8 dimensions.")
    return Image.frombytes("RGB", size, pixels), icc


def normalize(image, icc):
    return ImageCms.profileToProfile(image, profile(icc), ImageCms.createProfile("sRGB"),
                                     renderingIntent=ImageCms.Intent.RELATIVE_COLORIMETRIC,
                                     outputMode="RGB").tobytes()


def audit(pdf, source, page, name):
    require(isinstance(page, int) and page >= 1 and isinstance(name, str) and name.startswith("/")
            and 1 < len(name) <= 128 and not any(c.isspace() for c in name),
            "Specify a physical page and exact slash-prefixed resource name.")
    pdf_data, png_data = read_bounded(pdf, MAX_PDF), read_bounded(source, MAX_PNG)
    source_img, source_icc = source_png(png_data)
    target_img, target_icc = target_xobject(PdfReader(io.BytesIO(pdf_data), strict=True), page, name)
    require(source_img.size == target_img.size, "Source and PDF image dimensions differ.")
    a, b = normalize(source_img, source_icc), normalize(target_img, target_icc)
    max_delta = mismatches = 0
    for index in range(0, len(a), 3):
        delta = max(abs(a[index+j]-b[index+j]) for j in range(3))
        max_delta = max(max_delta, delta)
        mismatches += delta > TOLERANCE
    digest = lambda data: hashlib.sha256(data).hexdigest()
    return {"status": "REVIEW" if mismatches else "MATCH", "physical_page": page, "xobject": name,
            "pdf_sha256": digest(pdf_data), "source_png_sha256": digest(png_data),
            "source_icc_sha256": digest(source_icc), "pdf_icc_sha256": digest(target_icc),
            "width": source_img.width, "height": source_img.height,
            "comparison": "intrinsic RGB8 samples normalized to sRGB, relative colorimetric",
            "tolerance_8bit_channel": TOLERANCE, "max_channel_delta": max_delta,
            "pixels_over_tolerance": mismatches, "total_pixels": source_img.width*source_img.height,
            "limitations": "Explicit object pairing; not page appearance, press colorimetry, PDF/X, or print approval."}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", help="Trusted PDF 1.7 proof file")
    parser.add_argument("--source", required=True, help="Trusted source RGB8 PNG with explicit ICC profile")
    parser.add_argument("--page", required=True, type=int, help="Physical 1-based PDF page")
    parser.add_argument("--xobject", required=True, help="Exact standalone page resource name, e.g. /Im0")
    args = parser.parse_args(argv)
    try:
        report = audit(args.pdf, args.source, args.page, args.xobject)
    except Unverified as exc:
        report = {"status": "UNVERIFIED", "reason": str(exc)}
    except Exception as exc:
        report = {"status": "UNVERIFIED", "reason": f"Input decoding/color transform failed ({type(exc).__name__})."}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return {"MATCH": 0, "REVIEW": 1, "UNVERIFIED": 2}[report["status"]]
