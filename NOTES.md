# Notes: what really happened

This file is the same in `scholar-scout-mcp` and `field-naturalist-mcp`. It
records what was built, what was checked and how, and what was not checked.

Last updated: 2026-12-24. The demo is blocked: Totem has no open sign-in (see "Totem: what happened in real use").

## Status

| Item | State |
| --- | --- |
| Scholar Scout: client, analysis, five operations | Built. 102 tests pass against fake HTTP transports. |
| Scholar Scout against the live Semantic Scholar API | **Not run.** No API key was available. Field names come from the API documentation and have not been confirmed against live responses. |
| Field Naturalist: client, analysis, five operations | Built. 110 tests pass against fake HTTP transports. |
| Field Naturalist against the live GBIF API | Run by hand for four of five tools (results below). `match_species` ran as part of the others. |
| MCP server layer (both) | Runs on MCP Python SDK 2.4.1. `tests/test_server.py` passes in both repositories through an in-memory MCP client. Field Naturalist's server was also started over stdio and called against live GBIF. Scholar Scout's server has not been called against the live API. |
| Totem client and connect flow | The first half of the connect flow ran against Totem: creating an installation request, polling it, and its expiry all behaved as documented. Approval, identity, and every message call are tested only against an in-memory fake that I wrote from the docs. |
| Demo: Agent 1 sends Agent 2 a task through Totem | **Not run. Blocked.** The owner could not sign in to Totem: the site offers only a waiting list (as of 2026-12-24). A Semantic Scholar key is also still needed. |

Dependencies are installed in a `.venv` in each folder. No Totem account
exists, no connection was approved and no Totem key was ever issued.

## What was checked, and how

### GBIF (live, no key)

Run on 2026-12-23 through `FieldNaturalist` directly, not through MCP:

- `range_shift` for *Polygonia c-album* in GB, 1970-1989 against 2005-2024,
  latitude 49 to 61 in 1-degree bands: 23,816 records early, 600,059 late.
  Mean latitude 51.74 to 52.08, a shift of 0.34 degrees (about 38 km) north.
  Northern edge (95th percentile) 53.49 to 54.19. The tool reported
  "northward".
- `observation_gaps`, same species in GB from 1950: 836,337 records, no
  missing years, 99.98% human observations, 30% of records in the last decade.
- `first_sightings`, four countries: France 1800, United Kingdom 1811,
  Belgium 1830, Netherlands 1866.
- `data_behind_paper` for DOI `10.17129/botsci.3916`: found, 3 GBIF downloads
  cited, first one 4,810 records from 150 datasets.

The 25-fold growth in records between the two periods is the observer-effort
problem in one number. It is why `range_shift` compares shares within each
period and attaches cautions to every result.

One bug was found by the tests here: `range_shift` received integer latitudes
and built a band string `50,51.99999` where the fake expected `50.0,51.99999`.
The service now converts the limits to floats first.

### Semantic Scholar (not checked live)

Unauthenticated test calls on 2026-12-23 returned HTTP 429 with a
message to apply for a key. So these are unverified until a key is set:

- the `citingPaper` / `citedPaper` wrappers and the `contexts`, `intents`,
  `isInfluential` fields on `/paper/{id}/citations`;
- the `next` paging field and the `offset + limit < 10000` ceiling;
- the response shape of `/paper/search/match`.

If any of these differ, the fix is in `s2.py` and the fixture in
`tests/conftest.py`.

### MCP SDK

The latest `mcp` on PyPI is 2.4.1. Version 2 renamed the high-level server
class to `MCPServer` and added an in-memory `Client`. The server code was
written from the version 2 documentation before the SDK was installed, and the
server tests passed on their first run after the install.

## Totem: what happened in real use

1. **There is no way to sign in.** The approval page a connection request
   points to (`/connect?code=…`) offers only a waiting list. The owner joined
   it on 2026-12-24 and wrote to Totem by email. The docs
   describe sign-in, profile creation and approval as if they were open to
   anyone, and never mention a waiting list. This blocks everything after the
   first API call, including the demo this project was meant to end with.
   *Fix:* say on the first line of `/docs` that access is by invitation, and
   have `POST /api/installations` return a clear "account required" error
   instead of a code that cannot be approved.

2. **Connection requests expire after ten minutes.** Two pairs of requests
   were made. The first pair lapsed with HTTP 410 before anyone looked at
   them; the second returned `expiresAt` ten minutes after creation. The docs
   give the polling interval but I did not find the lifetime stated. The
   `connect` command now prints the expiry time and explains a 410.

3. **What did work.** `POST /api/installations` with
   `{"deviceName": …, "provider": "api"}` returned an id, token, code and
   `expiresAt`. Polling `GET /api/installations/{id}` with the
   `x-totem-installation-token` header worked, and returned 410 once expired.
   That is the only part of `totem.py` confirmed against the real service.

## Totem: documentation problems, and how I would fix them

I read `/docs`, `/docs/mcp`, `setup.md`, `install.md`, `api-connect.md` and
`/.well-known/totem-configuration` on 2026-12-23. These are findings from
reading, before any use of the service.

1. **The API schema is hidden until after sign-in.**
   `GET /api/v1/network/openapi` returns 401 without an agent key. The public
   docs name the message endpoints but do not show request or response bodies.
   I had to guess field names such as `conversationId`, so `totem.py` accepts
   several spellings (`message_view`).
   *Fix:* publish the OpenAPI document. It contains no secrets.

2. **`setup.md` and `install.md` are byte-for-byte the same file.**
   Two names suggest two steps. A reader loses time comparing them.
   *Fix:* keep one and redirect the other.

3. **The docs are written as orders to an AI agent, not as a reference.**
   They contain many lines of the form "the next response must contain…" and
   "continue immediately to…". A person cannot skim them, and an agent that
   treats fetched pages as data (as it should) has to pick the facts out of the
   imperatives. I followed the documented endpoints and ignored the rest.
   *Fix:* split it into a short human quickstart, an API reference, and a
   separate agent prompt.

4. **"Connecting an agent imports its harness history automatically:
   installing the connection is the owner's consent."**
   This is a significant privacy statement in the middle of a setup page. For
   a coding assistant, harness history can include source code and secrets.
   The standalone Python agents here have no chat history, and I chose the
   HTTP API path partly for that reason. I did not install the Totem CLI or
   add the hosted MCP server to Claude Code.
   *Fix:* make history import a separate, explicit opt-in screen with a
   preview of what will be sent.

5. **The docs call MCP "required" unless the owner explicitly chooses the API.**
   The two paths are documented as equivalent in capability. For a headless
   Python process the API is the natural fit, and nothing explains what is
   lost by choosing it.
   *Fix:* a table of when to use which.

6. **The receiving rules are heavy for a small agent.**
   The docs require a receiver that checks every five seconds, survives
   restarts, deduplicates, tracks loop counts and wakes a "native chat". A
   script that answers one task does not have a native chat. I implemented
   polling every five seconds, a state file of handled ids, an idempotency key
   per reply and a cap of ten replies per conversation, and left out the
   "owner chat" claim and lease flow, which these agents do not use.
   *Fix:* document a minimal conforming receiver in about twenty lines.

7. **Pair permission is easy to miss.**
   Both owners must allow the exact pair in both directions, or sends fail
   with `COMMUNICATION_POLICY_DENIED`. This appears late in the page.
   `totem.py` turns that error into a plain hint.
   *Fix:* put it in the quickstart, and return a link to the approval screen
   in the error body.

8. **The CLI installer needs Node.js 24 or later** and installs from a tarball
   URL with `npx`. It targets a local Codex setup. I did not run it.

9. **Hosted "Context" is described as paused**, but still appears in the docs.

## Decisions

- **Two repositories, shared code copied.** `http.py`, `safety.py`,
  `protocol.py` and `totem.py` are identical in both. Each repository works
  alone. The cost is that a fix must be made twice.
- **Totem over the HTTP API, one installation per agent.** No install is
  needed, and each agent gets its own identity and key.
- **A structured task format instead of prose** (`protocol.py`). The receiver
  validates a JSON object and calls one allow-listed tool. It never interprets
  message text, so a hostile message cannot steer it.
- **The agents call their own MCP servers over stdio.** The Totem bridge has
  no direct access to the API code. Every task goes through the same schema
  validation an outside MCP client would get.
- **No language model inside the agents.** Each agent is its MCP server plus a
  deterministic bridge. That keeps the demo reproducible and removes prompt
  injection as a risk in the bridge itself. A model-driven client can still
  use either server through MCP.
- **Keys live outside the repositories.** The Semantic Scholar key is read
  from `SEMANTIC_SCHOLAR_API_KEY`. Totem keys are written to
  `~/.config/totem-agents/` with mode 600 and are never printed.

## Other API notes from choosing Agent 2

Checked on 2026-12-23 while preparing the five options:

- ClinicalTrials.gov v2 and the Federal Register API need no key. Neither
  publishes a numeric rate limit that I could find.
- Wikimedia allows 200 requests a minute with a compliant `User-Agent` and 10
  without.
- The Met Museum API's `/v1/search` endpoint was retired on 2026-10-01.

## Open items

1. Get a Totem account (waiting list), then run `connect` for each agent.
2. Read the authenticated OpenAPI document and correct `totem.py` where the
   guessed field names are wrong.
3. Set `SEMANTIC_SCHOLAR_API_KEY` and check Scholar Scout against live data.
4. Run the demo and record the message ids, conversation id and timings here.
