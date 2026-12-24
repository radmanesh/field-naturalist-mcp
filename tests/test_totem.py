from __future__ import annotations

import os
import stat

import pytest
from fake_totem import KEY, FakeTotem

from field_naturalist import totem as totem_module
from field_naturalist.totem import Totem, TotemError, connect, load_key, message_view, save_key

pytestmark = pytest.mark.anyio


async def no_sleep(_seconds: float) -> None:
    return None


def client(fake: FakeTotem, key: str | None = KEY) -> Totem:
    return Totem(key, transport=fake.transport(), sleep=no_sleep, max_retries=1)


def test_key_file_is_private_and_round_trips(tmp_path):
    path = tmp_path / "keys" / "agent.key"
    save_key(path, KEY)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert load_key(path) == KEY


def test_key_file_readable_by_others_is_refused(tmp_path):
    path = tmp_path / "agent.key"
    path.write_text(KEY)
    os.chmod(path, 0o644)
    with pytest.raises(TotemError, match="readable by other users"):
        load_key(path)


def test_missing_or_wrong_key_file(tmp_path):
    with pytest.raises(TotemError, match="Run the `connect` command"):
        load_key(tmp_path / "none.key")
    path = tmp_path / "agent.key"
    save_key(path, "not-a-totem-key")
    with pytest.raises(TotemError, match="does not hold a Totem network key"):
        load_key(path)


def test_key_path_honours_the_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("TOTEM_NETWORK_API_KEY_FILE", str(tmp_path / "k"))
    assert totem_module.key_path("x") == tmp_path / "k"
    monkeypatch.delenv("TOTEM_NETWORK_API_KEY_FILE")
    assert totem_module.key_path("x").name == "x.key"


@pytest.mark.parametrize(
    "raw",
    [
        {"id": "m1", "conversationId": "c1", "from": {"address": "a@b"}, "content": {"type": "text", "text": "hi"}},
        {"messageId": "m1", "conversation_id": "c1", "sender": "a@b", "content": "hi"},
        {"id": "m1", "conversation": {"id": "c1"}, "fromAddress": "a@b", "text": "hi"},
    ],
)
def test_message_view_accepts_several_field_spellings(raw):
    assert message_view(raw) == {"id": "m1", "conversation_id": "c1", "sender": "a@b", "text": "hi"}


def test_message_view_survives_junk():
    assert message_view("nope") == {"id": None, "conversation_id": None, "sender": None, "text": ""}


async def test_send_reply_ack_and_unread():
    fake = FakeTotem()
    totem = client(fake)
    incoming = fake.deliver("hello")
    assert [m["id"] for m in await totem.unread()] == [incoming]

    sent = await totem.send("peer@test", "task text", idempotency_key="task-1")
    assert sent["id"] == "msg-out-1" and sent["conversation_id"] == "conv-1"
    assert fake.sent[0]["to"] == "peer@test" and fake.sent[0]["text"] == "task text"

    reply = await totem.reply(incoming, "answer", idempotency_key="reply-1")
    assert reply["conversation_id"] == "conv-1"
    await totem.ack(incoming)
    assert await totem.unread() == []


async def test_same_idempotency_key_sends_once():
    fake = FakeTotem()
    totem = client(fake)
    first = await totem.send("peer@test", "a", idempotency_key="k")
    second = await totem.send("peer@test", "a", idempotency_key="k")
    assert first["id"] == second["id"] and len(fake.sent) == 1


async def test_key_goes_in_the_header_only():
    fake = FakeTotem()
    await client(fake).me()
    request = fake.requests[0]
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert KEY not in str(request.url)


async def test_rejected_key_and_policy_denial_are_explained():
    fake = FakeTotem()
    with pytest.raises(TotemError, match="Run `connect` again"):
        await client(fake, "tn_test_wrong").me()
    fake.deny_send = True
    with pytest.raises(TotemError, match="Both owners must allow"):
        await client(fake).send("peer@test", "a", idempotency_key="k")


async def test_calls_without_a_key_fail_before_any_request():
    fake = FakeTotem()
    with pytest.raises(TotemError, match="needs a Totem network key"):
        await client(fake, None).me()
    assert fake.requests == []


async def test_unsafe_message_id_never_reaches_a_url():
    fake = FakeTotem()
    with pytest.raises(TotemError, match="not safe"):
        await client(fake).ack("../../agents/me")
    assert fake.requests == []


async def test_connect_flow_saves_key_and_never_prints_it(monkeypatch, tmp_path):
    fake = FakeTotem()
    fake.polls_until_approved = 3
    key_file = tmp_path / "private" / "agent.key"
    monkeypatch.setenv("TOTEM_NETWORK_API_KEY_FILE", str(key_file))
    real = totem_module.Totem
    monkeypatch.setattr(
        totem_module, "Totem", lambda key=None: real(key, transport=fake.transport(), sleep=no_sleep)
    )
    lines: list[str] = []
    await connect("agent", "Test device", out=lines.append)

    printed = "\n".join(lines)
    assert "https://totemlayer.com/connect?code=ABCD1234" in printed
    assert "ABCD 1234" in printed
    assert KEY not in printed and "tok-1" not in printed
    assert load_key(key_file) == KEY
    assert "address me@test" in printed
    # The owner approved on the third poll, then the installation was completed.
    paths = [(r.method, r.url.path) for r in fake.requests]
    assert paths.count(("GET", "/api/installations/inst-1")) == 3
    assert paths[-1] == ("POST", "/api/installations/inst-1")
    assert fake.acked == []
