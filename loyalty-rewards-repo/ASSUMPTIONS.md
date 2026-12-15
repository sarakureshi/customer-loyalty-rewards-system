# Assumptions

The brief leaves many gaps. Each one is listed with the option chosen, the alternatives considered, and why.

## Business

| # | Gap | Decision | Why / alternatives rejected |
|---|-----|----------|-----------------------------|
| A1 | What is a "reward"? | Customers earn **points** per box. Points are spent on a **catalogue** of rewards (discount voucher, free box, merchandise) that the owner defines. | Direct "instant prize per code" is simpler but gives the owner no budget control and no reason to come back. Points create repeat engagement, which is the loyalty goal. |
| A2 | How many points per box? | Set **per batch** by the owner (default 10). | Per-product rules would need a product table and pricing logic; a batch already carries a product name. Cheap to extend later. |
| A3 | Who are the customers? | End consumers or small retailers who buy boxes; the factory does **not** know them in advance. | Pre-registered customers would block the main use case (anyone who buys a box can join). |
| A4 | How do rewards reach customers? | Redeeming a reward creates a **claim** with status `pending -> fulfilled / cancelled`. The factory ships or emails it manually and marks it fulfilled. Cancelling refunds the points. | Automated delivery (shipping or voucher APIs) is out of scope. The owner still gets a full queue to manage. |
| A5 | Currency / locale | Points only; no money amounts are handled. English UI. | Avoids payments and tax. |
| A6 | Scale | Hundreds of thousands of codes, thousands of customers, one factory. SQLite is enough. | Postgres is the production answer (see ARCHITECTURE.md), but SQLite keeps setup to one command. |

## Proof of purchase

| # | Gap | Decision | Why / alternatives rejected |
|---|-----|----------|-----------------------------|
| P1 | How is purchase proven? | Each box contains a **unique scratch code** (12 characters, e.g. `K7QM-X2WD-9HTR`) printed **inside the box or under a scratch panel**. Entering a valid code is the proof. | Receipts/photos need manual review or OCR and can be faked. Printing a code on the outside lets anyone photograph it in a shop. A hidden code means the box was opened, so it was bought. |
| P2 | Code format | 12 characters (11 random + 1 check character) from a 31-character alphabet with no `0/O/1/I/L` look-alikes. Random, **not** sequential. | Sequential or guessable IDs (e.g. `BOX-000123`) would let anyone enumerate valid codes. |
| P3 | Are codes stored in plaintext? | **No.** Only an HMAC-SHA256 of the code (keyed by a server secret) is stored. Plaintext exists only in the CSV downloaded at generation time. | A database leak then does not leak usable codes. |
| P4 | How do codes get printed? | The owner downloads a CSV of codes for a batch (once) and gives it to the printer. | We cannot integrate with the real printing line. The one-time download is the handover point. |
| P5 | Can customers redeem without an account? | No. An account (email + password) is required, so each redemption is attributable. | Anonymous redemption makes fraud tracing impossible. |
| P6 | Email verification | **Not implemented**; documented as a known limitation. | Needs an email provider. Accounts are still rate-limited. |

## Fraud and reuse

| # | Gap | Decision | Why |
|---|-----|----------|-----|
| F1 | Code reuse | A code can be redeemed **exactly once**, enforced by an atomic database update (`UPDATE ... WHERE status='active'`) so two simultaneous requests cannot both win. | Check-then-update in application code has a race condition. |
| F2 | Brute-force guessing | Failed attempts are rate-limited **per account and per IP**. After 5 failures in 15 minutes the account is locked for 15 minutes. The code space is about 2^54 (31^11), so guessing is infeasible anyway. | Defence in depth: the limit stops automated guessing. |
| F3 | Stolen codes from the factory/printer | Codes start as `inactive`. The owner **activates a batch** only when the boxes ship. | Stops codes from a stolen print run, or leaked before shipping, from working. |
| F4 | Compromised batch | Owner can **void** a whole batch or a single code. Voided codes give a distinct error and are logged. | Recall or leak response. |
| F5 | One person farming many accounts | Per-account **daily redemption cap** (default 20) and a **suspicious activity flag** when exceeded. The same IP using many accounts is also flagged. Flags go to the owner's dashboard; they do **not** auto-ban. | Auto-banning risks punishing legitimate bulk buyers such as retailers. A human decides. |
| F6 | Reward double-spend | Points are a **ledger** (append-only). A claim checks the balance inside a transaction. | Prevents negative balances from concurrent claims. |
| F7 | Audit | Every redemption attempt (success or failure), admin action and flag is written to an `events` table. | The owner can investigate after the fact. |
| F8 | Out of scope | Buying a code from the person who opened the box, or a legitimate box bought with a stolen card. We treat the first redeemer of a valid code as the owner of it. | Cannot be solved without hardware, e.g. serialised packaging tied to retail point-of-sale data. |

## Owner

| # | Gap | Decision | Why |
|---|-----|----------|-----|
| O1 | Owner authentication | One admin account. The password hash is set via the `ADMIN_PASSWORD` env var. | The owner is a single person; multi-role admin is unnecessary. |
| O2 | What the owner sees | A dashboard with codes generated / activated / redeemed, redemption rate per batch, points issued vs. spent, pending reward claims, and fraud flags. | Maps to "view, manage, monitor". |
| O3 | What the owner manages | Batches (create, activate, void, export), rewards (create, edit, enable/disable, stock), claims (fulfil, cancel), customers (view, adjust points, block). | Covers the full lifecycle. |
| O4 | Deployment | Runs locally with `flask run`; a `Procfile` is included for a PaaS. No live link is promised. | Free hosting tiers change often. |
