"""Multi-format ingestion with page provenance (Docwise v4).

Every extractor returns a list of page strings; page N in the list is
citation page N. Formats: PDF (text layer, docTR OCR fallback for
scanned pages), CSV, XLSX, DOCX, PPTX, TXT/MD. Stdlib-first: XLSX /
DOCX / PPTX are zip+XML and parsed without extra dependencies when
openpyxl/python-docx/python-pptx are absent. OCR is optional: if
docTR/pypdfium2 are unavailable, scanned PDFs fail with a clear error
instead of silently indexing nothing.
"""
from __future__ import annotations

import csv
import io
import re
import zipfile
import xml.etree.ElementTree as ET
from typing import List, Tuple

from .core import extract_pdf_pages, split_pages

SUPPORTED = (".pdf", ".txt", ".md", ".csv", ".xlsx", ".docx", ".pptx")
ROWS_PER_PAGE = 50
# Decompression / parser DoS caps. Uploads are untrusted: a small
# DOCX/XLSX/PPTX zip must not expand to gigabytes of XML, and a CSV
# must not become a million indexed pages.
MAX_ZIP_MEMBERS = 2000
MAX_ZIP_UNCOMPRESSED = 100 * 1024 * 1024
MAX_XML_BYTES = 32 * 1024 * 1024
MAX_PAGES = 2000
MAX_ROWS = 200_000


def _safe_zip(data: bytes) -> zipfile.ZipFile:
    zf = zipfile.ZipFile(io.BytesIO(data))
    infos = zf.infolist()
    if len(infos) > MAX_ZIP_MEMBERS:
        raise ValueError("file has too many internal parts")
    if sum(i.file_size for i in infos) > MAX_ZIP_UNCOMPRESSED:
        raise ValueError("file expands too large when decompressed")
    return zf


def _read_xml(zf: zipfile.ZipFile, name: str) -> bytes:
    info = zf.getinfo(name)
    if info.file_size > MAX_XML_BYTES:
        raise ValueError("file internal part too large")
    return zf.read(name)


def _xml_texts(zf: zipfile.ZipFile, names, tag_suffix: str) -> List[str]:
    pages = []
    for name in names:
        try:
            root = ET.fromstring(_read_xml(zf, name))
        except Exception:
            continue
        texts = [el.text for el in root.iter()
                 if el.tag.endswith(tag_suffix) and el.text]
        pages.append(" ".join(texts))
    return pages


def extract_csv(data: bytes) -> List[str]:
    text = data.decode("utf-8", "replace")
    rows = list(csv.reader(io.StringIO(text)))
    if len(rows) > MAX_ROWS:
        raise ValueError("spreadsheet has too many rows")
    if not rows:
        return []
    header, body = rows[0], rows[1:] or rows
    pages = []
    for i in range(0, len(body), ROWS_PER_PAGE):
        lines = []
        for row in body[i:i + ROWS_PER_PAGE]:
            pairs = [f"{h}: {v}" for h, v in zip(header, row) if v != ""]
            lines.append("; ".join(pairs) if pairs else ", ".join(row))
        pages.append("\n".join(lines))
    return pages


def extract_xlsx(data: bytes) -> List[str]:
    try:
        import openpyxl  # preferred when installed
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True,
                                    data_only=True)
        pages = []
        for ws in wb.worksheets:
            rows = [[("" if c is None else str(c)) for c in row]
                    for row in ws.iter_rows(values_only=True)]
            rows = [r for r in rows if any(r)]
            if not rows:
                continue
            header, body = rows[0], rows[1:] or rows
            for i in range(0, len(body), ROWS_PER_PAGE):
                lines = [f"Sheet {ws.title}"]
                for row in body[i:i + ROWS_PER_PAGE]:
                    lines.append("; ".join(
                        f"{h}: {v}" for h, v in zip(header, row) if v))
                pages.append("\n".join(lines))
        return pages
    except ImportError:
        pass
    # stdlib fallback: shared strings + first sheet cells in order
    zf = _safe_zip(data)
    shared = []
    if "xl/sharedStrings.xml" in zf.namelist():
        root = ET.fromstring(_read_xml(zf, "xl/sharedStrings.xml"))
        for si in root:
            shared.append("".join(t.text or "" for t in si.iter()
                                  if t.tag.endswith("}t")))
    pages = []
    for name in sorted(n for n in zf.namelist()
                       if re.match(r"xl/worksheets/sheet\d+\.xml$", n)):
        root = ET.fromstring(_read_xml(zf, name))
        rows = []
        for row in root.iter():
            if not row.tag.endswith("}row"):
                continue
            cells = []
            for c in row:
                v = next((e.text for e in c if e.tag.endswith("}v")), None)
                if v is None:
                    continue
                cells.append(shared[int(v)] if c.get("t") == "s" else v)
            if cells:
                rows.append("; ".join(cells))
        for i in range(0, len(rows), ROWS_PER_PAGE):
            pages.append("\n".join(rows[i:i + ROWS_PER_PAGE]))
    return pages


def extract_docx(data: bytes) -> List[str]:
    zf = _safe_zip(data)
    # explicit page breaks first; else chunk paragraphs into pages
    root = ET.fromstring(_read_xml(zf, "word/document.xml"))
    pages, current = [], []
    for para in root.iter():
        if not para.tag.endswith("}p"):
            continue
        text = "".join(t.text or "" for t in para.iter()
                       if t.tag.endswith("}t"))
        breaks = [b for b in para.iter()
                  if b.tag.endswith("}br") and b.get(
                      "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}type") == "page"]
        if text.strip():
            current.append(text)
        if breaks:
            pages.append("\n".join(current)); current = []
        elif len(current) >= 40:
            pages.append("\n".join(current)); current = []
    if current:
        pages.append("\n".join(current))
    return [p for p in pages if p.strip()]


def extract_pptx(data: bytes) -> List[str]:
    zf = _safe_zip(data)
    slides = sorted(
        (n for n in zf.namelist()
         if re.match(r"ppt/slides/slide\d+\.xml$", n)),
        key=lambda n: int(re.search(r"(\d+)", n).group(1)))
    return [p for p in _xml_texts(zf, slides, "}t") if p.strip()]


def pdfium_text_pages(data: bytes) -> List[str]:
    """Real PDF text layer via pypdfium2 (PDFium), one string per page.

    The stdlib fallback (core.extract_pdf_pages) only understands literal
    (..) Tj/TJ strings; most real generators (browser print, Word,
    reportlab with subset fonts) emit hex glyph-id strings with ToUnicode
    CMaps, so it returns nothing and the PDF was misclassified as scanned
    and pushed to OCR. PDFium resolves the CMaps. Empty pages are kept as
    placeholders so citation page numbers never shift. Returns [] when
    pypdfium2 is unavailable or the file is not a readable PDF.
    """
    try:
        import pypdfium2 as pdfium
    except ImportError:
        return []
    try:
        pdf = pdfium.PdfDocument(data)
    except Exception:
        return []
    pages = []
    try:
        for page in pdf:
            try:
                textpage = page.get_textpage()
                try:
                    # Normalise line endings / NBSP / soft hyphens so
                    # line-aware chunking sees clean table rows.
                    txt = (textpage.get_text_range() or "")
                    pages.append(txt.replace("\r\n", "\n")
                                 .replace("\r", "\n")
                                 .replace("\xa0", " ")
                                 .replace("\u00ad", ""))
                finally:
                    textpage.close()
            except Exception:
                pages.append("")
            finally:
                page.close()
    finally:
        pdf.close()
    return pages


def ocr_pdf_pages(data: bytes) -> List[str]:
    """docTR OCR on rendered pages. Raises RuntimeError if unavailable."""
    try:
        import pypdfium2 as pdfium
        from doctr.io import DocumentFile
        from doctr.models import ocr_predictor
    except ImportError as e:
        raise RuntimeError(
            "scanned PDF needs OCR: install python-doctr + pypdfium2 "
            f"(missing: {e.name})")
    pdf = pdfium.PdfDocument(data)
    images = []
    for page in pdf:
        bitmap = page.render(scale=2.0)
        buf = io.BytesIO()
        bitmap.to_pil().save(buf, format="PNG")
        images.append(buf.getvalue())
    doc = DocumentFile.from_images(images)
    model = ocr_predictor(pretrained=True)
    result = model(doc)
    pages = []
    for page in result.pages:
        lines = []
        for block in page.blocks:
            for line in block.lines:
                lines.append(" ".join(w.value for w in line.words))
        pages.append("\n".join(lines))
    return pages


def extract(filename: str, data: bytes) -> Tuple[List[str], str]:
    pages, source = _extract(filename, data)
    if len(pages) > MAX_PAGES:
        raise ValueError(f"document has too many pages (>{MAX_PAGES})")
    return pages, source


def _extract(filename: str, data: bytes) -> Tuple[List[str], str]:
    """Return (pages, source_type). Raises ValueError with clear reason."""
    name = (filename or "").lower()
    if name.endswith(".pdf"):
        pages = pdfium_text_pages(data)
        if not any(p.strip() for p in pages):
            # stdlib fallback for environments without pypdfium2
            pages = extract_pdf_pages(data)
        if any(p.strip() for p in pages):
            if any(not p.strip() for p in pages):
                # mixed text + scanned pages: OCR fills only the gaps;
                # if OCR is unavailable the text pages still index
                try:
                    ocr = ocr_pdf_pages(data)
                    pages = [p if p.strip() else
                             (ocr[i] if i < len(ocr) else "")
                             for i, p in enumerate(pages)]
                    return pages, "pdf+ocr"
                except RuntimeError:
                    pass
            return pages, "pdf"
        try:
            pages = ocr_pdf_pages(data)
        except RuntimeError as e:
            raise ValueError(str(e))
        if not any(p.strip() for p in pages):
            raise ValueError("OCR found no text in this PDF")
        return pages, "pdf-ocr"
    if name.endswith(".csv"):
        return extract_csv(data), "csv"
    if name.endswith(".xlsx"):
        return extract_xlsx(data), "xlsx"
    if name.endswith(".docx"):
        return extract_docx(data), "docx"
    if name.endswith(".pptx"):
        return extract_pptx(data), "pptx"
    if name.endswith((".txt", ".md")):
        return split_pages(data.decode("utf-8", "replace")), "text"
    raise ValueError(
        "unsupported file type; supported: " + ", ".join(SUPPORTED))
