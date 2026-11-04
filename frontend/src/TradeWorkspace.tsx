import { FormEvent, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { openMarketFeed, type ExchangeMetadata, type MarketFeedState } from './exchanges';

type Side = 'BUY' | 'SELL';
type OrderType = 'MARKET' | 'LIMIT';
type SizeMode = 'PERCENT' | 'AMOUNT';

type Preview = {
  kind?: 'local_trigger';
  plan_id: string;
  confirmation: string | null;
  immediate: boolean;
  product: string;
  side: Side;
  order_type: OrderType;
  size_mode: SizeMode;
  requested: string;
  available: string;
  funding_currency: string;
  required: string;
  base_size: string | null;
  quote_size: string | null;
  limit_price: string | null;
  commission: string | null;
};

type PlaceResult = { detail: string; order_id?: string; state?: string; order?: LocalOrder };
type LocalOrder = {
  id: string;
  product: string;
  trigger_price: string;
  size_mode: SizeMode;
  size_value: string;
  funding_currency: string;
  status: string;
  current_price: string | null;
  price_updated_at: string | null;
  created_at: string;
  completed_at: string | null;
  detail: string;
  order_id: string | null;
};
type MonitorState = { running: boolean; connected: boolean; detail: string; products: string[] };
type ConnectionEvent = CustomEvent<{ connected: boolean; busy: boolean }>;
type ImmediateEvent = CustomEvent<{ armed: boolean }>;

export const formatPrice = (value: string | number) => Number(value).toLocaleString(undefined, {
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});

export const newestLocalOrdersFirst = (orders: LocalOrder[]) => [...orders].sort((left, right) => {
  const leftTime = Date.parse(left.created_at);
  const rightTime = Date.parse(right.created_at);
  return (Number.isNaN(rightTime) ? 0 : rightTime) - (Number.isNaN(leftTime) ? 0 : leftTime);
});

const formatCreatedAt = (value: string) => {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? '—' : date.toLocaleString(undefined, {
    month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit', second: '2-digit',
  });
};

const csrf = () => document.querySelector<HTMLMetaElement>('meta[name="csrf-token"]')?.content ?? '';

async function api<T>(url: string, body?: object): Promise<T> {
  const response = await fetch(url, {
    method: body ? 'POST' : 'GET',
    credentials: 'same-origin',
    headers: body ? { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf() } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || `Request failed (${response.status})`);
  return data as T;
}

function useLivePrice(exchange: ExchangeMetadata | undefined, product: string) {
  const [price, setPrice] = useState<string>('—');
  const [feed, setFeed] = useState<MarketFeedState>('connecting');
  const latest = useRef<string | undefined>(undefined);

  useEffect(() => {
    if (!exchange) return;
    latest.current = undefined;
    setPrice('—');
    const publish = window.setInterval(() => {
      if (latest.current) setPrice(latest.current);
    }, 250);
    const marketFeed = openMarketFeed(exchange, product, {
      onPrice: value => { latest.current = value; },
      onState: setFeed,
    });
    return () => {
      window.clearInterval(publish);
      marketFeed.close();
    };
  }, [exchange, product]);

  return { price, feed };
}

export function TradeWorkspace() {
  const [side, setSide] = useState<Side>('BUY');
  const [orderType, setOrderType] = useState<OrderType>('MARKET');
  const [sizeMode, setSizeMode] = useState<SizeMode>('PERCENT');
  const [asset, setAsset] = useState('BTC');
  const [quote, setQuote] = useState('USDC');
  const [size, setSize] = useState('10');
  const [limitPrice, setLimitPrice] = useState('');
  const [holdLocally, setHoldLocally] = useState(true);
  const [connected, setConnected] = useState(false);
  const [connectionBusy, setConnectionBusy] = useState(false);
  const [immediate, setImmediate] = useState(false);
  const [busy, setBusy] = useState(false);
  const [preview, setPreview] = useState<Preview>();
  const [understood, setUnderstood] = useState(false);
  const [confirmation, setConfirmation] = useState('');
  const [status, setStatus] = useState('Choose an order, then preview it with the active exchange.');
  const [exchange, setExchange] = useState<ExchangeMetadata>();
  const [localOrders, setLocalOrders] = useState<LocalOrder[]>([]);
  const [monitor, setMonitor] = useState<MonitorState>();
  const [removingTrigger, setRemovingTrigger] = useState<string>();

  const normalizedAsset = asset.trim().toUpperCase();
  const product = useMemo(() => `${normalizedAsset || 'BTC'}-${quote}`, [normalizedAsset, quote]);
  const { price, feed } = useLivePrice(exchange, product);
  const localMode = side === 'BUY' && orderType === 'LIMIT' && holdLocally;
  const orderedLocalOrders = useMemo(() => newestLocalOrdersFirst(localOrders), [localOrders]);
  const cancelledCount = useMemo(() => localOrders.filter(order => order.status === 'CANCELLED').length, [localOrders]);

  const refreshLocalOrders = useCallback(async () => {
    try {
      const data = await api<{ orders: LocalOrder[]; monitor: MonitorState }>('/api/local-orders');
      setLocalOrders(Array.isArray(data.orders) ? data.orders : []);
      if (data.monitor) setMonitor(data.monitor);
    } catch { /* Status polling must never interrupt order entry. */ }
  }, []);

  useEffect(() => {
    const toggle = document.querySelector<HTMLInputElement>('#immediate-mode');
    setImmediate(Boolean(toggle?.checked));
    const immediateHandler = (event: Event) => setImmediate((event as ImmediateEvent).detail.armed);
    const connectionHandler = (event: Event) => {
      const detail = (event as ConnectionEvent).detail;
      setConnected(detail.connected);
      setConnectionBusy(detail.busy);
    };
    window.addEventListener('ladder:immediate-mode', immediateHandler);
    window.addEventListener('ladder:connection-state', connectionHandler);
    api<{ saved: boolean; exchange: ExchangeMetadata }>('/api/exchange/status')
      .then(data => { setConnected(data.saved); setExchange(data.exchange); })
      .catch(() => undefined);
    return () => {
      window.removeEventListener('ladder:immediate-mode', immediateHandler);
      window.removeEventListener('ladder:connection-state', connectionHandler);
    };
  }, []);

  useEffect(() => {
    refreshLocalOrders();
    const timer = window.setInterval(refreshLocalOrders, 1000);
    return () => window.clearInterval(timer);
  }, [refreshLocalOrders]);

  useEffect(() => {
    setPreview(undefined);
    setUnderstood(false);
    setConfirmation('');
  }, [side, orderType, sizeMode, asset, quote, size, limitPrice, holdLocally, immediate]);

  const place = async (plan: Preview, phrase = '') => {
    setBusy(true);
    setStatus('Submitting the exact preview-bound order. Keep this page open…');
    try {
      const endpoint = plan.kind === 'local_trigger' ? '/api/local-orders/arm' : '/api/order-ticket/place';
      const result = await api<PlaceResult>(endpoint, { plan_id: plan.plan_id, confirmation: phrase });
      setStatus(`${result.detail}${result.order_id ? ` Coinbase order ID: ${result.order_id}.` : ''}`);
      setPreview(undefined);
      await refreshLocalOrders();
    } catch (error) {
      setStatus(`${(error as Error).message} If submission may have started, verify Coinbase before retrying.`);
    } finally {
      setBusy(false);
    }
  };

  const submitPreview = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setPreview(undefined);
    setUnderstood(false);
    setConfirmation('');
    setStatus('Checking balance, product rules, and Coinbase order preview…');
    try {
      const endpoint = localMode ? '/api/local-orders/preview' : '/api/order-ticket/preview';
      const data = await api<Preview>(endpoint, {
        product,
        side,
        order_type: orderType,
        size_mode: sizeMode,
        size,
        limit_price: limitPrice,
        immediate,
      });
      setPreview(data);
      if (data.immediate) {
        setStatus(data.kind === 'local_trigger'
          ? 'Trigger validated. Immediate mode is arming it locally without another confirmation…'
          : 'Preview passed. Immediate mode is submitting the order…');
        setBusy(false);
        await place(data);
      } else {
        setStatus(data.kind === 'local_trigger'
          ? 'Local trigger preview passed. Review and confirm; no Coinbase order has been submitted.'
          : `${exchange?.name ?? 'Exchange'} preview passed. Review and confirm; nothing has been placed.`);
      }
    } catch (error) {
      setStatus(`${(error as Error).message} No order was placed.`);
    } finally {
      setBusy(false);
    }
  };

  const quantity = preview?.side === 'BUY' && preview.order_type === 'MARKET'
    ? `${preview.quote_size} ${preview.funding_currency}`
    : `${preview?.base_size} ${preview?.product.split('-')[0]}`;
  const canPlace = Boolean(preview && understood && confirmation === preview.confirmation && !busy);

  const removeCancelled = async (order?: LocalOrder) => {
    const description = order ? `${order.product} cancelled trigger` : `all ${cancelledCount} cancelled triggers`;
    if (!window.confirm(`Permanently remove ${description} from local history?`)) return;
    setRemovingTrigger(order?.id ?? 'all');
    try {
      const result = await api<{ detail: string }>('/api/local-orders/remove-cancelled', order
        ? { order_id: order.id }
        : { all: true });
      setStatus(result.detail);
      await refreshLocalOrders();
    } catch (error) {
      setStatus((error as Error).message);
    } finally {
      setRemovingTrigger(undefined);
    }
  };

  return (
    <section className="react-trade-shell" aria-labelledby="quick-order-title">
      <div className="react-trade-heading">
        <div>
          <p className="react-kicker">LIVE ORDER WORKSPACE</p>
          <h2 id="quick-order-title">Buy or sell in one ticket</h2>
          <p>Market or limit orders sized by a fixed amount or a percentage of available funds. Exchange: {exchange?.name ?? 'loading…'}</p>
        </div>
        <div className="react-price-card" aria-live="polite">
          <span><i className={`react-feed-dot ${feed}`} /> {feed}</span>
          <strong>{price === '—' ? price : `$${formatPrice(price)}`}</strong>
          <small>{product}</small>
        </div>
      </div>

      <form className="react-ticket" onSubmit={submitPreview}>
        <div className="react-segments" role="group" aria-label="Order side">
          {(['BUY', 'SELL'] as Side[]).map(value => <button key={value} type="button" className={side === value ? `active ${value.toLowerCase()}` : ''} onClick={() => setSide(value)}>{value}</button>)}
        </div>
        <div className="react-segments" role="group" aria-label="Order type">
          {(['MARKET', 'LIMIT'] as OrderType[]).map(value => <button key={value} type="button" className={orderType === value ? 'active' : ''} onClick={() => setOrderType(value)}>{value}</button>)}
        </div>

        <div className="react-fields">
          <label>Asset<input value={asset} onChange={event => setAsset(event.target.value.toUpperCase())} pattern="[A-Za-z0-9]{1,16}" required maxLength={16} placeholder="BTC" /></label>
          <label>Quote<select value={quote} onChange={event => setQuote(event.target.value)}><option>USDC</option><option>USD</option></select></label>
          <label>Size as<select value={sizeMode} onChange={event => setSizeMode(event.target.value as SizeMode)}><option value="PERCENT">% available</option><option value="AMOUNT">fixed amount</option></select></label>
          <label>{sizeMode === 'PERCENT' ? `${side === 'BUY' ? quote : normalizedAsset} available (%)` : `Amount (${side === 'BUY' ? quote : normalizedAsset})`}<input type="number" value={size} onChange={event => setSize(event.target.value)} min="0.00000001" max={sizeMode === 'PERCENT' ? '100' : undefined} step="any" required /></label>
          {orderType === 'LIMIT' && <label>Limit price ({quote})<input type="number" value={limitPrice} onChange={event => setLimitPrice(event.target.value)} min="0.00000001" step="any" required /></label>}
        </div>

        {side === 'BUY' && orderType === 'LIMIT' && <div className="react-local-option">
          <label><input type="checkbox" checked={holdLocally} onChange={event => setHoldLocally(event.target.checked)} /> <span><strong>Hold and monitor locally</strong> — do not send a limit order to Coinbase. At or below the trigger, submit a market buy using the selected amount or percentage of the then-available {quote} balance.</span></label>
          {immediate && holdLocally && <p><strong>Immediate mode skips the arming confirmation.</strong> The trigger remains local and still waits for its price before sending a market buy to Coinbase.</p>}
          {!immediate && holdLocally && <p>Keep the app and its terminal window running. Arming this trigger authorizes its later market execution without another prompt.</p>}
        </div>}

        <div className="react-ticket-footer">
          <div className="react-status-line"><span className={connected ? 'connected' : ''}>{connected ? 'Coinbase connected' : 'Connect Coinbase above'}</span><small>{immediate ? 'Immediate mode armed' : 'Preview required'}</small></div>
          <button className="react-submit" type="submit" disabled={!connected || connectionBusy || busy}>{busy ? 'Working…' : localMode ? immediate ? 'Validate & arm local trigger' : 'Preview local trigger' : immediate ? 'Preview internally & place now' : `Preview with ${exchange?.name ?? 'exchange'}`}</button>
        </div>
      </form>

      <p className="react-trade-status" role="status" aria-live="polite">{status}</p>

      {preview && !preview.immediate && <div className="react-review">
        <h3>{preview.kind === 'local_trigger' ? 'Local trigger review' : 'Exact order review'}</h3>
        {preview.kind === 'local_trigger'
          ? <p><strong>LOCAL BUY TRIGGER {preview.product}</strong> · fire at or below {preview.limit_price ? formatPrice(preview.limit_price) : '—'} · use {preview.requested}{preview.size_mode === 'PERCENT' ? '% of the available balance at trigger time' : ` ${preview.funding_currency}`}. Execution will be a preview-bound market buy and may fill above or below the trigger during a fast move.</p>
          : <p><strong>{preview.order_type} {preview.side} {preview.product}</strong> · {preview.requested}{preview.size_mode === 'PERCENT' ? '%' : ` ${preview.funding_currency}`} · order amount {quantity}{preview.limit_price ? ` · limit ${formatPrice(preview.limit_price)}` : ''} · estimated fee {preview.commission} {preview.product.split('-')[1]} · required {preview.required} {preview.funding_currency}.</p>}
        <label className="react-check"><input type="checkbox" checked={understood} onChange={event => setUnderstood(event.target.checked)} /> {preview.kind === 'local_trigger' ? 'I authorize this app to submit the market buy later when its trigger is reached.' : 'I reviewed the side, product, size, price, and estimated fee.'}</label>
        <label>Type <code>{preview.confirmation}</code><input value={confirmation} onChange={event => setConfirmation(event.target.value)} autoComplete="off" /></label>
        <button className="react-place" type="button" disabled={!canPlace} onClick={() => place(preview, confirmation)}>{preview.kind === 'local_trigger' ? 'Arm local trigger' : 'Place this live order'}</button>
      </div>}

      <div className="react-local-orders">
        <div className="react-local-orders-heading"><div><h3>Local conditional buys</h3><p>Newest first. Persisted on this PC; live prices originate from the server’s Coinbase WebSocket feed.</p></div><div className="react-local-orders-tools">{cancelledCount > 0 && <button type="button" className="react-clear-cancelled" disabled={Boolean(removingTrigger)} onClick={() => removeCancelled()}>Remove all cancelled ({cancelledCount})</button>}<span className={`react-monitor-status ${monitor?.connected ? 'online' : ''}`}>{monitor?.connected ? 'LIVE' : monitor?.running ? 'WAITING' : 'STOPPED'} · {monitor?.detail ?? 'Loading…'}</span></div></div>
        {localOrders.length === 0 ? <p className="react-empty">No local triggers yet.</p> : <div className="react-local-grid">
          <table>
            <thead><tr><th>Created</th><th>Market</th><th>Status</th><th>Live price</th><th>Trigger</th><th>Size</th><th>Details</th><th>Action</th></tr></thead>
            <tbody>{orderedLocalOrders.map(order => <tr key={order.id}>
              <td data-label="Created" className="created-at">{formatCreatedAt(order.created_at)}</td>
              <td data-label="Market"><strong>{order.product}</strong></td>
              <td data-label="Status"><span className={`status ${order.status.toLowerCase()}`}>{order.status}</span></td>
              <td data-label="Live price" className="numeric">{order.current_price ? `$${formatPrice(order.current_price)}` : 'Waiting…'}</td>
              <td data-label="Trigger" className="numeric">≤ ${formatPrice(order.trigger_price)}</td>
              <td data-label="Size" className="numeric">{order.size_value}{order.size_mode === 'PERCENT' ? '%' : ` ${order.funding_currency}`}</td>
              <td data-label="Details" className="trigger-detail">{order.detail}{order.order_id && <small>Coinbase order ID: {order.order_id}</small>}</td>
              <td data-label="Action" className="trigger-action">
                {order.status === 'ARMED' && <button type="button" onClick={async () => { if (window.confirm(`Cancel local trigger for ${order.product}?`)) { await api('/api/local-orders/cancel', { order_id: order.id }); await refreshLocalOrders(); } }}>Cancel</button>}
                {order.status === 'CANCELLED' && <button type="button" disabled={Boolean(removingTrigger)} onClick={() => removeCancelled(order)}>{removingTrigger === order.id ? 'Removing…' : 'Remove'}</button>}
                {order.status !== 'ARMED' && order.status !== 'CANCELLED' && <span>—</span>}
              </td>
            </tr>)}</tbody>
          </table>
        </div>}
      </div>
    </section>
  );
}
