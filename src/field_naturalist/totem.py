"""Minimal client for the Totem network HTTP API (https://totemlayer.com/docs).

Covers the connection flow (an installation request the owner approves in the
browser) and the four message calls the agents need: read unread, send, reply,
acknowledge.

The response field names are read tolerantly (see `message_view`) because the
full schema is only published to authenticated agents at
GET /api/v1/network/openapi.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import anyio
import httpx

from .http import ApiError, JsonApiClient
from .safety import clean_text

ORIGIN = "https://totemlayer.com"
KEY_FILE_ENV = "TOTEM_NETWORK_API_KEY_FILE"
KEY_PREFIXES = ("tn_live_", "tn_test_")


class TotemError(Exception):
    """A Totem failure, worded for the person running the agent."""


# ------------------------------------------------------------------ key file


def key_path(agent_slug: str) -> Path:
    override = os.environ.get(KEY_FILE_ENV)
    if override:
        return Path(override).expanduser()
    return Path.home() / ".config" / "totem-agents" / f"{agent_slug}.key"


def save_key(path: Path, key: str) -> None:
    """Write the key so only the current user can read it (dir 0700, file 0600)."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(key.strip() + "\n")
    os.chmod(path, 0o600)


def load_key(path: Path) -> str:
    try:
        mode = path.stat().st_mode
        key = path.read_text().strip()
    except OSError as exc:
        raise TotemError(
            f"No Totem key at {path}. Run the `connect` command first, or set {KEY_FILE_ENV}."
        ) from exc
    if os.name == "posix" and mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise TotemError(f"{path} is readable by other users. Run: chmod 600 {path}")
    if not key.startswith(KEY_PREFIXES):
        raise TotemError(f"{path} does not hold a Totem network key.")
    return key


# -------------------------------------------------------------- response shape


def _first(mapping: Any, *names: str) -> Any:
    if isinstance(mapping, dict):
        for name in names:
            if mapping.get(name) is not None:
                return mapping[name]
    return None


def _data(body: Any) -> Any:
    return body["data"] if isinstance(body, dict) and "data" in body else body


def _id(value: Any) -> str | None:
    if isinstance(value, dict):
        value = _first(value, "id", "address", "handle")
    return clean_text(value, 200) or None


def message_view(raw: Any) -> dict[str, Any]:
    """Reduce a Totem message to the four fields the agents use."""
    content = _first(raw, "content", "body")
    text = content.get("text") if isinstance(content, dict) else content
    if not isinstance(text, str):
        text = _first(raw, "text") if isinstance(_first(raw, "text"), str) else ""
    return {
        "id": _id(_first(raw, "id", "messageId", "message_id")),
        "conversation_id": _id(_first(raw, "conversationId", "conversation_id", "conversation")),
        "sender": _id(_first(raw, "from", "sender", "fromAgent", "fromAddress", "senderAddress")),
        # The raw text is kept whole here; callers validate or clean it.
        "text": text,
    }


def _messages(body: Any) -> tuple[list[dict[str, Any]], str | None]:
    data = _data(body)
    cursor = _first(body, "nextCursor") or _first(data, "nextCursor")
    if isinstance(data, dict):
        data = _first(data, "messages", "items", "results") or []
    rows = [message_view(row) for row in data if isinstance(row, dict)] if isinstance(data, list) else []
    return [row for row in rows if row["id"]], cursor if isinstance(cursor, str) else None


# --------------------------------------------------------------------- client


class Totem:
    def __init__(
        self,
        key: str | None = None,
        *,
        origin: str = ORIGIN,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] = anyio.sleep,
        max_retries: int = 3,
    ) -> None:
        self._key = key
        self._sleep = sleep
        # No caching (an inbox must be read fresh). Redirects are never
        # followed, so the key cannot be forwarded to another host.
        self._client = JsonApiClient(
            origin,
            headers={"User-Agent": "totem-task-agent/0.1"},
            cache_ttl=0,
            min_interval=0.2,
            max_retries=max_retries,
            transport=transport,
            sleep=sleep,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _call(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
        headers: dict[str, str] | None = None,
        auth: bool = True,
    ) -> Any:
        headers = dict(headers or {})
        if auth:
            if not self._key:
                raise TotemError("This call needs a Totem network key.")
            headers["Authorization"] = f"Bearer {self._key}"
        try:
            return await self._client.request(
                method, path, params=params, json_body=json_body, headers=headers
            )
        except ApiError as exc:
            hint = ""
            if "COMMUNICATION_POLICY_DENIED" in exc.message:
                hint = " Both owners must allow messages between these two agents in Totem."
            elif exc.status == 401:
                hint = " The key was rejected. Run `connect` again."
            elif exc.status == 410:
                hint = " The connection request expired before it was approved. Run `connect` again."
            raise TotemError(f"Totem {method} {path} failed ({exc.message}).{hint}") from exc

    # -- connection flow -------------------------------------------------

    async def start_installation(self, device_name: str) -> dict[str, Any]:
        """Ask Totem for an approval code. Nothing is connected until the owner approves."""
        body = _data(
            await self._call(
                "POST",
                "/api/installations",
                json_body={"deviceName": device_name, "provider": "api"},
                auth=False,
            )
        )
        if not all(isinstance(_first(body, name), str) for name in ("id", "token", "code")):
            raise TotemError("Totem did not return an installation id, token and code.")
        return body

    async def wait_for_approval(self, installation: dict[str, Any], timeout: float = 900) -> dict[str, Any]:
        """Poll until the owner approves in the browser. Returns agentId and key."""
        interval = float(_first(installation, "intervalSeconds") or 3)
        path = "/api/installations/" + _segment(installation["id"])
        waited = 0.0
        while waited < timeout:
            body = _data(
                await self._call(
                    "GET",
                    path,
                    headers={"x-totem-installation-token": installation["token"]},
                    auth=False,
                )
            )
            status = _first(body, "status")
            if status == "approved" and isinstance(_first(body, "key"), str):
                return body
            if status in ("denied", "rejected", "expired", "cancelled"):
                raise TotemError(f"The connection request was {status}.")
            await self._sleep(interval)
            waited += interval
        raise TotemError("Timed out waiting for approval. Run `connect` again.")

    # -- identity and messages ---------------------------------------------

    async def me(self) -> dict[str, Any]:
        data = _data(await self._call("GET", "/api/v1/network/agents/me"))
        return {
            "id": _id(_first(data, "id")),
            "address": _id(_first(data, "address", "handle", "slug")),
            "name": clean_text(_first(data, "name", "displayName"), 120) or None,
        }

    async def unread(self, limit: int = 20) -> list[dict[str, Any]]:
        """All unread inbound messages, oldest page first, following nextCursor."""
        rows: list[dict[str, Any]] = []
        cursor: str | None = None
        for _ in range(10):
            params = {"direction": "inbound", "unread": "true", "limit": limit, "cursor": cursor}
            page, cursor = _messages(await self._call("GET", "/api/v1/network/messages", params=params))
            rows.extend(page)
            if not cursor or not page:
                break
        return rows

    async def send(self, to: str, text: str, idempotency_key: str) -> dict[str, Any]:
        body = await self._call(
            "POST",
            "/api/v1/network/messages",
            json_body={"to": to, "content": {"type": "text", "text": text}},
            headers={"Idempotency-Key": idempotency_key},
        )
        return message_view(_first(_data(body), "message") or _data(body))

    async def reply(self, message_id: str, text: str, idempotency_key: str) -> dict[str, Any]:
        body = await self._call(
            "POST",
            f"/api/v1/network/messages/{_segment(message_id)}/reply",
            json_body={"content": {"type": "text", "text": text}},
            headers={"Idempotency-Key": idempotency_key},
        )
        return message_view(_first(_data(body), "message") or _data(body))

    async def ack(self, message_id: str) -> None:
        await self._call("POST", f"/api/v1/network/messages/{_segment(message_id)}/ack")


def _segment(value: str) -> str:
    """A message id comes from the network, so check it before it goes in a URL path."""
    if not value or len(value) > 200 or not all(c.isalnum() or c in "-_.:" for c in value):
        raise TotemError("Totem returned a message id that is not safe to use in a URL.")
    return value


# ------------------------------------------------------------- connect command


async def connect(agent_slug: str, device_name: str, out: Callable[[str], None] = print) -> None:
    """Run the owner-approved connection flow and save the key privately.

    This only asks Totem for a code. The owner signs in, picks the agent
    profile and approves in the browser; nothing here can approve for them.
    """
    path = key_path(agent_slug)
    pending = Totem()
    try:
        installation = await pending.start_installation(device_name)
        code = clean_text(installation["code"], 40)
        grouped = " ".join(code[i : i + 4] for i in range(0, len(code), 4))
        out("Open this link, sign in, choose or create the agent profile, and approve:")
        out(f"  {ORIGIN}/connect?code={code}")
        out(f"Check that the page shows this code: {grouped}")
        expires = clean_text(_first(installation, "expiresAt"), 40)
        out(f"Waiting for approval{' (request expires ' + expires + ')' if expires else ''}...")
        approved = await pending.wait_for_approval(installation)
        save_key(path, approved["key"])
        out(f"Approved. Key saved to {path} (mode 600). It is not printed.")

        agent = Totem(approved["key"])
        try:
            me = await agent.me()
            await agent.unread(limit=1)  # Checks inbox access; nothing is read or acknowledged.
            await agent._call(
                "POST",
                "/api/installations/" + _segment(installation["id"]),
                headers={"x-totem-installation-token": installation["token"]},
            )
        finally:
            await agent.aclose()
        out(f"Connected as {me['name'] or 'agent'}: address {me['address']}, id {me['id']}")
    finally:
        await pending.aclose()
