"""Utilities for running generated Python files asynchronously."""

from __future__ import annotations

import asyncio
import re
import sys
from pathlib import Path


INTERACTIVE_PATTERNS = (
    re.compile(r"\binput\s*\("),
    re.compile(r"\bsys\.stdin\b"),
    re.compile(r"\bgetpass\s*\("),
)


def _looks_interactive_python_source(source_text: str) -> bool:
    """Return True when the file appears to require interactive user input."""
    return any(pattern.search(source_text) for pattern in INTERACTIVE_PATTERNS)


async def run_python_file(filepath: str) -> tuple[bool, str]:
    """Run a Python file and return a success flag plus captured output."""
    resolved_path = Path(filepath)

    if not resolved_path.exists():
        return False, f"File not found: {resolved_path}"

    source_text = resolved_path.read_text(encoding="utf-8", errors="replace")
    if _looks_interactive_python_source(source_text):
        return True, f"SKIPPED: interactive script detected, automatic execution disabled for {resolved_path.name}."

    process = await asyncio.create_subprocess_exec(
        sys.executable,
        str(resolved_path),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )

    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=60)
    except asyncio.TimeoutError:
        process.kill()
        await process.communicate()
        return False, f"Execution timed out after 60 seconds: {resolved_path}"

    stdout_text = stdout.decode("utf-8", errors="replace").strip()
    stderr_text = stderr.decode("utf-8", errors="replace").strip()
    combined_output = "\n".join(part for part in (stdout_text, stderr_text) if part).strip()

    return process.returncode == 0, combined_output