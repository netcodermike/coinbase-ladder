"""Persistent local conditional orders and Coinbase WebSocket monitoring."""
from __future__ import annotations

import json
import queue
import re
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Callable

from coinbase.websocket import WSClient
from requests.exceptions import RequestException

import connection
from ladder import Rules, floor_step, number, plain


ACTIVE = "ARMED"
FINAL_STATES = {"PLACED", "REJECTED", "FAILED", "UNCERTAIN", "CANCELLED"}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def products_match(requested: str, received: str) -> bool:
    if requested == received:
        return True
    requested_parts = requested.split('-')
    received_parts = received.split('-')
    return (len(requested_parts) == 2 and len(received_parts) == 2
            and requested_parts[0] == received_parts[0]
            and requested_parts[1] in {'USD', 'USDC'}
            and received_parts[1] in {'USD', 'USDC'})


class LocalOrderStore:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._initialize()

    def _connect(self):
        database = sqlite3.connect(self.path, timeout=10)
        database.row_factory = sqlite3.Row
        database.execute('PRAGMA journal_mode=WAL')
        database.execute('PRAGMA busy_timeout=10000')
        return database

    @contextmanager
    def _database(self):
        database = self._connect()
        try:
            with database:
                yield database
        finally:
            database.close()

    def _initialize(self):
        with self._database() as database:
            database.execute('''CREATE TABLE IF NOT EXISTS local_orders (
                id TEXT PRIMARY KEY,
                exchange TEXT NOT NULL,
                product TEXT NOT NULL,
                side TEXT NOT NULL,
                trigger_price TEXT NOT NULL,
                size_mode TEXT NOT NULL,
                size_value TEXT NOT NULL,
                funding_currency TEXT NOT NULL,
                credential_id TEXT NOT NULL,
                status TEXT NOT NULL,
                current_price TEXT,
                price_updated_at TEXT,
                created_at TEXT NOT NULL,
                triggered_at TEXT,
                completed_at TEXT,
                order_id TEXT,
                detail TEXT NOT NULL DEFAULT ''
            )''')
            database.execute("UPDATE local_orders SET status='UNCERTAIN', completed_at=?, "
                             "detail='App restarted during execution. Verify the exchange before taking action.' "
                             "WHERE status='EXECUTING'", (utc_now(),))

    @staticmethod
    def _public(row) -> dict:
        result = dict(row)
        result.pop('credential_id', None)
        return result

    def create(self, *, product: str, trigger_price: str, size_mode: str, size_value: str,
               funding_currency: str, credential_id: str) -> dict:
        order_id = secrets.token_urlsafe(18)
        created = utc_now()
        with self._lock, self._database() as database:
            database.execute('''INSERT INTO local_orders
                (id, exchange, product, side, trigger_price, size_mode, size_value,
                 funding_currency, credential_id, status, created_at, detail)
                VALUES (?, 'coinbase', ?, 'BUY', ?, ?, ?, ?, ?, 'ARMED', ?, ?)''',
                (order_id, product, trigger_price, size_mode, size_value, funding_currency,
                 credential_id, created, 'Waiting for a live price at or below the trigger.'))
        return self.get(order_id)

    def get(self, order_id: str, include_private: bool = False) -> dict | None:
        with self._database() as database:
            row = database.execute('SELECT * FROM local_orders WHERE id=?', (order_id,)).fetchone()
        if row is None:
            return None
        return dict(row) if include_private else self._public(row)

    def list(self) -> list[dict]:
        with self._database() as database:
            rows = database.execute('SELECT * FROM local_orders ORDER BY created_at DESC').fetchall()
        return [self._public(row) for row in rows]

    def active_products(self) -> list[str]:
        with self._database() as database:
            rows = database.execute("SELECT DISTINCT product FROM local_orders WHERE status='ARMED' ORDER BY product").fetchall()
        return [row['product'] for row in rows]

    def apply_price(self, received_product: str, price: Decimal) -> list[str]:
        """Update matching prices and atomically claim every reached trigger."""
        claimed = []
        stamp = utc_now()
        with self._lock, self._database() as database:
            database.execute('BEGIN IMMEDIATE')
            rows = database.execute("SELECT id, product, trigger_price FROM local_orders WHERE status='ARMED'").fetchall()
            for row in rows:
                if not products_match(row['product'], received_product):
                    continue
                database.execute('UPDATE local_orders SET current_price=?, price_updated_at=? WHERE id=?',
                                 (plain(price), stamp, row['id']))
                if price <= Decimal(row['trigger_price']):
                    changed = database.execute(
                        "UPDATE local_orders SET status='EXECUTING', triggered_at=?, detail=? "
                        "WHERE id=? AND status='ARMED'",
                        (stamp, 'Trigger reached; preparing a preview-bound market buy.', row['id'])).rowcount
                    if changed:
                        claimed.append(row['id'])
            database.commit()
        return claimed

    def cancel(self, order_id: str) -> bool:
        with self._lock, self._database() as database:
            changed = database.execute(
                "UPDATE local_orders SET status='CANCELLED', completed_at=?, detail='Cancelled locally; no order was submitted.' "
                "WHERE id=? AND status='ARMED'", (utc_now(), order_id)).rowcount
        return changed == 1

    def remove_cancelled(self, order_id: str) -> bool:
        """Permanently remove one cancelled trigger, never an active or executed order."""
        with self._lock, self._database() as database:
            changed = database.execute(
                "DELETE FROM local_orders WHERE id=? AND status='CANCELLED'", (order_id,)).rowcount
        return changed == 1

    def remove_all_cancelled(self) -> int:
        """Permanently remove all cancelled triggers and return the number removed."""
        with self._lock, self._database() as database:
            changed = database.execute(
                "DELETE FROM local_orders WHERE status='CANCELLED'").rowcount
        return changed

    def finish(self, order_id: str, status: str, detail: str, exchange_order_id: str | None = None):
        if status not in FINAL_STATES:
            raise ValueError('Invalid local order result state.')
        with self._lock, self._database() as database:
            database.execute('UPDATE local_orders SET status=?, detail=?, order_id=?, completed_at=? WHERE id=?',
                             (status, detail[:500], exchange_order_id, utc_now(), order_id))


def _available_balance(client, currency: str) -> Decimal:
    total = Decimal(0)
    cursor = None
    for _ in range(10):
        page = client.get_accounts(limit=250, cursor=cursor).to_dict()
        accounts = page.get('accounts')
        if not isinstance(accounts, list):
            raise ValueError('Exchange returned an incomplete account balance response.')
        for account in accounts:
            if not isinstance(account, dict) or account.get('currency') != currency:
                continue
            if account.get('active') is False or account.get('ready') is False:
                continue
            balance = account.get('available_balance')
            if isinstance(balance, dict) and balance.get('currency') == currency:
                total += number(balance.get('value', ''), 'Available balance', allow_zero=True)
        if page.get('has_next') is not True:
            return total
        cursor = page.get('cursor')
        if not isinstance(cursor, str) or not cursor:
            break
    raise ValueError('Could not verify the complete available balance from the exchange.')


def _preview_errors(response: dict) -> list[str]:
    values = response.get('errs')
    if not isinstance(values, list):
        return ['INCOMPLETE_PREVIEW']
    return [value if isinstance(value, str) and re.fullmatch(r'[A-Z0-9_ -]{1,160}', value)
            else 'UNRECOGNIZED_PREVIEW_ERROR' for value in values]


class ConditionalOrderMonitor:
    def __init__(self, store: LocalOrderStore, journal: Callable[..., None]):
        self.store = store
        self.journal = journal
        self.stop_event = threading.Event()
        self.work = queue.Queue()
        self._monitor_thread = None
        self._worker_thread = None
        self._state_lock = threading.Lock()
        self._connected = False
        self._detail = 'Starting local-order monitor.'
        self._products: list[str] = []

    def start(self):
        if self._monitor_thread and self._monitor_thread.is_alive():
            return
        self.stop_event.clear()
        self._worker_thread = threading.Thread(target=self._worker, name='local-order-worker', daemon=True)
        self._monitor_thread = threading.Thread(target=self._run, name='local-order-websocket', daemon=True)
        self._worker_thread.start()
        self._monitor_thread.start()

    def snapshot(self) -> dict:
        with self._state_lock:
            return {'running': bool(self._monitor_thread and self._monitor_thread.is_alive()),
                    'connected': self._connected, 'detail': self._detail,
                    'products': list(self._products)}

    def _set_state(self, connected: bool, detail: str, products: list[str] | None = None):
        with self._state_lock:
            self._connected = connected
            self._detail = detail
            if products is not None:
                self._products = list(products)

    def _on_message(self, message: str):
        try:
            payload = json.loads(message)
            if payload.get('channel') != 'ticker':
                return
            for event in payload.get('events', []):
                for ticker in event.get('tickers', []):
                    product = ticker.get('product_id')
                    raw_price = ticker.get('price')
                    if not isinstance(product, str) or not isinstance(raw_price, str):
                        continue
                    price = number(raw_price, 'Ticker price')
                    for order_id in self.store.apply_price(product, price):
                        self.work.put(order_id)
        except (ValueError, TypeError, json.JSONDecodeError):
            return

    def _run(self):
        while not self.stop_event.is_set():
            products = self.store.active_products()
            if not products:
                self._set_state(False, 'No armed local orders.', [])
                self.stop_event.wait(1)
                continue
            client = None
            try:
                self._set_state(False, 'Connecting to the public price feed…', products)
                client = WSClient(api_key=None, api_secret=None, on_message=self._on_message,
                                  on_open=lambda: self._set_state(True, 'Receiving live prices.', products),
                                  retry=True)
                client.open()
                client.ticker(product_ids=products)
                client.heartbeats()
                while not self.stop_event.wait(1):
                    client.raise_background_exception()
                    if self.store.active_products() != products:
                        break
            except Exception:
                self._set_state(False, 'Price feed disconnected; retrying automatically.', products)
                self.stop_event.wait(2)
            finally:
                if client is not None:
                    try:
                        client.close()
                    except Exception:
                        pass

    def _worker(self):
        while not self.stop_event.is_set():
            try:
                order_id = self.work.get(timeout=1)
            except queue.Empty:
                continue
            try:
                self._execute(order_id)
            finally:
                self.work.task_done()

    def _execute(self, local_order_id: str):
        order = self.store.get(local_order_id, include_private=True)
        if not order or order['status'] != 'EXECUTING':
            return
        intent = dict(local_order_id=local_order_id, product=order['product'], side='BUY',
                      trigger_price=order['trigger_price'], size_mode=order['size_mode'],
                      size_value=order['size_value'])
        try:
            credentials = connection.load_credentials()
            if credentials is None:
                raise ValueError('No exchange credentials are saved.')
            if connection.credential_id(credentials) != order['credential_id']:
                raise ValueError('The saved exchange connection changed after this trigger was armed.')
            with connection.client_for(credentials) as preview_client:
                permission = connection.permissions(preview_client)
                if not permission['can_trade']:
                    raise ValueError('The saved exchange key no longer has Trade permission.')
                rules = Rules.from_coinbase(order['product'], preview_client.get_product(order['product']).to_dict())
                available = _available_balance(preview_client, order['funding_currency'])
                requested = Decimal(order['size_value'])
                source = available * requested / 100 if order['size_mode'] == 'PERCENT' else requested
                quote_size = floor_step(source, rules.quote_step)
                if not rules.quote_min <= quote_size <= rules.quote_max:
                    raise ValueError('The trigger amount is outside this market’s current order limits.')
                preview = preview_client.preview_market_order_buy(
                    product_id=order['product'], quote_size=plain(quote_size)).to_dict()
                errors = _preview_errors(preview)
                warnings = preview.get('warning', [])
                preview_id = preview.get('preview_id')
                if errors:
                    raise ValueError('Exchange rejected the market preview: ' + ', '.join(errors))
                if warnings:
                    raise ValueError('Exchange returned a market-preview warning; nothing was submitted.')
                if not isinstance(preview_id, str) or re.fullmatch(r'[A-Za-z0-9_-]{1,128}', preview_id) is None:
                    raise ValueError('Exchange did not return a valid preview ID.')
            client_order_id = secrets.token_hex(16)
            self.journal('local_trigger_order_intent', quote_size=plain(quote_size),
                         client_order_id=client_order_id, **intent)
            with connection.trading_client_for(credentials) as trading_client:
                permission = connection.permissions(trading_client)
                if not permission['can_trade']:
                    raise ValueError('The saved exchange key no longer has Trade permission.')
                current = _available_balance(trading_client, order['funding_currency'])
                if current < quote_size:
                    raise ValueError('Available balance decreased after preview; nothing was submitted.')
                try:
                    response = trading_client.create_previewed_market_buy(
                        client_order_id, order['product'], plain(quote_size), preview_id).to_dict()
                except RequestException:
                    detail = 'Submission outcome is unknown. Verify Coinbase before taking any further action.'
                    self.store.finish(local_order_id, 'UNCERTAIN', detail)
                    self.journal('local_trigger_order_uncertain', quote_size=plain(quote_size),
                                 client_order_id=client_order_id, **intent)
                    return
            if response.get('success') is True:
                success = response.get('success_response')
                exchange_order_id = success.get('order_id') if isinstance(success, dict) else None
                if isinstance(exchange_order_id, str) and exchange_order_id:
                    detail = f"Triggered market buy submitted for {plain(quote_size)} {order['funding_currency']}."
                    self.store.finish(local_order_id, 'PLACED', detail, exchange_order_id)
                    self.journal('local_trigger_order_placed', order_id=exchange_order_id,
                                 quote_size=plain(quote_size), client_order_id=client_order_id, **intent)
                    return
                self.store.finish(local_order_id, 'UNCERTAIN', 'Exchange reported success without an order ID. Verify Coinbase.')
                return
            failure = response.get('error_response')
            code = failure.get('error') if isinstance(failure, dict) else 'UNKNOWN_REJECTION'
            detail = f'Exchange rejected the triggered market order: {code}.'
            self.store.finish(local_order_id, 'REJECTED', detail)
            self.journal('local_trigger_order_rejected', code=code, **intent)
        except Exception as error:
            # Never persist SDK exception text. Validation errors are authored locally.
            detail = str(error) if isinstance(error, ValueError) else 'Could not execute the triggered order safely.'
            self.store.finish(local_order_id, 'FAILED', detail)
            self.journal('local_trigger_order_failed', detail=detail, **intent)
