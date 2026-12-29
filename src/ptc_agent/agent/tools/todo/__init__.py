"""Todo tracking system for multi-agent workflows.

This package provides a comprehensive todo management system for tracking
agent task progress throughout workflow execution.

Main Components:
- TodoWrite: LangChain tool for agents to manage their todo lists
- TodoItem, TodoStatus: Data models for todo items
- Manager functions: checkin_todos, extract_todos_from_messages
- Helper functions: mark_completed, etc.

Usage:
    from ptc_agent.agent.tools.todo import TodoWrite, checkin_todos
"""

# Tool
from .tool import TodoWrite

# Data models and validation
from .types import (
    TodoItem,
    TodoStatus,
    validate_todo_list_dict,
)

# Manager functions
from .manager import (
    checkin_todos,
    extract_todos_from_messages,
    mark_completed,
)

__all__ = [
    # Tool
    "TodoWrite",
    # Data models
    "TodoItem",
    "TodoStatus",
    "validate_todo_list_dict",
    # Manager functions
    "checkin_todos",
    "extract_todos_from_messages",
    "mark_completed",
]
