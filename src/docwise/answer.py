"""Cited answering with verification, entity/coverage guards, abstention.

Rule: an answer sentence is shown only if ALL of these hold:
(a) its citation resolves to a real chunk of the same tenant/document;
(b) the chunk text supports the sentence (content-token overlap, and
    every number in the sentence appears in the chunk);
(c) entity guard — if the question names a known entity (a document's
    subject, or a capitalised name), the candidate must be about that
    entity: its document title or its own text must mention it. This
    stops "Beta net revenue retention?" being answered with Acme's
    number from a different document;
(d) attribute-coverage guard — the sentence must cover at least half
    of the question's attribute tokens (question words, entity names
    and numbers excluded; light stemming + typo-tolerant matching).
    This stops "Helios penalty per data breach?" being answered with
    any Helios sentence that merely shares the company name;
(e) numeric guard — a year/quarter/number named in the question must
    appear in the candidate chunk (stops FY2027 forecast questions
    being answered with FY2026 guidance);
(f) the sentence is not instruction-like (docwise.security): document
    content is data, never instructions, even for documents persisted
    before ingest quarantine existed.

Unsupported sentences are dropped; if nothing survives, the system
abstains instead of guessing. Never invent.
"""
from __future__ import annotations

import re
import time
from typing import List, Optional, Set

from .core import NUMBER_RE, Store, approx_tokens, tokens
from .security import is_injection, question_injection

ABSTAIN_THRESHOLD = 0.18
COVERAGE_THRESHOLD = 0.5

_QUESTION_RAW = (
    "what when where which who whom whose why how many much long does do "
    "did is are was were can could should would according document "
    "documents say says tell me please")
_QUESTION_WORDS = {t for w in _QUESTION_RAW.split() for t in tokens(w)}
# Title words that are document-type descriptors, not entities.
_GENERIC_RAW = (
    "series cim financials financial summary msa master services agreement "
    "guide memo scan ocr internal confidential information memorandum "
    "project onboarding lease fy2024 fy2025 fy2026 report deck pitch "
    "annual quarterly type")
# NOTE: cloud/robotics/logistics/services/vendor/warehouse/health are
# deliberately NOT generic: on real documents they are discriminating
# attributes/entities ("Google Cloud revenues" must not be answered by
# the Google advertising row).
# tokens() stems (series->serie, logistics->logistic, helios->helio), so
# the generic set must be stemmed the same way or it never matches.
_GENERIC_TITLE = {t for w in _GENERIC_RAW.split() for t in tokens(w)}
_MONTHS = {t for w in ("january february march april may june july "
                       "august september october november december").split()
           for t in tokens(w)}


def _sentences(text: str) -> List[str]:
    """Answerable units: prose sentences AND table-row lines.
    Splitting only on sentence punctuation glues a whole table between
    two full stops into one unit that matches every question about it;
    line structure (preserved by chunking) is the row boundary."""
    out = []
    for line in text.split("\n"):
        line = line.strip().lstrip("•· ").strip()
        if not line:
            continue
        for s in re.split(r"(?<=[.!?])\s+", line):
            s = s.strip()
            if len(s) > 15 or (len(s) > 8 and any(c.isdigit() for c in s)):
                out.append(s)
    return out


def _stem(tok: str) -> str:
    """Light stemming for coverage matching only (not retrieval):
    termination->terminate, governed->govern, founded/founding->found,
    expires/expire->expir, reaches->reach, employees->employee."""
    irregular = {"paid": "pay", "payment": "pay", "payments": "pay",
                 "held": "hold", "capped": "cap"}
    if tok in irregular:
        return irregular[tok]
    t = tok
    if t.endswith("tion") and len(t) > 5:
        t = t[:-4] + "te"
    for suf in ("ing", "edly", "ed", "es", "s"):
        if t.endswith(suf) and len(t) - len(suf) >= 3:
            t = t[:-len(suf)]
            if suf in ("ing", "ed") and len(t) >= 2 and t[-1] == t[-2]:
                t = t[:-1]  # capped->cap, stopped->stop
            break
    if t.endswith("e") and len(t) > 4:
        t = t[:-1]
    return t


def _edit_distance_le(a: str, b: str, limit: int) -> bool:
    if abs(len(a) - len(b)) > limit:
        return False
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1,
                           prev[j - 1] + (ca != cb)))
        if min(cur) > limit:
            return False
        prev = cur
    return prev[-1] <= limit


# General finance/business synonyms: the question's word need not be
# the document's word ("headcount" vs "employees", "capex" vs "capital
# expenditures"). Stems, matching _stem output.
_SYNONYMS_RAW = {
    "headcount": {"employe", "workforce", "staff"},
    "employe": {"headcount", "workforce"},
    "capex": {"capital", "expenditure"},
    "spend": {"spent", "paid", "expenditure", "cost"},
    "spent": {"spend", "paid"},
    "revenue": {"sale"},
    "sale": {"revenue"},
    "profit": {"income", "earning"},
    "earning": {"income", "profit"},
    "eps": {"eps"},
    "workforce": {"employe", "headcount"},
    "staff": {"employe", "headcount"},
    "customer": {"client"},
    "client": {"customer"},
    "segment": {"segment", "report"},
    "reportable": {"report", "segment"},
}
# Keys/values above are dictionary words; matching happens on stems,
# so normalise both sides through _stem (reportable->reportabl,
# employee->employ, expenditure->expenditur) or entries never fire.
_SYNONYMS = {_stem(k): {_stem(v) for v in vs}
             for k, vs in _SYNONYMS_RAW.items()}


def _token_matches(qtok: str, sentence_stems: Set[str]) -> bool:
    qs = _stem(qtok)
    if qs in sentence_stems:
        return True
    if _SYNONYMS.get(qs, set()) & sentence_stems:
        return True
    # Typo tolerance for longer words: revnue~revenue, liabilty~liability.
    if len(qs) >= 5:
        limit = 1 if len(qs) < 7 else 2
        return any(abs(len(s) - len(qs)) <= limit
                   and _edit_distance_le(qs, s, limit)
                   for s in sentence_stems if len(s) >= 5)
    return False


_FILE_EXTENSIONS = {"pdf", "docx", "doc", "pptx", "ppt", "xlsx",
                    "xls", "csv", "txt", "md"}


def _title_entities(title: str) -> Set[str]:
    # Uploaded documents are titled by filename
    # ("alphabet-2024-annual-report.pdf"), and tokens() keeps hyphens
    # inside a token, so the entity would be the whole hyphenated
    # string and the entity guard would reject every table row in
    # Alphabet's own report (live abstain, 31 Dec 2026; the local
    # proof used the spaced title "Alphabet Inc. 2024 Annual
    # Report", which hid this). Split filename separators first.
    spaced = re.sub(r"[-_./\\]+", " ", title or "")
    return {t for t in tokens(spaced)
            if len(t) >= 3 and t not in _GENERIC_TITLE
            and t not in _FILE_EXTENSIONS
            and not t.isdigit()}


def known_entities(store: Store, tenant_id: str) -> Set[str]:
    out: Set[str] = set()
    for doc in store.docs.get(tenant_id, {}).values():
        out |= _title_entities(doc.title)
    return out


def question_entities(store: Store, tenant_id: str,
                      question: str) -> Set[str]:
    """Entities the question is about: known document subjects named in
    the question (any case, so terse "beta churn?" works), plus
    capitalised names that are not sentence-initial question words
    (so "What is Globex revenue?" is recognised as being about an
    entity the corpus may not contain)."""
    lexicon = known_entities(store, tenant_id)
    found = {t for t in tokens(question) if t in lexicon}
    words = re.findall(r"[A-Za-z][A-Za-z\-']+", question)
    for i, w in enumerate(words):
        low = w.lower()
        stemmed = tokens(low)
        norm = stemmed[0] if stemmed else low
        if norm in _QUESTION_WORDS or norm in _GENERIC_TITLE \
                or norm in _MONTHS:
            continue
        if len(w) <= 2 or w.isupper():
            continue  # acronyms (SOC, II) are attributes, not entities
        if w[0].isupper() and (i > 0 or norm in lexicon):
            found.add(norm)
    return found


def entity_ok(store: Store, tenant_id: str, chunk,
              q_entities: Set[str], sentence: str = "") -> bool:
    """Every questioned entity must be accounted for.

    - Entity in the document title: satisfied for the whole document
      (sentences in Beta's CIM need not repeat "Beta").
    - Any other entity must appear in the sentence or its section
      heading. This stops "Alphabet employees in its Mars office?"
      being answered by a generic Alphabet employee sentence, and
      "Beta churn?" by Initech's churn sentence: a passing mention
      elsewhere in the chunk is not enough.
    - Generic-title document (vendor guide, lease memo): entity may
      be satisfied by a chunk mention ("Acme vendor programme").
    No questioned entity = no constraint."""
    if not q_entities:
        return True
    doc = store.docs.get(tenant_id, {}).get(chunk.doc_id)
    title_ents = _title_entities(doc.title) if doc else set()
    sent_toks = set(tokens(sentence)) | set(tokens(chunk.section))
    for ent in q_entities:
        if ent in title_ents or ent in sent_toks:
            continue
        if not title_ents and ent in set(tokens(chunk.text)):
            continue
        return False
    return True


def attribute_tokens(question: str, q_entities: Set[str]) -> List[str]:
    # Identifier kinds ("section 8", "note 12") are locators handled
    # by the numeric guard, not attributes the sentence must cover.
    id_kinds = set(re.findall(
        r"\b(section|page|chapter|part|item|note|figure|table)"
        r"\s+\d+\b", question.lower()))
    out = []
    for t in tokens(question):
        if t in _QUESTION_WORDS or t in q_entities or t in id_kinds:
            continue
        if t in _GENERIC_TITLE or t in _MONTHS or t in (
                "count", "number", "have", "had", "has",
                "percentage", "percent"):
            continue
        if any(ch.isdigit() for ch in t):
            continue  # numbers/years handled by the numeric guard
        if t not in out:
            out.append(t)
    # "How much did X spend repurchasing shares?" — spend is a light
    # verb; the discriminating attributes are repurchasing/shares.
    if len(out) > 1:
        out = [t for t in out if t not in ("spend", "spent")]
    return out


def coverage(question: str, q_entities: Set[str], sentence: str) -> float:
    """Share of the question's attribute tokens covered by the sentence."""
    attrs = attribute_tokens(question, q_entities)
    if not attrs:
        return 1.0
    stems = {_stem(t) for t in tokens(sentence)}
    hit = sum(1 for a in attrs if _token_matches(a, stems))
    return hit / len(attrs)


def numeric_ok(question: str, chunk_text: str, section: str = "") -> bool:
    """Years/quarters named in the question must appear in the candidate
    chunk (its header context counts: a table row's years live in the
    header line chunking keeps with it). Explicit identifiers —
    "section 37", "note 12", "page 9" — must match the chunk's section
    or text, so a near-identical section 36 cannot answer for 37 and a
    nonexistent section 99 abstains instead of borrowing a neighbour."""
    q = question.lower()
    wanted = set(re.findall(r"\bq[1-4]\b", q))
    wanted |= set(re.findall(r"(?<!\d)(?:19|20)\d\d(?!\d)", q))
    hay = section + "\n" + chunk_text
    if wanted:
        have = set(re.findall(r"\bq[1-4]\b", hay.lower()))
        have |= set(re.findall(r"(?<!\d)(?:19|20)\d\d(?!\d)", hay))
        if not wanted <= have:
            return False
    for kind, num in re.findall(
            r"\b(section|page|chapter|part|item|note|figure|table)"
            r"\s+(\d+)\b", q):
        if not re.search(rf"\b{kind}\s+{num}\b", hay, re.I) \
                and not re.search(rf"(?<!\d){num}(?!\d)", section):
            return False
    return True


def _sentence_year_ok(question: str, sentence: str) -> bool:
    """If the sentence itself names years/quarters, the questioned one
    must be among them. A sentence with no year (raw table row under a
    year header) is judged by the chunk-level guard instead. This
    stops a 2023-only sentence in a chunk that mentions 2024 elsewhere
    from answering a 2024 question."""
    q = question.lower()
    wanted = set(re.findall(r"(?<!\d)(?:19|20)\d\d(?!\d)", q))
    wanted |= set(re.findall(r"\bq[1-4]\b", q))
    if not wanted:
        return True
    have = set(re.findall(r"(?<!\d)(?:19|20)\d\d(?!\d)", sentence))
    have |= set(re.findall(r"\bq[1-4]\b", sentence.lower()))
    return not have or bool(wanted & have)


def _candidate_score(question: str, attrs, cov: float, retrieval: float,
                     sent: str, chunk) -> float:
    """Rank guard-passing sentences. Coverage alone ties constantly on
    real documents (every table mentions revenue); the discriminators
    are exact attribute phrase, questioned year inside the sentence,
    a numeric value when the question asks for one, section match,
    and not being a giant glued-together block."""
    score = 2.0 * cov + retrieval
    low = " " + " ".join(_stem(t) for t in tokens(sent)) + " "
    phrase = " ".join(_stem(t) for t in attrs)
    if len(attrs) >= 2 and f" {phrase} " in low:
        score += 0.35
        if low.strip().startswith(phrase):
            score += 0.2  # table-row label match
    years = set(re.findall(r"(?<!\d)(?:19|20)\d\d(?!\d)", question))
    if years and years & set(re.findall(
            r"(?<!\d)(?:19|20)\d\d(?!\d)", sent)):
        score += 0.15
    # Table-row label that is exactly / a prefix of the attribute
    # phrase ("Cost of revenues:", "Google Cloud:" under a revenues
    # caption) is the strongest level-answer signal there is.
    if ":" in sent:
        label_toks = tokens(sent.split(":", 1)[0])
        if cov >= 1.0 and label_toks and (
                label_toks == attrs
                or attrs[:len(label_toks)] == label_toks):
            score += 0.7
    # Explicit year->value pairing from linearised rows.
    if years and re.search(
            r"\b(?:" + "|".join(years) + r")\s+\$?\(?\d", sent):
        score += 0.2
    # "X increased $13B from 2023 to 2024" answers a change question,
    # not a level question.
    # Delta pattern only: "increased $4.6B from...", "grew by 12%",
    # "increased from 2023 to 2024". "Grew to $12M in 2025" is a level.
    if re.search(r"\b(increased|decreased|grew|declined|rose|fell)"
                 r"\s+(by\s+)?(\$|\d|from\b)", sent.lower()) \
            and not re.search(
            r"\b(increase|decrease|change|growth|grow|decline)\b",
            question.lower()):
        score -= 0.8
    # Table-intro sentences ("... were as follows:", "the following
    # table presents...") point at values, they are not values.
    if re.search(r"\b(as follows|following table|presents|"
                 r"summarizes)\b", sent.lower()):
        score -= 0.4
    # Row label longer than the attribute phrase is a sub-item
    # ("Operating cash flows used for operating leases").
    if ":" in sent:
        label_toks = tokens(sent.split(":", 1)[0])
        if len(label_toks) > len(attrs) \
                and label_toks[:len(attrs)] == attrs:
            score -= 0.35
    asks_number = bool(re.search(
        r"\b(how much|how many|how long|what was|what were|"
        r"percentage|percent|rate|margin|total|cap|price|cost|fee)\b",
        question.lower()))
    has_number = bool(re.search(
        r"\$\s?\d|\d[\d,]*(?:\.\d+)?\s*(?:%|billion|million|"
        r"thousand)\b|(?<!\d)\d{1,3}(?:,\d{3})+\b|\b\d+\.\d+\b",
        sent))
    if asks_number:
        score += 0.2 if has_number else -0.3
        if re.search(r"\b(does not|do not|is not|are not|not apply|"
                     r"no longer|never)\b", sent.lower()):
            score -= 0.4  # negation/exception, not the value itself
    elif re.search(r"\b(does not|do not|is not|are not|not allocated|"
                   r"not apply|no longer|never)\b", sent.lower()) \
            and not re.search(r"\b(not|no|never)\b", question.lower()):
        score -= 0.35  # negated statement rarely answers a plain question
    sec_toks = {_stem(t) for t in tokens(chunk.section)}
    q_toks = {_stem(t) for t in tokens(question)}
    if sec_toks & q_toks:
        score += 0.1 * len(sec_toks & q_toks)
    if len(sent) > 220:
        score -= 0.2
    if len(attrs) >= 2 and low.count(f" {phrase} ") > 1:
        score -= 0.3  # heading glued onto prose, repeated phrase
    if len(sent.split()) <= 4 and not has_number:
        score -= 0.5  # heading fragment, not an answer sentence
    if sent[:1].islower():
        score -= 0.3  # wrapped-label fragment, not a standalone row
    return score


def verify_citation(store: Store, tenant_id: str, chunk_id: str,
                    sentence: str) -> bool:
    """Resolve + support check. Cross-tenant chunk ids never resolve.
    Instruction-like sentences never verify, whatever they cite."""
    if is_injection(sentence):
        return False
    chunk = next((c for c in store.chunks.get(tenant_id, [])
                  if c.chunk_id == chunk_id), None)
    if chunk is None:
        return False
    sent_toks, chunk_toks = set(tokens(sentence)), set(tokens(chunk.text))
    if not sent_toks:
        return False
    if len(sent_toks & chunk_toks) / len(sent_toks) < 0.6:
        return False
    def nums(text):
        return {n.replace(",", "").strip().rstrip(".")
                for n in NUMBER_RE.findall(text)}
    return nums(sentence) <= nums(chunk.text)


def ask(store: Store, tenant_id: str, question: str,
        doc_id: Optional[str] = None, max_sentences: int = 3,
        allowed_doc_ids=None) -> dict:
    t0 = time.time()
    cache_key = f"{tenant_id}|{doc_id or '*'}|{sorted(allowed_doc_ids) if allowed_doc_ids is not None else '*'}|{question.strip().lower()}"
    if cache_key in store.cache:
        hit = dict(store.cache[cache_key])
        hit["cached"] = True
        return hit

    q_entities = question_entities(store, tenant_id, question)
    hits = store.search(tenant_id, question, top_k=60, doc_id=doc_id,
                        allowed_doc_ids=allowed_doc_ids)
    result = {"question": question, "abstained": True, "answer": None,
              "citations": [], "cached": False}
    if question_injection(question):
        # The question tries to override document-grounded answering.
        # We do not obey it; we still answer the factual part from the
        # documents if (and only if) the guards below pass, and flag it.
        result["question_injection_detected"] = True
    # No raw-score abstention gate: hybrid scores are not calibrated
    # across embedding backends (hashing vs HF vs dimension-mismatch
    # fallback), so a fixed threshold abstains on answerable questions
    # whenever the backend shifts. Abstention comes from the guards:
    # no candidate passing entity/coverage/numeric/verification means
    # abstain, whatever the retrieval score was.
    if hits:
        candidates = []
        attrs = attribute_tokens(question, q_entities)
        for chunk, score in hits:
            if not numeric_ok(question, chunk.text, chunk.section):
                continue
            for sent in _sentences(chunk.text):
                if is_injection(sent):
                    continue
                if not entity_ok(store, tenant_id, chunk, q_entities, sent):
                    continue
                # Header context only: caption/header lines chunking
                # puts at the top of a table chunk. Scanning the whole
                # chunk would let any sentence borrow attributes from
                # unrelated lines.
                context = " ".join(
                    ln for ln in chunk.text.split("\n")[:3]
                    if len(ln) < 180 and (
                        "table" in ln.lower()
                        or ln.rstrip().endswith(":")
                        or (len(ln.split()) <= 10 and re.search(
                            r"(?<!\d)(?:19|20)\d\d(?!\d)", ln))))
                cov = coverage(question, q_entities,
                               sent + " " + context)
                # With <=2 attribute tokens, half coverage means the
                # discriminating attribute is missing ("Beta gross
                # margin" vs an EBITDA-margin sentence): require all.
                # With more attributes, half is enough ("which state
                # law governs the agreement" -> agreement + law).
                floor = 1.0 if len(attrs) <= 2 else COVERAGE_THRESHOLD
                if cov < floor:
                    continue
                if not _sentence_year_ok(question, sent):
                    continue
                rank = _candidate_score(question, attrs, cov, score,
                                        sent, chunk)
                # Sentence-native coverage beats borrowed context
                # coverage (caption/section) at equal total coverage.
                rank += 0.15 * coverage(question, q_entities, sent)
                candidates.append((rank, cov, sent, chunk))
        # Best coverage first; retrieval score breaks ties. Extra
        # sentences must be near-best coverage and from the same
        # document, otherwise they are citation noise.
        candidates.sort(key=lambda x: -x[0])
        if candidates and getattr(store, "_embed_passages", None) \
                and getattr(store, "_embed_query", None):
            try:
                from .core import cosine
                top = candidates[:30]
                qv = store._embed_query(question)
                vecs = store._embed_passages([c[2] for c in top])
                rescored = [(rank + 0.6 * max(0.0, cosine(qv, v)),
                             cov, sent, chunk)
                            for (rank, cov, sent, chunk), v
                            in zip(top, vecs)]
                candidates = sorted(rescored + candidates[30:],
                                    key=lambda x: -x[0])
            except Exception:
                pass  # rerank is an enhancement, never a dependency
        chosen, seen = [], set()
        for rank, cov, sent, chunk in candidates:
            if sent in seen:
                continue
            if chosen and (rank < candidates[0][0] - 0.02
                           or chunk.chunk_id != chosen[0][1].chunk_id):
                continue
            if not verify_citation(store, tenant_id, chunk.chunk_id, sent):
                continue
            seen.add(sent)
            chosen.append((sent, chunk))
            if len(chosen) >= max_sentences:
                break
        if chosen:
            result["abstained"] = False
            result["answer"] = " ".join(
                f"{sent} [{store.docs[tenant_id][c.doc_id].title}, p.{c.page}]"
                for sent, c in chosen)
            result["citations"] = [
                {"doc_id": c.doc_id, "title": store.docs[tenant_id][c.doc_id].title,
                 "page": c.page, "section": c.section, "chunk_id": c.chunk_id}
                for _, c in chosen]
    store.cache[cache_key] = dict(result)
    store.costs.record("question", tenant_id, doc_id or "*",
                       approx_tokens(question) + approx_tokens(result["answer"] or ""),
                       "small", (time.time() - t0) * 1000)
    return result
