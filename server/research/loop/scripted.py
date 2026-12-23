"""
A ModelLoop that plays a script instead of calling a model: for tests, and for running the
whole feature locally with RESEARCH_LOOP=scripted.

The script is {"plan": [step, ...], "research": [step, ...]}. A step has any of:
"tool" and "input", "text", "sleep" (seconds), "usage" (token counts), "model", and, from
Python only, "call" (an async function). "api_error" ends the run as a refused API call does.
"""

import asyncio
import copy
import json
import uuid
from pathlib import Path

from .base import Limits, LoopResult, OnUsage, ShouldStop, Stopped, Tool, Usage, unless_stopped
from .refusal import ApiResult

DEFAULT_USAGE = {"input_tokens": 100, "output_tokens": 50}


class ScriptedLoop:
    def __init__(self, script: dict, model: str):
        self.script = script
        self.model = model
        self.prompts: list[tuple[str, str]] = []  # (system, prompt) of each run
        self.replies: list = []  # (tool name, ToolReply) of each call

    @classmethod
    def from_file(cls, path: str, model: str) -> "ScriptedLoop":
        return cls(json.loads(Path(path).read_text(encoding="utf-8")), model)

    def with_model(self, model: str) -> "ScriptedLoop":
        """The same script and records under another model's name."""
        other = copy.copy(self)
        other.model = model
        return other

    async def run(
        self,
        system: str,
        prompt: str,
        tools: list[Tool],
        limits: Limits,
        should_stop: ShouldStop,
        on_usage: OnUsage,
    ) -> LoopResult:
        self.prompts.append((system, prompt))
        by_name = {t.name: t for t in tools}
        steps = self.script["plan" if "submit_plan" in by_name else "research"]
        prefix, text = uuid.uuid4().hex, ""
        try:
            for number, step in enumerate(steps):
                if number >= limits.max_turns:
                    return LoopResult(text, "max_turns")
                if should_stop():
                    raise Stopped
                if "api_error" in step:
                    return ApiResult(text, "error", api_status=step["api_error"])
                usage = Usage(**step.get("usage", DEFAULT_USAGE))
                await on_usage(f"{prefix}-{number}", step.get("model", self.model), usage)
                if should_stop():
                    raise Stopped
                if "sleep" in step:
                    await unless_stopped(asyncio.sleep(step["sleep"]), should_stop)
                if "call" in step:
                    await unless_stopped(step["call"](), should_stop)
                if "tool" in step:
                    spec = by_name[step["tool"]]
                    reply = await unless_stopped(spec.run(step.get("input", {})), should_stop)
                    self.replies.append((spec.name, reply))
                text = step.get("text", text)
        except Stopped:
            return LoopResult(text, "stopped")
        return LoopResult(text, "end_turn")
