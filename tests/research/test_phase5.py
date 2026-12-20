import json

from src.company_research.briefs import focus_terms
from src.company_research.check import References, check_claims
from src.company_research.core import confirmed_judgments


def test_quarter_totals(tmp_path):
    dates = [
        ("2024-01-01", "2024-03-31"),
        ("2024-04-01", "2024-06-30"),
        ("2024-07-01", "2024-09-30"),
    ]
    quarters = [
        dict(
            start=a,
            end=b,
            label=f"FY2024 Q{i + 1}",
            fiscal_year_start=dates[0][0],
            values={
                key: dict(value=v * 1000000, sources=[key + str(i)])
                for key, v in [("revenue", rev), ("net_income", ni), ("assets", rev)]
            },
        )
        for i, ((a, b), rev, ni) in enumerate(
            zip(dates, [26044, 30040, 35082], [14881, 16599, 19309])
        )
    ]
    (tmp_path / "quarters.json").write_text(json.dumps({"quarters": quarters}))
    refs = References(tmp_path)

    def errors(key, amount, order="201"):
        return check_claims(
            refs,
            "trends",
            [dict(text=amount + "亿美元", sources=[key + i for i in order])],
        )

    assert not errors("revenue", "911.66")
    assert not errors("net_income", "507.89")
    assert not errors("revenue", "2024财年前三季度911.66")
    assert errors("revenue", "2023财年前三季度911.66")
    assert errors("revenue", "2024财年前两季度911.66")
    assert errors("revenue", "2024财年前三季度651.22", "12")
    assert errors("revenue", "911.65")
    assert errors("revenue", "-911.66")
    assert errors("assets", "911.66")
    assert errors("revenue", "611.26", "02")
    assert check_claims(
        refs,
        "reviews",
        [
            dict(
                base_id="J1",
                reason="收入增长",
                verdict="mixed",
                proposed_statement="收入999亿美元",
                sources=["revenue0"],
            )
        ],
    )


def test_missing_review_keeps_evidence():
    base = dict(id="J1", statement="原判", sources=["original"])
    review = dict(
        id="R1",
        base_id="J1",
        kind="review",
        statement="原判",
        proposed_statement="原判",
        sources=[],
        verdict="insufficient",
    )
    assert confirmed_judgments([review], {"R1": "adopted"}, [base])[0]["sources"] == [
        "original"
    ]
    assert confirmed_judgments([review], {}, [base])[0]["sources"] == ["original"]


def test_chinese_focus():
    assert "services" in focus_terms("服务能否弥补放缓")


def test_reuse_requires_unchanged_evidence_and_full_verification(tmp_path):
    from src.company_research.cli import business_reuse, seal, write
    from src.company_research.core import ResearchRequest

    old = tmp_path / "old"
    current = tmp_path / "current"
    for root in (current, old):
        (root / "briefs").mkdir(parents=True)
        (root / "briefs/business.md").write_text("Extract")
        write(root / "sources.json", ["source"])
    claims = [{"text": "Business", "sources": ["source"]}]
    write(old / "request.json", {"cik": "0000320193", "as_of": "2024-10-01"})
    write(old / "analysis.json", {"business": claims})
    write(old / "quality.json", {"schema": 5, "support_rate": 1.0, "pending": []})
    seal(old)
    spec = ResearchRequest(cik="0000320193", as_of="2024-11-01")
    stable = {"summary": {"revisions": 0}}
    assert business_reuse(current, old, spec, stable)["claims"] == claims
    assert "claims" not in business_reuse(
        current, old, spec.model_copy(update={"full_research": True}), stable
    )
    assert "claims" not in business_reuse(
        current, old, spec, {"summary": {"revisions": 1}}
    )
    (old / "briefs/business.md").write_text("Replaced")
    assert "claims" not in business_reuse(current, old, spec, stable)


def test_disclosed_ytd_and_sum_of_rounded_quarters_share_id(tmp_path):
    from src.company_research.check import run_check

    rows = []
    for i, (start, end, value) in enumerate(
        [
            ("2023-01-30", "2023-04-30", 2043),
            ("2023-05-01", "2023-07-30", 6188),
            ("2023-07-31", "2023-10-29", 9243),
            ("2023-10-30", "2024-01-28", 12285),
        ]
    ):
        cell = {"value": value * 10**6, "sources": [f"q{i + 1}"]}
        if i == 3:
            cell["parts"] = [
                {
                    "source_id": "q3",
                    "value": 17475 * 10**6,
                    "start": "2023-01-30",
                    "end": "2023-10-29",
                }
            ]
        rows.append(
            {
                "start": start,
                "end": end,
                "label": f"FY2024 Q{i + 1}",
                "fiscal_year_start": "2023-01-30",
                "values": {"net_income": cell},
            }
        )
    (tmp_path / "quarters.json").write_text(json.dumps({"quarters": rows}))
    for phrase, amount, basis in [
        ("按季相加", "174.74", "sum"),
        ("申报累计", "174.75", "reported"),
    ]:
        for value in ("174.74", "174.75", "174.76"):
            claim = {
                "text": f"FY2024前三季度净利润{phrase}{value}亿美元",
                "sources": ["q3", "q1", "q2"],
            }
            report = run_check(tmp_path, {"analysis": {"summary": [claim]}})
            assert report["numbers"]["matched"] == int(value == amount)
            assert bool(report["sections"]["summary"]["issues"]) == (value != amount)
            if value == amount:
                assert report["calculations"][0]["basis"] == basis
