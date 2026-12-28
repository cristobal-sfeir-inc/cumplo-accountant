# Cumplo Accountant

Keeps each person's Cumplo portfolio up to date.

| Endpoint | Returns |
|---|---|
| `PUT /credentials` | Checks a Cumplo login and saves it encrypted |
| `DELETE /credentials?delete_portfolio=` | Removes the login, and everything that was read if asked |
| `GET /portfolio` | Balance, invested, owed and late, in one call |
| `GET /balance` | Money that isn't invested |
| `GET /portfolio/owed` | Capital and cash that haven't been received, on time and late |
| `GET /portfolio/cashflow` | Cash expected each month |
| `GET /portfolio/exposure` | Share by borrower, payer and product |
| `POST /portfolio/refresh` | Requests a new reading, at most every five minutes |
| `GET /investments?status=` | Credits |
| `GET /investments/{id}` | Installments, payments, fees and history of a credit |
| `POST`, `DELETE /investments/{id}/loss` | Marks a credit as lost, or undoes it |
| `GET /analytics/profit?from=&to=` | Profit of a period, and where it comes from |
| `GET /analytics/profit/monthly` | Profit of every month, average and median |
| `GET /analytics/return` | Yearly return after fees |
| `GET /movements` | Every movement since the first reading |

See [CLAUDE.md](CLAUDE.md) for how it works.
