"""Synthetic ICC semantic audit and native PDFium render controls."""
import contextlib
import io
import json
from pathlib import Path
import struct
import tempfile
import unittest
import zlib

from PIL import Image, ImageCms
import pypdfium2 as pdfium
from pypdf import PdfWriter
from pypdf.generic import ArrayObject, DecodedStreamObject, DictionaryObject, NameObject, NumberObject, BooleanObject, TextStringObject, FloatObject
from folio_image import audit, Unverified, normalize, raw_stream
from folio import main

N = NameObject
I = NumberObject


class LexicalFloat(FloatObject):
    # Pinned pypdf normally serializes integral floats without a decimal point.
    def myrepr(self):
        return f"{float(self):.1f}"


def icc(linear=False, minor=3):
    # Generate an original profile with LittleCMS via Pillow. Replace its TRC
    # tags with an ICC parametric function type 0, gamma=1, for linear RGB.
    data = bytearray(ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes())
    data[9] = minor << 4
    if linear:
        count = struct.unpack_from(">I", data, 128)[0]
        for i in range(count):
            tag, offset, length = struct.unpack_from(">4sII", data, 132+12*i)
            if tag in (b"rTRC", b"gTRC", b"bTRC"):
                payload = b"para" + b"\0"*8 + struct.pack(">I", 65536)
                data[offset:offset+len(payload)] = payload
                struct.pack_into(">I", data, 132+12*i+8, len(payload))
    return bytes(data)


def build_pdf(path, pixels, color, *, bits=8, decode=None, mask=False,
              repeat=False, alias=False, other_page=False, form=False, intent=None,
              crop=False, clip=False, output_intent=False, flate=True, second=None, overlap=False,
              raw_content=None, malformed_name=None):
    writer = PdfWriter(); writer.pdf_header = "%PDF-1.7"
    page = writer.add_blank_page(36 if second is not None else 16,16)
    image = DecodedStreamObject(); image.set_data(pixels)
    image.update({N("/Type"): N("/XObject"), N("/Subtype"):N("/Image"), N("/Width"):I(16), N("/Height"):I(16), N("/BitsPerComponent"):I(bits)})
    if color is None:
        image[N("/ColorSpace")] = N("/DeviceRGB")
    else:
        stream=DecodedStreamObject(); stream.set_data(color); stream[N("/N")]=I(3)
        image[N("/ColorSpace")] = ArrayObject([N("/ICCBased"),writer._add_object(stream.flate_encode() if flate else stream)])
    if decode is not None: image[N("/Decode")] = ArrayObject([I(i) for i in decode])
    if mask: image[N("/ImageMask")] = BooleanObject(False)
    if intent: image[N("/Intent")] = N(intent)
    if form: image[N("/Subtype")] = N("/Form")
    if malformed_name == "Subtype": image[N("/Subtype")]=TextStringObject("/Image")
    if malformed_name == "Intent": image[N("/Intent")]=TextStringObject("/RelativeColorimetric")
    if malformed_name == "BitsPerComponent": image[N("/BitsPerComponent")]=LexicalFloat(8.0)
    if malformed_name == "Interpolate": image[N("/Interpolate")]=I(0)
    if malformed_name == "Width": image[N("/Width")]=LexicalFloat(16.0)
    if malformed_name == "Height": image[N("/Height")]=LexicalFloat(16.0)
    if malformed_name == "Decode": image[N("/Decode")]=ArrayObject([TextStringObject("0"), I(1),I(0),I(1),I(0),I(1)])
    if malformed_name == "Range": image[N("/ColorSpace")][1].get_object()[N("/Range")]=ArrayObject([TextStringObject("0"), I(1),I(0),I(1),I(0),I(1)])
    if malformed_name == "N": image[N("/ColorSpace")][1].get_object()[N("/N")]=LexicalFloat(3.0)
    if malformed_name == "ColorSpace": image[N("/ColorSpace")][0]=TextStringObject("/ICCBased")
    if malformed_name == "Alternate": stream_ref=image[N("/ColorSpace")][1].get_object(); stream_ref[N("/Alternate")]=TextStringObject("/DeviceRGB")
    encoded=image.flate_encode() if flate else image
    if malformed_name == "Filter": encoded[N("/Filter")]=TextStringObject("/FlateDecode")
    ref=writer._add_object(encoded)
    if second is not None:
        second_image=DecodedStreamObject(); second_image.set_data(pixels)
        second_image.update({N("/Type"):N("/XObject"), N("/Subtype"):N("/Image"), N("/Width"):I(16), N("/Height"):I(16), N("/BitsPerComponent"):I(8)})
        second_icc=DecodedStreamObject(); second_icc.set_data(second); second_icc[N("/N")]=I(3)
        second_image[N("/ColorSpace")]=ArrayObject([N("/ICCBased"),writer._add_object(second_icc)])
        second_ref=writer._add_object(second_image)
    def res(p):
        x=DictionaryObject({N("/Im0"):ref})
        if second is not None: x[N("/Im1")]=second_ref
        if alias: x[N("/Other")]=ref
        p[N("/Resources")]=DictionaryObject({N("/XObject"):x})
        content=DecodedStreamObject(); content.set_data(b"q 16 0 0 16 0 0 cm /Im0 Do " + (b"/Im0 Do " if repeat else b"") + b"Q")
        if clip: content.set_data(b"q 16 0 0 16 1 0 cm /Im0 Do Q")
        if second is not None:
            content.set_data(content.get_data() + (b" q 16 0 0 16 8 0 cm /Im1 Do Q" if overlap else b" q 16 0 0 16 20 0 cm /Im1 Do Q"))
        if raw_content is not None: content.set_data(raw_content)
        p[N("/Contents")]=writer._add_object(content)
    res(page)
    if other_page: res(writer.add_blank_page(16,16))
    if crop: page.cropbox.lower_left=(1,1)
    if malformed_name == "MediaBox": page[N("/MediaBox")]=ArrayObject([I(0), I(0), TextStringObject("16"), I(16)])
    if malformed_name == "CropBox": page[N("/CropBox")]=ArrayObject([I(0), I(0), TextStringObject("16"), I(16)])
    if malformed_name == "Rotate": page[N("/Rotate")]=TextStringObject("0")
    if malformed_name == "UserUnit": page[N("/UserUnit")]=TextStringObject("1")
    if output_intent: writer.root_object[N("/OutputIntents")]=ArrayObject()
    with open(path,"wb") as f: writer.write(f)


class ImageAudit(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup); self.root=Path(tmp.name)
        self.png=self.root/"source.png"; self.pdf=self.root/"proof.pdf"
        self.linear43=icc(True,3); self.linear42=icc(True,2); self.srgb=icc(False,3)
        colors=[(128,128,128),(32,64,128),(64,128,192),(0,0,0),(255,255,255),(8,16,32),(200,20,100),(16,200,80)]
        self.image=Image.new("RGB",(16,16)); self.image.putdata([colors[x//2] for y in range(16) for x in range(16)])
        self.image.save(self.png,icc_profile=self.linear43)
        self.raw=self.image.tobytes(); self.converted=normalize(self.image,self.linear43)

    def check(self,color,pixels,**kw):
        build_pdf(self.pdf,pixels,color,**kw)
        return audit(self.pdf,self.png,1,"/Im0")

    def test_equivalent_profile_and_correct_conversion(self):
        for profile,pixels in ((self.linear42,self.raw),(self.srgb,self.converted)):
            with self.subTest(profile=profile[8:12]):
                result=self.check(profile,pixels)
                self.assertEqual(result["status"],"MATCH")
                self.assertEqual(result["max_channel_delta"],0)
                doc=pdfium.PdfDocument(str(self.pdf)); page=doc[0]; bitmap=page.render(scale=1)
                try: self.assertEqual(bitmap.to_pil().convert("RGB").getpixel((0,0)),(188,188,188))
                finally: bitmap.close(); page.close(); doc.close()

    def test_wrong_retag_native_render_and_cli(self):
        result=self.check(self.srgb,self.raw)
        self.assertEqual(result["status"],"REVIEW")
        self.assertEqual(result["max_channel_delta"],73)
        self.assertEqual(result["pixels_over_tolerance"],192)
        self.assertEqual(result["total_pixels"],256)
        doc=pdfium.PdfDocument(str(self.pdf)); page=doc[0]; bitmap=page.render(scale=1)
        try: self.assertEqual(bitmap.to_pil().convert("RGB").getpixel((0,0)),(128,128,128))
        finally: bitmap.close(); page.close(); doc.close()
        before=(self.png.read_bytes(),self.pdf.read_bytes())
        stream=io.StringIO()
        with contextlib.redirect_stdout(stream): status=main(["source-image-audit",str(self.pdf),"--source",str(self.png),"--page","1","--xobject","/Im0"])
        self.assertEqual(status,1); self.assertEqual(json.loads(stream.getvalue()),result)
        self.assertEqual((self.png.read_bytes(),self.pdf.read_bytes()),before)

    def test_unsupported_controls(self):
        for color,pixels,kwargs in [(None,self.raw,{}),(self.srgb,self.raw,{"decode":[1,0,0,1,0,1]}),
                (self.srgb,self.raw,{"bits":16}),(self.srgb,self.raw,{"mask":True}),
                (self.srgb,self.raw,{"repeat":True}),(self.srgb,self.raw,{"alias":True}),
                (self.srgb,self.raw,{"other_page":True}),(self.srgb,self.raw,{"form":True}),
                (self.srgb,self.raw,{"intent":"/Perceptual"}),(self.srgb,self.raw,{"crop":True}),
                (self.srgb,self.raw,{"clip":True}),(self.srgb,self.raw,{"output_intent":True}),
                (b"bad",self.raw,{}),(self.srgb,self.raw[:-1],{}),(self.srgb,self.raw+b"\0",{})]:
            with self.subTest(kwargs=kwargs,color=bool(color),length=len(pixels)):
                build_pdf(self.pdf,pixels,color,**kwargs)
                stream=io.StringIO()
                with contextlib.redirect_stdout(stream): status=main(["source-image-audit",str(self.pdf),"--source",str(self.png),"--page","1","--xobject","/Im0"])
                self.assertEqual(status,2);self.assertEqual(json.loads(stream.getvalue())["status"],"UNVERIFIED")

    def test_two_separate_source_image_objects(self):
        build_pdf(self.pdf,self.raw,self.srgb,second=self.linear42)
        a=audit(self.pdf,self.png,1,"/Im0"); b=audit(self.pdf,self.png,1,"/Im1")
        self.assertEqual((a["status"],b["status"]),("REVIEW","MATCH"))
        doc=pdfium.PdfDocument(str(self.pdf)); page=doc[0]; bitmap=page.render(scale=1)
        try:
            image=bitmap.to_pil().convert("RGB")
            self.assertEqual(image.getpixel((0,0)),(128,128,128))
            self.assertEqual(image.getpixel((20,0)),(188,188,188))
        finally: bitmap.close();page.close();doc.close()
        build_pdf(self.pdf,self.raw,self.srgb,second=self.linear42,overlap=True)
        with self.assertRaisesRegex(Unverified,"Overlapping"):
            audit(self.pdf,self.png,1,"/Im0")

    def test_tagged_typst_style_single_image_spans(self):
        a=b"/Span << /MCID 0 >> BDC q 16 0 0 16 0 0 cm /Im0 Do Q EMC"
        b=b"/Span << /MCID 1 >> BDC q 16 0 0 16 20 0 cm /Im1 Do Q EMC"
        build_pdf(self.pdf,self.raw,self.srgb,second=self.linear42,raw_content=a+b" "+b)
        self.assertEqual(audit(self.pdf,self.png,1,"/Im0")["status"],"REVIEW")
        self.assertEqual(audit(self.pdf,self.png,1,"/Im1")["status"],"MATCH")
        doc=pdfium.PdfDocument(str(self.pdf)); page=doc[0]; bitmap=page.render(scale=1)
        try:
            image=bitmap.to_pil().convert("RGB")
            self.assertEqual(image.getpixel((0,8)),(128,128,128))
            self.assertEqual(image.getpixel((20,8)),(188,188,188))
        finally: bitmap.close();page.close();doc.close()

    def test_unsupported_marked_content_fails_closed(self):
        draw=b"q 16 0 0 16 0 0 cm /Im0 Do Q"
        other=b"q 16 0 0 16 20 0 cm /Im1 Do Q"
        start=b"/Span << /MCID 0 >> BDC "
        for content in (
            b"/OC << /MCID 0 >> BDC "+draw+b" EMC",
            b"(/Span) << /MCID 0 >> BDC "+draw+b" EMC",
            b"/Span /Property BDC "+draw+b" EMC",
            b"/Span << /MCID 0 /ActualText (foo) >> BDC "+draw+b" EMC",
            b"/Span << /MCID 0 /OC /Layer >> BDC "+draw+b" EMC",
            b"/Span << /MCID 0 /MCID 1 >> BDC "+draw+b" EMC",
            b"/Span << /MCID -1 >> BDC "+draw+b" EMC",
            b"/Span << /MCID 0.0 >> BDC "+draw+b" EMC",
            b"/Span << /MCID false >> BDC "+draw+b" EMC",
            b"/Span << /MCID (0) >> BDC "+draw+b" EMC",
            b"/Span << /MCID /Zero >> BDC "+draw+b" EMC",
            b"/Span BMC "+draw+b" EMC",
            start+draw, draw+b" EMC", start+draw+b" 1 EMC",
            start+start+draw+b" EMC EMC", start+b"EMC "+draw,
            start+draw+b" "+other+b" EMC",
            start+draw+b" EMC "+start+other+b" EMC",
            b"q "+start+draw+b" EMC Q",
            start+b"q 16 0 0 16 0 0 cm /Im0 Do EMC Q",
            start+draw+b" BT ET EMC",
        ):
            with self.subTest(content=content):
                build_pdf(self.pdf,self.raw,self.srgb,second=self.linear42,raw_content=content)
                with self.assertRaises(Unverified): audit(self.pdf,self.png,1,"/Im0")

    def test_bounded_stream_and_explicit_default(self):
        self.assertEqual(self.check(self.srgb,self.converted,decode=[0,1,0,1,0,1],intent="/RelativeColorimetric")["status"],"MATCH")
        data=DecodedStreamObject(); data.set_data(b"x" * 5000)
        with self.assertRaises(Unverified): raw_stream(data.flate_encode(), 40)
        with self.assertRaises(Unverified): raw_stream(data, 40)
        data[N("/F")]=N("/External")
        with self.assertRaises(Unverified): raw_stream(data, 6000)

    def test_mismatched_dimensions_and_trailing_png(self):
        self.check(self.srgb,self.converted)
        Image.new("RGB",(8,8)).save(self.png,icc_profile=self.linear43)
        with self.assertRaisesRegex(Unverified,"dimensions differ"):
            audit(self.pdf,self.png,1,"/Im0")
        self.image.save(self.png,icc_profile=self.linear43)
        with self.png.open("ab") as handle: handle.write(b"trailing")
        with self.assertRaises(Unverified): audit(self.pdf,self.png,1,"/Im0")

    def test_unsupported_png_metadata_and_critical_chunks(self):
        # PNG 3rd edition color-space precedence: cICP is above iCCP.
        # BT.709 primaries, linear transfer, RGB, full range is a valid cICP.
        # mDCv/cLLi are unsupported HDR mastering/display-light declarations.
        self.image.save(self.png,icc_profile=self.srgb)
        original=self.png.read_bytes()
        build_pdf(self.pdf,self.raw,self.srgb)
        for chunk,payload in ((b"cICP",bytes([1,8,0,1])),
                              (b"mDCv",struct.pack(">8H2I",34000,16000,13250,34500,7500,3000,15635,16450,10000000,100)),
                              (b"cLLi",struct.pack(">2I",10000000,4000000)),
                              (b"ABCD",b""),(b"abca",b""),(b"a1CD",b""),
                              (b"IHDR",original[16:29])):
            with self.subTest(chunk=chunk):
                framed=struct.pack(">I",len(payload))+chunk+payload+struct.pack(">I",zlib.crc32(chunk+payload))
                self.png.write_bytes(original[:33]+framed+original[33:])
                stream=io.StringIO()
                with contextlib.redirect_stdout(stream): status=main(["source-image-audit",str(self.pdf),"--source",str(self.png),"--page","1","--xobject","/Im0"])
                self.assertEqual(status,2)
                self.assertEqual(json.loads(stream.getvalue())["status"],"UNVERIFIED")
        self.png.write_bytes(original)
        self.assertEqual(audit(self.pdf,self.png,1,"/Im0")["status"],"MATCH")

    def test_malformed_pdf_operands_and_name_tokens(self):
        for kwargs in [
            {"raw_content":b"q (16) (0) (0) (16) (0) (0) cm /Im0 Do Q"},
            {"raw_content":b"q 16 0 0 16 0 0 cm (/Im0) Do Q"},
            {"raw_content":b"q (/RelativeColorimetric) ri 16 0 0 16 0 0 cm /Im0 Do Q"},
            {"raw_content":b"1 q 16 0 0 16 0 0 cm /Im0 Do Q"},
            {"raw_content":b"q 16 0 0 16 0 0 cm /Im0 Do 1 Q"},
            {"raw_content":b"q Q"},
            {"raw_content":b"q 16 false 0 16 0 0 cm /Im0 Do Q"},
            *({"malformed_name":key} for key in ("Subtype","Intent","ColorSpace","Alternate","Filter","BitsPerComponent","Width","Height","N","Interpolate","Decode","Range","MediaBox","CropBox","Rotate","UserUnit")),
        ]:
            with self.subTest(kwargs=kwargs):
                build_pdf(self.pdf,self.converted,self.srgb,**kwargs)
                stream=io.StringIO()
                with contextlib.redirect_stdout(stream): status=main(["source-image-audit",str(self.pdf),"--source",str(self.png),"--page","1","--xobject","/Im0"])
                self.assertEqual(status,2)
                self.assertEqual(json.loads(stream.getvalue())["status"],"UNVERIFIED")
                if kwargs.get("raw_content") in (b"q (16) (0) (0) (16) (0) (0) cm /Im0 Do Q",
                                                 b"q 16 0 0 16 0 0 cm (/Im0) Do Q"):
                    doc=pdfium.PdfDocument(str(self.pdf)); page=doc[0]; bitmap=page.render(scale=1)
                    try: self.assertEqual(bitmap.to_pil().convert("RGB").getpixel((8,8)),(255,255,255))
                    finally: bitmap.close(); page.close();doc.close()
        self.assertEqual(self.check(self.srgb,self.converted)["status"],"MATCH")

    def test_no_png_profile_and_unfiltered_pdf(self):
        self.assertEqual(self.check(self.srgb,self.converted,flate=False)["status"],"MATCH")
        self.image.save(self.png)
        with self.assertRaises(Unverified): audit(self.pdf,self.png,1,"/Im0")

if __name__ == "__main__": unittest.main(verbosity=2)
