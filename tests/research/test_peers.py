"""Peer comparison table: same definitions for every company, cited values, gaps."""

import json

from snapshot_files import complete
from src.company_research.cli import analysis_references, peer_table, research_spec
from src.company_research.core import VALUATION_GAP, ResearchRequest, fold_delivery, peer_reference_ids


def obs(metric, end, value, accn):
    return {"metric": metric, "value": value, "unit": "USD", "start": None, "end": end, "tag": "T",
            "accession": accn, "published_at": "2024-11-01T18:00:00+00:00", "source_id": f"{accn}:T{metric}:{end}"}


def company(folder, accn, name, revenue):
    folder.mkdir(parents=True, exist_ok=True)
    rows = []
    for i, end in enumerate(["2022-09-30", "2023-09-30", "2024-09-30"]):
        rows += [obs("revenue", end, revenue + 10 * i, accn), obs("net_income", end, revenue / 5, accn),
                 obs("assets", end, 1000, accn), obs("liabilities", end, 400, accn)]
    (folder / "observations.json").write_text(json.dumps(rows))
    (folder / "snapshot.json").write_text(json.dumps({"company": name}))
    (folder / "sources.json").write_text(json.dumps([{"id": accn, "url": f"https://sec.example/{accn}"}]))
    complete(folder)


def test_peer_table_lines_up_every_company(tmp_path) -> None:
    spec = ResearchRequest(cik="1", as_of="2024-12-31", peers=["2", "3"])
    (tmp_path / "scope.json").write_text(json.dumps(spec.model_dump(mode="json")))
    company(tmp_path, "a", "Alpha", 100)
    company(tmp_path / "peers" / "0000000002", "b", "Beta", 200)
    assert research_spec(tmp_path).peers == ["0000000002", "0000000003"]
    table = peer_table(tmp_path, spec)
    names = [c.get("name") for c in table["companies"]]
    assert names == ["Alpha", "Beta", None]
    alpha = table["companies"][0]
    assert alpha["primary"] and alpha["period"] == "2024-09-30"
    assert alpha["values"]["net_margin"] == 20 / 120
    assert set(alpha["sources"]["net_margin"]) == {"a:Tnet_income:2024-09-30", "a:Trevenue:2024-09-30"}
    assert "a:Trevenue:2023-09-30" in alpha["sources"]["revenue_growth"]
    assert table["companies"][2]["missing"] is True
    assert table["gaps"] == ["Peer data unavailable: 0000000003"]
    refs = peer_reference_ids(table)
    assert "b:Trevenue:2024-09-30" in refs and "b" in refs
    observations = json.loads((tmp_path / "observations.json").read_text())
    assert "b:Trevenue:2024-09-30" in analysis_references(tmp_path, observations, [])


def test_peer_gaps_and_valuation_fold_into_the_checks() -> None:
    checks = {"state": "partial", "errors": [], "gaps": [VALUATION_GAP]}
    fold_delivery(checks, peers={"gaps": ["Peer data unavailable: 3"]}, valuation={"rows": [{"id": "v"}]}, analysis={})
    assert checks["gaps"] == ["Peer data unavailable: 3"]
    checks = {"state": "partial", "errors": [], "gaps": [VALUATION_GAP]}
    fold_delivery(checks, valuation={"rows": [], "reason": "no prices"}, analysis={})
    assert checks["gaps"] == ["Valuation unavailable: no prices"]


def test_a_company_cannot_be_its_own_peer() -> None:
    import pytest
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        ResearchRequest(cik="320193", as_of="2024-12-31", peers=["0000320193"])
