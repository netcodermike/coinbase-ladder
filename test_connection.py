"""All credential and network operations are mocked. No real account is accessed."""
import json
import unittest
from unittest.mock import ANY, patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from requests.exceptions import HTTPError
from requests import Response

import connection
from app import app, plans, liquidation_plans, trade_plans, local_trigger_plans


class ConnectionTests(unittest.TestCase):
    def setUp(self):
        private = ec.generate_private_key(ec.SECP256R1())
        self.secret = private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()).decode()
        self.credentials = dict(key_name='organizations/test-org/apiKeys/12345678-1234-1234-1234-123456789012', private_key=self.secret)
        self.vault_patch = patch('connection.vault')
        self.vault = self.vault_patch.start().return_value
        self.addCleanup(self.vault_patch.stop)
        self.vault.get_password.return_value = json.dumps(self.credentials)
        self.sdk_patch = patch('connection.PreviewClient')
        self.sdk = self.sdk_patch.start().return_value
        self.addCleanup(self.sdk_patch.stop)
        self.sdk.get_api_key_permissions.return_value.to_dict.return_value = dict(can_view=True, can_trade=True, can_transfer=False)
        self.sdk.get_product.return_value.to_dict.return_value = dict(
            product_id='SUI-USD', product_type='SPOT', status='online', base_increment='0.1',
            quote_increment='0.01', price_increment='0.0001', base_min_size='0.1',
            base_max_size='1000000', quote_min_size='1', quote_max_size='1000000')
        self.sdk.preview_limit_order_gtc_buy.return_value.to_dict.return_value = dict(
            preview_id='test-preview-id', errs=[], warning=[], commission_total='0.25')
        self.sdk.preview_limit_order_gtc_sell.return_value.to_dict.return_value = dict(
            preview_id='test-sell-preview-id', errs=[], warning=[], commission_total='0.25')
        self.sdk.preview_market_order_sell.return_value.to_dict.return_value = dict(
            preview_id='test-market-preview-id', errs=[], warning=[], commission_total='0.40',
            order_total='99.60')
        self.sdk.preview_market_order_buy.return_value.to_dict.return_value = dict(
            preview_id='test-market-buy-preview-id', errs=[], warning=[], commission_total='1.00',
            order_total='249.00')
        self.sdk.get_accounts.return_value.to_dict.return_value = dict(accounts=[
            dict(currency='USD', active=True, ready=True,
                 available_balance=dict(currency='USD', value='1000')),
            dict(currency='SUI', active=True, ready=True,
                 available_balance=dict(currency='SUI', value='50'))], has_next=False)
        self.sdk.list_orders.return_value.to_dict.return_value = dict(orders=[], has_next=False)
        self.trade_patch = patch('connection.TradingClient')
        self.trade_sdk = self.trade_patch.start().return_value
        self.addCleanup(self.trade_patch.stop)
        self.trade_sdk.get_api_key_permissions.return_value.to_dict.return_value = dict(
            can_view=True, can_trade=True, can_transfer=False)
        self.trade_sdk.get_accounts.return_value.to_dict.return_value = self.sdk.get_accounts.return_value.to_dict.return_value
        self.trade_sdk.list_orders.return_value.to_dict.return_value = dict(orders=[], has_next=False)
        self.trade_sdk.cancel_orders.return_value.to_dict.return_value = dict(results=[])
        self.trade_sdk.create_previewed_limit_buy.return_value.to_dict.return_value = dict(
            success=True, success_response=dict(order_id='test-order-id'))
        self.trade_sdk.create_previewed_limit_sell.return_value.to_dict.return_value = dict(
            success=True, success_response=dict(order_id='test-sell-order-id'))
        self.trade_sdk.create_previewed_market_sell.return_value.to_dict.return_value = dict(
            success=True, success_response=dict(order_id='test-market-order-id'))
        self.trade_sdk.create_previewed_market_buy.return_value.to_dict.return_value = dict(
            success=True, success_response=dict(order_id='test-market-buy-order-id'))
        self.journal_patch = patch('app.journal')
        self.journal_patch.start()
        self.addCleanup(self.journal_patch.stop)
        app.config['TESTING'] = True
        plans.clear()
        liquidation_plans.clear()
        trade_plans.clear()
        local_trigger_plans.clear()
        self.client = app.test_client()
        self.client.get('/')
        with self.client.session_transaction() as session:
            self.token = session['csrf']

    def post(self, path, data=None):
        return self.client.post(path, json=data or {}, headers={'X-CSRF-Token': self.token})

    def start(self):
        response = self.post('/api/preview/start', dict(
            product='SUI-USD', budget='100', ladder='2,50\n4,50', cancel_existing=False))
        self.assertEqual(response.status_code, 200, response.json)
        return response.json['plan_id']

    def complete(self):
        plan = self.start()
        self.post('/api/preview/row', dict(plan_id=plan, index=0))
        final = self.post('/api/preview/row', dict(plan_id=plan, index=1))
        self.assertTrue(final.json['summary']['ready_to_place'], final.json)
        return plan, final.json['summary']['confirmation_phrase']

    def complete_with_cancel(self):
        self.sdk.list_orders.return_value.to_dict.return_value = dict(orders=[
            dict(order_id='existing-buy', product_id='SUI-USD', side='BUY', status='OPEN'),
            dict(order_id='existing-sell', product_id='SUI-USD', side='SELL', status='OPEN'),
        ], has_next=False)
        response = self.post('/api/preview/start', dict(
            product='SUI-USD', budget='100', ladder='2,50\n4,50', cancel_existing=True))
        self.assertEqual(response.status_code, 200, response.json)
        plan = response.json['plan_id']
        self.post('/api/preview/row', dict(plan_id=plan, index=0))
        final = self.post('/api/preview/row', dict(plan_id=plan, index=1))
        summary = final.json['summary']
        self.assertTrue(summary['ready_to_place'], final.json)
        self.assertEqual(summary['cancellation']['current_open_count'], 1)
        self.assertIn('CANCEL ALL SUI BUY ORDERS', summary['confirmation_phrase'])
        return plan, summary['confirmation_phrase']

    def complete_sell(self, cancel_existing=False):
        if cancel_existing:
            self.sdk.list_orders.return_value.to_dict.return_value = dict(orders=[
                dict(order_id='existing-buy', product_id='SUI-USD', side='BUY', status='OPEN'),
                dict(order_id='existing-sell', product_id='SUI-USDC', side='SELL', status='OPEN'),
            ], has_next=False)
        response = self.post('/api/preview/start', dict(
            product='SUI-USD', side='SELL', budget='100', ladder='2,50\n4,50',
            cancel_existing=cancel_existing))
        self.assertEqual(response.status_code, 200, response.json)
        plan = response.json['plan_id']
        self.post('/api/preview/row', dict(plan_id=plan, index=0))
        final = self.post('/api/preview/row', dict(plan_id=plan, index=1))
        self.assertTrue(final.json['summary']['ready_to_place'], final.json)
        return plan, final.json['summary']

    def test_save_only_after_verified_and_no_secret_in_response(self):
        response = self.post('/api/connection/save', self.credentials)
        self.assertEqual(response.status_code, 200)
        self.vault.set_password.assert_called_once()
        self.assertNotIn(self.secret, response.get_data(as_text=True))
        self.assertNotIn(self.credentials['key_name'], response.get_data(as_text=True))

    def test_bad_credentials_not_saved(self):
        response = self.post('/api/connection/save', dict(key_name=self.credentials['key_name'], private_key='not-a-key'))
        self.assertEqual(response.status_code, 400)
        self.vault.set_password.assert_not_called()
        self.sdk.get_api_key_permissions.assert_not_called()

    def test_failed_test_keeps_old_credentials(self):
        self.sdk.get_api_key_permissions.side_effect = HTTPError('DO NOT EXPOSE SECRET OR JWT')
        response = self.post('/api/connection/save', self.credentials)
        self.assertEqual(response.status_code, 502)
        self.assertNotIn('DO NOT EXPOSE', response.get_data(as_text=True))
        self.vault.set_password.assert_not_called()

    def test_transfer_permission_rejected(self):
        self.sdk.get_api_key_permissions.return_value.to_dict.return_value['can_transfer'] = True
        response = self.post('/api/connection/save', self.credentials)
        self.assertEqual(response.status_code, 400)
        self.vault.set_password.assert_not_called()

    def test_status_returns_only_saved_flag(self):
        self.assertEqual(self.post('/api/connection/status').json, {'saved': True})

    def test_private_key_newlines_supported(self):
        self.assertEqual(connection.validate_credentials(self.credentials['key_name'], self.secret.replace('\n', '\\n'))['private_key'], self.secret.strip())

    def test_no_key_blocks_preview(self):
        self.vault.get_password.return_value = None
        response = self.post('/api/preview/start', dict(
            product='SUI-USD', budget='100', ladder='2,100', cancel_existing=False))
        self.assertEqual(response.status_code, 400)

    def test_per_row_preview_payload_and_decimal_summary(self):
        plan = self.start()
        first = self.post('/api/preview/row', dict(plan_id=plan, index=0))
        self.assertTrue(first.json['result']['accepted'])
        self.assertIsNone(first.json['summary']['fee_total'])
        self.sdk.preview_limit_order_gtc_buy.assert_called_once_with(product_id='SUI-USD', base_size='25', limit_price='2', post_only=True)
        repeated = self.post('/api/preview/row', dict(plan_id=plan, index=0))
        self.assertEqual(repeated.json, first.json)
        self.sdk.preview_limit_order_gtc_buy.assert_called_once()
        last = self.post('/api/preview/row', dict(plan_id=plan, index=1))
        self.assertEqual(last.json['summary']['fee_total'], '0.50')
        self.assertEqual(last.json['summary']['estimated_cost'], '100.50')
        self.assertTrue(last.json['summary']['all_accepted'])
        self.assertTrue(last.json['summary']['ready_to_place'])
        self.assertEqual(last.json['summary']['available_balance'], '1000')

    def test_whole_ladder_confirmation_places_exact_previewed_rows_once(self):
        plan, phrase = self.complete()
        wrong = self.post('/api/orders/place', dict(plan_id=plan, confirmation='PLACE SOMETHING'))
        self.assertEqual(wrong.status_code, 400)
        self.trade_sdk.create_previewed_limit_buy.assert_not_called()
        response = self.post('/api/orders/place', dict(plan_id=plan, confirmation=phrase))
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual(response.json['state'], 'placed')
        self.assertEqual(response.json['placed'], 2)
        calls = self.trade_sdk.create_previewed_limit_buy.call_args_list
        self.assertEqual([call.kwargs['limit_price'] for call in calls], ['2', '4'])
        self.assertEqual([call.kwargs['base_size'] for call in calls], ['25', '12.5'])
        self.assertTrue(all(call.kwargs['preview_id'] == 'test-preview-id' for call in calls))
        repeated = self.post('/api/orders/place', dict(plan_id=plan, confirmation=phrase))
        self.assertEqual(repeated.status_code, 400)
        self.assertEqual(self.trade_sdk.create_previewed_limit_buy.call_count, 2)

    def test_sell_preview_funding_and_placement_use_base_asset(self):
        plan, summary = self.complete_sell()
        self.assertEqual(summary['side'], 'SELL')
        self.assertEqual(summary['funding_currency'], 'SUI')
        self.assertEqual(summary['required_balance'], '37.5')
        self.assertEqual(summary['estimated_proceeds'], '99.50')
        self.assertIsNone(summary['estimated_cost'])
        self.assertIn('SUI-USD SELL ORDERS', summary['confirmation_phrase'])
        self.sdk.preview_limit_order_gtc_sell.assert_called()
        response = self.post('/api/orders/place', dict(
            plan_id=plan, confirmation=summary['confirmation_phrase']))
        self.assertEqual(response.json['state'], 'placed')
        self.assertEqual(self.trade_sdk.create_previewed_limit_sell.call_count, 2)
        self.trade_sdk.create_previewed_limit_buy.assert_not_called()

    def test_sell_preview_requires_enough_base_asset(self):
        self.sdk.get_accounts.return_value.to_dict.return_value['accounts'][1]['available_balance']['value'] = '1'
        response = self.post('/api/preview/start', dict(
            product='SUI-USD', side='SELL', budget='100', ladder='2,50\n4,50',
            cancel_existing=False))
        plan = response.json['plan_id']
        self.post('/api/preview/row', dict(plan_id=plan, index=0))
        final = self.post('/api/preview/row', dict(plan_id=plan, index=1))
        self.assertFalse(final.json['summary']['ready_to_place'])
        self.assertFalse(final.json['summary']['funding_sufficient_now'])

    def test_empty_cancellation_selection_does_not_bypass_funding(self):
        self.sdk.get_accounts.return_value.to_dict.return_value['accounts'][0]['available_balance']['value'] = '1'
        self.sdk.list_orders.return_value.to_dict.return_value = dict(orders=[], has_next=False)
        response = self.post('/api/preview/start', dict(
            product='SUI-USD', side='BUY', budget='100', ladder='2,50\n4,50',
            cancel_existing=True))
        plan = response.json['plan_id']
        self.post('/api/preview/row', dict(plan_id=plan, index=0))
        final = self.post('/api/preview/row', dict(plan_id=plan, index=1))
        self.assertEqual(final.json['summary']['cancellation']['current_open_count'], 0)
        self.assertFalse(final.json['summary']['ready_to_place'])

    def test_sell_ladder_cancels_only_existing_sells(self):
        plan, summary = self.complete_sell(cancel_existing=True)
        self.assertEqual(summary['cancellation']['current_open_count'], 1)
        self.assertIn('CANCEL ALL SUI SELL ORDERS', summary['confirmation_phrase'])
        active = dict(orders=[
            dict(order_id='existing-buy', product_id='SUI-USD', side='BUY', status='OPEN'),
            dict(order_id='existing-sell', product_id='SUI-USDC', side='SELL', status='OPEN'),
        ], has_next=False)
        empty = dict(orders=[], has_next=False)
        self.trade_sdk.list_orders.return_value.to_dict.side_effect = [empty, active, empty, empty, empty] + [empty] * 5
        self.trade_sdk.cancel_orders.return_value.to_dict.return_value = dict(
            results=[dict(order_id='existing-sell', success=True)])
        response = self.post('/api/orders/place', dict(
            plan_id=plan, confirmation=summary['confirmation_phrase']))
        self.assertEqual(response.json['state'], 'placed')
        self.trade_sdk.cancel_orders.assert_called_once_with(order_ids=['existing-sell'])
        for call in self.trade_sdk.list_orders.call_args_list:
            self.assertEqual(call.kwargs['order_side'], 'SELL')

    def test_cannot_place_before_complete_preview_or_without_funding(self):
        plan = self.start()
        phrase = plans[plan]['confirmation']
        self.assertEqual(self.post('/api/orders/place', dict(plan_id=plan, confirmation=phrase)).status_code, 400)
        self.sdk.get_accounts.return_value.to_dict.return_value['accounts'][0]['available_balance']['value'] = '1'
        self.post('/api/preview/row', dict(plan_id=plan, index=0))
        final = self.post('/api/preview/row', dict(plan_id=plan, index=1))
        self.assertFalse(final.json['summary']['ready_to_place'])
        self.assertEqual(self.post('/api/orders/place', dict(plan_id=plan, confirmation=phrase)).status_code, 400)

    def test_submission_stops_on_uncertain_network_result(self):
        plan, phrase = self.complete()
        self.trade_sdk.create_previewed_limit_buy.side_effect = [
            self.trade_sdk.create_previewed_limit_buy.return_value, HTTPError('secret raw server text')]
        response = self.post('/api/orders/place', dict(plan_id=plan, confirmation=phrase))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json['state'], 'uncertain')
        self.assertEqual(response.json['placed'], 1)
        self.assertNotIn('secret', response.get_data(as_text=True))
        self.assertEqual(self.trade_sdk.create_previewed_limit_buy.call_count, 2)

    def test_selected_asset_buy_orders_are_cancelled_before_new_ladder(self):
        plan, phrase = self.complete_with_cancel()
        active = dict(orders=[
                dict(order_id='existing-buy', product_id='SUI-USDC', side='BUY', status='OPEN'),
                dict(order_id='existing-sell', product_id='SUI-USDC', side='SELL', status='OPEN'),
            ], has_next=False)
        empty = dict(orders=[], has_next=False)
        self.trade_sdk.list_orders.return_value.to_dict.side_effect = [empty, active, empty, empty, empty] + [empty] * 5
        self.trade_sdk.cancel_orders.return_value.to_dict.return_value = dict(
            results=[dict(order_id='existing-buy', success=True)])
        response = self.post('/api/orders/place', dict(plan_id=plan, confirmation=phrase))
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual(response.json['state'], 'placed')
        self.assertEqual(response.json['cancellation']['state'], 'confirmed')
        self.trade_sdk.cancel_orders.assert_called_once_with(order_ids=['existing-buy'])
        self.assertEqual(self.trade_sdk.create_previewed_limit_buy.call_count, 2)
        for call in self.trade_sdk.list_orders.call_args_list:
            self.assertEqual(call.kwargs['order_side'], 'BUY')
            self.assertEqual(call.kwargs['product_type'], 'SPOT')
            self.assertEqual(call.kwargs['product_ids'], ['SUI-USD', 'SUI-USDC'])
            self.assertEqual(len(call.kwargs['order_status']), 1)

    def test_failed_buy_cancellation_blocks_all_new_orders(self):
        plan, phrase = self.complete_with_cancel()
        self.trade_sdk.list_orders.return_value.to_dict.return_value = dict(orders=[
            dict(order_id='existing-buy', product_id='SUI-USD', side='BUY', status='OPEN')
        ], has_next=False)
        self.trade_sdk.cancel_orders.return_value.to_dict.return_value = dict(
            results=[dict(order_id='existing-buy', success=False, failure_reason='UNKNOWN')])
        response = self.post('/api/orders/place', dict(plan_id=plan, confirmation=phrase))
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual(response.json['state'], 'cancel_partial')
        self.assertEqual(response.json['placed'], 0)
        self.trade_sdk.create_previewed_limit_buy.assert_not_called()

    def test_sell_orders_are_never_selected_for_cancellation(self):
        plan, phrase = self.complete_with_cancel()
        self.trade_sdk.list_orders.return_value.to_dict.return_value = dict(orders=[
            dict(order_id='existing-sell', product_id='SUI-USD', side='SELL', status='OPEN')
        ], has_next=False)
        response = self.post('/api/orders/place', dict(plan_id=plan, confirmation=phrase))
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual(response.json['cancellation']['state'], 'none_found')
        self.trade_sdk.cancel_orders.assert_not_called()
        self.assertEqual(self.trade_sdk.create_previewed_limit_buy.call_count, 2)

    def test_api_200_with_errors_is_rejected(self):
        plan = self.start()
        self.sdk.preview_limit_order_gtc_buy.return_value.to_dict.return_value['errs'] = ['PREVIEW_INSUFFICIENT_FUND']
        response = self.post('/api/preview/row', dict(plan_id=plan, index=0))
        self.assertFalse(response.json['result']['accepted'])

    def test_missing_errors_and_preview_id_fail_closed(self):
        plan = self.start()
        self.sdk.preview_limit_order_gtc_buy.return_value.to_dict.return_value = {}
        response = self.post('/api/preview/row', dict(plan_id=plan, index=0))
        self.assertFalse(response.json['result']['accepted'])
        self.assertIsNone(response.json['result']['commission'])

    def test_session_isolation_and_expiry(self):
        plan = self.start()
        other = app.test_client()
        other.get('/')
        with other.session_transaction() as session:
            token = session['csrf']
        response = other.post('/api/preview/row', json=dict(plan_id=plan, index=0), headers={'X-CSRF-Token': token})
        self.assertEqual(response.status_code, 400)
        plans[plan]['created'] -= 601
        self.assertEqual(self.post('/api/preview/row', dict(plan_id=plan, index=0)).status_code, 400)

    def test_forget_invalidates_plans(self):
        self.start()
        liquidation_plans['test'] = {'owner': 'test'}
        self.assertEqual(self.post('/api/connection/forget').status_code, 200)
        self.vault.delete_password.assert_called_once_with(connection.SERVICE, connection.USERNAME)
        self.assertFalse(plans)
        self.assertFalse(liquidation_plans)

    def test_sell_all_preview_excludes_cash_and_builds_preview_bound_plan(self):
        response = self.post('/api/liquidation/preview')
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual(response.json['minimum_value'], '10')
        self.assertEqual([row['asset'] for row in response.json['rows']], ['SUI'])
        self.assertEqual(response.json['rows'][0]['product'], 'SUI-USD')
        self.assertEqual(response.json['rows'][0]['base_size'], '50')
        self.assertNotIn('preview_id', response.get_data(as_text=True))
        self.sdk.preview_market_order_sell.assert_called_once_with(product_id='SUI-USD', base_size='50')

    def test_sell_all_skips_crypto_below_default_ten_dollar_minimum(self):
        self.sdk.preview_market_order_sell.return_value.to_dict.return_value['order_total'] = '9.99'
        response = self.post('/api/liquidation/preview')
        self.assertEqual(response.status_code, 400)
        self.assertIn('No crypto balance passed', response.json['error'])
        self.assertFalse(liquidation_plans)
        self.trade_sdk.create_previewed_market_sell.assert_not_called()

    def test_sell_all_uses_custom_minimum(self):
        self.sdk.preview_market_order_sell.return_value.to_dict.return_value['order_total'] = '9.99'
        response = self.post('/api/liquidation/preview', dict(minimum_value='5'))
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual(response.json['minimum_value'], '5')
        self.assertEqual([row['asset'] for row in response.json['rows']], ['SUI'])
        self.assertEqual(liquidation_plans[response.json['plan_id']]['minimum_value'], '5')

    def test_sell_all_rejects_invalid_minimum(self):
        response = self.post('/api/liquidation/preview', dict(minimum_value='-1'))
        self.assertEqual(response.status_code, 400)
        self.assertIn('Minimum estimated sale value', response.json['error'])
        self.sdk.preview_market_order_sell.assert_not_called()

    def test_sell_all_requires_exact_confirmation_and_submits_previewed_market_sell(self):
        preview = self.post('/api/liquidation/preview').json
        wrong = self.post('/api/liquidation/place', dict(plan_id=preview['plan_id'], confirmation='SELL'))
        self.assertEqual(wrong.status_code, 400)
        self.trade_sdk.create_previewed_market_sell.assert_not_called()
        response = self.post('/api/liquidation/place', dict(
            plan_id=preview['plan_id'], confirmation=preview['confirmation']))
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual(response.json['state'], 'placed')
        self.trade_sdk.create_previewed_market_sell.assert_called_once_with(
            client_order_id=unittest.mock.ANY, product_id='SUI-USD', base_size='50',
            preview_id='test-market-preview-id')

    def test_sell_all_rechecks_every_balance_before_first_submission(self):
        preview = self.post('/api/liquidation/preview').json
        self.trade_sdk.get_accounts.return_value.to_dict.return_value['accounts'][1]['available_balance']['value'] = '49'
        response = self.post('/api/liquidation/place', dict(
            plan_id=preview['plan_id'], confirmation=preview['confirmation']))
        self.assertEqual(response.status_code, 400)
        self.trade_sdk.create_previewed_market_sell.assert_not_called()

    def test_sell_all_immediate_mode_skips_typed_confirmation(self):
        preview = self.post('/api/liquidation/preview', dict(
            minimum_value='10', immediate=True))
        self.assertEqual(preview.status_code, 200, preview.json)
        self.assertTrue(preview.json['immediate'])
        self.assertIsNone(preview.json['confirmation'])
        placed = self.post('/api/liquidation/place', dict(plan_id=preview.json['plan_id']))
        self.assertEqual(placed.json['state'], 'placed')

    def test_trade_percent_market_buy_uses_available_quote_balance(self):
        preview = self.post('/api/trade/preview', dict(
            product='SUI-USD', side='BUY', order_type='MARKET',
            size_mode='PERCENT', size='25', immediate=False))
        self.assertEqual(preview.status_code, 200, preview.json)
        self.assertEqual(preview.json['quote_size'], '250')
        self.assertEqual(preview.json['available'], '1000')
        self.assertEqual(preview.json['required'], '250')
        self.sdk.preview_market_order_buy.assert_called_once_with(
            product_id='SUI-USD', quote_size='250')
        placed = self.post('/api/trade/place', dict(
            plan_id=preview.json['plan_id'], confirmation=preview.json['confirmation']))
        self.assertEqual(placed.json['state'], 'placed')
        self.trade_sdk.create_previewed_market_buy.assert_called_once_with(
            ANY, 'SUI-USD', '250', 'test-market-buy-preview-id')

    def test_trade_percent_limit_sell_uses_available_crypto_balance(self):
        preview = self.post('/api/trade/preview', dict(
            product='SUI-USD', side='SELL', order_type='LIMIT', limit_price='2',
            size_mode='PERCENT', size='50', immediate=False))
        self.assertEqual(preview.status_code, 200, preview.json)
        self.assertEqual(preview.json['base_size'], '25')
        self.assertEqual(preview.json['required'], '25')
        self.sdk.preview_limit_order_gtc_sell.assert_called_with(
            product_id='SUI-USD', base_size='25', limit_price='2', post_only=False)

    def test_trade_immediate_mode_places_without_typed_confirmation(self):
        preview = self.post('/api/trade/preview', dict(
            product='SUI-USD', side='SELL', order_type='MARKET',
            size_mode='PERCENT', size='10', immediate=True))
        self.assertEqual(preview.status_code, 200, preview.json)
        self.assertTrue(preview.json['immediate'])
        self.assertIsNone(preview.json['confirmation'])
        placed = self.post('/api/trade/place', dict(plan_id=preview.json['plan_id']))
        self.assertEqual(placed.json['state'], 'placed')
        self.trade_sdk.create_previewed_market_sell.assert_called_once_with(
            ANY, 'SUI-USD', '5', 'test-market-preview-id')

    @patch('app.local_order_store')
    def test_local_trigger_requires_review_then_arms_persistent_order(self, store):
        preview = self.post('/api/local-orders/preview', dict(
            product='SUI-USD', side='BUY', order_type='LIMIT', size_mode='PERCENT',
            size='90', limit_price='1.5', immediate=False))
        self.assertEqual(preview.status_code, 200, preview.json)
        self.assertEqual(preview.json['kind'], 'local_trigger')
        self.assertEqual(preview.json['required'], '900')
        self.assertEqual(preview.json['confirmation'], 'ARM LOCAL BUY SUI-USD AT 1.5')
        store.create.return_value = dict(
            id='local-id', product='SUI-USD', trigger_price='1.5', size_mode='PERCENT',
            size_value='90', funding_currency='USD', status='ARMED')
        wrong = self.post('/api/local-orders/arm', dict(
            plan_id=preview.json['plan_id'], confirmation='WRONG'))
        self.assertEqual(wrong.status_code, 400)
        armed = self.post('/api/local-orders/arm', dict(
            plan_id=preview.json['plan_id'], confirmation=preview.json['confirmation']))
        self.assertEqual(armed.status_code, 200, armed.json)
        self.assertEqual(armed.json['state'], 'armed')
        store.create.assert_called_once()

    @patch('app.local_order_store')
    def test_immediate_mode_arms_local_trigger_without_confirmation(self, store):
        preview = self.post('/api/local-orders/preview', dict(
            product='SUI-USD', side='BUY', order_type='LIMIT', size_mode='PERCENT',
            size='90', limit_price='1.5', immediate=True))
        self.assertEqual(preview.status_code, 200, preview.json)
        self.assertTrue(preview.json['immediate'])
        self.assertIsNone(preview.json['confirmation'])
        store.create.return_value = dict(
            id='immediate-local-id', product='SUI-USD', trigger_price='1.5',
            size_mode='PERCENT', size_value='90', funding_currency='USD', status='ARMED')
        armed = self.post('/api/local-orders/arm', dict(plan_id=preview.json['plan_id']))
        self.assertEqual(armed.status_code, 200, armed.json)
        self.assertEqual(armed.json['state'], 'armed')
        self.trade_sdk.create_previewed_limit_buy.assert_not_called()
        self.trade_sdk.create_previewed_market_buy.assert_not_called()

    @patch('app.local_order_store')
    def test_cancelled_local_triggers_can_be_removed_individually_or_together(self, store):
        store.remove_cancelled.return_value = True
        one = self.post('/api/local-orders/remove-cancelled', dict(order_id='cancelled-local-id'))
        self.assertEqual(one.status_code, 200, one.json)
        self.assertEqual(one.json['removed'], 1)
        store.remove_cancelled.assert_called_once_with('cancelled-local-id')

        store.remove_all_cancelled.return_value = 3
        all_cancelled = self.post('/api/local-orders/remove-cancelled', dict(all=True))
        self.assertEqual(all_cancelled.status_code, 200, all_cancelled.json)
        self.assertEqual(all_cancelled.json['removed'], 3)
        store.remove_all_cancelled.assert_called_once_with()

    @patch('app.local_order_store')
    def test_non_cancelled_local_trigger_cannot_be_removed(self, store):
        store.remove_cancelled.return_value = False
        response = self.post('/api/local-orders/remove-cancelled', dict(order_id='armed-local-id'))
        self.assertEqual(response.status_code, 400, response.json)
        self.assertIn('Only a cancelled', response.json['error'])

    def test_trade_rejects_percent_over_one_hundred(self):
        response = self.post('/api/trade/preview', dict(
            product='SUI-USD', side='BUY', order_type='MARKET',
            size_mode='PERCENT', size='100.01', immediate=False))
        self.assertEqual(response.status_code, 400)
        self.sdk.preview_market_order_buy.assert_not_called()

    def test_ladder_immediate_mode_skips_typed_confirmation(self):
        response = self.post('/api/preview/start', dict(
            product='SUI-USD', budget='100', ladder='2,50\n4,50',
            cancel_existing=False, immediate=True))
        plan = response.json['plan_id']
        self.post('/api/preview/row', dict(plan_id=plan, index=0))
        final = self.post('/api/preview/row', dict(plan_id=plan, index=1))
        self.assertTrue(final.json['summary']['immediate'])
        self.assertIsNone(final.json['summary']['confirmation_phrase'])
        placed = self.post('/api/orders/place', dict(plan_id=plan))
        self.assertEqual(placed.json['state'], 'placed')

    def test_all_mutations_require_csrf(self):
        for path in ('connection/save', 'connection/test', 'connection/forget', 'preview/start', 'preview/row',
                     'orders/place', 'liquidation/preview', 'liquidation/place',
                     'trade/preview', 'trade/place'):
            self.assertEqual(self.client.post('/api/'+path, json={}).status_code, 403)


class ClientRestrictionTests(unittest.TestCase):
    def test_authentication_diagnostics_redact_server_secrets(self):
        response = Response()
        response.status_code = 401
        response._content = b'{"error":"UNAUTHORIZED","message":"invalid signature SECRET-PRIVATE-KEY eyJtest.token.signature"}'
        diagnostic = connection.authentication_diagnostic(HTTPError(response=response))
        self.assertIn('HTTP 401', diagnostic)
        self.assertIn('UNAUTHORIZED', diagnostic)
        self.assertIn('signature rejected', diagnostic)
        self.assertNotIn('SECRET', diagnostic)
        self.assertNotIn('eyJ', diagnostic)

    def test_plain_unauthorized_retains_status(self):
        response = Response()
        response.status_code = 401
        response._content = b'Unauthorized'
        self.assertIn('HTTP 401', connection.authentication_diagnostic(HTTPError(response=response)))

    def test_unknown_provider_error_is_not_echoed(self):
        response = Response()
        response.status_code = 401
        response._content = b'{"error":"SECRET","message":"sensitive raw content"}'
        diagnostic = connection.authentication_diagnostic(HTTPError(response=response))
        self.assertNotIn('SECRET', diagnostic)
        self.assertNotIn('sensitive', diagnostic)

    def test_actual_sdk_cannot_send_create_order(self):
        client = connection.PreviewClient(api_key=None, api_secret=None)
        try:
            for method, path in [('POST', '/api/v3/brokerage/orders'), ('POST', '/api/v3/brokerage/orders/batch_cancel'), ('GET', '/unrecognized')]:
                with self.assertRaises(ValueError):
                    client.prepare_and_send_request(method, path)
        finally:
            client.session.close()

    def test_actual_preview_method_uses_only_preview_endpoint(self):
        client = connection.PreviewClient(api_key=None, api_secret=None)
        try:
            with patch.object(connection.RESTClient, 'prepare_and_send_request', return_value={'errs': [], 'preview_id': 'test'}) as request:
                client.preview_limit_order_gtc_buy('SUI-USD', '1', '2', post_only=True)
                arguments = request.call_args.args
                self.assertEqual(arguments[0:2], ('POST', '/api/v3/brokerage/orders/preview'))
                self.assertEqual(arguments[3]['order_configuration']['limit_limit_gtc'], dict(base_size='1', limit_price='2', post_only=True))
        finally:
            client.session.close()

    def test_trading_client_allows_only_narrow_preview_bound_orders(self):
        client = connection.TradingClient(api_key=None, api_secret=None)
        try:
            with patch.object(connection.RESTClient, 'prepare_and_send_request', side_effect=[
                    {'success': True, 'success_response': {'order_id': 'buy-order'}},
                    {'success': True, 'success_response': {'order_id': 'sell-order'}},
                    {'success': True, 'success_response': {'order_id': 'market-sell-order'}},
                    {'success': True, 'success_response': {'order_id': 'market-buy-order'}}]) as request:
                response = client.create_previewed_limit_buy('0' * 32, 'ZEC-USDC', '0.1', '1500', 'preview-1')
                self.assertTrue(response.to_dict()['success'])
                payload = request.call_args.args[3]
                self.assertEqual(payload['side'], 'BUY')
                self.assertEqual(payload['preview_id'], 'preview-1')
                self.assertEqual(payload['order_configuration'], {'limit_limit_gtc': {
                    'base_size': '0.1', 'limit_price': '1500', 'post_only': True}})
                response = client.create_previewed_limit_sell('1' * 32, 'ZEC-USDC', '0.1', '1600', 'preview-2')
                self.assertTrue(response.to_dict()['success'])
                self.assertEqual(request.call_args.args[3]['side'], 'SELL')
                response = client.create_previewed_market_sell('2' * 32, 'ZEC-USDC', '0.25', 'preview-3')
                self.assertTrue(response.to_dict()['success'])
                market_payload = request.call_args.args[3]
                self.assertEqual(market_payload['side'], 'SELL')
                self.assertEqual(market_payload['order_configuration'], {'market_market_ioc': {'base_size': '0.25'}})
                self.assertEqual(market_payload['preview_id'], 'preview-3')
                response = client.create_previewed_market_buy('3' * 32, 'ZEC-USDC', '25', 'preview-4')
                self.assertTrue(response.to_dict()['success'])
                market_buy_payload = request.call_args.args[3]
                self.assertEqual(market_buy_payload['side'], 'BUY')
                self.assertEqual(market_buy_payload['order_configuration'], {'market_market_ioc': {'quote_size': '25'}})
            for data in ({}, {'side': 'SELL'}, {'client_order_id': '3' * 32, 'product_id': 'ZEC-USDC',
                         'side': 'BUY', 'order_configuration': {'market_market_ioc': {'base_size': '10'}},
                         'preview_id': 'preview-4'},
                         {'client_order_id': '4' * 32, 'product_id': 'ZEC-USDC', 'side': 'SELL',
                          'order_configuration': {'market_market_ioc': {'quote_size': '10'}},
                          'preview_id': 'preview-5'}):
                with self.assertRaises(ValueError):
                    client.prepare_and_send_request('POST', '/api/v3/brokerage/orders', data=data)
            with self.assertRaises(ValueError):
                client.prepare_and_send_request('POST', '/api/v3/brokerage/orders/batch_cancel', data={})
            with patch.object(connection.RESTClient, 'prepare_and_send_request', return_value={
                    'results': [{'order_id': 'safe-order-id', 'success': True}]}) as request:
                client.prepare_and_send_request(
                    'POST', '/api/v3/brokerage/orders/batch_cancel', data={'order_ids': ['safe-order-id']})
                self.assertEqual(request.call_args.args[0:2],
                                 ('POST', '/api/v3/brokerage/orders/batch_cancel'))
                self.assertEqual(request.call_args.kwargs['data'], {'order_ids': ['safe-order-id']})
            for invalid in (
                    {'order_ids': []}, {'order_ids': ['duplicate', 'duplicate']},
                    {'order_ids': ['bad/id']}, {'order_ids': ['safe'], 'side': 'BUY'}):
                with self.assertRaises(ValueError):
                    client.prepare_and_send_request(
                        'POST', '/api/v3/brokerage/orders/batch_cancel', data=invalid)
        finally:
            client.session.close()


if __name__ == '__main__':
    unittest.main()
