"""IPv4 connections for Coinbase, preserving the original HTTPS hostname and TLS checks."""
import socket

from requests.adapters import HTTPAdapter
from requests.exceptions import ProxyError
from requests.utils import select_proxy
from urllib3.connection import HTTPSConnection
from urllib3.connectionpool import HTTPSConnectionPool
from urllib3.exceptions import ConnectTimeoutError, NameResolutionError, NewConnectionError
from urllib3.util.connection import create_connection


class IPv4HTTPSConnection(HTTPSConnection):
    def _new_conn(self):
        # Only socket destination resolution changes. HTTPSConnection.connect still
        # uses api.coinbase.com for SNI and certificate verification.
        try:
            addresses = socket.getaddrinfo(self._dns_host, self.port or 443, socket.AF_INET, socket.SOCK_STREAM)
        except socket.gaierror as error:
            raise NameResolutionError(self.host, self, error) from error
        last_error = None
        for _, _, _, _, destination in addresses:
            try:
                return create_connection(destination, self.timeout, source_address=self.source_address,
                                         socket_options=self.socket_options)
            except OSError as error:
                last_error = error
        if isinstance(last_error, socket.timeout):
            raise ConnectTimeoutError(self, 'Coinbase IPv4 connection timed out.') from last_error
        raise NewConnectionError(self, 'Could not connect to Coinbase over IPv4.') from last_error


class IPv4HTTPSConnectionPool(HTTPSConnectionPool):
    ConnectionCls = IPv4HTTPSConnection


class CoinbaseIPv4Adapter(HTTPAdapter):
    def init_poolmanager(self, *args, **kwargs):
        super().init_poolmanager(*args, **kwargs)
        self.poolmanager.pool_classes_by_scheme = {
            **self.poolmanager.pool_classes_by_scheme, 'https': IPv4HTTPSConnectionPool}

    def send(self, request, **kwargs):
        if select_proxy(request.url, kwargs.get('proxies') or {}):
            raise ProxyError('The Coinbase IPv4 transport requires a direct connection, without a configured proxy.')
        return super().send(request, **kwargs)


def use_coinbase_ipv4(client):
    client.session.mount('https://api.coinbase.com/', CoinbaseIPv4Adapter())
    return client
