"""The workflows a user can run: shipped, brought by a plugin, or their own.

A workflow is written as a script or as declared steps (JSON); either is
checked and rehearsed without a model before it is kept, the same way the
agent's SaveWorkflow does it.
"""

from __future__ import annotations

import json

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from functools import partial
from typing import Any, Literal

from fastapi import APIRouter, FastAPI, HTTPException, Response
from pydantic import BaseModel, Field

from ptc_agent.agent.backends import namespace_write_lock
from ptc_agent.agent.backends.workflows import (
    WORKFLOW_NAME_RE,
    MalformedWorkflowError,
    build_workflow_value,
    workflow_key,
    workflow_name_from_key,
    workflow_namespace,
    workflow_script_byte_cap,
    workflow_script_from_value,
)
from ptc_agent.agent.middleware.background_subagent.workflow.engine import (
    WorkflowScriptError,
    acompile_check,
    compile_is_memoized,
)
from ptc_agent.agent.middleware.background_subagent.workflow.dry_run import (
    rehearse,
    sample,
)
from ptc_agent.agent.middleware.background_subagent.workflow.prebuilt import (
    get_prebuilt_workflows,
)
from ptc_agent.agent.middleware.background_subagent.workflow.registry import (
    WorkflowCatalog,
    params_problem,
)
from ptc_agent.agent.middleware.background_subagent.workflow.save import (
    SaveRefused,
    check_workflow,
)
from ptc_agent.agent.capabilities import CapabilityCard, card_from_data
from src.config.settings import get_workflow_orchestration_config
from src.server.app import setup
from src.server.app._store_helpers import (
    adelete,
    aget,
    aput,
    paginate_namespace,
    require_store,
)
from src.server.database.plugin_workflows import enabled_plugin_scripts
from src.server.utils.api import CurrentUserId

router = APIRouter(prefix="/api/v1/workflows", tags=["Workflows"])

# Describing a row means compiling it, and the agent mount writes scripts this
# router never saw — so a namespace can hold more uncompiled rows than the memo
# holds entries, and every listing would recompile all of them on the shared
# executor. Past this many fresh compiles a listing reports the row without a
# verdict; a namespace of ordinary size never reaches it.
_MAX_LIST_COMPILES = 32


class WorkflowWriteRequest(BaseModel):
    content: str


class WorkflowListEntry(BaseModel):
    name: str
    description: str | None
    # None when this listing did not check — see _MAX_LIST_COMPILES. Absent is
    # not invalid: GET /{name} still answers for the row.
    valid: bool | None
    builtin: bool
    shadows_builtin: bool = False
    source: Literal["builtin", "plugin", "saved"] = "saved"
    use_when: str = ""
    params: dict[str, Any] = Field(default_factory=dict)
    # "research": only in a company-research thread.
    where: str = ""
    permissions: list[str] = Field(default_factory=list)


class WorkflowReadResponse(BaseModel):
    name: str
    description: str | None
    content: str
    builtin: bool
    source: Literal["builtin", "plugin", "saved"] = "saved"


class RehearseRequest(BaseModel):
    params: Any = None


def _card_fields(card: CapabilityCard | None) -> dict[str, Any]:
    if card is None:
        return {}
    return {"use_when": card.use_when, "params": card.params, "where": card.where, "permissions": list(card.permissions)}


def _catalog(user_id: str) -> WorkflowCatalog:
    return WorkflowCatalog(
        prebuilt=get_prebuilt_workflows(), store=require_store(setup.store), user_id=user_id,
        plugins=partial(enabled_plugin_scripts, user_id),
    )


async def _roles(user_id: str) -> list[str]:
    """The sub-agents a workflow of this user's can dispatch."""
    from src.server.services.subagents import SubagentsUnavailable, list_subagents

    try:
        _ctx, views = await list_subagents(user_id)
    except SubagentsUnavailable as error:
        raise HTTPException(status_code=503, detail="Sub-agents could not be read. Retry shortly.") from error
    return sorted(v["name"] if isinstance(v, dict) else v.name for v in views if (v["enabled"] if isinstance(v, dict) else v.enabled))


def _script_or_none(value: Any) -> str | None:
    """A corrupt row is reported as invalid here rather than failing the request."""
    try:
        return workflow_script_from_value(value)
    except MalformedWorkflowError:
        return None


async def _describe(content: str, *, expected_name: str) -> tuple[str | None, bool, CapabilityCard | None]:
    try:
        meta = await acompile_check(content)
        card = card_from_data(expected_name, meta.card, description=meta.description)
    except (WorkflowScriptError, ValueError):
        return None, False, None
    return meta.description, meta.name == expected_name, card


@asynccontextmanager
async def _write_lock(store: Any, namespace: tuple[str, ...]) -> AsyncIterator[None]:
    """The lock the mount's saves take too, so the two doors serialize across
    workers; a wait past its limit answers as the store's own timeouts do."""
    try:
        async with namespace_write_lock(store, namespace):
            yield
    except TimeoutError as exc:
        raise HTTPException(
            status_code=504,
            detail="Long-term store timed out. Retry shortly.",
        ) from exc


def _validate_name(name: str) -> None:
    if not WORKFLOW_NAME_RE.fullmatch(name):
        raise HTTPException(
            status_code=400,
            detail=f"name must match {WORKFLOW_NAME_RE.pattern}",
        )


@router.get("/", response_model=list[WorkflowListEntry])
async def list_workflows(user_id: CurrentUserId) -> list[WorkflowListEntry]:
    store = require_store(setup.store)
    rows, _truncated = await paginate_namespace(
        store,
        workflow_namespace(user_id),
        lambda key, value: (key, value),
    )
    prebuilts = get_prebuilt_workflows()
    builtin_names = set(prebuilts.names())
    entries: dict[str, WorkflowListEntry] = {}
    compiles_left = _MAX_LIST_COMPILES
    for key, value in rows:
        # Skips keys this router could never address again — listing one
        # would only offer a name whose every route 400s.
        name = workflow_name_from_key(key)
        if name is None:
            continue
        content = _script_or_none(value)
        description: str | None = None
        valid: bool | None = False
        card: CapabilityCard | None = None
        if content is not None:
            memoized = compile_is_memoized(content)
            if memoized or compiles_left > 0:
                if not memoized:
                    compiles_left -= 1
                description, valid, card = await _describe(content, expected_name=name)
            else:
                valid = None
        entries[name] = WorkflowListEntry(
            name=name,
            description=description,
            valid=valid,
            builtin=False,
            shadows_builtin=name in builtin_names,
            **_card_fields(card),
        )
    for name, script in (await _catalog(user_id).plugin_scripts()).items():
        if name in entries:
            continue
        description, valid, card = await _describe(script, expected_name=name)
        entries[name] = WorkflowListEntry(
            name=name, description=description, valid=valid, builtin=False, source="plugin",
            shadows_builtin=name in builtin_names, **_card_fields(card),
        )
    for name in prebuilts.names():
        if name in entries:
            continue
        meta = prebuilts.meta(name)
        entries[name] = WorkflowListEntry(
            name=name,
            description=meta.description if meta else None,
            valid=meta is not None,
            builtin=True,
            source="builtin",
            **_card_fields(prebuilts.card(name)),
        )
    return [entries[name] for name in sorted(entries)]


@router.get("/{name}", response_model=WorkflowReadResponse)
async def get_workflow(name: str, user_id: CurrentUserId) -> WorkflowReadResponse:
    _validate_name(name)
    store = require_store(setup.store)
    item = await aget(store, workflow_namespace(user_id), workflow_key(name))
    if item is not None:
        content = _script_or_none(item.value)
        if content is None:
            content = ""
        description, _valid, _card = await _describe(content, expected_name=name)
        return WorkflowReadResponse(
            name=name,
            description=description,
            content=content,
            builtin=False,
        )
    script = (await _catalog(user_id).plugin_scripts()).get(name)
    if script is not None:
        description, _valid, _card = await _describe(script, expected_name=name)
        return WorkflowReadResponse(name=name, description=description, content=script, builtin=False, source="plugin")
    prebuilts = get_prebuilt_workflows()
    content = prebuilts.get(name)
    if content is None:
        raise HTTPException(status_code=404, detail="Workflow not found")
    meta = prebuilts.meta(name)
    return WorkflowReadResponse(
        name=name,
        description=meta.description if meta else None,
        content=content,
        builtin=True,
        source="builtin",
    )


@router.put("/{name}", response_model=WorkflowReadResponse)
async def put_workflow(
    name: str,
    body: WorkflowWriteRequest,
    user_id: CurrentUserId,
) -> WorkflowReadResponse:
    _validate_name(name)
    cap = workflow_script_byte_cap()
    size = len(body.content.encode())
    if size > cap:
        raise HTTPException(
            status_code=400,
            detail=f"workflow script is {size} bytes; max is {cap}",
        )
    plan = None
    if body.content.lstrip().startswith("{"):
        try:
            plan = json.loads(body.content)
        except ValueError as error:
            raise HTTPException(status_code=400, detail=f"Invalid workflow plan: {error}") from error
    try:
        content, _report = await check_workflow(
            name, plan=plan, script=None if plan is not None else body.content,
            catalog=_catalog(user_id), roles=await _roles(user_id),
        )
    except SaveRefused as refused:
        raise HTTPException(status_code=400, detail=f"Invalid workflow: {refused}") from refused
    description = (await acompile_check(content)).description

    store = require_store(setup.store)
    namespace = workflow_namespace(user_id)
    key = workflow_key(name)
    async with _write_lock(store, namespace):
        existing_item = await aget(store, namespace, key)
        existing = existing_item.value if existing_item else None
        await aput(store, namespace, key, build_workflow_value(content, existing))
    return WorkflowReadResponse(
        name=name,
        description=description,
        content=content,
        builtin=False,
    )


@router.post("/{name}/rehearse")
async def rehearse_workflow(name: str, body: RehearseRequest, user_id: CurrentUserId) -> dict[str, Any]:
    """What a run would dispatch and what happens when a step fails; no model
    is called and nothing is written."""
    _validate_name(name)
    catalog = _catalog(user_id)
    entry = await catalog.resolve(name)
    if entry is None:
        raise HTTPException(status_code=404, detail="Workflow not found")
    params = body.params if body.params is not None else (sample(entry.card.params) if entry.card.params else None)
    problem = params_problem(entry.card, params)
    if problem:
        raise HTTPException(status_code=400, detail=problem)
    return await rehearse(
        entry.script, params, card=entry.card, source=entry.source, roles=await _roles(user_id), catalog=catalog
    )


@router.delete("/{name}", status_code=204)
async def delete_workflow(name: str, user_id: CurrentUserId) -> Response:
    _validate_name(name)
    store = require_store(setup.store)
    namespace = workflow_namespace(user_id)
    key = workflow_key(name)
    async with _write_lock(store, namespace):
        item = await aget(store, namespace, key)
        if item is None:
            if get_prebuilt_workflows().get(name) is not None:
                raise HTTPException(
                    status_code=404,
                    detail="Pre-built workflows cannot be deleted",
                )
            raise HTTPException(status_code=404, detail="Workflow not found")
        await adelete(store, namespace, key)
    return Response(status_code=204)


def include_workflow_router(app: FastAPI) -> None:
    """Register workflow routes only when orchestration is enabled."""
    if get_workflow_orchestration_config().enabled:
        app.include_router(router)
