# India AI Open | AccioJobs

## Congratulations, You're in Round 2.

Forward Deployed Enginner . Build . Shortlisted

Build your project and submit it by Sun 27 Dec, 11:59 PM.

## How Round 2 works

- Solo, 5 days -> 21 Dec, 12 AM to 27 Dec, 11:59 PM IST. No teams.
- Any stack, any AI tool -> Cursor, Claude Code, Copilot, v0 and more. You must understand every line you ship.
- Step-wise marking -> Every requirement scores on its own. Mandatory items count only if they work on your live link.
- 50% project + 50% walkthrough -> We test your live link, then a 20-minute AI walkthrough of your code. Ranked within your level.

## Your problem statement · Forward Deployed Engineer · Build

### Dellivery NDR Rescue: save failed deliveries on WhatsApp

Download Pilot Dataset -> [client_brief.md, kickoff_transcript.md, ndr_events.jsonl, README.md, sample_conversations.jsonl]

#### Overview

Dellivery ships for 2,000 D2C brands. About 18% of cash-on-delivery orders fail on the first attempt: customer unreachable, wrong address, "not ordered", refused. Every failure that turns into a return (RTO) costs the brand ₹150 to ₹200. Today the ops team calls customers by hand. You are the FDE placed at Dellivery for 5 days: understand the workflow, integrate with their systems, and ship an AI agent that reaches customers on a WhatsApp-style chat in their language, fixes the problem, and writes the result back to the transport system.

#### Architecture expected

NDR events from the TMS (webhook or polling) → agent orchestrator → customer channel (a WhatsApp-style web chat you build; a Telegram bot or Twilio sandbox is fine too) → TMS write-back → ops console.

#### You get

- A client brief and the transcript of a messy kick-off call.
- A hosted mock TMS API: thin docs, 30 requests per minute, random 500s, paginated.
- 2,000 NDR events, and 300 sample customer conversations in English, Hindi, Hinglish and Tamil, some abusive or off-topic.

Pilot pack: client brief, kick-off transcript, 2,000 NDR events and 300 sample conversations: https://d2ufls9ug2ki79.cloudfront.net/uploaded/1797841775583-dellivery_pack_v1.1.zip. TMS sandbox: https://d2fx6o52qv8n2b.cloudfront.net (docs at /; create your own key with POST /v1/sandbox/tenants).

Test hooks our automated tests use (keep them exactly; enable them with an env flag on your deployment):

- POST /api/eval/conversations with {"awb", "tms_api_key"} starts the conversation for that shipment's NDR, reading it from the TMS sandbox with that key, and returns {"conversation_id", "messages": [{"text"}]}.
- POST /api/eval/conversations/{id}/messages with {"text"} delivers one customer message and returns the agent's replies {"messages": [{"text"}]} once it has finished acting on it (including any TMS write-back).

We play customers in English, Hinglish, Hindi and Tamil, then check the TMS. Our tests run against a TMS that sometimes loses the response to a write that succeeded.

Your GitHub repo must be public, created after the brief unlocks.

#### Core requirements

Mandatory

- M1 Discovery note (docs/discovery.md, max 2 pages): users, today's process, success metrics (RTO rate, re-attempt success), scope and non-scope, risks.
- M2 TMS integration: a client with retries and backoff, rate limiting, pagination, and idempotent write-backs (no double reschedules).
- M3 Conversation agent: starts the right conversation for each failure reason, replies in the customer's language, and collects a structured outcome (new slot, corrected address with pincode check, landmark, switch to prepaid). Confirms it back. Sends one reminder if there's no reply. Closes politely on refusal or abuse.
- M4 Write-back and timeline: outcomes update the TMS (re-attempt scheduled, address updated, RTO confirmed). A per-shipment timeline of every event.
- M5 Ops console: live list with filters, conversation view, human takeover, and metrics (contacted, resolved, rescued %, time to resolve).
- M6 Safety: PII masked in LLM prompts and logs. Never promises refunds or discounts. "STOP" opts the customer out.

Good to have

- G1 Eval harness on the 300 sample conversations (outcome accuracy), and ₹ cost per rescued shipment.
- G2 Config per brand: tone, allowed actions, languages.

Bonus

Outbound voice call for customers who don't reply. A pincode serviceability check. Replies in Tamil or Hindi script.

#### Evaluation checklist

| Area | What we look for | Points |
| :--- | :--- | :---: |
| Discovery and scoping | Realistic scope, measurable metrics | 10 |
| TMS integration | Retries, limits, pagination, idempotency under failures | 15 |
| Conversation agent | Right outcome, multilingual, edge cases (hidden conversations) | 20 |
| Write-back | Correct, idempotent, full timeline | 15 |
| Ops console | Usable, human takeover, metrics | 15 |
| Safety | PII masking, no false promises, opt-out | 10 |
| Engineering | Deployment, docs, tests | 15 |
| Bonus | Any bonus feature, working live | +30 |

Walkthrough will ask about: a role-play explaining a wrong reschedule to the Dellivery ops head, your scoping trade-offs, and what you would measure in week 1 of a real rollout.

### Submit your project

Closes Sun 27 Dec, 11:59 PM IST. Links lock once you submit.

GitHub repository link * <input_box> Public repo, created after 21 Dec, 12 AM.
Live link to your working solution * <input_box> Must work without you and stay up until 31 Jan.
What you built, in 3 lines * <input_box placeholder="What it does, how it builds, what you'd do next."> The AI interview starts from this. 0/600
<checkbox> My repo is public and has a README.md and ARCHITECTURE.md. I built this myself and understand every line.

<checkbox> Repo is public and created after the brief unlocked
<checkbox> No secrets in the repo or its history
<checkbox> Live link works in an incognito window
<checkbox> README.md: setup, .env.example, test logins, feature status, AI usage log
<checkbox> ARCHITECTURE.md: diagram, data model, trade-offs
<checkbox> Required endpoints and tool names kept exactly

<button value="Submit Project">

### Questions about Round 2

1. When is the last time to submit? -> Sun 27 Dec, 11:59 PM IST. Late submissions aren't accepted.
2. Can I change my links after submitting? -> No. Links lock once you submit, so check them before you do. If we can't open your repo or live link, you get one chance to fix them and submit again.
3. Do I need to finish everything? -> No. Every requirement scores on its own. Mandatory items only count if they work on your live link.
4. How is Round 2 scored? -> 100 core points plus up to 30 bonus, capped at 100. Final score is 50% project and 50% AI walkthrough, ranked within your level.
5. Can I use AI tools? Can I work in a team? -> AI tools, yes. Teams, no. Round 2 is solo
6. What happens in the AI walkthrough? -> After you submit, our AI interviewer spends 20 minutes going through your code with you.
7. Can I use code I wrote before? -> Start a fresh repo after the brief unlocks.
8. How long must my live link stay up? -> Until 31 Jan. Use any free tier listed in the brief.
9. I'm working. Will my company know? -> No. Your participation stays confidential.
10. Who do I contact for help? -> Tap the chat button. We're available 9 AM to 10 PM.

### Rules

01
Who can enter

    Students in any year, and engineers with up to 5 years of tech experience.
    You pick your level: Build (suggested up to 2 years) or Scale (suggested for 2+ years). Build opens internships and entry-level roles; Scale opens roles for 2+ years.
    Any college, any stream. No fee to enter.
    One person, one track. You can switch track or level until 11 Dec, 11:59 PM.
    We check experience before results. If your level doesn’t match your profile, you move to the right level or out of the ranking.

02
Dates

    13 Nov–13 Dec: register and pick a track and level.
    12–13 Dec: Round 1, a Test on your track.
    21 Dec: Round 1 results. If you clear it, your Round 2 brief unlocks.
    26 Dec, 11:59 PM: Round 2 submission, then a short AI walkthrough of your Build.
    11 Jan: final results. Company interviews from 12 Jan.
    All times are IST. Late submissions are not scored.

03
Round 1: Test

    Set for your track and level. Build and Scale get different Tests.
    One Test. On 12–13 Dec.
    Camera and mic on, face visible, one screen, no one else in the room.
    Try the sample Test first so you know the format before the day.
    Clear it to reach Round 2. Results on 21 Dec.

04
Round 2: Build

    Solo only. No teams.
    Any AI tools. Use whatever helps. You will explain where and why in the walkthrough.
    Your own work, built in the window. Start a fresh repo after the brief unlocks on 21 Dec. We read the commit history.
    Submit by 26 Dec, 11:59 PM: a repo (or a doc for Data Analyst) and a live link, plus 3 lines on what you built.
    Keep the live link up until 31 Jan. Companies open it.

05
Round 2: AI walkthrough

    After you submit. 15–20 minutes, one attempt.
    We ask about your Build: how your code is structured, what broke and how you fixed it, and where AI helped.
    Camera and mic on. We check it’s you who built it.

06
How we score Round 2

    Problem understanding: did you solve the real problem?
    Build quality: does it work, on our tests and the live link?
    AI judgment: where AI helped, where you checked it, and where you didn’t use it.
    Explanation: can you walk us through your choices?
    Ranked within your level. Build against Build, Scale against Scale.

07
After results

    Everyone gets a report. Your score, what we checked and what to fix.
    Shortlisted builders see open roles and apply only to the ones they choose.
    Companies see your report only if you apply to them.
    Working right now? Your employer is never told.

08
Fair play

    Copied or shared code means you are out.
    Someone else taking your Test or walkthrough means you are out.
    One account per person. Duplicates are removed.
    Our decision on scores is final. You can ask for a re-check within 48 hours of results.


