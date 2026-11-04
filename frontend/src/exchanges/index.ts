import { openCoinbaseFeed } from './coinbase';
import type { ExchangeMetadata, MarketFeed, MarketFeedCallbacks } from './types';

export type { ExchangeMetadata, MarketFeedState } from './types';

export function openMarketFeed(exchange: ExchangeMetadata, product: string, callbacks: MarketFeedCallbacks): MarketFeed {
  switch (exchange.market_data.adapter) {
    case 'coinbase-advanced':
      return openCoinbaseFeed(exchange.market_data.websocket_url, product, callbacks);
    default:
      throw new Error(`Unsupported market-data adapter: ${exchange.market_data.adapter}`);
  }
}
