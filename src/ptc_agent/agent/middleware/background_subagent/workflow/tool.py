"""RunWorkflow tool factory for server-side JavaScript orchestration."""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Annotated, Any

import structlog
from langchain_core.messages import ToolMessage
from langchain_core.tools import BaseTool, InjectedToolCallId, tool
from langgraph.config import get_config

from ptc_agent.agent.capabilities import RESEARCH_PRODUCE, card_from_data
from ptc_agent.agent.middleware.background_subagent.board import Board
from ptc_agent.agent.middleware.background_subagent.dispatch import (
    SubagentDispatcher,
)
from ptc_agent.agent.middleware.background_subagent.registry import TaskWriterLive
from ptc_agent.agent.middleware.background_subagent.task import (
    WORKFLOW_SUBAGENT_TYPE,
)
from ptc_agent.agent.middleware.background_subagent.spawn import (
    RunLedgerUnavailable,
    SpawnError,
    SpawnStoppedError,
    TaskRunRefused,
    spawn_task_writer,
    stopped_launch_artifact,
)
from ptc_agent.agent.middleware.background_subagent.workflow.driver import (
    WorkflowDriver,
    WorkflowRunSpec,
    run_dir,
)
from ptc_agent.agent.middleware.background_subagent.workflow.engine import (
    MAX_DESCRIPTION_CHARS,
    WorkflowScriptError,
    acompile_check,
)
from ptc_agent.agent.middleware.background_subagent.workflow.prebuilt import (
    PrebuiltWorkflowRegistry,
)
from ptc_agent.agent.middleware.background_subagent.workflow.registry import (
    WorkflowCatalog,
    WorkflowEntry,
    params_problem,
)
from ptc_agent.core.paths import (
    HIDDEN_DIR_NAMES,
    MEMO_USER_DIR,
    MEMORY_USER_DIR,
    WorkspaceLayout,
)
from ptc_agent.core.project_context import current_project
from src.observability import mark_tool_failed

logger = structlog.get_logger(__name__)

# Derived from the canonical path vocabulary rather than re-spelled here: a
# script under one of these lives in the store or in agent infrastructure, not
# on the workspace filesystem the backend reads from.
_UNREADABLE_SCRIPT_PREFIXES: tuple[str, ...] = (
    f"{MEMORY_USER_DIR}/",
    f"{WorkspaceLayout.MEMORY_DIR}/",
    f"{MEMO_USER_DIR}/",
)


class _Refused(Exception):
    """Carries the reply a refused call answers with, raised by the phase
    helpers so a resolved script has exactly one shape at the call site.

    A refusal starts no run, so no task artifact binds the launch card and no
    channel will ever close it: the reply is the only signal the card has to
    settle on. That is why the failure status, and the prefix, are stamped
    here rather than written at each raise.
    """

    def __init__(self, reason: str, *, failure: str | None = None) -> None:
        reply = reason if reason[:5].lower() == "error" else f"Error: {reason}"
        super().__init__(reply)
        self.reply = reply
        # Set when the refusal is our infrastructure failing rather than the
        # call asking for something it can't have, so tracing counts it as a
        # tool failure; most refusals are the agent's own to correct.
        self.failure = failure

    def as_reply(self, tool_call_id: str) -> str | ToolMessage:
        """The refusal as the tool's return value, carrying ``status="error"``.

        Without a tool_call_id there is no ToolMessage to build, so the text
        falls back to the caller's own default status.
        """
        if not tool_call_id:
            return self.reply
        return ToolMessage(
            content=self.reply,
            tool_call_id=tool_call_id,
            name="RunWorkflow",
            status="error",
        )


def _script_path_forms(backend: Any, path: str) -> set[str]:
    """Every spelling of ``path`` the guard has to answer for.

    The router picks a mount from the *normalized* path, so a guard reading
    only the caller's text refuses `.agents/user/memo/x.js` while admitting
    the absolute spelling of that same file. Checking both forms rather than
    replacing one with the other keeps canonicalization able to add refusals
    and never to remove them, so a backend without these helpers degrades to
    the raw check instead of opening a hole.
    """
    forms = {path}
    try:
        forms.add(backend.virtualize_path(backend.normalize_path(path)))
    except Exception:  # noqa: BLE001 - a backend that cannot canonicalize
        logger.debug("script_path canonicalization unavailable", path=path)
    return forms


def _script_path_is_unreadable(path: str) -> bool:
    # Whole segments, not substrings: both vocabularies name directories, and
    # matching them anywhere in the text refuses ordinary files whose name
    # merely contains one (`workflows/company_internal.js`).
    normalized = path.strip("/")
    segments = [segment for segment in normalized.split("/") if segment not in ("", ".")]
    if any(segment in HIDDEN_DIR_NAMES for segment in segments):
        return True
    return any(
        normalized.startswith(prefix) for prefix in _UNREADABLE_SCRIPT_PREFIXES
    )


def _reply_with_artifact(
    run_task: Any,
    result_text: str,
    *,
    workflow_name: str,
    description: str,
    tool_call_id: str,
) -> str | ToolMessage:
    """Carry the artifact that binds the frontend card to the run's task lane.

    Every reply naming a live run goes through here — a checkpoint
    re-execution reattaches to a run the card still has to find, so answering
    it with bare text would leave the recovered run uncarded.
    """
    if not tool_call_id:
        return result_text
    # ``action: "workflow"`` — deliberately NOT "init": the history
    # TaskLaneProjector claims checkpoint namespaces for init/resume
    # launches, and a workflow run task has none (its writer is the
    # driver coroutine). The artifact still flows through the live SSE
    # producer, the projector, and replay status stamping, which is what
    # binds the frontend card to the run's task lane.
    return ToolMessage(
        content=result_text,
        tool_call_id=tool_call_id,
        name="RunWorkflow",
        additional_kwargs={
            "task_artifact": {
                "task_id": run_task.task_id,
                "task_run_id": run_task.task_run_id,
                "action": "workflow",
                "description": description,
                "prompt": description,
                "type": "workflow",
                "workflow": workflow_name,
            }
        },
    )


def _stopped_reply(run_task: Any, tool_call_id: str) -> str | ToolMessage:
    """A launch a stop refused mid-setup, which settles its card as stopped."""
    reply = f"Workflow run {run_task.display_id} was stopped before it started."
    if not tool_call_id:
        return reply
    return ToolMessage(
        content=reply,
        tool_call_id=tool_call_id,
        name="RunWorkflow",
        artifact=stopped_launch_artifact(),
    )


def _run_started_reply(
    run_task: Any,
    *,
    workflow_name: str,
    description: str,
    base_rel: str,
    tool_call_id: str,
) -> str | ToolMessage:
    """The launch reply, plus the artifact binding the card to the run."""
    result_text = (
        f"Workflow run started: **{run_task.display_id}**\n"
        f"- Workflow: {workflow_name}\n"
        "- Status: Running in background\n"
        f"- Run files: {base_rel}/\n\n"
        "You will be notified when it finishes. "
        f"Per-child records are in {base_rel}/children/."
    )
    return _reply_with_artifact(
        run_task,
        result_text,
        workflow_name=workflow_name,
        description=description,
        tool_call_id=tool_call_id,
    )


def create_run_workflow_tool(
    *,
    dispatcher: SubagentDispatcher,
    backend: Any,
    thread_id: str,
    short_thread_id: str,
    store: Any | None = None,
    user_id: str | None = None,
    prebuilt_workflows: PrebuiltWorkflowRegistry | None = None,
    research_scope: dict[str, Any] | None = None,
    research_access: Any | None = None,
    research_seal: Any | None = None,
    research_producing: bool = False,
    catalog: WorkflowCatalog | None = None,
    board: Board | None = None,
) -> BaseTool:
    mw = dispatcher.middleware
    registry = dispatcher.registry
    bound_user_id = user_id
    catalog = catalog or WorkflowCatalog(prebuilt=prebuilt_workflows, store=store, user_id=user_id)
    # Counting open runs and landing this one's ledger row have to be one
    # critical section: ToolNode gathers a message's tool calls, so sibling
    # RunWorkflow calls run concurrently here, both the count and the insert
    # suspend, and unlike the per-task slot this cap has no DB constraint
    # behind it. A process-local lock suffices because an admission cannot
    # complete without a live root-guard session — `_acquire_task_ns` fails
    # closed, so a worker whose guard died reaches the count but never the
    # insert. That stops holding if RunWorkflow ceases to be main-agent-only,
    # or the admit ceases to be namespace-fenced; either would need an advisory
    # lock spanning count and insert.
    admission_lock = asyncio.Lock()

    def _unknown_workflow_error(name: str) -> str:
        names = prebuilt_workflows.names() if prebuilt_workflows is not None else []
        broken = prebuilt_workflows.problems.get(name) if prebuilt_workflows is not None else None
        if broken:
            return f"Workflow '{name}' exists but cannot run: {broken}. Tell the user what to correct in its file; do not do its work another way."
        available = (
            f" Available pre-built workflows: {', '.join(names)}." if names else ""
        )
        return (
            f"Unknown workflow '{name}'.{available} "
            "Workflows live in .agents/workflows/<name>.js."
        )

    async def _resolve_script(
        script: str | None, script_path: str | None, workflow: str | None
    ) -> tuple[str, str, WorkflowEntry | None]:
        """Resolve whichever of the three source modes was given to
        ``(script, source, entry)``, refusing rather than returning on
        failure; ``entry`` is the catalog's, for a workflow run by name."""
        if script_path is not None:
            if any(
                _script_path_is_unreadable(form)
                for form in _script_path_forms(backend, script_path)
            ):
                raise _Refused(
                    f"script_path '{script_path}' is not on the "
                    "workspace filesystem — memory, memo and _internal paths "
                    "are managed elsewhere. Pass the script inline with "
                    "'script', or save it as .agents/workflows/<name>.js and "
                    "run it by name with 'workflow'."
                )
            try:
                from_file = await backend.aread_text(script_path)
            except Exception as error:
                # The reason stays in the log: a backend failure here is a
                # store or transport error whose text can carry hosts and
                # query fragments, and this reply is handed to the model and
                # persisted with the turn. Retryability is all the caller can
                # act on anyway.
                logger.warning(
                    "Workflow script_path read failed",
                    script_path=script_path,
                    exc_info=True,
                )
                raise _Refused(
                    f"could not read script_path '{script_path}'. "
                    "Try again, or pass the script inline.",
                    failure="script_read_failed",
                ) from error
            if not from_file:
                raise _Refused(
                    f"script_path '{script_path}' is missing or empty."
                )
            return from_file, "file", None

        if workflow is not None:
            try:
                resolved = await catalog.resolve(workflow)
            except Exception as error:
                logger.warning(
                    "Workflow store read failed",
                    workflow=workflow,
                    user_id=bound_user_id,
                    exc_info=True,
                )
                raise _Refused(
                    f"could not read workflow '{workflow}' from the "
                    "workflow store. Try again, or pass the script inline.",
                    failure="workflow_store_unavailable",
                ) from error
            if resolved is None:
                raise _Refused(_unknown_workflow_error(workflow))
            return resolved.script, resolved.source, resolved

        return script or "", "inline", None

    async def _earlier_run(run_id: str) -> dict[str, Any]:
        """The snapshot of a run to go on with: how it was started."""
        folder = run_dir(short_thread_id, run_id)
        try:
            record = json.loads(await backend.aread_text(f"{folder}/run.json") or "null")
        except Exception:
            record = None
        if not isinstance(record, dict):
            raise _Refused(f"there is no earlier workflow run '{run_id}' in this conversation to go on with")
        if not record.get("workflow"):
            record["script"] = await backend.aread_text(f"{folder}/workflow.js")
        return record

    async def _admit_run(
        run_task: Any, caps: Any, *, description: str, launch_tool_call_id: str
    ) -> None:
        """Take the per-thread run slot and bear the ledger row under one lock,
        stamping ``task_run_id``; refuses without leaving a claimable entry."""
        async with admission_lock:
            active_ids: list[str]
            run_ledger = getattr(registry, "run_ledger", None)
            if run_ledger is None:
                # No ledger to consult (CLI): one process holds every run, so
                # its registry is the whole truth rather than a slice of it.
                active_ids = [
                    task.task_id
                    for task in await registry.get_all_tasks()
                    if task.subagent_type == "workflow"
                    and task.is_pending
                    and task.task_id != run_task.task_id
                ]
            else:
                try:
                    rows = await run_ledger.list_open_workflow_runs()
                except Exception as error:
                    # A ledgered deployment is multi-worker, so the local
                    # registry is a fraction of the truth, not a degraded
                    # copy of it — counting it here would hand every worker a
                    # fresh quota. Refuse: this is admission, where a re-read
                    # is the caller's next message, not a stuck state.
                    logger.warning(
                        "Workflow cap ledger read failed; refusing admission",
                        thread_id=thread_id,
                        exc_info=True,
                    )
                    run_task.mark_never_started("workflow cap ledger unreadable")
                    raise _Refused(
                        "could not read the workflow run ledger to "
                        "check the per-thread cap. Try again shortly.",
                        failure=RunLedgerUnavailable.failure,
                    ) from error
                active_ids = [
                    str(row["task_id"])
                    for row in rows
                    if str(row["task_id"]) != run_task.task_id
                ]
            if len(active_ids) >= caps.max_runs_per_thread:
                running = ", ".join(active_ids)
                run_task.mark_never_started("per-thread workflow cap reached")
                raise _Refused(
                    f"{len(active_ids)} workflow run(s) already active "
                    f"({running}); the per-thread cap is "
                    f"{caps.max_runs_per_thread}. "
                    "Start this run once one finishes, or cancel one first."
                )

            # A workflow run task is a turn-lifecycle run like any Task spawn,
            # so it is admitted the same way — inside the cap's critical
            # section, since the ledger row is what the count reads.
            try:
                admitted = await mw.admit_task_run(
                    run_task,
                    cause="init",
                    description=description,
                    launch_tool_call_id=launch_tool_call_id,
                    parent_run_id=run_task.spawned_run_id,
                )
            except TaskRunRefused as refusal:
                run_task.mark_never_started(refusal.settle_reason)
                raise _Refused(
                    f"could not start {run_task.display_id} — "
                    f"{refusal.reason}.",
                    failure=refusal.failure,
                ) from refusal
            run_task.task_run_id = admitted or None

    async def _launch(
        script: str | None,
        script_path: str | None,
        workflow: str | None,
        params: Any,
        description: str | None,
        tool_call_id: str,
        resume_from: str | None = None,
        answers: dict[str, Any] | None = None,
        dry_run: bool = False,
    ) -> str | ToolMessage:
        """Every path that starts a run, raising ``_Refused`` for those that
        do not — so the caller turns a refusal into a reply exactly once. A
        stop that lands mid-setup is a cancellation, not a refusal, and
        replies stopped instead."""
        if resume_from is not None:
            resume_from = str(resume_from).removeprefix("Task-").strip()
            earlier = await _earlier_run(resume_from)
            if script is None and script_path is None and workflow is None:
                # Started again as it was: a named workflow by its name, so a
                # snapshot file can never stand in for a shipped script.
                workflow, script = earlier.get("workflow"), earlier.get("script")
            if params is None:
                params = earlier.get("params")
            answers = {**(earlier.get("answers") or {}), **(answers or {})}
        sources = (script, script_path, workflow)
        if sum(source is not None for source in sources) != 1:
            raise _Refused(
                "Provide exactly one of 'script', 'script_path', "
                "or 'workflow'."
            )

        # A ledgered run answers TaskOutput from its archived result, which
        # only a checkpointer can hold. Refusing here beats admitting a run
        # whose result would be unreadable the moment its turn ends.
        if getattr(registry, "run_ledger", None) is not None and mw.checkpointer is None:
            raise _Refused(
                "workflow runs are unavailable — no checkpointer is "
                "configured for this thread."
            )

        script, script_source, entry = await _resolve_script(
            script, script_path, workflow
        )
        if research_producing and not dry_run and not (entry is not None and entry.card.allows(RESEARCH_PRODUCE)):
            # Whatever the model makes of a failed research, the way round it
            # is not a script of its own.
            raise _Refused(
                "This research has not been delivered: until then its thread only runs its own workflow. "
                "Tell the user what failed and stop; they continue it from the result card."
            )
        if entry is not None:
            problem = params_problem(entry.card, params)
            if problem:
                raise _Refused(f"工作流 '{workflow}' 的{problem}")
            if entry.card.where == "research" and research_scope is None:
                raise _Refused(
                    f"'{workflow}' runs only in a company-research thread of its own. "
                    "Use StartCompanyResearch to start one; to use a research already delivered, "
                    "pass its thread id as the param 'research' of research-question or research-memo."
                )

        from src.config.settings import get_workflow_orchestration_config

        caps = get_workflow_orchestration_config()
        if len(script.encode()) > caps.max_script_bytes:
            raise _Refused(
                f"Invalid workflow script — script exceeds "
                f"{caps.max_script_bytes // 1024}KB"
            )
        try:
            meta = await acompile_check(script)
        except WorkflowScriptError as error:
            raise _Refused(f"Invalid workflow script — {error}") from error
        try:
            card = entry.card if entry is not None else card_from_data(meta.name, meta.card, description=meta.description)
        except ValueError as error:
            raise _Refused(f"Invalid workflow script — {error}") from error
        # A name-resolved run is announced, framed and carded under meta.name,
        # so a script saved as one name and declaring another runs as the
        # other everywhere — while the REST surface lists it invalid.
        if workflow is not None and meta.name != workflow:
            raise _Refused(
                f"workflow '{workflow}' declares meta.name "
                f"'{meta.name}'. Rename one so they agree, then run it again."
            )

        if dry_run:
            from ptc_agent.agent.middleware.background_subagent.workflow.dry_run import (
                rehearse,
            )

            return json.dumps(
                await rehearse(script, params, card=card, source=script_source, roles=dispatcher.subagent_types, catalog=catalog, caps=caps),
                ensure_ascii=False, indent=1,
            )

        # One bounded launch description for every sink. `meta.description`
        # is capped at extraction precisely because it is copied into the
        # registry, the run ledger, the launch stream and the task artifact —
        # the tool argument overrides it and reaches all four, so it answers
        # to the same cap rather than to the model's restraint.
        launch_description = (description or meta.description)[:MAX_DESCRIPTION_CHARS]

        # Capture turn attribution at call time: the run stamp children
        # inherit and the configurable they run under. The turn's run_id
        # must come from metadata — langchain's patch_config strips the
        # top-level run_id from tool-call configs (the handler stamps both).
        config = get_config() or {}
        configurable = dict(config.get("configurable") or {})
        metadata = config.get("metadata") or {}
        launch_run_id = metadata.get("run_id") or config.get("run_id")

        # A checkpoint re-execution of an already-spawned call raises
        # TaskWriterLive — answer idempotently with the live run.
        launch_tool_call_id = tool_call_id or f"wfrun-{uuid.uuid4().hex[:12]}"
        try:
            run_task = await registry.register(
                tool_call_id=launch_tool_call_id,
                description=launch_description,
                prompt=script[:500],
                subagent_type=WORKFLOW_SUBAGENT_TYPE,
                run_id=str(launch_run_id) if launch_run_id else None,
            )
        except TaskWriterLive as exc:
            existing = exc.task
            return _reply_with_artifact(
                existing,
                f"Workflow run already active: **{existing.display_id}** "
                f"({meta.name}). You will be notified when it finishes.",
                workflow_name=meta.name,
                description=launch_description,
                tool_call_id=tool_call_id,
            )

        # Admission runs AFTER registration so a checkpoint re-execution of a
        # live call reattaches idempotently above instead of tripping over its
        # own run in the count.
        # A refused admission leaves the id nowhere — and a never-started entry
        # has no writer, capture or usage, which is exactly what stops a
        # collector claiming and evicting it. Same asymmetry the direct-dispatch
        # path handles, and the same guard: `discard_unstarted` refuses anything
        # that settled some other way, so a stop mid-admission keeps its entry.
        try:
            await _admit_run(
                run_task,
                caps,
                description=launch_description,
                launch_tool_call_id=launch_tool_call_id,
            )
        except BaseException:
            await registry.discard_unstarted(launch_tool_call_id)
            raise

        # A message sent to a workflow that never looks for one would be lost
        # without a word: ``Task(action="update")`` refuses instead.
        run_task.takes_messages = card.takes_messages or "inbox(" in script

        base_rel = run_dir(short_thread_id, run_task.task_id)
        artifacts = {
            "run.json": json.dumps({
                "workflow": workflow, "name": meta.name, "source": script_source, "params": params,
                "answers": answers or {}, "resume_from": resume_from,
            }, ensure_ascii=False, default=str),
            "workflow.js": script,
            "args.json": json.dumps(params, ensure_ascii=False, default=str),
        }
        for filename, content in artifacts.items():
            try:
                await backend.awrite_text(f"{base_rel}/{filename}", content)
            except Exception:
                logger.warning(
                    "Failed to snapshot workflow artifact",
                    path=f"{base_rel}/{filename}",
                    exc_info=True,
                )

        spec = WorkflowRunSpec(
            run_task=run_task,
            registry=registry,
            dispatcher=dispatcher,
            backend=backend,
            checkpointer=mw.checkpointer,
            thread_id=thread_id,
            short_thread_id=short_thread_id,
            script=script,
            script_args=params,
            meta=meta,
            source=script_source,
            base_configurable=configurable,
            caps=caps,
            project=current_project(),
            research_scope=research_scope,
            card=card,
            research_access=research_access,
            research_seal=research_seal,
            catalog=catalog,
            board=board,
            resume_from=resume_from,
            answers=answers or {},
        )
        driver = WorkflowDriver(spec)
        try:
            await spawn_task_writer(
                mw,
                run_task,
                driver.run,
                prompt=launch_description,
                label="Workflow run",
                name=f"workflow_run_{run_task.display_id}",
                action="init",
            )
        except SpawnStoppedError:
            return _stopped_reply(run_task, tool_call_id)
        except SpawnError as error:
            raise _Refused(
                f"could not start {run_task.display_id} — {error}.",
                failure=type(error).__name__,
            ) from error

        logger.info(
            "Workflow run started",
            wf_task_id=run_task.task_id,
            workflow=meta.name,
            thread_id=thread_id,
        )
        return _run_started_reply(
            run_task,
            workflow_name=meta.name,
            description=launch_description,
            base_rel=base_rel,
            tool_call_id=tool_call_id,
        )

    @tool("RunWorkflow")
    async def run_workflow(
        script: str | None = None,
        script_path: str | None = None,
        workflow: str | None = None,
        params: Any = None,
        description: str | None = None,
        resume_from: str | None = None,
        answers: dict[str, Any] | None = None,
        dry_run: bool = False,
        tool_call_id: Annotated[str, InjectedToolCallId] = "",
    ) -> str | ToolMessage:
        """Run a JavaScript workflow script server-side to orchestrate subagents.

        Use for multi-subagent pipelines instead of issuing many Task calls.
        Provide a script with a ``meta`` literal that uses ``agent()``,
        ``parallel()``, ``pipeline()``, ``phase()`` and ``log()``; or run a
        saved or pre-built workflow by name. ``params`` is exposed to the
        script as its ``args`` global.

        ``resume_from`` (an earlier run's id, on its own or with a corrected
        script) goes on with a run that failed, was stopped or asked the user
        something: steps whose inputs did not change are reused, not run
        again. ``answers`` maps a question key to the user's answer.
        ``dry_run`` rehearses the workflow without calling a model and reports
        its dispatches, layers, permissions and what happens when a step fails.
        """
        # The one place a refusal becomes a reply. A launch that is turned away
        # never starts a run, so nothing binds its card and no channel closes —
        # the reply text is the card's only settle signal, and routing every
        # refusal through `_Refused` is what keeps that text one shape.
        try:
            return await _launch(
                script, script_path, workflow, params, description, tool_call_id,
                resume_from=resume_from, answers=answers, dry_run=dry_run,
            )
        except _Refused as refused:
            if refused.failure:
                mark_tool_failed(refused.failure)
            return refused.as_reply(tool_call_id)

    return run_workflow
