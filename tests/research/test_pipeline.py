"""Deterministic research pipeline: evidence pack, prepare, finalize, seal."""

import importlib.util as _util
import json
import shutil as _shutil
from pathlib import Path

from snapshot_files import complete
from src.company_research.cli import finalize, prepare, seal, write
from src.company_research.evidence import split_sections, text_blocks

XLSX_SCRIPTS = (
    Path(__file__).resolve().parents[2]
    / "plugins/finworkbench_deliverables/skills/xlsx/scripts"
)
ACC = "0000320193-24-000123"

RECALC_ENGINE = bool(
    _util.find_spec("ironcalc") or _shutil.which("soffice") or _shutil.which("libreoffice")
)

FILING = (
    "<html><body>"
    '<div style="display:none"><ix:header><p>hidden machine data</p></ix:header></div>'
    "<table><tr><td>Item 1.</td><td>Business</td></tr>"
    "<tr><td>Item 1A.</td><td>Risk Factors</td></tr>"
    "<tr><td>Item 7.</td><td>MD&amp;A</td></tr></table>"
    "<p>Item 1. Business</p><p>Company Background</p>"
    "<p>The Company designs, manufactures and markets smartphones and computers.</p>"
    "<p>Item 1A. Risk Factors</p>"
    "<p>The Company faces intense competition in all markets in which it operates.</p>"
    "<p>Global and regional economic conditions could materially affect demand.</p>"
    "<p>Item 1B. Unresolved Staff Comments</p><p>None.</p>"
    "<p>Item 7. Management&#8217;s Discussion and Analysis</p>"
    "<p>Net sales increased during 2024 compared to 2023 due to higher services revenue.</p>"
    "<p>Item 8. Financial Statements</p></body></html>"
)


def bundle(root):
    write(
        root / "request.json",
        {"cik": "0000320193", "as_of": "2024-12-31", "focus": ""},
    )
    write(root / "snapshot.json", {"company": "Apple Inc."})
    write(
        root / "sources.json",
        [
            {
                "id": ACC,
                "url": "https://www.sec.gov/Archives/edgar/data/320193/x/aapl.htm",
                "acceptanceDateTime": "2024-11-01T12:00:00Z",
                "form": "10-K",
                "reportDate": "2024-09-28",
            }
        ],
    )
    (root / "raw").mkdir()
    (root / "raw" / f"{ACC}.html").write_text(FILING)
    complete(root)
    write(
        root / "observations.json",
        [
            {
                "metric": m,
                "value": v,
                "end": "2024-09-28",
                "source_id": f"{ACC}:Tag:{m}",
                "accession": ACC,
                "unit": "USD",
                "published_at": "2024-11-01T12:00:00Z",
            }
            for m, v in {
                "revenue": 100,
                "net_income": 20,
                "assets": 90,
                "liabilities": 60,
                "equity": 30,
                "operating_cashflow": 25,
                "capex": 5,
            }.items()
        ],
    )


def test_sections_skip_table_of_contents_and_hidden_header():
    sections = split_sections(text_blocks(FILING.encode()), "10-K")
    assert set(sections) == {"business", "risk", "mdna"}
    assert len(sections["risk"]) == 2
    assert sections["business"][0]["heading"] == "Company Background"
    assert not any("hidden" in p["text"] for ps in sections.values() for p in ps)


def test_quarterly_filing_uses_mdna_item_two():
    doc = (
        "<p>Item 2. Management's Discussion</p>"
        "<p>Revenue in the quarter grew because of stronger demand across regions.</p>"
        "<p>Item 3. Quantitative and Qualitative Disclosures</p>"
    )
    assert list(split_sections(text_blocks(doc.encode()), "10-Q")) == ["mdna"]


def test_prepare_builds_evidence_checks_workbook_and_seals(tmp_path):
    bundle(tmp_path)
    result = prepare(tmp_path, xlsx_scripts=str(XLSX_SCRIPTS))
    assert result["state"] == "partial"
    assert result["errors"] == []
    assert result["evidence"]["paragraphs"] == 4
    if RECALC_ENGINE:
        assert result["workbook"]["recalc"] == "success"
    else:  # the engines ship in the sandbox image; a bare host may have neither
        assert result["workbook"]["recalc"] in ("success", "error")
    index = json.loads((tmp_path / "evidence" / "index.json").read_text())
    assert index[0]["sections"] == {"business": 1, "risk": 2, "mdna": 1}
    manifest = json.loads((tmp_path / "manifest.json").read_text())
    assert f"raw/{ACC}.html" in manifest
    assert f"evidence/{ACC}.json" in manifest
    assert "workbook_check.json" in manifest
    assert "Narrative analysis not supplied" in result["gaps"]


def test_prepare_without_scripts_reports_gap_not_error(tmp_path):
    bundle(tmp_path)
    result = prepare(tmp_path, xlsx_scripts=None)
    assert result["errors"] == []
    assert "Workbook recalculation not verified" in result["gaps"]


def test_finalize_keeps_supported_claims_and_drops_invented_ones(tmp_path):
    bundle(tmp_path)
    prepare(tmp_path, xlsx_scripts=None)
    (tmp_path / "analysis").mkdir()
    write(
        tmp_path / "analysis" / "business.json",
        {"claims": [{"text": "Designs smartphones.", "sources": [f"{ACC}#business-p1"]}]},
    )
    write(
        tmp_path / "analysis" / "risks.json",
        {
            "claims": [
                {"text": "Competition is intense.", "sources": [f"{ACC}#risk-p1"]},
                {"text": "Invented.", "sources": [f"{ACC}#risk-p99"]},
            ]
        },
    )
    result = finalize(tmp_path)
    assert result["claims"] == {"business": 1, "trends": 0, "risks": 1}
    assert result["dropped"] == 1
    assert result["errors"] == []
    assert "1 analysis claims removed: references not found" in result["gaps"]
    assert "Analysis section unavailable:trends" in result["gaps"]
    report = (tmp_path / "report.html").read_text()
    assert "Competition is intense." in report and "Invented." not in report
    assert "intense competition" in report  # paragraph text shown as citation title
    manifest = json.loads((tmp_path / "manifest.json").read_text())
    assert "analysis/business.json" in manifest and "analysis.json" in manifest


def test_seal_excludes_server_and_progress_files(tmp_path):
    write(tmp_path / "scope.json", {})
    write(tmp_path / "progress.json", {})
    write(tmp_path / "report.html", "x")
    seal(tmp_path)
    assert set(json.loads((tmp_path / "manifest.json").read_text())) == {"report.html"}
