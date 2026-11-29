# SDU Help Desk Bot — Render Migration

Port of the buda.im SDU Help Desk bot to a self-hosted Telegram webhook on Render, with Render Postgres for persistence and NVIDIA Nemotron 3.5 Lightning as the LLM.

## What was migrated
From your buda.im backup (`sprint5-unfinished-sdu-helpdesk-backup.tar.gz`):
- `knowledge_base/` — official SDU grounding docs (tuition, registration, dormitory, transcripts, campus_services, 32 academic regulations)
- `documents/` — US-04 dispatch manifest + `SDU_map.jpg`
- Behavioral rules from `SOUL.md` (no asterisks, double line breaks, no `#` headings, strict grounding, Kazakh/Russian/English, escalation chain)

## Prerequisites
1. **Telegram Bot Token** — talk to @BotFather, create a bot, copy the token.
2. **Render account** — create a web service + Postgres database.
3. **NVIDIA API key** — https://integrate.api.nvidia.com (Nemotron 3.5 Lightning 30B).

## Local setup
```bash
cd INF451\sdu-helpdesk-render
cp .env.example .env
# edit .env with your BOT_TOKEN, NVIDIA_API_KEY, DATABASE_URL, STAFF_GROUP_CHAT_ID, and optional ADMIN_TOKEN
pip install -r requirements.txt
uvicorn main:app --host 0.0.0.0 --port 8000
```

## Deploy to Render
Option A — Manual (recommended, API is limited for DB creation):
- Create a Postgres database in Render dashboard (Starter plan, free) — copy connection string → `DATABASE_URL`
- Create a Web Service → connect GitHub repo `tanakes/INF451-SDU-HelpDesk`
  - Build command: `pip install -r requirements.txt`
  - Start command: `uvicorn main:app --host 0.0.0.0 --port $PORT`
- Add env vars: `BOT_TOKEN`, `NVIDIA_API_KEY`, `DATABASE_URL`, `STAFF_GROUP_CHAT_ID` (your private staff group)
- Optional: `WEBHOOK_SECRET`, `ADMIN_TOKEN` (protects `/debug`, `/test_send`, `/check_deadlines`; falls back to `WEBHOOK_SECRET`)

Option B — Render Blueprint:
- Push this folder to GitHub
- In Render: "Blueprint" → connect repo → it reads `render.yaml`
- Set `BOT_TOKEN`, `NVIDIA_API_KEY`, `DATABASE_URL`, `WEBHOOK_SECRET`, `STAFF_GROUP_CHAT_ID`, and optionally `ADMIN_TOKEN` as env vars

## Set the Telegram webhook
The app sets the webhook on startup from `RENDER_EXTERNAL_URL`. To set it manually:
```bash
curl -X POST "https://api.telegram.org/bot<BOT_TOKEN>/setWebhook" \
     -H "Content-Type: application/json" \
     -d '{"url":"https://your-app.onrender.com/webhook","allowed_updates":["message"]}'
```
Add `"secret_token":"<WEBHOOK_SECRET>"` to the JSON body when `WEBHOOK_SECRET` is configured.

## Free-tier caveat (Render)
Render's free web service spins down after ~15 min inactivity. The first Telegram message after a spin-down may be delayed ~20–40 s (cold start). Options:
- Pay $7/mo for a "Starter" web service (no spin-down)
- Or ping `GET /` every 10 minutes (keeps it awake)

## Env vars
| Var | Required | Description |
|---|---|---|
| `BOT_TOKEN` | yes | From @BotFather |
| `NVIDIA_API_KEY` | yes | From https://integrate.api.nvidia.com |
| `DATABASE_URL` | yes | Render Postgres connection string |
| `WEBHOOK_SECRET` | no | Secret token Telegram sends for webhook verification |
| `ADMIN_TOKEN` | no | Shared secret for admin-only HTTP endpoints; falls back to `WEBHOOK_SECRET` |
| `STAFF_GROUP_CHAT_ID` | yes for staff commands | Authorized private staff group; advisor commands are rejected in DMs |
| `PORT` | no | Set by Render automatically |

## Commands

All Telegram command names use underscores. Hyphenated spellings such as `/deadline-add` are rejected.

Command menus are scoped: public commands are registered globally, and the full list is registered for the authorized staff group. `/reset_deadlines` therefore appears in the staff group's Telegram command menu.

Public:

- `/start`, `/menu`, `/help`, `/profile`, `/advisor`, `/rate`, `/my_deadlines`, `/new`

Staff group only:

- `/tickets`, `/resolve`, `/ratings`, `/stats`
- `/kb_add`, `/kb_edit`, `/kb_list`, `/kb_read`, `/kb_remove`
- `/deadline_add`, `/deadline_list`, `/deadline_remove`, `/set_timezone`, `/reset_deadlines`

`/deadline_add <title> | <YYYY-MM-DD [HH:MM]> | [description]` schedules a reminder. Times are entered in the configured timezone; a date-only value means `23:59` local. An explicit `YYYY-MM-DDTHH:MM:SSZ` value is always UTC. Deadlines are stored in UTC and displayed in the configured timezone in `/deadline_list`, `/my_deadlines`, and reminders. Deadlines due within the next 24 hours are dispatched once to known student chats; the staff group is excluded.

Default reminders are seeded from the student timetable on https://sdu.edu.kz/en/academic-calendar/ at startup and refreshed when the published calendar changes. Only future events are imported; staff-only calendar tables are skipped. Single-day events get one reminder at `23:59` local. Interval events get two reminders: `Starts` at `09:00` local on the first date and `Ends` at `23:59` local on the last date. `academic_calendar_defaults.json` is a bundled fallback for outages. Calendar rows are marked `academic_calendar` so refreshes never overwrite advisor-added deadlines. `/reset_deadlines` asks for confirmation, then removes **all** deadlines, restarts IDs at `#1`, and reloads the calendar defaults in reminder-date order; send `/reset_deadlines confirm` to proceed. `/deadline_list` and `/my_deadlines` use compact cards sorted by ID/reminder date, 10 per page. The reply footer gives the next command, e.g. `/my_deadlines 2`.

The default timezone is `+05:00` (Kazakhstan). Staff can change it in the authorized group with `/set_timezone +05:00`, `/set_timezone UTC`, or an IANA name such as `/set_timezone Asia/Almaty`. `/set_timezone` with no argument shows the current setting.

`/summary` is deprecated; use `/stats` for the full report.

Admin-only HTTP endpoints require header `x-admin-token`: `/debug`, `/test_send`, `/check_deadlines`. Without `ADMIN_TOKEN` or `WEBHOOK_SECRET` they return 503.
