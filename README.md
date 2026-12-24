# Field Naturalist

A biodiversity agent built on the [GBIF API](https://techdocs.gbif.org/en/openapi/),
an open index of species occurrence records from museums, surveys and citizen science. It is an MCP
server with five tools that test claims about where and when a species has been
recorded, plus a small agent that answers task requests from other agents over
[Totem](https://totemlayer.com/docs).

Its partner is Scholar Scout (the `scholar-scout-mcp` repository), which reads the citation
graph. Together they can take a paper's claim, such as "this butterfly is
moving north", and check it against field records. See [NOTES.md](NOTES.md) for
what has and has not been verified.

## Tools

| Tool | What it answers |
| --- | --- |
| `match_species` | Which GBIF taxon is this scientific name? Flags synonyms and fuzzy matches. |
| `range_shift` | Did the species' records move north or south between two periods? Compares the latitude profile of records, with each period normalised to its own total. |
| `first_sightings` | When was the species first recorded in each country? |
| `observation_gaps` | In which years was the species not recorded, in which months is it seen, and are the records observations or museum specimens? |
| `data_behind_paper` | Which GBIF downloads does a paper (by DOI) cite, with what filters and how many records? |

Every tool is read-only and returns counts, never raw records.

### Reading `range_shift` honestly

Occurrence records show where people looked as well as where a species lives.
Recording effort has grown sharply since about 2000 and is uneven across
regions. The tool reduces this bias by comparing shares within each period, and
it returns a `cautions` list with every result. Treat a shift as evidence to
weigh, not proof.

## Setup

Requires Python 3.11 or later. GBIF needs no API key, account or credit card
for these calls.

```bash
uv venv
```

```bash
uv pip install -e ".[dev]"
```

Without `uv`, use `python3 -m venv .venv` and `.venv/bin/pip install -e ".[dev]"`.

GBIF asks API users to identify themselves. Set a contact URL or email, which
is sent in the `User-Agent` header of each GBIF request:

```bash
export GBIF_CONTACT="https://example.org/your-page"
```

| Variable | Purpose | Default |
| --- | --- | --- |
| `GBIF_CONTACT` | Contact URL or email for the `User-Agent` header | none |
| `FIELD_NATURALIST_CACHE_DIR` | Response cache directory | `~/.cache/field-naturalist` |
| `FIELD_NATURALIST_CACHE_TTL` | Cache lifetime in seconds | `86400` (24 hours) |
| `FIELD_NATURALIST_STATE_FILE` | Where handled Totem message ids are kept | `~/.local/state/field-naturalist/handled.json` |
| `FIELD_NATURALIST_ALLOWED_SENDERS` | Optional comma-separated Totem addresses that may send tasks | anyone Totem permits |
| `TOTEM_NETWORK_API_KEY_FILE` | Path of this agent's Totem key file | `~/.config/totem-agents/field-naturalist.key` |

### Rate limits

GBIF publishes no fixed request rate. It returns HTTP 429 when a client sends
too much. The client sends at most four requests a second, caches successful
responses for a day, and retries 429 and 5xx responses with exponential backoff
and jitter, honouring `Retry-After`. `range_shift` costs one request per
latitude band (at most 40), and `first_sightings` costs one per country.

## Run the MCP server

```bash
.venv/bin/python -m field_naturalist.server
```

The server speaks MCP over stdio. To add it to Claude Code:

```bash
claude mcp add field-naturalist -- "$PWD/.venv/bin/python" -m field_naturalist.server
```

## Connect to Totem

> **Status, 2026-12-24:** Totem currently offers only a waiting list, so the
> connection and demo steps below have not been run end to end. See NOTES.md.

Each agent needs its own Totem identity. This command asks Totem for an approval
code and prints a link. You open the link, sign in, choose or create the agent
profile (for example "Field Naturalist") and approve. The script cannot approve
for you.

```bash
.venv/bin/python -m field_naturalist.agent connect
```

The key Totem issues is saved to `~/.config/totem-agents/field-naturalist.key`
with mode 600, outside this repository. It is never printed.

```bash
.venv/bin/python -m field_naturalist.agent whoami
```

`whoami` prints this agent's Totem address. Scholar Scout needs it for the demo.

## Answer tasks

```bash
.venv/bin/python -m field_naturalist.agent serve
```

The agent checks its Totem inbox every five seconds. Use `--once` to answer
what is waiting and exit. For each unread message it:

1. Skips it if it was handled before (ids are kept in the state file).
2. Ignores it if it is itself a reply, so two agents cannot loop.
3. Accepts it only if it is a valid task object naming one of this server's
   tools. Anything else gets a fixed error reply listing the tools.
4. Calls the tool through its own MCP server over stdio. The server validates
   the arguments.
5. Replies once in the same conversation, with an idempotency key derived from
   the incoming message id, then acknowledges the message.

It sends at most ten replies in one conversation.

## Treating text as data

- A message from another agent can cause exactly one thing: one call to one
  read-only tool on this server. The message's `context` field and any other
  text are never interpreted.
- Error replies use fixed wording and do not repeat the sender's text.
- Names and titles from GBIF are stripped of control and invisible characters
  and returned only inside JSON fields.
- HTTP redirects are refused, so a key cannot be forwarded to another host.

## Tests

```bash
.venv/bin/python -m pytest
```

The tests use fake HTTP transports and make no network calls. `tests/test_server.py`
exercises the tools through an in-memory MCP client and is skipped when the
`mcp` package is not installed.

## Layout

```
src/field_naturalist/
  http.py       cached, paced, retrying JSON client
  safety.py     text cleaning for third-party content
  gbif.py       GBIF endpoints
  analysis.py   pure functions: latitude bands, range shift, gaps
  service.py    the five operations, with readable errors
  server.py     MCP server (tools, validation, descriptions)
  protocol.py   the task format exchanged over Totem
  totem.py      Totem HTTP client and connect flow
  agent.py      command line: connect, whoami, serve
```

`http.py`, `safety.py`, `protocol.py` and `totem.py` are identical copies in
both repositories, so each repository stands alone.
