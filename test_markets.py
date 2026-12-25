import unittest
from unittest.mock import patch

from app import app
from markets import build_catalog, FAVORITES


def product(base, quote='USD', volume='100', **kwargs):
    return dict(product_id=f'{base}-{quote}', base_currency_id=base,
                quote_currency_id=quote, product_type='SPOT', status='online',
                approximate_quote_24h_volume=volume, **kwargs)


class MarketTests(unittest.TestCase):
    def test_top_ten_unique_assets_and_favorites(self):
        rows = [product(f'C{i}', volume=str(i+1)) for i in range(12)]
        rows += [product('C0', 'USDC', '1'), product('HYPE', 'USDC', '0')]
        catalog = build_catalog(rows)
        ranked = [a['symbol'] for a in catalog['assets'] if a['rank']]
        self.assertEqual(ranked, [f'C{i}' for i in range(11, 1, -1)])
        symbols = [a['symbol'] for a in catalog['assets']]
        self.assertEqual(len(symbols), len(set(symbols)))
        self.assertTrue(set(FAVORITES).issubset(symbols))
        self.assertIn('UNI', symbols)
        hype = next(a for a in catalog['assets'] if a['symbol'] == 'HYPE')
        self.assertNotIn('USD', hype['pairs'])
        self.assertEqual(hype['pairs']['USDC']['product'], 'HYPE-USDC')

    def test_market_volume(self):
        client = app.test_client()
        data = build_catalog([None, {'base_currency_id': None}, product('AAA', volume='100.51'),
                              product('AAA', 'USDC', '150.23')])
        with patch('app.get_catalog', return_value=data):
            assets = client.get('/api/markets').get_json()['assets']
        self.assertEqual(assets[0]['quote_volume_24h'], '150.23')
        self.assertIsNone(assets[1]['quote_volume_24h'])

    def test_alias_volume_not_summed(self):
        catalog = build_catalog([product('AAA', volume='100'), product('AAA', 'USDC', '100'), product('BBB', volume='150')])
        self.assertEqual(catalog['assets'][0]['symbol'], 'BBB')

    def test_restricted_and_nonspot_markets_not_ranked(self):
        rows = [product('ZEC', trading_disabled=True), product('ADA', volume='NaN'),
                product('ETH', view_only=True), product('USDC', volume='999999')]
        future = product('BTC', volume='9999')
        future['product_type'] = 'FUTURE'
        catalog = build_catalog(rows + [future])
        self.assertFalse(any(a['rank'] for a in catalog['assets']))
        self.assertFalse(next(a for a in catalog['assets'] if a['symbol'] == 'ZEC')['pairs']['USD']['available'])

    def test_public_endpoint_and_controls(self):
        client = app.test_client()
        with patch('app.get_catalog', return_value=build_catalog([product('ZEC')])):
            self.assertEqual(client.get('/api/markets').status_code, 200)
        with patch('app.get_catalog', side_effect=ValueError('incomplete')):
            self.assertEqual(client.get('/api/markets').status_code, 502)
        page = client.get('/').get_data(as_text=True)
        for control in ('asset', 'asset-options', 'funding', 'refresh-markets'):
            self.assertIn(f'id="{control}"', page)
        self.assertIn('value="BTC"', page)
        self.assertIn('value="UNI"', page)


if __name__ == '__main__':
    unittest.main()
