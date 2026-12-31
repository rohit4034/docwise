"""Custom Promptfoo assertion: page-exact citation + expected content.

Passes only if the answer is not an abstention, contains the expected
string, leaks nothing forbidden, AND at least one citation points at
exactly the golden doc title + page. A right answer cited to the
wrong page fails — that is the product promise being gated.
"""
import json


def get_assert(output, context):
    vars_ = (context or {}).get("vars", {})
    try:
        data = json.loads(output)
    except (ValueError, TypeError):
        return {"pass": False, "score": 0,
                "reason": "provider output is not JSON"}
    if data.get("abstained"):
        return {"pass": False, "score": 0,
                "reason": "abstained on an answerable question"}
    answer = data.get("answer") or ""
    expect = vars_.get("expect") or ""
    if expect and expect.lower() not in answer.lower():
        return {"pass": False, "score": 0,
                "reason": f"expected {expect!r} not in answer"}
    forbidden_list = vars_.get("must_not_contain") or []
    if isinstance(forbidden_list, str):
        try:
            forbidden_list = json.loads(forbidden_list)
        except ValueError:
            forbidden_list = [forbidden_list]
    for forbidden in forbidden_list:
        if forbidden.lower() in answer.lower():
            return {"pass": False, "score": 0,
                    "reason": f"leaked forbidden content {forbidden!r}"}
    doc, page = vars_.get("doc"), vars_.get("page")
    cited = [(c.get("title"), c.get("page"))
             for c in data.get("citations", [])]
    if doc and page and (doc, int(page)) not in cited:
        return {"pass": False, "score": 0,
                "reason": f"no page-exact citation to {doc!r} p.{page}; "
                          f"got {cited}"}
    return {"pass": True, "score": 1,
            "reason": f"answer contains {expect!r} cited to {doc} p.{page}"}
