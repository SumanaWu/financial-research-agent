"""Capability cards: one description of every subagent and shipped workflow.

The main agent picks who does a piece of work from these cards, so each one
says what the capability is for, when to use it and when not, what it hands
back and what it may touch. Shipped subagents and shipped workflows must have a
card (a unit test holds this); a user-defined subagent gets one derived from
its description.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

CARD_FIELDS = ("purpose", "use_when", "avoid_when", "returns", "side_effects")

#: What a workflow may ask the host to do beyond dispatching subagents. The
#: host enforces it: an action outside the card's list is refused.
EVIDENCE_READ = "evidence.read"  # read and check against a delivered research
DATA_READ = "data.read"  # read public market, company and macro data, and the user's simulated account
OUTPUT_WRITE = "output.write"  # write its own results (answers, memos, rendered files)
RESEARCH_PRODUCE = "research.produce"  # collect, prepare and seal a research: shipped workflows only
PERMISSIONS = (EVIDENCE_READ, DATA_READ, OUTPUT_WRITE, RESEARCH_PRODUCE)

#: Free text a card may carry, and its cap. The whole card is copied into
#: prompts and records, so it answers to a bound of its own.
MAX_CARD_TEXT = 1200
MAX_CARD_PARAMS_BYTES = 8 * 1024


@dataclass(frozen=True)
class CapabilityCard:
    name: str
    kind: str  # "subagent" or "workflow"
    purpose: str
    use_when: str
    avoid_when: str = ""
    returns: str = ""
    side_effects: str = ""
    params: dict[str, Any] = field(default_factory=dict)
    permissions: tuple[str, ...] = ()
    #: Whether a workflow of another origin may take this name over.
    protected: bool = False
    #: Where it can run: "" anywhere, "research" only in a company-research thread.
    where: str = ""
    #: Whether it reads instructions sent while it runs (``inbox()``).
    takes_messages: bool = False

    def allows(self, permission: str) -> bool:
        return permission in self.permissions


SUBAGENT_CARDS: dict[str, CapabilityCard] = {
    card.name: card
    for card in (
        CapabilityCard(
            name="research",
            kind="subagent",
            purpose="Web and news research: finds facts and who said them, without drawing conclusions.",
            use_when="A question needs current public information (news, policy, industry context) with sources.",
            avoid_when="The answer is in structured market or SEC data, or needs calculation.",
            returns="A findings list, each with its source URL and date, saved under the task directory.",
            side_effects="Searches the web; writes only in the task directory.",
        ),
        CapabilityCard(
            name="data-prep",
            kind="subagent",
            purpose="Structured data collection: prices, fundamentals, macro and options pulled into tidy CSV/JSON files.",
            use_when="Analysis needs a dataset first, especially several tickers or series at once (run one per source in parallel).",
            avoid_when="The data already sits in the workspace, or only one quick number is needed.",
            returns="File paths, a data dictionary (columns, units) and the data's as-of time.",
            side_effects="Calls financial data tools and runs code; writes data files.",
        ),
        CapabilityCard(
            name="equity-analyst",
            kind="subagent",
            purpose="Company and sector analysis, valuation and modelling on data that has been prepared.",
            use_when="Turning prepared data and research into conclusions, models or charts.",
            avoid_when="The task is mostly fetching data (use data-prep) or formatting a document (use report-builder).",
            returns="Conclusions with the key numbers behind them and the files used.",
            side_effects="Runs code; may search the web and call financial data tools.",
        ),
        CapabilityCard(
            name="report-builder",
            kind="subagent",
            purpose="Document production: DOCX, XLSX, PPTX and PDF from finished analysis.",
            use_when="The content is settled and needs a polished file.",
            avoid_when="The conclusions are not settled yet; it formats, it does not decide.",
            returns="The output file paths and its own format check.",
            side_effects="Runs code; writes the output files.",
        ),
        CapabilityCard(
            name="verifier",
            kind="subagent",
            purpose="Checks another agent's work: numbers traceable to files, calculations reproducible, citations real, claims within the evidence.",
            use_when="Before presenting numbers or conclusions another subagent produced, above all for documents the user will rely on.",
            avoid_when="There is nothing concrete to check yet.",
            returns='JSON {"pass": bool, "issues": [{"where", "problem", "fix"}]}.',
            side_effects="Reads files and runs read-only code; changes nothing.",
        ),
        CapabilityCard(
            name="valuation-analyst",
            kind="subagent",
            purpose="Historical valuation on a research folder: multiples from prices and filings, and how they moved.",
            use_when="A company-research folder holds prices.json and valuation.json and needs a valuation section.",
            avoid_when="There are no point-in-time prices; it never fetches them itself.",
            returns="Valuation claims citing source IDs from the research folder.",
            side_effects="Reads the research folder only.",
        ),
        CapabilityCard(
            name="sec-analyst",
            kind="subagent",
            purpose="Reads one company-research evidence pack and writes one cited section or one judgment review.",
            use_when="Only inside the company-research workflow.",
            avoid_when="Anything outside a research workflow: it cannot fetch data or run code.",
            returns="JSON claims, judgments or a review, every item citing paragraph or source IDs.",
            side_effects="Reads the research folder only.",
        ),
        CapabilityCard(
            name="research-editor",
            kind="subagent",
            purpose="Reads a checked company research as a whole: drops repeats and contradictions, flags unsupported judgments, writes the cited executive summary.",
            use_when="Only inside the company-research workflow, after the sections are written and verified.",
            avoid_when="Anything outside a research workflow; it writes no analysis of its own.",
            returns="JSON drop list, judgment conflicts and summary sentences citing source IDs.",
            side_effects="Reads the research folder only.",
        ),
        CapabilityCard(
            name="arbiter",
            kind="subagent",
            purpose="Rules, on a stronger model, on what a writer and a checker or two sources could not settle.",
            use_when="Sent by the quality gate and the team workflow after one round has failed to settle a point.",
            avoid_when="Anything else: no agent can send work to it.",
            returns="JSON rulings, one per point.",
            where="workflow",
        ),
        CapabilityCard(
            name="general-purpose",
            kind="subagent",
            purpose="Fallback with every tool.",
            use_when="No other card fits the task.",
            avoid_when="A specialised subagent fits; their boundaries keep results checkable.",
            returns="Whatever the prompt asks for.",
            side_effects="May search, run code, call data tools and write files.",
        ),
    )
}


def card_from_file(name: str, path: Path) -> CapabilityCard:
    """A shipped workflow's ``capability.json``; raises when a field is missing."""
    return card_from_data(name, json.loads(path.read_text(encoding="utf-8")), shipped=True)


def card_from_data(name: str, data: dict[str, Any], *, description: str = "", shipped: bool = False) -> CapabilityCard:
    """A workflow's card from its declared fields.

    A shipped card must say what it is for, when to use it and what it returns.
    One a user or a plugin declares falls back to ``description``, and can
    never carry ``research.produce``, ``protected`` or ``where``: producing a
    sealed research is the shipped pipeline's alone.
    """
    missing = [f for f in ("purpose", "use_when", "returns") if not str(data.get(f) or "").strip()]
    if shipped and missing:
        raise ValueError(f"the card of '{name}' lacks {', '.join(missing)}")
    for key in CARD_FIELDS:
        value = data.get(key)
        if value is not None and (not isinstance(value, str) or len(value) > MAX_CARD_TEXT):
            raise ValueError(f"the card of '{name}': {key} must be text of at most {MAX_CARD_TEXT} characters")
    params = data.get("params") or {}
    if not isinstance(params, dict) or len(json.dumps(params, ensure_ascii=False).encode()) > MAX_CARD_PARAMS_BYTES:
        raise ValueError(f"the card of '{name}': params must be a JSON Schema object under {MAX_CARD_PARAMS_BYTES // 1024} KB")
    if params:
        from jsonschema import Draft202012Validator
        from jsonschema.exceptions import SchemaError

        try:
            Draft202012Validator.check_schema(params)
        except SchemaError as error:
            raise ValueError(f"the card of '{name}': params is not a valid JSON Schema ({error.message})") from error
    permissions = data.get("permissions") or []
    if not isinstance(permissions, list) or any(p not in PERMISSIONS for p in permissions):
        raise ValueError(f"the card of '{name}': permissions must be a list drawn from {', '.join(PERMISSIONS)}")
    if not shipped and RESEARCH_PRODUCE in permissions:
        raise ValueError(f"the card of '{name}': {RESEARCH_PRODUCE} is only for the workflows shipped with the product")
    fallback = description or name
    return CapabilityCard(
        name=name,
        kind="workflow",
        purpose=data.get("purpose") or fallback,
        use_when=data.get("use_when") or data.get("purpose") or fallback,
        avoid_when=data.get("avoid_when") or "",
        returns=data.get("returns") or "",
        side_effects=data.get("side_effects") or "",
        params=params,
        permissions=tuple(dict.fromkeys(permissions)),
        protected=shipped and (bool(data.get("protected")) or RESEARCH_PRODUCE in permissions),
        where=str(data.get("where") or "") if shipped else "",
        takes_messages=bool(data.get("takes_messages")),
    )


def subagent_card(name: str, description: str = "") -> CapabilityCard:
    """The shipped card, or one built from a user-defined subagent's description."""
    card = SUBAGENT_CARDS.get(name)
    if card is not None:
        return card
    return CapabilityCard(name=name, kind="subagent", purpose=description.strip(), use_when=description.strip())


def missing_cards(names: Iterable[str], builtin_names: Iterable[str]) -> list[str]:
    """Shipped subagents among ``names`` without a card."""
    builtins = set(builtin_names)
    return sorted(n for n in names if n in builtins and n not in SUBAGENT_CARDS)


def _tool_names(tools: Iterable[Any]) -> list[str]:
    return [getattr(t, "name", None) or (t if isinstance(t, str) else str(t)) for t in tools]


def format_capability_summary(
    subagents: list[dict], workflows: Iterable[CapabilityCard] = (), *, workflows_enabled: bool = True
) -> str:
    """The capability table the main agent chooses from (stable order)."""
    if not subagents and not workflows:
        return "No sub-agents configured."
    lines = ["### Sub-agents (Task, or agent() inside a workflow)", ""]
    for subagent in subagents:
        name = subagent.get("name", "unknown")
        card = subagent_card(name, subagent.get("description", ""))
        if card.where == "workflow":
            continue  # only the program sends it
        lines.append(f"- **{name}** — {card.purpose}")
        if card.use_when and card.use_when != card.purpose:
            lines.append(f"  Use when: {card.use_when}")
        if card.avoid_when:
            lines.append(f"  Not for: {card.avoid_when}")
        if card.returns:
            lines.append(f"  Returns: {card.returns}")
        tools = _tool_names(subagent.get("tools", []))
        if tools:
            lines.append(f"  Tools: {', '.join(tools)}")
    cards = list(workflows)
    if cards and workflows_enabled:
        lines += ["", "### Shipped workflows (RunWorkflow with `workflow: \"<name>\"`)", ""]
        for card in cards:
            lines.append(f"- **{card.name}** — {card.purpose}")
            lines.append(f"  Use when: {card.use_when}")
            if card.avoid_when:
                lines.append(f"  Not for: {card.avoid_when}")
            lines.append(f"  Returns: {card.returns}")
    return "\n".join(lines)
