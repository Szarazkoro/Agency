# agents/base_agent.py
from __future__ import annotations

from dataclasses import dataclass

from core.llm_provider import generate_content
from core.workspace import process_agent_response
from core.memory_db import build_agent_context, save_message_to_memory


@dataclass(slots=True)
class AgentResponse:
    """Structured output returned by an agent after one inference step."""

    raw_text: str
    clean_text: str
    saved_files: list[str]

class BaseAgent:
    """
    Base class for all AI agents.
    Handles automatic context building and short-term memory persistence.
    """
    def __init__(self, name: str, role: str, system_prompt: str, provider: str, model_name: str):
        self.name = name
        self.role = role
        self.system_prompt = system_prompt
        self.provider = provider
        self.model_name = model_name

    async def generate_response(
        self,
        task_prompt: str,
        is_active_task: bool = False,
        extra_context: str = "",
        record_memory: bool = True,
    ) -> AgentResponse:
        """Build context, query the LLM, persist memory, and extract saved files."""
        try:
            if record_memory:
                await save_message_to_memory(
                    agent_name=self.name,
                    role="user",
                    content=task_prompt,
                    is_active_task=is_active_task,
                )

            context = await build_agent_context(agent_name=self.name, short_term_limit=5)

            prompt_parts = []
            if extra_context.strip():
                prompt_parts.append(extra_context.strip())

            prompt_parts.append(f"--- HIERARCHICAL MEMORY AND CONTEXT ---\n{context}")
            prompt_parts.append(
                "--- INSTRUCTION ---\n"
                "Please process the newest message or task based on the context provided above."
            )
            prompt_parts.append(f"--- CURRENT TASK ---\n{task_prompt}")
            full_prompt = "\n\n".join(prompt_parts)

            print(f"[*] {self.name} is thinking using {self.provider.upper()} ({self.model_name})...")

            raw_response = await generate_content(
                provider=self.provider,
                model_name=self.model_name,
                system_prompt=self.system_prompt,
                prompt=full_prompt
            )

            if record_memory:
                await save_message_to_memory(
                    agent_name=self.name,
                    role="assistant",
                    content=raw_response,
                    is_active_task=False,
                )

            clean_text, saved_files = process_agent_response(raw_response)

            return AgentResponse(raw_text=raw_response, clean_text=clean_text, saved_files=saved_files)

        except Exception as e:
            error_msg = f"[ERROR] {self.name} encountered an issue: {e}"
            print(error_msg)
            fallback_text = f"Hiba történt a(z) {self.provider} API hívása közben."
            return AgentResponse(raw_text=fallback_text, clean_text=fallback_text, saved_files=[])