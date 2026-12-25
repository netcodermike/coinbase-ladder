# Crypto Ladder

[![Python](https://img.shields.io/badge/Python-3.13-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![React](https://img.shields.io/badge/React-TypeScript-149ECA?logo=react&logoColor=white)](frontend/)
[![Flask](https://img.shields.io/badge/Flask-3.1-000000?logo=flask&logoColor=white)](https://flask.palletsprojects.com/)
[![CI](https://github.com/netcodermike/coinbase-ladder/actions/workflows/ci.yml/badge.svg)](https://github.com/netcodermike/coinbase-ladder/actions/workflows/ci.yml)

A safety-focused, local-first crypto trading workstation for Coinbase Advanced. Build percentage-based buy or sell ladders, preview single orders, monitor local price triggers, and review every exchange-bound action before it is submitted.

Crypto Ladder pairs a Python/Flask trading backend with a React + TypeScript workspace. It is designed as both a practical Windows desktop tool and a reference project for guarded financial automation: decimal-safe calculations, preview-bound submissions, restricted API capabilities, explicit confirmation, local credential storage, durable audit history, and tests that never touch a real account.

> [!CAUTION]
> This project can place real cryptocurrency orders. It is experimental software, not financial advice. Use a dedicated API key with **View + Trade only**, keep **Transfer disabled**, start with small amounts, and verify every order directly in Coinbase.

## Highlights

- **Percentage ladder builder** — paste price/percentage rows from a spreadsheet and allocate a fixed quote-currency budget across 1–200 GTC limit orders.
- **Buy and sell support** — funding checks use quote balance for buys and base-asset balance for sells.
- **Single-order ticket** — market or limit orders sized as a fixed amount or a percentage of the currently available asset.
- **Local conditional buys** — persist triggers on the PC, follow multiple products through Coinbase WebSocket prices, and submit a fresh preview-bound market buy only after a trigger is reached.
- **Emergency exit workflow** — preview selling eligible crypto balances while skipping stablecoins and positions below a configurable minimum.
- **Preview before placement** — authenticated Coinbase previews, fees, warnings, product rules, balances, and the complete immutable plan are shown before normal live execution.
- **Optional Immediate mode** — skips the UI confirmation step but never skips exchange previews, permissions, balance checks, product rules, preview binding, or journaling.
- **Windows-native secret storage** — Coinbase credentials are validated locally and stored in Windows Credential Manager, never in the repository or browser storage.
- **Live trigger grid** — newest triggers first, current and trigger prices, status, sizing, cancellation, and removable cancelled history.
- **Exchange-ready design** — provider-neutral frontend metadata and market-feed interfaces keep Coinbase-specific translation behind adapter boundaries.

## Safety model

The backend is intentionally narrower than a general Coinbase client.

| Control | Behavior |
| --- | --- |
| Local-only server | Binds to `127.0.0.1:8765`; do not expose it to a LAN or the internet. |
| Restricted credentials | Accepts ECDSA Coinbase keys and rejects keys with Transfer permission. |
| OS credential vault | Stores the saved key in Windows Credential Manager under the current Windows user. |
| Preview-bound orders | Live requests use the exact Coinbase preview ID reviewed by the application. |
| Decimal arithmetic | Prices, sizes, fees, and percentages use Python `Decimal`, not binary floating point. |
| CSRF and host checks | Mutations require a session token and accepted loopback origin/host. |
| No blind retries | An uncertain submission stops the workflow and requires manual verification. |
| Durable local audit | Non-secret intent and result events are flushed to `order-journal.jsonl`, which is gitignored. |
| Mocked tests | Automated tests generate ephemeral keys and mock all account/trading traffic. |

Sequential multi-order workflows are **not atomic**. Earlier orders can remain live if a later order fails. Market orders can fill at a worse price than their preview or trigger. Open limit orders reserve funds until filled or cancelled.

## Quick start on Windows

### Prerequisites

- Windows 10 or 11
- Python 3.13
- A modern browser
- Node.js 22+ and pnpm only when changing the React frontend

### Install

```powershell
git clone https://github.com/netcodermike/coinbase-ladder.git
cd coinbase-ladder

py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

The compiled React assets are committed, so Node.js is not required simply to run the app.

### Launch

Double-click **`Start Coinbase Ladder.cmd`**, or run:

```powershell
.\.venv\Scripts\python.exe app.py
```

Then open [http://127.0.0.1:8765](http://127.0.0.1:8765). Keep the terminal window open; closing it stops the server and local trigger monitoring.

## Connect Coinbase Advanced

1. Create a dedicated secret API key in the [Coinbase Developer Platform](https://portal.cdp.coinbase.com/api-keys/secret).
2. Select **ECDSA / ES256** and the portfolio the app should use.
3. Enable **View** and **Trade**. Leave **Transfer disabled**.
4. If using an IP allowlist, add your current public IPv4 `/32`. The app pins Coinbase HTTP calls to IPv4 while retaining normal TLS verification.
5. In the app, expand **Coinbase connection** and paste the key name plus PEM private key, or import Coinbase's downloaded JSON.
6. Select **Save & test connection**. The fields are cleared after the connection is stored.

The credential is saved as `CoinbaseLadder.Local / advanced-trade` in Windows Credential Manager. Imported key files remain wherever they were downloaded—move or delete them separately when appropriate.

## Workflows

### Ladder orders

Enter an allocation and paste two columns in `price,percent` form. A header is optional; percentages must total exactly 100. The calculator downloads public product increments and size limits, rounds buy prices down, sell prices up, and base quantity down.

Authenticated preview recalculates against private product rules, previews every row, totals estimated fees, and verifies aggregate funding. Optional side-aware cancellation targets only active orders on the same side for the selected asset's USD and USDC books. Opposite-side orders are left untouched.

### Single buy or sell

The React ticket supports market and Good 'Til Cancelled limit orders. Fixed sizing uses quote currency for buys and base units for sells. Percentage sizing uses the currently available quote balance for buys or crypto balance for sells.

### Local conditional buys

With **BUY + LIMIT**, **Hold and monitor locally** is on by default. The trigger is stored in `instance/local-orders.sqlite3`; no Coinbase limit order is created. Each trigger can use its own fixed USD/USDC amount or percentage of the balance available when it fires.

The server subscribes to Coinbase's public ticker WebSocket for all armed products. At or below the configured price, it atomically claims the trigger, reloads the current balance, requests a fresh market-buy preview, checks Trade permission and funding again, and submits the preview-bound order. Trigger execution is serialized so simultaneous percentage orders do not intentionally size against the same pre-order balance.

Monitoring works only while the app is running. A restart during execution marks the trigger uncertain instead of retrying it. Cancelling an armed trigger is local-only and sends nothing to Coinbase.

### Emergency market exit

The emergency workflow scans available balances, excludes fiat and common stablecoins, chooses an online USD or USDC market, and previews eligible sales. Its minimum estimated position value is configurable and defaults to **$10.00**. It does not cancel open orders or sell funds reserved by them.

Execution reloads every previewed balance before the first submission and stops on the first rejection or uncertain result. Review skipped assets and verify all fills directly in Coinbase.

## Architecture

```mermaid
flowchart LR
    UI[React + TypeScript workspace] --> API[Flask loopback API]
    Legacy[HTML/CSS/JS ladder] --> API
    API --> Guard[Validation + preview plans]
    Guard --> Adapter[Exchange adapter boundary]
    Adapter --> CB[Coinbase Advanced REST]
    WS[Coinbase ticker WebSocket] --> Monitor[Local trigger monitor]
    Monitor --> DB[(SQLite trigger store)]
    Monitor --> Guard
    API --> Vault[Windows Credential Manager]
    API --> Journal[Local JSONL audit]
```

Key modules:

- [`ladder.py`](ladder.py) — pure CSV parsing, validation, rounding, and allocation math.
- [`app.py`](app.py) — loopback Flask API, session-bound preview plans, and guarded workflows.
- [`connection.py`](connection.py) — ECDSA validation, Windows Credential Manager, restricted Coinbase clients, and diagnostics redaction.
- [`conditional_orders.py`](conditional_orders.py) — SQLite-backed trigger state machine, WebSocket monitoring, and serialized execution.
- [`exchange_registry.py`](exchange_registry.py) — capabilities and active exchange metadata.
- [`frontend/`](frontend/) — React, TypeScript, Vite, and Vitest source.
- [`frontend/src/exchanges/`](frontend/src/exchanges/) — browser market-data adapters behind a common interface.
- [`templates/`](templates/) and [`static/`](static/) — Flask shell, established ladder UI, and compiled React assets.

## Development

### Python tests

```powershell
.\.venv\Scripts\python.exe -m unittest discover -v
```

All Coinbase account and order operations are mocked. No test requires a real API key or funded account.

### React workspace

```powershell
cd frontend
corepack enable
pnpm install --frozen-lockfile
pnpm test
pnpm run build
```

`pnpm run dev` starts Vite and proxies `/api` to Flask on `127.0.0.1:8765`. Production builds are emitted to `static/react` for the normal Flask/Windows launcher.

### Visual Studio

Visual Studio 2026 can open the repository folder directly. Install the **Python development** workload with Python web support and the JavaScript/TypeScript tooling. Use `app.py` as the Flask startup target and the scripts in `frontend/package.json` for frontend development.

## Adding another exchange

Coinbase Advanced is currently the only enabled exchange and remains the default. The extension path is deliberately explicit:

1. Register capability and display metadata in `exchange_registry.py`.
2. Implement the frontend market-data adapter under `frontend/src/exchanges/`.
3. Implement credential validation, product-rule translation, previews, balances, and placement behind a backend adapter.
4. Add mocked contract tests for every supported capability and failure state.
5. Keep exchange-specific payloads out of React components and core ladder arithmetic.

## Local data and repository hygiene

The `.gitignore` excludes virtual environments, Python caches, `.env` files, common Coinbase key exports, PEM/key files, the SQLite instance directory, Node dependencies, and `order-journal.jsonl`. Never commit downloaded API keys, Windows Credential Manager exports, or real financial activity logs.

Display prices are formatted to two decimal places; exact decimal values remain intact for input, confirmation phrases, exchange submissions, and CSV export.

## Project status

Crypto Ladder is under active development. Coinbase Advanced is the current execution provider; the adapter structure is groundwork, not a claim of multi-exchange trading support today. Review the source and test in a controlled environment before relying on it.

Useful Coinbase references:

- [Advanced Trade SDK](https://docs.cdp.coinbase.com/coinbase-app/advanced-trade-apis/sdk)
- [API key authentication](https://docs.cdp.coinbase.com/coinbase-app/authentication-authorization/api-key-authentication)
- [Preview Orders](https://docs.cdp.coinbase.com/api-reference/advanced-trade-api/rest-api/orders/preview-orders)
- [Create Order](https://docs.cdp.coinbase.com/api-reference/advanced-trade-api/rest-api/orders/create-order)
- [List Orders](https://docs.cdp.coinbase.com/api-reference/advanced-trade-api/rest-api/orders/list-orders)
- [Cancel Orders](https://docs.cdp.coinbase.com/api-reference/advanced-trade-api/rest-api/orders/cancel-orders)

---

Built as a local-first trading tool and a portfolio project demonstrating full-stack engineering, API integration, concurrency, secure credential handling, defensive validation, and testable financial workflows.

## Market ranking details

GET /api/markets now includes quote_volume_24h per asset as a decimal string or null. It uses the largest eligible USD or USDC quote volume, counting aliases once.
