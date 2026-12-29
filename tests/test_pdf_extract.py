import os, sys, types, unittest
from unittest import mock
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
os.environ["DOCWISE_EMBEDDINGS"] = "hashing"
from docwise import extractors


def fake_pdfium(page_texts):
    """Stub pypdfium2 module whose PdfDocument yields the given pages."""
    mod = types.ModuleType("pypdfium2")

    class TextPage:
        def __init__(self, t): self._t = t
        def get_text_range(self): return self._t
        def close(self): pass

    class Page:
        def __init__(self, t): self._t = t
        def get_textpage(self): return TextPage(self._t)
        def close(self): pass

    class PdfDocument:
        def __init__(self, data): self._pages = [Page(t) for t in page_texts]
        def __iter__(self): return iter(self._pages)
        def close(self): pass

    mod.PdfDocument = PdfDocument
    return mod


class TestPdfTextLayer(unittest.TestCase):
    def test_pdfium_text_preferred_no_ocr(self):
        # real generators emit hex glyph strings the stdlib parser misses;
        # PDFium text must be used and OCR never invoked
        with mock.patch.dict(sys.modules,
                             {"pypdfium2": fake_pdfium(["Revenue 42", "Costs 7"])}), \
             mock.patch.object(extractors, "ocr_pdf_pages",
                               side_effect=AssertionError("OCR called")):
            pages, src = extractors.extract("deck.pdf", b"%PDF-1.4 hex glyphs")
        self.assertEqual(src, "pdf")
        self.assertEqual(pages, ["Revenue 42", "Costs 7"])

    def test_empty_pages_keep_placeholders(self):
        with mock.patch.dict(sys.modules,
                             {"pypdfium2": fake_pdfium(["p1", "", "p3"])}), \
             mock.patch.object(extractors, "ocr_pdf_pages",
                               side_effect=RuntimeError("no ocr")):
            pages, src = extractors.extract("deck.pdf", b"%PDF-1.4")
        self.assertEqual(src, "pdf")  # text pages index even without OCR
        self.assertEqual(pages, ["p1", "", "p3"])  # page numbers unshifted

    def test_mixed_pdf_ocr_fills_gaps_only(self):
        with mock.patch.dict(sys.modules,
                             {"pypdfium2": fake_pdfium(["p1", "", "p3"])}), \
             mock.patch.object(extractors, "ocr_pdf_pages",
                               return_value=["x", "scanned p2", "y"]):
            pages, src = extractors.extract("deck.pdf", b"%PDF-1.4")
        self.assertEqual(src, "pdf+ocr")
        self.assertEqual(pages, ["p1", "scanned p2", "p3"])

    def test_scanned_only_goes_to_ocr(self):
        with mock.patch.dict(sys.modules,
                             {"pypdfium2": fake_pdfium(["", ""])}), \
             mock.patch.object(extractors, "ocr_pdf_pages",
                               return_value=["scan1", "scan2"]):
            pages, src = extractors.extract("scan.pdf", b"%PDF-1.4")
        self.assertEqual((pages, src), (["scan1", "scan2"], "pdf-ocr"))

    def test_scanned_no_ocr_clear_error(self):
        with mock.patch.dict(sys.modules,
                             {"pypdfium2": fake_pdfium([""])}), \
             mock.patch.object(extractors, "ocr_pdf_pages",
                               side_effect=RuntimeError(
                                   "scanned PDF needs OCR (missing: cv2)")):
            with self.assertRaises(ValueError) as cm:
                extractors.extract("scan.pdf", b"%PDF-1.4")
        self.assertIn("needs OCR", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
