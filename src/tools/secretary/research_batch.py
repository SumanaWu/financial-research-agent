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


async def summary_table(batch: dict, user_id: str) -> list[dict]:
    """One row per company from its delivered files: figures in 亿美元 and %."""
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
            latest = result.get("latest") or {}
            valuation = result.get("valuation") or {}
            quality = result.get("quality") or {}
            judgments = (result.get("judgments") or {}).get("items") or []
            line.update(
                company=result.get("company") or row["title"],
                period=latest.get("period"),
                revenue_yi=_yi(latest.get("revenue")),
                revenue_growth_pct=_pct(latest.get("revenue_growth")),
                net_income_yi=_yi(latest.get("net_income")),
                gross_margin_pct=_pct(latest.get("gross_margin")),
                operating_margin_pct=_pct(latest.get("operating_margin")),
                free_cashflow_yi=_yi(latest.get("free_cashflow")),
                pe=valuation.get("pe"),
                ev_ebitda=valuation.get("ev_ebitda"),
                number_rate_pct=_pct(quality.get("number_rate")),
                coverage_rate_pct=_pct(quality.get("coverage_rate")),
                judgments=[j.get("statement") for j in judgments if j.get("statement")][:5],
                report=f"{result.get('root')}/report.html",
            )
        elif row.get("error"):
            line["error"] = row["error"]
        table.append(line)
    return table


def check_summary(text: str, table: list[dict]) -> list[str]:
    """Numbers in the written summary that are not in the program's table."""
    from src.company_research.check import matches, text_numbers

    problems = []
    valid = [r for r in table if not r.get("error") and r.get("state", "partial") == "partial"]
    metrics = {"收入同比": "revenue_growth_pct", "收入增长": "revenue_growth_pct", "毛利率": "gross_margin_pct",
               "营业利润率": "operating_margin_pct", "净利润": "net_income_yi", "自由现金流": "free_cashflow_yi",
               "收入": "revenue_yi", "营收": "revenue_yi", "市盈率": "pe", "EV/EBITDA": "ev_ebitda"}
    for sentence in re.split(r"[。；;\n]", text or ""):
        rows = valid if len(valid) == 1 else []
        for clause in re.split(r"[,，](?!\d{3})", sentence):
            named = [row for row in table if any(re.search(r"(?<![A-Za-z0-9])" + re.escape(name) + r"(?![A-Za-z0-9])", clause, re.I)
                     for name in (row.get("ticker"), row.get("company")) if name)]
            if named:
                rows = [r for r in named if r in valid]
            metric = next((k for label, k in metrics.items() if label in clause), None)
            for number in text_numbers(clause):
                values = []
                if len(rows) == 1:
                    row = rows[0]
                    years = re.findall(r"(?:19|20)\d{2}年", clause)
                    if years and row.get("period") and str(row["period"])[:4] != years[-1][:4]:
                        problems.append(f"「{number['text']}」期间不符")
                        continue
                    for key, value in row.items():
                        if metric and metric != key or not isinstance(value, (int, float)):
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
                    "units": "*_yi in 亿美元, *_pct in %, pe and ev_ebitda in times",
                    "next": (
                        "Write the Chinese summary from this table only, with a link to every report; "
                        'then call research_batch(action="check", summary=...) and fix any number it lists.'
                    ),
                },
                tool_call_id,
            )
        problems = check_summary(summary or "", table)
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
