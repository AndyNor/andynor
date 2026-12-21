# Bank sync (Sbanken) — historical design

This note records how the old Sbanken integration worked, so a similar import can be rebuilt if a later bank offers an API.

The Sbanken client, OAuth credentials, sync URL, and HTTP packages were removed in December 2026. The local bookkeeping models and the “match imported bank rows to ledger transactions” UI are still in the tree.

## Purpose

The money app keeps a manual ledger (`Transaction`). The Sbanken sync pulled live account balances and recent bank movements into a staging table (`BankTransaction`). Those imported rows were then reviewed by hand:

- create a new ledger transaction from the bank row
- link the bank row to an existing ledger transaction
- hide or edit the imported row
- migrate a ledger link from one imported row to another (used when a reservation later became a booked transaction)

The bank API was only the importer. Categorisation and matching stayed manual.

## High-level flow

```text
Logged-in user
    -> GET /money/api/sync/   (sbanken_sync)
        -> manage.py sbanken_api
            -> OAuth2 client-credentials token
            -> GET accounts
            -> update matching Account rows
            -> GET latest transactions per account
            -> insert unseen BankTransaction rows
            -> write ApplicationLog
        -> redirect to /money/bank/transactions/
            -> user creates / links / hides / migrates rows
```

The sync button lived on the bank-transactions page, next to “last sync” text from `ApplicationLog` and the API-key expiry date.

## Trigger and ownership

| Piece | Behaviour |
|---|---|
| URL | `/money/api/sync/`, name `sbanken_sync` |
| Auth | `@login_required` |
| Work | `management.call_command("sbanken_api")` |
| After success | redirect to `bank_transactions` |
| Owner | command always used `User` with `pk=1`, not `request.user` |

A new implementation should use the logged-in user, or an explicit account owner, rather than a hardcoded primary key.

## Credentials

Stored on `UserProfile`:

| Field | Use |
|---|---|
| `BANK_CUSTOMERID` | sent as `customerId` header on API calls |
| `BANK_CLIENTID` | OAuth client id |
| `BANK_SECRET` | OAuth client secret |
| `BANK_SECRET_EXPIRE` | shown in the UI as time until the key expired |

These were plain model fields, editable through the profile form (`fields = "__all__"`). A replacement should keep secrets out of templates and logs. The old command printed the first two characters of client id and secret.

## Authentication

Sbanken used OAuth 2.0 client credentials:

1. Build `oauthlib.oauth2.BackendApplicationClient` with the URL-quoted client id.
2. Wrap it in `requests_oauthlib.OAuth2Session`.
3. `session.fetch_token()` against the token URL, again quoting client id and secret.
4. Reuse that session for later GETs.

Token URL used by the last version:

```text
https://auth.sbanken.no/identityserver/connect/token
```

If token fetch failed, the command logged `ApplicationLog(event_type="SBanken API")` and later aborted when the session was missing.

A new bank may use a different grant, mTLS, or a personal access token. The rest of the importer only needs an authenticated HTTP client that can list accounts and transactions.

## API calls used by the last live command

Accounts:

```text
GET https://publicapi.sbanken.no/apibeta/api/v2/Accounts
Header: customerId: <BANK_CUSTOMERID>
```

Transactions for one account:

```text
GET https://publicapi.sbanken.no/apibeta/api/v2/Transactions/<accountId>/?length=200
Header: customerId: <BANK_CUSTOMERID>
```

The command comment said 1000 was the API maximum. Only the latest 200 movements per account were requested. There was no date-window pagination in the live command.

Older commented view code used the previous generation of the API:

```text
https://api.sbanken.no/exec.bank/api/v1/Accounts
https://api.sbanken.no/exec.bank/api/v1/Transactions/<accountID>/
```

Those older helpers also expected an `isError` / `errorMessage` envelope. The live v2 command just called `.json()` and read `items`.

### Fields consumed from each account

| API field | Stored on `Account` |
|---|---|
| `accountId` | lookup key: `Account.account_id` |
| `accountNumber` | `account_number` |
| `available` | `available` |
| `balance` | `balance` |
| `creditLimit` | `credit_limit` |
| `name` | only used in the “could not find internal account” message |

If no local `Account` had that `account_id`, the importer skipped the account and continued. Accounts were never created automatically. `account_id` therefore had to be filled in by hand (or admin) before sync could attach balances and transactions.

### Fields consumed from each transaction

| API field | Stored on `BankTransaction` |
|---|---|
| `accountingDate` | first 10 chars parsed as `YYYY-MM-DD` into `accounting_date` |
| `amount` | `amount` |
| `isReservation` | `isReservation` |
| `source` | `source` |
| `text` | `description` |

The Sbanken API did not provide a stable unique transaction id that the importer trusted. Identity was derived locally.

## Import algorithm

The live command did this, in order:

1. **Delete unmatched imports.** Every `BankTransaction` with `related_transaction=None` was deleted, including hidden ones. Matched rows were kept. This made each sync a refresh of the unverified inbox.
2. Authenticate and fetch accounts.
3. For each remote account, find the local account by `account_id` and update number / available / balance / credit limit.
4. Fetch up to 200 transactions for that account.
5. For each remote transaction, build  
   `unique_reference = sha256("<date><amount><description>")`.
6. If no existing `BankTransaction` had the same `accounting_date`, `amount`, and `description`, insert a new row owned by user 1, linked to the local account, with `related_transaction=None`.
7. After the account’s batch, count hashes that appeared more than once in that API response. If a stored row existed for that hash, set `amount_factor` to the duplicate count.
8. Append a per-account summary to the log message.
9. Write one `ApplicationLog` row with runtime and the summary.

`BankTransaction.adjusted_amount()` returns `amount * amount_factor`. The factor existed because two identical purchases on the same day collapsed into one stored row: same date, amount, and text produced the same hash, and `unique_reference` is unique.

## Duplicate and identity limitations

These are the main traps if the same design is reused:

- Identity ignored account. Two accounts with the same date, amount, and text could collide.
- The exists-check used date + amount + description, not `unique_reference`. A second identical movement was skipped instead of inserted.
- `amount_factor` then tried to load **one** row by `unique_reference`. The unique constraint meant only one of the identical movements could be stored, so the ledger amount was multiplied rather than represented as two rows.
- Reservations were imported with `isReservation=True`. The list UI refused “Opprett” / “Skjul” for reservations, and highlighted them.
- Because unmatched rows were deleted at the start of every sync, a reservation that disappeared from the API also disappeared from the inbox unless it had already been linked.
- Only 200 latest transactions were fetched. Older unmatched history was not backfilled.
- Failed account lookups were swallowed (`except: continue`).
- The command imported `requests`, `os`, `IntegrityError`, and `Q` without using them.

A new bank API should prefer the bank’s own immutable transaction id. If that does not exist, hash at least `account id + booked date + amount + text + bank sequence/index`.

## What the user did after import

This part is still in the codebase.

Page: `/money/bank/transactions/` (`bank_transactions`)

- Shows the latest 200 non-hidden `BankTransaction` rows for the current user.
- Sums `amount * amount_factor` for visible rows that are not yet linked.
- Actions:
  - **Rediger** — edit the imported row
  - **Opprett** — create a ledger `Transaction` or link to a similar existing one  
    Similar means same user, date ± 7 days, amount within about ± 5 %. Account is not required to match.
  - **Koblet** / **Forskjellig beløp** — open the linked ledger row
  - **Migrer** — move the ledger link from this imported row to another nearby imported row on the same account, then hide the source row. Used when a reservation was replaced by the booked transaction.
  - **Skjul** — edit form for the bank row

Creating a ledger row copies account, adjusted amount, accounting date, chosen subcategory, and a comment that defaults to the bank text.

The money toolbar link to this page is currently commented out in `money/templates/money.html`.

## Local data that remains

Still present, and useful for a future importer:

- `Account.account_id`, `account_number`, `available`, `balance`, `credit_limit`
- `BankTransaction` and its admin
- matching / migrate / hide views and templates
- `ApplicationLog`, which other commands still use

Removed:

- `money/management/commands/sbanken_api.py`
- `sbanken_sync` and the old commented account/transaction API views
- `/money/api/sync/`
- unused templates `sbanken_accounts.html` and `sbanken_transactions.html`
- profile credential fields
- `oauthlib`, `requests-oauthlib`, `requests`, and the packages that only served `requests`

Historical account names such as “Lønn Sbanken” are ordinary data and were left unchanged.

## Suggested shape for a new bank API

Keep the importer separate from matching. A new command or service only needs to:

1. Authenticate with the new bank.
2. Map remote accounts onto existing `Account.account_id` values, or introduce a clearer mapping table.
3. Upsert booked transactions by a stable bank id.
4. Represent reservations as replaceable inbox rows, without deleting unrelated unmatched history unless that refresh behaviour is still wanted.
5. Update balances if the API provides them.
6. Log a short sync summary.
7. Leave categorisation to the existing create / link / migrate screens.

Also restore a visible “sync” action and a last-run status if the feature is brought back. Store credentials outside ordinary profile text fields if possible.

Minimum remote capabilities worth checking before starting:

- list accounts with a stable account id
- list transactions with a stable transaction id, booked date, amount, text, and pending/reservation flag
- current balance / available amount
- an auth method that can run unattended from the Django process
