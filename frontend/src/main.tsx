import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { TradeWorkspace } from './TradeWorkspace';
import './trade.css';

const root = document.getElementById('react-trade-root');
if (root) {
  createRoot(root).render(
    <StrictMode>
      <TradeWorkspace />
    </StrictMode>,
  );
}
