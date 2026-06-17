# main.py
import discord
from discord.ext import commands
import asyncio
import re
from pathlib import Path

from core.config import DISCORD_TOKEN
from core.memory_db import init_db, save_message_to_memory, fetch_recent_agent_entries
from core.code_runner import run_python_file

# Import the agents
from agents.backend_agent import BackendAgent
from agents.boss_agent import BossAgent

intents = discord.Intents.default()
intents.message_content = True
intents.members = True

bot = commands.Bot(command_prefix="!", intents=intents)

# Instantiate the agents
backend_dev = BackendAgent()
boss = BossAgent()
MAX_SELF_HEAL_RETRIES = 3
TRANSFER_PATTERN = re.compile(r"\[TO:\s*([A-Za-z0-9_-]+)\](.*?)\[/TO\]", re.DOTALL)
PLAN_FILENAME = "plan.md"
STATUS_COMMAND = "!status"
STATUS_COMMAND_PATTERN = re.compile(r"^!status(?:\s+(ok|failed|all))?(?:\s+(\d+))?\s*$", re.IGNORECASE)


def build_online_status_line(*available_agents: str) -> str:
    """Build a concise status line for the active prompt."""
    agent_list = ", ".join(agent for agent in available_agents if agent)
    return f"Online Status: Available agents: {agent_list}"


def extract_transfer_messages(response_text: str) -> tuple[str, list[tuple[str, str]]]:
    """Extract [TO: ...] blocks and return the remaining public text."""
    dispatches: list[tuple[str, str]] = []

    def replace_match(match: re.Match[str]) -> str:
        target = match.group(1).strip().lower()
        body = match.group(2).strip()
        dispatches.append((target, body))
        return ""

    clean_text = TRANSFER_PATTERN.sub(replace_match, response_text).strip()
    return clean_text, dispatches


def has_internal_plan(saved_files: list[str]) -> bool:
    """Return True when the agent created an internal plan file."""
    return any(Path(file_path).name.lower() == PLAN_FILENAME for file_path in saved_files)


def split_discord_message(text: str) -> list[str]:
    """Split a long message into Discord-safe chunks."""
    if len(text) <= 2000:
        return [text]

    return [text[i : i + 1990] for i in range(0, len(text), 1990)]

async def send_long_message(channel: discord.abc.Messageable, text: str) -> None:
    """
    Helper to send messages that exceed Discord's 2000 character limit.
    """
    for chunk in split_discord_message(text):
        await channel.send(chunk)


async def summarize_backend_result_for_dani(
    result_text: str,
    saved_files: list[str],
    target_channel: discord.abc.Messageable,
    status_line: str,
) -> None:
    """Ask the boss to turn a backend result into a structured, professional summary."""
    file_names = ", ".join(Path(file_path).name for file_path in saved_files) if saved_files else "nincs mentett fájl"
    boss_prompt = (
        "A backend ügynök befejezte a munkát.\n"
        f"Technikai összegzés:\n{result_text.strip() or 'Nem volt külön publikus technikai összegzés.'}\n\n"
        f"Mentett fájlok: {file_names}\n\n"
        "Adj vissza KIZÁRÓLAG az alábbi 4 soros formátumban, magyarul:\n"
        "Státusz: <rövid státusz>\n"
        "Mit csinált: <1 mondat, technikai fókusz>\n"
        "Érintett fájlok: <fájllista>\n"
        "Következő lépés: <1 rövid javaslat>\n\n"
        "Ne írj kódot, ne idézd vissza a megoldást és ne használj belső reasoning szöveget."
    )
    boss_response = await boss.generate_response(
        task_prompt=boss_prompt,
        extra_context=status_line,
        record_memory=True,
    )
    if boss_response.clean_text:
        await send_long_message(target_channel, boss_response.clean_text)


def classify_backend_task(task_prompt: str) -> str:
    """Return a coarse task category for journaling and quick status reads."""
    text = task_prompt.lower()
    if "hiba" in text or "error" in text or "bug" in text or "fix" in text:
        return "bugfix"
    if "teszt" in text or "test" in text:
        return "test"
    if "refaktor" in text or "refactor" in text:
        return "refactor"
    if "fájl" in text or "file" in text or "írd" in text or "készíts" in text:
        return "implementation"
    return "general"


async def log_backend_run(
    task_prompt: str,
    success: bool,
    attempts_used: int,
    saved_files: list[str],
    note: str = "",
) -> None:
    """Persist compact backend execution telemetry to internal memory."""
    task_kind = classify_backend_task(task_prompt)
    status = "ok" if success else "failed"
    saved_names = [Path(file_path).name for file_path in saved_files]
    journal_line = (
        f"run_status={status}; task_kind={task_kind}; attempts={attempts_used}; "
        f"saved_files={saved_names}; note={note.strip() or '-'}"
    )
    await save_message_to_memory(
        agent_name="backend",
        role="journal",
        content=journal_line,
        is_active_task=False,
    )


def parse_status_command(command_text: str) -> tuple[str, int] | None:
    """Parse !status command into (filter, limit)."""
    match = STATUS_COMMAND_PATTERN.match(command_text.strip())
    if not match:
        return None

    requested_filter = (match.group(1) or "all").lower()
    requested_limit = int(match.group(2)) if match.group(2) else 5
    requested_limit = max(1, min(requested_limit, 20))
    return requested_filter, requested_limit


def extract_run_status(journal_content: str) -> str:
    """Extract run_status value from a journal line."""
    for segment in journal_content.split(";"):
        key_value = segment.strip().split("=", 1)
        if len(key_value) == 2 and key_value[0].strip() == "run_status":
            return key_value[1].strip().lower()
    return "unknown"


async def send_backend_status_snapshot(
    channel: discord.abc.Messageable,
    status_filter: str = "all",
    limit: int = 5,
) -> None:
    """Send a concise, optionally filtered view of recent backend journal entries."""
    entries = await fetch_recent_agent_entries(agent_name="backend", role="journal", limit=20)
    if not entries:
        await channel.send("Nincs még backend futásnapló.")
        return

    filtered_entries: list[tuple[str, str, str]] = []
    for timestamp, role, content in entries:
        run_status = extract_run_status(content)
        if status_filter == "all" or run_status == status_filter:
            filtered_entries.append((timestamp, role, content))
        if len(filtered_entries) >= limit:
            break

    if not filtered_entries:
        await channel.send(f"Nincs ilyen állapotú backend futásnapló: {status_filter}.")
        return

    ok_count = sum(1 for _, _, content in entries if extract_run_status(content) == "ok")
    failed_count = sum(1 for _, _, content in entries if extract_run_status(content) == "failed")

    lines = [
        f"Backend státusz (szűrés: {status_filter}, limit: {limit})",
        f"Összesítés (utolsó {len(entries)} napló): ok={ok_count}, failed={failed_count}",
        "Részletek:",
    ]
    for timestamp, _, content in filtered_entries:
        lines.append(f"- [{timestamp}] {content}")
    await send_long_message(channel, "\n".join(lines))


async def run_backend_with_self_healing(
    task_prompt: str,
    status_line: str,
) -> tuple[str, list[str], bool, str, int]:
    """Run the backend agent and retry internally when generated Python files fail."""
    current_prompt = task_prompt
    last_response_text = ""
    last_saved_files: list[str] = []

    for attempt in range(MAX_SELF_HEAL_RETRIES + 1):
        response = await backend_dev.generate_response(
            task_prompt=current_prompt,
            is_active_task=True,
            extra_context=status_line,
            record_memory=attempt == 0,
        )
        last_response_text = response.raw_text
        last_saved_files = response.saved_files

        python_files = [file_path for file_path in last_saved_files if file_path.lower().endswith(".py")]
        if not python_files:
            return response.raw_text, response.saved_files, True, "", attempt + 1

        validation_failed = False
        failure_traceback = ""

        for python_file in python_files:
            success, output = await run_python_file(python_file)
            if success and output.startswith("SKIPPED:"):
                return response.raw_text, response.saved_files, True, output, attempt + 1
            if not success:
                validation_failed = True
                failure_traceback = f"File: {Path(python_file).name}\n{output}".strip()
                break

        if not validation_failed:
            return response.raw_text, response.saved_files, True, "", attempt + 1

        if attempt >= MAX_SELF_HEAL_RETRIES:
            return last_response_text, last_saved_files, False, failure_traceback, attempt + 1

        current_prompt = (
            "Execution failed with the following traceback:\n"
            f"{failure_traceback}\n\n"
            "Please fix the code and rewrite the file."
        )

    return last_response_text, last_saved_files, False, "", MAX_SELF_HEAL_RETRIES + 1


async def route_backend_completion_to_boss(
    completion_report: str,
    management_channel: discord.abc.Messageable,
    status_line: str,
) -> None:
    """Ask the boss to summarize a backend completion report for the user."""
    boss_prompt = (
        "The backend has completed its work and reported the following result:\n"
        f"{completion_report}\n\n"
        "Summarize this outcome for Dani in Hungarian. Do not delegate further work."
    )
    boss_response = await boss.generate_response(
        task_prompt=boss_prompt,
        extra_context=status_line,
        record_memory=True,
    )
    if boss_response.clean_text:
        await send_long_message(management_channel, boss_response.clean_text)

@bot.event
async def on_ready():
    """
    Triggered when the bot successfully connects to Discord.
    Initializes the database and logs the active status.
    """
    print(f"[*] Initializing database...")
    await init_db()
    print(f"[*] Database initialized successfully.")
    print(f"[*] AgentCrew Bot logged in as {bot.user}")
    print(f"[*] Awaiting tasks in Discord channels...")

@bot.event
async def on_message(message: discord.Message):
    if message.author == bot.user:
        return

    parsed_status_command = parse_status_command(message.content)
    if parsed_status_command is not None:
        requested_filter, requested_limit = parsed_status_command
        await send_backend_status_snapshot(
            message.channel,
            status_filter=requested_filter,
            limit=requested_limit,
        )
        return

    management_channel = discord.utils.get(message.guild.channels, name="management") if message.guild else None
    backend_channel = discord.utils.get(message.guild.channels, name="backend") if message.guild else None
    management_status = build_online_status_line("Backend")
    backend_status = build_online_status_line("Management")

    # A FŐNÖK CSATORNÁJA (#management)
    if message.channel.name == "management":
        print(f"[MANAGEMENT] Task received from {message.author}")
        async with message.channel.typing():
            boss_response = await boss.generate_response(
                task_prompt=message.content,
                is_active_task=True,
                extra_context=management_status,
            )

            clean_response, dispatches = extract_transfer_messages(boss_response.raw_text)
            suppress_public_plan = has_internal_plan(boss_response.saved_files)

            if clean_response and not suppress_public_plan:
                await send_long_message(message.channel, clean_response)
            elif suppress_public_plan:
                await message.channel.send("A terv elkészült belső használatra. Elindítom a backend végrehajtást, hamarosan hozom az összefoglalót.")
            elif not suppress_public_plan:
                await message.channel.send("*(A Főnök kiosztotta a feladatokat a csapatnak.)*")

            for target, task_msg in dispatches:
                if target == "backend" and backend_channel is not None:
                    async with backend_channel.typing():
                        backend_raw_text, backend_files, execution_ok, failure_traceback, attempts_used = await run_backend_with_self_healing(
                            task_prompt=task_msg,
                            status_line=backend_status,
                        )
                    await log_backend_run(
                        task_prompt=task_msg,
                        success=execution_ok,
                        attempts_used=attempts_used,
                        saved_files=backend_files,
                        note=failure_traceback,
                    )

                    backend_public_text, backend_dispatches = extract_transfer_messages(backend_raw_text)
                    if execution_ok:
                        await summarize_backend_result_for_dani(
                            result_text=backend_public_text,
                            saved_files=backend_files,
                            target_channel=message.channel,
                            status_line=backend_status,
                        )
                    elif failure_traceback.startswith("SKIPPED:"):
                        await summarize_backend_result_for_dani(
                            result_text=failure_traceback,
                            saved_files=backend_files,
                            target_channel=message.channel,
                            status_line=backend_status,
                        )

                    if not execution_ok:
                        # Do not surface detailed tracebacks to the user; persist internally instead.
                        await save_message_to_memory(
                            agent_name="backend",
                            role="system",
                            content=("Backend self-heal failed. Traceback:\n" + failure_traceback),
                            is_active_task=False,
                        )
                        continue

                    for backend_target, backend_task in backend_dispatches:
                        if backend_target == "management" and management_channel is not None:
                            await route_backend_completion_to_boss(
                                completion_report=backend_task,
                                management_channel=management_channel,
                                status_line=management_status,
                            )
                        elif backend_target == "backend":
                            async with backend_channel.typing():
                                routed_raw_text, routed_files, routed_ok, routed_traceback, routed_attempts = await run_backend_with_self_healing(
                                    task_prompt=backend_task,
                                    status_line=backend_status,
                                )
                            await log_backend_run(
                                task_prompt=backend_task,
                                success=routed_ok,
                                attempts_used=routed_attempts,
                                saved_files=routed_files,
                                note=routed_traceback,
                            )
                            routed_public_text, routed_dispatches = extract_transfer_messages(routed_raw_text)
                            if routed_ok:
                                await summarize_backend_result_for_dani(
                                    result_text=routed_public_text,
                                    saved_files=routed_files,
                                    target_channel=message.channel,
                                    status_line=backend_status,
                                )
                            elif routed_traceback.startswith("SKIPPED:"):
                                await summarize_backend_result_for_dani(
                                    result_text=routed_traceback,
                                    saved_files=routed_files,
                                    target_channel=message.channel,
                                    status_line=backend_status,
                                )
                            if not routed_ok and management_channel is not None:
                                # Log routed failure internally; do not notify users with traceback.
                                await save_message_to_memory(
                                    agent_name="backend",
                                    role="system",
                                    content=("Routed backend self-heal failed. Traceback:\n" + routed_traceback),
                                    is_active_task=False,
                                )

                else:
                    await message.channel.send(f"⚠️ Hiba: A Főnök a #{target} csatornának üzent, de az nem létezik!")

    # A BACKEND CSATORNÁJA (#backend) - Ez megmarad, ha közvetlenül akarsz írni neki
    elif message.channel.name == "backend":
        print(f"[BACKEND] Task received from {message.author}")
        async with message.channel.typing():
            backend_raw_text, backend_files, execution_ok, failure_traceback, attempts_used = await run_backend_with_self_healing(
                task_prompt=message.content,
                status_line=backend_status,
            )
            await log_backend_run(
                task_prompt=message.content,
                success=execution_ok,
                attempts_used=attempts_used,
                saved_files=backend_files,
                note=failure_traceback,
            )

            public_text, dispatches = extract_transfer_messages(backend_raw_text)

            if execution_ok:
                await summarize_backend_result_for_dani(
                    result_text=public_text,
                    saved_files=backend_files,
                    target_channel=message.channel,
                    status_line=backend_status,
                )
            elif failure_traceback.startswith("SKIPPED:"):
                await summarize_backend_result_for_dani(
                    result_text=failure_traceback,
                    saved_files=backend_files,
                    target_channel=message.channel,
                    status_line=backend_status,
                )

            if not execution_ok:
                # Persist failure internally; do not inform users with traceback details.
                await save_message_to_memory(
                    agent_name="backend",
                    role="system",
                    content=("Backend run failed after retries. Traceback:\n" + failure_traceback),
                    is_active_task=False,
                )
                return

            for target, report in dispatches:
                if target == "management" and management_channel is not None:
                    await route_backend_completion_to_boss(
                        completion_report=report,
                        management_channel=management_channel,
                        status_line=management_status,
                    )

    await bot.process_commands(message)

async def main():
    """
    Main asynchronous entry point to start the bot.
    """
    async with bot:
        await bot.start(DISCORD_TOKEN)

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("[*] AgentCrew Bot shutting down manually.")