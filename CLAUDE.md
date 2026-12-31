# cumplo-accountant

## Overview
FastAPI service that keeps each person's Cumplo portfolio: balance, money owed, credits and movements. It's the only one
that knows their passwords. It runs in Santiago (`southamerica-west1`) because **Cumplo answers 403 to other countries**.

## Architecture
- `ports/`: what the business logic needs. `AccountSource` reads accounts, `Vault` keeps the access to them, `Ledger`
  keeps the portfolios and `SyncQueue` requests readings.
- `integrations/cumplo/`: nothing outside it knows Cumplo's format. It can only log in and read.
- `integrations/firestore/`: database `accounts`, which only this service can open.
- `business/`: `sync.py` decides what to read and keep, `portfolio.py` and `profit.py` calculate, `connection.py` connects accounts.
- Routes never call Cumplo, except `PUT /credentials`. They answer from the last reading, with `as_of` and `stale`.

## How a reading works
1. Cloud Scheduler publishes `accounts.sync` every hour. `POST /sync/all` publishes one `account.sync` per person.
2. `POST /sync` reads the whole list, the totals and the movements, and the detail of the credits that may have changed.
3. If four minutes weren't enough, it publishes another `account.sync` and continues there.

## Rules
- **Never log in twice for the same reason.** Reads are repeated when Cumplo fails, logins never are. Only a 401 from the
  login marks a password as wrong, and then nothing tries again until the person sends another one.
- **Nothing that was read is ever deleted** by a reading. An incomplete answer is an error, not an empty portfolio.
- **Profit subtracts the entry fee**, which Cumplo charges when investing and never shows in the payments. It's
  `comision_entrada`, or `comision_cumplo` before 2025. Checked against the monthly statements of 2024 to 2026.
- **Only payments that appear after the first reading of a credit are announced** (`seen_at`). Each is announced on
  every reading for 3 days, and herald sends it once.
- **Only credits that appear after the first reading of the account are announced as new investments** (`appeared_at`),
  whoever made them, once their schedule is known.
- The date of a payment is its UTC date. Converting it to Chile's time moves half of them to the day before.
- Don't use Cumplo's totals for a credit. They're wrong in old ones and leave late interest out of the newer ones.
- Finished credits still show `capital_insoluto`. Use `Credit.owed`.
- The HTTP client must not remember cookies, because it's shared by everybody.
- Never write emails, passwords, RUTs or addresses to the logs. Errors name fields, not values.

## Cumplo's quirks
- A detail needs the status of the credit in its path, or it answers 400. So does a page of movements after the last one.
- `inversion.id` comes empty in credits since 2025. Details are matched by operation.
- Credits before 2025 have no schedule, no VAT and no status history.
- `fine_amount` is part of the late interest, not another discount.
- Movements only go back some months, so older ones exist only in our database.

## Build & Run
- Install deps: `poetry install`
- Auto-fix lint + format: `make format`. Verify (CI gate): `make lint`
- Tests: `poetry run pytest`. With the Firestore emulator: `make integration`

## Git Workflow
- Branch prefixes: `feat/`, `fix/`, `chore/`, `ci/`. Conventional-commit subjects. `master` needs a PR.
- Images are built by `cloudbuild.yaml` on every push to `master`, without stored credentials.
- This repository is public. Never commit real answers from Cumplo: `tests/fake_cumplo.py` invents everything.
