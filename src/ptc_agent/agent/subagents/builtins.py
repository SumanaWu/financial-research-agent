"""Built-in subagent definitions.

These are the default subagents shipped with the agent. A definition in
``agent_config.yaml`` with one's name changes only the fields it sets.
"""

from __future__ import annotations

from ptc_agent.agent.subagents.definition import SubagentDefinition

#: Sent only by the program, from a workflow's own steps: the main agent is
#: not told of them, its Task tool refuses them, and no teammate can ask them.
PROGRAM_ONLY = frozenset({"arbiter"})

BUILTIN_SUBAGENTS: dict[str, SubagentDefinition] = {
    "research": SubagentDefinition(
        name="research",
        description=(
            "Delegate research to the sub-agent researcher. "
            "Give this researcher one specific topic or question at a time. "
            "The researcher will search the web and provide findings with citations."
        ),
        role_prompt_template="roles/researcher.md.j2",
        tools=["web_search", "filesystem"],
        sections={
            "workspace_paths": False,
            "tool_guide": False,
            "data_processing": False,
            "visualizations": False,
        },
    ),
    "general-purpose": SubagentDefinition(
        name="general-purpose",
        description=(
            "Delegate complex tasks to the general-purpose sub-agent. "
            "This agent has access to all filesystem tools "
            "(read, write, edit, glob, grep, bash) and can execute Python "
            "code with MCP tools. Use for multi-step operations, data "
            "processing, file manipulation, or any task requiring full tool access."
        ),
        role_prompt_template="roles/general.md.j2",
        tools=["execute_code", "filesystem", "bash", "finance", "web_search"],
        memory=True,
        sections={
            "workspace_paths": True,
            "tool_guide": True,
            "data_processing": True,
            "visualizations": True,
        },
    ),
    "data-prep": SubagentDefinition(
        name="data-prep",
        description=(
            "Delegate data fetching and preparation to the data prep sub-agent. "
            "This agent pulls data from MCP financial data servers (price, "
            "fundamentals, macro, options), cleans and transforms it, and saves "
            "structured datasets to files. Use for bulk data collection, "
            "multi-ticker data gathering, or preparing datasets for analysis. "
            "Can run multiple instances in parallel for different data needs."
        ),
        role_prompt_template="roles/data_prep.md.j2",
        tools=["execute_code", "filesystem", "bash", "finance"],
        sections={
            "workspace_paths": True,
            "tool_guide": True,
            "data_processing": True,
            "visualizations": False,
        },
    ),
    "equity-analyst": SubagentDefinition(
        name="equity-analyst",
        description=(
            "Delegate financial analysis tasks to the equity analyst sub-agent. "
            "This agent can search the web, execute Python code with MCP financial "
            "data tools, and build models/charts. Use for company analysis, "
            "valuation, earnings analysis, sector research, or any task requiring "
            "both web research and financial data processing."
        ),
        role_prompt_template="roles/equity_analyst.md.j2",
        tools=["execute_code", "filesystem", "bash", "finance", "web_search"],
        # New analysis is the workspace's own: the Chief of Staff hands it to
        # that workspace's analyst, so the workspace keeps the work and its
        # history.
        roles=frozenset({"analyst"}),
        memory=True,
        sections={
            "workspace_paths": True,
            "tool_guide": True,
            "data_processing": True,
            "visualizations": True,
        },
    ),
    "sec-analyst": SubagentDefinition(
        name="sec-analyst",
        description=(
            "Company-research evidence reader. Reads one research folder's "
            "SEC evidence pack, observations and metrics, and returns one "
            "section of analysis (or one judgment review) as JSON whose every "
            "claim cites paragraph or source IDs. Runs inside the "
            "company-research workflow; it never fetches data, runs scripts "
            "or edits deliverables."
        ),
        role_prompt_template="roles/sec_analyst.md.j2",
        tools=["filesystem"],
        connectors=False,
        brokerages="off",
        roles=frozenset({"analyst"}),
        sections={
            "workspace_paths": True,
            "tool_guide": False,
            "data_processing": False,
            "visualizations": False,
        },
    ),
    "verifier": SubagentDefinition(
        name="verifier",
        description=(
            "Independent checker. Give it another agent's output and the files "
            "or sources it rests on; it recomputes key numbers, checks every "
            "citation and flags conclusions the evidence does not support. "
            'Returns JSON {"pass", "checked", "issues"}; it never edits files.'
        ),
        role_prompt_template="roles/verifier.md.j2",
        tools=["execute_code", "filesystem"],
        connectors=False,
        brokerages="off",
        sections={
            "workspace_paths": True,
            "tool_guide": False,
            "data_processing": True,
            "visualizations": False,
        },
    ),
    "valuation-analyst": SubagentDefinition(
        name="valuation-analyst",
        description=(
            "Company-research valuation writer. Reads a research folder's "
            "prices.json, valuation.json and metrics.json and returns the "
            "valuation section as cited JSON claims. Runs inside the "
            "company-research workflow; it never fetches prices or edits files."
        ),
        role_prompt_template="roles/valuation_analyst.md.j2",
        tools=["filesystem"],
        connectors=False,
        brokerages="off",
        roles=frozenset({"analyst"}),
        sections={
            "workspace_paths": True,
            "tool_guide": False,
            "data_processing": False,
            "visualizations": False,
        },
    ),
    "research-editor": SubagentDefinition(
        name="research-editor",
        description=(
            "Company-research editor. Reads a checked research as a whole and "
            "returns the repeated or contradicting sentences to drop, the "
            "judgments the analysis does not support and a cited executive "
            "summary. Runs inside the company-research workflow; it never "
            "fetches data, runs commands or edits files."
        ),
        role_prompt_template="roles/research_editor.md.j2",
        tools=["filesystem"],
        connectors=False,
        brokerages="off",
        roles=frozenset({"analyst"}),
        sections={
            "workspace_paths": True,
            "tool_guide": False,
            "data_processing": False,
            "visualizations": False,
        },
    ),
    "arbiter": SubagentDefinition(
        name="arbiter",
        description=(
            "Rules on what a writer and a checker, or two sources, could not "
            "settle between them. Sent by workflows only, on a stronger model."
        ),
        role_prompt_template="roles/arbiter.md.j2",
        # Closed book: what it rules on is in the task.
        tools=[],
        connectors=False,
        brokerages="off",
        sections={
            "workspace_paths": False,
            "tool_guide": False,
            "data_processing": False,
            "visualizations": False,
        },
    ),
    "report-builder": SubagentDefinition(
        name="report-builder",
        description=(
            "Delegate document creation to the report builder sub-agent. "
            "This agent specializes in producing polished DOCX reports, XLSX "
            "models, PPTX presentations, and PDF files. Give it the analysis "
            "results and desired output format. Loads the relevant format "
            "skill (xlsx/docx/pptx/pdf) as its first action."
        ),
        role_prompt_template="roles/report_builder.md.j2",
        tools=["execute_code", "filesystem", "bash"],
        sections={
            "workspace_paths": True,
            "tool_guide": True,
            "data_processing": False,
            "visualizations": True,
        },
    ),
}
