"""Download of one source book as a ZIP: original scans, cut-out images and the transcription
(and translation, if the book has one) as Word, plain text and a web page.

Standard library only; the Word file is written by hand (WordprocessingML)."""
import html
import json
import os
import re
import struct
import zipfile
from html.parser import HTMLParser

STYLES_ALLOWED = ("p", "h1", "h2", "h3", "note", "quote")
PAGE_WIDTH_EMU = 5760720  # 16 cm text width


def page_label(page):
    return f"s. {page['page_no']}" if page.get("page_no") not in (None, "") else page["id"]


def block_html(b, mode):
    if mode == "tr" and b.get("tr"):
        return b["tr"].strip()
    return (b.get("html") or "").strip()


def has_translation(project):
    return any(b.get("tr") for p in project.get("pages", []) for b in p.get("blocks", []) if b.get("type") == "text")


def plain(text):
    text = re.sub(r"<br\s*/?>", "\n", text or "", flags=re.I)
    return html.unescape(re.sub(r"<[^>]+>", "", text)).replace("\xa0", " ").strip()


# ---------- plain text ----------
def to_text(project, mode):
    out = [project.get("title", ""), ""]
    for page in project.get("pages", []):
        if page.get("skip"):
            continue
        out.append(f"[{page_label(page)}]")
        out.append("")
        for b in page.get("blocks", []):
            if b.get("type") == "text":
                t = plain(block_html(b, mode))
                if t:
                    out += [t, ""]
            elif b.get("type") == "image":
                cap = (b.get("caption") or "").strip()
                out += [f"[obrázek {os.path.basename(b.get('src', ''))}{': ' + cap if cap else ''}]", ""]
    return "\r\n".join(out).strip() + "\r\n"


# ---------- Word ----------
def image_size(data):
    """(width, height) in pixels of a JPEG or PNG, or None."""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return struct.unpack(">II", data[16:24])
    if data[:2] == b"\xff\xd8":
        i = 2
        while i + 9 < len(data):
            if data[i] != 0xFF:
                i += 1
                continue
            marker = data[i + 1]
            if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                i += 2
                continue
            seg = struct.unpack(">H", data[i + 2:i + 4])[0]
            if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                h, w = struct.unpack(">HH", data[i + 5:i + 9])
                return w, h
            i += 2 + seg
    return None


def esc(t):
    return t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


class Runs(HTMLParser):
    """Inline HTML of one paragraph -> WordprocessingML runs."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.b, self.i, self.u, self.sup, self.sub = [], 0, 0, 0, 0, 0

    def handle_starttag(self, tag, attrs):
        if tag in ("b", "strong"):
            self.b += 1
        elif tag in ("i", "em"):
            self.i += 1
        elif tag == "u":
            self.u += 1
        elif tag == "sup":
            self.sup += 1
        elif tag == "sub":
            self.sub += 1
        elif tag == "br":
            self.out.append("<w:r><w:br/></w:r>")

    def handle_endtag(self, tag):
        for name, attr in ((("b", "strong"), "b"), (("i", "em"), "i"), (("u",), "u"), (("sup",), "sup"), (("sub",), "sub")):
            if tag in name and getattr(self, attr):
                setattr(self, attr, getattr(self, attr) - 1)

    def handle_data(self, data):
        data = data.replace("\xa0", " ")
        if not data:
            return
        pr = ("<w:b/>" if self.b else "") + ("<w:i/>" if self.i else "") + ('<w:u w:val="single"/>' if self.u else "")
        if self.sup or self.sub:
            pr += f'<w:vertAlign w:val="{"superscript" if self.sup else "subscript"}"/>'
        self.out.append(f'<w:r>{"<w:rPr>" + pr + "</w:rPr>" if pr else ""}<w:t xml:space="preserve">{esc(data)}</w:t></w:r>')


def runs(inline_html):
    p = Runs()
    p.feed(inline_html or "")
    p.close()
    return "".join(p.out)


STYLE_ID = {"h1": "Heading1", "h2": "Heading2", "h3": "Heading3", "quote": "Quote", "note": "Note"}
ALIGN = {"left": "left", "center": "center", "right": "right", "justify": "both"}


def para(content, style=None, align=None):
    ppr = (f'<w:pStyle w:val="{style}"/>' if style else "") + (f'<w:jc w:val="{align}"/>' if align else "")
    return f'<w:p>{"<w:pPr>" + ppr + "</w:pPr>" if ppr else ""}{content}</w:p>'


def drawing(rid, n, cx, cy, name):
    return (f'<w:r><w:drawing><wp:inline distT="0" distB="0" distL="0" distR="0"><wp:extent cx="{cx}" cy="{cy}"/>'
            f'<wp:docPr id="{n}" name="{esc(name)}"/><a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            '<a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
            '<pic:pic xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture">'
            f'<pic:nvPicPr><pic:cNvPr id="{n}" name="{esc(name)}"/><pic:cNvPicPr/></pic:nvPicPr>'
            f'<pic:blipFill><a:blip r:embed="{rid}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>'
            f'<pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr>'
            '</pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r>')


STYLES_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
<w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Georgia" w:hAnsi="Georgia" w:cs="Georgia"/><w:sz w:val="24"/><w:lang w:val="cs-CZ"/></w:rPr></w:rPrDefault>
<w:pPrDefault><w:pPr><w:spacing w:after="160" w:line="300" w:lineRule="auto"/></w:pPr></w:pPrDefault></w:docDefaults>
<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>
<w:style w:type="paragraph" w:styleId="Title"><w:name w:val="Title"/><w:basedOn w:val="Normal"/><w:pPr><w:jc w:val="center"/><w:spacing w:after="480"/></w:pPr><w:rPr><w:sz w:val="40"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:basedOn w:val="Normal"/><w:pPr><w:keepNext/><w:jc w:val="center"/><w:spacing w:before="360" w:after="240"/><w:outlineLvl w:val="0"/></w:pPr><w:rPr><w:sz w:val="34"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/><w:basedOn w:val="Normal"/><w:pPr><w:keepNext/><w:jc w:val="center"/><w:spacing w:before="300" w:after="200"/><w:outlineLvl w:val="1"/></w:pPr><w:rPr><w:sz w:val="30"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading3"><w:name w:val="heading 3"/><w:basedOn w:val="Normal"/><w:pPr><w:keepNext/><w:jc w:val="center"/><w:spacing w:before="240" w:after="160"/><w:outlineLvl w:val="2"/></w:pPr><w:rPr><w:sz w:val="26"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Quote"><w:name w:val="Quote"/><w:basedOn w:val="Normal"/><w:pPr><w:ind w:left="720" w:right="720"/></w:pPr><w:rPr><w:i/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Note"><w:name w:val="Note"/><w:basedOn w:val="Normal"/><w:rPr><w:sz w:val="20"/><w:color w:val="444444"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="PageMark"><w:name w:val="Page mark"/><w:basedOn w:val="Normal"/><w:pPr><w:jc w:val="right"/><w:spacing w:before="240" w:after="120"/></w:pPr><w:rPr><w:sz w:val="18"/><w:color w:val="888888"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Caption"><w:name w:val="caption"/><w:basedOn w:val="Normal"/><w:pPr><w:jc w:val="center"/></w:pPr><w:rPr><w:sz w:val="20"/><w:color w:val="555555"/></w:rPr></w:style>
</w:styles>"""


def to_docx(project, mode, book_path, zf_out, arcname):
    """Write a .docx of the transcription (mode 'orig') or translation ('tr') into the open ZIP zf_out."""
    body = [para(f'<w:r><w:t xml:space="preserve">{esc(project.get("title", ""))}</w:t></w:r>', "Title")]
    media, rels = [], []
    for page in project.get("pages", []):
        if page.get("skip"):
            continue
        body.append(para(f'<w:r><w:t>{esc(page_label(page))}</w:t></w:r>', "PageMark"))
        for b in page.get("blocks", []):
            if b.get("type") == "text":
                h = block_html(b, mode)
                if not plain(h):
                    continue
                style = b.get("style") if b.get("style") in STYLES_ALLOWED else "p"
                body.append(para(runs(h), STYLE_ID.get(style), ALIGN.get(b.get("align"))))
            elif b.get("type") == "image" and b.get("src"):
                full = os.path.normpath(os.path.join(book_path, b["src"].split("?")[0]))
                if not full.startswith(book_path + os.sep) or not os.path.isfile(full):
                    continue
                with open(full, "rb") as f:
                    data = f.read()
                size = image_size(data)
                if not size or not size[0]:
                    continue
                n = len(media) + 1
                ext = ".png" if data[:4] == b"\x89PNG" else ".jpeg"
                media.append((f"word/media/image{n}{ext}", data))
                rels.append(f'<Relationship Id="rIdImg{n}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="media/image{n}{ext}"/>')
                width = max(10, min(100, int(b.get("width") or 100)))
                cx = PAGE_WIDTH_EMU * width // 100
                cy = cx * size[1] // size[0]
                if cy > 8640000:  # keep within a page (24 cm)
                    cx, cy = cx * 8640000 // cy, 8640000
                body.append(para(drawing(f"rIdImg{n}", n, cx, cy, os.path.basename(full)), align="center"))
                cap = " ".join(x for x in ((b.get("caption") or "").strip(), (b.get("source") or "").strip()) if x)
                if cap:
                    body.append(para(f'<w:r><w:t xml:space="preserve">{esc(cap)}</w:t></w:r>', "Caption"))
    document = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
                'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"><w:body>'
                + "".join(body)
                + '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1418" w:right="1418" w:bottom="1418" w:left="1418" w:header="708" w:footer="708" w:gutter="0"/></w:sectPr>'
                '</w:body></w:document>')
    types = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
             '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
             '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
             '<Default Extension="xml" ContentType="application/xml"/>'
             '<Default Extension="jpeg" ContentType="image/jpeg"/><Default Extension="png" ContentType="image/png"/>'
             '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
             '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
             '</Types>')
    root_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                 '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                 '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
                 '</Relationships>')
    doc_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rIdStyles" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
                + "".join(rels) + '</Relationships>')
    import io
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", types)
        z.writestr("_rels/.rels", root_rels)
        z.writestr("word/document.xml", document)
        z.writestr("word/styles.xml", STYLES_XML)
        z.writestr("word/_rels/document.xml.rels", doc_rels)
        for name, data in media:
            z.writestr(name, data, compress_type=zipfile.ZIP_STORED)
    zf_out.writestr(arcname, buf.getvalue(), compress_type=zipfile.ZIP_STORED)


# ---------- the whole package ----------
def build(book_path, folder, out, export_html):
    """Write the ZIP for the book in book_path to the file object out.
    folder: name of the top folder inside the ZIP; export_html(path, mode) -> web page text."""
    with open(os.path.join(book_path, "project.json"), encoding="utf-8") as f:
        project = json.load(f)
    translated = has_translation(project)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        pages = project.get("pages", [])
        width = max(3, len(str(len(pages))))
        for i, page in enumerate(pages, 1):
            scan = page.get("scan")
            if not scan:
                continue
            full = os.path.normpath(os.path.join(book_path, scan))
            if not full.startswith(book_path + os.sep) or not os.path.isfile(full):
                continue
            label = f"_s{page['page_no']}" if page.get("page_no") not in (None, "") else ""
            ext = os.path.splitext(full)[1].lower() or ".jpg"
            z.write(full, f"{folder}/skeny/{i:0{width}d}{label}{ext}", compress_type=zipfile.ZIP_STORED)
        images = os.path.join(book_path, "images")
        if os.path.isdir(images):
            for name in sorted(os.listdir(images)):
                full = os.path.join(images, name)
                if os.path.isfile(full) and not name.startswith("."):
                    z.write(full, f"{folder}/obrazky/{name}", compress_type=zipfile.ZIP_STORED)

        def web(mode):
            page = export_html(book_path, mode)
            return re.sub(r'src="images/([^"?]+)(\?[^"]*)?"', r'src="obrazky/\1"', page)

        z.writestr(f"{folder}/prepis.txt", to_text(project, "orig"))
        to_docx(project, "orig", book_path, z, f"{folder}/prepis.docx")
        z.writestr(f"{folder}/prepis.html", web("orig"))
        if translated:
            z.writestr(f"{folder}/preklad.txt", to_text(project, "tr"))
            to_docx(project, "tr", book_path, z, f"{folder}/preklad.docx")
            z.writestr(f"{folder}/prepis-a-preklad.html", web("both"))
