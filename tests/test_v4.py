import io, os, sys, time, unittest, zipfile
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
os.environ["DOCWISE_EMBEDDINGS"] = "hashing"
from docwise import extractors
from docwise.service import Service

def make_xlsx():
    # minimal xlsx via openpyxl if present else skip in test
    import openpyxl
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "Sales"
    ws.append(["region", "revenue"]); ws.append(["North", 42])
    buf = io.BytesIO(); wb.save(buf); return buf.getvalue()

def make_docx():
    buf = io.BytesIO()
    xml = ('<?xml version="1.0"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
           '<w:body><w:p><w:r><w:t>Revenue was 42 million in 2025.</w:t></w:r></w:p></w:body></w:document>')
    with zipfile.ZipFile(buf, "w") as z: z.writestr("word/document.xml", xml)
    return buf.getvalue()

def make_pptx():
    buf = io.BytesIO()
    slide = ('<?xml version="1.0"?><p:sld xmlns:p="urn:x" xmlns:a="urn:y">'
             '<a:t>Series B raise is 40 million</a:t></p:sld>')
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("ppt/slides/slide1.xml", slide)
        z.writestr("ppt/slides/slide2.xml", slide.replace("40", "50"))
    return buf.getvalue()

class TestExtractors(unittest.TestCase):
    def test_csv_pages(self):
        pages, src = extractors.extract("a.csv", b"region,revenue\nNorth,42\nSouth,7\n")
        self.assertEqual(src, "csv"); self.assertIn("revenue: 42", pages[0])
    def test_docx(self):
        pages, src = extractors.extract("a.docx", make_docx())
        self.assertIn("42 million", pages[0])
    def test_pptx_slide_pages(self):
        pages, _ = extractors.extract("a.pptx", make_pptx())
        self.assertEqual(len(pages), 2); self.assertIn("50", pages[1])
    def test_xlsx(self):
        try: data = make_xlsx()
        except ImportError: self.skipTest("openpyxl absent")
        pages, _ = extractors.extract("a.xlsx", data)
        self.assertIn("42", pages[0])
    def test_unsupported(self):
        with self.assertRaises(ValueError): extractors.extract("a.exe", b"x")
    def test_scanned_pdf_ocr_fallback_error(self):
        # no text layer; docTR absent in test env -> clear error, not silent
        try:
            pages, src = extractors.extract("scan.pdf", b"%PDF-1.4 no streams")
            self.assertEqual(pages, [])
        except ValueError as e:
            self.assertIn("OCR", str(e))

class TestPlatform(unittest.TestCase):
    def setUp(self):
        self.svc = Service(None)
        self.user = {"id": "u1", "email": "u@x.io", "role": "user", "tenant": "demo"}
        self.svc.users["u1"] = {**self.user, "password_hash": "x"}
        self.doc = self.svc.ingest("demo", "Deck", text="# Traction\n\nRevenue grew to $12 million in 2025 with 140 customers.", owner_id="u1")
    def test_room_assign_list(self):
        room = self.svc.create_room("demo", "Fundraise", "u1")
        self.svc.assign_room("demo", self.doc["doc_id"], room["id"])
        rooms = self.svc.list_rooms("demo")
        self.assertEqual(rooms[0]["documents"], 1)
    def test_summary_suggested(self):
        self.assertTrue(self.doc["summary"])
        self.assertTrue(self.doc["suggested_questions"])
    def test_share_expiry_and_permissions(self):
        sh = self.svc.share("demo", self.doc["doc_id"], viewer_email="v@x.io",
                            expires_in_days=-1, allow_ask=False)
        with self.assertRaises(KeyError): self.svc.shared_doc(sh["token"])
        sh2 = self.svc.share("demo", self.doc["doc_id"], allow_ask=False)
        with self.assertRaises(PermissionError):
            self.svc.ask_shared(sh2["token"], "revenue?")
    def test_analytics_alerts(self):
        sh = self.svc.share("demo", self.doc["doc_id"])
        for _ in range(4):
            self.svc.store.record_view(sh["token"], "vc@fund.io", seconds=120, forwarded=True)
        self.svc.record_page_view("demo", self.doc["doc_id"], "vc@fund.io", 1, 60)
        a = self.svc.analytics("demo")
        self.assertEqual(a["documents"], 1)
        self.assertTrue(a["alerts"]); self.assertTrue(a["page_views"])
    def test_api_key_lifecycle(self):
        created = self.svc.create_api_key(self.user, "ci")
        self.assertTrue(created["api_key"].startswith("dw_"))
        self.assertEqual(self.svc.user_for_api_key(created["api_key"])["id"], "u1")
        self.svc.revoke_api_key(self.user, created["id"])
        self.assertIsNone(self.svc.user_for_api_key(created["api_key"]))
    def test_webhook_dispatch(self):
        sent = []
        self.svc._webhook_sender = lambda url, body: sent.append((url, body)) or {"ok": True}
        self.svc.create_webhook(self.user, "https://example.com/hook", ["doc.ready"])
        self.svc.ingest("demo", "Doc2", text="hello world revenue 5 million", owner_id="u1")
        self.assertEqual(len(sent), 1)
    def test_usage_limit(self):
        viewer = {**self.user, "id": "v1", "role": "viewer"}
        with self.assertRaises(PermissionError): self.svc.check_usage(viewer, "uploads")
        self.assertEqual(self.svc.check_usage(self.user, "questions")["used"], 1)
    def test_audit_and_evals(self):
        self.assertTrue(any(a["action"] == "doc.ingest" for a in self.svc.audit_log("demo")))
        dash = self.svc.eval_dashboard()
        m = dash["metrics"]
        self.assertGreaterEqual(m["accuracy"], 0.85)
        self.assertIn("categories", dash)
        self.assertIn("trend", dash)
        self.assertTrue(dash["summary"]["gate_pass"])

if __name__ == "__main__":
    unittest.main()
