import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { formatPrice, TradeWorkspace } from './TradeWorkspace';

const exchange = {
  id: 'coinbase', name: 'Coinbase Advanced', capabilities: {},
  market_data: { adapter: 'coinbase-advanced', websocket_url: 'wss://example.test' },
};

describe('TradeWorkspace', () => {
  it('formats displayed prices with exactly two decimals', () => {
    expect(formatPrice('86694.2')).toMatch(/86,694\.20|86\.694,20/);
    expect(formatPrice('0.10151')).toBe('0.10');
  });

  beforeEach(() => {
    document.head.innerHTML = '<meta name="csrf-token" content="test-token">';
    document.body.innerHTML = '<input id="immediate-mode" type="checkbox">';
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      if (String(input).endsWith('/api/exchange/status')) {
        return { ok: true, json: async () => ({ saved: true, exchange }) } as Response;
      }
      return { ok: true, json: async () => ({}) } as Response;
    }));
  });

  it('uses percentage sizing from the correct available asset', async () => {
    render(<TradeWorkspace />);
    await screen.findByText('Coinbase connected');
    expect(screen.getByLabelText('USDC available (%)')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'SELL' }));
    expect(screen.getByLabelText('BTC available (%)')).toBeInTheDocument();
  });

  it('shows a limit price only for limit orders', () => {
    render(<TradeWorkspace />);
    expect(screen.queryByLabelText(/Limit price/)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'LIMIT' }));
    expect(screen.getByLabelText('Limit price (USDC)')).toBeInTheDocument();
    expect(screen.getByRole('checkbox', { name: /Hold and monitor locally/ })).toBeChecked();
    expect(screen.getByRole('button', { name: 'Preview local trigger' })).toBeInTheDocument();
  });

  it('lets immediate mode auto-arm without bypassing the local wait', async () => {
    render(<TradeWorkspace />);
    fireEvent.click(screen.getByRole('button', { name: 'LIMIT' }));
    window.dispatchEvent(new CustomEvent('ladder:immediate-mode', { detail: { armed: true } }));
    expect(await screen.findByText(/trigger remains local and still waits/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Validate & arm local trigger' })).toBeInTheDocument();
  });

  it('previews through the exchange-neutral order API', async () => {
    const fetchMock = vi.mocked(fetch);
    fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
      if (String(input).endsWith('/api/exchange/status')) return { ok: true, json: async () => ({ saved: true, exchange }) } as Response;
      return { ok: true, json: async () => ({
        plan_id: 'plan', confirmation: 'PLACE PREVIEWED MARKET BUY BTC-USDC', immediate: false,
        product: 'BTC-USDC', side: 'BUY', order_type: 'MARKET', size_mode: 'PERCENT', requested: '10',
        available: '1000', funding_currency: 'USDC', required: '100', base_size: null,
        quote_size: '100', limit_price: null, commission: '0.50',
      }) } as Response;
    });
    render(<TradeWorkspace />);
    await screen.findByText('Coinbase connected');
    fireEvent.click(screen.getByRole('button', { name: 'Preview with Coinbase Advanced' }));
    await screen.findByText('Exact order review');
    expect(fetchMock).toHaveBeenCalledWith('/api/order-ticket/preview', expect.anything());
    expect(screen.getByText('PLACE PREVIEWED MARKET BUY BTC-USDC')).toBeInTheDocument();
  });

  it('shows triggers in a newest-first data grid and removes cancelled rows', async () => {
    const fetchMock = vi.mocked(fetch);
    fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith('/api/exchange/status')) return { ok: true, json: async () => ({ saved: true, exchange }) } as Response;
      if (url.endsWith('/api/local-orders/remove-cancelled')) return { ok: true, json: async () => ({ detail: 'Cancelled trigger removed from local history.' }) } as Response;
      if (url.endsWith('/api/local-orders')) return { ok: true, json: async () => ({
        monitor: { running: true, connected: true, detail: 'Monitoring.', products: ['BTC-USDC'] },
        orders: [
          { id: 'old', product: 'BTC-USDC', trigger_price: '80000', size_mode: 'PERCENT', size_value: '10', funding_currency: 'USDC', status: 'CANCELLED', current_price: '86000', price_updated_at: null, created_at: '2026-10-04T12:00:00Z', completed_at: '2026-10-04T13:00:00Z', detail: 'Old trigger', order_id: null },
          { id: 'new', product: 'ZEC-USDC', trigger_price: '400', size_mode: 'AMOUNT', size_value: '25', funding_currency: 'USDC', status: 'ARMED', current_price: '450', price_updated_at: null, created_at: '2026-10-05T12:00:00Z', completed_at: null, detail: 'Newest trigger', order_id: null },
        ],
      }) } as Response;
      return { ok: true, json: async () => ({}) } as Response;
    });
    vi.spyOn(window, 'confirm').mockReturnValue(true);

    render(<TradeWorkspace />);
    const table = await screen.findByRole('table');
    const rows = within(table).getAllByRole('row');
    expect(within(rows[1]).getByText('ZEC-USDC')).toBeInTheDocument();
    expect(within(rows[2]).getByText('BTC-USDC')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Remove all cancelled (1)' })).toBeInTheDocument();

    fireEvent.click(within(rows[2]).getByRole('button', { name: 'Remove' }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith('/api/local-orders/remove-cancelled', expect.objectContaining({
      method: 'POST', body: JSON.stringify({ order_id: 'old' }),
    })));
  });
});
