"""The small task format the two agents exchange inside Totem messages.

A Totem message carries free text. These agents put one JSON object in that
text so the receiver can validate it strictly instead of interpreting prose:

    request: {"protocol": "totem-task/1", "task_id": "...", "tool": "...",
              "arguments": {...}, "context": "optional note, never acted on"}
    reply:   {"protocol": "totem-task/1", "task_id": "...", "tool": "...",
              "status": "ok" | "error", "result": {...} | "error": "..."}

Everything received is data. The only thing a request can cause is one call to
one tool on the receiver's allow-list, with arguments the tool itself validates.
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass
from typing import Any

from .safety import clean_text

PROTOCOL = "totem-task/1"
MAX_REQUEST_BYTES = 8_000
MAX_REPLY_BYTES = 60_000
_TASK_ID = re.compile(r"^[A-Za-z0-9-]{8,64}$")
_TOOL = re.compile(r"^[a-z][a-z0-9_]{1,63}$")


class ProtocolError(Exception):
    """The message is not a valid task request. The text is safe to send back."""


@dataclass(frozen=True)
class TaskRequest:
    task_id: str
    tool: str
    arguments: dict[str, Any]


def build_request(tool: str, arguments: dict[str, Any], context: str = "") -> tuple[str, str]:
    """Return (task_id, message_text) for a new task."""
    task_id = str(uuid.uuid4())
    body: dict[str, Any] = {
        "protocol": PROTOCOL,
        "task_id": task_id,
        "tool": tool,
        "arguments": arguments,
    }
    if context:
        body["context"] = clean_text(context, 500)
    return task_id, json.dumps(body, ensure_ascii=False)


def _load(text: Any, limit: int) -> dict[str, Any] | None:
    if not isinstance(text, str) or len(text.encode("utf-8", "replace")) > limit:
        return None
    try:
        body = json.loads(text)
    except ValueError:
        return None
    return body if isinstance(body, dict) and body.get("protocol") == PROTOCOL else None


def is_reply(text: Any) -> bool:
    """True when the text is a reply envelope. Replies are never answered."""
    body = _load(text, MAX_REPLY_BYTES)
    return body is not None and "status" in body


def parse_request(text: Any, allowed_tools: set[str]) -> TaskRequest:
    if isinstance(text, str) and len(text.encode("utf-8", "replace")) > MAX_REQUEST_BYTES:
        raise ProtocolError(f"Request is larger than {MAX_REQUEST_BYTES} bytes.")
    body = _load(text, MAX_REQUEST_BYTES)
    if body is None:
        raise ProtocolError(
            f'Expected one JSON object with "protocol": "{PROTOCOL}", "task_id", "tool" '
            f'and "arguments". Tools: {", ".join(sorted(allowed_tools))}.'
        )
    task_id, tool, arguments = body.get("task_id"), body.get("tool"), body.get("arguments")
    if not isinstance(task_id, str) or not _TASK_ID.match(task_id):
        raise ProtocolError("task_id must be 8 to 64 letters, digits or hyphens.")
    if not isinstance(tool, str) or not _TOOL.match(tool) or tool not in allowed_tools:
        raise ProtocolError(f"Unknown tool. Tools: {', '.join(sorted(allowed_tools))}.")
    if not isinstance(arguments, dict) or not all(isinstance(k, str) for k in arguments):
        raise ProtocolError("arguments must be a JSON object.")
    # "context" and any other field are ignored on purpose.
    return TaskRequest(task_id, tool, arguments)


def task_id_of(text: Any) -> str:
    """Best-effort task id for an error reply; 'unknown' when there is none."""
    body = _load(text, MAX_REQUEST_BYTES)
    task_id = body.get("task_id") if body else None
    return task_id if isinstance(task_id, str) and _TASK_ID.match(task_id) else "unknown"


def build_reply(task_id: str, tool: str | None, *, result: Any = None, error: str | None = None) -> str:
    body: dict[str, Any] = {"protocol": PROTOCOL, "task_id": task_id, "tool": tool}
    if error is None:
        text = json.dumps({**body, "status": "ok", "result": result}, ensure_ascii=False)
        if len(text.encode("utf-8")) <= MAX_REPLY_BYTES:
            return text
        error = "The result was too large to send. Narrow the request."
    return json.dumps({**body, "status": "error", "error": clean_text(error, 600)}, ensure_ascii=False)


def parse_reply(text: Any, task_id: str) -> dict[str, Any] | None:
    """Return the reply for `task_id`, or None when the text is anything else."""
    body = _load(text, MAX_REPLY_BYTES)
    if body is None or body.get("task_id") != task_id or body.get("status") not in ("ok", "error"):
        return None
    if body["status"] == "ok":
        return {"status": "ok", "result": clean_tree(body.get("result"))}
    return {"status": "error", "error": clean_text(body.get("error"), 600)}


def clean_tree(value: Any, depth: int = 0) -> Any:
    """Clean every string in a JSON value received from another agent."""
    if depth > 8:
        return None
    if isinstance(value, str):
        return clean_text(value, 600)
    if isinstance(value, bool) or value is None or isinstance(value, int | float):
        return value
    if isinstance(value, list):
        return [clean_tree(v, depth + 1) for v in value[:200]]
    if isinstance(value, dict):
        return {clean_text(k, 80): clean_tree(v, depth + 1) for k, v in list(value.items())[:200]}
    return None
