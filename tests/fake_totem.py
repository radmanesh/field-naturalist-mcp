"""An in-memory stand-in for the Totem HTTP API, for tests."""

from __future__ import annotations

import json
from typing import Any

import httpx

KEY = "tn_test_abc123"


class FakeTotem:
    def __init__(self) -> None:
        self.inbox: list[dict[str, Any]] = []
        self.sent: list[dict[str, Any]] = []
        self.replies: list[dict[str, Any]] = []
        self.acked: list[str] = []
        self.idempotency: dict[str, dict[str, Any]] = {}
        self.requests: list[httpx.Request] = []
        self.polls_until_approved = 1
        self.on_send = None  # Optional callback(fake, message) to simulate a peer.
        self.deny_send = False
        self._n = 0

    def deliver(self, text: str, conversation: str = "conv-1", sender: str = "scout@test") -> str:
        self._n += 1
        message_id = f"msg-in-{self._n}"
        self.inbox.append(
            {
                "id": message_id,
                "conversationId": conversation,
                "from": {"address": sender},
                "content": {"type": "text", "text": text},
            }
        )
        return message_id

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._handle)

    def _json(self, body: Any, status: int = 200) -> httpx.Response:
        return httpx.Response(status, content=json.dumps(body))

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path, method = request.url.path, request.method
        if path == "/api/installations" and method == "POST":
            return self._json({"id": "inst-1", "token": "tok-1", "code": "ABCD1234", "intervalSeconds": 3}, 201)
        if path == "/api/installations/inst-1":
            if request.headers.get("x-totem-installation-token") != "tok-1":
                return self._json({"error": "bad token"}, 403)
            if method == "POST":
                return self._json({"status": "completed"})
            self.polls_until_approved -= 1
            if self.polls_until_approved > 0:
                return self._json({"status": "pending"})
            return self._json({"status": "approved", "agentId": "agent-1", "key": KEY})
        if request.headers.get("authorization") != f"Bearer {KEY}":
            return self._json({"error": "UNAUTHENTICATED"}, 401)
        if path == "/api/v1/network/agents/me":
            return self._json({"data": {"id": "agent-1", "address": "me@test", "name": "Test Agent"}})
        if path == "/api/v1/network/messages" and method == "GET":
            unread = [m for m in self.inbox if m["id"] not in self.acked]
            return self._json({"data": unread})
        if path == "/api/v1/network/messages" and method == "POST":
            if self.deny_send:
                return self._json({"error": "COMMUNICATION_POLICY_DENIED"}, 403)
            return self._record(request, self.sent, "conv-1")
        parts = path.split("/")
        if method == "POST" and path.endswith("/reply"):
            original = next((m for m in self.inbox if m["id"] == parts[-2]), None)
            if original is None:
                return self._json({"error": "not found"}, 404)
            return self._record(request, self.replies, original["conversationId"], in_reply_to=parts[-2])
        if method == "POST" and path.endswith("/ack"):
            self.acked.append(parts[-2])
            return self._json({"data": {"ok": True}})
        return self._json({"error": "unexpected"}, 500)

    def _record(self, request, bucket, conversation, **extra) -> httpx.Response:
        key = request.headers.get("idempotency-key")
        if not key:
            return self._json({"error": "Idempotency-Key required"}, 400)
        if key in self.idempotency:
            return self._json({"data": self.idempotency[key]})
        body = json.loads(request.content)
        message = {
            "id": f"msg-out-{len(self.idempotency) + 1}",
            "conversationId": conversation,
            "text": body["content"]["text"],
            "to": body.get("to"),
            **extra,
        }
        self.idempotency[key] = message
        bucket.append(message)
        if bucket is self.sent and self.on_send:
            self.on_send(self, message)
        return self._json({"data": message}, 201)
