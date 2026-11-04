import tempfile
import unittest
from contextlib import nullcontext
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, patch

from conditional_orders import ConditionalOrderMonitor, LocalOrderStore, products_match


class LocalOrderStoreTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / 'orders.sqlite3'
        self.store = LocalOrderStore(self.path)

    def create(self, product='BTC-USDC', trigger='100'):
        return self.store.create(product=product, trigger_price=trigger, size_mode='PERCENT',
                                 size_value='90', funding_currency='USDC', credential_id='credential')

    def test_usd_usdc_alias_and_atomic_trigger(self):
        btc = self.create()
        near = self.create('NEAR-USDC', '5')
        claimed = self.store.apply_price('BTC-USD', Decimal('99'))
        self.assertEqual(claimed, [btc['id']])
        self.assertEqual(self.store.get(btc['id'])['status'], 'EXECUTING')
        self.assertEqual(self.store.get(btc['id'])['current_price'], '99')
        self.assertEqual(self.store.get(near['id'])['status'], 'ARMED')
        self.assertTrue(products_match('BTC-USDC', 'BTC-USD'))
        self.assertFalse(products_match('NEAR-USDC', 'BTC-USD'))

    def test_persistence_cancellation_and_private_fingerprint(self):
        order = self.create('ZEC-USDC', '50')
        reopened = LocalOrderStore(self.path)
        public = reopened.get(order['id'])
        self.assertNotIn('credential_id', public)
        self.assertTrue(reopened.cancel(order['id']))
        self.assertEqual(reopened.get(order['id'])['status'], 'CANCELLED')
        self.assertFalse(reopened.cancel(order['id']))

    def test_only_cancelled_triggers_can_be_removed(self):
        active = self.create('BTC-USDC', '100')
        cancelled = self.create('ZEC-USDC', '50')
        self.assertTrue(self.store.cancel(cancelled['id']))
        self.assertFalse(self.store.remove_cancelled(active['id']))
        self.assertTrue(self.store.remove_cancelled(cancelled['id']))
        self.assertIsNone(self.store.get(cancelled['id']))
        self.assertIsNotNone(self.store.get(active['id']))

    def test_all_cancelled_triggers_can_be_removed(self):
        active = self.create('BTC-USDC', '100')
        first = self.create('ZEC-USDC', '50')
        second = self.create('NEAR-USDC', '5')
        self.store.cancel(first['id'])
        self.store.cancel(second['id'])
        self.assertEqual(self.store.remove_all_cancelled(), 2)
        self.assertEqual([order['id'] for order in self.store.list()], [active['id']])

    @patch('conditional_orders.connection.trading_client_for')
    @patch('conditional_orders.connection.client_for')
    @patch('conditional_orders.connection.credential_id', return_value='credential')
    @patch('conditional_orders.connection.load_credentials', return_value={'key_name': 'key', 'private_key': 'secret'})
    def test_trigger_executes_preview_bound_market_buy(self, _load, _fingerprint, client_for, trading_for):
        order = self.create(trigger='100')
        self.store.apply_price('BTC-USD', Decimal('99'))
        preview_client = MagicMock()
        preview_client.get_api_key_permissions.return_value.to_dict.return_value = {
            'can_view': True, 'can_trade': True, 'can_transfer': False}
        preview_client.get_product.return_value.to_dict.return_value = {
            'product_id': 'BTC-USDC', 'product_type': 'SPOT', 'status': 'online',
            'base_increment': '0.00000001', 'quote_increment': '0.01', 'price_increment': '0.01',
            'base_min_size': '0.00000001', 'base_max_size': '1000',
            'quote_min_size': '1', 'quote_max_size': '1000000'}
        preview_client.get_accounts.return_value.to_dict.return_value = {
            'accounts': [{'currency': 'USDC', 'active': True, 'ready': True,
                          'available_balance': {'currency': 'USDC', 'value': '1000'}}],
            'has_next': False}
        preview_client.preview_market_order_buy.return_value.to_dict.return_value = {
            'preview_id': 'preview-id', 'errs': [], 'warning': [], 'commission_total': '1'}
        trading_client = MagicMock()
        trading_client.get_api_key_permissions.return_value.to_dict.return_value = {
            'can_view': True, 'can_trade': True, 'can_transfer': False}
        trading_client.get_accounts.return_value.to_dict.return_value = preview_client.get_accounts.return_value.to_dict.return_value
        trading_client.create_previewed_market_buy.return_value.to_dict.return_value = {
            'success': True, 'success_response': {'order_id': 'coinbase-order'}}
        client_for.return_value = nullcontext(preview_client)
        trading_for.return_value = nullcontext(trading_client)
        journal = MagicMock()
        ConditionalOrderMonitor(self.store, journal)._execute(order['id'])
        result = self.store.get(order['id'])
        self.assertEqual(result['status'], 'PLACED')
        self.assertEqual(result['order_id'], 'coinbase-order')
        self.assertIn('900 USDC', result['detail'])
        trading_client.create_previewed_market_buy.assert_called_once()
        self.assertEqual(trading_client.create_previewed_market_buy.call_args.args[2], '900')


if __name__ == '__main__':
    unittest.main()
