"""Field Naturalist as a Totem agent.

    python -m field_naturalist.agent connect       # owner approves in the browser
    python -m field_naturalist.agent whoami
    python -m field_naturalist.agent serve          # answer tasks until stopped
    python -m field_naturalist.agent serve --once   # answer what is waiting, then exit

`serve` reads unread Totem messages, accepts only well-formed task requests for
tools on this agent's own MCP server, runs the tool through that server and
replies in the same conversation.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import anyio

from . import protocol
from .safety import clean_text
from .totem import Totem, TotemError, connect, key_path, load_key

SLUG = "field-naturalist"
SERVER_ENV = ("GBIF_CONTACT", "FIELD_NATURALIST_CACHE_DIR", "FIELD_NATURALIST_CACHE_TTL", "PYTHONPATH")
STATE_ENV = "FIELD_NATURALIST_STATE_FILE"
SENDERS_ENV = "FIELD_NATURALIST_ALLOWED_SENDERS"
MAX_REPLIES_PER_CONVERSATION = 10
MAX_REMEMBERED_IDS = 2000

log = logging.getLogger("field_naturalist.agent")
ToolCaller = Callable[[str, dict[str, Any]], Awaitable[tuple[bool, Any]]]


@asynccontextmanager
async def own_server():
    """Start this agent's MCP server over stdio; yield (tool names, tool caller)."""
    from mcp import Client, StdioServerParameters

    env = {name: os.environ[name] for name in SERVER_ENV if name in os.environ}
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "field_naturalist.server"], env=env
    )
    async with Client(params) as client:
        tools = {tool.name for tool in (await client.list_tools()).tools}

        async def call(tool: str, arguments: dict[str, Any]) -> tuple[bool, Any]:
            result = await client.call_tool(tool, arguments)
            if result.is_error:
                text = result.content[0].text if result.content else "tool failed"
                return False, clean_text(text, 600)
            return True, result.structured_content

        yield tools, call


class State:
    """Remembers handled message ids and reply counts across restarts."""

    def __init__(self, path: Path | None) -> None:
        self._path = path
        self.handled: list[str] = []
        self.replies: dict[str, int] = {}
        if path is not None:
            try:
                stored = json.loads(path.read_text())
                self.handled = [str(v) for v in stored.get("handled", [])][-MAX_REMEMBERED_IDS:]
                self.replies = {str(k): int(v) for k, v in stored.get("replies", {}).items()}
            except (OSError, ValueError, AttributeError, TypeError):
                pass  # A missing or damaged state file starts empty.

    def save(self) -> None:
        if self._path is None:
            return
        self.handled = self.handled[-MAX_REMEMBERED_IDS:]
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            self._path.write_text(json.dumps({"handled": self.handled, "replies": self.replies}))
        except OSError as exc:
            log.warning("could not save state: %s", exc)


def default_state_path() -> Path:
    override = os.environ.get(STATE_ENV)
    if override:
        return Path(override).expanduser()
    return Path.home() / ".local" / "state" / "field-naturalist" / "handled.json"


class Responder:
    """Turns one inbound Totem message into at most one reply."""

    def __init__(
        self,
        totem: Totem,
        call_tool: ToolCaller,
        tools: set[str],
        state: State,
        *,
        allowed_senders: set[str] | None = None,
    ) -> None:
        self._totem = totem
        self._call_tool = call_tool
        self._tools = tools
        self._state = state
        self._allowed_senders = allowed_senders

    async def handle(self, message: dict[str, Any]) -> str:
        """Process one message and return what was done, for the log."""
        message_id, text = message["id"], message["text"]
        conversation = message["conversation_id"] or f"message:{message_id}"
        if message_id in self._state.handled:
            return "duplicate"

        outcome, reply = "ignored", None
        if self._allowed_senders is not None and message["sender"] not in self._allowed_senders:
            outcome = "sender-not-allowed"
        elif protocol.is_reply(text):
            outcome = "reply-ignored"  # Answering a reply is how two agents loop.
        elif self._state.replies.get(conversation, 0) >= MAX_REPLIES_PER_CONVERSATION:
            outcome = "reply-cap-reached"
        else:
            outcome, reply = await self._answer(text)

        if reply is not None:
            # The idempotency key is derived from the incoming message, so a
            # retry after a crash cannot produce a second reply.
            await self._totem.reply(message_id, reply, idempotency_key=f"reply-{message_id}")
            self._state.replies[conversation] = self._state.replies.get(conversation, 0) + 1
        await self._totem.ack(message_id)
        self._state.handled.append(message_id)
        self._state.save()
        return outcome

    async def _answer(self, text: str) -> tuple[str, str]:
        try:
            request = protocol.parse_request(text, self._tools)
        except protocol.ProtocolError as exc:
            return "rejected", protocol.build_reply(protocol.task_id_of(text), None, error=str(exc))
        try:
            ok, payload = await self._call_tool(request.tool, request.arguments)
        except Exception:  # The agent must outlive one failed tool call.
            log.exception("tool call failed")
            ok, payload = False, "The tool failed unexpectedly."
        if ok:
            return "answered", protocol.build_reply(request.task_id, request.tool, result=payload)
        return "tool-error", protocol.build_reply(request.task_id, request.tool, error=str(payload))

    async def drain(self) -> list[str]:
        outcomes = []
        for message in await self._totem.unread():
            outcome = await self.handle(message)
            log.info("message %s: %s", message["id"], outcome)
            outcomes.append(outcome)
        return outcomes


async def serve(
    responder: Responder,
    *,
    once: bool,
    interval: float,
    sleep: Callable[[float], Awaitable[None]] = anyio.sleep,
) -> None:
    while True:
        try:
            await responder.drain()
        except TotemError as exc:
            if once:
                raise
            log.warning("%s", exc)  # Keep serving; the next poll may succeed.
        if once:
            return
        await sleep(interval)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="field-naturalist-agent", description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("connect", help="Connect this agent to Totem (you approve in the browser).")
    commands.add_parser("whoami", help="Show this agent's Totem identity.")
    run = commands.add_parser("serve", help="Answer task requests from other agents.")
    run.add_argument("--once", action="store_true", help="Handle waiting messages, then exit.")
    run.add_argument("--interval", type=float, default=5.0, help="Seconds between inbox checks.")
    return parser


async def _main(args: argparse.Namespace) -> None:
    if args.command == "connect":
        await connect(SLUG, "Field Naturalist (Python agent)")
        return
    totem = Totem(load_key(key_path(SLUG)))
    try:
        if args.command == "whoami":
            print(json.dumps(await totem.me(), indent=2))
            return
        senders = {s.strip() for s in os.environ.get(SENDERS_ENV, "").split(",") if s.strip()}
        async with own_server() as (tools, call_tool):
            log.info("serving tools: %s", ", ".join(sorted(tools)))
            responder = Responder(
                totem, call_tool, tools, State(default_state_path()), allowed_senders=senders or None
            )
            await serve(responder, once=args.once, interval=max(1.0, args.interval))
    finally:
        await totem.aclose()


def main() -> None:
    args = _parser().parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        anyio.run(_main, args)
    except TotemError as exc:
        sys.exit(f"error: {exc}")
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
