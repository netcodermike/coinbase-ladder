"""Windows credentials and narrowly restricted Coinbase preview/trading clients."""
import hashlib
import json
import logging
import re
import time
from decimal import Decimal
from datetime import timezone
from email.utils import parsedate_to_datetime
from contextlib import contextmanager

from coinbase.rest import RESTClient
from coinbase.rest.types.orders_types import CreateOrderResponse
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from keyring.backends.Windows import WinVaultKeyring
from transport import use_coinbase_ipv4

SERVICE = "CoinbaseLadder.Local"
USERNAME = "advanced-trade"

# The SDK logs raw error bodies by default. Only our redacted diagnostics reach the UI.
logging.getLogger('coinbase.RESTClient').disabled = True


def authentication_diagnostic(error):
    """Return only non-secret metadata and recognized error categories, never raw bodies."""
    response = error.response
    if response is None:
        return 'No HTTP response was received.'
    items = [f'Coinbase HTTP {response.status_code}']
    try:
        body = response.json()
    except ValueError:
        body = None
    if isinstance(body, dict):
        code = body.get('error', body.get('errorType', ''))
        # Restrict values to recognized categories, rather than echoing arbitrary server strings.
        known = {'UNAUTHORIZED', 'UNAUTHENTICATED', 'PERMISSION_DENIED', 'INVALID_ARGUMENT',
                 'FORBIDDEN', 'INVALID_API_KEY', 'INVALID_SIGNATURE', 'INVALID_JWT',
                 'JWT_EXPIRED', 'IP_NOT_ALLOWED', 'IP_NOT_WHITELISTED', 'AUTHENTICATION_ERROR'}
        if isinstance(code, str) and code.upper() in known:
            items.append('code: ' + code.upper())
        text = ' '.join(str(body.get(name, '')) for name in ('message', 'error_details', 'error_description')).lower()
    else:
        text = response.text[:4096].lower()
    categories = []
    if any(phrase in text for phrase in ('ip allowlist', 'ip whitelist', 'ip not allowed', 'ip is not allowed', 'ip is not whitelisted')):
        categories.append('IP restriction')
    if any(phrase in text for phrase in ('expired token', 'token expired', 'jwt expired', 'token is expired')):
        categories.append('expired token')
    if any(phrase in text for phrase in ('invalid signature', 'signature verification failed')):
        categories.append('signature rejected')
    if any(phrase in text for phrase in ('missing required scopes', 'insufficient scope')):
        categories.append('missing permissions')
    if categories:
        items.append('server indicated: ' + ', '.join(categories))
    else:
        items.append('no specific recognized cause in the response')
    try:
        server_time = parsedate_to_datetime(response.headers['Date'])
        if server_time.tzinfo is None:
            server_time = server_time.replace(tzinfo=timezone.utc)
        items.append(f'server clock minus PC clock: {round(server_time.timestamp() - time.time())} seconds')
    except (KeyError, TypeError, ValueError, OverflowError):
        pass
    return '; '.join(items) + '.'


def vault():
    # Choose Windows explicitly: never fall back to a plaintext third-party backend.
    backend = WinVaultKeyring()
    backend.persist = "local machine"
    return backend


def validate_credentials(key_name, private_key):
    if not isinstance(key_name, str) or not isinstance(private_key, str):
        raise ValueError("Enter a key name and an ECDSA private key.")
    key_name = key_name.strip()
    private_key = private_key.replace("\\n", "\n").strip()
    if not re.fullmatch(r"(?:organizations/[a-zA-Z0-9-]+/apiKeys/)?[a-zA-Z0-9-]{16,100}", key_name):
        raise ValueError("Use the complete Coinbase API key name or ID.")
    if len(private_key) > 1600:
        raise ValueError("The private key is too long. Paste only the ECDSA PEM key.")
    try:
        loaded = serialization.load_pem_private_key(private_key.encode(), password=None)
    except (ValueError, TypeError):
        raise ValueError("Could not read the ECDSA PEM private key. Include its BEGIN and END lines.") from None
    if not isinstance(loaded, ec.EllipticCurvePrivateKey) or not isinstance(loaded.curve, ec.SECP256R1):
        raise ValueError("Choose ECDSA (ES256 / P-256) when creating your Coinbase key.")
    return dict(key_name=key_name, private_key=private_key)


def load_credentials():
    saved = vault().get_password(SERVICE, USERNAME)
    if saved is None:
        return None
    return validate_credentials(**json.loads(saved))


def save_credentials(credentials):
    vault().set_password(SERVICE, USERNAME, json.dumps(credentials))


def forget_credentials():
    backend = vault()
    if backend.get_password(SERVICE, USERNAME) is not None:
        backend.delete_password(SERVICE, USERNAME)


def credential_id(credentials):
    return hashlib.sha256(json.dumps(credentials, sort_keys=True).encode()).hexdigest()


class PreviewClient(RESTClient):
    def prepare_and_send_request(self, http_method, url_path, *args, **kwargs):
        allowed = (http_method == "GET" and (
            url_path in ("/api/v3/brokerage/key_permissions", "/api/v3/brokerage/accounts",
                         "/api/v3/brokerage/orders/historical/batch") or
            re.fullmatch(r"/api/v3/brokerage/products/[A-Z0-9]+-[A-Z0-9]+", url_path)
        )) or (http_method == "POST" and url_path == "/api/v3/brokerage/orders/preview")
        if not allowed:
            raise ValueError("The preview client permits only account checks, product lookup, and order previews.")
        return super().prepare_and_send_request(http_method, url_path, *args, **kwargs)


def _valid_decimal(value):
    return isinstance(value, str) and len(value) <= 64 and re.fullmatch(r'(?:0|[1-9][0-9]*)(?:\.[0-9]+)?', value) is not None and Decimal(value) > 0


class TradingClient(RESTClient):
    """Allows narrowly validated, preview-bound spot orders and scoped cancellation."""
    def prepare_and_send_request(self, http_method, url_path, *args, **kwargs):
        read_allowed = http_method == 'GET' and url_path in (
            '/api/v3/brokerage/key_permissions', '/api/v3/brokerage/accounts',
            '/api/v3/brokerage/orders/historical/batch')
        if read_allowed:
            return super().prepare_and_send_request(http_method, url_path, *args, **kwargs)
        data = kwargs.get('data')
        if data is None and len(args) >= 2:
            data = args[1]
        config = data.get('order_configuration') if isinstance(data, dict) else None
        limit = config.get('limit_limit_gtc') if isinstance(config, dict) else None
        market = config.get('market_market_ioc') if isinstance(config, dict) else None
        cancel_ids = data.get('order_ids') if isinstance(data, dict) else None
        valid_cancel = (
            http_method == 'POST' and url_path == '/api/v3/brokerage/orders/batch_cancel'
            and isinstance(data, dict) and set(data) == {'order_ids'}
            and isinstance(cancel_ids, list) and 1 <= len(cancel_ids) <= 100
            and len(cancel_ids) == len(set(cancel_ids))
            and all(isinstance(order_id, str) and re.fullmatch(r'[A-Za-z0-9-]{1,128}', order_id)
                    for order_id in cancel_ids)
        )
        common_order = (
            http_method == 'POST' and url_path == '/api/v3/brokerage/orders'
            and isinstance(data, dict)
            and set(data) == {'client_order_id', 'product_id', 'side', 'order_configuration', 'preview_id'}
            and re.fullmatch(r'[0-9a-f]{32}', data.get('client_order_id', '')) is not None
            and re.fullmatch(r'[A-Z0-9]{1,16}-[A-Z0-9]{1,16}', data.get('product_id', '')) is not None
            and data.get('side') in ('BUY', 'SELL')
            and isinstance(data.get('preview_id'), str) and re.fullmatch(r'[A-Za-z0-9_-]{1,128}', data['preview_id']) is not None
        )
        valid_limit_order = (
            common_order
            and isinstance(config, dict) and set(config) == {'limit_limit_gtc'}
            and isinstance(limit, dict) and set(limit) == {'base_size', 'limit_price', 'post_only'}
            and type(limit.get('post_only')) is bool
            and _valid_decimal(limit.get('base_size')) and _valid_decimal(limit.get('limit_price'))
        )
        valid_market_order = (
            common_order
            and isinstance(config, dict) and set(config) == {'market_market_ioc'}
            and isinstance(market, dict)
            and ((data.get('side') == 'SELL' and set(market) == {'base_size'}
                  and _valid_decimal(market.get('base_size')))
                 or (data.get('side') == 'BUY' and set(market) == {'quote_size'}
                     and _valid_decimal(market.get('quote_size'))))
        )
        if not (valid_cancel or valid_limit_order or valid_market_order):
            raise ValueError('The trading client permits only scoped cancellations and preview-bound spot limit or market orders.')
        return super().prepare_and_send_request(http_method, url_path, *args, **kwargs)

    def create_previewed_limit_buy(self, client_order_id, product_id, base_size, limit_price, preview_id, post_only=True):
        return self._create_previewed_limit_order(
            'BUY', client_order_id, product_id, base_size, limit_price, preview_id, post_only)

    def create_previewed_limit_sell(self, client_order_id, product_id, base_size, limit_price, preview_id, post_only=True):
        return self._create_previewed_limit_order(
            'SELL', client_order_id, product_id, base_size, limit_price, preview_id, post_only)

    def create_previewed_market_buy(self, client_order_id, product_id, quote_size, preview_id):
        data = {
            'client_order_id': client_order_id,
            'product_id': product_id,
            'side': 'BUY',
            'order_configuration': {'market_market_ioc': {'quote_size': quote_size}},
            'preview_id': preview_id,
        }
        return CreateOrderResponse(self.post('/api/v3/brokerage/orders', data=data))

    def create_previewed_market_sell(self, client_order_id, product_id, base_size, preview_id):
        data = {
            'client_order_id': client_order_id,
            'product_id': product_id,
            'side': 'SELL',
            'order_configuration': {'market_market_ioc': {'base_size': base_size}},
            'preview_id': preview_id,
        }
        return CreateOrderResponse(self.post('/api/v3/brokerage/orders', data=data))

    def _create_previewed_limit_order(self, side, client_order_id, product_id, base_size, limit_price, preview_id, post_only):
        data = {
            'client_order_id': client_order_id,
            'product_id': product_id,
            'side': side,
            'order_configuration': {'limit_limit_gtc': {
                'base_size': base_size, 'limit_price': limit_price, 'post_only': post_only}},
            'preview_id': preview_id,
        }
        return CreateOrderResponse(self.post('/api/v3/brokerage/orders', data=data))


@contextmanager
def client_for(credentials):
    client = use_coinbase_ipv4(PreviewClient(api_key=credentials['key_name'], api_secret=credentials['private_key'], timeout=15))
    try:
        yield client
    finally:
        client.session.close()


@contextmanager
def trading_client_for(credentials):
    client = use_coinbase_ipv4(TradingClient(api_key=credentials['key_name'], api_secret=credentials['private_key'], timeout=20))
    try:
        yield client
    finally:
        client.session.close()


def permissions(client):
    raw = client.get_api_key_permissions().to_dict()
    if raw.get("can_view") is not True:
        raise ValueError("The Coinbase API key needs View permission.")
    if raw.get("can_transfer") is not False:
        raise ValueError("Use a key with Transfer disabled. Create a dedicated View/Trade key for this app.")
    return dict(can_view=True, can_trade=raw.get("can_trade") is True, can_transfer=False)
