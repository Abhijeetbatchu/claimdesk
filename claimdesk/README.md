# ClaimDesk

**Snap receipts to Claude. Approve them here.**
Expense-claims inbox + approval desk for small teams in India. Claude (on the customer's own plan) reads receipts and files claims over MCP. ClaimDesk stores them, flags policy breaks with plain rules, and lets managers edit / approve / reject / mark paid / export CSV.

**There is no AI inside this app.** No AI SDK, no API key, no model call anywhere (`grep -i "openai\|anthropic\|api_key" app.py` returns nothing). Cost per customer is just hosting.

## What Claude can do (MCP tools)
| Tool | Purpose |
|---|---|
| `get_workspace_info` | Categories, limits, GSTIN rule, dashboard link |
| `add_claim` / `add_claims` | File one or many claims from receipts |
| `list_claims` | Filter by status / employee |
| `update_claim` | Fix a *pending* claim (e.g. misread amount) |
| `get_summary` | Totals by status and category, flagged count |

Claude **cannot approve or reject**. That is human-only, in the dashboard.

## Deploy in about 10 minutes (Render)
1. Push this folder to a new GitHub repo.
2. render.com → New → Blueprint → pick the repo (uses `render.yaml`, Docker, 1 GB disk for SQLite).
3. When it is live you get `https://claimdesk-xxxx.onrender.com`. Open `/healthz` to confirm.
4. Open `/w/demo` for the pre-seeded **demo workspace** (no login needed).

Notes
- A free-tier instance sleeps when idle (first hit can take ~50 s) and has no persistent disk. For submission use the `starter` plan for a day, or ping `/healthz` every 5 min with UptimeRobot. Fly.io or Railway also work with the same Dockerfile and a volume on `/data`.
- Run locally: `pip install -r requirements.txt && uvicorn app:app --port 8000`.

## Connect to Claude
Each workspace has its own private MCP link: `https://YOUR-APP/mcp/<workspace-key>`
(shown at the top of the workspace dashboard; for the demo it is `https://YOUR-APP/mcp/demo`).

1. Claude → **Settings → Connectors → Add custom connector**.
2. Name: `ClaimDesk`. URL: the MCP link. Save.
3. In a new chat enable the connector, attach receipt photos, and type:
   *"File these as expense claims for Abhijeet. It was the Hyderabad client trip last week."*
4. Refresh the dashboard. The claims are there, with flags. Edit one, approve one, export CSV.

## For reviewers: test login
No login needed. Access is by private workspace link (`/w/demo`, and `/mcp/demo`). The demo workspace is shared and pre-filled.

## Policy rules (all deterministic, no AI)
Over category limit · possible duplicate (same merchant + date + amount) · no GSTIN on bills at or above threshold · foreign currency · older than 60 days · future-dated. Limits are editable per workspace.

## Known limits of v1 (honest list)
Workspace link is a bearer secret (next: OAuth + per-user logins and roles); one approver level; no receipt image storage yet; SQLite (move to Postgres past ~1,000 teams).
