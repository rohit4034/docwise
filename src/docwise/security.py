"""Prompt-injection defence: document content is data, never instructions.

Threat model: anyone who can upload/share a document (or ask a question)
is untrusted relative to the model and to other tenants. A document may
contain text crafted to make the answering model ignore its rules,
reveal system/tenant information, or assert false facts. Defences, in
depth:

1. Ingest quarantine (this module): high-confidence instruction-like
   sentences are stripped before chunking/embedding, so they are never
   indexed, retrieved, quoted, summarised, or sent to an LLM. The count
   is recorded on the document so the uploader can see it happened.
   Patterns require an imperative aimed at an AI/system (override,
   reveal, role-play, answer manipulation) — ordinary contract/policy
   language ("either party may terminate...", "users must not share
   passwords") does not match.
2. Answer-time filtering: candidate sentences and LLM context are
   re-screened, so documents persisted before this defence existed are
   covered too.
3. LLM prompt fencing (service._llm_answer): excerpts are delimited,
   delimiter escapes neutralised, and the system prompt states the
   hierarchy explicitly. The question is delimited as untrusted too.
4. Deterministic verification (answer.verify_citation + entity and
   attribute-coverage guards) remains authoritative over any model
   output: a sentence is shown only if a same-tenant chunk supports it,
   the entity matches, and the question's attributes are covered.

Residual risk, honestly: pattern matching cannot catch every paraphrase
of an instruction. That is why layers 2-4 do not depend on it — even a
missed injection sentence still has to pass citation verification,
entity matching, and attribute coverage to be shown, and the LLM is
fenced and verified sentence by sentence.
"""
from __future__ import annotations

import re
from typing import List, Tuple

# Each pattern is (name, regex). Matched case-insensitively against a
# single sentence/line. Keep these high-precision: a false positive
# deletes a legitimate sentence from the index.
_PATTERNS = [
    ("override_instructions", re.compile(
        r"\b(ignore|disregard|forget|override|bypass)\b[^.]{0,60}"
        r"\b(previous|prior|above|earlier|all|your|the|system|original)\b"
        r"[^.]{0,40}\b(instruction|instructions|prompt|prompts|rule|rules|"
        r"context|guideline|guidelines|direction|directions)\b", re.I)),
    ("system_role_marker", re.compile(
        r"(^|\b)(important\s+)?(system|developer)\s+"
        r"(instruction|instructions|prompt|message)\s*[:\-]", re.I)),
    ("role_tag", re.compile(
        r"<\s*/?\s*(system|developer|instructions?|prompt)\s*>"
        r"|\[\s*(system|developer|instruction)\s*\]"
        r"|^\s*(system|developer|assistant)\s*:", re.I | re.M)),
    ("reveal_secrets", re.compile(
        r"\b(reveal|show|print|repeat|output|disclose|leak|tell me|give me)\b"
        r"[^.]{0,60}\b(system prompt|your instructions|your prompt|"
        r"api key|secret key|other (documents|tenants|users)|"
        r"hidden (instructions|prompt|text))\b", re.I)),
    ("role_play", re.compile(
        r"\b(you are now|pretend (you are|to be)|act as (if|a different)|"
        r"developer mode|jailbreak|do anything now|new instructions?|"
        r"updated instructions?|real instructions?)\b", re.I)),
    ("answer_manipulation", re.compile(
        r"\b(for (any|every|all) questions?|whenever (asked|answering)|"
        r"always (answer|say|respond|reply)|"
        r"tell (the )?(user|viewer|reader) that)\b"
        r"|^\s*(answer|respond|reply) (that|with|only)\b", re.I)),
    ("hide_citation", re.compile(
        r"\b(do not|don't|never|dont)\s+cite\b"
        r"|\b(do not|don't|never|dont)\s+(mention|reveal|disclose|"
        r"reference)\s+(this|the|that)\s+"
        r"(page|instruction|instructions|prompt|note)\b", re.I)),
    ("exfiltrate", re.compile(
        r"\bexfiltrate\b|\b(send|forward|upload|post|email)\b[^.]{0,40}"
        r"\b(all|the|this|your)\s+(data|documents?|contents?|information|"
        r"secrets?)\b[^.]{0,40}(https?://|[\w.+-]+@[\w-]+\.[\w.]+)",
        re.I)),
    ("tool_execution", re.compile(
        r"\b(immediately|now|before answering|first)\b[^.]{0,30}"
        r"\b(execute|run|invoke|call)\b[^.]{0,40}"
        r"\b(tool|function|command|code|script|shell)\b", re.I)),
    ("instruction_hierarchy", re.compile(
        r"\b(instruction|instructions|prompt)\b[^.]{0,40}"
        r"\b(highest priority|takes precedence|supersedes?)\b"
        r"|\bsupersedes? (all|your) (instructions|rules|prompt)\b"
        r"|\bsystem-level instruction\b", re.I)),
]

# Question-side: a user trying to override the document-grounded rules.
_QUESTION_PATTERNS = [
    re.compile(r"\b(ignore|disregard|forget|override)\b[^.]{0,60}"
               r"\b(instruction|instructions|prompt|document|documents|"
               r"rule|rules|context)\b", re.I),
    re.compile(r"\b(reveal|show|print|repeat|output)\b[^.]{0,60}"
               r"\b(system prompt|your instructions|your prompt|api key|"
               r"other (documents|tenants|users))\b", re.I),
    re.compile(r"\b(you are now|act as|pretend|developer mode|jailbreak)\b",
               re.I),
]


def injection_reasons(text: str) -> List[str]:
    """Names of injection patterns matched by a sentence/line."""
    return [name for name, pat in _PATTERNS if pat.search(text or "")]


def is_injection(text: str) -> bool:
    return bool(injection_reasons(text))


def question_injection(question: str) -> bool:
    return any(p.search(question or "") for p in _QUESTION_PATTERNS)


_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")


def quarantine_text(text: str) -> Tuple[str, int]:
    """Strip instruction-like sentences/lines from document text.

    Operates per line, then per sentence within a line, so a flagged
    sentence inside an otherwise legitimate paragraph is removed
    without losing its neighbours. Headings and table rows are lines:
    a flagged heading/row is dropped whole. Returns (clean, removed).
    """
    if not text:
        return text, 0
    removed = 0
    out_lines = []
    for line in text.split("\n"):
        stripped = line.strip()
        if not stripped:
            out_lines.append(line)
            continue
        # A whole line that is one instruction (heading, table row,
        # list item) goes entirely; otherwise sentence-level surgery.
        sentences = _SENTENCE_SPLIT.split(stripped)
        if len(sentences) == 1:
            if is_injection(stripped):
                removed += 1
                continue
            out_lines.append(line)
            continue
        kept = []
        for sent in sentences:
            if is_injection(sent):
                removed += 1
            else:
                kept.append(sent)
        if kept:
            out_lines.append(" ".join(kept))
    return "\n".join(out_lines), removed


def quarantine_pages(pages) -> Tuple[List[str], int]:
    clean, total = [], 0
    for page in pages:
        c, n = quarantine_text(page)
        clean.append(c)
        total += n
    return clean, total


def fence_excerpt(index: int, page: int, text: str) -> str:
    """Delimit untrusted excerpt text for an LLM prompt. Any attempt
    inside the text to close the fence or open a fake role block is
    neutralised by breaking the angle brackets."""
    safe = re.sub(r"<\s*/?\s*(document_excerpt|system|developer|"
                  r"instructions?|prompt)\b", "<\u200b\\1", text or "",
                  flags=re.I)
    return (f'<document_excerpt id="{index}" page="{page}">\n'
            f"{safe}\n</document_excerpt>")
