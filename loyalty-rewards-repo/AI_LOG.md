# AI Log

Tool used: Claude (Anthropic) as a coding agent in a single working session. This log records the key interactions, the points where the AI got something wrong, and how each was caught and fixed. Edit it to reflect your own prompts and decisions before submitting; you must be able to explain every entry.

## Key prompts and decisions

### 1. The brief -> design before code
**Prompt:** the assignment text (loyalty system, three questions to address, required files).
**Direction:** write `ASSUMPTIONS.md` and `ARCHITECTURE.md` **before** any code, so the fraud design drives the code and not the other way round. Chosen: scratch-code-inside-the-box as proof of purchase, points + catalogue as the reward model, Flask + SQLite for a one-command setup.
**Outcome:** committed first. The data model and sequence diagram were then implemented as designed.

### 2. Fraud model: "what are the actual attacks?"
**Direction:** enumerate attacks, then map each to a control, rather than adding generic security features. The list: guess codes, reuse a code, steal a print run, farm accounts, race two requests, leak the database.
**Outcome:** guessing -> a 2^54 code space plus lockouts; reuse -> an atomic `UPDATE ... WHERE status='active'`; stolen print run -> batches stay inactive until shipped; account farming -> a daily cap plus a multi-account-per-IP flag; races -> `BEGIN IMMEDIATE` plus conditional updates; DB leak -> only HMAC hashes are stored. Each is a row in ASSUMPTIONS.md (F1-F8) and has a test.

### 3. Atomic redemption
**Direction:** "check then update" in Python is a race. Use one conditional UPDATE and check `rowcount`.
**Outcome:** `services.redeem_code`. Verified with a test where 8 threads redeem one code: exactly one wins and points are granted once.

### 4. Tests that prove something
**Direction:** all 38 tests passed first time, which proves little. Mutation-check them: break the code on purpose and confirm that tests fail.
**Outcome:** four mutants (remove the single-use guard, the stock guard, the pending-claim guard, the lockout check). All four were caught, then the code was restored and the suite re-run green.

### 5. Look at the running app, not just the tests
**Direction:** run the real server, drive a full scenario (generate -> activate -> redeem -> reuse -> lockout -> claim) over HTTP, and screenshot the admin dashboard and the mobile page.
**Outcome:** the dashboard figures reconciled (8 redemptions x 10 points = 80 issued, 30 spent, 50 outstanding, 1 reuse flag). The screenshots also exposed the UI problem in case 3 below.

### 6. Review the AI's own code for deployment risks
**Direction:** "what breaks when this runs behind a reverse proxy?" See case 2 below.

## Cases where the AI was wrong

### Case 1 - design docs contradicted the code format
- **What happened:** the first draft of ASSUMPTIONS.md said codes were "12 characters plus a check character" with a "~2^60 code space". The example in the same file (`K7QM-X2WD-9HTR`) has only 12 characters in total, and the code I then wrote generates 11 random characters plus 1 check character: 31^11, about 2^54.
- **How it was noticed:** while writing `codes.py`, the length constant in the code (12) did not match the doc's wording, and 31^12 is about 2^59.4 whereas the doc claimed a security figure for a design that was not built.
- **Fix:** corrected the doc to "11 random + 1 check, about 2^54" (committed with the docs). The number still makes guessing infeasible, and the lockout covers the rest. The lesson: security claims in docs must be recomputed from the real constants, not written from memory.

### Case 2 - per-IP rate limiting breaks behind a reverse proxy
- **What happened:** the first version used `request.remote_addr` for every per-IP limit. On any real host (Render, Railway, nginx) all users arrive from the proxy's address, so one customer's failures would lock out **everyone**.
- **How it was noticed:** a deliberate review pass asking "what changes in production?". The tests had not caught it because the test client talks to the app directly.
- **Fix:** added a `TRUST_PROXY` setting that applies Werkzeug `ProxyFix` for exactly N proxies, off by default. Off by default is deliberate: if the app trusted `X-Forwarded-For` unconditionally, an attacker could rotate fake IPs to evade the limit. Two tests prove both directions (the header is honoured only when `TRUST_PROXY` is set, and is ignored otherwise).

### Case 3 - unreadable links in the UI
- **What happened:** the CSS I wrote styled buttons and nav links but not ordinary links. Links such as "claims to fulfil" and customer emails rendered in default browser blue, which is also very low contrast in dark mode.
- **How it was noticed:** only by looking at the dashboard screenshot. No automated test could have caught it, and the page returned HTTP 200.
- **Fix:** `a { color: var(--accent) }`, with nav and `.btn` exceptions. Committed as "found via screenshot review".

## What the AI got right but I still checked

- The atomic UPDATE pattern (checked by the race test and by mutation).
- CSRF protection on every POST and session reset on login (covered by tests).
- Hashing codes with an HMAC key (a test confirms no plaintext code is in the database).
