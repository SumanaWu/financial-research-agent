"""The Chief of Staff's batch research: many companies, one cutoff, run by the program.

``research_batch(action="start")`` turns a watchlist (tickers or CIKs) and one
cutoff into a batch: the program resolves every company with SEC's own ticker
table, the user approves the batch once on the hand-off card (or has approved
hand-offs in advance), and each company becomes its own research thread in the
workspace named for it (or the batch's default workspace), started through
the ordinary hand-off. At most ``MAX_RUNNING`` run at once; the rest wait in
the batch and start as earlier ones finish, which the scheduler checks every 30 seconds. A failed company only marks
its own row.

``summary`` builds the comparison table from each delivered research's own
checked files (headline figures, multiples, quality, judgments) rather than
from what any model wrote, and ``check`` holds the Chief of Staff's written
summary to that table: every number in it must be one of the table's.

The batch lives in Redis for 30 days under the user's id.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from typing import Annotated, Any

from langchain.tools import InjectedState
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool
from langgraph.types import Command

from src.tools.secretary._commands import (
    InjectedToolCallId,
    decline_routing_command,
    error_command,
    hitl_confirm,
    success_command,
)
from src.tools.secretary.approvals import preapproved

logger = logging.getLogger(__name__)

MAX_COMPANIES = 16
MAX_RUNNING = 4
TTL_S = 30 * 24 * 3600
DONE = ("partial", "blocked", "invalid", "failed", "dispatch_failed")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_BATCH = re.compile(r"^b[0-9a-f]{12}$")


def _key(user_id: str, batch_id: str) -> str:
    return f"research_batch:{user_id}:{batch_id}"


async def _redis():
    from src.utils.cache.redis_cache import get_cache_client

    cache = get_cache_client()
    if not getattr(cache, "enabled", False) or cache.client is None:
        return None
    return cache.client


async def load_batch(user_id: str, batch_id: str) -> dict | None:
    client = await _redis()
    if client is None or not _BATCH.match(batch_id or ""):
        return None
    raw = await client.get(_key(user_id, batch_id))
    return json.loads(raw) if raw else None


async def save_batch(user_id: str, batch: dict) -> None:
    client = await _redis()
    if client is None:
        raise RuntimeError("Batch research needs Redis, which is not available")
    await client.set(_key(user_id, batch["batch_id"]), json.dumps(batch, ensure_ascii=False), ex=TTL_S)


async def resolve_companies(identity: str, names: list[str]) -> tuple[list[dict], list[str]]:
    """Tickers or CIKs → [{ticker, cik, title}], plus what SEC does not know."""
    from src.server.services.sec_client import tickers

    data = await tickers(identity)
    by_ticker: dict[str, dict] = {}
    by_cik: dict[str, dict] = {}
    for row in data.values():
        entry = {"ticker": str(row.get("ticker") or "").upper(), "cik": str(row.get("cik_str", "")).zfill(10), "title": row.get("title") or ""}
        by_ticker.setdefault(entry["ticker"], entry)
        by_cik.setdefault(entry["cik"], entry)
    found, unknown, seen = [], [], set()
    for name in names:
        text = str(name).strip().upper()
        entry = by_cik.get(text.zfill(10)) if text.isdigit() else by_ticker.get(text.replace(".", "-")) or by_ticker.get(text)
        if not entry:
            unknown.append(str(name))
        elif entry["cik"] not in seen:
            seen.add(entry["cik"])
            found.append(dict(entry))
    return found, unknown


def _task(row: dict, batch: dict) -> str:
    period = f"{batch['start']} 至 {batch['as_of']}" if batch.get("start") else f"截至 {batch['as_of']}"
    focus = f"，研究重点：{batch['focus']}" if batch.get("focus") else ""
    return (
        f"观察清单批量研究：{row['ticker']}（{row['title']}）{period}{focus}。"
        "研究由工作流完成；完成后汇报交付状态、关键数字、质量指标和 report.html、research.xlsx 的路径。"
    )


async def _row_state(row: dict, user_id: str) -> str:
    """A dispatched row's research state, read from its own folder."""
    from src.server.services.company_research import research_result

    try:
        result = await research_result(row["thread_id"], user_id)
    except Exception as e:  # noqa: BLE001 - an unreadable result is reported, not fatal
        logger.info(f"Batch row {row.get('ticker')} not readable yet: {e}")
        return row.get("state") or "running"
    progress = result.get("progress") or {}
    if progress.get("status") in ("interrupted", "failed"):
        return "failed"
    return result.get("state") or "running"


async def advance(batch: dict, user_id: str, start_row, *, lock=None) -> dict:
    """Refresh the running rows, then start waiting rows while there is room."""
    for row in batch["rows"]:
        if row.get("thread_id") and row.get("state") not in DONE:
            row["state"] = await _row_state(row, user_id)
    running = sum(1 for r in batch["rows"] if r.get("thread_id") and r.get("state") not in DONE)
    for row in batch["rows"]:
        if running >= MAX_RUNNING:
            break
        if row.get("state") != "queued":
            continue
        if lock and not await lock.owned():
            break
        thread_id, problem = await start_row(row)
        if thread_id:
            row.update(thread_id=thread_id, state="running")
            running += 1
        else:
            row.update(state="dispatch_failed", error=str(problem)[:300])
        if lock and await lock.owned():
            await save_batch(user_id, batch)
    return batch


def overview(batch: dict) -> dict:
    counts: dict[str, int] = {}
    for row in batch["rows"]:
        counts[row["state"]] = counts.get(row["state"], 0) + 1
    finished = all(r["state"] in DONE for r in batch["rows"])
    return {
        "batch_id": batch["batch_id"],
        "as_of": batch["as_of"],
        "rows": [{k: r.get(k) for k in ("ticker", "title", "cik", "workspace_id", "thread_id", "state", "error")} for r in batch["rows"]],
        "counts": counts,
        "unknown": batch.get("unknown") or [],
        "finished": finished,
        "next": (
            'All companies are done: call research_batch(action="summary") for the program\'s table.'
            if finished
            else f"At most {MAX_RUNNING} run at once; call research_batch(action=\"status\") to read progress. Queued companies start automatically."
        ),
    }


def _pct(value):
    return None if value is None else round(value * 100, 1)


def _yi(value):
    return None if value is None else round(value / 1e8, 2)


def _as_is(value):
    return value


# The table's figures, once for both the table and the check of what is
# written from it: (column, where in the result, field, how shown, the words
# that name it). Longer names stand before the ones they contain.
FIGURES = (
    ("revenue_growth_pct", "latest", "revenue_growth", _pct, ("收入同比", "收入增长", "营收增长", "营收同比")),
    ("gross_margin_pct", "latest", "gross_margin", _pct, ("毛利率",)),
    ("operating_margin_pct", "latest", "operating_margin", _pct, ("营业利润率",)),
    ("net_income_yi", "latest", "net_income", _yi, ("净利润",)),
    ("free_cashflow_yi", "latest", "free_cashflow", _yi, ("自由现金流",)),
    ("revenue_yi", "latest", "revenue", _yi, ("收入", "营收")),
    ("pe", "valuation", "pe", _as_is, ("市盈率",)),
    ("ev_ebitda", "valuation", "ev_ebitda", _as_is, ("EV/EBITDA",)),
    ("number_rate_pct", "quality", "number_rate", _pct, ("数字核对", "数字匹配")),
    ("coverage_rate_pct", "quality", "coverage_rate", _pct, ("覆盖率", "清单覆盖")),
    ("support_rate_pct", "backtest", "support_rate", _pct, ("支持率", "支持比例")),
)
# How later filings treated a company's judgments, and the words for each.
VERDICTS = (("support", "支持"), ("weaken", "削弱"), ("mixed", "好坏参半"), ("insufficient", "证据不足"), ("never_reviewed", "从未复核"))
# Below this many settled reviews a combined rate says nothing.
MIN_DECIDED = 10


async def _backtest(thread_id: str, user_id: str) -> dict | None:
    """The counts behind a company's judgment backtest (its own timeline)."""
    from src.server.services.company_research import judgment_timeline

    try:
        stats = (await judgment_timeline(thread_id, user_id))["stats"]
    except Exception as e:  # noqa: BLE001 - the table stands without the backtest
        logger.info(f"No judgment timeline for {thread_id}: {e}")
        return None
    total = stats.get("total") or {}
    return {**{k: total.get(k) or 0 for k in ("support", "weaken", "mixed", "insufficient", "decided")},
            "never_reviewed": stats.get("never_reviewed") or 0, "support_rate": total.get("support_rate")}


async def summary_table(batch: dict, user_id: str) -> list[dict]:
    """One row per company from its delivered files: amounts in 亿 of the
    currency the company reports in (never converted), rates in %."""
    from src.company_research.core import money_unit
    from src.server.services.company_research import research_result

    table = []
    for row in batch["rows"]:
        line = {"ticker": row["ticker"], "company": row["title"], "state": row["state"], "thread_id": row.get("thread_id")}
        if row.get("thread_id") and row["state"] == "partial":
            try:
                result = await research_result(row["thread_id"], user_id)
            except Exception as e:  # noqa: BLE001 - one unreadable research marks its own row
                line["error"] = f"结果读取失败：{e}"[:200]
                table.append(line)
                continue
            backtest = await _backtest(row["thread_id"], user_id)
            parts = {"latest": result.get("latest") or {}, "valuation": result.get("valuation") or {}, "quality": result.get("quality") or {}, "backtest": backtest or {}}
            judgments = (result.get("judgments") or {}).get("items") or []
            currency = result.get("currency") or "USD"
            line.update(
                company=result.get("company") or row["title"],
                period=parts["latest"].get("period"),
                currency=currency,
                amount_unit=money_unit(currency),
                **{column: shown(parts[part].get(field)) for column, part, field, shown, _ in FIGURES},
                backtest=backtest,
                judgments=[j.get("statement") for j in judgments if j.get("statement")][:5],
                report=f"{result.get('root')}/report.html",
            )
        elif row.get("error"):
            line["error"] = row["error"]
        table.append(line)
    return table


def backtest_total(table: list[dict]) -> dict | None:
    """All companies' judgments together: counts are added first, and one rate
    is taken of the sum, only when enough reviews have settled."""
    rows = [r["backtest"] for r in table if r.get("backtest")]
    if not rows:
        return None
    total = {k: sum(r[k] for r in rows) for k in ("support", "weaken", "mixed", "insufficient", "never_reviewed", "decided")}
    enough = total["decided"] >= MIN_DECIDED
    return {
        **total, "companies": len(rows),
        "support_rate_pct": _pct(total["support"] / total["decided"]) if enough else None,
        "note": "后续申报对判断的支持程度，不代表投资收益或预测胜率。" + ("" if enough else f"已有定论的复核只有 {total['decided']} 条，少于 {MIN_DECIDED} 条，不计算合计比例。"),
    }


_VERDICT_WORDS = "|".join(word for _, word in VERDICTS)
_COUNTED = re.compile(rf"(?:(?P<n1>\d+)\s*条[^，。；、\d]{{0,8}}?(?P<w1>{_VERDICT_WORDS})|(?P<w2>{_VERDICT_WORDS})[^，。；、\d]{{0,4}}(?P<n2>\d+)\s*条)")
_COMPARED = re.compile(r"高于|低于|超过|多于|少于|最高|最低|最大|最小|最多|最少|排名|领先|合计|总计|共计|加起来|平均|两倍|是.{0,12}的.{0,6}倍")
_AMOUNT_WORDS = re.compile(r"收入(?!增长|同比)|营收(?!增长|同比)|净利润(?!率)|自由现金流|市值")


def check_summary(text: str, table: list[dict], total: dict | None = None) -> list[str]:
    """What the written summary says that the program's table does not hold."""
    from src.company_research.check import matches, text_numbers
    from src.company_research.core import CURRENCY_NAMES, currency_name

    problems = []
    valid = [r for r in table if not r.get("error") and r.get("state", "partial") == "partial"]
    labels = [(word, column) for column, _, _, _, words in FIGURES for word in words]
    currencies = sorted(set(CURRENCY_NAMES.values()), key=len, reverse=True)

    def named_in(words):
        return [row for row in table if any(re.search(r"(?<![A-Za-z0-9])" + re.escape(name) + r"(?![A-Za-z0-9])", words, re.I)
                                            for name in (row.get("ticker"), row.get("company")) if name)]

    for sentence in re.split(r"[。；;\n]", text or ""):
        together = [r for r in named_in(sentence) if r in valid]
        if len({r.get("currency") or "USD" for r in together or valid}) > 1 and _COMPARED.search(sentence) and _AMOUNT_WORDS.search(sentence) and len(together) != 1:
            problems.append(f"「{sentence.strip()[:40]}」把不同币种的金额放在一起比较或相加；表里的金额没有换算")
        rows = valid if len(valid) == 1 else []
        for clause in re.split(r"[,，](?!\d{3})", sentence):
            named = named_in(clause)
            if named:
                rows = [r for r in named if r in valid]
            column = next((c for word, c in labels if word in clause), None)
            combined = not named and total and re.search(r"合计|总共|全部|所有公司|这些公司", sentence)
            for match in _COUNTED.finditer(clause):
                word, n = (match["w1"], match["n1"]) if match["n1"] else (match["w2"], match["n2"])
                key = next(k for k, w in VERDICTS if w == word)
                held = total if combined else (rows[0].get("backtest") if len(rows) == 1 else None)
                if not held or held.get(key) != int(n):
                    problems.append(f"「{match[0]}」与复核统计不符")
            for number in text_numbers(clause):
                values = []
                if combined and number["kind"] == "ratio" and (total or {}).get("support_rate_pct") is not None:
                    values.append(total["support_rate_pct"] / 100)
                if len(rows) == 1 and not combined:
                    row = rows[0]
                    years = re.findall(r"(?:19|20)\d{2}年", clause)
                    if years and row.get("period") and str(row["period"])[:4] != years[-1][:4]:
                        problems.append(f"「{number['text']}」期间不符")
                        continue
                    own = currency_name(row.get("currency"))
                    said = next((c for c in currencies if c in number["text"]), None) if number["kind"] == "amount" else None
                    if said and said != own:
                        problems.append(f"「{number['text']}」币种不符：{row.get('ticker')} 以{own}报告")
                        continue
                    for key, *_ in FIGURES:
                        value = row.get(key)
                        if column and column != key or not isinstance(value, (int, float)):
                            continue
                        if key.endswith("_yi") and number["kind"] == "amount":
                            values.append(value * 1e8)
                        elif key.endswith("_pct") and number["kind"] == "ratio":
                            values.append(value / 100)
                        elif key in ("pe", "ev_ebitda") and number["kind"] == "multiple":
                            values.append(value)
                if not matches(number, values):
                    problems.append(f"「{number['text']}」未能匹配唯一公司、期间、指标和单位")
    return problems


@tool("research_batch")
async def research_batch(
    action: str,
    config: RunnableConfig,
    state: Annotated[dict, InjectedState],
    companies: list[str] | None = None,
    as_of: str | None = None,
    start: str | None = None,
    focus: str | None = None,
    workspace_id: str | None = None,
    workspaces: dict[str, str] | None = None,
    batch_id: str | None = None,
    summary: str | None = None,
    tool_call_id: Annotated[str, InjectedToolCallId] = "",
) -> Command:
    """Research a watchlist: one SEC company research per company, run by the program.

    Args:
        action: "start" a batch, "status" to read progress,
            "summary" for the program's comparison table once all are done, or
            "check" to test your written summary's numbers against that table.
        companies: For "start": tickers or CIKs, 1 to 16.
        as_of: For "start": the shared cutoff, YYYY-MM-DD.
        start: For "start": optional range start, YYYY-MM-DD (default: about 2 years).
        focus: For "start": optional research focus for every company.
        workspace_id: For "start": the workspace for companies without their own.
        workspaces: For "start": {ticker: workspace_id} for companies that already
            have a workspace of their own (list them with manage_workspaces first).
        batch_id: For "status", "summary" and "check": the id "start" returned.
        summary: For "check": your written summary text.

    Returns:
        The batch: one row per company with its thread and state, how many run,
        and what to call next; "summary" adds the table; "check" lists numbers
        in your summary that the table does not hold.
    """
    configurable = config.get("configurable", {})
    user_id = configurable.get("user_id")
    if not user_id:
        return error_command("user_id not found in config", tool_call_id)

    if action == "start":
        return await _start(
            config, state, user_id, tool_call_id,
            companies=companies or [], as_of=as_of, start=start, focus=focus,
            workspace_id=workspace_id, workspaces=workspaces or {},
        )
    batch = await load_batch(user_id, batch_id or "")
    if batch is None:
        return error_command("No such batch (or it expired after 30 days). Pass the batch_id research_batch start returned.", tool_call_id)
    if action == "status":
        return success_command(overview(batch), tool_call_id)
    if action in ("summary", "check"):
        table = await summary_table(batch, user_id)
        if action == "summary":
            return success_command(
                {
                    **overview(batch),
                    "table": table,
                    "backtest_total": backtest_total(table),
                    "units": "*_yi in each row's amount_unit (its own reporting currency, not converted), *_pct in %, pe and ev_ebitda in times; "
                             "backtest: how later filings treated the judgments, in counts",
                    "next": (
                        "Write the Chinese summary from this table only, with a link to every report and each amount in its row's own currency"
                        + ("; these companies report in different currencies, so do not rank, add or compare their amounts (rates and multiples can be compared); "
                           if len({r.get("currency") for r in table if r.get("currency")}) > 1 else "; ") +
                        'then call research_batch(action="check", summary=...) and fix any number it lists.'
                    ),
                },
                tool_call_id,
            )
        problems = check_summary(summary or "", table, backtest_total(table))
        return success_command({"batch_id": batch["batch_id"], "pass": not problems, "problems": problems}, tool_call_id)
    return error_command(f"Unknown action: {action}. Use start, status, summary or check.", tool_call_id)


def _starter(config: RunnableConfig, tool_call_id: str, batch: dict):
    """Start one row's research thread through the ordinary hand-off."""
    from src.tools.secretary.dispatch import dispatch

    async def start_row(row: dict) -> tuple[str | None, str | None]:
        scope = {"cik": row["cik"], "as_of": batch["as_of"]}
        if batch.get("start"):
            scope["start"] = batch["start"]
        if batch.get("focus"):
            scope["focus"] = batch["focus"]
        try:
            command = await dispatch(
                _task(row, batch), config, row["workspace_id"], None, True, tool_call_id,
                preapproved=True, company_research=scope, batch_request=row["request_key"],
            )
        except Exception as e:  # noqa: BLE001 - one company's failure marks its row only
            return None, str(e)
        message = (command.update or {}).get("messages", [None])[0] if isinstance(command, Command) else None
        content = getattr(message, "content", "")
        try:
            data = json.loads(content) if isinstance(content, str) else {}
        except json.JSONDecodeError:
            data = {}
        thread_id = data.get("thread_id") if isinstance(data, dict) else None
        if thread_id and getattr(message, "status", "success") != "error":
            return str(thread_id), None
        return None, (data.get("error") if isinstance(data, dict) else None) or str(content)[:300]

    return start_row


async def _start(config, state, user_id, tool_call_id, *, companies, as_of, start, focus, workspace_id, workspaces) -> Command:
    from src.server.database.conversation.threads_read import latest_research_identity

    names = [str(c).strip() for c in companies if str(c).strip()]
    if not names or len(names) > MAX_COMPANIES:
        return error_command(f"companies needs 1 to {MAX_COMPANIES} tickers or CIKs.", tool_call_id)
    if not as_of or not _DATE.match(as_of) or (start and not _DATE.match(start)):
        return error_command("as_of (and start, if given) must be YYYY-MM-DD.", tool_call_id)
    own = {str(k).upper(): str(v) for k, v in (workspaces or {}).items()}
    identity = await latest_research_identity(user_id)
    if not identity:
        return error_command(
            "No SEC identity saved yet: the user has to start one research from the company "
            "research form first (it asks for the identity SEC requires). Nothing was started.",
            tool_call_id,
        )
    try:
        rows, unknown = await resolve_companies(identity, names)
    except Exception as e:  # noqa: BLE001 - SEC unreachable: nothing started
        return error_command(f"Could not read SEC's ticker table: {e}. Nothing was started.", tool_call_id)
    if not rows:
        return error_command(f"SEC knows none of these companies: {', '.join(unknown)}.", tool_call_id)
    for row in rows:
        row["workspace_id"] = own.get(row["ticker"]) or own.get(row["cik"]) or workspace_id
        row["state"] = "queued"
    missing = [r["ticker"] for r in rows if not r["workspace_id"]]
    if missing:
        return error_command(
            f"No workspace for {', '.join(missing)}: pass workspace_id (the batch's workspace; create one with "
            "manage_workspaces first) or name each company's own in workspaces.",
            tool_call_id,
        )
    if not preapproved(state, tool_call_id):
        # One card for the whole batch; each company's hand-off then runs approved.
        from src.tools.secretary.dispatch import _owned_workspace

        listing = "、".join(f"{r['ticker']}（{r['title']}）" for r in rows)
        workspace = await _owned_workspace(rows[0]["workspace_id"], user_id)
        approved, response = hitl_confirm(
            "ptc_agent",
            {
                "workspace_id": rows[0]["workspace_id"],
                "workspace_name": (workspace or {}).get("name") or "",
                "thread_id": None,
                "question": (
                    f"批量研究 {len(rows)} 家公司，截止 {as_of}"
                    + (f"（自 {start} 起）" if start else "")
                    + f"：{listing}。每家公司一个研究线程，同时最多 {MAX_RUNNING} 家，其余排队。"
                ),
                "report_back": True,
                "tool_call_id": tool_call_id,
            },
        )
        if not approved:
            return decline_routing_command("the batch research", response, tool_call_id)
    batch = {
        "batch_id": "b" + uuid.uuid4().hex[:12],
        "as_of": as_of,
        "start": start,
        "focus": (focus or "")[:300],
        "rows": rows,
        "unknown": unknown,
    }
    batch["origin"] = {key: config["configurable"].get(key) for key in ("thread_id", "workspace_id")}
    for row in rows:
        row["request_key"] = str(uuid.uuid4())
    client = await _redis()
    if client is None:
        return error_command("Batch research needs Redis", tool_call_id)
    async with client.pipeline(transaction=True) as pipeline:
        pipeline.set(_key(user_id, batch["batch_id"]), json.dumps(batch, ensure_ascii=False), ex=TTL_S)
        pipeline.sadd(ACTIVE, json.dumps([str(user_id), batch["batch_id"]]))
        await pipeline.execute()
    batch = await pump(client, user_id, batch["batch_id"]) or batch
    return success_command(overview(batch), tool_call_id)

ACTIVE = "research_batch:active"
batch_completed = asyncio.Event()


async def pump(client, user_id, batch_id):
    """Serialize dispatcher work across workers. Polling the UI never starts jobs."""
    lock = client.lock(_key(user_id, batch_id) + ":lock", timeout=600, blocking=False)
    if not await lock.acquire():
        return None
    try:
        batch = await load_batch(user_id, batch_id)
        if batch:
            config = {"configurable": {**batch["origin"], "user_id": user_id}}
            await advance(batch, user_id, _starter(config, batch_id, batch), lock=lock)
            if not await lock.owned():
                return None
            await save_batch(user_id, batch)
        if not batch or overview(batch)["finished"]:
            await client.srem(ACTIVE, json.dumps([str(user_id), batch_id]))
        return batch
    finally:
        if await lock.owned():
            await lock.release()


async def reconcile_batches():
    while True:
        try:
            client = await _redis()
            if client is not None:
                for member in await client.smembers(ACTIVE):
                    try:
                        await pump(client, *json.loads(member))
                    except Exception:
                        logger.exception("Batch reconciliation failed")
        except Exception:
            logger.warning("Research batch queue unavailable", exc_info=True)
        try:
            await asyncio.wait_for(batch_completed.wait(), timeout=30)
        except TimeoutError:
            pass
        batch_completed.clear()
