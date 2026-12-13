"""ClaimDesk - expense claims inbox + approval desk for small teams.

Claude (the customer's own plan) reads receipts and files claims into this app over MCP.
This app has NO AI inside: it stores, validates with plain rules, flags policy breaks,
lets humans edit / approve / reject / export, and stays live after the chat ends.
"""
import contextvars
import csv
import datetime as dt
import io
import json
import os
import secrets
import sqlite3
from contextlib import asynccontextmanager, contextmanager
from typing import Any

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from jinja2 import DictLoader, Environment, select_autoescape
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings

DATA_DIR = os.environ.get("DATA_DIR", os.path.join(os.path.dirname(__file__), "data"))
os.makedirs(DATA_DIR, exist_ok=True)
DB_PATH = os.path.join(DATA_DIR, "claimdesk.db")

STATUSES = ["pending", "approved", "rejected", "paid"]
DEFAULT_POLICY = {
    "currency": "INR",
    "gstin_threshold": 5000,
    "stale_days": 60,
    "limits": {
        "Meals": 1500,
        "Travel": 15000,
        "Accommodation": 8000,
        "Transport": 3000,
        "Software": 10000,
        "Office Supplies": 5000,
        "Client Entertainment": 5000,
        "Other": 5000,
    },
}

# --------------------------------------------------------------------------- db


@contextmanager
def db():
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    try:
        yield con
        con.commit()
    finally:
        con.close()


def now() -> str:
    return dt.datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")


def init_db():
    with db() as con:
        con.executescript(
            """
            CREATE TABLE IF NOT EXISTS workspaces(
              key TEXT PRIMARY KEY, name TEXT NOT NULL, policy TEXT NOT NULL, created_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS claims(
              id INTEGER PRIMARY KEY AUTOINCREMENT, ws TEXT NOT NULL, employee TEXT NOT NULL,
              merchant TEXT NOT NULL, date TEXT NOT NULL, amount REAL NOT NULL,
              currency TEXT NOT NULL DEFAULT 'INR', category TEXT NOT NULL,
              gst_amount REAL NOT NULL DEFAULT 0, gstin TEXT NOT NULL DEFAULT '',
              notes TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'pending',
              reviewer_note TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT 'claude',
              created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS idx_claims_ws ON claims(ws);
            """
        )
        if not con.execute("SELECT 1 FROM workspaces WHERE key='demo'").fetchone():
            con.execute(
                "INSERT INTO workspaces VALUES('demo','Acme Demo Team',?,?)",
                (json.dumps(DEFAULT_POLICY), now()),
            )
            today = dt.date.today()
            seed = [
                ("Priya Sharma", "Taj Vivanta, Hyderabad", -9, 7420, "Accommodation", 890.4, "36AABCT1234F1Z5", "Client visit, 1 night", "approved"),
                ("Rahul Verma", "Ola Cabs", -6, 640, "Transport", 0, "", "Airport drop", "pending"),
                ("Priya Sharma", "Barbeque Nation", -5, 2890, "Meals", 144.5, "", "Team lunch", "pending"),
                ("Anil Kumar", "Figma Inc", -12, 12400, "Software", 0, "", "Annual seat", "pending"),
                ("Rahul Verma", "Ola Cabs", -6, 640, "Transport", 0, "", "Airport drop", "pending"),
                ("Meera Iyer", "IndiGo Airlines", -20, 8350, "Travel", 397.6, "29AAACI2726E1ZP", "BLR-HYD", "paid"),
            ]
            for emp, m, off, amt, cat, gst, gstin, note, st in seed:
                d = (today + dt.timedelta(days=off)).isoformat()
                con.execute(
                    "INSERT INTO claims(ws,employee,merchant,date,amount,currency,category,gst_amount,gstin,notes,status,source,created_at,updated_at)"
                    " VALUES('demo',?,?,?,?,'INR',?,?,?,?,?,'seed',?,?)",
                    (emp, m, d, amt, cat, gst, gstin, note, st, now(), now()),
                )


def get_ws(key: str):
    with db() as con:
        r = con.execute("SELECT * FROM workspaces WHERE key=?", (key,)).fetchone()
    if not r:
        return None
    ws = dict(r)
    ws["policy"] = json.loads(ws["policy"])
    return ws


def create_ws(name: str) -> str:
    key = secrets.token_urlsafe(12)
    with db() as con:
        con.execute(
            "INSERT INTO workspaces VALUES(?,?,?,?)",
            (key, name.strip()[:80] or "My Team", json.dumps(DEFAULT_POLICY), now()),
        )
    return key


# ------------------------------------------------------------------- business rules


def inr(x: float) -> str:
    s = f"{abs(x):.2f}"
    whole, frac = s.split(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        whole = ",".join(parts + [tail])
    return ("-" if x < 0 else "") + f"{whole}.{frac}"


def money(x: float, cur: str = "INR") -> str:
    return ("₹" if cur == "INR" else cur + " ") + inr(x)


def parse_date(s: str) -> str:
    try:
        return dt.date.fromisoformat(str(s).strip()[:10]).isoformat()
    except Exception:
        raise ValueError("date must be YYYY-MM-DD")


def norm_category(cat: str, policy: dict) -> str:
    for c in policy["limits"]:
        if c.lower() == str(cat).strip().lower():
            return c
    return "Other"


def flags_for(rows: list[dict], policy: dict) -> None:
    """Plain deterministic policy rules. Adds r['flags'] (list of strings) to every row."""
    seen: dict[tuple, int] = {}
    today = dt.date.today()
    for r in sorted(rows, key=lambda x: x["id"]):
        f = []
        if r["currency"] == policy["currency"]:
            lim = policy["limits"].get(r["category"])
            if lim and r["amount"] > lim:
                f.append(f"Over {r['category']} limit ({money(lim)})")
            if r["amount"] >= policy["gstin_threshold"] and not r["gstin"]:
                f.append("No GSTIN on high-value bill")
        else:
            f.append(f"Foreign currency ({r['currency']})")
        k = (r["merchant"].lower(), r["date"], round(r["amount"], 2))
        if k in seen:
            f.append(f"Possible duplicate of #{seen[k]}")
        else:
            seen[k] = r["id"]
        d = dt.date.fromisoformat(r["date"])
        if d > today:
            f.append("Future-dated")
        elif (today - d).days > policy["stale_days"]:
            f.append(f"Older than {policy['stale_days']} days")
        r["flags"] = f


def load_claims(key: str, status: str = "", employee: str = "") -> list[dict]:
    ws = get_ws(key)
    with db() as con:
        rows = [dict(r) for r in con.execute("SELECT * FROM claims WHERE ws=? ORDER BY id DESC", (key,))]
    flags_for(rows, ws["policy"])
    if status:
        rows = [r for r in rows if r["status"] == status]
    if employee:
        rows = [r for r in rows if employee.lower() in r["employee"].lower()]
    return rows


def summary(key: str) -> dict:
    rows = load_claims(key)
    out: dict[str, Any] = {"by_status": {}, "by_category": {}, "flagged": 0}
    for s in STATUSES:
        sel = [r for r in rows if r["status"] == s and r["currency"] == "INR"]
        out["by_status"][s] = {"count": len([r for r in rows if r["status"] == s]), "amount_inr": round(sum(r["amount"] for r in sel), 2)}
    for r in rows:
        if r["status"] != "rejected" and r["currency"] == "INR":
            out["by_category"][r["category"]] = round(out["by_category"].get(r["category"], 0) + r["amount"], 2)
        if r["flags"] and r["status"] == "pending":
            out["flagged"] += 1
    return out


def clean_claim(data: dict, policy: dict) -> dict:
    employee = str(data.get("employee", "")).strip()
    merchant = str(data.get("merchant", "")).strip()
    if not employee:
        raise ValueError("employee is required")
    if not merchant:
        raise ValueError("merchant is required")
    try:
        amount = round(float(data.get("amount")), 2)
    except Exception:
        raise ValueError("amount must be a number")
    if amount <= 0:
        raise ValueError("amount must be greater than 0")
    try:
        gst = round(float(data.get("gst_amount") or 0), 2)
    except Exception:
        raise ValueError("gst_amount must be a number")
    cur = (str(data.get("currency") or policy["currency"]).strip().upper())[:3]
    return {
        "employee": employee[:80],
        "merchant": merchant[:120],
        "date": parse_date(data.get("date")),
        "amount": amount,
        "currency": cur,
        "category": norm_category(data.get("category", "Other"), policy),
        "gst_amount": max(gst, 0),
        "gstin": str(data.get("gstin") or "").strip().upper()[:15],
        "notes": str(data.get("notes") or "").strip()[:500],
    }


def insert_claim(key: str, data: dict, source: str) -> int:
    ws = get_ws(key)
    c = clean_claim(data, ws["policy"])
    with db() as con:
        cur = con.execute(
            "INSERT INTO claims(ws,employee,merchant,date,amount,currency,category,gst_amount,gstin,notes,source,created_at,updated_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (key, c["employee"], c["merchant"], c["date"], c["amount"], c["currency"], c["category"],
             c["gst_amount"], c["gstin"], c["notes"], source, now(), now()),
        )
        return cur.lastrowid


# ------------------------------------------------------------------------- MCP

_ctx: contextvars.ContextVar = contextvars.ContextVar("ws_ctx", default=None)

mcp = FastMCP(
    "ClaimDesk",
    instructions=(
        "ClaimDesk is an expense-claims desk. You read receipts/bills/invoices (images, PDFs, pasted text) and "
        "file them as claims with add_claim / add_claims. Extract: employee, merchant, date (YYYY-MM-DD), total amount, "
        "category, GST amount and GSTIN if printed. Call get_workspace_info first to see valid categories and policy limits. "
        "You can NOT approve or reject: humans do that in the ClaimDesk dashboard. After filing, tell the user the dashboard link "
        "and mention any policy flags returned."
    ),
    stateless_http=True,
    json_response=True,
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)


def _ws_or_fail():
    ctx = _ctx.get()
    if not ctx:
        raise ValueError("No workspace in connection URL")
    key, base = ctx
    ws = get_ws(key)
    if not ws:
        raise ValueError("Unknown workspace")
    return key, base, ws


def _public(r: dict, base: str, key: str) -> dict:
    return {
        "id": r["id"], "employee": r["employee"], "merchant": r["merchant"], "date": r["date"],
        "amount": r["amount"], "currency": r["currency"], "category": r["category"],
        "gst_amount": r["gst_amount"], "gstin": r["gstin"], "notes": r["notes"],
        "status": r["status"], "reviewer_note": r["reviewer_note"], "flags": r["flags"],
        "edit_link": f"{base}/w/{key}/claims/{r['id']}",
    }


@mcp.tool()
def get_workspace_info() -> dict:
    """Call this first. Returns the workspace name, default currency, valid expense categories with their
    per-claim limits, the GSTIN threshold, and the dashboard link where humans review claims."""
    key, base, ws = _ws_or_fail()
    p = ws["policy"]
    return {
        "workspace": ws["name"], "currency": p["currency"], "categories_and_limits": p["limits"],
        "gstin_required_above": p["gstin_threshold"], "dashboard": f"{base}/w/{key}",
    }


@mcp.tool()
def add_claim(employee: str, merchant: str, date: str, amount: float, category: str,
              currency: str = "INR", gst_amount: float = 0, gstin: str = "", notes: str = "") -> dict:
    """File ONE expense claim read from a receipt. date is YYYY-MM-DD. amount is the grand total paid.
    category should be one of the workspace categories (unknown ones become 'Other'). gst_amount and gstin only if printed
    on the bill. Returns the claim id, any policy flags, and a link for a human to review/edit it."""
    key, base, _ = _ws_or_fail()
    try:
        cid = insert_claim(key, dict(employee=employee, merchant=merchant, date=date, amount=amount, category=category,
                                      currency=currency, gst_amount=gst_amount, gstin=gstin, notes=notes), "claude")
    except ValueError as e:
        return {"error": str(e)}
    row = next(r for r in load_claims(key) if r["id"] == cid)
    return {"filed": _public(row, base, key), "dashboard": f"{base}/w/{key}"}


@mcp.tool()
def add_claims(claims: list[dict[str, Any]]) -> dict:
    """File MANY claims at once (e.g. a whole trip's receipts). Each item needs: employee, merchant, date (YYYY-MM-DD),
    amount, category; optional: currency, gst_amount, gstin, notes. Items that fail validation are reported, others are filed."""
    key, base, _ = _ws_or_fail()
    ids, errors = [], []
    for i, c in enumerate(claims[:100]):
        try:
            ids.append(insert_claim(key, c, "claude"))
        except ValueError as e:
            errors.append({"item": i, "error": str(e)})
    rows = [r for r in load_claims(key) if r["id"] in ids]
    return {"filed": [_public(r, base, key) for r in sorted(rows, key=lambda x: x["id"])],
            "errors": errors, "dashboard": f"{base}/w/{key}"}


@mcp.tool()
def list_claims(status: str = "", employee: str = "", limit: int = 50) -> dict:
    """List claims, newest first. Optional filters: status (pending/approved/rejected/paid) and employee name (partial match)."""
    key, base, _ = _ws_or_fail()
    rows = load_claims(key, status.strip().lower(), employee.strip())[: max(1, min(limit, 200))]
    return {"count": len(rows), "claims": [_public(r, base, key) for r in rows]}


@mcp.tool()
def update_claim(claim_id: int, merchant: str = "", date: str = "", amount: float = 0, category: str = "",
                 gst_amount: float = -1, gstin: str = "", notes: str = "") -> dict:
    """Correct a PENDING claim (e.g. the user says the amount was misread). Only pass fields to change.
    Approved/rejected/paid claims are locked and can only be changed by a human in the dashboard."""
    key, base, ws = _ws_or_fail()
    with db() as con:
        r = con.execute("SELECT * FROM claims WHERE id=? AND ws=?", (claim_id, key)).fetchone()
    if not r:
        return {"error": "claim not found"}
    if r["status"] != "pending":
        return {"error": f"claim is {r['status']}; only a human can change it in the dashboard"}
    d = dict(r)
    for k, v in dict(merchant=merchant, date=date, amount=amount, category=category, gstin=gstin, notes=notes).items():
        if v not in ("", 0):
            d[k] = v
    if gst_amount >= 0:
        d["gst_amount"] = gst_amount
    try:
        c = clean_claim(d, ws["policy"])
    except ValueError as e:
        return {"error": str(e)}
    with db() as con:
        con.execute(
            "UPDATE claims SET merchant=?,date=?,amount=?,category=?,gst_amount=?,gstin=?,notes=?,updated_at=? WHERE id=?",
            (c["merchant"], c["date"], c["amount"], c["category"], c["gst_amount"], c["gstin"], c["notes"], now(), claim_id),
        )
    row = next(x for x in load_claims(key) if x["id"] == claim_id)
    return {"updated": _public(row, base, key)}


@mcp.tool()
def get_summary() -> dict:
    """Totals by status and by category (INR), plus how many pending claims carry policy flags. Good for 'how are we doing this month?'."""
    key, base, _ = _ws_or_fail()
    s = summary(key)
    s["dashboard"] = f"{base}/w/{key}"
    return s


mcp_app = mcp.streamable_http_app()

# ------------------------------------------------------------------------- web

CSS = """
:root{--ink:#14142b;--mut:#6b6b83;--line:#e7e7f0;--bg:#f6f6fb;--acc:#4b4bff;--ok:#12805c;--bad:#c9304a;--warn:#b25e09}
*{box-sizing:border-box}body{margin:0;font:15px/1.5 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;color:var(--ink);background:var(--bg)}
a{color:var(--acc);text-decoration:none}a:hover{text-decoration:underline}
.wrap{max-width:1080px;margin:0 auto;padding:20px 16px 60px}
header.top{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-bottom:18px}
.logo{font-weight:800;font-size:20px;letter-spacing:-.3px}.logo b{color:var(--acc)}
.card{background:#fff;border:1px solid var(--line);border-radius:14px;padding:16px;margin-bottom:16px}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin-bottom:16px}
.stat{background:#fff;border:1px solid var(--line);border-radius:14px;padding:14px}.stat .n{font-size:22px;font-weight:700}.stat .l{color:var(--mut);font-size:13px}
table{width:100%;border-collapse:collapse}th,td{text-align:left;padding:9px 8px;border-bottom:1px solid var(--line);vertical-align:top;font-size:14px}
th{color:var(--mut);font-weight:600;font-size:12px;text-transform:uppercase;letter-spacing:.04em}
.tw{overflow-x:auto}.r{text-align:right;white-space:nowrap}
.pill{display:inline-block;padding:2px 9px;border-radius:99px;font-size:12px;font-weight:600;background:#eee;color:#444}
.pill.pending{background:#fff3dc;color:var(--warn)}.pill.approved{background:#dcf5ea;color:var(--ok)}.pill.rejected{background:#fde4e8;color:var(--bad)}.pill.paid{background:#e3e6ff;color:var(--acc)}
.flag{display:block;color:var(--warn);font-size:12px}
.tabs a{display:inline-block;padding:6px 12px;border-radius:99px;margin-right:6px;color:var(--mut);font-weight:600}.tabs a.on{background:var(--ink);color:#fff;text-decoration:none}
button,.btn{font:inherit;font-weight:600;border:1px solid var(--line);background:#fff;border-radius:9px;padding:6px 11px;cursor:pointer;color:var(--ink)}
button.p,.btn.p{background:var(--acc);border-color:var(--acc);color:#fff}button.ok{color:var(--ok)}button.no{color:var(--bad)}
form.inline{display:inline}
input,select,textarea{font:inherit;padding:8px 10px;border:1px solid var(--line);border-radius:9px;width:100%;background:#fff}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:10px}label{font-size:12px;color:var(--mut);font-weight:600;display:block;margin-bottom:3px}
code,.mono{font-family:ui-monospace,Menlo,monospace;font-size:13px;background:#f0f0f8;padding:2px 6px;border-radius:6px;word-break:break-all}
details>summary{cursor:pointer;font-weight:700}details[open]>summary{margin-bottom:10px}
.mut{color:var(--mut)}.hero h1{font-size:38px;line-height:1.1;letter-spacing:-1px;margin:10px 0}.hero p{font-size:17px;color:var(--mut);max-width:640px}
ol.steps li{margin-bottom:6px}
"""

T = {
"base": """<!doctype html><html lang=en><head><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>{% block title %}ClaimDesk{% endblock %}</title><style>""" + CSS + """</style></head><body><div class=wrap>{% block body %}{% endblock %}</div></body></html>""",

"landing": """{% extends 'base' %}{% block body %}
<header class=top><div class=logo>Claim<b>Desk</b></div><a class=btn href="/w/demo">Open demo workspace</a></header>
<div class="hero card"><h1>Snap receipts to Claude.<br>Approve them here.</h1>
<p>Your team already pays for Claude. Send it receipt photos and it files clean, GST-ready expense claims into ClaimDesk,
where managers get policy flags, edit, approve, and export for accounts. We run zero AI, so we never pass AI costs on to you.</p>
<form method=post action="/create" style="display:flex;gap:8px;flex-wrap:wrap;max-width:560px;margin-top:14px">
<input name=name placeholder="Your company or team name" required style="flex:1;min-width:220px"><button class=p>Create free workspace</button></form></div>
<div class=grid style="grid-template-columns:repeat(auto-fit,minmax(230px,1fr))">
<div class=card><b>1. Claude reads</b><p class=mut>Photo, PDF or WhatsApp-forwarded bill in. Merchant, date, total, GST, GSTIN out. Paid for by your own Claude plan.</p></div>
<div class=card><b>2. ClaimDesk checks</b><p class=mut>Instant rules: category limits, duplicates, missing GSTIN on big bills, stale or future dates.</p></div>
<div class=card><b>3. A human decides</b><p class=mut>Edit, approve, reject with a note, mark paid, export CSV. Works long after the chat ends. Claude cannot approve its own claims.</p></div></div>
{% endblock %}""",

"dash": """{% extends 'base' %}{% block title %}{{ws.name}} · ClaimDesk{% endblock %}{% block body %}
<header class=top><div><a class=logo href="/">Claim<b>Desk</b></a> <span class=mut>/ {{ws.name}}</span></div>
<div><a class=btn href="/w/{{key}}/export.csv">Export CSV</a></div></header>
<div class=stats>
{% for s in ['pending','approved','paid','rejected'] %}<div class=stat><div class=n>{{ sm.by_status[s].count }}</div><div class=l>{{s|capitalize}} · {{ money(sm.by_status[s].amount_inr) }}</div></div>{% endfor %}
<div class=stat><div class=n style="color:var(--warn)">{{ sm.flagged }}</div><div class=l>Pending with flags</div></div></div>
<details class=card {{ 'open' if not all_count }}><summary>Connect Claude to this workspace</summary>
<p class=mut>Your private MCP link (anyone with it can file claims, so keep it secret):</p><p><code>{{ mcp_url }}</code></p>
<ol class=steps><li>In Claude: <b>Settings → Connectors → Add custom connector</b>.</li><li>Name it <b>ClaimDesk</b>, paste the link above, save.</li>
<li>In a chat, attach receipt photos and say: <i>"File these as expense claims for Priya Sharma, the Hyderabad client trip."</i></li>
<li>Refresh this page. The claims are here, flagged and ready to review.</li></ol></details>
<div class=card><div class=tabs style="margin-bottom:10px">
{% for t in ['','pending','approved','rejected','paid'] %}<a class="{{ 'on' if t==status }}" href="/w/{{key}}{{ '?status='+t if t }}">{{ t|capitalize or 'All' }}</a>{% endfor %}</div>
<div class=tw><table><tr><th>#</th><th>Date</th><th>Employee</th><th>Merchant</th><th>Category</th><th class=r>Amount</th><th>Flags</th><th>Status</th><th></th></tr>
{% for c in claims %}<tr><td>{{c.id}}</td><td>{{c.date}}</td><td>{{c.employee}}</td><td><a href="/w/{{key}}/claims/{{c.id}}">{{c.merchant}}</a><div class=mut style="font-size:12px">{{c.notes}}</div></td>
<td>{{c.category}}</td><td class=r>{{ money(c.amount,c.currency) }}{% if c.gst_amount %}<div class=mut style="font-size:12px">GST {{ money(c.gst_amount,c.currency) }}</div>{% endif %}</td>
<td>{% for f in c.flags %}<span class=flag>⚑ {{f}}</span>{% endfor %}</td><td><span class="pill {{c.status}}">{{c.status}}</span></td>
<td class=r style="white-space:nowrap">
{% if c.status=='pending' %}<form class=inline method=post action="/w/{{key}}/claims/{{c.id}}/status"><input type=hidden name=status value=approved><button class=ok title=Approve>✓</button></form>
<form class=inline method=post action="/w/{{key}}/claims/{{c.id}}/status"><input type=hidden name=status value=rejected><button class=no title=Reject>✕</button></form>
{% elif c.status=='approved' %}<form class=inline method=post action="/w/{{key}}/claims/{{c.id}}/status"><input type=hidden name=status value=paid><button>Mark paid</button></form>{% endif %}
<a class=btn href="/w/{{key}}/claims/{{c.id}}">Edit</a></td></tr>
{% else %}<tr><td colspan=9 class=mut>No claims here yet. Connect Claude above, or add one below.</td></tr>{% endfor %}</table></div></div>
<details class=card><summary>Add a claim manually</summary>
<form method=post action="/w/{{key}}/claims">{{ fields(none) }}<p><button class=p>Add claim</button></p></form></details>
<details class=card><summary>Policy limits (per claim, {{ws.policy.currency}})</summary>
<form method=post action="/w/{{key}}/policy"><div class=grid>{% for c,l in ws.policy.limits.items() %}<div><label>{{c}}</label><input type=number name="limit_{{c}}" value="{{l|int}}" min=0></div>{% endfor %}
<div><label>GSTIN needed from</label><input type=number name=gstin_threshold value="{{ws.policy.gstin_threshold|int}}"></div></div>
<p><button class=p>Save policy</button></p></form></details>
{% endblock %}""",

"edit": """{% extends 'base' %}{% block body %}
<header class=top><div><a class=logo href="/w/{{key}}">← Claim<b>Desk</b></a> <span class=mut>/ claim #{{c.id}}</span></div><span class="pill {{c.status}}">{{c.status}}</span></header>
<div class=card>{% for f in c.flags %}<span class=flag>⚑ {{f}}</span>{% endfor %}
<form method=post action="/w/{{key}}/claims/{{c.id}}">{{ fields(c) }}
<div class=grid style="margin-top:10px"><div><label>Status</label><select name=status>{% for s in statuses %}<option {{ 'selected' if s==c.status }}>{{s}}</option>{% endfor %}</select></div>
<div style="grid-column:span 2"><label>Reviewer note</label><input name=reviewer_note value="{{c.reviewer_note}}"></div></div>
<p><button class=p>Save changes</button> <span class=mut>Filed by {{c.source}} · {{c.created_at}} UTC</span></p></form>
<form method=post action="/w/{{key}}/claims/{{c.id}}/delete" onsubmit="return confirm('Delete this claim?')"><button class=no>Delete claim</button></form></div>
{% endblock %}""",
}

env = Environment(loader=DictLoader(T), autoescape=select_autoescape(default=True))
env.globals["money"] = money

FIELDS = """<div class=grid>
<div><label>Employee</label><input name=employee required value="{{c.employee if c}}"></div>
<div><label>Merchant</label><input name=merchant required value="{{c.merchant if c}}"></div>
<div><label>Date</label><input type=date name=date required value="{{c.date if c}}"></div>
<div><label>Amount</label><input type=number step=0.01 min=0.01 name=amount required value="{{c.amount if c}}"></div>
<div><label>Currency</label><input name=currency maxlength=3 value="{{c.currency if c else 'INR'}}"></div>
<div><label>Category</label><select name=category>{% for k in cats %}<option {{ 'selected' if c and c.category==k }}>{{k}}</option>{% endfor %}</select></div>
<div><label>GST amount</label><input type=number step=0.01 min=0 name=gst_amount value="{{c.gst_amount if c else 0}}"></div>
<div><label>GSTIN</label><input name=gstin maxlength=15 value="{{c.gstin if c}}"></div>
<div style="grid-column:1/-1"><label>Notes</label><input name=notes value="{{c.notes if c}}"></div></div>"""


def render(name: str, **ctx) -> HTMLResponse:
    cats = ctx.get("cats", [])
    ctx["fields"] = lambda c: env.from_string(FIELDS).render(c=c, cats=cats)
    return HTMLResponse(env.get_template(name).render(**ctx))


def base_url(request: Request) -> str:
    proto = request.headers.get("x-forwarded-proto", request.url.scheme)
    return f"{proto}://{request.headers.get('host', request.url.netloc)}"


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    async with mcp.session_manager.run():
        yield


web = FastAPI(lifespan=lifespan, title="ClaimDesk", docs_url=None, redoc_url=None)


def need_ws(key: str) -> dict:
    ws = get_ws(key)
    if not ws:
        raise HTTPException(404, "Workspace not found")
    return ws


@web.get("/healthz")
def healthz():
    return {"ok": True}


@web.get("/", response_class=HTMLResponse)
def landing():
    return render("landing")


@web.post("/create")
def create(name: str = Form(...)):
    return RedirectResponse(f"/w/{create_ws(name)}", status_code=303)


@web.get("/w/{key}", response_class=HTMLResponse)
def dashboard(key: str, request: Request, status: str = ""):
    ws = need_ws(key)
    all_rows = load_claims(key)
    rows = [r for r in all_rows if not status or r["status"] == status]
    return render("dash", ws=ws, key=key, claims=rows, status=status, sm=summary(key), all_count=len(all_rows),
                  mcp_url=f"{base_url(request)}/mcp/{key}", cats=list(ws["policy"]["limits"]))


@web.post("/w/{key}/claims")
def add_manual(key: str, employee: str = Form(...), merchant: str = Form(...), date: str = Form(...), amount: float = Form(...),
               currency: str = Form("INR"), category: str = Form("Other"), gst_amount: float = Form(0),
               gstin: str = Form(""), notes: str = Form("")):
    need_ws(key)
    try:
        insert_claim(key, dict(employee=employee, merchant=merchant, date=date, amount=amount, currency=currency,
                               category=category, gst_amount=gst_amount, gstin=gstin, notes=notes), "manual")
    except ValueError as e:
        raise HTTPException(400, str(e))
    return RedirectResponse(f"/w/{key}", status_code=303)


def _claim(key: str, cid: int) -> dict:
    need_ws(key)
    rows = [r for r in load_claims(key) if r["id"] == cid]
    if not rows:
        raise HTTPException(404, "Claim not found")
    return rows[0]


@web.get("/w/{key}/claims/{cid}", response_class=HTMLResponse)
def edit_page(key: str, cid: int):
    ws = need_ws(key)
    return render("edit", key=key, c=_claim(key, cid), statuses=STATUSES, cats=list(ws["policy"]["limits"]))


@web.post("/w/{key}/claims/{cid}")
def edit_save(key: str, cid: int, employee: str = Form(...), merchant: str = Form(...), date: str = Form(...),
              amount: float = Form(...), currency: str = Form("INR"), category: str = Form("Other"),
              gst_amount: float = Form(0), gstin: str = Form(""), notes: str = Form(""),
              status: str = Form("pending"), reviewer_note: str = Form("")):
    ws = need_ws(key)
    _claim(key, cid)
    if status not in STATUSES:
        raise HTTPException(400, "bad status")
    try:
        c = clean_claim(dict(employee=employee, merchant=merchant, date=date, amount=amount, currency=currency,
                             category=category, gst_amount=gst_amount, gstin=gstin, notes=notes), ws["policy"])
    except ValueError as e:
        raise HTTPException(400, str(e))
    with db() as con:
        con.execute(
            "UPDATE claims SET employee=?,merchant=?,date=?,amount=?,currency=?,category=?,gst_amount=?,gstin=?,notes=?,"
            "status=?,reviewer_note=?,updated_at=? WHERE id=? AND ws=?",
            (c["employee"], c["merchant"], c["date"], c["amount"], c["currency"], c["category"], c["gst_amount"],
             c["gstin"], c["notes"], status, reviewer_note.strip()[:300], now(), cid, key),
        )
    return RedirectResponse(f"/w/{key}", status_code=303)


@web.post("/w/{key}/claims/{cid}/status")
def set_status(key: str, cid: int, status: str = Form(...)):
    _claim(key, cid)
    if status not in STATUSES:
        raise HTTPException(400, "bad status")
    with db() as con:
        con.execute("UPDATE claims SET status=?,updated_at=? WHERE id=? AND ws=?", (status, now(), cid, key))
    return RedirectResponse(f"/w/{key}", status_code=303)


@web.post("/w/{key}/claims/{cid}/delete")
def delete(key: str, cid: int):
    _claim(key, cid)
    with db() as con:
        con.execute("DELETE FROM claims WHERE id=? AND ws=?", (cid, key))
    return RedirectResponse(f"/w/{key}", status_code=303)


@web.post("/w/{key}/policy")
async def save_policy(key: str, request: Request):
    ws = need_ws(key)
    form = await request.form()
    p = ws["policy"]
    for c in list(p["limits"]):
        try:
            p["limits"][c] = max(0, float(form.get(f"limit_{c}", p["limits"][c])))
        except ValueError:
            pass
    try:
        p["gstin_threshold"] = max(0, float(form.get("gstin_threshold", p["gstin_threshold"])))
    except ValueError:
        pass
    with db() as con:
        con.execute("UPDATE workspaces SET policy=? WHERE key=?", (json.dumps(p), key))
    return RedirectResponse(f"/w/{key}", status_code=303)


@web.get("/w/{key}/export.csv")
def export(key: str):
    need_ws(key)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["id", "date", "employee", "merchant", "category", "currency", "amount", "gst_amount", "gstin",
                "status", "flags", "notes", "reviewer_note"])
    for r in reversed(load_claims(key)):
        w.writerow([r["id"], r["date"], r["employee"], r["merchant"], r["category"], r["currency"], r["amount"],
                    r["gst_amount"], r["gstin"], r["status"], "; ".join(r["flags"]), r["notes"], r["reviewer_note"]])
    return Response(buf.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="claims-{key[:6]}.csv"'})


# --------------------------------------------------- top-level ASGI: /mcp/<key> -> MCP


class Router:
    def __init__(self, web_app, mcp_asgi):
        self.web, self.mcp = web_app, mcp_asgi

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"].startswith("/mcp/"):
            key = scope["path"].split("/")[2]
            if not key or not get_ws(key):
                await JSONResponse({"error": "unknown workspace"}, status_code=404)(scope, receive, send)
                return
            h = dict(scope["headers"])
            base = f"{h.get(b'x-forwarded-proto', b'http').decode()}://{h.get(b'host', b'localhost').decode()}"
            tok = _ctx.set((key, base))
            scope = dict(scope, path="/mcp", raw_path=b"/mcp")
            try:
                await self.mcp(scope, receive, send)
            finally:
                _ctx.reset(tok)
        else:
            await self.web(scope, receive, send)


app = Router(web, mcp_app)
