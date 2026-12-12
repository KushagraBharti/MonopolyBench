"""One offline transport for short, seeded runner scenarios."""

import json

from monopoly_arena import LlmRunner, OpenRouterResult, PlayerConfig
from monopoly_arena.player_config import DEFAULT_SYSTEM_PROMPT
from monopoly_arena.schema_registry import schema_validator
from monopoly_engine import Engine


def roster():
    return [PlayerConfig(f"p{i}", f"P{i}", "test/model", "model", DEFAULT_SYSTEM_PROMPT, None)
            for i in range(1, 5)]


def engine():
    players = [{"player_id": p.player_id, "name": p.name} for p in roster()]
    return Engine(seed=123, run_id="game", players=players, max_turns=1)


def runner(files, router, *, seed=123, max_turns=1, players=None, **settings):
    return LlmRunner(seed=seed, run_id=files.run_id, players=roster() if players is None else players, openrouter=router,
                     run_files=files, max_turns=max_turns, event_delay_s=0, **settings)


def validator(schema):
    return schema_validator(f"{schema}.schema.json")


def tool(name, **args):
    arguments = {"public_message": "", "private_thought": "", **args}
    return {"type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}


class Script:
    """Each entry is a tool name, a tool with arguments or a transport error."""

    def __init__(self, *replies):
        self.replies = replies
        self.calls = []

    async def create_chat_completion(self, **request):
        self.calls.append(request)
        number = len(self.calls)
        assert number <= len(self.replies), f"Unexpected provider call {number}"
        reply = self.replies[number - 1]
        if isinstance(reply, OpenRouterResult):
            return reply
        call = tool(reply) if isinstance(reply, str) else reply
        payload = {"id": f"gen-{number}", "choices": [{"message": {"tool_calls": [call]}}]}
        return OpenRouterResult(True, 200, payload, None, None, f"request-{number}")
