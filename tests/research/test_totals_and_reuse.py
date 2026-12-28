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


def _two_years(tmp_path):
    ends = ["-01-28", "-04-28", "-07-28"]
    quarters = []
    for year, revenue, assets in ((2024, (121.85, 152.35, 131.52), 1000), (2025, (85.08, 127.63, 120.18), 1100)):
        starts = [f"{year - 1}-10-30", f"{year}-01-29", f"{year}-04-29"]
        for i, value in enumerate(revenue):
            quarters.append(dict(start=starts[i], end=f"{year}{ends[i]}", label=f"FY{year} Q{i + 1}", fiscal_year_start=starts[0], values={
                "revenue": dict(value=value * 1e8, sources=[f"r{year}{i}"]), "operating_income": dict(value=value * 1e7, sources=[f"o{year}{i}"]),
                "assets": dict(value=assets * 1e8, sources=[f"a{year}{i}"])}))
    (tmp_path / "quarters.json").write_text(json.dumps({"quarters": quarters}))
    return References(tmp_path)


def test_a_sum_in_a_sentence_that_names_an_earlier_year_first(tmp_path):
    refs = _two_years(tmp_path)
    both = [f"r{y}{i}" for y in (2024, 2025) for i in (0, 1)]

    def wrong(text, sources):
        return [i["problem"] for i in check_claims(refs, "trends", [dict(text=text, sources=sources)])]

    assert not wrong("FY2024 收入下滑，截至 2025 年 4 月的上半财年再降 22.4% 至 212.71 亿美元（上年同期 274.20 亿美元）", both)
    # The two years' figures the other way round, and a rate that is not theirs.
    assert len(wrong("FY2024 收入下滑，截至 2025 年 4 月的上半财年为 274.20 亿美元", both)) == 1
    assert len(wrong("FY2024 收入下滑，截至 2025 年 4 月的上半财年再降 24.4% 至 212.71 亿美元", both)) == 1
    # Another flow than sales adds up the same way.
    assert not wrong("FY2025 上半财年营业利润合计 21.27 亿美元", ["o20250", "o20251"])


def test_balances_are_not_added_up_over_quarters(tmp_path):
    aliases = _two_years(tmp_path).aliases
    assert "calc:revenue:FY2025Q1-Q2:sum" in aliases
    assert not [a for a in aliases if a.startswith("calc:assets:") and a.endswith(":sum")]


def test_a_gross_margin_told_from_sales_and_their_cost():
    from types import SimpleNamespace

    from src.company_research.check import worked_values

    refs = SimpleNamespace(tables={}, facts={"s": [("services", "t:c5", 852.0, True)], "c": [("cost of services", "t:c5", 248.55, True)],
                                             "old": [("cost of services", "t:c4", 251.19, True)]})
    assert any(abs(v - 0.7083) < 1e-4 for v in worked_values(refs, ["s", "c"], "上年毛利率约 70.8%"))
    assert not any(abs(v - 0.7083) < 1e-4 for v in worked_values(refs, ["s", "c"], "上年占比 70.8%"))
    assert not any(abs(v - (1 - 251.19 / 852)) < 1e-6 for v in worked_values(refs, ["s", "old"], "毛利率"))


def test_the_last_four_quarters_over_a_year_s_end(tmp_path):
    dates = [("2025-10-01", "2025-12-31", "2025-01-01", "FY2025 Q4", 20.20), ("2026-01-01", "2026-03-31", "2026-01-01", "FY2026 Q1", 17.72),
             ("2026-04-01", "2026-06-30", "2026-01-01", "FY2026 Q2", 20.28), ("2026-07-01", "2026-09-30", "2026-01-01", "FY2026 Q3", 20.81)]
    quarters = [dict(start=a, end=b, fiscal_year_start=f, label=label, values={"net_income": dict(value=v * 1e8, sources=[label])}) for a, b, f, label, v in dates]
    (tmp_path / "quarters.json").write_text(json.dumps({"quarters": quarters}))
    refs, every = References(tmp_path), [d[3] for d in dates]

    def wrong(text, sources=every):
        return check_claims(refs, "trends", [dict(text=text, sources=sources)])

    assert not wrong("把 2025 年四季度与 2026 年前三季相加约 79 亿美元")
    assert not wrong("最近四个季度净利润 79.01 亿美元")
    assert wrong("2025 年净利润 79.01 亿美元")
    assert wrong("把 2025 年四季度与 2026 年前三季相加约 78 亿美元")
    assert wrong("最近四个季度净利润 79.01 亿美元", every[1:])
