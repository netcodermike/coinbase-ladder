import type { MarketFeed, MarketFeedCallbacks } from './types';

export function productsMatch(requested: string, received: string): boolean {
  if (requested === received) return true;
  const [requestedBase, requestedQuote] = requested.split('-');
  const [receivedBase, receivedQuote] = received.split('-');
  const dollarQuotes = new Set(['USD', 'USDC']);
  return requestedBase === receivedBase
    && dollarQuotes.has(requestedQuote)
    && dollarQuotes.has(receivedQuote);
}

export function extractTickerPrice(payload: string, product: string): string | undefined {
  const message = JSON.parse(payload);
  for (const group of message.events ?? []) {
    for (const ticker of group.tickers ?? []) {
      if (typeof ticker.product_id === 'string'
          && typeof ticker.price === 'string'
          && productsMatch(product, ticker.product_id)) {
        return ticker.price;
      }
    }
  }
  return undefined;
}

export function openCoinbaseFeed(url: string, product: string, callbacks: MarketFeedCallbacks): MarketFeed {
  let socket: WebSocket | undefined;
  let retry: number | undefined;
  let stopped = false;
  let attempts = 0;

  const connect = () => {
    if (stopped) return;
    callbacks.onState(attempts ? 'reconnecting' : 'connecting');
    socket = new WebSocket(url);
    socket.addEventListener('open', () => {
      attempts = 0;
      socket?.send(JSON.stringify({ type: 'subscribe', product_ids: [product], channel: 'ticker' }));
    });
    socket.addEventListener('message', event => {
      try {
        const price = extractTickerPrice(String(event.data), product);
        if (price) {
          callbacks.onPrice(price);
          callbacks.onState('live');
        }
      } catch { /* Ignore non-ticker or malformed public feed frames. */ }
    });
    socket.addEventListener('close', () => {
      if (stopped) return;
      attempts += 1;
      callbacks.onState('reconnecting');
      retry = window.setTimeout(connect, Math.min(1000 * 2 ** attempts, 15000));
    });
  };
  connect();
  return {
    close() {
      stopped = true;
      if (retry) window.clearTimeout(retry);
      if (socket?.readyState === WebSocket.OPEN) {
        socket.send(JSON.stringify({ type: 'unsubscribe', product_ids: [product], channel: 'ticker' }));
      }
      socket?.close();
    },
  };
}
