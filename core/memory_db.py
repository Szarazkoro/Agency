"""Asynchronous helpers for AgentCrew hierarchical memory storage."""

from __future__ import annotations

import aiosqlite

DB_PATH = "agent_memory.db"


async def _table_has_column(db: aiosqlite.Connection, table_name: str, column_name: str) -> bool:
    """Return True when the given table already contains the requested column."""
    cursor = await db.execute(f"PRAGMA table_info({table_name})")
    rows = await cursor.fetchall()
    await cursor.close()
    return any(row[1] == column_name for row in rows)


async def _ensure_column(db: aiosqlite.Connection, table_name: str, column_definition: str) -> None:
    """Add a missing column to an existing table."""
    column_name = column_definition.split()[0]
    if not await _table_has_column(db, table_name, column_name):
        await db.execute(f"ALTER TABLE {table_name} ADD COLUMN {column_definition}")


async def _fetch_one(
    db: aiosqlite.Connection,
    query: str,
    parameters: tuple[object, ...] = (),
):
    """Fetch a single row using an explicit cursor for compatibility."""
    cursor = await db.execute(query, parameters)
    row = await cursor.fetchone()
    await cursor.close()
    return row


async def init_db() -> None:
    """Create the memory tables and indexes if they do not already exist."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS global_core_memory (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                key TEXT UNIQUE NOT NULL,
                value TEXT NOT NULL
            )
            """
        )

        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS agent_core_memory (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                agent_name TEXT NOT NULL,
                skill_or_rule TEXT NOT NULL
            )
            """
        )

        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS agent_actual_memory (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                agent_name TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                is_active_task BOOLEAN DEFAULT 0,
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
            )
            """
        )

        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS archive_memory (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                agent_name TEXT,
                sender TEXT NOT NULL,
                message TEXT NOT NULL,
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
            )
            """
        )

        await _ensure_column(db, "archive_memory", "agent_name TEXT")

        await db.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_global_core_memory_key
            ON global_core_memory (key)
            """
        )

        await db.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_agent_core_memory_agent_name
            ON agent_core_memory (agent_name)
            """
        )

        await db.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_agent_actual_memory_agent_name_timestamp
            ON agent_actual_memory (agent_name, timestamp DESC, id DESC)
            """
        )

        await db.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_agent_actual_memory_active_task
            ON agent_actual_memory (agent_name, is_active_task, timestamp DESC, id DESC)
            """
        )

        await db.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_archive_memory_agent_name_timestamp
            ON archive_memory (agent_name, timestamp DESC, id DESC)
            """
        )

        await db.commit()


async def save_message_to_memory(
    agent_name: str,
    role: str,
    content: str,
    is_active_task: bool = False,
) -> None:
    """Persist a message in short-term memory and the long-term archive.

    When ``is_active_task`` is enabled, the newest task message is pinned and
    any previous pinned task for the same agent is cleared.
    """
    normalized_agent_name = agent_name.strip()
    normalized_role = role.strip()
    normalized_content = content.strip()

    if not normalized_agent_name:
        raise ValueError("agent_name cannot be empty")
    if not normalized_role:
        raise ValueError("role cannot be empty")
    if not normalized_content:
        raise ValueError("content cannot be empty")

    await init_db()

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("BEGIN")

        if is_active_task:
            await db.execute(
                """
                UPDATE agent_actual_memory
                SET is_active_task = 0
                WHERE agent_name = ? AND is_active_task = 1
                """,
                (normalized_agent_name,),
            )

        await db.execute(
            """
            INSERT INTO agent_actual_memory (
                agent_name,
                role,
                content,
                is_active_task
            ) VALUES (?, ?, ?, ?)
            """,
            (normalized_agent_name, normalized_role, normalized_content, int(is_active_task)),
        )

        await db.execute(
            """
            INSERT INTO archive_memory (
                agent_name,
                sender,
                message
            ) VALUES (?, ?, ?)
            """,
            (normalized_agent_name, normalized_role, normalized_content),
        )

        await db.commit()


async def build_agent_context(agent_name: str, short_term_limit: int = 5) -> str:
    """Build the prompt context for a specific agent.

    The returned string contains global rules, agent-specific rules, the pinned
    active task, and the last ``short_term_limit`` short-term memory entries for
    the agent.
    """
    normalized_agent_name = agent_name.strip()

    if not normalized_agent_name:
        raise ValueError("agent_name cannot be empty")
    if short_term_limit < 1:
        raise ValueError("short_term_limit must be at least 1")

    await init_db()

    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row

        global_rows = await db.execute_fetchall(
            """
            SELECT key, value
            FROM global_core_memory
            ORDER BY key ASC, id ASC
            """
        )

        agent_core_rows = await db.execute_fetchall(
            """
            SELECT skill_or_rule
            FROM agent_core_memory
            WHERE agent_name = ?
            ORDER BY id ASC
            """,
            (normalized_agent_name,),
        )

        active_task_row = await _fetch_one(
            db,
            """
            SELECT role, content, timestamp
            FROM agent_actual_memory
            WHERE agent_name = ? AND is_active_task = 1
            ORDER BY timestamp DESC, id DESC
            LIMIT 1
            """,
            (normalized_agent_name,),
        )

        recent_rows = await db.execute_fetchall(
            """
            SELECT role, content, timestamp
            FROM agent_actual_memory
            WHERE agent_name = ? AND is_active_task = 0
            ORDER BY timestamp DESC, id DESC
            LIMIT ?
            """,
            (normalized_agent_name, short_term_limit),
        )

    sections: list[str] = []

    if global_rows:
        global_lines = [f"- {row['key']}: {row['value']}" for row in global_rows]
    else:
        global_lines = ["- None"]
    sections.append("GLOBAL CORE MEMORY\n" + "\n".join(global_lines))

    if agent_core_rows:
        agent_lines = [f"- {row['skill_or_rule']}" for row in agent_core_rows]
    else:
        agent_lines = ["- None"]
    sections.append(f"AGENT CORE MEMORY ({normalized_agent_name})\n" + "\n".join(agent_lines))

    if active_task_row:
        active_task_lines = [
            f"Role: {active_task_row['role']}",
            f"Content: {active_task_row['content']}",
            f"Timestamp: {active_task_row['timestamp']}",
        ]
    else:
        active_task_lines = ["- None"]
    sections.append("ACTIVE TASK\n" + "\n".join(active_task_lines))

    if recent_rows:
        recent_lines = [
            f"[{row['timestamp']}] {row['role']}: {row['content']}"
            for row in reversed(recent_rows)
        ]
    else:
        recent_lines = ["- None"]
    sections.append("RECENT SHORT-TERM MEMORY\n" + "\n".join(recent_lines))

    return "\n\n".join(sections)


async def fetch_recent_agent_entries(
    agent_name: str,
    limit: int = 5,
    role: str | None = None,
) -> list[tuple[str, str, str]]:
    """Return recent agent memory entries as (timestamp, role, content) tuples."""
    normalized_agent_name = agent_name.strip()
    if not normalized_agent_name:
        raise ValueError("agent_name cannot be empty")
    if limit < 1:
        raise ValueError("limit must be at least 1")

    await init_db()

    async with aiosqlite.connect(DB_PATH) as db:
        if role is None:
            rows = await db.execute_fetchall(
                """
                SELECT timestamp, role, content
                FROM agent_actual_memory
                WHERE agent_name = ?
                ORDER BY timestamp DESC, id DESC
                LIMIT ?
                """,
                (normalized_agent_name, limit),
            )
        else:
            normalized_role = role.strip()
            if not normalized_role:
                raise ValueError("role cannot be empty when provided")
            rows = await db.execute_fetchall(
                """
                SELECT timestamp, role, content
                FROM agent_actual_memory
                WHERE agent_name = ? AND role = ?
                ORDER BY timestamp DESC, id DESC
                LIMIT ?
                """,
                (normalized_agent_name, normalized_role, limit),
            )

    return [(str(row[0]), str(row[1]), str(row[2])) for row in rows]