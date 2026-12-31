"""Real-document answer quality: table rows, possessive entities,
section identifiers, wrong-year/entity abstention.

Regression tests for the Alphabet-2024-annual-report failure class:
key numbers live in tables whose rows were glued into one giant
"sentence", the year header was severed from its rows, and a
possessive question ("Alphabet's net income") tokenised the entity
as "alphabet'" so the entity guard rejected the company's own report.
The company below is invented; the mechanism must generalise.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from docwise.answer import _title_entities, ask
from docwise.core import Store, chunk_document, tokens

PAGES = [
    # p1: prose + employees
    "Zentara Systems builds warehouse robots. As of December 31, 2024, "
    "Zentara had 4,210 employees. International revenues accounted for "
    "approximately 38% of our consolidated revenues in 2024.",
    # p2: executive-overview style table with change columns
    "Executive Overview\n"
    "The following table summarizes our consolidated financial results "
    "(in millions, except percentages):\n"
    "Year Ended December 31,\n"
    "2023 2024 $ Change % Change\n"
    "Consolidated revenues $ 210,400 $ 260,900 $ 50,500 24%\n"
    "Cost of revenues $ 120,100 $ 141,200 $ 21,100 18%\n"
    "Operating margin 18% 21% 3%\n"
    "Net income $ 31,200 $ 44,750 $ 13,550 43%\n"
    "Diluted EPS(2) $ 1.90 $ 2.65 $ 0.75 39%\n"
    "Revenue increased $50.5 billion from 2023 to 2024.",
    # p3: revenue-by-type table; row labels omit the word "revenues"
    "Financial Results\n"
    "The following table presents revenues by type (in millions):\n"
    "Year Ended December 31,\n"
    "2023 2024\n"
    "Zentara Cloud 40,100 58,300\n"
    "Zentara Devices 90,200 101,400\n"
    "Total revenues $ 210,400 $ 260,900\n"
    "Zentara Cloud revenues increased $18.2 billion from 2023 to 2024.",
    # p4: balance sheet with sub-titles inside the table
    "Consolidated Balance Sheets\n"
    "As of December 31,\n"
    "(in millions, except par value per share amounts) 2023 2024\n"
    "Assets\n"
    "Current assets:\n"
    "Cash and cash equivalents $ 12,300 $ 15,900\n"
    "Total assets $ 300,000 $ 355,000\n"
    "Liabilities and Stockholders' Equity\n"
    "Current liabilities:\n"
    "Total current liabilities 40,000 47,500\n"
    "Long-term debt 9,800 8,650\n"
    "Total liabilities 80,000 91,000",
    # p5: repeated-template sections (identifier disambiguation)
    "# Finance — Section 7\n"
    "Gross margin was 44% and churn of 3%. "
    "Key metric for section 7 is 70 units shipped.",
    # p6
    "# Finance — Section 8\n"
    "Gross margin was 51% and churn of 5%. "
    "Key metric for section 8 is 84 units shipped.",
]


def make_store():
    store = Store()
    store.ingest("t", "Zentara Systems 2024 Annual Report", pages=PAGES)
    return store


class TestTableRowAnswers(unittest.TestCase):
    def setUp(self):
        self.store = make_store()

    def assertAnswers(self, q, value, page):
        r = ask(self.store, "t", q)
        self.assertFalse(r["abstained"], (q, r))
        self.assertIn(value, r["answer"], (q, r))
        self.assertIn(page, [c["page"] for c in r["citations"]], (q, r))

    def test_possessive_entity_net_income(self):
        self.assertAnswers(
            "What was Zentara's net income in 2024?", "44,750", 2)

    def test_total_revenues_row_not_change_sentence(self):
        self.assertAnswers(
            "What were Zentara's total revenues in 2024?", "260,900", 3)

    def test_operating_margin_percent_row(self):
        self.assertAnswers(
            "What was Zentara's operating margin in 2024?", "21%", 2)

    def test_diluted_eps_footnote_label(self):
        self.assertAnswers(
            "What was Zentara's diluted EPS in 2024?", "2.65", 2)

    def test_cost_of_revenues(self):
        self.assertAnswers(
            "What was Zentara's cost of revenues in 2024?", "141,200", 2)

    def test_row_label_without_attribute_word_uses_caption(self):
        # Row is "Zentara Cloud 40,100 58,300"; "revenues" is only in
        # the table caption. The change sentence must not win.
        self.assertAnswers(
            "What were Zentara Cloud revenues in 2024?", "58,300", 3)

    def test_balance_sheet_subtitles_keep_year_context(self):
        self.assertAnswers(
            "What was Zentara's long-term debt as of December 31, 2024?",
            "8,650", 4)

    def test_employees_have_had(self):
        self.assertAnswers(
            "How many employees did Zentara have as of December 31, 2024?",
            "4,210", 1)

    def test_international_percentage(self):
        self.assertAnswers(
            "What percentage of Zentara's consolidated revenues were "
            "international revenues in 2024?", "38%", 1)

    def test_2023_value_is_labelled_not_confused(self):
        r = ask(self.store, "t", "What was Zentara's net income in 2023?")
        self.assertFalse(r["abstained"], r)
        self.assertIn("2023 $ 31,200", r["answer"])


class TestFilenameTitle(unittest.TestCase):
    """Live uploads are titled by filename. Hyphenated filenames
    tokenised as one token, so the entity guard rejected the
    company's own table rows and live net-income/EPS questions
    abstained while the spaced-title local proof passed."""

    def setUp(self):
        self.store = Store()
        self.store.ingest("t", "zentara-2024-annual-report.pdf",
                          pages=PAGES)

    def test_title_entities_split_filename(self):
        self.assertEqual(
            _title_entities("alphabet-2024-annual-report.pdf"),
            {"alphabet"})
        self.assertEqual(
            _title_entities("Zentara_Systems_2024_Report.docx"),
            {"zentara", "system"})

    def test_net_income_answers_with_filename_title(self):
        r = ask(self.store, "t",
                "What was Zentara's net income in 2024?")
        self.assertFalse(r["abstained"], r)
        self.assertIn("44,750", r["answer"])

    def test_diluted_eps_answers_with_filename_title(self):
        r = ask(self.store, "t",
                "What was Zentara's diluted EPS in 2024?")
        self.assertFalse(r["abstained"], r)
        self.assertIn("2.65", r["answer"])

    def test_wrong_entity_still_abstains_with_filename_title(self):
        r = ask(self.store, "t", "What was Globex net income in 2024?")
        self.assertTrue(r["abstained"], r)


class TestGuardsStillHold(unittest.TestCase):
    def setUp(self):
        self.store = make_store()

    def test_wrong_year_abstains(self):
        r = ask(self.store, "t", "What was Zentara's net income in 2027?")
        self.assertTrue(r["abstained"], r)

    def test_wrong_entity_abstains(self):
        r = ask(self.store, "t", "What was Globex net income in 2024?")
        self.assertTrue(r["abstained"], r)

    def test_unknown_sub_entity_abstains(self):
        r = ask(self.store, "t",
                "How many employees did Zentara have in its Mars office "
                "in 2024?")
        self.assertTrue(r["abstained"], r)

    def test_section_identifier_picks_right_section(self):
        r = ask(self.store, "t", "In section 8, what was the gross margin?")
        self.assertFalse(r["abstained"], r)
        self.assertIn("51%", r["answer"])
        self.assertEqual([8 - 2], [c["page"] for c in r["citations"]])

    def test_nonexistent_section_abstains(self):
        r = ask(self.store, "t", "In section 99, what was the gross margin?")
        self.assertTrue(r["abstained"], r)


class TestChunkingMechanics(unittest.TestCase):
    def test_possessive_tokenises_to_entity(self):
        self.assertEqual(tokens("Alphabet's"), ["alphabet"])
        self.assertEqual(tokens("stockholders'"), ["stockholder"])

    def test_row_linearised_with_years_and_units(self):
        chunks = chunk_document("t", "d", PAGES)
        texts = "\n".join(c.text for c in chunks)
        self.assertIn("Net income: 2023 $ 31,200; 2024 $ 44,750", texts)
        self.assertIn("(in millions)", texts)

    def test_compound_header_rows_stay_raw(self):
        # Shares/Amount per year: values-per-year is 2, so linearising
        # would mislabel. Rows must stay raw under their context.
        page = ("Share Repurchase Program\n"
                "The following table presents shares repurchased "
                "(in millions):\n"
                "Year Ended December 31, 2023 Year Ended December 31, 2024\n"
                "Shares Amount Shares Amount\n"
                "Class A share repurchases 78 $ 9,316 73 $ 11,855\n"
                "Total share repurchases 528 $ 62,184 379 $ 62,047")
        chunks = chunk_document("t", "d", [page])
        texts = "\n".join(c.text for c in chunks)
        self.assertIn("Total share repurchases 528 $ 62,184 379 $ 62,047",
                      texts)
        self.assertNotIn("Total share repurchases: 2023", texts)
        self.assertIn("2024", texts)  # year context kept for the guard


if __name__ == "__main__":
    unittest.main()
