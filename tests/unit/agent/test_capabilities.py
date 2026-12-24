"""Capability cards: every shipped subagent and workflow says when to use it."""

from pathlib import Path

from ptc_agent.agent.capabilities import (
    SUBAGENT_CARDS,
    format_capability_summary,
    missing_cards,
    subagent_card,
)
from ptc_agent.agent.middleware.background_subagent.workflow.prebuilt import (
    PrebuiltWorkflowRegistry,
)
from ptc_agent.agent.subagents.builtins import BUILTIN_SUBAGENTS

ROOT = Path(__file__).resolve().parents[3]


def test_every_builtin_subagent_has_a_card() -> None:
    assert missing_cards(BUILTIN_SUBAGENTS, BUILTIN_SUBAGENTS) == []
    for name in BUILTIN_SUBAGENTS:
        card = SUBAGENT_CARDS[name]
        assert card.purpose and card.use_when and card.returns, name


def test_every_shipped_workflow_has_a_capability_file() -> None:
    registry = PrebuiltWorkflowRegistry(ROOT)
    assert registry.names()
    for name in registry.names():
        assert any((ROOT / "workflows" / name / f).is_file() for f in ("capability.json", "workflow.json")), name
        card = registry.card(name)
        assert card is not None and card.kind == "workflow"
        assert card.use_when != registry.meta(name).description, name


def test_user_defined_subagent_card_comes_from_its_description() -> None:
    card = subagent_card("macro-watcher", "Tracks macro releases.")
    assert card.purpose == "Tracks macro releases." and card.kind == "subagent"


def test_summary_lists_subagents_then_workflows_in_stable_order() -> None:
    registry = PrebuiltWorkflowRegistry(ROOT)
    subagents = [{"name": "research", "description": "x", "tools": ["web_search"]}, {"name": "verifier", "tools": []}]
    text = format_capability_summary(subagents, registry.cards())
    assert text.index("**research**") < text.index("**verifier**") < text.index("**company-research**")
    assert "Use when:" in text and "Returns:" in text
    hidden = format_capability_summary(subagents, registry.cards(), workflows_enabled=False)
    assert "company-research" not in hidden
