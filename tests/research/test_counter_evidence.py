"""A disputed conclusion is delivered only together with evidence against it that can be looked up."""

from src.company_research.core import filter_analysis, filter_judgments, validate_analysis
from src.company_research.report import _claim_list, _counter


class _Sources:
    def cite(self, refs):
        return "".join(f"[{r}]" for r in refs)


def _claim(**more):
    return {"text": "增长稳健", "sources": ["a"], "view": True, **more}


def test_the_evidence_against_travels_with_the_claim() -> None:
    good, bad = _claim(counter={"text": "债务上升 ", "sources": ["b", "b"]}), _claim(counter={"text": "债务上升", "sources": ["nowhere"]})
    kept, dropped = filter_analysis({"trends": [good, bad, _claim()]}, {"a", "b"})
    assert [c.get("counter") for c in kept["trends"]] == [{"text": "债务上升", "sources": ["b"]}, None]
    assert dropped == 1  # never shown as settled
    assert "missing_evidence:trends" in validate_analysis({"trends": [bad]}, [], [{"id": "a"}, {"id": "b"}])
    items, lost = filter_judgments([{"statement": "稳健", "sources": ["a"], "counter": good["counter"]}, {"statement": "稳健", "sources": ["a"], "counter": bad["counter"]}], [], {"a", "b"})
    assert items[0]["counter"]["sources"] == ["b"] and (len(items), lost) == (1, 1)


def test_the_report_prints_both_sides() -> None:
    claim = _claim(counter={"text": "债务<上升", "sources": ["b"]})
    html = _claim_list([claim], _Sources())
    assert "增长稳健[a]<div class=\"against\">" in html and "<b>反面证据：</b>债务&lt;上升[b]" in html
    assert _counter(_claim(), _Sources()) == ""
