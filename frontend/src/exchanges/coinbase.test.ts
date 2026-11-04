import { describe, expect, it } from 'vitest';
import { extractTickerPrice, productsMatch } from './coinbase';

describe('Coinbase ticker parsing', () => {
  it('accepts the USD ticker Coinbase returns for a USDC subscription', () => {
    const frame = JSON.stringify({
      channel: 'ticker',
      events: [{ type: 'snapshot', tickers: [{ product_id: 'BTC-USD', price: '86694.2' }] }],
    });
    expect(extractTickerPrice(frame, 'BTC-USDC')).toBe('86694.2');
  });

  it('does not confuse different base assets', () => {
    expect(productsMatch('ETH-USDC', 'BTC-USD')).toBe(false);
  });

  it('accepts an exact non-dollar market but not a different quote', () => {
    expect(productsMatch('ETH-BTC', 'ETH-BTC')).toBe(true);
    expect(productsMatch('ETH-BTC', 'ETH-USD')).toBe(false);
  });
});
