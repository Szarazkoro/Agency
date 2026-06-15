# Agency

Agency is an asynchronous Discord-based multi-agent AI system built with Python 3.12+, `discord.py`, `aiosqlite`, and a custom LLM router.

## Features

- Discord bot entry point with manager/backend agent routing
- Hierarchical async memory stored in SQLite
- File-based agent output handling with `[FILE: ...][/FILE]` tags
- Automatic Python file execution checks for generated code
- Retry-based self-healing loop for backend outputs

## Requirements

- Python 3.12+
- Poetry
- A Discord bot token
- At least one LLM API key configured in `.env`

## Setup

1. Copy `env_sample` to `.env`.
2. Fill in the required API keys and Discord token.
3. Install dependencies with `poetry install`.
4. Start the bot with `poetry run python main.py`.

## Project Layout

- `main.py` - Discord bot orchestration and routing
- `agents/` - Boss and backend agent definitions
- `core/` - LLM, memory, workspace, and execution helpers
- `workspace/` - Generated files saved by the agents

## Notes

- The repository ignores the SQLite memory database and generated workspace outputs.
- Backend-generated Python files are only auto-executed when they appear non-interactive.
