"""Old names of renamed builtin workflows resolve to shipped scripts."""

from pathlib import Path

from ptc_agent.agent.middleware.background_subagent.workflow.prebuilt import (
    PrebuiltWorkflowRegistry,
)
from ptc_agent.agent.middleware.background_subagent.workflow.tool import (
    WORKFLOW_ALIASES,
)

ROOT = Path(__file__).resolve().parents[4]


def test_every_alias_targets_a_shipped_workflow() -> None:
    registry = PrebuiltWorkflowRegistry(ROOT)
    for alias, target in WORKFLOW_ALIASES.items():
        assert registry.get(alias) is None, alias
        assert registry.get(target) is not None, target


def test_company_research_v2_is_now_company_research() -> None:
    assert WORKFLOW_ALIASES["company-research-v2"] == "company-research"
