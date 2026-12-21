import json
import sys
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path

import jsonschema
from mcp import ClientSession, MCPError, StdioServerParameters, stdio_client

from .domain import DATA, ROLES, SCENARIOS, normalize, spec

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent.parent


class Replay:
    def __init__(self):
        self.sessions = {}
        self.catalog = {}

    @asynccontextmanager
    async def open(self, scenario="normal", discover=False):
        if scenario not in SCENARIOS:
            raise ValueError(scenario)
        async with AsyncExitStack() as stack:
            for name in ["espn", "reddit", "nba_stats"] if discover else ["espn", "reddit"]:
                params = StdioServerParameters(
                    command=str(ROOT / ".venv/bin/python")
                    if (ROOT / ".venv/bin/python").exists()
                    else sys.executable,
                    args=["-I", str(HERE / "replay_server.py"), name, scenario],
                    env={},
                )
                streams = await stack.enter_async_context(stdio_client(params))
                session = await stack.enter_async_context(ClientSession(*streams))
                init = await session.initialize()
                self.sessions[name] = session
                tools = (await session.list_tools()).tools
                self.catalog[name] = {t.name: t.input_schema for t in tools}
                if discover:
                    print(name, init.protocol_version, list(self.catalog[name]))
            yield self

    async def fetch(self, role, day, turn=0):
        if role not in ROLES or day != DATA["day"]:
            raise PermissionError
        server, name, args = spec(role, day)
        jsonschema.validate(args, self.catalog[server][name])
        try:
            result = await self.sessions[server].call_tool(name, args, read_timeout_seconds=8)
        except (MCPError, OSError) as exc:
            raise ConnectionError from exc
        if result.is_error:
            raise ConnectionError
        raw = result.structured_content
        if raw is None:
            raw = json.loads(result.content[0].text)
        return normalize(role, day, raw, turn)
