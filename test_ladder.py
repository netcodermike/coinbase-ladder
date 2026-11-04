import unittest
from dataclasses import replace
from decimal import Decimal
from unittest.mock import patch
from coinbase.rest import RESTClient

from app import app
from ladder import SAMPLE, Rules, calculate, parse_ladder


class CalculationTests(unittest.TestCase):
    def setUp(self):
        self.rules = Rules.demo('SUI-USD')

    def test_historical_example_stays_within_budget(self):
        result = calculate(SAMPLE, '2000', self.rules)
        self.assertEqual(len(result['rows']), 14)
        self.assertLessEqual(Decimal(result['total']), 2000)
        self.assertEqual(Decimal(result['total']) + Decimal(result['unallocated']), 2000)
        for row in result['rows']:
            self.assertLessEqual(Decimal(row['notional']), Decimal(row['allocation']))
            self.assertEqual(Decimal(row['base_size']) % self.rules.base_step, 0)

    def test_exact_known_case(self):
        result = calculate('price,percent\n2,25\n4,75', '100', self.rules)
        self.assertEqual([Decimal(row['base_size']) for row in result['rows']], [Decimal('12.5'), Decimal('18.75')])
        self.assertEqual(Decimal(result['total']), 100)

    def test_non_power_of_ten_increment(self):
        rules = replace(self.rules, base_step=Decimal('0.25'), price_step=Decimal('0.05'))
        result = calculate('1.13,100', '10', rules)
        self.assertEqual(Decimal(result['rows'][0]['limit_price']), Decimal('1.10'))
        self.assertEqual(Decimal(result['rows'][0]['base_size']), Decimal('9.00'))
        self.assertEqual(Decimal(result['total']), Decimal('9.9'))

    def test_sell_prices_round_up_and_side_is_returned(self):
        rules = replace(self.rules, price_step=Decimal('0.05'))
        result = calculate('1.13,100', '10', rules, 'SELL')
        self.assertEqual(result['side'], 'SELL')
        self.assertEqual(Decimal(result['rows'][0]['limit_price']), Decimal('1.15'))
        self.assertLessEqual(Decimal(result['total']), Decimal('10'))

    def test_bom_tabs_and_percent_sign(self):
        self.assertEqual(parse_ladder('\ufeffprice\tpercent\n2\t100%'), [(Decimal('2'), Decimal('100'))])

    def test_bad_inputs(self):
        for text in ('', '2,99', '2,101', '0,100', '-2,100', 'NaN,100', 'Infinity,100',
                     '1e2,100', '2,100,extra', 'price,percent', '"2,100', '2,50\n2,50'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                calculate(text, '100', self.rules)

    def test_zero_size_minimum_maximum_and_price_collision(self):
        for text, budget in [('100000,100', '1'), ('2,100', '0.1'),
                             ('2,100', '999999999999'), ('1.10001,50\n1.10002,50', '100')]:
            with self.subTest(text=text, budget=budget), self.assertRaises(ValueError):
                calculate(text, budget, self.rules)

    def test_wrong_product_in_demo(self):
        with self.assertRaises(ValueError):
            Rules.demo('BTC-USD')


class HttpTests(unittest.TestCase):
    def test_public_client_does_not_sign_requests(self):
        client = RESTClient(api_key=None, api_secret=None, timeout=15)
        try:
            self.assertNotIn('Authorization', client.set_headers('GET', '/api/v3/brokerage/market/products/SUI-USD'))
        finally:
            client.session.close()

    def setUp(self):
        app.config['TESTING'] = True
        self.client = app.test_client()
        self.client.get('/')
        with self.client.session_transaction() as session:
            self.token = session['csrf']
        self.payload = dict(product='SUI-USD', budget='2000', mode='demo', ladder=SAMPLE)

    def test_page_and_demo(self):
        page = self.client.get('/').data
        self.assertIn(b'One allocation.', page)
        self.assertIn(b'value="BTC-USDC"', page)
        self.assertIn(b'value="USDC" selected', page)
        self.assertIn(b'value="1000"', page)
        self.assertNotIn(b'load-zec-draft', page)
        self.assertNotIn(b'id="mode"', page)
        self.assertNotIn(b'id="sample"', page)
        self.assertIn(b'data-theme="dark"', page)
        self.assertIn(b'id="theme"', page)
        response = self.client.post('/api/calculate', json=self.payload, headers={'X-CSRF-Token': self.token})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json['rows']), 14)
        self.assertEqual(response.headers['Cache-Control'], 'no-store')

    def test_requests_require_session_token(self):
        self.assertEqual(self.client.post('/api/calculate', json=self.payload).status_code, 403)

    def test_foreign_origin_rejected(self):
        response = self.client.post('/api/calculate', json=self.payload,
                                    headers={'X-CSRF-Token': self.token, 'Origin': 'https://example.com'})
        self.assertEqual(response.status_code, 403)

    def test_unknown_host_rejected(self):
        self.assertEqual(self.client.get('/', headers={'Host': 'example.com'}).status_code, 400)

    def test_public_product_rules_and_disabled_product(self):
        product = dict(product_id='SUI-USD', product_type='SPOT', status='online',
                       base_increment='0.01', quote_increment='0.01', price_increment='0.0001',
                       base_min_size='0.01', base_max_size='1000000', quote_min_size='1', quote_max_size='1000000')
        with patch('app.RESTClient') as constructor:
            constructor.return_value.get_public_product.return_value.to_dict.return_value = product
            self.payload['mode'] = 'public'
            response = self.client.post('/api/calculate', json=self.payload, headers={'X-CSRF-Token': self.token})
            self.assertEqual(response.status_code, 200)
            constructor.assert_called_once_with(api_key=None, api_secret=None, timeout=15)
            constructor.return_value.session.close.assert_called_once()
            product['trading_disabled'] = True
            response = self.client.post('/api/calculate', json=self.payload, headers={'X-CSRF-Token': self.token})
            self.assertEqual(response.status_code, 400)

    def test_no_submission_route(self):
        self.assertEqual(self.client.post('/api/submit', json={}, headers={'X-CSRF-Token': self.token}).status_code, 404)


if __name__ == '__main__':
    unittest.main()
