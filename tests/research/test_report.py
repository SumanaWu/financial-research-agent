"""report.html: numbered, deduplicated citations named in words, never raw IDs."""

import re
from types import SimpleNamespace

from src.company_research.report import gap_text, render

ACC = "0000320193-24-000123"
SPEC = SimpleNamespace(cik="0000320193", as_of="2024-12-31", start=None)
OBS = [{"metric": "revenue", "end": "2024-09-28", "value": 391035000000, "accession": ACC, "source_id": f"{ACC}:Revenues:2024-09-28"}]
SOURCES = [{"id": ACC, "url": "https://www.sec.gov/x.htm", "form": "10-K", "reportDate": "2024-09-28", "acceptanceDateTime": "2024-11-01T06:01:36.000Z"}]
PARAGRAPHS = {f"{ACC}#risk-p3": {"text": "Supply chain disruptions could hurt results.", "url": "https://www.sec.gov/x.htm"}}


def page(analysis, **extra):
    return render(
        None, spec=SPEC, company="Apple Inc.", rows=[{"period": "2024-09-28", "revenue": 391035000000}],
        observations=OBS, sources_list=SOURCES, checks={"state": "partial", "gaps": ["Narrative analysis not supplied"]},
        analysis=analysis, quarters=None, peers=None, valuation=extra.get("valuation"), judgments=None,
        comparison=None, paragraphs=PARAGRAPHS,
    )


def body_text(html):
    before_sources = html.split('<section id="sources">')[0]
    no_cards = re.sub(r'<span class="card">.*?</span>', " ", before_sources, flags=re.S)
    return re.sub(r"<[^>]+>", " ", re.sub(r"<style>.*?</style>", "", no_cards, flags=re.S))


def test_citations_are_numbered_once_and_named_in_words() -> None:
    html = page({
        "risks": [
            {"text": "供应链风险。", "sources": [f"{ACC}#risk-p3", OBS[0]["source_id"]]},
            {"text": "同一出处再次引用。", "sources": [f"{ACC}#risk-p3"]},
        ]
    })
    assert re.findall(r'<span class="mark">([^<]+)</span><span class="nums">([^<]+)<', html) == [("出处 2", "1–2"), ("出处", "1")]
    assert 'id="src-1"' in html and 'id="src-2"' in html and 'id="src-3"' not in html
    assert "Apple Inc. 2024 财年年报（10-K，2024-11-01 提交）" in html
    assert "风险因素 · 第 3 段" in html and "Supply chain disruptions" in html


def test_a_link_opens_the_filing_at_the_cited_words() -> None:
    from src.company_research.report import at_passage

    url = "https://www.sec.gov/x.htm"
    assert at_passage(url, "Supply-chain disruptions, if any, hurt") == url + "#:~:text=Supply%2Dchain%20disruptions%2C%20if%20any%2C%20hurt"
    assert at_passage(url, " ".join(f"w{i}" for i in range(20))) == url + "#:~:text=w0%20w1%20w2%20w3%20w4%20w5,w14%20w15%20w16%20w17%20w18%20w19"
    assert at_passage(url, "short") == url and at_passage("", "a b c d e") == "" and at_passage("#valuation", "a b c d e") == "#valuation"
    html = page({"risks": [{"text": "供应链风险。", "sources": [f"{ACC}#risk-p3"]}]})
    assert html.count('href="https://www.sec.gov/x.htm#:~:text=Supply%20chain') == 2  # the card and the list


def test_many_sources_are_one_mark_and_every_source_stays_listed() -> None:
    more = {f"{ACC}#risk-p{n}": {"text": f"Paragraph {n}.", "url": ""} for n in range(1, 6)}
    PARAGRAPHS.update(more)
    html = page({"risks": [{"text": "多处出处。", "sources": list(more)}]})
    assert html.count('class="cite"') == 1 and '<span class="mark">出处 5</span><span class="nums">1–5</span>' in html
    assert all(f'id="src-{n}"' in html and f'id="cite-{n}"' in html for n in range(1, 6))


def test_no_raw_accessions_or_paragraph_ids_in_the_body() -> None:
    html = page({"risks": [{"text": "供应链风险。", "sources": [f"{ACC}#risk-p3", ACC]}]})
    text = body_text(html)
    assert not re.search(r"\d{10}-\d{2}-\d{6}", text)
    assert not re.search(r"#\w+-p\d+", text)
    assert "SEC 编号 " + ACC in html  # the source list keeps it, in small print


def test_gaps_are_said_in_chinese() -> None:
    assert "还没有文字分析" in page({})
    assert gap_text("Peer data unavailable: 0000789019") == "同业公司（CIK 0000789019）的数据没有取到，对比表中留空。"
    assert gap_text("Something new") == "Something new"
    assert gap_text("2024-12-31:capex") == "2024-12-31 这一期缺少资本开支。"
    assert gap_text("Quarterly values unavailable: 2025-03-31:net_income, 2025-06-30:net_income, 2025-06-30:capex …") == "部分季度数值缺失：净利润（2025-03-31、2025-06-30）；资本开支（2025-06-30）等。"
    # Novartis's report opened with two English sentences.
    from src.company_research.core import FOREIGN_GAP, FOREIGN_VALUATION
    for gap in (FOREIGN_GAP, f"Valuation unavailable: {FOREIGN_VALUATION}"):
        assert "境外发行人" in gap_text(gap) and "issuer" not in gap_text(gap)


def test_every_metric_read_from_a_filing_has_a_name() -> None:
    from src.company_research import core
    from src.company_research.report import metric_name

    read = {m for m in (*core._SELECT_TAGS, *core.IFRS_TAGS) if not m.startswith("_")}
    assert not [m for m in read if metric_name(m) == m]


def test_valuation_rows_render_with_a_citable_anchor() -> None:
    valuation = {"ticker": "AAPL", "rows": [{"id": "valuation:as_of", "label": "x", "basis_period": "2024-09-28", "price_date": "2024-12-31", "price": 250.42, "shares": 15115823000, "market_cap": 3785304395660, "pe": 40.38, "ps": 9.68, "fcf_yield": 0.0287, "sources": ["price:AAPL:2024-12-31", ACC]}], "prices": [{"id": "price:AAPL:2024-12-31", "date": "2024-12-31", "close": 250.42, "url": "https://query1.finance.yahoo.com/x"}]}
    html = page({"valuation": [{"text": "估值偏高。", "sources": ["valuation:as_of", "price:AAPL:2024-12-31"]}]}, valuation=valuation)
    assert 'id="valuation"' in html and "40.4x" in html
    assert "估值表 · 截止日（2024-12-31）" in html and "Yahoo Finance 日收盘价" in html


def test_claim_text_loses_raw_ids_and_file_names() -> None:
    from src.company_research.core import reader_text

    assert reader_text("股价 250.42 美元（price:AAPL:2024-12-31），市盈率 40 倍（valuation:as_of）。") == "股价 250.42 美元，市盈率 40 倍。"
    assert reader_text("营收下降约3%（0000320193-23-000106#mdna-p28、#mdna-p24）。") == "营收下降约3%。"
    assert reader_text("metrics.json 显示 revenue_growth 为 2%") == "财务指标表 显示 收入增长率 为 2%"
    assert reader_text("普通句子（同比+5%）。") == "普通句子（同比+5%）。"


def test_a_part_whose_check_never_finished_is_not_called_unsupported() -> None:
    from src.company_research.report import render_claims, render_judgments

    assert "核验没有做完" in render_claims([], None, unfinished=True)
    assert "没有通过出处核验" in render_claims([], None)
    assert "核验没有做完" in render_judgments({"items": []}, None, unfinished=True)
    assert "没有形成" in render_judgments({"items": []}, None)
