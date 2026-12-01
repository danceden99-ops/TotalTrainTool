"""Minimal Word (.docx) writer using only the standard library, so reports need no extra package.

Supports: title, headings, paragraphs with **bold** markup, bullet lists, shaded-header tables, page numbers.
"""
import re
import zipfile
from datetime import datetime
from typing import Iterable, List, Optional, Sequence
from xml.sax.saxutils import escape

_BAD = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
PAGE_W, MARGIN = 12240, 1080                       # Letter, 0.75 in margins (twips)
TEXT_W = PAGE_W - 2 * MARGIN
NS = ('xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
      'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"')
ACCENT, HEAD_FILL, BAND_FILL = "1F3864", "D9E2F3", "F2F2F2"
SEV_FILL = {"critical": "F4B6B6", "warning": "FFE599", "info": "DDEBF7"}


def _t(text: str) -> str:
    return escape(_BAD.sub("", str(text)))


def _runs(text: str, bold: bool = False, size: Optional[int] = None, color: Optional[str] = None,
          mono: bool = False) -> str:
    """Runs for text where **double asterisks** switch bold on and off."""
    out = []
    for i, part in enumerate(str(text).split("**")):
        if part == "":
            continue
        rpr = ""
        if bold or i % 2 == 1:
            rpr += "<w:b/>"
        if mono:
            rpr += '<w:rFonts w:ascii="Consolas" w:hAnsi="Consolas" w:cs="Consolas"/>'
        if color:
            rpr += f'<w:color w:val="{color}"/>'
        if size:
            rpr += f'<w:sz w:val="{size}"/><w:szCs w:val="{size}"/>'
        out.append(f'<w:r><w:rPr>{rpr}</w:rPr><w:t xml:space="preserve">{_t(part)}</w:t></w:r>')
    return "".join(out)


class Doc:
    def __init__(self, title: str = "", footer_text: str = ""):
        self.title, self.footer_text = title, footer_text
        self.body: List[str] = []

    # ------------------------------------------------------------- content
    def heading(self, text: str, level: int = 1) -> None:
        self.body.append(f'<w:p><w:pPr><w:pStyle w:val="Heading{level}"/></w:pPr>{_runs(text)}</w:p>')

    def title_block(self, text: str, subtitle: str = "") -> None:
        self.body.append(f'<w:p><w:pPr><w:pStyle w:val="Title"/></w:pPr>{_runs(text)}</w:p>')
        if subtitle:
            self.body.append(f'<w:p><w:pPr><w:pStyle w:val="Subtitle"/></w:pPr>{_runs(subtitle)}</w:p>')

    def para(self, text: str, italic_note: bool = False) -> None:
        if italic_note:
            self.body.append(f'<w:p><w:pPr><w:keepNext/><w:spacing w:after="80"/></w:pPr>'
                             f'<w:r><w:rPr><w:i/><w:color w:val="595959"/><w:sz w:val="18"/></w:rPr>'
                             f'<w:t xml:space="preserve">{_t(text)}</w:t></w:r></w:p>')
        else:
            self.body.append(f'<w:p>{_runs(text)}</w:p>')

    def bullets(self, items: Iterable[str]) -> None:
        for it in items:
            self.body.append(f'<w:p><w:pPr><w:pStyle w:val="ListBullet"/><w:numPr><w:ilvl w:val="0"/>'
                             f'<w:numId w:val="1"/></w:numPr></w:pPr>{_runs(it)}</w:p>')

    def page_break(self) -> None:
        self.body.append('<w:p><w:r><w:br w:type="page"/></w:r></w:p>')

    def table(self, headers: Sequence[str], rows: Sequence[Sequence[str]], widths: Optional[Sequence[int]] = None,
              fills: Optional[Sequence[Optional[str]]] = None, mono_cols: Sequence[int] = (), size: int = 18) -> None:
        n = len(headers)
        widths = list(widths or [TEXT_W // n] * n)
        scale = TEXT_W / sum(widths)
        widths = [int(w * scale) for w in widths]
        grid = "".join(f'<w:gridCol w:w="{w}"/>' for w in widths)
        x = [f'<w:tbl><w:tblPr><w:tblStyle w:val="TableGrid"/><w:tblW w:w="{TEXT_W}" w:type="dxa"/>'
             f'<w:tblLayout w:type="fixed"/></w:tblPr><w:tblGrid>{grid}</w:tblGrid>']

        def cell(text, w, fill=None, bold=False, mono=False):
            shd = f'<w:shd w:val="clear" w:color="auto" w:fill="{fill}"/>' if fill else ""
            return (f'<w:tc><w:tcPr><w:tcW w:w="{w}" w:type="dxa"/>{shd}</w:tcPr><w:p><w:pPr>'
                    f'<w:spacing w:before="20" w:after="20"/></w:pPr>{_runs(text, bold=bold, size=size, mono=mono)}'
                    f'</w:p></w:tc>')

        x.append('<w:tr><w:trPr><w:cantSplit/><w:tblHeader/></w:trPr>' +
                 "".join(cell(h, w, HEAD_FILL, True) for h, w in zip(headers, widths)) + "</w:tr>")
        for i, r in enumerate(rows):
            fill = (fills[i] if fills and i < len(fills) else None) or (BAND_FILL if i % 2 else None)
            x.append('<w:tr><w:trPr><w:cantSplit/></w:trPr>' + "".join(
                cell(c, w, fill, mono=(j in mono_cols)) for j, (c, w) in enumerate(zip(r, widths))) + "</w:tr>")
        x.append("</w:tbl>")
        self.body.append("".join(x))
        self.body.append('<w:p><w:pPr><w:spacing w:after="60"/></w:pPr></w:p>')

    def kv_table(self, pairs: Sequence[Sequence[str]]) -> None:
        widths = [2400, TEXT_W - 2400]
        x = [f'<w:tbl><w:tblPr><w:tblStyle w:val="TableGrid"/><w:tblW w:w="{TEXT_W}" w:type="dxa"/>'
             f'<w:tblLayout w:type="fixed"/></w:tblPr><w:tblGrid><w:gridCol w:w="{widths[0]}"/>'
             f'<w:gridCol w:w="{widths[1]}"/></w:tblGrid>']
        for k, v in pairs:
            x.append(f'<w:tr><w:tc><w:tcPr><w:tcW w:w="{widths[0]}" w:type="dxa"/>'
                     f'<w:shd w:val="clear" w:color="auto" w:fill="{HEAD_FILL}"/></w:tcPr><w:p><w:pPr>'
                     f'<w:spacing w:before="30" w:after="30"/></w:pPr>{_runs(k, bold=True)}</w:p></w:tc>'
                     f'<w:tc><w:tcPr><w:tcW w:w="{widths[1]}" w:type="dxa"/></w:tcPr><w:p><w:pPr>'
                     f'<w:spacing w:before="30" w:after="30"/></w:pPr>{_runs(v)}</w:p></w:tc></w:tr>')
        x.append("</w:tbl>")
        self.body.append("".join(x))
        self.body.append('<w:p><w:pPr><w:spacing w:after="60"/></w:pPr></w:p>')

    # ------------------------------------------------------------- package
    def save(self, path) -> None:
        sect = (f'<w:sectPr><w:footerReference w:type="default" r:id="rId3"/><w:pgSz w:w="{PAGE_W}" w:h="15840"/>'
                f'<w:pgMar w:top="1080" w:right="{MARGIN}" w:bottom="1080" w:left="{MARGIN}" w:header="540" '
                f'w:footer="540" w:gutter="0"/></w:sectPr>')
        document = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document {NS}><w:body>'
                    + "".join(self.body) + sect + "</w:body></w:document>")
        footer = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:ftr {NS}><w:p><w:pPr>'
                  f'<w:pStyle w:val="Footer"/></w:pPr>{_runs(self.footer_text + "   |   Page ", size=16, color="595959")}'
                  '<w:r><w:rPr><w:sz w:val="16"/><w:color w:val="595959"/></w:rPr><w:fldChar w:fldCharType="begin"/></w:r>'
                  '<w:r><w:rPr><w:sz w:val="16"/><w:color w:val="595959"/></w:rPr><w:instrText xml:space="preserve"> PAGE </w:instrText></w:r>'
                  '<w:r><w:rPr><w:sz w:val="16"/><w:color w:val="595959"/></w:rPr><w:fldChar w:fldCharType="end"/></w:r>'
                  '</w:p></w:ftr>')
        now = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")
        core = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><cp:coreProperties '
                'xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
                'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" '
                'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
                f'<dc:title>{_t(self.title)}</dc:title><dc:creator>TotalTrainTool</dc:creator>'
                f'<dcterms:created xsi:type="dcterms:W3CDTF">{now}</dcterms:created></cp:coreProperties>')
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("[Content_Types].xml", CONTENT_TYPES)
            z.writestr("_rels/.rels", ROOT_RELS)
            z.writestr("docProps/core.xml", core)
            z.writestr("word/document.xml", document)
            z.writestr("word/styles.xml", STYLES)
            z.writestr("word/numbering.xml", NUMBERING)
            z.writestr("word/footer1.xml", footer)
            z.writestr("word/_rels/document.xml.rels", DOC_RELS)


CONTENT_TYPES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
    '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
    '<Override PartName="/word/numbering.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.numbering+xml"/>'
    '<Override PartName="/word/footer1.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footer+xml"/>'
    '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
    '</Types>')
ROOT_RELS = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
    '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>'
    '</Relationships>')
DOC_RELS = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
    '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/numbering" Target="numbering.xml"/>'
    '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/footer" Target="footer1.xml"/>'
    '</Relationships>')
NUMBERING = (
    f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:numbering {NS}>'
    '<w:abstractNum w:abstractNumId="0"><w:multiLevelType w:val="hybridMultilevel"/>'
    '<w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="bullet"/><w:lvlText w:val="&#8226;"/><w:lvlJc w:val="left"/>'
    '<w:pPr><w:ind w:left="540" w:hanging="270"/></w:pPr></w:lvl></w:abstractNum>'
    '<w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num></w:numbering>')


def _style(sid, name, based="Normal", ppr="", rpr="", nxt="Normal"):
    return (f'<w:style w:type="paragraph" w:styleId="{sid}"><w:name w:val="{name}"/><w:basedOn w:val="{based}"/>'
            f'<w:next w:val="{nxt}"/><w:qFormat/><w:pPr>{ppr}</w:pPr><w:rPr>{rpr}</w:rPr></w:style>')


STYLES = (
    f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:styles {NS}>'
    '<w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:cs="Calibri" w:eastAsia="Calibri"/>'
    '<w:sz w:val="21"/><w:szCs w:val="21"/><w:lang w:val="en-US"/></w:rPr></w:rPrDefault>'
    '<w:pPrDefault><w:pPr><w:spacing w:after="100" w:line="259" w:lineRule="auto"/></w:pPr></w:pPrDefault></w:docDefaults>'
    '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:qFormat/></w:style>'
    + _style("Title", "Title", ppr='<w:spacing w:after="40"/>',
             rpr=f'<w:b/><w:color w:val="{ACCENT}"/><w:sz w:val="52"/><w:szCs w:val="52"/>')
    + _style("Subtitle", "Subtitle", ppr='<w:spacing w:after="200"/>', rpr='<w:color w:val="595959"/><w:sz w:val="24"/>')
    + _style("Heading1", "heading 1", ppr=f'<w:keepNext/><w:spacing w:before="320" w:after="100"/>'
             f'<w:pBdr><w:bottom w:val="single" w:sz="8" w:space="2" w:color="{ACCENT}"/></w:pBdr><w:outlineLvl w:val="0"/>',
             rpr=f'<w:b/><w:color w:val="{ACCENT}"/><w:sz w:val="32"/><w:szCs w:val="32"/>')
    + _style("Heading2", "heading 2", ppr='<w:keepNext/><w:spacing w:before="220" w:after="80"/><w:outlineLvl w:val="1"/>',
             rpr=f'<w:b/><w:color w:val="{ACCENT}"/><w:sz w:val="26"/><w:szCs w:val="26"/>')
    + _style("ListBullet", "List Bullet", ppr='<w:spacing w:after="50"/><w:ind w:left="540" w:hanging="270"/>')
    + _style("Footer", "footer", ppr='<w:jc w:val="center"/>')
    + '<w:style w:type="table" w:default="1" w:styleId="TableNormal"><w:name w:val="Normal Table"/><w:tblPr><w:tblInd w:w="0" w:type="dxa"/>'
      '<w:tblCellMar><w:top w:w="0" w:type="dxa"/><w:left w:w="100" w:type="dxa"/><w:bottom w:w="0" w:type="dxa"/>'
      '<w:right w:w="100" w:type="dxa"/></w:tblCellMar></w:tblPr></w:style>'
    + '<w:style w:type="table" w:styleId="TableGrid"><w:name w:val="Table Grid"/><w:basedOn w:val="TableNormal"/><w:tblPr><w:tblBorders>'
      + "".join(f'<w:{s} w:val="single" w:sz="4" w:space="0" w:color="BFBFBF"/>'
                for s in ("top", "left", "bottom", "right", "insideH", "insideV"))
      + '</w:tblBorders></w:tblPr></w:style></w:styles>')
