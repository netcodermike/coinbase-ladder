"""Public-only market picker. USD/USDC aliases must not double-count volume."""
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import re
import threading
import time

from coinbase.rest import RESTClient
from transport import use_coinbase_ipv4

FAVORITES = ('NEAR', 'XRP', 'ZEC', 'UNI', 'ETH', 'ADA', 'BCH', 'HYPE')
_lock = threading.Lock()
_cached = None
_expires = 0


def build_catalog(products):
    assets = {}
    volumes = {}
    for p in products:
        if not isinstance(p, dict) or not isinstance(p.get('base_currency_id'), str):
            continue
        base, quote = p.get('base_currency_id', ''), p.get('quote_currency_id')
        if (not re.fullmatch(r'[A-Z0-9]{1,16}', base) or quote not in ('USD', 'USDC')
                or base in ('USD', 'USDC') or p.get('product_type') != 'SPOT'
                or p.get('product_id') != f'{base}-{quote}'):
            continue
        asset = assets.setdefault(base, dict(symbol=base, name=p.get('base_name') or base, pairs={}))
        available = p.get('status') == 'online' and not any(p.get(flag, False) for flag in
            ('is_disabled', 'trading_disabled', 'cancel_only', 'view_only', 'auction_mode'))
        asset['pairs'][quote] = dict(product=p['product_id'], available=available)
        if available:
            try:
                volume = Decimal(p.get('approximate_quote_24h_volume') or '0')
                if volume.is_finite() and volume > 0:
                    # Both aliases report the same book; take max, never sum.
                    volumes[base] = max(volumes.get(base, Decimal(0)), volume)
            except (InvalidOperation, TypeError):
                pass
    top = sorted(volumes, key=lambda symbol: (-volumes[symbol], symbol))[:10]
    selected = list(dict.fromkeys([*top, *FAVORITES, 'SUI']))
    items = []
    for symbol in selected:
        item = assets.get(symbol, dict(symbol=symbol, name=symbol, pairs={}))
        item.update(rank=top.index(symbol)+1 if symbol in top else None,
                    favorite=symbol in FAVORITES)
        item['quote_volume_24h'] = str(volumes[symbol]) if symbol in volumes else None
        items.append(item)
    return dict(assets=items, as_of=datetime.now(timezone.utc).isoformat(),
                ranking='Coinbase USD/USDC spot markets by 24h quote volume; aliases counted once')


def get_catalog():
    global _cached, _expires
    with _lock:
        if _cached is not None and time.monotonic() < _expires:
            return _cached
        client = use_coinbase_ipv4(RESTClient(api_key=None, api_secret=None, timeout=15))
        try:
            data = client.get_public_products(product_type='SPOT', get_all_products=True).to_dict()
        finally:
            client.session.close()
        products = data.get('products')
        if not products or data.get('pagination', {}).get('has_next'):
            raise ValueError('Coinbase returned an incomplete market list. Please retry.')
        _cached = build_catalog(products)
        _expires = time.monotonic() + 60
        return _cached
