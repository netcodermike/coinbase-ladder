export type MarketFeedState = 'connecting' | 'live' | 'reconnecting';

export type ExchangeMetadata = {
  id: string;
  name: string;
  capabilities: Record<string, boolean>;
  market_data: { adapter: string; websocket_url: string };
};

export interface MarketFeed {
  close(): void;
}

export type MarketFeedCallbacks = {
  onPrice(price: string): void;
  onState(state: MarketFeedState): void;
};
