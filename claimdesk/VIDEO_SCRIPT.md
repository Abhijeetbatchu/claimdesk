# 5-minute pitch script: ClaimDesk

Total about 700 spoken words. Fill the [brackets] with your real details. Do not invent numbers: use real ones.

---

## 1. Who you are (0:00 – 0:45)
"Hi, I'm Abhijeet, a [year] B.Tech CSE student at SRM University-AP. [One line on what you've built or led: a project, a club, an internship.] I'm the founder of **ClaimDesk**. I care about this problem because [one honest personal line: you've chased a reimbursement, or seen a founder do it]."

## 2. Your best work (0:45 – 1:15)
"The thing I'm proudest of is [one project]. [One result with a number: users, time saved, rank, revenue, a hackathon placing.] Here's the proof on screen." (Show a screenshot, repo, or leaderboard. 10 seconds, then move on.)

## 3. Why this wins (1:15 – 2:15)
"Every small team in India has the same monthly mess: receipts in WhatsApp, a spreadsheet, and a founder chasing people before the accountant's deadline.

ClaimDesk is for **startups and small teams of 5 to 50** who already pay for Claude. They send receipt photos to Claude. Claude reads them and files clean, GST-ready claims into ClaimDesk.

Why not just use Claude? Three reasons. **One:** Claude forgets when the chat ends; ClaimDesk is the shared system of record. **Two:** the manager and the accountant don't use Claude. They open a link, edit, approve, export. **Three:** policy has to be enforced the same way every time. Over-limit meals, duplicates, missing GSTIN are caught by fixed rules, not by a model that might answer differently tomorrow. And Claude can't approve its own claims; only a human can.

There's no AI in my app. Claude does the reading, the customer's plan pays for it, and I only pay for hosting."

## 4. Demo (2:15 – 4:15)  ← rehearse this twice
1. (10s) Show ClaimDesk **empty workspace** and the MCP link. "I connected it to Claude as a custom connector, one paste."
2. (35s) In Claude, attach **3 real receipts** (a meal, a cab, a bill with GSTIN). Type: *"File these as expense claims for Abhijeet, client trip to Hyderabad."* Let Claude's tool calls show on screen.
3. (25s) Refresh ClaimDesk. "Three claims, merchant, date, amount, GST, category, all read from photos." Point at a **flag** ("Over Meals limit").
4. (30s) Open that claim, **fix a value by hand**, add a reviewer note. Click **Approve** on another, **Reject** one.
5. (10s) In Claude: *"How much is pending, and what's flagged?"* It calls `get_summary`.
6. (10s) Click **Export CSV**. "That's what the accountant gets."

Backup if Claude is slow: record the demo in advance and trim.

## 5. The money (4:15 – 5:00)
"**Cost:** no AI bill. Hosting is roughly ₹400 a month for the whole server, so at 100 teams that's about ₹4 per team per month.

**Price:** free for one team under 20 claims a month; **₹499 per month** per team up to 15 people; **₹1,499** with multi-level approvals and Tally export.

**First 100 customers:** chartered accountants. One CA serves 30 to 100 small businesses, and they hate chasing receipts. Win 5 CAs, get 100 teams. Plus founder communities and Volopay's own customers.

**Year 1:** 500 paying teams, about ₹30 lakh annual recurring revenue. **Year 3:** 5,000 teams, accounting integrations, and reimbursements paid straight to employees: ₹3 to 4 crore. Thank you."

---

### Checklist before you record
- App live on a public URL; `/w/demo` opens; MCP link connects (test in a fresh Claude chat).
- 3 real receipts on your phone / desktop, ready to attach.
- Screen recorder at 1080p, mic check, timer under 5:00.
- Submit: video link, live app link, MCP link + the 4 connect steps from the README.
