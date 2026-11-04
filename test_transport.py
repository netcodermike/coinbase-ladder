import socket
import unittest
from unittest.mock import patch

import requests
from requests.exceptions import ProxyError
from transport import IPv4HTTPSConnection, CoinbaseIPv4Adapter, IPv4HTTPSConnectionPool


class TransportTests(unittest.TestCase):
    def test_ipv4_resolution_retains_original_tls_hostname(self):
        client = IPv4HTTPSConnection('api.coinbase.com', timeout=15)
        with patch('transport.socket.getaddrinfo', return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('192.0.2.1', 443))]) as dns, patch('transport.create_connection') as connect:
            client._new_conn()
            dns.assert_called_once_with('api.coinbase.com', 443, socket.AF_INET, socket.SOCK_STREAM)
            self.assertEqual(connect.call_args.args[0], ('192.0.2.1', 443))
            self.assertEqual(client.host, 'api.coinbase.com')

    def test_second_ipv4_address_tried_on_connection_failure(self):
        addresses = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (ip, 443)) for ip in ('192.0.2.1', '192.0.2.2')]
        with patch('transport.socket.getaddrinfo', return_value=addresses), patch('transport.create_connection', side_effect=[OSError('failed'), 'socket']) as connect:
            self.assertEqual(IPv4HTTPSConnection('api.coinbase.com')._new_conn(), 'socket')
            self.assertEqual(connect.call_count, 2)

    def test_only_custom_pool_is_changed(self):
        custom = CoinbaseIPv4Adapter()
        standard = requests.adapters.HTTPAdapter()
        self.assertIs(custom.poolmanager.pool_classes_by_scheme['https'], IPv4HTTPSConnectionPool)
        self.assertIsNot(standard.poolmanager.pool_classes_by_scheme['https'], IPv4HTTPSConnectionPool)
        custom.close()
        standard.close()

    def test_proxy_does_not_silently_bypass_ipv4_restriction(self):
        custom = CoinbaseIPv4Adapter()
        with self.assertRaises(ProxyError):
            custom.send(requests.Request('GET', 'https://api.coinbase.com/').prepare(), proxies={'https': 'http://example.com:8080'})
        custom.close()
