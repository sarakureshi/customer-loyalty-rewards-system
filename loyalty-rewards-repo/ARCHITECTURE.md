# Architecture

## Stack and reasons

| Layer | Choice | Reason |
|-------|--------|--------|
| Language / framework | Python 3 + Flask | Small, readable and quick to explain end to end. The app is mostly forms and tables, so no SPA is needed. |
| Rendering | Server-side Jinja templates | One deploy unit, no build step, CSRF handled simply. |
| Database | SQLite (WAL mode) | Zero setup. The atomic `UPDATE ... WHERE` pattern we depend on works the same on Postgres, so migrating is a driver change. |
| Passwords | `werkzeug.security` (scrypt) | Standard, salted, adaptive hashing. |
| Code protection | HMAC-SHA256 with a server secret | Stored code hashes are useless to someone with only the database. |
| Tests | pytest | Included in the stack already, with a fresh temp DB per test. |

Deliberately **not** used: an ORM (raw SQL keeps the atomic statements visible), JavaScript frameworks, external services.

## System diagram

```mermaid
flowchart LR
    subgraph Factory
        A[Owner] -->|create batch| ADM[Admin UI]
        ADM -->|one-time CSV of codes| P[Printer]
        ADM -->|activate when shipped| DB[(SQLite)]
    end
    P -->|code inside each box| B[Box]
    B --> C[Customer]
    C -->|register / login| APP[Flask app]
    C -->|enter code| APP
    APP -->|HMAC lookup + atomic update| DB
    APP -->|points ledger| DB
    ADM <-->|dashboard, claims, flags| DB
```

## Redemption sequence

```mermaid
sequenceDiagram
    participant U as Customer
    participant S as Server
    participant D as DB
    U->>S: POST /redeem (code)
    S->>D: count recent failures (account, IP)
    alt locked
        S-->>U: 429 try later
    end
    S->>S: normalise, check-character test
    S->>D: UPDATE codes SET status='redeemed' WHERE hash=? AND status='active'
    alt 1 row changed
        S->>D: INSERT ledger(+points), INSERT event(ok), flag checks
        S-->>U: success + new balance
    else 0 rows
        S->>D: SELECT status (inactive / void / redeemed / unknown)
        S->>D: INSERT event(fail)
        S-->>U: generic-ish error
    end
```

## Data model

```mermaid
erDiagram
    BATCH ||--o{ CODE : contains
    CUSTOMER ||--o{ CODE : redeems
    CUSTOMER ||--o{ LEDGER : has
    CUSTOMER ||--o{ CLAIM : makes
    REWARD ||--o{ CLAIM : "claimed as"
    CUSTOMER ||--o{ EVENT : "causes"
    BATCH {
        int id PK
        text product
        int points
        text status "draft|active|void"
        text created_at
    }
    CODE {
        int id PK
        int batch_id FK
        text code_hash UK
        text status "inactive|active|redeemed|void"
        int redeemed_by FK
        text redeemed_at
    }
    CUSTOMER {
        int id PK
        text email UK
        text password_hash
        int blocked
        text created_at
    }
    LEDGER {
        int id PK
        int customer_id FK
        int delta
        text reason
        text created_at
    }
    REWARD {
        int id PK
        text name
        int cost
        int stock
        int active
    }
    CLAIM {
        int id PK
        int customer_id FK
        int reward_id FK
        int cost
        text status "pending|fulfilled|cancelled"
        text created_at
    }
    EVENT {
        int id PK
        text kind
        int customer_id
        text ip
        text detail
        text created_at
    }
```

Balance is `SUM(ledger.delta)`. It is never stored, so it cannot drift from the history.

## Key design decisions

1. **Hash at rest.** `codes.code_hash = HMAC(SECRET_KEY, normalised_code)`. Lookup is an indexed equality check.
2. **Atomic single use.** `UPDATE codes SET status='redeemed' ... WHERE code_hash=? AND status='active'` and check `rowcount == 1`. There is no read-then-write race.
3. **Batch activation gate.** New batches are `draft`; their codes are `inactive` until the owner activates the batch.
4. **Ledger, not counter.** Claims insert negative ledger rows inside a transaction that first checks the balance.
5. **Flags, not bans.** Suspicious patterns create `flag` events for human review.

## Known limits

- SQLite allows one writer at a time; use Postgres with the same SQL for multiple app servers.
- In-memory CSRF/session secrets require a stable `SECRET_KEY` across restarts.
- No email verification or password reset.
