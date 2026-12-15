# Box Rewards - customer loyalty system for a box manufacturer

A web app that lets a factory reward people who buy its boxes.

- **Customers** sign up, enter the unique code found inside each box, collect points, and swap points for rewards.
- **The factory owner** generates batches of codes for the printer, activates them when boxes ship, manages the rewards catalogue and the claims queue, and monitors fraud from one dashboard.

Deployed link: none. The app runs locally, and a `Procfile` is included for a PaaS such as Render or Railway.

## How it answers the three questions

| Question | Answer (details in ASSUMPTIONS.md and ARCHITECTURE.md) |
|----------|-----|
| How does a customer prove they bought a box? | Each box holds a unique, random, 12-character code printed inside the box. Entering it while logged in is the proof. Possessing the code means the box was opened. |
| How are fraud and reuse prevented? | Single-use enforced by an atomic DB update (race-tested). Codes are stored only as HMAC hashes. Batches stay inactive until shipped. Failed attempts are rate-limited per account and per IP. Daily cap per account. Reuse, voided-code use, multi-account-per-IP and cap hits become flags. The owner can void a batch or block a customer. |
| How does the owner view, manage and monitor? | `/admin`: dashboard (codes, redemption rate, points issued/spent/outstanding, 24h activity, flags), batches, rewards, claims queue, customers (adjust points, block), and a filterable fraud/activity log. |

## Tech stack

Python 3.11+, Flask 3, SQLite, Jinja templates, pytest. No JavaScript framework and no external services.

## Setup and run

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env          # then edit SECRET_KEY and ADMIN_PASSWORD
set -a; . ./.env; set +a      # load the variables into the shell

flask --app "app:create_app" run          # http://127.0.0.1:5000
```

- Customer site: `/`
- Owner admin: `/admin` (log in with `ADMIN_PASSWORD`)

Typical first run: log in to admin -> **Batches** -> generate a batch (CSV downloads once) -> **Activate** it -> add rewards under **Rewards** -> sign up as a customer and enter a code from the CSV.

Production: `gunicorn "app:create_app()"` (see `Procfile`). Keep a single worker with SQLite, set a strong `SECRET_KEY`, serve over HTTPS, and set `TRUST_PROXY=1` if behind one reverse proxy.

> `SECRET_KEY` is also the key used to hash codes. Changing it makes every issued code unrecognisable, so set it once and back it up.

## Configuration (`.env.example`)

| Variable | Meaning | Default |
|----------|---------|---------|
| `SECRET_KEY` | Session signing and code hashing | insecure dev value (logs a warning) |
| `ADMIN_PASSWORD` | Owner password | `admin` (change it) |
| `DATABASE` | SQLite file path | `instance/loyalty.db` |
| `MAX_FAILED_ATTEMPTS` / `LOCKOUT_MINUTES` | Failure lockout | 5 / 15 |
| `DAILY_REDEMPTION_CAP` | Codes per account per 24h | 20 |
| `TRUST_PROXY` | Reverse proxies in front of the app | 0 |

## Tests

```bash
python3 -m pytest -q
```

38 automated tests, all passing, covering:

- code format, check character and typo detection;
- single use, inactive/void batches, lockouts (per account and per IP), daily cap, blocked customers, and the multi-account IP flag;
- **concurrency**: 8 threads redeem one code and exactly 1 wins; 6 threads claim the last reward and exactly 1 wins;
- reward claim, refund and stock rules, with no double refund;
- admin authentication and lockout, CSRF protection, CSV export, and an end-to-end admin -> customer flow;
- proxy-header trust (a spoofed `X-Forwarded-For` is ignored unless `TRUST_PROXY` is set).

I also checked the tests themselves by deliberately breaking the code in four ways (removing the single-use guard, the stock guard, the pending-claim guard and the lockout check). Each break made a test fail. See AI_LOG.md.

## Known limitations

No email verification or password reset; the owner is a single shared admin account; reward delivery is manual; SQLite limits you to one app server. A buyer who sells a code to someone else cannot be detected. See ASSUMPTIONS.md (F8, P6, O1).

## Layout

```
app/        Flask app: db.py, codes.py, services.py (business rules), customer.py, admin.py, templates/
tests/      pytest suite
ASSUMPTIONS.md  ARCHITECTURE.md  AI_LOG.md  .env.example  Procfile
```
