import unittest

from app import app
from exchange_registry import ACTIVE_EXCHANGE


class ExchangeRegistryTests(unittest.TestCase):
    def setUp(self):
        app.config['TESTING'] = True
        self.client = app.test_client()

    def test_coinbase_is_the_only_active_adapter(self):
        response = self.client.get('/api/exchanges')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json['active'], 'coinbase')
        self.assertEqual([item['id'] for item in response.json['exchanges']], ['coinbase'])
        self.assertTrue(response.json['exchanges'][0]['capabilities']['order_preview'])

    def test_adapter_metadata_does_not_expose_credentials(self):
        metadata = ACTIVE_EXCHANGE.public_metadata()
        self.assertEqual(metadata['market_data']['adapter'], 'coinbase-advanced')
        self.assertNotIn('credentials', metadata)
        self.assertNotIn('private_key', str(metadata).lower())


if __name__ == '__main__':
    unittest.main()
