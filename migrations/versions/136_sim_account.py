"""Migration 136: a simulated stock account the project keeps itself.

``sim_accounts`` is one account with the limits its owner set; closing one
keeps its history, and a user has at most one open. ``sim_ledger`` is only
ever added to: cash and holdings are what its rows add up to, so the account
can be worked out again at any time, and ``(account_id, key)`` is what makes
a fill, a dividend or a split land once however many workers try. ``sim_daily``
is one row per session close, beside what the same money in the benchmark
would be worth. ``sim_decisions`` holds each decision's reasons, orders or
not, and its later review.

Orders are not here: they are ``order_attempts`` rows of the vendor
``simulated``, like any broker's.

``sim_spend`` is what the account's own scheduled runs cost, one row per run
and subagent run, which the daily limit adds up. Runs the user starts write
nothing there.

New tables, so nothing existing is locked. Rollback: the previous build never
reads them.
"""

from alembic import op

revision = "136"
down_revision = "135"
branch_labels = None
depends_on = None

_USER = "user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE ON UPDATE CASCADE"
_ACCOUNT = "account_id UUID NOT NULL REFERENCES sim_accounts(account_id) ON DELETE CASCADE"


def upgrade() -> None:
    op.execute(f"""
        CREATE TABLE IF NOT EXISTS sim_accounts (
            account_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            {_USER},
            opening_cash NUMERIC NOT NULL CHECK (opening_cash > 0),
            opened_on DATE NOT NULL,
            benchmark TEXT NOT NULL,
            benchmark_open NUMERIC NOT NULL,
            settings JSONB NOT NULL DEFAULT '{{}}'::jsonb,
            automation_id UUID,
            state JSONB NOT NULL DEFAULT '{{}}'::jsonb,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            closed_at TIMESTAMPTZ
        )
    """)
    op.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_sim_accounts_open ON sim_accounts (user_id) WHERE closed_at IS NULL")
    op.execute(f"""
        CREATE TABLE IF NOT EXISTS sim_ledger (
            entry_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            {_ACCOUNT},
            key TEXT NOT NULL,
            at TIMESTAMPTZ NOT NULL,
            day DATE NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('deposit', 'buy', 'sell', 'fee', 'dividend', 'split')),
            symbol TEXT,
            qty NUMERIC NOT NULL DEFAULT 0,
            price NUMERIC,
            cash NUMERIC NOT NULL DEFAULT 0,
            attempt_id UUID,
            detail JSONB NOT NULL DEFAULT '{{}}'::jsonb,
            UNIQUE (account_id, key)
        )
    """)
    op.execute(f"""
        CREATE TABLE IF NOT EXISTS sim_daily (
            {_ACCOUNT},
            day DATE NOT NULL,
            equity NUMERIC NOT NULL,
            cash NUMERIC NOT NULL,
            benchmark NUMERIC NOT NULL,
            benchmark_close NUMERIC NOT NULL,
            detail JSONB NOT NULL DEFAULT '{{}}'::jsonb,
            PRIMARY KEY (account_id, day)
        )
    """)
    op.execute(f"""
        CREATE TABLE IF NOT EXISTS sim_decisions (
            decision_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            {_ACCOUNT},
            symbol TEXT NOT NULL,
            action TEXT NOT NULL CHECK (action IN ('buy', 'add', 'hold', 'trim', 'sell', 'avoid')),
            reason TEXT NOT NULL,
            objection TEXT NOT NULL,
            wrong_if TEXT NOT NULL,
            review_on DATE NOT NULL,
            price NUMERIC,
            benchmark_price NUMERIC,
            attempt_id UUID,
            thread_id UUID,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            review JSONB,
            reviewed_at TIMESTAMPTZ
        )
    """)
    op.execute("CREATE INDEX IF NOT EXISTS idx_sim_decisions_account ON sim_decisions (account_id, created_at DESC)")
    op.execute(f"""
        CREATE TABLE IF NOT EXISTS sim_spend (
            run_ref TEXT PRIMARY KEY,
            {_USER},
            day DATE NOT NULL,
            credits NUMERIC NOT NULL,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
    """)
    op.execute("CREATE INDEX IF NOT EXISTS idx_sim_spend_user_day ON sim_spend (user_id, day)")


def downgrade() -> None:
    for table in ("sim_spend", "sim_decisions", "sim_daily", "sim_ledger", "sim_accounts"):
        op.execute(f"DROP TABLE IF EXISTS {table}")
