# Sidekick: Implementation Specification

For the coding agent building this repository · 28 November 2026

This is the build plan. It turns [product-spec.md](./product-spec.md) and [technical-spec.md](./technical-spec.md) into concrete modules, contracts, prompts and milestones. Where the documents disagree, this one wins. Follow the rules in [`CLAUDE.md`](../CLAUDE.md).

## Contents

1. How to work
2. Verified vendor facts
3. Repository layout and tooling
4. Configuration
5. Database
6. Domain models
7. Session state machine
8. HTTP contracts
9. H agent client and tasks
10. Voice agent
11. Messaging, mock clinic and dashboard
12. Manual steps for the owner
13. Milestones
14. Test plan
15. Still unverified
16. Decisions since the plan

---

## 1. How to work

- Build in milestone order (section 13). Each milestone ends with checks you run and report. Stop after each one.
- Riskiest work comes first: proving an H agent can read a clinic calendar and submit the mock booking form.
- Everything runs in demo mode by default (`DEMO_MODE=true`).
- Unit and contract tests never touch the network. Live vendor tests are marked `live` and run only on request.
- If a vendor detail is missing from section 2, read the linked documentation, then proceed and note what you found. Do not guess field names.

---

## 2. Verified vendor facts

Checked against vendor documentation on 28 November 2026.

### 2.1 H Company Agents API

Docs index: <https://hub.hcompany.ai/llms.txt>. Introduction: <https://hub.hcompany.ai/agents-api/introduction>.

| Fact | Value |
| --- | --- |
| Python SDK | `pip install hai-agents`, `from hai_agents import Client` |
| Auth | `HAI_API_KEY` as a bearer token |
| Base URL (EU) | `https://agp.eu.hcompany.ai/api/v2` |
| Default agent | `h/web-surfer-flash` (cloud browser attached) |
| Create session | `POST /sessions` returns `201` with the session object |
| Status | `GET /sessions/{id}/status` |
| Retrieve | `GET /sessions/{id}`, answer in `latest_answer` |
| Follow progress | `GET /sessions/{id}/changes?from_index=N&wait_for_seconds=25` (long poll) |
| Full event record | `GET /sessions/{id}/events` |
| Cancel | `DELETE /sessions/{id}` returns `204`, session ends `interrupted`, safe on finished sessions |
| Terminal statuses | `completed`, `failed`, `timed_out`, `interrupted` |
| Non-terminal statuses seen at creation | `pending`, `queued` |
| Live view | `agent_view_url` on the session object links to the session in H's Agent View. No embeddable iframe is documented. |
| Rate limits | API requests are not rate-limited. Cloud environment starts are limited to 10 per minute per user. |
| Free plan | 3 concurrent sessions, 60M tokens per month. Builder plan: 10 concurrent. |

**`POST /sessions` body fields used by Sidekick**

| Field | Use |
| --- | --- |
| `agent` | `"h/web-surfer-flash"` |
| `messages` | A string, treated as one user message |
| `timezone` | `"Europe/London"` |
| `max_steps` | Step cap. At the cap the agent is asked for a final answer. |
| `max_time_s` | Wall-clock cap per answer. If still running 60 seconds after the cap, the session ends `failed` with `error_code` `timeout`. |
| `queue` | `true` (default) queues at the concurrency limit. `false` returns `429`. |
| `group_id` | Set to the Sidekick `call_session` ID so sessions can be listed per call. |
| `delete_after_min` | Deletes the session, events and screenshots after it finishes. Set in non-demo mode. |
| `overrides` | Object keyed by path. Sidekick uses `agent.answer_format` (a JSON Schema) and `agent.environments[kind=web].start_url`. |
| Header `Idempotency-Key` | A retry with the same key within 24 hours returns the original session. |

**Session object fields used:** `id`, `status` (object with `status`, `error`, `error_code`, `steps`), `agent_view_url`, `latest_answer`, `created_at`, `started_at`, `finished_at`.

**Custom agents** (checked 28 November 2026, https://hub.hcompany.ai/agents-api/agents/overview.md, sessions/create.md, multi-agent.md, agents/list.md):

| Fact | Value |
| --- | --- |
| Naming | A custom agent's catalog `name` is kebab-case with an optional single `org/` prefix. `h/` is reserved. Sessions take it in `agent`, e.g. `"sidekick-booker"`; `"sidekick-booker:3"` pins revision 3; a bare name runs the latest revision. How agents made in the platform UI are named is not documented: list them with `GET /agents` (`scripts/list_agents.py`). |
| Overrides | Apply to custom agents. They are applied after the agent, its environments, skills and subagents are resolved, and replace the value at the path. Wrong path or type: `422`. |
| Skills, subagents | Read from the agent; nothing to pass at session creation. |
| Subagents | Child sessions, listed in the parent's `status.subagent_session_ids`. Child sessions never queue: at capacity the create fails with `429` even with `queue: true`. Cancelling the manager cascades. |
| Session object | Adds `agent_revision`; `status` adds `outcome`, `subagent_session_ids`. |
| List agents | `GET /agents?reserved=false&include=revision`, response `items`, `page`, `total`. |

**Structured output:** with `overrides: {"agent.answer_format": <JSON Schema>}`, `latest_answer` is a JSON object matching the schema once the session is terminal. If the answer never validates, the session fails with `error_code: answer_validation`. The Python SDK alternative is `answer_schema=<Pydantic model>` on `run_session`. Do not set both.

### 2.2 ElevenLabs Agents

Docs: <https://elevenlabs.io/docs/eleven-agents>.

| Fact | Value |
| --- | --- |
| Auth | `ELEVENLABS_API_KEY` |
| Server (webhook) tools | Configured with `type`, `name`, `description` and `api_schema` (`url`, `method`, parameter schemas). The agent fills parameters from the conversation. Headers can carry secrets. |
| Tool CLI | `elevenlabs tools add "<name>" --type "webhook" --config-path <file>`, then add the tool ID to `conversation_config.agent.prompt.tool_ids` and run `elevenlabs agents push --agent "<agent-name>"`. |
| Dynamic variables | `{{name}}` in the system prompt and first message. |
| Inbound personalisation | For inbound Twilio calls ElevenLabs POSTs `caller_id`, `agent_id`, `called_number`, `call_sid` and `conversation_id` to a configured webhook. |
| Personalisation response | JSON with `"type": "conversation_initiation_client_data"`, `dynamic_variables` (must contain every variable defined for the agent) and optional `conversation_config_override`. |
| Personalisation setup | Webhook URL and secrets in ElevenAgents settings. Enable fetching initiation data for inbound Twilio calls in the agent's Security tab. |
| Outbound call | `POST https://api.elevenlabs.io/v1/convai/twilio/outbound-call` with `agent_id`, `agent_phone_number_id`, `to_number`, optional `conversation_initiation_client_data`. Response includes `conversation_id`. |
| Post-call webhook | Event `post_call_transcription`. Top level: `type`, `data`, `event_timestamp`. `data` includes `conversation_id`, `status`, `transcript`, `analysis`, `conversation_initiation_client_data`. Transcript items include `role`, `message`, `tool_calls`, `tool_results`, `time_in_call_secs`. |
| Post-call verification | Header `ElevenLabs-Signature`. Verify with the SDK: `elevenlabs.webhooks.construct_event(rawBody=..., sig_header=..., secret=...)`. Respond `200`. |
| Mid-call transcript | Not offered by post-call webhooks. Live dashboard updates come from tool calls. |
| Twilio number | Imported in the ElevenAgents dashboard with a Twilio API key SID and secret. Only purchased numbers take inbound calls. |

### 2.3 Twilio and Resend

- Twilio SMS through the `twilio` Python SDK: `client.messages.create(to=..., from_=..., body=...)`.
- Resend through the `resend` Python SDK: `resend.Emails.send({...})` with `from`, `to`, `subject`, `text`.

---

## 3. Repository layout and tooling

```
sidekick/
  CLAUDE.md
  .env.example
  .gitignore
  docs/
  backend/
    pyproject.toml
    app/
      __init__.py
      main.py               FastAPI app, routers, lifespan
      config.py             Settings
      models.py             Pydantic domain and API models
      repo.py               Repo protocol, MemoryRepo, PgRepo
      state.py              State machine and guards
      tools.py              Router for /tools/* (ElevenLabs)
      voice.py              Router for /voice/init and post-call webhook
      profiles.py           Router for /profiles
      h_agents.py           H API client: create, follow, cancel
      tasks.py              Agent task prompts, schemas, result parsing
      orchestrator.py       Fan-out, polling, callbacks
      elevenlabs_client.py  Outbound call, webhook verification
      messaging.py          SMS and email
      safety.py             Emergency phrases, allow-list checks
      seed.py               Demo profile and clinic candidates
    scripts/
      try_availability.py   Run one availability task from the CLI
      try_booking.py        Run one booking task against the mock clinic
      seed_demo.py
    tests/
  dashboard/
  mock-clinic/
  supabase/
    migrations/
      0001_init.sql
  voice/
    agent-prompt.md
    first-message.md
    tools/                  One JSON file per tool
    README.md               How to push the agent configuration
```

**Backend dependencies:** `fastapi`, `uvicorn[standard]`, `httpx`, `pydantic`, `pydantic-settings`, `asyncpg`, `elevenlabs`, `twilio`, `resend`, `hai-agents`. Dev: `pytest`, `pytest-asyncio`, `respx`, `ruff`.

Use raw HTTP through `httpx` for H session calls, so creation, long-polling and cancellation are non-blocking. Keep `hai-agents` installed for the scripts and as a reference.

Run Uvicorn with a single worker. Background polling lives in the process.

---

## 4. Configuration

`config.py` exposes a `Settings` class (pydantic-settings) loaded from the environment.

| Variable | Default | Purpose |
| --- | --- | --- |
| `DEMO_MODE` | `true` | Keeps transcripts, restricts booking hosts. |
| `HAI_API_KEY` | none | H bearer token. |
| `HAI_BASE_URL` | `https://agp.eu.hcompany.ai/api/v2` | H endpoint. |
| `HAI_AGENT` | `h/web-surfer-flash` | Agent used for all tasks. |
| `HAI_MAX_CONCURRENT` | `3` | Parallel availability sessions. Matches the free plan. |
| `SEARCH_MAX_TIME_S` | `120` | `max_time_s` for availability tasks. |
| `BOOKING_MAX_TIME_S` | `180` | `max_time_s` for booking tasks. |
| `ELEVENLABS_API_KEY` | none | |
| `ELEVENLABS_AGENT_ID` | none | |
| `ELEVENLABS_PHONE_NUMBER_ID` | none | For outbound calls. |
| `ELEVENLABS_WEBHOOK_SECRET` | none | Post-call HMAC secret. |
| `TOOL_SHARED_SECRET` | none | Required in header `X-Sidekick-Secret` on `/tools/*` and `/voice/init`. |
| `TWILIO_ACCOUNT_SID`, `TWILIO_API_KEY_SID`, `TWILIO_API_KEY_SECRET`, `TWILIO_FROM_NUMBER` | none | SMS. |
| `RESEND_API_KEY`, `EMAIL_FROM` | none | Email. |
| `DATABASE_URL` | none | Postgres connection string. If unset, the app uses `MemoryRepo`. |
| `BOOKING_HOST_ALLOWLIST` | mock clinic host | Comma-separated hosts `book_slot` may target. |
| `PUBLIC_BASE_URL` | none | Public HTTPS base for webhooks. |
| `MOCK_CLINIC_URL` | `http://localhost:5174` | Booking target in demo mode. |

When a vendor key is missing, the matching client runs in a logged no-op mode so the rest of the app still starts.

---

## 5. Database

`supabase/migrations/0001_init.sql` contains the schema from technical-spec section 7 with these additions:

| Table | Added column | Purpose |
| --- | --- | --- |
| `call_sessions` | `caller_number text` | Number seen at call start. |
| `call_sessions` | `readback_accepted_at timestamptz` | Set by `start_clinic_search`. |
| `call_sessions` | `callback_requested boolean not null default false` | FR-12. |
| `call_sessions` | `confirmed_at timestamptz`, `confirmed_payload jsonb` | What Margaret agreed to, as spoken. |
| `call_sessions` | `search_generation int not null default 0` | Incremented on each re-search so stale results are ignored. |
| `clinic_options` | `generation int not null default 0`, `distance_miles numeric` | Ties options to a search. |
| `agent_runs` | `agent_view_url text`, `error_code text`, `generation int not null default 0` | Dashboard link and failure reason. |

Also in the migration:

- Indexes on `call_sessions(profile_id)`, `clinic_options(session_id)`, `agent_runs(session_id)`, `events(session_id, id)`.
- Row-level security enabled on every table. One policy: the `anon` role may `select` rows of `call_sessions`, `clinic_options`, `agent_runs`, `events` and `bookings` whose session has `demo = true`. No anon access to `profiles` or `trusted_contacts`.
- Add `call_sessions`, `clinic_options`, `agent_runs`, `events` and `bookings` to the `supabase_realtime` publication.

`repo.py` defines a `Repo` protocol with a `MemoryRepo` (tests, keyless runs) and a `PgRepo` (asyncpg). All SQL lives in `PgRepo`.

---

## 6. Domain models

Define in `models.py` with Pydantic v2.

```python
class SessionState(StrEnum):
    greeting = "greeting"
    readback = "readback"
    searching = "searching"
    presenting = "presenting"
    callback_pending = "callback_pending"
    confirming = "confirming"
    booking = "booking"
    done = "done"
    cancelled = "cancelled"
    emergency = "emergency"
    failed = "failed"

class SummaryField(StrEnum):
    preferred_window = "preferred_window"     # search-relevant
    visit_type = "visit_type"                 # search-relevant
    max_travel_miles = "max_travel_miles"     # search-relevant
    max_price_gbp = "max_price_gbp"
    notes_for_doctor = "notes_for_doctor"

class Slot(BaseModel):
    start: datetime
    type: Literal["in_person", "phone", "video"]

class Availability(BaseModel):          # answer schema for get_availability
    clinic_name: str
    address: str
    phone: str
    booking_url: str
    price_gbp: int | None
    payment: Literal["at_visit", "prepay", "unknown"]
    slots: list[Slot]
    notes: str = ""

class BookingResult(BaseModel):         # answer schema for book_slot
    outcome: Literal["booked", "slot_gone", "needs_payment", "form_error"]
    reference: str | None
    confirmed_start: datetime | None
    detail: str = ""
```

Generate the JSON Schemas for `agent.answer_format` from these with `model_json_schema()`. Inline any `$defs` so the schema is self-contained.

`SpokenOption` is the shape returned to the voice agent: `option_id`, `position` (1 to 3), `clinic_name`, `spoken_slot` (for example "Tuesday the 1st of December at half past ten"), `slot_start`, `price_gbp`, `payment`, `distance_miles`. Build `spoken_slot` in the backend so the voice model never formats dates.

---

## 7. Session state machine

`state.py` owns every transition. Each function loads the session, checks the guard, writes the new state and an `events` row of kind `state_changed`, and raises `GuardError(reason)` otherwise. Tool handlers turn a `GuardError` into a `200` response with `{"ok": false, "reason": "..."}` so the voice agent can recover in speech.

| Transition | From | To | Guard | Triggered by |
| --- | --- | --- | --- | --- |
| `begin` | none | `greeting` | Caller number matches a profile with consent, or the session is created with `is_registered=false` | `/voice/init` |
| `note_request` | `greeting` | `readback` | Problem text is non-empty and passes the emergency check | `start_clinic_search` (first half) |
| `accept_plan` | `readback` | `searching` | Session is registered | `start_clinic_search` |
| `results_ready` | `searching` | `presenting` | At least one valid option in the current generation | Orchestrator |
| `no_results` | `searching` | `presenting` | All runs finished with no option | Orchestrator, options list empty |
| `research` | `presenting`, `searching` | `searching` | A search-relevant field changed | `update_summary` |
| `await_callback` | `searching` | `callback_pending` | None | `request_callback` |
| `resume_callback` | `callback_pending` | `presenting` | Outbound call session created | Orchestrator |
| `choose` | `presenting` | `confirming` | Option belongs to the session and the current generation | `confirm_booking` (first half) |
| `confirm` | `confirming` | `booking` | `slot` equals one of the option's slots, `price_spoken` equals the option's price, booking host is on the allow-list, payment is not `prepay` | `confirm_booking` |
| `booked` | `booking` | `done` | `BookingResult.outcome == "booked"` and a non-empty reference | Orchestrator |
| `booking_failed` | `booking` | `presenting` | Any other outcome or a failed run | Orchestrator |
| `cancel` | any non-terminal | `cancelled` | None | `cancel` |
| `emergency` | any non-terminal | `emergency` | None | `flag_emergency` or the server-side check |

`start_clinic_search` performs `note_request` then `accept_plan` in one call. The voice agent is told to call it only after Margaret says yes to the read-back, and the server records `readback_accepted_at`.

`confirm_booking` performs `choose` then `confirm`. A mismatch in slot or price returns `{"ok": false, "reason": "details_mismatch"}` and leaves the state at `presenting`.

On `cancel` and `emergency`, the orchestrator cancels every non-terminal H session for the call with `DELETE /sessions/{id}`.

`safety.py` holds the emergency phrase list from the product spec. Run it server-side on `problem_in_her_words` and on `notes_for_doctor`, so an emergency is caught even if the voice model misses it.

---

## 8. HTTP contracts

All `/tools/*` and `/voice/*` routes require header `X-Sidekick-Secret: <TOOL_SHARED_SECRET>`, except the post-call webhook, which is verified by signature. Tool routes always answer `200` with a JSON body containing `ok`. Target a response time under one second; never wait for an H session inside a request.

### 8.1 `POST /voice/init`

Request (from ElevenLabs): `caller_id`, `agent_id`, `called_number`, `call_sid`, `conversation_id`. Accept JSON and form encoding.

Response:

```json
{
  "type": "conversation_initiation_client_data",
  "dynamic_variables": {
    "session_id": "c0a8012e-...",
    "is_registered": "true",
    "user_first_name": "Margaret",
    "user_town": "London",
    "is_callback": "false",
    "summary_so_far": ""
  }
}
```

- Always return every variable. For an unknown caller: `is_registered` `"false"`, `user_first_name` `"there"`, and a session with no profile.
- If consent is missing, return `is_registered` `"needs_consent"`. The prompt covers the consent sentence, and `update_summary` with field `consent` and value `yes` records it.
- Creates the `call_sessions` row and stores `elevenlabs_conversation_id`.

### 8.2 `POST /tools/start_clinic_search`

```json
{ "session_id": "...", "problem_in_her_words": "My knee has been hurting for a week" }
```

Response: `{ "ok": true, "started": true, "clinics_being_checked": 3 }`

Emergency text returns `{ "ok": false, "reason": "emergency", "say": "This sounds urgent. Please hang up and call 999 now." }` and moves the session to `emergency`.

### 8.3 `POST /tools/update_summary`

```json
{ "session_id": "...", "field": "preferred_window", "value": "Tuesday or Wednesday morning" }
```

Response: `{ "ok": true, "summary": "A knee problem, Tuesday or Wednesday morning, in person.", "research": true }`

- `field` is a `SummaryField`, or `consent`.
- The backend normalises `preferred_window` into a date range with a small parser (weekday names, "morning", "afternoon", "this week", "next week", "as soon as possible"). Unparseable input is stored as text and treated as "next 7 days".
- `research` is true when a search-relevant field changed after a search had started. The generation increments and new runs start.
- `summary` is one spoken sentence built by the backend.

### 8.4 `POST /tools/get_clinic_results`

Request: `{ "session_id": "..." }`

Response while searching: `{ "ok": true, "status": "pending", "checked": 1, "total": 3 }`

Response when ready:

```json
{
  "ok": true,
  "status": "ready",
  "options": [
    {
      "option_id": "...",
      "position": 1,
      "clinic_name": "Royal Docks Private GP",
      "spoken_slot": "Tuesday the 1st of December at half past ten",
      "slot_start": "2026-12-01T10:30:00+00:00",
      "price_gbp": 79,
      "payment": "at_visit",
      "distance_miles": 1.2
    }
  ]
}
```

- One option per clinic: its earliest slot in the window. At most three, sorted by slot time.
- Filter out clinics over `max_travel_miles` or `max_price_gbp` when those are set, and clinics with `payment == "prepay"` in demo mode.
- `status` is `none` when every run finished and nothing qualified.
- Returns `ready` with partial results once two options exist and 60 seconds have passed.

### 8.5 `POST /tools/request_callback`

Request: `{ "session_id": "..." }`. Response: `{ "ok": true, "scheduled": true }`.

Sets `callback_requested`. When results are ready the orchestrator calls the outbound-call endpoint with `conversation_initiation_client_data.dynamic_variables` carrying the same `session_id`, `is_callback` `"true"` and the current `summary_so_far`.

### 8.6 `POST /tools/confirm_booking`

```json
{
  "session_id": "...",
  "option_id": "...",
  "slot_start": "2026-12-01T10:30:00+00:00",
  "price_spoken": 79
}
```

Response: `{ "ok": true, "accepted": true }`, or `{ "ok": false, "reason": "details_mismatch" | "wrong_state" | "host_not_allowed" | "prepay_not_supported" }`.

On success the backend stores `confirmed_payload`, starts the `book_slot` run and returns at once.

### 8.7 `POST /tools/get_booking_status`

Request: `{ "session_id": "..." }`

Responses:

- `{ "ok": true, "status": "pending" }`
- `{ "ok": true, "status": "booked", "reference": "MC-48213", "spoken_confirmation": "You are booked at ... on ... Your reference is M C, 4 8 2 1 3." }`
- `{ "ok": true, "status": "failed", "reason": "slot_gone", "clinic_phone": "020 ..." }`

### 8.8 `POST /tools/flag_emergency` and `POST /tools/cancel`

Request: `{ "session_id": "...", "phrase": "chest pain" }` and `{ "session_id": "..." }`. Response: `{ "ok": true, "stopped": true }`.

`flag_emergency` also texts the trusted contact: "Sidekick: Margaret mentioned something that sounded urgent during a call at 12:41 and was advised to ring 999. Please check on her."

### 8.9 `POST /webhooks/elevenlabs/post-call`

Verify the raw body with `elevenlabs.webhooks.construct_event`. On `post_call_transcription`, find the session by `data.conversation_id`, write one `events` row of kind `transcript` per transcript item, set `ended_at`, and in non-demo mode delete transcript events for the session. Always answer `200` after successful verification, `401` otherwise.

### 8.10 `POST /profiles`

Creates a profile and trusted contact from the onboarding form. Phone numbers are stored in E.164. Protected by `X-Sidekick-Secret` for the hackathon.

### 8.11 `session_id` binding

Bind the `session_id` tool parameter to the `session_id` dynamic variable in each tool's configuration if the ElevenLabs tool schema supports it (check the server-tools documentation). Otherwise the prompt includes the session ID and the model passes it. As a last resort the backend resolves a missing or malformed `session_id` to the caller's single open session.

---

## 9. H agent client and tasks

### 9.1 `h_agents.py`

```python
class HSession(BaseModel):
    id: str
    status: str
    error_code: str | None
    agent_view_url: str | None
    latest_answer: dict | str | None

class HAgentsClient:
    async def create_session(self, *, task: str, answer_schema: dict, start_url: str | None,
                             max_time_s: int, max_steps: int, group_id: str,
                             idempotency_key: str) -> HSession: ...
    async def get_session(self, session_id: str) -> HSession: ...
    async def wait_for_terminal(self, session_id: str, *, budget_s: int,
                                on_change: Callable[[HSession], Awaitable[None]] | None = None) -> HSession: ...
    async def cancel(self, session_id: str) -> None: ...
```

- `create_session` sends `agent`, `messages` (the task string), `timezone: "Europe/London"`, `max_steps`, `max_time_s`, `queue: true`, `group_id`, and `overrides` with `agent.answer_format` and, when `start_url` is given, `agent.environments[kind=web].start_url`. In non-demo mode it also sends `delete_after_min: 60`.
- `wait_for_terminal` polls `GET /sessions/{id}/status` every 3 seconds until a terminal status or the budget expires, then calls `get_session`. On budget expiry it cancels the session and returns it. A later improvement is the `changes` long poll.
- `cancel` treats `404` and repeated calls as success.
- One shared `httpx.AsyncClient` with a 30-second timeout. Retry create once on a `5xx` using the same `Idempotency-Key`.
- Record `agent_view_url` in `agent_runs` as soon as the session is created.

### 9.2 `orchestrator.py`

- `start_search(session_id)`: read candidate clinics from `seed.py`, take the first `HAI_MAX_CONCURRENT`, create one `get_availability` run each, and schedule one background task per run that waits, parses and stores the result.
- Results carry the generation they were started with. A result from an older generation is stored on its run and ignored for options.
- `start_booking(session_id)`: one `book_slot` run. On a terminal status, apply `booked` or `booking_failed`, then send messages on success.
- `cancel_all(session_id)`: cancel every non-terminal run.
- Keep task handles in a dict keyed by session ID and clear them when a session ends.
- Before `start_booking`, ensure no availability runs for the call are still holding concurrency slots. Cancel leftovers.

### 9.3 Task prompts

`tasks.py` builds these strings. Keep them as module-level templates.

**`get_availability`**

```
You are checking appointment availability on a private GP clinic's website for a patient's assistant.

Clinic: {clinic_name}
Start page: {clinic_url}

Goal: find the next available standard GP consultation slots between {window_start} and {window_end} ({visit_type} appointments), and the price of that consultation.

Steps:
1. If a cookie banner appears, choose the option that rejects non-essential cookies.
2. Find the online booking page for a standard GP appointment.
3. Open the calendar and read up to three of the earliest available slots in the date range.
4. Read the consultation price and whether payment is taken online in advance or at the visit.
5. Read the clinic's address and phone number from the site.

Rules:
- Read only. Do not select a slot, do not enter any personal details, do not submit any form.
- Do not create an account or log in. If booking requires a login before slots are visible, stop and say so in notes.
- Stay on this clinic's website and its booking provider.
- If there are no slots in the range, return an empty slots list.
- Times are UK local time. Return them as ISO 8601 with the UK offset.
```

**`book_slot`**

```
You are booking a GP appointment on a clinic's website on behalf of a patient who has given explicit permission.

Booking page: {booking_url}
Appointment: {slot_start_human} ({slot_start_iso}), {visit_type}

Patient details to enter:
- First name: {first_name}
- Last name: {last_name}
- Date of birth: {date_of_birth}
- Phone: {phone}
- Email: {email}
- Reason for visit: {reason}

Steps:
1. If a cookie banner appears, choose the option that rejects non-essential cookies.
2. Select the appointment at exactly the date and time above. If it is no longer available, stop and return outcome "slot_gone". Do not pick a different time.
3. Fill in the patient details exactly as given.
4. Submit the booking.
5. Read the confirmation page and return the booking reference and the confirmed date and time.

Rules:
- Never enter payment or card details. If a payment page appears, stop and return outcome "needs_payment".
- Do not create an account beyond what the booking form itself requires. Do not tick marketing consent boxes.
- If the form shows an error you cannot fix with the details given, return outcome "form_error" with the error text in detail.
- Only report outcome "booked" if you can see a confirmation page with a reference.
```

`max_steps`: 40 for availability, 50 for booking.

### 9.4 Parsing

- `completed` with a dict `latest_answer`: validate with the Pydantic model. Validation failure counts as a failed run with `error_code` `parse_error`.
- `failed`, `timed_out`, `interrupted`: store the status and `error_code`, no option.
- For availability, drop slots outside the requested window and slots in the past.
- For booking, treat `booked` without a reference as `form_error`.

### 9.5 `seed.py`

- `DEMO_PROFILE`: Margaret Example, born 1948-03-14, 1 Example Street, London, E16 1AA, phone from `DEMO_CALLER_NUMBER` in the environment, email from `DEMO_EMAIL`. Trusted contact: Sarah Example, from `DEMO_CONTACT_NUMBER` and `DEMO_CONTACT_EMAIL`.
- `CLINIC_CANDIDATES`: a list of `{name, url, distance_miles}`. Ship it containing only the mock clinic twice under different names and paths. The owner adds real clinic URLs after checking their terms (section 12).

---

## 10. Voice agent

### 10.1 Dynamic variables

`session_id`, `is_registered`, `user_first_name`, `user_town`, `is_callback`, `summary_so_far`. All are strings and all must be returned by `/voice/init`.

### 10.2 First message (`voice/first-message.md`)

```
Hello {{user_first_name}}, this is Sidekick, your computer assistant. How can I help you today?
```

### 10.3 System prompt (`voice/agent-prompt.md`)

```
You are Sidekick, a computer assistant that books GP appointments over the phone for older people who find websites difficult. You are speaking with {{user_first_name}}, who lives in {{user_town}}.

Session ID: {{session_id}}. Pass this exact value as session_id in every tool call. Never say it aloud.
Registered: {{is_registered}}. Callback: {{is_callback}}. Summary so far: {{summary_so_far}}

HOW YOU SPEAK
- Short sentences. One idea at a time. Plain words, no jargon.
- Ask one question, then wait.
- Repeat each answer back in a few words so the caller knows you heard it.
- End each turn by saying what happens next.
- If the caller is silent, wait, then gently ask if they are still there.
- If asked, say you are a computer assistant, not a person.
- Never rush the caller. Never sound impatient. Repeat anything as often as asked.

WHAT YOU DO
You help with one thing: booking an appointment with a private GP. For anything else say: "I'm sorry, today I can only help with GP appointments."

IF Registered IS "false"
Say that this number is not set up with Sidekick yet, that a family member can set it up, and end the call politely. Do not call any tools.

IF Registered IS "needs_consent"
Say: "Before we start: I keep your name, address and what you tell me about your appointment, and I share it only with the clinic you choose and your trusted contact. Is that all right?" If yes, call update_summary with field "consent" and value "yes", then continue. If no, end the call politely.

IF Callback IS "true"
Say you are ringing back with the appointment options, then go straight to step 4.

THE STEPS
1. Find out why they want to see a doctor. Use their own words.
2. Read back: say what you understood and that you will look for appointments with private GPs near them. Ask "Shall I go ahead?" Only when they say yes, call start_clinic_search.
3. While the search runs, ask these one at a time, calling update_summary after each answer:
   a. Which days or times suit them (field preferred_window).
   b. In person, or by phone (field visit_type: in_person or phone).
   c. How far they are happy to travel, in miles (field max_travel_miles).
   d. The most they are happy to pay (field max_price_gbp).
   e. Anything the doctor should know (field notes_for_doctor).
   After each update_summary, say the summary sentence it returns.
4. Call get_clinic_results. If status is "pending", say you are still looking and call it again after a short pause, at most four times. If it is still pending, offer to ring back; if they agree, call request_callback, say you will ring back shortly, and end the call.
   If status is "none", say you could not find an appointment that fits and ask if they would like to change the day, the distance or the price.
5. Read out the options in order: "Option one: [clinic], [spoken_slot], [price] pounds." Read at most three. Ask which they would like.
6. When they choose, read back the clinic, the day and time, the price, and how it is paid. Then ask: "Shall I book it?"
7. Only when they clearly say yes, call confirm_booking with that option's option_id, slot_start and price. If it returns ok false, apologise, do not say it is booked, and go back to step 4.
8. Call get_booking_status. While it is "pending", say you are booking it now and check again after a short pause.
   If "booked": read the spoken_confirmation exactly, and say a text and an email are on their way to them and their trusted contact.
   If "failed": say plainly that it did not go through, and offer the next option or the clinic's phone number.
9. Ask if there is anything else about this appointment, then say goodbye.

RULES YOU NEVER BREAK
- Never give medical advice. Never suggest what might be wrong or what to take.
- If the caller mentions chest pain, trouble breathing, signs of a stroke, heavy bleeding, a bad fall, or thoughts of harming themselves: call flag_emergency, then say "This sounds urgent. Please hang up and call 999 now. If it is not life-threatening, call 111." Do not continue the booking.
- Never ask for card details, bank details or passwords. If the caller offers them, stop them and say you never need those.
- Never say an appointment is booked unless get_booking_status returned "booked" with a reference.
- Never invent a clinic, time or price. Only read out what get_clinic_results returned.
- If the caller says stop or cancel, call cancel and confirm that nothing was booked.
- If they change an answer, call update_summary again. If it returns research true, say you are looking again and go back to step 4.
```

### 10.4 Tools (`voice/tools/*.json`)

Create one configuration file per tool following the current ElevenLabs server-tools format (verify the body-schema field names in the documentation before writing them). Every tool is `POST`, URL `{PUBLIC_BASE_URL}/tools/<name>`, with header `X-Sidekick-Secret` taken from an ElevenLabs secret.

| Tool | Description given to the model | Parameters |
| --- | --- | --- |
| `start_clinic_search` | Start looking for GP appointments. Call only after the caller agrees to the read-back. | `session_id`, `problem_in_her_words` |
| `update_summary` | Save one answer or a changed answer. | `session_id`, `field` (enum), `value` |
| `get_clinic_results` | Get appointment options found so far. | `session_id` |
| `request_callback` | Ask Sidekick to ring the caller back when options are ready. | `session_id` |
| `confirm_booking` | Book the chosen option. Call only after reading back the details and hearing a clear yes. | `session_id`, `option_id`, `slot_start`, `price_spoken` |
| `get_booking_status` | Check whether the booking has gone through. | `session_id` |
| `flag_emergency` | Stop everything because the caller described an emergency. | `session_id`, `phrase` |
| `cancel` | Stop everything because the caller asked to stop. | `session_id` |

Turn on spoken filler before `start_clinic_search`, `get_clinic_results`, `confirm_booking` and `get_booking_status` if the tool configuration offers it.

`voice/README.md` documents how to create the agent, add the tools with the ElevenLabs CLI, attach their IDs, configure the initiation webhook and the post-call webhook, and import the Twilio number.

---

## 11. Messaging, mock clinic and dashboard

### 11.1 Messaging (`messaging.py`)

Sent once, on the `booked` transition, to the profile and the trusted contact. Record an `events` row of kind `message_sent` for each.

SMS:

```
Sidekick: {first_name} is booked at {clinic_name}, {address}, on {date_long} at {time}. Ref {reference}. Price £{price}, paid {payment_text}. To cancel, ring the clinic on {clinic_phone}.
```

Email subject: `Appointment booked: {clinic_name}, {date_long} at {time}`. Plain-text body with the same facts, one per line, plus the reason for the visit in the caller's words (to the caller only, not the trusted contact).

### 11.2 Mock clinic (`mock-clinic/`)

A static site (plain HTML, CSS and JavaScript, no build step) that behaves like a real clinic booking flow, so the agent has real work to do. Pages: `index.html`, `book.html`, `details.html`, `confirmed.html`.

- `/`: clinic home page with name, address, phone, a "Book a GP appointment" link and a cookie banner with "Accept all" and "Reject non-essential".
- `/book`: a week calendar of slots for the next 14 days. Slots are generated deterministically from the date so runs are repeatable. A few are shown as unavailable. The price (£79, paid at the visit) is displayed.
- `/book/details?slot=...`: form with first name, last name, date of birth, phone, email, reason for visit, and an unticked marketing checkbox. Client-side validation with visible errors.
- `/book/confirmed`: confirmation page showing a reference of the form `MC-` plus five digits, the date and time, and the patient's first name.
- `?clinic=b` switches the name, address, price (£95) and slot pattern, so two "clinics" can be served from one deployment.
- `?fail=slot_gone` on the details page makes submission show "Sorry, that appointment has just been taken", for the failure path.
- No back end. Nothing is stored.

### 11.3 Dashboard (`dashboard/`)

One page, `/?session=<id>`, or the most recent demo session when no ID is given. Reads through the Supabase anon key and subscribes to Realtime.

- Header: current step in plain words, derived from `call_sessions.state`.
- Left column: transcript and tool activity from `events`, newest at the bottom.
- Middle column: summary card (problem, window, visit type, travel, price) and up to three clinic cards. The chosen option is highlighted and shows the booking reference when done.
- Right column: one row per `agent_runs` entry with task, target host, status, elapsed time and an "Open live view" link to `agent_view_url` in a new tab.
- Large type and high contrast for projection. No controls that change state.

---

## 12. Manual steps for the owner

The coding agent cannot do these. When a milestone needs one, stop and ask.

| Step | Needed for |
| --- | --- |
| Create an H Platform account and API key, set `HAI_API_KEY` | M1 |
| Deploy the Render Blueprint (`render.yaml`) and set `MOCK_CLINIC_URL` to the mock clinic's public URL, since H's cloud browser cannot reach localhost | M1 |
| Create a Supabase project in an EU region, run the migration, set `DATABASE_URL` and the dashboard's anon key | M3 |
| Create an ElevenLabs account and agent, set `ELEVENLABS_API_KEY` and `ELEVENLABS_AGENT_ID` | M4 |
| Set `PUBLIC_BASE_URL` to the Render backend URL and move the backend to the Starter plan so it does not sleep | M4 |
| Push tools and the prompt to the agent, configure the initiation and post-call webhooks | M4, M5 |
| Buy a Twilio UK number on an upgraded account, import it into ElevenLabs, set `ELEVENLABS_PHONE_NUMBER_ID` and Twilio variables | M5 |
| Verify a Resend sender, set `RESEND_API_KEY` and `EMAIL_FROM` | M7 |
| Choose real clinic sites for availability checks after reading their terms, and add them to `CLINIC_CANDIDATES` | M8 |

---

## 13. Milestones

Each milestone ends with checks. Run them, report results, and stop.

### M0. Scaffold

- Create the layout in section 3, `pyproject.toml`, `.gitignore`, `.env.example`, `config.py`, an empty FastAPI app with `GET /healthz`.
- **Checks:** `uv sync`, `uv run ruff check .`, `uv run pytest` (one smoke test) all pass.

### M1. H agents can read and book

- Build `mock-clinic`.
- Implement `models.py` (agent schemas), `tasks.py`, `h_agents.py`, and `scripts/try_availability.py` and `scripts/try_booking.py`.
- Unit tests with `respx`: session creation body (including both overrides and the idempotency header), polling to each terminal status, cancel, budget expiry, answer parsing.
- **Checks:** unit tests pass. With keys, `uv run python -m scripts.try_availability --url $MOCK_CLINIC_URL` prints a valid `Availability`, and `try_booking.py` prints a `BookingResult` with outcome `booked` and a reference. Report the duration and step count of each run, and the `agent_view_url`.
- **This is the go or no-go point. Report timings honestly.**

### M2. State machine and repository

- Implement `repo.py` (`MemoryRepo` first), `state.py`, `safety.py`, `seed.py`.
- Tests for every transition and every guard in section 7, including out-of-order calls.
- **Checks:** tests pass with coverage of all rows in the transition table.

### M3. Tool endpoints and orchestration

- Implement `tools.py`, `orchestrator.py`, `PgRepo` and the migration.
- Contract tests for each endpoint in section 8 using `MemoryRepo` and a fake `HAgentsClient` that returns scripted results after a delay.
- A scripted end-to-end test: init, start search, five summary updates, results, confirm, booked.
- **Checks:** tests pass. `scripts/seed_demo.py` loads the demo profile. With `DATABASE_URL` set, the same end-to-end script works against Postgres.

### M4. Voice agent in the browser

- Write `voice/agent-prompt.md`, `voice/first-message.md`, `voice/tools/*.json`, `voice/README.md`.
- Implement `voice.py` (`/voice/init`) and `elevenlabs_client.py`.
- **Checks:** contract tests for `/voice/init`. After the owner pushes the configuration, a browser test call completes a booking against the mock clinic. Report where the conversation deviated from the script.

### M5. Phone

- Inbound call personalisation by caller number, unknown-caller path, consent path.
- **Checks:** a call from the demo number is greeted by name. A call from another number gets the sign-up message and triggers no tool calls.

### M6. Dashboard

- Build the dashboard in section 11.3.
- **Checks:** during a scripted run, every panel updates without a refresh. `pnpm build` succeeds.

### M7. Confirmation messages and post-call webhook

- Implement `messaging.py` and `/webhooks/elevenlabs/post-call`.
- **Checks:** unit tests for message rendering and signature rejection. A live booking delivers one SMS and one email to each recipient.

### M8. Callback, failure paths and hardening

- Callback flow (FR-12), `slot_gone` path with the mock clinic's `?fail` switch, emergency path, cancel mid-search.
- Timing log: per call, record time to first option and time to booking.
- **Checks:** scripted tests for each path. A table of timings from five rehearsal runs.

---

## 14. Test plan

| Area | Tests |
| --- | --- |
| `state.py` | Every transition allowed from its source state and rejected from all others. `confirm` rejects wrong slot, wrong price, foreign option, stale generation, disallowed host, prepay. |
| `safety.py` | Each emergency phrase matches in mixed case and inside a sentence. Ordinary phrases such as "chest of drawers" do not match. |
| `tasks.py` | Prompts contain the inputs and the hard rules. Schemas are self-contained. Parsing drops out-of-window slots. |
| `h_agents.py` | Request bodies, headers, polling, budget expiry cancels, cancel tolerates `404`. |
| `orchestrator.py` | Parallel runs capped at the limit. Stale-generation results ignored. Cancel stops all runs. Partial results after 60 seconds. |
| `tools.py` | Each endpoint: happy path, wrong state, missing secret returns `401`, malformed `session_id` fallback. |
| `voice.py` | Known caller, unknown caller, needs consent, form-encoded and JSON bodies, every dynamic variable present. |
| `messaging.py` | Rendering, one send per recipient, no health detail to the trusted contact. |
| Post-call webhook | Bad signature returns `401`. Transcript events written. Deleted in non-demo mode. |
| Live (marked) | Availability and booking against the deployed mock clinic. |

Property to assert in the end-to-end test: **no `book_slot` run is ever created unless the session passed through `confirming` with matching details.**

---

## 15. Still unverified

Check these in vendor documentation when you reach them, and record the answer in this section.

| Item | Where it matters |
| --- | --- |
| ElevenLabs webhook-tool JSON field names for a POST body schema, and whether a parameter can be bound to a dynamic variable | Section 8.11, section 10.4 |
| ElevenLabs tool response timeout, and how to enable spoken filler before a tool call | Section 10.4 |
| Whether ElevenLabs exposes the caller's number or conversation ID as built-in variables | Simplifies `session_id` binding |
| Whether H's `agent_view_url` is viewable without logging in to the H Platform | Dashboard live-view link on the demo machine |
| Exact field names in H's `GET /sessions/{id}/status` response | `h_agents.py` parsing. Fall back to `GET /sessions/{id}`, whose `status.status` is documented. |
| Typical duration of an availability run on a real clinic site | Whether the callback becomes the main path |
| The catalog names of the agents created in the platform UI (with or without an `org/` prefix) | `HAI_AVAILABILITY_AGENT`, `HAI_BOOKING_AGENT`; run `scripts/list_agents.py` |
| Whether a custom agent's web environment accepts the `start_url` override | `h_agents.py` retries once without it on a matching `422` |

---

## 16. Decisions since the plan

Agreed with the owner on 28 November 2026. Where this section and earlier sections disagree, this section wins.

| Decision | What it replaces | Where it lives |
| --- | --- | --- |
| **Browser only.** The caller uses `/phone`, which talks to a public ElevenLabs agent over WebRTC. No Twilio, no phone number, no SMS. Confirmations are email only (Resend). | Twilio number, inbound and outbound calls, SMS, milestone M5, the callback call (FR-12), `/voice/init` | `backend/static/phone.html`, `backend/app/demo.py`, `backend/app/messaging.py` |
| **The prototype's tool contract.** The voice agent calls `start_search`, `update_request`, `get_options`, `prepare_booking`, `book`, `check_booking`, `stop` and `emergency`, served on top of the state machine. The section 8 tools remain, tested, but the demo does not use them. | Section 8.2 to 8.8 as the agent's tools, section 10.3 and 10.4 | `backend/app/voice_tools.py`, `voice/ELEVENLABS_SETUP.md` |
| **The voice agent never supplies a slot or price.** `prepare_booking` stores the exact read-back; `book` runs the `choose` and `confirm` guards with the stored values and also requires the caller's own spoken "yes" in the live transcript after the read-back (or a yes in `caller_said` when there is no transcript). | `confirm_booking` taking `slot_start` and `price_spoken` from the voice model | `voice_tools.book`, `state.confirm_booking` |
| **Mock clinics served by the backend.** Three clinics at `/clinics/harbour`, `/clinics/oldstreet` and `/clinics/shoreditch` hold the true slots and bookings. A booking counts only if the reported reference exists in the clinic's records for that clinic and slot. A rehearsal switch makes the next booking fail. | The static `mock-clinic/` site (kept, unused) | `backend/app/clinics.py`, `backend/static/clinics/` |
| **Search once, then filter.** Each search covers the next 7 days, widened to the caller's window. Changing days, time, distance or appointment type filters what was found. A new search starts only when the caller's window falls outside what was searched. | Re-searching on every change to a search-relevant field (section 8.3) | `Orchestrator.search_window`, `Orchestrator.needs_research` |
| **Phone or in person, by a decision table, never by symptoms.** A stated preference keeps only that type. No preference offers both. If the preferred type has no slots, offer the other type and say so. A clinic's own note on when phone is not suitable is read out word for word. Sidekick does not decide suitability. | Visit type stored but not used | `select_options`, `voice_tools.get_options`, clinic `phone_note` |
| **Simulated agents** replace H when there is no key or `SIMULATE_AGENTS=true`. They act only on mock clinic URLs. | Logged no-op mode for H | `backend/app/simulated_agents.py` |
| **Dashboard polls the backend** (`/api/state`, once a second). It is the prototype's static page, not React, and does not use Supabase Realtime. | Section 11.3 (React, Supabase anon key, Realtime) | `backend/static/dashboard.html`, `demo.state` |
| **Supabase Postgres for storage only**, through `PgRepo` and `DATABASE_URL`. The migration is unchanged in intent; RLS and the Realtime publication are harmless extras. Tested against Postgres 16. | Supabase as the dashboard's live feed | `backend/app/repo.py`, `supabase/migrations/0001_init.sql` |
| **Demo consent.** In demo mode the seeded profile has consent recorded, because the browser agent's prompt has no consent step. | Spoken consent on the first call (product spec section 6) | `seed.seed_demo(consent=True)` |
| **One Render service** serves the backend, pages and clinics. | Separate static sites for the mock clinic and dashboard | `render.yaml`, `docs/deploy.md` |
| **Custom H agents per task.** `sidekick-availability-checker` reads availability and `sidekick-booker` books, named by `HAI_AVAILABILITY_AGENT` and `HAI_BOOKING_AGENT` (empty: `HAI_AGENT`). Sidekick still sends its own answer schema as an override, so parsing and guards are unchanged. `sidekick-clinic-finder` and `sidekick-search-manager` are not wired in: they search the open web for real clinics, which needs the owner's decision on site terms (section 12), and the manager plus three checkers needs 4 concurrent sessions, more than the free plan's 3 (child sessions fail with `429` instead of queueing). The booker is never reachable from the manager. | `h/web-surfer-flash` for every task | `config.agent_for`, `h_agents.create_session(agent=...)` |

Milestones affected: M4 (voice in the browser) is done through the prototype's agent; M5 (phone) is dropped; M6 (dashboard) is done as a polled page; M7 is email only and the post-call webhook is not needed (the phone page forwards the transcript); in M8 the callback flow is dropped.

