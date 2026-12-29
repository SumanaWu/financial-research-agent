"""Adding a workflow without touching the host."""

from __future__ import annotations

import json

import pytest
from langgraph.store.memory import InMemoryStore

from ptc_agent.agent.backends.workflows import build_workflow_value, workflow_key, workflow_namespace
from ptc_agent.agent.capabilities import card_from_data
from ptc_agent.agent.middleware.background_subagent.workflow.declarative import (
    PlanError,
    compile_plan,
    plan_of_script,
    plan_problems,
)
from ptc_agent.agent.middleware.background_subagent.workflow.dry_run import rehearse
from ptc_agent.agent.middleware.background_subagent.workflow.engine import WorkflowScriptError, compile_check
from ptc_agent.agent.middleware.background_subagent.workflow.prebuilt import PrebuiltWorkflowRegistry, get_prebuilt_workflows
from ptc_agent.agent.middleware.background_subagent.workflow.registry import WorkflowCatalog, params_problem

from .test_driver import Immediate, _caps, _make_driver, _script

ROLES = ["data-prep", "equity-analyst", "general-purpose", "research", "verifier", "research-editor"]
PLAN = {
    "name": "compare-capex",
    "purpose": "Compare the capital expenditure of several companies.",
    "params": {"type": "object", "properties": {"tickers": {"type": "array", "items": {"type": "string"}}}, "required": ["tickers"]},
    "permissions": ["output.write"],
    "steps": [
        {"id": "data", "by": "data-prep", "goal": "Collect capex of {params.tickers}"},
        {"id": "news", "by": "research", "goal": "What management said about capex", "optional": True},
        {"id": "write", "by": "equity-analyst", "goal": "Compare them", "needs": ["data", "news"], "deliverable": "claims", "gate": "verified"},
        {"id": "file", "by": "action:render_claims", "needs": ["write"]},
    ],
}


def ok(value) -> Immediate:
    return Immediate({"success": True, "result": value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)})


# --- declared workflows ----------------------------------------------------------


def test_a_plan_becomes_a_script_with_its_card() -> None:
    script = compile_plan(PLAN)
    meta = compile_check(script)
    card = card_from_data(meta.name, meta.card, description=meta.description)
    assert meta.name == "compare-capex" and card.permissions == ("output.write",) and card.params["required"] == ["tickers"]
    assert plan_of_script(script)["steps"] == PLAN["steps"] and plan_of_script("return 1") is None


@pytest.mark.parametrize(("change", "said"), [
    ({"steps": []}, "non-empty"),
    ({"steps": [{"id": "a", "by": "data-prep", "goal": "x", "needs": ["b"]}, {"id": "b", "by": "data-prep", "goal": "x", "needs": ["a"]}]}, "wait for each other"),
    ({"steps": [{"id": "a", "by": "data-prep", "goal": "x", "needs": ["zz"]}]}, "zz"),
    ({"steps": [{"id": "a", "by": "data-prep"}]}, "goal must say"),
    ({"steps": [{"id": "a", "by": "nobody", "goal": "x"}]}, "unknown sub-agent"),
    ({"steps": [{"id": "a", "by": "action:delete_all"}]}, "unknown action"),
    ({"steps": [{"id": "a", "by": "data-prep", "goal": "x", "deliverable": "text", "gate": "verified"}]}, "checks claims"),
    ({"steps": [{"id": "a", "by": "data-prep", "goal": "x", "tols": []}]}, "tols"),
    ({"output": "nope"}, "not a step"),
    ({"steps": [{"id": "a", "by": "data-prep", "goal": "x", "size": "huge"}]}, "size must be"),
    ({"fill": "no"}, "fill must be"),
])
def test_a_plan_that_cannot_run_says_everything_wrong_with_it(change, said) -> None:
    assert any(said in p for p in plan_problems({**PLAN, **change}, roles=set(ROLES)))


def test_a_plan_may_size_its_steps_and_turn_gap_filling_off() -> None:
    steps = [{**PLAN["steps"][0], "size": "small"}, *PLAN["steps"][1:]]
    ran = plan_of_script(compile_plan({**PLAN, "steps": steps, "fill": False}))
    assert ran["fill"] is False and ran["steps"][0]["size"] == "small"


def test_a_bad_plan_does_not_compile() -> None:
    with pytest.raises(PlanError, match="wait for each other"):
        compile_plan({**PLAN, "steps": [{"id": "a", "by": "x", "goal": "x", "needs": ["a"]}]})


@pytest.mark.asyncio
async def test_declared_steps_run_through_the_board_and_the_gate() -> None:
    finding = {"status": "done", "summary": "两家数据", "findings": [
        {"text": "微软资本开支 444.77 亿美元", "sources": ["https://sec.gov/msft"]},
        {"text": "苹果资本开支 112.84 亿美元", "sources": ["https://sec.gov/aapl"]}]}
    driver, _, dispatcher, backend = await _make_driver(
        compile_plan(PLAN), subagent_types=ROLES, script_args={"tickers": ["MSFT", "AAPL"]},
        behaviors=[
            ok(finding),
            Immediate({"success": False, "error": "KeyError"}), Immediate({"success": False, "error": "KeyError"}),
            ok({"status": "done", "claims": [
                {"text": "微软资本开支 444.77 亿美元，是苹果的 3.94 倍", "sources": ["b1", "b2"]},
                {"text": "苹果明年会翻倍", "sources": ["b2"]}], "open_questions": []}),
            ok({"results": [{"claim": 0, "ok": True}, {"claim": 1, "ok": False, "problem": "没有依据的预测"}], "issues": []}),
            ok({"fixes": [{"index": 1, "drop": True}]}),
        ],
    )
    summary = await driver.run()
    result = json.loads(backend.writes[f"{driver.base_rel}/result.json"])
    # What the main agent adds in its own words is not covered by the check.
    assert "was not checked" in result["how_to_report"]
    assert result["status"] == "done", summary
    assert [c["text"] for c in result["claims"]] if result.get("claims") else True
    written = next(v for k, v in backend.writes.items() if k.startswith("reports/"))
    assert "3.94 倍[1][2]" in written and "https://sec.gov/msft" in written and "翻倍" not in written
    assert "没有完成" in written and any("news" in g for g in result["gaps"])
    prompts = [c["prompt"] for c in dispatcher.calls]
    assert "MSFT" in prompts[0] and "[b1]" in prompts[3]
    # The verifier and the revision open with the same material as the writer.
    assert prompts[4][:200] == prompts[3][:200] == prompts[5][:200]


# --- where workflows come from -------------------------------------------------------


def _write(root, name: str, plan: dict) -> None:
    folder = root / "workflows" / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "workflow.json").write_text(json.dumps({**plan, "name": name}))


def test_a_workflow_dropped_in_the_repository_is_there_without_a_restart(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    shipped = {**PLAN, "use_when": "u", "returns": "r"}
    assert get_prebuilt_workflows().names() == []
    _write(tmp_path, "one", shipped)
    first = get_prebuilt_workflows()
    assert first.names() == ["one"] and get_prebuilt_workflows() is first
    _write(tmp_path, "two", shipped)
    _write(tmp_path, "broken", {**shipped, "steps": []})
    again = get_prebuilt_workflows()
    assert again.names() == ["one", "two"] and "non-empty" in again.problems["broken"]


async def _saved(store, name: str, script: str) -> None:
    await store.aput(workflow_namespace("u1"), workflow_key(name), build_workflow_value(script, None))


@pytest.mark.asyncio
async def test_a_saved_workflow_shadows_a_plain_one_but_never_a_protected_one(tmp_path) -> None:
    shipped = {**PLAN, "use_when": "u", "returns": "r"}
    _write(tmp_path, "plain", shipped)
    _write(tmp_path, "sealed", {**shipped, "protected": True})
    store = InMemoryStore()
    for name in ("plain", "sealed", "mine"):
        await _saved(store, name, f"export const meta = {{name: '{name}', description: 'saved', use_when: 'my case'}};\nreturn 1;")

    async def plugins():
        return {"mine": "x", "theirs": "export const meta = {name: 'theirs', description: 'from a plugin'};\nreturn 2;"}

    catalog = WorkflowCatalog(prebuilt=PrebuiltWorkflowRegistry(tmp_path), store=store, user_id="u1", plugins=plugins)
    assert [(await catalog.resolve(n)).source for n in ("plain", "sealed", "mine", "theirs")] == ["saved", "builtin", "saved", "plugin"]
    assert await catalog.resolve("nobody") is None
    assert [e.name for e in await catalog.own_entries()] == ["mine", "plain", "theirs"]
    assert {c.name for c in await catalog.cards()} == {"mine", "plain", "sealed", "theirs"}


def test_a_declared_card_cannot_claim_what_is_the_products() -> None:
    with pytest.raises(ValueError, match="only for the workflows shipped"):
        card_from_data("x", {"permissions": ["research.produce"]})
    card = card_from_data("x", {"protected": True, "where": "research"})
    assert not card.protected and card.where == ""
    with pytest.raises(WorkflowScriptError, match="capability card"):
        compile_check(f"export const meta = {{name: 'x', description: 'd', purpose: '{'a' * 20000}'}};")


def test_the_shipped_workflows_say_what_they_may_do() -> None:
    registry = PrebuiltWorkflowRegistry()
    assert registry.problems == {}
    produces = [c.name for c in registry.cards() if c.allows("research.produce")]
    assert produces == ["company-research"]
    assert all(registry.card(n).protected for n in ("company-research", "research-question", "research-memo"))
    assert params_problem(registry.card("research-question"), {}) and not params_problem(registry.card("research-question"), {"question": "为什么？"})


# --- permissions -------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_script_does_only_what_its_card_allows() -> None:
    asked = []

    async def access(thread_id: str) -> dict:
        asked.append(thread_id)
        if thread_id == "gone":
            raise ValueError("那份研究还没有交付")
        return {"spec": {}, "version": 1}

    async def attempt(card: str, body: str) -> str:
        script = f"export const meta = {{name: 't', description: 'd', {card}}};\ntry {{ return await ({body}); }} catch (e) {{ return e.name + ': ' + e.message; }}"
        driver, _, _, backend = await _make_driver(
            script, research_access=access, files={"research/r1/briefs/common.md": "BRIEF"},
        )
        await driver.run()
        return json.loads(backend.writes[f"{driver.base_rel}/result.json"])

    read = "permissions: ['evidence.read']"
    assert "evidence.read" in await attempt("", "research('brief', {task: 'common', research: 'r1'})")
    assert (await attempt(read, "research('brief', {task: 'common', research: 'r1'})"))["text"] == "BRIEF"
    assert "还没有交付" in await attempt(read, "research('brief', {task: 'common', research: 'gone'})")
    assert "research.produce" in await attempt(read, "research('collect', {research: 'r1'})")
    assert "output.write" in await attempt(read, "act('render_claims', {claims: []})")
    assert "not a place" in await attempt("permissions: ['output.write']", "act('render_claims', {claims: [], file: 'research/r1/report.md'})")
    assert "not a place" in await attempt("permissions: ['output.write']", "act('render_claims', {claims: [], file: '.agents/x.md'})")
    assert "gone" in asked and set(asked) == {"r1", "gone"}


# --- one workflow as a step of another ---------------------------------------------------


class _Catalog:
    def __init__(self, **scripts: str) -> None:
        self.scripts = scripts

    async def resolve(self, name):
        from ptc_agent.agent.middleware.background_subagent.workflow.registry import WorkflowEntry

        script = self.scripts.get(name)
        if script is None:
            return None
        meta = compile_check(script)
        return WorkflowEntry(name, "saved", script, card_from_data(name, meta.card, description=meta.description))

    async def cards(self):
        return [(await self.resolve(n)).card for n in self.scripts]


@pytest.mark.asyncio
async def test_a_called_workflow_shares_the_cap_and_the_ledger_and_goes_one_level_deep() -> None:
    inner = "export const meta = {name: 'inner', description: 'd', params: {type: 'object', required: ['q']}};\nphase('P'); const a = await agent('inner ' + args.q); let deeper = null; try { await workflow('inner', {q: 1}) } catch (e) { deeper = e.message } return {a, deeper};"
    driver, _, dispatcher, backend = await _make_driver(
        _script("const r = await workflow('inner', {q: 'x'}); const b = await agentResult('outer'); let bad = null; try { await workflow('inner') } catch (e) { bad = e.message } return {r, b, bad};"),
        behaviors=[ok("A")], caps=_caps(max_dispatches_per_run=1), catalog=_Catalog(inner=inner),
    )
    await driver.run()
    result = json.loads(backend.writes[f"{driver.base_rel}/result.json"])
    assert result["r"]["a"] == "A" and "cannot call a third" in result["r"]["deeper"]
    assert result["b"]["reason"] == "cap_reached" and "参数不对" in result["bad"]
    ledger = json.loads(backend.writes[f"{driver.base_rel}/ledger.json"])
    assert ledger["nested"] == [{"workflow": "inner", "source": "saved", "status": "completed"}]
    assert ledger["children"][0]["phase"] == "inner › P" and len(dispatcher.calls) == 1


# --- going on with an earlier run ----------------------------------------------------------


@pytest.mark.asyncio
async def test_a_resumed_run_reuses_what_did_not_change() -> None:
    body = "const a = await agent('one', {schema: {type: 'object'}}); const b = await agent('two'); if (!args.go) throw new Error('stopped'); return [a, b, await agent(args.go)];"
    first, _, _, backend = await _make_driver(_script(body), script_args={}, behaviors=[ok({"files": [{"path": "d.csv"}]}), ok("B")], files={"d.csv": "1"})
    with pytest.raises(Exception, match="stopped"):
        await first.run()

    async def again(files: dict, behaviors: list):
        driver, _, dispatcher, out = await _make_driver(
            _script(body), script_args={"go": "three"}, resume_from=first.wf_task_id, behaviors=behaviors, files={**backend.writes, **files},
        )
        driver.spec.short_thread_id = first.spec.short_thread_id
        await driver.run()
        return [c["prompt"].split("\n")[0] for c in dispatcher.calls], json.loads(out.writes[f"{driver.base_rel}/result.json"]), json.loads(out.writes[f"{driver.base_rel}/ledger.json"])

    prompts, result, ledger = await again({"d.csv": "1"}, [ok("C")])
    assert prompts == ["three"] and result == [{"files": [{"path": "d.csv"}]}, "B", "C"] and ledger["reused"] == 2
    # The file a step wrote has changed since: that step runs again, the other does not.
    prompts, _, ledger = await again({"d.csv": "2"}, [ok({"files": []}), ok("C")])
    assert prompts == ["one", "three"] and ledger["reused"] == 1


@pytest.mark.asyncio
async def test_a_question_ends_the_run_and_its_answer_goes_on_with_it() -> None:
    script = _script("const r = await parallel([() => askUser('用哪个口径？', {key: 'basis', options: ['GAAP', '调整后']})]); return r[0];")
    driver, _, _, backend = await _make_driver(script)
    summary = await driver.run()
    result = json.loads(backend.writes[f"{driver.base_rel}/result.json"])
    assert result["status"] == "needs_input" and result["options"] == ["GAAP", "调整后"] and f'resume_from="{driver.wf_task_id}"' in result["how_to_continue"]
    assert "completed" in summary
    driver, _, _, backend = await _make_driver(script, answers={"basis": "GAAP"})
    await driver.run()
    assert json.loads(backend.writes[f"{driver.base_rel}/result.json"]) == "GAAP"


@pytest.mark.asyncio
async def test_instructions_sent_to_a_run_reach_its_script_once() -> None:
    driver, registry, _, backend = await _make_driver(_script("const a = await inbox(); return [a, await inbox()];"))
    waiting = [{"job_id": "j1", "content": "也看现金流", "input_id": "i1", "sender": "agent"}]
    confirmed = []

    class Inbox:
        async def take_task(self, thread_id, task_id, task_run_id):
            assert task_id == driver.wf_task_id
            return [waiting.pop()] if waiting else []

        async def confirm_task(self, task_run_id, job_ids):
            confirmed.extend(job_ids)

    registry.report_inbox = Inbox()
    driver.spec.run_task.task_run_id = "run-1"
    driver.spec.checkpointer = None
    with pytest.raises(Exception, match="no checkpointer"):
        await driver.run()
    assert json.loads(backend.writes[f"{driver.base_rel}/result.json"]) == [[{"text": "也看现金流", "from": "agent"}], []]
    assert confirmed == ["j1"]


# --- rehearsals ----------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_rehearsal_says_what_a_workflow_costs_and_how_it_fails() -> None:
    script = compile_plan(PLAN)
    meta = compile_check(script)
    card = card_from_data(meta.name, meta.card)
    report = await rehearse(script, {"tickers": ["A"]}, card=card, source="saved", roles=ROLES)
    assert report["ok"], report
    assert report["dispatches"] == 4 and report["layers"] == 3 and report["permissions_used"] == ["output.write"]
    assert set(report["when_a_step_fails"]) == {"data", "news", "write", "Verify write"}
    assert all("仍然交付" in v for v in report["when_a_step_fails"].values())


@pytest.mark.asyncio
@pytest.mark.parametrize(("body", "said"), [
    ("return await agent('x', {agentType: 'nobody'});", "nobody"),
    ("return await act('render_claims', {claims: []});", "output.write"),
    ("return await workflow('nobody');", "no such workflow"),
    ("return missing.field;", "missing"),
])
async def test_a_rehearsal_finds_what_would_break(body, said) -> None:
    report = await rehearse(_script(body), None, card=card_from_data("t", {}), source="saved", roles=ROLES, catalog=_Catalog())
    assert not report["ok"] and said in report["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("name", "params"), [("research-question", {"question": "q?"}), ("research-memo", {"format": "pdf"})])
async def test_the_shipped_followups_pass_their_own_rehearsal(name, params) -> None:
    entry = WorkflowCatalog(prebuilt=PrebuiltWorkflowRegistry()).shipped(name)
    report = await rehearse(entry.script, params, card=entry.card, source="builtin", roles=[*ROLES, "sec-analyst"])
    assert report["ok"], report
