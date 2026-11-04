"""Local ladder calculator with preview-bound, explicitly confirmed live orders."""
import json
import os
from pathlib import Path
import re
import secrets
import time
import threading
from decimal import Decimal, localcontext
from functools import wraps
from datetime import datetime, timezone

from coinbase.rest import RESTClient
from flask import Flask, abort, jsonify, render_template, request, session
from requests.exceptions import RequestException

from ladder import Rules, calculate, ceil_step, floor_step, number, parse_ladder, plain
import connection
from transport import use_coinbase_ipv4
from markets import get_catalog
from exchange_registry import ACTIVE_EXCHANGE, EXCHANGES
from conditional_orders import ConditionalOrderMonitor, LocalOrderStore

app = Flask(__name__)
app.config.update(SECRET_KEY=secrets.token_hex(32), MAX_CONTENT_LENGTH=65536,
                  SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Strict",
                  TRUSTED_HOSTS=["127.0.0.1", "localhost"])
plans = {}
liquidation_plans = {}
trade_plans = {}
local_trigger_plans = {}
plans_lock = threading.RLock()
JOURNAL_PATH = Path(__file__).with_name('order-journal.jsonl')
PLAN_TTL = 600
ACTIVE_ORDER_STATUSES = ['PENDING', 'OPEN', 'QUEUED', 'CANCEL_QUEUED', 'EDIT_QUEUED']
LIQUIDATION_EXCLUSIONS = {'USD', 'USDC', 'USDT', 'DAI', 'EUR', 'GBP', 'PYUSD'}
LIQUIDATION_CONFIRMATION = 'SELL ALL PREVIEWED CRYPTO AT MARKET'
LIQUIDATION_MINIMUM_DEFAULT = Decimal('10')
TRADE_CONFIRMATION_PREFIX = 'PLACE PREVIEWED'
LOCAL_TRIGGER_CONFIRMATION_PREFIX = 'ARM LOCAL BUY'


@app.before_request
def protect_mutations():
    if request.method != 'POST':
        return
    expected = session.get('csrf', '')
    if not expected or not secrets.compare_digest(expected, request.headers.get('X-CSRF-Token', '')):
        abort(403)
    if request.headers.get('Origin') not in (None, 'http://127.0.0.1:8765', 'http://localhost:8765'):
        abort(403)


def safe_api(function):
    @wraps(function)
    def wrapped(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except ValueError as error:
            return jsonify(error=str(error)), 400
        except RequestException as error:
            status = getattr(error.response, 'status_code', None)
            detail = {401: 'Coinbase rejected authentication. The ECDSA private key passed local format validation.',
                      403: 'Coinbase denied access. Check key permissions, portfolio, and IP restrictions.',
                      429: 'Coinbase rate limit reached. Wait briefly and preview again.'}.get(status,
                      'Coinbase could not complete the request. Check your connection and try again.')
            return jsonify(error=detail + ' ' + connection.authentication_diagnostic(error)), 502
        except Exception:
            # Never send SDK exception text, credentials, or JWTs to the page or log.
            return jsonify(error='Could not complete the operation. Check that Windows Credential Manager is available and your key is valid.'), 500
    return wrapped


def json_body():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ValueError('Expected a JSON object.')
    return data


def validate_inputs(data):
    product = str(data.get('product', '')).strip().upper()
    if not re.fullmatch(r'[A-Z0-9]{1,16}-[A-Z0-9]{1,16}', product):
        raise ValueError('Use a product such as SUI-USD or BTC-USD.')
    number(data.get('budget', ''), 'Order budget')
    parse_ladder(data.get('ladder', ''))
    side = str(data.get('side', 'BUY')).strip().upper()
    if side not in ('BUY', 'SELL'):
        raise ValueError('Choose BUY or SELL.')
    return product, side


def require_credentials():
    credentials = connection.load_credentials()
    if credentials is None:
        raise ValueError('Connect Coinbase first using the connection panel.')
    return credentials


def journal(event, **fields):
    """Durably record non-secret order intent/results before returning to the browser."""
    record = dict(event=event, at=datetime.now(timezone.utc).isoformat(), **fields)
    with JOURNAL_PATH.open('a', encoding='utf-8') as output:
        output.write(json.dumps(record, separators=(',', ':'), sort_keys=True) + '\n')
        output.flush()
        os.fsync(output.fileno())


local_order_store = LocalOrderStore(Path(app.instance_path) / 'local-orders.sqlite3')
conditional_monitor = ConditionalOrderMonitor(local_order_store, journal)


def available_currency_balance(client, currency):
    total = Decimal(0)
    cursor = None
    for _ in range(10):
        page = client.get_accounts(limit=250, cursor=cursor).to_dict()
        accounts = page.get('accounts')
        if not isinstance(accounts, list):
            raise ValueError('Coinbase returned an incomplete account balance response.')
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
    raise ValueError('Could not verify the complete available balance from Coinbase.')


def available_crypto_balances(client):
    """Return positive, available non-cash balances aggregated by currency."""
    totals = {}
    cursor = None
    for _ in range(10):
        page = client.get_accounts(limit=250, cursor=cursor).to_dict()
        accounts = page.get('accounts')
        if not isinstance(accounts, list):
            raise ValueError('Coinbase returned an incomplete account balance response.')
        for account in accounts:
            if not isinstance(account, dict) or account.get('active') is False or account.get('ready') is False:
                continue
            currency = account.get('currency')
            balance = account.get('available_balance')
            if (not isinstance(currency, str) or re.fullmatch(r'[A-Z0-9]{1,16}', currency) is None
                    or currency in LIQUIDATION_EXCLUSIONS or not isinstance(balance, dict)
                    or balance.get('currency') != currency):
                continue
            amount = number(balance.get('value', ''), 'Available balance', allow_zero=True)
            if amount > 0:
                totals[currency] = totals.get(currency, Decimal(0)) + amount
        if page.get('has_next') is not True:
            return totals
        cursor = page.get('cursor')
        if not isinstance(cursor, str) or not cursor:
            break
    raise ValueError('Could not verify the complete available balance from Coinbase.')


def open_spot_orders_for_asset(client, asset, side):
    """Return active orders of one side on USD/USDC spot books for a base asset."""
    if re.fullmatch(r'[A-Z0-9]{1,16}', asset) is None:
        raise ValueError('Invalid cancellation asset.')
    if side not in ('BUY', 'SELL'):
        raise ValueError('Invalid cancellation side.')
    found = {}
    products = [f'{asset}-USD', f'{asset}-USDC']
    # Coinbase rejects asset_filters for active orders and accepts only one active
    # status per request, so query every active status separately and deduplicate.
    for requested_status in ACTIVE_ORDER_STATUSES:
        cursor = None
        for _ in range(20):
            page = client.list_orders(product_ids=products, product_type='SPOT',
                                      order_status=[requested_status], order_side=side,
                                      limit=100, cursor=cursor).to_dict()
            orders = page.get('orders')
            if not isinstance(orders, list):
                raise ValueError('Coinbase returned an incomplete open-order response.')
            for order in orders:
                if not isinstance(order, dict):
                    continue
                product = order.get('product_id')
                order_id = order.get('order_id')
                status = order.get('status')
                if (isinstance(product, str) and product in products
                        and order.get('side') == side and status == requested_status
                        and isinstance(order_id, str)
                        and re.fullmatch(r'[A-Za-z0-9-]{1,128}', order_id)):
                    found[order_id] = product
            if page.get('has_next') is not True:
                break
            cursor = page.get('cursor')
            if not isinstance(cursor, str) or not cursor:
                raise ValueError('Could not verify the complete open-order list from Coinbase.')
        else:
            raise ValueError('Could not verify the complete open-order list from Coinbase.')
    return found


def get_plan(plan_id):
    if not isinstance(plan_id, str):
        raise ValueError('Start a new Coinbase preview.')
    with plans_lock:
        plan = plans.get(plan_id)
    if plan is None or plan['owner'] != session['csrf'] or time.monotonic() - plan['created'] > PLAN_TTL:
        raise ValueError('Preview expired. Start a new Coinbase preview.')
    return plan


def get_liquidation_plan(plan_id):
    if not isinstance(plan_id, str):
        raise ValueError('Start a new sell-all preview.')
    with plans_lock:
        plan = liquidation_plans.get(plan_id)
    if plan is None or plan['owner'] != session['csrf'] or time.monotonic() - plan['created'] > PLAN_TTL:
        raise ValueError('Sell-all preview expired. Start a new preview.')
    return plan


def get_local_trigger_plan(plan_id):
    if not isinstance(plan_id, str):
        raise ValueError('Start a new local-trigger preview.')
    with plans_lock:
        plan = local_trigger_plans.get(plan_id)
    if plan is None or plan['owner'] != session['csrf'] or time.monotonic() - plan['created'] > PLAN_TTL:
        raise ValueError('Local-trigger preview expired. Start a new preview.')
    return plan


def get_trade_plan(plan_id):
    if not isinstance(plan_id, str):
        raise ValueError('Start a new order preview.')
    with plans_lock:
        plan = trade_plans.get(plan_id)
    if plan is None or plan['owner'] != session['csrf'] or time.monotonic() - plan['created'] > PLAN_TTL:
        raise ValueError('Order preview expired. Start a new preview.')
    return plan


@app.after_request
def headers(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self'; style-src 'self'; "
        "connect-src 'self' wss://advanced-trade-ws.coinbase.com; img-src 'self' data:; "
        "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
    return response


@app.get("/")
def index():
    session.setdefault("csrf", secrets.token_urlsafe(32))
    return render_template("index.html", csrf=session["csrf"])


@app.post("/api/calculate")
def preview():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(error="Expected a JSON object."), 400
    try:
        product = str(data.get("product", "")).strip().upper()
        if not re.fullmatch(r"[A-Z0-9]{1,16}-[A-Z0-9]{1,16}", product):
            raise ValueError("Use a product such as SUI-USD or BTC-USD.")
        # Validate user data before contacting Coinbase.
        number(data.get("budget", ""), "Order budget")
        parse_ladder(data.get("ladder", ""))
        side = str(data.get("side", "BUY")).strip().upper()
        if side not in ("BUY", "SELL"):
            raise ValueError("Choose BUY or SELL.")
        mode = data.get("mode")
        if mode == "demo":
            rules = Rules.demo(product)
        elif mode == "public":
            # Explicit None prevents using the SDK's environment-variable defaults.
            client = use_coinbase_ipv4(RESTClient(api_key=None, api_secret=None, timeout=15))
            try:
                product_data = client.get_public_product(product).to_dict()
            finally:
                client.session.close()
            rules = Rules.from_coinbase(product, product_data)
        else:
            raise ValueError("Choose demo or Coinbase public rules.")
        result = calculate(data.get("ladder", ""), data.get("budget", ""), rules, side)
        result["calculated_at"] = datetime.now(timezone.utc).isoformat()
        result["mode"] = mode
        return jsonify(result)
    except ValueError as error:
        return jsonify(error=str(error)), 400
    except RequestException:
        return jsonify(error="Could not fetch Coinbase product rules. Check the product, connection, and Coinbase availability, then retry. Demo mode remains available."), 502


@app.get('/api/markets')
def market_catalog():
    try:
        return jsonify(get_catalog())
    except (RequestException, ValueError):
        return jsonify(error='Could not refresh Coinbase markets. Retry when connected; no ranking is available.'), 502


@app.get('/api/exchanges')
def exchanges():
    return jsonify(active=ACTIVE_EXCHANGE.id,
                   exchanges=[adapter.public_metadata() for adapter in EXCHANGES.values()])


@app.get('/api/exchange/status')
@safe_api
def exchange_status():
    credentials = connection.load_credentials()
    return jsonify(saved=credentials is not None, exchange=ACTIVE_EXCHANGE.public_metadata())


@app.post('/api/connection/status')
@safe_api
def connection_status():
    credentials = connection.load_credentials()
    return jsonify(saved=credentials is not None)


@app.post('/api/connection/save')
@safe_api
def connect():
    data = json_body()
    credentials = connection.validate_credentials(data.get('key_name'), data.get('private_key'))
    with connection.client_for(credentials) as client:
        result = connection.permissions(client)
    connection.save_credentials(credentials)
    with plans_lock:
        plans.clear()
        liquidation_plans.clear()
        local_trigger_plans.clear()
    return jsonify(saved=True, tested=True, permissions=result)


@app.post('/api/connection/test')
@safe_api
def test_connection():
    with connection.client_for(require_credentials()) as client:
        result = connection.permissions(client)
    return jsonify(saved=True, tested=True, permissions=result)


@app.post('/api/connection/forget')
@safe_api
def forget_connection():
    connection.forget_credentials()
    with plans_lock:
        plans.clear()
        liquidation_plans.clear()
        trade_plans.clear()
        local_trigger_plans.clear()
    return jsonify(saved=False)


def safe_preview_messages(values):
    if not isinstance(values, list):
        return ['Coinbase returned an incomplete preview response.']
    return [value if isinstance(value, str) and re.fullmatch(r'[A-Z0-9_ -]{1,160}', value)
            else 'Coinbase returned a preview message.' for value in values]


def immediate_choice(data):
    immediate = data.get('immediate', False)
    if type(immediate) is not bool:
        raise ValueError('Immediate mode must be on or off.')
    return immediate


def optional_preview_decimal(response, key, label):
    value = response.get(key)
    if value in (None, ''):
        return None
    return number(value, label, allow_zero=True)


@app.get('/api/local-orders')
@safe_api
def list_local_orders():
    return jsonify(orders=local_order_store.list(), monitor=conditional_monitor.snapshot())


@app.post('/api/local-orders/preview')
@safe_api
def preview_local_order():
    data = json_body()
    product = str(data.get('product', '')).strip().upper()
    if re.fullmatch(r'[A-Z0-9]{1,16}-[A-Z0-9]{1,16}', product) is None:
        raise ValueError('Use a product such as BTC-USD or NEAR-USDC.')
    if str(data.get('side', '')).strip().upper() != 'BUY':
        raise ValueError('Local conditional orders currently support BUY orders only.')
    if str(data.get('order_type', '')).strip().upper() != 'LIMIT':
        raise ValueError('Choose LIMIT to create a local conditional order.')
    immediate = immediate_choice(data)
    size_mode = str(data.get('size_mode', '')).strip().upper()
    if size_mode not in ('AMOUNT', 'PERCENT'):
        raise ValueError('Choose a fixed amount or percentage.')
    requested = number(data.get('size', ''), 'Order amount')
    if size_mode == 'PERCENT' and requested > 100:
        raise ValueError('Percentage cannot exceed 100.')
    entered_trigger = number(data.get('limit_price', ''), 'Trigger price')
    credentials = require_credentials()
    with connection.client_for(credentials) as client:
        permission = connection.permissions(client)
        if not permission['can_trade']:
            raise ValueError('The saved Coinbase key does not have Trade permission.')
        rules = Rules.from_coinbase(product, client.get_product(product).to_dict())
        trigger_price = floor_step(entered_trigger, rules.price_step)
        if trigger_price <= 0:
            raise ValueError('Trigger price rounds to zero.')
        quote = product.split('-')[1]
        available = available_currency_balance(client, quote)
        source_amount = available * requested / 100 if size_mode == 'PERCENT' else requested
        rounded_source = floor_step(source_amount, rules.quote_step)
        if rounded_source > available:
            raise ValueError(f'Only {plain(available)} {quote} is currently available.')
        if not rules.quote_min <= rounded_source <= rules.quote_max:
            raise ValueError('The current trigger amount is outside this market’s quote-size limits.')
    phrase = f'{LOCAL_TRIGGER_CONFIRMATION_PREFIX} {product} AT {plain(trigger_price)}'
    plan_id = secrets.token_urlsafe(32)
    now = time.monotonic()
    with plans_lock:
        for key in list(local_trigger_plans):
            if now - local_trigger_plans[key]['created'] > PLAN_TTL or local_trigger_plans[key]['owner'] == session['csrf']:
                del local_trigger_plans[key]
        local_trigger_plans[plan_id] = dict(
            owner=session['csrf'], created=now, credential=connection.credential_id(credentials),
            confirmation=phrase, immediate=immediate, product=product, trigger_price=plain(trigger_price),
            size_mode=size_mode, size_value=plain(requested), funding_currency=quote,
            available=plain(available), current_amount=plain(rounded_source))
    return jsonify(kind='local_trigger', plan_id=plan_id,
                   confirmation=None if immediate else phrase, immediate=immediate,
                   product=product, side='BUY', order_type='LIMIT', size_mode=size_mode,
                   requested=plain(requested), available=plain(available), funding_currency=quote,
                   required=plain(rounded_source), base_size=None, quote_size=plain(rounded_source),
                   limit_price=plain(trigger_price), commission=None,
                   detail='This is a local trigger preview. No Coinbase order has been submitted.')


@app.post('/api/local-orders/arm')
@safe_api
def arm_local_order():
    data = json_body()
    plan = get_local_trigger_plan(data.get('plan_id'))
    if not plan['immediate'] and data.get('confirmation') != plan['confirmation']:
        raise ValueError('The confirmation phrase does not match. No local trigger was armed.')
    credentials = require_credentials()
    if plan['credential'] != connection.credential_id(credentials):
        raise ValueError('Connection changed. Start a new local-trigger preview.')
    with plans_lock:
        if plan.get('state', 'ready') != 'ready':
            raise ValueError('This local-trigger preview has already been used.')
        plan['state'] = 'arming'
        order = local_order_store.create(
            product=plan['product'], trigger_price=plan['trigger_price'],
            size_mode=plan['size_mode'], size_value=plan['size_value'],
            funding_currency=plan['funding_currency'], credential_id=plan['credential'])
        plan['state'] = 'armed'
    journal('local_trigger_armed', local_order_id=order['id'], product=order['product'],
            trigger_price=order['trigger_price'], size_mode=order['size_mode'],
            size_value=order['size_value'])
    return jsonify(state='armed', order=order,
                   detail='Local trigger armed. Keep this app running so live prices can be monitored.')


@app.post('/api/local-orders/cancel')
@safe_api
def cancel_local_order():
    data = json_body()
    order_id = data.get('order_id')
    if not isinstance(order_id, str) or re.fullmatch(r'[A-Za-z0-9_-]{1,64}', order_id) is None:
        raise ValueError('Choose a valid local order.')
    if not local_order_store.cancel(order_id):
        raise ValueError('Only an armed local order can be cancelled.')
    journal('local_trigger_cancelled', local_order_id=order_id)
    return jsonify(state='cancelled', detail='Local trigger cancelled; nothing was submitted.')


@app.post('/api/local-orders/remove-cancelled')
@safe_api
def remove_cancelled_local_orders():
    data = json_body()
    remove_all = data.get('all', False)
    if type(remove_all) is not bool:
        raise ValueError('Choose whether to remove all cancelled triggers.')
    if remove_all:
        removed = local_order_store.remove_all_cancelled()
        journal('local_triggers_removed', count=removed)
        return jsonify(state='removed', removed=removed,
                       detail=f'{removed} cancelled trigger(s) removed from local history.')
    order_id = data.get('order_id')
    if not isinstance(order_id, str) or re.fullmatch(r'[A-Za-z0-9_-]{1,64}', order_id) is None:
        raise ValueError('Choose a valid cancelled trigger.')
    if not local_order_store.remove_cancelled(order_id):
        raise ValueError('Only a cancelled local trigger can be removed.')
    journal('local_trigger_removed', local_order_id=order_id)
    return jsonify(state='removed', removed=1,
                   detail='Cancelled trigger removed from local history.')


@app.post('/api/order-ticket/preview')
@app.post('/api/trade/preview')
@safe_api
def preview_trade():
    data = json_body()
    product = str(data.get('product', '')).strip().upper()
    if re.fullmatch(r'[A-Z0-9]{1,16}-[A-Z0-9]{1,16}', product) is None:
        raise ValueError('Use a product such as BTC-USD or SUI-USDC.')
    side = str(data.get('side', '')).strip().upper()
    order_type = str(data.get('order_type', '')).strip().upper()
    size_mode = str(data.get('size_mode', '')).strip().upper()
    if side not in ('BUY', 'SELL'):
        raise ValueError('Choose BUY or SELL.')
    if order_type not in ('MARKET', 'LIMIT'):
        raise ValueError('Choose MARKET or LIMIT.')
    if size_mode not in ('AMOUNT', 'PERCENT'):
        raise ValueError('Choose a fixed amount or percentage.')
    requested = number(data.get('size', ''), 'Order amount')
    if size_mode == 'PERCENT' and requested > 100:
        raise ValueError('Percentage cannot exceed 100.')
    immediate = immediate_choice(data)
    credentials = require_credentials()
    with connection.client_for(credentials) as client:
        permission = connection.permissions(client)
        if not permission['can_trade']:
            raise ValueError('The saved Coinbase key does not have Trade permission.')
        rules = Rules.from_coinbase(product, client.get_product(product).to_dict())
        base, quote = product.split('-')
        funding_currency = quote if side == 'BUY' else base
        available = available_currency_balance(client, funding_currency)
        source_amount = available * requested / 100 if size_mode == 'PERCENT' else requested
        if source_amount > available:
            raise ValueError(f'Only {plain(available)} {funding_currency} is currently available.')
        limit_price = None
        quote_size = None
        base_size = None
        notional = None
        if order_type == 'MARKET' and side == 'BUY':
            quote_size = floor_step(source_amount, rules.quote_step)
            if not rules.quote_min <= quote_size <= rules.quote_max:
                raise ValueError('Rounded buy amount is outside this market’s quote-size limits.')
            response = client.preview_market_order_buy(product_id=product, quote_size=plain(quote_size)).to_dict()
        else:
            if order_type == 'LIMIT':
                entered_price = number(data.get('limit_price', ''), 'Limit price')
                limit_price = (floor_step if side == 'BUY' else ceil_step)(entered_price, rules.price_step)
                if limit_price <= 0:
                    raise ValueError('Limit price rounds to zero.')
            if side == 'BUY':
                base_size = floor_step(source_amount / limit_price, rules.base_step)
            else:
                base_size = floor_step(source_amount, rules.base_step)
            if not rules.base_min <= base_size <= rules.base_max:
                raise ValueError('Rounded crypto quantity is outside this market’s base-size limits.')
            if order_type == 'LIMIT':
                notional = base_size * limit_price
                if not rules.quote_min <= notional <= rules.quote_max:
                    raise ValueError('Rounded order value is outside this market’s quote-size limits.')
                preview_method = (client.preview_limit_order_gtc_buy if side == 'BUY'
                                  else client.preview_limit_order_gtc_sell)
                response = preview_method(product_id=product, base_size=plain(base_size),
                                          limit_price=plain(limit_price), post_only=False).to_dict()
            else:
                response = client.preview_market_order_sell(
                    product_id=product, base_size=plain(base_size)).to_dict()
        errors = safe_preview_messages(response.get('errs'))
        warnings = safe_preview_messages(response.get('warning', []))
        preview_id = response.get('preview_id')
        if errors:
            raise ValueError('Coinbase rejected the order preview: ' + ', '.join(errors))
        if warnings:
            raise ValueError('Coinbase returned a warning; no order was prepared: ' + ', '.join(warnings))
        if not isinstance(preview_id, str) or re.fullmatch(r'[A-Za-z0-9_-]{1,128}', preview_id) is None:
            raise ValueError('Coinbase did not return a valid preview ID.')
        commission = number(response.get('commission_total', ''), 'Coinbase commission', allow_zero=True)
        estimated_total = optional_preview_decimal(response, 'order_total', 'Estimated order total')
        if order_type == 'LIMIT' and side == 'BUY' and notional + commission > source_amount:
            affordable = source_amount - commission
            if affordable <= 0:
                raise ValueError('The selected amount does not cover the estimated fee.')
            adjusted_size = floor_step(affordable / limit_price, rules.base_step)
            if adjusted_size < rules.base_min:
                raise ValueError('The selected amount is below the market minimum after reserving the estimated fee.')
            if adjusted_size != base_size:
                base_size = adjusted_size
                notional = base_size * limit_price
                response = client.preview_limit_order_gtc_buy(
                    product_id=product, base_size=plain(base_size),
                    limit_price=plain(limit_price), post_only=False).to_dict()
                errors = safe_preview_messages(response.get('errs'))
                warnings = safe_preview_messages(response.get('warning', []))
                preview_id = response.get('preview_id')
                if errors or warnings or not isinstance(preview_id, str) or re.fullmatch(r'[A-Za-z0-9_-]{1,128}', preview_id) is None:
                    raise ValueError('Coinbase did not accept the fee-adjusted limit-buy preview.')
                commission = number(response.get('commission_total', ''), 'Coinbase commission', allow_zero=True)
                estimated_total = optional_preview_decimal(response, 'order_total', 'Estimated order total')
            if notional + commission > source_amount:
                raise ValueError('The selected amount is insufficient after the final estimated fee.')
        required = (quote_size if order_type == 'MARKET' and side == 'BUY'
                    else notional + commission if side == 'BUY' else base_size)
        if required > available:
            raise ValueError(f'The preview requires {plain(required)} {funding_currency}, but only {plain(available)} is available.')
    phrase = f'{TRADE_CONFIRMATION_PREFIX} {order_type} {side} {product}'
    plan_id = secrets.token_urlsafe(32)
    now = time.monotonic()
    order = dict(product=product, side=side, order_type=order_type,
                 base_size=plain(base_size) if base_size is not None else None,
                 quote_size=plain(quote_size) if quote_size is not None else None,
                 limit_price=plain(limit_price) if limit_price is not None else None,
                 preview_id=preview_id, client_order_id=secrets.token_hex(16))
    with plans_lock:
        for key in list(trade_plans):
            if now - trade_plans[key]['created'] > PLAN_TTL or trade_plans[key]['owner'] == session['csrf']:
                del trade_plans[key]
        trade_plans[plan_id] = dict(owner=session['csrf'], created=now,
            credential=connection.credential_id(credentials), state='ready', lock=threading.Lock(),
            confirmation=phrase, immediate=immediate, order=order, funding_currency=funding_currency,
            available=plain(available), required=plain(required), size_mode=size_mode,
            requested=plain(requested), source_amount=plain(source_amount), commission=plain(commission),
            estimated_total=plain(estimated_total) if estimated_total is not None else None)
    return jsonify(plan_id=plan_id, confirmation=None if immediate else phrase, immediate=immediate,
                   product=product, side=side, order_type=order_type, size_mode=size_mode,
                   requested=plain(requested), source_amount=plain(source_amount),
                   funding_currency=funding_currency, available=plain(available), required=plain(required),
                   base_size=order['base_size'], quote_size=order['quote_size'],
                   limit_price=order['limit_price'], commission=plain(commission),
                   estimated_total=plain(estimated_total) if estimated_total is not None else None)


@app.post('/api/order-ticket/place')
@app.post('/api/trade/place')
@safe_api
def place_trade():
    data = json_body()
    plan_id = data.get('plan_id')
    plan = get_trade_plan(plan_id)
    credentials = require_credentials()
    if plan['credential'] != connection.credential_id(credentials):
        raise ValueError('Connection changed. Start a new order preview.')
    with plan['lock']:
        if plan['state'] != 'ready':
            raise ValueError('This order preview is not ready or has already been submitted.')
        if not plan['immediate'] and data.get('confirmation') != plan['confirmation']:
            raise ValueError('The confirmation phrase does not match. No order was placed.')
        order = plan['order']
        with connection.trading_client_for(credentials) as client:
            permission = connection.permissions(client)
            if not permission['can_trade']:
                raise ValueError('The saved Coinbase key does not have Trade permission.')
            current = available_currency_balance(client, plan['funding_currency'])
            if current < Decimal(plan['required']):
                raise ValueError('Available balance decreased. Start a new preview; nothing was submitted.')
            plan['state'] = 'submitting'
            intent = dict(plan_id=plan_id, product=order['product'], side=order['side'],
                          order_type=order['order_type'], base_size=order['base_size'],
                          quote_size=order['quote_size'], limit_price=order['limit_price'],
                          client_order_id=order['client_order_id'], immediate=plan['immediate'])
            journal('trade_order_intent', **intent)
            try:
                if order['order_type'] == 'MARKET':
                    if order['side'] == 'BUY':
                        response = client.create_previewed_market_buy(
                            order['client_order_id'], order['product'], order['quote_size'], order['preview_id']).to_dict()
                    else:
                        response = client.create_previewed_market_sell(
                            order['client_order_id'], order['product'], order['base_size'], order['preview_id']).to_dict()
                else:
                    method = (client.create_previewed_limit_buy if order['side'] == 'BUY'
                              else client.create_previewed_limit_sell)
                    response = method(order['client_order_id'], order['product'], order['base_size'],
                                      order['limit_price'], order['preview_id'], post_only=False).to_dict()
            except RequestException:
                plan['state'] = 'uncertain'
                journal('trade_order_uncertain', **intent)
                return jsonify(state=plan['state'], status='uncertain', order_id=None,
                               detail='Request outcome unknown. Verify Coinbase before taking any further action.')
            if response.get('success') is True:
                success = response.get('success_response')
                order_id = success.get('order_id') if isinstance(success, dict) else None
                if isinstance(order_id, str) and order_id:
                    plan['state'] = 'placed'
                    journal('trade_order_placed', order_id=order_id, **intent)
                    return jsonify(state='placed', status='placed', order_id=order_id,
                                   detail=f"Preview-bound {order['order_type']} {order['side']} submitted.")
                plan['state'] = 'uncertain'
                journal('trade_order_uncertain', **intent)
                return jsonify(state='uncertain', status='uncertain', order_id=None,
                               detail='Coinbase indicated success without an order ID. Verify Coinbase.')
            plan['state'] = 'rejected'
            codes = safe_failure_codes(response)
            journal('trade_order_rejected', codes=codes, **intent)
            return jsonify(state='rejected', status='rejected', order_id=None,
                           detail='Coinbase rejected this order: ' + ', '.join(codes))


@app.post('/api/liquidation/preview')
@safe_api
def preview_liquidation():
    data = json_body()
    immediate = immediate_choice(data)
    minimum_value = number(
        data.get('minimum_value', plain(LIQUIDATION_MINIMUM_DEFAULT)),
        'Minimum estimated sale value', allow_zero=True)
    credentials = require_credentials()
    rows = []
    skipped = []
    with connection.client_for(credentials) as client:
        permission = connection.permissions(client)
        if not permission['can_trade']:
            raise ValueError('The saved Coinbase key does not have Trade permission.')
        balances = available_crypto_balances(client)
        if not balances:
            raise ValueError('No available crypto balances were found. Cash and stablecoins are excluded.')
        for asset, available in sorted(balances.items()):
            rules = None
            product = None
            for quote in ('USDC', 'USD'):
                candidate = f'{asset}-{quote}'
                try:
                    candidate_rules = Rules.from_coinbase(candidate, client.get_product(candidate).to_dict())
                except (RequestException, ValueError):
                    continue
                rules, product = candidate_rules, candidate
                break
            if rules is None:
                skipped.append(dict(asset=asset, available=plain(available), reason='No online USD or USDC spot market.'))
                continue
            if available > rules.base_max:
                skipped.append(dict(asset=asset, available=plain(available), reason='Balance exceeds this market’s maximum single-order size.'))
                continue
            size = floor_step(available, rules.base_step)
            if size < rules.base_min:
                skipped.append(dict(asset=asset, available=plain(available), reason='Available balance is below the market minimum after rounding.'))
                continue
            response = client.preview_market_order_sell(product_id=product, base_size=plain(size)).to_dict()
            errors = safe_preview_messages(response.get('errs'))
            warnings = safe_preview_messages(response.get('warning', []))
            preview_id = response.get('preview_id')
            if errors or not isinstance(preview_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', preview_id):
                skipped.append(dict(asset=asset, available=plain(available), reason='Coinbase did not accept the market-sale preview.'))
                continue
            commission = number(response.get('commission_total', ''), 'Coinbase commission', allow_zero=True)
            order_total = number(response.get('order_total', ''), 'Estimated order total', allow_zero=True)
            if warnings:
                skipped.append(dict(asset=asset, available=plain(available), reason='Coinbase returned a warning; this asset was excluded.'))
                continue
            quote = product.split('-')[1]
            if order_total < minimum_value:
                skipped.append(dict(asset=asset, available=plain(available),
                                    reason=(f'Estimated market value {plain(order_total)} {quote} is below '
                                            f'the configured minimum of {plain(minimum_value)} {quote}.')))
                continue
            rows.append(dict(asset=asset, product=product, base_size=plain(size), available=plain(available),
                             estimated_total=plain(order_total), commission=plain(commission),
                             preview_id=preview_id, client_order_id=secrets.token_hex(16)))
    if not rows:
        raise ValueError('No crypto balance passed Coinbase market-order preview. Review the skipped balances.')
    plan_id = secrets.token_urlsafe(32)
    now = time.monotonic()
    with plans_lock:
        for key in list(liquidation_plans):
            if now - liquidation_plans[key]['created'] > PLAN_TTL or liquidation_plans[key]['owner'] == session['csrf']:
                del liquidation_plans[key]
        liquidation_plans[plan_id] = dict(owner=session['csrf'], created=now,
            credential=connection.credential_id(credentials), rows=rows, skipped=skipped,
            minimum_value=plain(minimum_value), confirmation=LIQUIDATION_CONFIRMATION,
            immediate=immediate, state='ready', lock=threading.Lock(), results=[])
    public_rows = [{key: value for key, value in row.items() if key not in ('preview_id', 'client_order_id')} for row in rows]
    return jsonify(plan_id=plan_id, confirmation=None if immediate else LIQUIDATION_CONFIRMATION,
                   immediate=immediate,
                   minimum_value=plain(minimum_value),
                   rows=public_rows, skipped=skipped,
                   note='Only available balances are included. Cash, stablecoins, unsupported markets, dust, and crypto reserved by open orders are not sold.')


@app.post('/api/liquidation/place')
@safe_api
def place_liquidation():
    data = json_body()
    plan_id = data.get('plan_id')
    plan = get_liquidation_plan(plan_id)
    credentials = require_credentials()
    if plan['credential'] != connection.credential_id(credentials):
        raise ValueError('Connection changed. Start a new sell-all preview.')
    with plan['lock']:
        if plan['state'] != 'ready':
            raise ValueError('This sell-all preview is not ready or has already been submitted.')
        if not plan['immediate'] and data.get('confirmation') != plan['confirmation']:
            raise ValueError('The confirmation phrase does not match. Nothing was sold.')
        with connection.trading_client_for(credentials) as client:
            permission = connection.permissions(client)
            if not permission['can_trade']:
                raise ValueError('The saved Coinbase key does not have Trade permission.')
            current = available_crypto_balances(client)
            for row in plan['rows']:
                if current.get(row['asset'], Decimal(0)) < Decimal(row['base_size']):
                    raise ValueError(f"Available {row['asset']} changed. Start a new sell-all preview; nothing was submitted.")
            plan['state'] = 'submitting'
            journal('liquidation_submission_started', plan_id=plan_id,
                    assets=[row['asset'] for row in plan['rows']], orders=len(plan['rows']),
                    minimum_value=plan['minimum_value'])
            for index, row in enumerate(plan['rows']):
                intent = dict(plan_id=plan_id, position=index+1, product=row['product'], side='SELL',
                              client_order_id=row['client_order_id'], base_size=row['base_size'])
                journal('liquidation_order_intent', **intent)
                try:
                    response = client.create_previewed_market_sell(
                        client_order_id=row['client_order_id'], product_id=row['product'],
                        base_size=row['base_size'], preview_id=row['preview_id']).to_dict()
                except RequestException:
                    plan['results'].append(dict(asset=row['asset'], product=row['product'], status='uncertain',
                        order_id=None, detail='Request outcome unknown. Verify Coinbase before taking any further action.'))
                    plan['state'] = 'uncertain'
                    journal('liquidation_order_uncertain', **intent)
                    break
                if response.get('success') is True:
                    success = response.get('success_response')
                    order_id = success.get('order_id') if isinstance(success, dict) else None
                    if not isinstance(order_id, str) or not order_id:
                        plan['results'].append(dict(asset=row['asset'], product=row['product'], status='uncertain',
                            order_id=None, detail='Coinbase indicated success without an order ID. Verify Coinbase.'))
                        plan['state'] = 'uncertain'
                        journal('liquidation_order_uncertain', **intent)
                        break
                    plan['results'].append(dict(asset=row['asset'], product=row['product'], status='placed',
                        order_id=order_id, detail='Preview-bound market SELL submitted.'))
                    journal('liquidation_order_placed', order_id=order_id, **intent)
                else:
                    codes = safe_failure_codes(response)
                    plan['results'].append(dict(asset=row['asset'], product=row['product'], status='rejected',
                        order_id=None, detail='Coinbase rejected this order: ' + ', '.join(codes)))
                    plan['state'] = 'partial' if index else 'rejected'
                    journal('liquidation_order_rejected', codes=codes, **intent)
                    break
            else:
                plan['state'] = 'placed'
            journal('liquidation_submission_finished', plan_id=plan_id, state=plan['state'],
                    placed=sum(item['status'] == 'placed' for item in plan['results']))
    return jsonify(state=plan['state'], results=plan['results'], requested=len(plan['rows']),
                   placed=sum(item['status'] == 'placed' for item in plan['results']))


@app.post('/api/preview/start')
@safe_api
def start_preview():
    data = json_body()
    product, side = validate_inputs(data)
    immediate = immediate_choice(data)
    cancel_existing = data.get('cancel_existing')
    if type(cancel_existing) is not bool:
        raise ValueError('Choose whether existing orders should be cancelled.')
    credentials = require_credentials()
    with connection.client_for(credentials) as client:
        connection.permissions(client)
        rules = Rules.from_coinbase(product, client.get_product(product).to_dict())
    result = calculate(data['ladder'], data['budget'], rules, side)
    result.update(source='Coinbase authenticated product rules', mode='authenticated',
                  calculated_at=datetime.now(timezone.utc).isoformat())
    plan_id = secrets.token_urlsafe(32)
    with plans_lock:
        now = time.monotonic()
        for key in list(plans):
            if now - plans[key]['created'] > PLAN_TTL or plans[key]['owner'] == session['csrf']:
                del plans[key]
        if len(plans) >= 20:
            raise ValueError('Too many open preview sessions. Close other tabs and retry later.')
        asset = result['product'].split('-')[0]
        phrase = (f"CANCEL ALL {asset} {side} ORDERS AND PLACE {len(result['rows'])} {result['product']} {side} ORDERS"
                  if cancel_existing else f"PLACE {len(result['rows'])} {result['product']} {side} ORDERS")
        plans[plan_id] = dict(owner=session['csrf'], created=now, credential=connection.credential_id(credentials),
                              calculation=result, results={}, lock=threading.Lock(), state='previewing',
                              confirmation=phrase, client_order_ids=[secrets.token_hex(16) for _ in result['rows']],
                              funding=None, submissions=[], cancel_existing=cancel_existing, side=side,
                              immediate=immediate,
                              cancellation=dict(enabled=cancel_existing, asset=asset, side=side,
                                                scope=[f'{asset}-USD', f'{asset}-USDC'], current_open_count=None))
    return jsonify(plan_id=plan_id, calculation=result)


def summarize_preview(plan):
    results = plan['results']
    complete = len(results) == len(plan['calculation']['rows'])
    accepted = complete and all(row['accepted'] for row in results.values())
    fees_known = complete and all(row['commission'] is not None for row in results.values())
    with localcontext() as context:
        context.prec = 100
        fee_total = sum(Decimal(row['commission']) for row in results.values()) if fees_known else None
        total = Decimal(plan['calculation']['total'])
        estimated_cost = total + fee_total if fee_total is not None and plan['side'] == 'BUY' else None
        estimated_proceeds = max(total - fee_total, Decimal(0)) if fee_total is not None and plan['side'] == 'SELL' else None
    warnings = [warning for row in results.values() for warning in row['warnings'] if warning != 'UNKNOWN']
    funding = plan.get('funding')
    required = (estimated_cost if plan['side'] == 'BUY'
                else Decimal(plan['calculation']['quantity']))
    funded = funding is not None and required is not None and Decimal(funding['available']) >= required
    cancellation_count = plan['cancellation'].get('current_open_count')
    funding_ready = funded or (plan['cancel_existing'] and type(cancellation_count) is int
                               and cancellation_count > 0)
    ready = accepted and fees_known and not warnings and funding_ready and plan.get('state') == 'ready'
    return dict(complete=complete, all_accepted=accepted, fees_known=fees_known,
                fee_total=plain(fee_total) if fee_total is not None else None,
                estimated_cost=plain(estimated_cost) if estimated_cost is not None else None,
                estimated_proceeds=plain(estimated_proceeds) if estimated_proceeds is not None else None,
                available_balance=funding['available'] if funding else None,
                funding_currency=funding['currency'] if funding else (plan['calculation']['product'].split('-')[1]
                                 if plan['side'] == 'BUY' else plan['calculation']['product'].split('-')[0]),
                required_balance=plain(required) if required is not None else None,
                quote_currency=plan['calculation']['product'].split('-')[1], side=plan['side'],
                actionable_warnings=warnings, ready_to_place=ready,
                funding_sufficient_now=funded, cancellation=plan['cancellation'],
                confirmation_phrase=(plan['confirmation'] if ready and not plan['immediate'] else None),
                immediate=plan['immediate'])


@app.post('/api/preview/row')
@safe_api
def preview_row():
    data = json_body()
    plan_id = data.get('plan_id')
    plan = get_plan(plan_id)
    index = data.get('index')
    if type(index) is not int or not 0 <= index < len(plan['calculation']['rows']):
        raise ValueError('Invalid preview row.')
    credentials = require_credentials()
    if plan['credential'] != connection.credential_id(credentials):
        raise ValueError('Connection changed. Start a new Coinbase preview.')
    # Cache each preview response; repeat requests do not resend the same row.
    with plan['lock']:
        if index not in plan['results']:
            row = plan['calculation']['rows'][index]
            with connection.client_for(credentials) as client:
                preview_method = (client.preview_limit_order_gtc_buy if plan['side'] == 'BUY'
                                  else client.preview_limit_order_gtc_sell)
                response = preview_method(product_id=plan['calculation']['product'],
                                          base_size=row['base_size'], limit_price=row['limit_price'],
                                          post_only=True).to_dict()
            errors = response.get('errs')
            if not isinstance(errors, list) or not all(isinstance(item, str) for item in errors):
                errors = ['Coinbase returned an incomplete preview response.']
            warnings = response.get('warning', [])
            if not isinstance(warnings, list) or not all(isinstance(item, str) for item in warnings):
                warnings = ['Coinbase returned an unrecognized warning.']
            preview_id = response.get('preview_id')
            if not isinstance(preview_id, str) or not preview_id.strip():
                errors = [*errors, 'No preview ID was returned.']
            try:
                commission = plain(number(response.get('commission_total', ''), 'Coinbase commission', allow_zero=True))
            except ValueError:
                commission = None
                warnings = [*warnings, 'Fee estimate unavailable.']
            plan['results'][index] = dict(row=index+1, accepted=not errors, errors=errors,
                                          warnings=warnings, commission=commission, preview_id=preview_id)
        summary = summarize_preview(plan)
        if summary['complete'] and summary['all_accepted'] and summary['fees_known'] and plan['funding'] is None:
            base, quote = plan['calculation']['product'].split('-')
            funding_currency = quote if plan['side'] == 'BUY' else base
            with connection.client_for(credentials) as client:
                permission = connection.permissions(client)
                balance = available_currency_balance(client, funding_currency)
                if plan['cancel_existing']:
                    plan['cancellation']['current_open_count'] = len(open_spot_orders_for_asset(
                        client, plan['cancellation']['asset'], plan['side']))
            plan['funding'] = dict(currency=funding_currency, available=plain(balance), can_trade=permission['can_trade'])
            if permission['can_trade'] and not summary['actionable_warnings']:
                plan['state'] = 'ready'
            summary = summarize_preview(plan)
        return jsonify(result={k: v for k, v in plan['results'][index].items() if k != 'preview_id'}, summary=summary)


def safe_failure_codes(response):
    error = response.get('error_response')
    if not isinstance(error, dict):
        return ['ORDER_REJECTED']
    codes = []
    for key in ('error', 'preview_failure_reason', 'new_order_failure_reason'):
        value = error.get(key)
        if isinstance(value, str) and re.fullmatch(r'[A-Z0-9_]{1,100}', value) and value not in codes:
            codes.append(value)
    return codes or ['ORDER_REJECTED']


def placement_payload(plan):
    return dict(state=plan['state'], results=plan['submissions'],
                placed=sum(item['status'] == 'placed' for item in plan['submissions']),
                requested=len(plan['calculation']['rows']), cancellation=plan['cancellation'])


def cancel_selected_asset_orders(client, plan, plan_id):
    cancellation = plan['cancellation']
    cancellation.update(state='checking', found=0, cancelled=0)
    targets = open_spot_orders_for_asset(client, cancellation['asset'], cancellation['side'])
    cancellation['found'] = len(targets)
    if not targets:
        cancellation['state'] = 'none_found'
        journal('existing_orders_none_found', plan_id=plan_id, asset=cancellation['asset'],
                side=cancellation['side'])
        return True
    journal('existing_order_cancellation_started', plan_id=plan_id, asset=cancellation['asset'],
            side=cancellation['side'],
            order_ids=sorted(targets))
    cancelled = set()
    target_ids = list(targets)
    for offset in range(0, len(target_ids), 100):
        batch = target_ids[offset:offset+100]
        try:
            response = client.cancel_orders(order_ids=batch).to_dict()
        except RequestException:
            cancellation['state'] = 'uncertain'
            cancellation['cancelled'] = len(cancelled)
            plan['state'] = 'cancel_uncertain'
            journal('existing_order_cancellation_uncertain', plan_id=plan_id, asset=cancellation['asset'],
                    side=cancellation['side'],
                    order_ids=batch)
            return False
        results = response.get('results')
        if not isinstance(results, list):
            cancellation['state'] = 'uncertain'
            plan['state'] = 'cancel_uncertain'
            journal('existing_order_cancellation_uncertain', plan_id=plan_id, asset=cancellation['asset'],
                    side=cancellation['side'],
                    order_ids=batch)
            return False
        by_id = {item.get('order_id'): item for item in results if isinstance(item, dict)}
        for order_id in batch:
            item = by_id.get(order_id)
            if isinstance(item, dict) and item.get('success') is True:
                cancelled.add(order_id)
        if not all(order_id in cancelled for order_id in batch):
            cancellation['state'] = 'partial'
            cancellation['cancelled'] = len(cancelled)
            plan['state'] = 'cancel_partial'
            journal('existing_order_cancellation_partial', plan_id=plan_id, asset=cancellation['asset'],
                    side=cancellation['side'],
                    requested=target_ids, cancelled=sorted(cancelled))
            return False
    cancellation['cancelled'] = len(cancelled)
    # Coinbase reports that cancellation was initiated. Require the orders to disappear
    # from the active list before sending any new ladder order.
    for _ in range(7):
        try:
            remaining = open_spot_orders_for_asset(client, cancellation['asset'], cancellation['side'])
        except RequestException:
            cancellation['state'] = 'uncertain'
            plan['state'] = 'cancel_uncertain'
            journal('existing_order_cancellation_verification_uncertain', plan_id=plan_id,
                    asset=cancellation['asset'], side=cancellation['side'])
            return False
        if not remaining:
            cancellation['state'] = 'confirmed'
            journal('existing_order_cancellation_confirmed', plan_id=plan_id,
                    asset=cancellation['asset'], side=cancellation['side'], cancelled=sorted(cancelled))
            return True
        time.sleep(0.5)
    cancellation['state'] = 'pending'
    plan['state'] = 'cancel_pending'
    journal('existing_order_cancellation_still_pending', plan_id=plan_id,
            asset=cancellation['asset'], side=cancellation['side'], remaining=sorted(remaining))
    return False


@app.post('/api/orders/place')
@safe_api
def place_orders():
    data = json_body()
    plan_id = data.get('plan_id')
    plan = get_plan(plan_id)
    credentials = require_credentials()
    if plan['credential'] != connection.credential_id(credentials):
        raise ValueError('Connection changed. Start a new Coinbase preview.')
    with plan['lock']:
        if plan['state'] != 'ready':
            raise ValueError('This ladder is not ready or has already been submitted. Start a fresh preview.')
        if not plan['immediate'] and data.get('confirmation') != plan['confirmation']:
            raise ValueError('The confirmation phrase does not match. No orders were placed.')
        summary = summarize_preview(plan)
        if not summary['ready_to_place']:
            raise ValueError('The complete ladder must pass preview and funding checks before placement.')
        product = plan['calculation']['product']
        base, quote = product.split('-')
        side = plan['side']
        with connection.trading_client_for(credentials) as client:
            permission = connection.permissions(client)
            if not permission['can_trade']:
                raise ValueError('The saved Coinbase key does not have Trade permission.')
            journal('ladder_submission_started', plan_id=plan_id, product=product,
                    levels=len(plan['calculation']['rows']), order_value=plan['calculation']['total'],
                    side=side, estimated_cost=summary['estimated_cost'],
                    estimated_proceeds=summary['estimated_proceeds'], cancel_existing=plan['cancel_existing'])
            plan['state'] = 'submitting'
            if plan['cancel_existing'] and not cancel_selected_asset_orders(client, plan, plan_id):
                journal('ladder_submission_finished', plan_id=plan_id, product=product, state=plan['state'], placed=0)
                return jsonify(placement_payload(plan))
            funding_currency = quote if side == 'BUY' else base
            current_balance = available_currency_balance(client, funding_currency)
            if current_balance < Decimal(summary['required_balance']):
                plan['state'] = 'insufficient_funds'
                journal('ladder_submission_finished', plan_id=plan_id, product=product,
                        state=plan['state'], placed=0)
                return jsonify(placement_payload(plan))
            for index, row in enumerate(plan['calculation']['rows']):
                client_id = plan['client_order_ids'][index]
                preview_id = plan['results'][index]['preview_id']
                intent = dict(plan_id=plan_id, level=index+1, product=product, side=side, client_order_id=client_id,
                              base_size=row['base_size'], limit_price=row['limit_price'])
                journal('order_submission_intent', **intent)
                try:
                    create_method = (client.create_previewed_limit_buy if side == 'BUY'
                                     else client.create_previewed_limit_sell)
                    response = create_method(client_order_id=client_id, product_id=product,
                                             base_size=row['base_size'], limit_price=row['limit_price'],
                                             preview_id=preview_id).to_dict()
                except RequestException:
                    result = dict(level=index+1, status='uncertain', order_id=None,
                                  detail='Coinbase request outcome unknown. Check Coinbase open orders before taking any further action.')
                    plan['submissions'].append(result)
                    plan['state'] = 'uncertain'
                    journal('order_submission_uncertain', **intent)
                    break
                if response.get('success') is True:
                    success = response.get('success_response')
                    order_id = success.get('order_id') if isinstance(success, dict) else None
                    if not isinstance(order_id, str) or not order_id:
                        result = dict(level=index+1, status='uncertain', order_id=None,
                                      detail='Coinbase indicated success without an order ID. Check Coinbase open orders.')
                        plan['submissions'].append(result)
                        plan['state'] = 'uncertain'
                        journal('order_submission_uncertain', **intent)
                        break
                    result = dict(level=index+1, status='placed', order_id=order_id,
                                  detail=f'Post-only GTC {side} placed.')
                    plan['submissions'].append(result)
                    journal('order_submission_placed', order_id=order_id, **intent)
                else:
                    codes = safe_failure_codes(response)
                    result = dict(level=index+1, status='rejected', order_id=None,
                                  detail='Coinbase rejected this order: ' + ', '.join(codes))
                    plan['submissions'].append(result)
                    plan['state'] = 'partial' if index else 'rejected'
                    journal('order_submission_rejected', codes=codes, **intent)
                    break
            else:
                plan['state'] = 'placed'
            journal('ladder_submission_finished', plan_id=plan_id, product=product, state=plan['state'],
                    placed=sum(item['status'] == 'placed' for item in plan['submissions']))
        return jsonify(placement_payload(plan))


@app.errorhandler(403)
def forbidden(error):
    return jsonify(error="Session expired or request rejected. Refresh the page and calculate again."), 403


@app.errorhandler(500)
def failed(error):
    return jsonify(error="An unexpected error occurred. Check the app terminal for details."), 500


if __name__ == "__main__":
    conditional_monitor.start()
    print("\nCrypto Ladder — preview, local triggers, and confirmed live orders\n"
          "Open http://127.0.0.1:8765\n"
          "Keep this window open for local conditional orders. Press Ctrl+C to stop.\n")
    app.run(host="127.0.0.1", port=8765, debug=False, use_reloader=False)
