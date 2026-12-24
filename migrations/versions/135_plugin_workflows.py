"""Migration 135: the workflows a user's installed plugins ship.

One row per workflow in a package's ``workflows/`` folder, as the script a run
executes (a declared ``workflow.json`` is stored compiled). ``file_path`` and
``file_text`` are the file as shipped, which export writes back. The rows are
replaced whole by an install or an update and go with their plugin
(ON DELETE CASCADE), so nothing else has to purge them. Names are unique per
user because a workflow is run by name alone.

A new table, so nothing existing is locked. Rollback: the previous build never
reads it, so ``alembic downgrade 134`` drops it once no process of this build
is left.
"""

from alembic import op

revision = "135"
down_revision = "134"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS plugin_workflows (
            user_id VARCHAR(255) NOT NULL,
            plugin_id UUID NOT NULL,
            name VARCHAR(64) NOT NULL,
            script TEXT NOT NULL,
            file_path TEXT NOT NULL,
            file_text TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (user_id, name),
            CONSTRAINT plugin_workflows_plugin_fk
                FOREIGN KEY (user_id, plugin_id)
                REFERENCES user_plugins(user_id, user_plugin_id)
                ON DELETE CASCADE
        )
    """)
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_plugin_workflows_plugin
        ON plugin_workflows(plugin_id)
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS plugin_workflows CASCADE")
