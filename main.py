# main.py
import discord
from discord.ext import commands
import asyncio
import re
from pathlib import Path

from core.config import DISCORD_TOKEN
from core.memory_db import init_db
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


async def run_backend_with_self_healing(
    task_prompt: str,
    status_line: str,
) -> tuple[str, list[str], bool, str]:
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
            return response.raw_text, response.saved_files, True, ""

        validation_failed = False
        failure_traceback = ""

        for python_file in python_files:
            success, output = await run_python_file(python_file)
            if success and output.startswith("SKIPPED:"):
                return response.raw_text, response.saved_files, True, output
            if not success:
                validation_failed = True
                failure_traceback = f"File: {Path(python_file).name}\n{output}".strip()
                break

        if not validation_failed:
            return response.raw_text, response.saved_files, True, ""

        if attempt >= MAX_SELF_HEAL_RETRIES:
            return last_response_text, last_saved_files, False, failure_traceback

        current_prompt = (
            "Execution failed with the following traceback:\n"
            f"{failure_traceback}\n\n"
            "Please fix the code and rewrite the file."
        )

    return last_response_text, last_saved_files, False, ""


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

            if clean_response:
                await send_long_message(message.channel, clean_response)
            else:
                await message.channel.send("*(A Főnök kiosztotta a feladatokat a csapatnak.)*")

            for target, task_msg in dispatches:
                if target == "backend" and backend_channel is not None:
                    async with backend_channel.typing():
                        backend_raw_text, backend_files, execution_ok, failure_traceback = await run_backend_with_self_healing(
                            task_prompt=task_msg,
                            status_line=backend_status,
                        )

                    backend_public_text, backend_dispatches = extract_transfer_messages(backend_raw_text)
                    if backend_public_text:
                        await send_long_message(backend_channel, backend_public_text)
                    elif execution_ok and failure_traceback.startswith("SKIPPED:"):
                        await backend_channel.send(failure_traceback)

                    if not execution_ok:
                        if management_channel is not None:
                            boss_failure = await boss.generate_response(
                                task_prompt=(
                                    "The backend task could not be completed after automated retries. "
                                    f"Traceback:\n{failure_traceback}\n\n"
                                    "Inform Dani briefly in Hungarian and do not delegate further work."
                                ),
                                extra_context=management_status,
                                record_memory=True,
                            )
                            await send_long_message(management_channel, boss_failure.clean_text)
                        else:
                            await message.channel.send("A backend feladat automatikus javítása nem sikerült.")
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
                                routed_raw_text, routed_files, routed_ok, routed_traceback = await run_backend_with_self_healing(
                                    task_prompt=backend_task,
                                    status_line=backend_status,
                                )
                            routed_public_text, routed_dispatches = extract_transfer_messages(routed_raw_text)
                            if routed_public_text:
                                await send_long_message(backend_channel, routed_public_text)
                            if not routed_ok and management_channel is not None:
                                boss_failure = await boss.generate_response(
                                    task_prompt=(
                                        "A backend által delegált belső feladat automatikus javítása nem sikerült. "
                                        f"Traceback:\n{routed_traceback}\n\n"
                                        "Inform Dani briefly in Hungarian and do not delegate further work."
                                    ),
                                    extra_context=management_status,
                                    record_memory=True,
                                )
                                await send_long_message(management_channel, boss_failure.clean_text)

                else:
                    await message.channel.send(f"⚠️ Hiba: A Főnök a #{target} csatornának üzent, de az nem létezik!")

    # A BACKEND CSATORNÁJA (#backend) - Ez megmarad, ha közvetlenül akarsz írni neki
    elif message.channel.name == "backend":
        print(f"[BACKEND] Task received from {message.author}")
        async with message.channel.typing():
            backend_raw_text, backend_files, execution_ok, failure_traceback = await run_backend_with_self_healing(
                task_prompt=message.content,
                status_line=backend_status,
            )

            public_text, dispatches = extract_transfer_messages(backend_raw_text)

            if public_text:
                await send_long_message(message.channel, public_text)
            elif execution_ok and failure_traceback.startswith("SKIPPED:"):
                await message.channel.send(failure_traceback)

            if not execution_ok:
                failure_notice = (
                    "A backend kód futtatása az automatikus javítás után is hibás maradt.\n\n"
                    f"Traceback:\n{failure_traceback}"
                )
                if management_channel is not None:
                    boss_failure = await boss.generate_response(
                        task_prompt=(
                            "The backend could not be self-healed after the retry limit. "
                            f"Traceback:\n{failure_traceback}\n\n"
                            "Summarize the failure for Dani in Hungarian and do not delegate further work."
                        ),
                        extra_context=management_status,
                        record_memory=True,
                    )
                    await send_long_message(management_channel, boss_failure.clean_text)
                else:
                    await message.channel.send(failure_notice)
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