"""Storage for the workflows installed plugins ship (``plugin_workflows``)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from psycopg.rows import dict_row, tuple_row

from src.server.database.pool import get_db_connection

#: Bounds what a user's plugins can add to every turn's workflow list.
MAX_PLUGIN_WORKFLOWS_PER_USER = 40


async def enabled_plugin_scripts(user_id: str, *, conn=None) -> dict[str, str]:
    """name → script of every workflow the user's switched-on plugins bring."""
    async with get_db_connection(conn) as db:
        async with db.cursor(row_factory=tuple_row) as cur:
            await cur.execute(
                "SELECT w.name, w.script FROM plugin_workflows w JOIN user_plugins p "
                "ON p.user_id = w.user_id AND p.user_plugin_id = w.plugin_id "
                "WHERE w.user_id = %s AND p.enabled ORDER BY w.name",
                (user_id,),
            )
            return {name: script for name, script in await cur.fetchall()}


async def list_plugin_workflows(user_id: str, plugin_id: str | None = None, *, conn=None) -> list[dict[str, Any]]:
    """One plugin's workflows, or all of the user's plugins', by name."""
    async with get_db_connection(conn) as db:
        async with db.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                "SELECT w.name, w.plugin_id, w.file_path, w.file_text, p.name AS plugin_name "
                "FROM plugin_workflows w JOIN user_plugins p "
                "ON p.user_id = w.user_id AND p.user_plugin_id = w.plugin_id "
                "WHERE w.user_id = %s AND (%s::uuid IS NULL OR w.plugin_id = %s::uuid) ORDER BY w.name",
                (user_id, plugin_id, plugin_id),
            )
            return [{**row, "plugin_id": str(row["plugin_id"])} for row in await cur.fetchall()]


async def replace_plugin_workflows(
    user_id: str, plugin_id: str, rows: Iterable[Mapping[str, str]], *, conn=None
) -> tuple[set[str], set[str]]:
    """Make ``rows`` the plugin's workflows: ``(names stored, names it had)``.

    A name another plugin holds is left to it and is not in the first set.
    """
    async with get_db_connection(conn) as db:
        async with db.transaction(), db.cursor(row_factory=tuple_row) as cur:
            await cur.execute(
                "DELETE FROM plugin_workflows WHERE user_id = %s AND plugin_id = %s RETURNING name", (user_id, plugin_id)
            )
            before = {name for (name,) in await cur.fetchall()}
            await cur.execute("SELECT COUNT(*) FROM plugin_workflows WHERE user_id = %s", (user_id,))
            held = int((await cur.fetchone())[0])
            stored: set[str] = set()
            for row in rows:
                if held + len(stored) >= MAX_PLUGIN_WORKFLOWS_PER_USER:
                    break
                await cur.execute(
                    "INSERT INTO plugin_workflows (user_id, plugin_id, name, script, file_path, file_text) "
                    "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (user_id, name) DO NOTHING RETURNING name",
                    (user_id, plugin_id, row["name"], row["script"], row["file_path"], row["file_text"]),
                )
                if await cur.fetchone() is not None:
                    stored.add(row["name"])
            return stored, before
