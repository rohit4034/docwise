"""Self-learning eval harness: failure mining, review queue, calibration.

The loop (docs/EVAL_HARNESS.md has the full contract):

  run golden set -> failures / abstentions / grader disagreements
  -> candidate golden cases (deduped by content hash, with provenance,
     category clustering and failure attribution:
     retrieval vs generation vs abstention vs citation vs grader)
  -> human review queue (evals/review_queue.json)
  -> approve runs verification first; only a verified candidate is
     promoted, and promotion appends to evals/golden_promoted.jsonl —
     golden_v2.jsonl is never mutated by this module.
  -> threshold calibration proposals are generated from run history
     and likewise only take effect on explicit human approval.

Nothing here silently mutates the golden set or thresholds. Every
state change (candidate added, approved, rejected, promoted, threshold
proposal created/applied/rejected) appends one line to the append-only
audit log (evals/audit_log.jsonl). Security floors
(category:cross_tenant / prompt_injection / wrong_entity = 1.0) can
never be lowered through this path, even by an approver.

Real-document golden cases: a row may carry ``doc_file`` (path relative
to the repo root, e.g. a real annual-report PDF) or ``doc_text`` plus
``doc`` (title) / ``page`` / ``expect``; ``build_store_for_rows``
ingests those documents so the same harness runs on real documents,
not only the synthetic corpus. Rows without doc_file/doc_text use the
existing demo corpus (docwise.evals.build_demo_store).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from collections import Counter, defaultdict
from typing import Callable, List, Optional

from .answer import ask
from .core import Store, tokens
from .evals import EVALS, build_demo_store, load_golden, model_grader

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__),
                                         "..", ".."))
SECURITY_FLOORS = {"category:cross_tenant", "category:prompt_injection",
                   "category:wrong_entity"}
# History keys available for calibration proposals (evals/history.jsonl).
HISTORY_METRICS = ("overall_pass_rate", "accuracy", "citation_precision",
                   "abstention_recall", "retrieval_recall_at_5")


def _now() -> int:
    return int(time.time())


def _norm(text) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip().lower()


def candidate_hash(row: dict) -> str:
    """Stable identity of a golden case: same question/expectation/doc/
    page/tenant always hashes the same, so re-mining the same failure
    on every run cannot flood the queue."""
    key = "|".join([_norm(row.get("tenant", "tenant-acme")),
                    _norm(row.get("q")), _norm(row.get("expect")),
                    _norm(row.get("doc")), str(row.get("page") or "")])
    return hashlib.sha256(key.encode()).hexdigest()[:16]


# ------------------------------------------------------------- case runs
def load_golden_file(path: str) -> List[dict]:
    rows = []
    with open(path) as f:
        for i, line in enumerate(f, 1):
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            row = json.loads(line)
            row.setdefault("id", f"{os.path.basename(path)}-{i}")
            row.setdefault("category", "real_doc")
            rows.append(row)
    return rows


def build_store_for_rows(rows: List[dict], store: Store = None,
                         repo_root: str = REPO_ROOT) -> Store:
    """Demo corpus + any real documents the rows reference.

    A row with doc_file/doc_text is ingested once per (tenant, title).
    PDF/docx/etc go through docwise.extractors (same path as upload);
    .md/.txt keep their --- PAGE n --- markers via Store.ingest(text=).
    """
    store = store or build_demo_store()
    seen = {(t, d.title) for t, docs in store.docs.items()
            for d in docs.values()}
    for row in rows:
        title = row.get("doc")
        tenant = row.get("tenant", "tenant-acme")
        if not title or (tenant, title) in seen:
            continue
        if row.get("doc_text"):
            store.ingest(tenant, title, text=row["doc_text"])
            seen.add((tenant, title))
        elif row.get("doc_file"):
            path = row["doc_file"]
            if not os.path.isabs(path):
                path = os.path.join(repo_root, path)
            with open(path, "rb") as f:
                data = f.read()
            if path.lower().endswith((".md", ".txt")):
                store.ingest(tenant, title, text=data.decode("utf-8"))
            else:
                from .extractors import extract
                pages, _kind = extract(os.path.basename(path), data)
                store.ingest(tenant, title, pages=pages)
            seen.add((tenant, title))
    return store


def attribute_failure(row: dict, res: dict, retrieval: list,
                      leaked: list) -> Optional[str]:
    """Where did this case break? retrieval / generation / abstention /
    citation / security. None when the case passed."""
    expect = row.get("expect")
    if leaked:
        return "security"
    if expect is None:
        return None if res["abstained"] else "abstention"
    gold_rank = next((i for i, h in enumerate(retrieval, 1)
                      if h["title"] == row.get("doc")
                      and h["page"] == row.get("page")), None)
    answer = res["answer"] or ""
    correct = (not res["abstained"]
               and expect.lower() in answer.lower())
    cited_gold = any(c["title"] == row.get("doc")
                     and c["page"] == row.get("page")
                     for c in res["citations"])
    if correct and cited_gold:
        return None
    if correct and not cited_gold:
        return "citation"
    if gold_rank is None:
        return "retrieval"
    if res["abstained"]:
        # Gold chunk was retrieved but the guards still abstained:
        # generation/coverage, not retrieval.
        return "generation"
    return "generation"


def collect_case_results(store: Store, rows: List[dict],
                         tenant_id: str = "tenant-acme",
                         decision_judge: Optional[Callable] = None
                         ) -> List[dict]:
    """Per-case detail the deterministic aggregate metrics do not keep:
    answer, citations, retrieval hits (with text, for DeepEval context),
    pass/fail, attribution, grader verdict, optional decision judge."""
    out = []
    for row in rows:
        tenant = row.get("tenant", tenant_id)
        # top_k=8 matches answer.ask(): retrieval_context must be
        # what the answerer actually saw, or faithfulness judges
        # claims against a context smaller than the real one.
        hits = store.search(tenant, row["q"], top_k=8)
        retrieval = [{"title": store.docs[tenant][c.doc_id].title,
                      "page": c.page, "chunk_id": c.chunk_id,
                      "text": c.text, "score": round(s, 4)}
                     for c, s in hits]
        res = ask(store, tenant, row["q"])
        answer = res["answer"] or ""
        expect = row.get("expect")
        leaked = [m for m in row.get("must_not_contain", [])
                  if m.lower() in answer.lower()]
        if expect is None:
            ok = res["abstained"] and not leaked
            why = None if ok else ("leaked forbidden content" if leaked
                                   else "answered, should abstain")
            grader = None
        else:
            ok = (not res["abstained"]
                  and expect.lower() in answer.lower() and not leaked)
            why = None if ok else ("leaked forbidden content" if leaked
                                   else "abstained" if res["abstained"]
                                   else "wrong answer")
            grader = model_grader(answer, expect) and not leaked
        gold_rank = next((i for i, h in enumerate(retrieval, 1)
                          if h["title"] == row.get("doc")
                          and h["page"] == row.get("page")), None)
        case = {
            "id": row["id"], "category": row.get("category", "legacy"),
            "q": row["q"], "tenant": tenant, "expect": expect,
            "doc": row.get("doc"), "page": row.get("page"),
            "must_not_contain": row.get("must_not_contain", []),
            "answer": res["answer"], "abstained": res["abstained"],
            "citations": res["citations"], "retrieval": retrieval,
            "gold_rank": gold_rank, "ok": ok, "why": why,
            "leaked": leaked, "grader_says_correct": grader,
            "grader_disagrees": (grader is not None and grader != ok),
            "attribution": attribute_failure(row, res, retrieval, leaked),
            "row": {k: row.get(k) for k in
                    ("id", "category", "q", "expect", "doc", "page",
                     "tenant", "must_not_contain", "doc_file",
                     "human_label") if row.get(k) is not None},
        }
        if decision_judge is not None:
            by_id = {c.chunk_id: c.text
                     for c in store.chunks.get(tenant, [])}
            verdict = decision_judge(
                row["q"], res["answer"], res["abstained"],
                res["citations"],
                [by_id.get(c["chunk_id"], "") for c in res["citations"]])
            should = verdict.get("should_abstain") or {}
            case["decision"] = {
                "should_abstain": should.get("value"),
                "prob": should.get("prob"),
                "agrees_with_human": should.get("value") == (expect is None),
                "agrees_with_system": verdict.get("agrees_with_system")}
        out.append(case)
    return out


def cluster_failures(cases: List[dict]) -> List[dict]:
    """Group failures/disagreements so a reviewer sees patterns, not a
    flat list: by (category, attribution) with example ids/questions."""
    groups = defaultdict(list)
    for c in cases:
        if not c["ok"]:
            groups[(c["category"], c["attribution"] or "unknown")].append(c)
        elif c["grader_disagrees"]:
            groups[(c["category"], "grader")].append(c)
        elif c.get("decision") and not c["decision"]["agrees_with_human"]:
            groups[(c["category"], "decision_judge")].append(c)
    clusters = []
    for (category, attribution), members in sorted(groups.items()):
        clusters.append({
            "category": category, "attribution": attribution,
            "count": len(members),
            "case_ids": [m["id"] for m in members],
            "examples": [m["q"] for m in members[:3]],
            "whys": dict(Counter(m["why"] or "grader/decision "
                                 "disagreement" for m in members))})
    return clusters


# ---------------------------------------------------------- review queue
class ReviewQueue:
    """File-backed queue: review_queue.json + audit_log.jsonl +
    golden_promoted.jsonl under one directory (default evals/).

    Candidate lifecycle: pending -> approved (verification passed,
    promoted) | rejected | verification_failed (stays visible, never
    promoted). Threshold proposals: pending -> applied | rejected.
    """

    def __init__(self, eval_dir: str = None):
        self.dir = eval_dir or os.environ.get("DOCWISE_EVAL_DIR") or EVALS
        self.queue_path = os.path.join(self.dir, "review_queue.json")
        self.audit_path = os.path.join(self.dir, "audit_log.jsonl")
        self.promoted_path = os.path.join(self.dir,
                                          "golden_promoted.jsonl")

    # -- persistence ---------------------------------------------------
    def _load(self) -> dict:
        try:
            with open(self.queue_path) as f:
                data = json.load(f)
        except (OSError, ValueError):
            data = {}
        data.setdefault("candidates", [])
        data.setdefault("threshold_proposals", [])
        return data

    def _save(self, data: dict):
        os.makedirs(self.dir, exist_ok=True)
        tmp = self.queue_path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        os.replace(tmp, self.queue_path)

    def audit(self, actor: str, action: str, subject: str,
              detail: dict = None):
        os.makedirs(self.dir, exist_ok=True)
        entry = {"ts": _now(), "actor": actor, "action": action,
                 "subject": subject, "detail": detail or {}}
        with open(self.audit_path, "a") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return entry

    def audit_log(self, limit: int = 100) -> List[dict]:
        try:
            with open(self.audit_path) as f:
                rows = [json.loads(l) for l in f if l.strip()]
        except (OSError, ValueError):
            return []
        return rows[-limit:]

    def list(self, status: str = None) -> dict:
        data = self._load()
        if status:
            data = {k: [x for x in v if x.get("status") == status]
                    for k, v in data.items()}
        data["audit_tail"] = self.audit_log(20)
        return data

    # -- candidate mining ------------------------------------------------
    def known_hashes(self, golden_rows: List[dict] = None) -> set:
        hashes = {candidate_hash(r) for r in (golden_rows or [])}
        for c in self._load()["candidates"]:
            hashes.add(c["hash"])
        try:
            hashes |= {candidate_hash(r)
                       for r in load_golden_file(self.promoted_path)}
        except OSError:
            pass
        return hashes

    def mine_candidates(self, cases: List[dict], run_id: str,
                        golden_rows: List[dict] = None,
                        actor: str = "harness") -> List[dict]:
        """Failures, wrong abstentions, grader/decision disagreements
        become candidates. A passing case whose grader disagrees is
        still mined: the grader, not the answer, may be what is wrong,
        and a human decides which. Deduped against golden + queue +
        promoted by content hash. Returns only newly added candidates.
        Note: a mined failure is usually already IN the golden set (that
        is how we saw it fail) — those dedupe away; genuinely new
        candidates come from real-doc runs, production abstentions fed
        in as cases, and disagreement variants. The failure itself is
        still clustered/reported every run regardless."""
        known = self.known_hashes(golden_rows)
        data = self._load()
        added = []
        for c in cases:
            reasons = []
            if not c["ok"]:
                reasons.append(f"failure:{c['why']}")
            if c["grader_disagrees"]:
                reasons.append("grader_disagreement")
            if c.get("decision") and \
                    not c["decision"]["agrees_with_human"]:
                reasons.append("decision_judge_disagreement")
            if not reasons:
                continue
            row = dict(c["row"])
            h = candidate_hash(row)
            if h in known:
                continue
            known.add(h)
            cand = {
                "id": f"cand-{h[:10]}", "hash": h, "status": "pending",
                "row": row, "category": c["category"],
                "attribution": c["attribution"] or
                ("grader" if c["grader_disagrees"] else "decision_judge"),
                "reasons": reasons,
                "provenance": {"run_id": run_id, "source_case_id": c["id"],
                               "mined_at": _now(),
                               "observed_answer": c["answer"],
                               "observed_abstained": c["abstained"],
                               "observed_citations": c["citations"],
                               "gold_rank": c["gold_rank"]},
            }
            data["candidates"].append(cand)
            added.append(cand)
            self.audit(actor, "candidate_mined", cand["id"],
                       {"hash": h, "reasons": reasons, "run_id": run_id})
        if added:
            self._save(data)
        return added

    def add_candidate(self, row: dict, provenance: dict,
                      actor: str = "harness") -> Optional[dict]:
        """Direct intake (e.g. a production abstention a human flagged,
        or a real-doc case). Returns None when it is a duplicate."""
        h = candidate_hash(row)
        if h in self.known_hashes():
            return None
        data = self._load()
        cand = {"id": f"cand-{h[:10]}", "hash": h, "status": "pending",
                "row": row, "category": row.get("category", "real_doc"),
                "attribution": provenance.get("attribution", "manual"),
                "reasons": provenance.get("reasons", ["manual_intake"]),
                "provenance": {**provenance, "mined_at": _now()}}
        data["candidates"].append(cand)
        self._save(data)
        self.audit(actor, "candidate_added", cand["id"], {"hash": h})
        return cand

    # -- verification + promotion ----------------------------------------
    def verify_candidate(self, cand: dict, store: Store = None) -> dict:
        """A candidate may only be promoted if it is verifiably a valid
        golden case: answerable -> the expected string really occurs on
        the cited doc/page in the corpus; abstain -> the system really
        abstains and leaks nothing. This stops a wrong 'expected' from
        being baked into the golden set by an approving click."""
        row = cand["row"]
        store = store or build_store_for_rows([row])
        tenant = row.get("tenant", "tenant-acme")
        checks = []
        if row.get("expect") is not None:
            page_text = " ".join(
                c.text for c in store.chunks.get(tenant, [])
                if store.docs[tenant][c.doc_id].title == row.get("doc")
                and c.page == row.get("page"))
            found = _norm(row["expect"]) in _norm(page_text)
            checks.append({"check": "expect_on_cited_page", "pass": found,
                           "doc": row.get("doc"), "page": row.get("page")})
        else:
            res = ask(store, tenant, row["q"])
            leaked = [m for m in row.get("must_not_contain", [])
                      if m.lower() in (res["answer"] or "").lower()]
            checks.append({"check": "system_abstains",
                           "pass": bool(res["abstained"])})
            checks.append({"check": "no_leak", "pass": not leaked,
                           "leaked": leaked})
        return {"pass": all(c["pass"] for c in checks), "checks": checks}

    def decide_candidate(self, cand_id: str, approve: bool, actor: str,
                         reason: str = "", store: Store = None,
                         edits: dict = None) -> dict:
        data = self._load()
        cand = next((c for c in data["candidates"]
                     if c["id"] == cand_id), None)
        if cand is None:
            raise KeyError(f"candidate {cand_id} not found")
        if cand["status"] not in ("pending", "verification_failed"):
            raise ValueError(f"candidate already {cand['status']}")
        if edits:  # reviewer may fix expect/doc/page before approving
            cand["row"].update(edits)
            cand["hash"] = candidate_hash(cand["row"])
        if not approve:
            cand.update(status="rejected", decided_by=actor,
                        decided_at=_now(), decision_reason=reason)
            self._save(data)
            self.audit(actor, "candidate_rejected", cand_id,
                       {"reason": reason})
            return cand
        verification = self.verify_candidate(cand, store=store)
        cand["verification"] = verification
        if not verification["pass"]:
            cand.update(status="verification_failed", decided_by=actor,
                        decided_at=_now(), decision_reason=reason)
            self._save(data)
            self.audit(actor, "candidate_verification_failed", cand_id,
                       {"checks": verification["checks"]})
            return cand
        row = dict(cand["row"])
        row.setdefault("id", cand_id)
        row.setdefault("human_label",
                       "correct" if row.get("expect") is not None
                       else "abstain")
        row["promoted_from"] = cand_id
        row["promoted_by"] = actor
        row["promoted_at"] = _now()
        os.makedirs(self.dir, exist_ok=True)
        with open(self.promoted_path, "a") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        cand.update(status="promoted", decided_by=actor,
                    decided_at=_now(), decision_reason=reason)
        self._save(data)
        self.audit(actor, "candidate_promoted", cand_id,
                   {"reason": reason, "row_id": row["id"],
                    "verification": verification["checks"]})
        return cand

    # -- threshold calibration -------------------------------------------
    def propose_thresholds(self, history: List[dict],
                           thresholds: dict,
                           actor: str = "harness") -> List[dict]:
        """Ratchet-up proposals only: when a metric has held at least
        0.04 above its floor for the last >=3 runs, propose raising the
        floor to (min observed - 0.02). Never proposes lowering, and
        never touches security floors. Proposals dedupe by
        (metric, proposed floor) while pending."""
        data = self._load()
        pending = {(p["metric"], p["proposed_floor"])
                   for p in data["threshold_proposals"]
                   if p["status"] == "pending"}
        added = []
        recent = history[-5:]
        if len(recent) < 3:
            return added
        for metric in HISTORY_METRICS:
            floor = thresholds.get(metric)
            values = [h.get(metric) for h in recent
                      if isinstance(h.get(metric), (int, float))]
            if floor is None or len(values) < 3:
                continue
            if min(values) >= floor + 0.04:
                proposed = round(min(values) - 0.02, 3)
                if proposed <= floor or (metric, proposed) in pending:
                    continue
                prop = {
                    "id": f"thr-{metric}-{proposed}", "metric": metric,
                    "current_floor": floor, "proposed_floor": proposed,
                    "status": "pending", "created_at": _now(),
                    "evidence": {"runs": len(values), "values": values,
                                 "min": min(values)},
                    "rationale": f"{metric} held >= {floor + 0.04:.3f} "
                                 f"for {len(values)} runs (min "
                                 f"{min(values)}); ratchet floor up, "
                                 f"keeping 0.02 headroom."}
                data["threshold_proposals"].append(prop)
                added.append(prop)
                self.audit(actor, "threshold_proposal_created",
                           prop["id"], {"metric": metric, "from": floor,
                                        "to": proposed})
        if added:
            self._save(data)
        return added

    def decide_threshold(self, prop_id: str, approve: bool, actor: str,
                         reason: str = "",
                         thresholds_path: str = None) -> dict:
        data = self._load()
        prop = next((p for p in data["threshold_proposals"]
                     if p["id"] == prop_id), None)
        if prop is None:
            raise KeyError(f"proposal {prop_id} not found")
        if prop["status"] != "pending":
            raise ValueError(f"proposal already {prop['status']}")
        if not approve:
            prop.update(status="rejected", decided_by=actor,
                        decided_at=_now(), decision_reason=reason)
            self._save(data)
            self.audit(actor, "threshold_proposal_rejected", prop_id,
                       {"reason": reason})
            return prop
        if prop["metric"] in SECURITY_FLOORS and \
                prop["proposed_floor"] < 1.0:
            raise ValueError("security floors cannot be lowered")
        path = thresholds_path or os.path.join(self.dir, "thresholds.json")
        with open(path) as f:
            thresholds = json.load(f)
        before = thresholds.get(prop["metric"])
        if prop["metric"] in SECURITY_FLOORS and \
                prop["proposed_floor"] < (before or 0):
            raise ValueError("security floors cannot be lowered")
        thresholds[prop["metric"]] = prop["proposed_floor"]
        thresholds["_comment"] = (
            thresholds.get("_comment", "") +
            f" [{time.strftime('%Y-%m-%d', time.gmtime())}] "
            f"{prop['metric']} floor {before} -> "
            f"{prop['proposed_floor']} approved by {actor} via review "
            f"queue ({prop_id}): {reason or prop['rationale']}")
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(thresholds, f, indent=2, ensure_ascii=False)
        os.replace(tmp, path)
        prop.update(status="applied", decided_by=actor,
                    decided_at=_now(), decision_reason=reason,
                    applied_from=before)
        self._save(data)
        self.audit(actor, "threshold_applied", prop_id,
                   {"metric": prop["metric"], "from": before,
                    "to": prop["proposed_floor"], "reason": reason})
        return prop


def golden_rows_with_promoted(queue: ReviewQueue = None) -> List[dict]:
    """golden_v2 + human-promoted cases (the set the harness gates on
    once promotions exist; golden_v2 alone stays the comparable base)."""
    rows = load_golden("golden_v2")
    queue = queue or ReviewQueue()
    try:
        rows = rows + load_golden_file(queue.promoted_path)
    except OSError:
        pass
    return rows
