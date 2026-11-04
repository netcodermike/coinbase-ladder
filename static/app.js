const el = id => document.getElementById(id);
const formatPrice = value => Number(value).toLocaleString(undefined, {minimumFractionDigits: 2, maximumFractionDigits: 2});
const savedTheme = typeof localStorage === 'undefined' ? null : localStorage.getItem('coinbase-ladder-theme');
const initialTheme = savedTheme === 'light' ? 'light' : 'dark';
document.documentElement.dataset.theme = initialTheme;
el('theme').value = initialTheme;
el('theme').addEventListener('change', () => {
  const theme = el('theme').value === 'light' ? 'light' : 'dark';
  document.documentElement.dataset.theme = theme;
  if (typeof localStorage !== 'undefined') localStorage.setItem('coinbase-ladder-theme', theme);
});
let result = null;
let generation = 0;
let pending = null;
let connected = false;
let previewRunning = false;
let connectionBusy = false;
let activePlanId = null;
let placementPhrase = '';
let placingOrders = false;
let liquidationPlanId = null;
let liquidationPhrase = '';
let liquidationBusy = false;
let liquidationImmediate = false;
let ladderImmediate = false;
let marketCatalog = null;
const immediateMode = () => el('immediate-mode').checked;
const assetLabel = item => `${item.symbol} - ${item.name}`;
const assetOptions = () => el('asset-options');
const hasAssetOption = symbol => [...assetOptions().children].some(option => option.value === symbol);
function addAssetOption(item) {
  if (hasAssetOption(item.symbol)) return;
  const option = document.createElement('option');
  option.value = item.symbol;
  option.label = assetLabel(item);
  assetOptions().append(option);
}
const currentSide = () => el('side-sell').checked ? 'SELL' : 'BUY';
function updateSideCopy() {
  const side = currentSide();
  const opposite = side === 'BUY' ? 'SELL' : 'BUY';
  const verb = side === 'BUY' ? 'buy' : 'sell';
  el('intro-description').textContent = `Turn price levels and percentages into a precise limit-${verb} plan.`;
  el('plan-kind').textContent = `${side === 'BUY' ? 'Buy' : 'Sell'} orders · Good until canceled · Post-only intent`;
  el('funding-label').textContent = side === 'BUY' ? 'Pay with' : 'Receive';
  el('budget-label').textContent = side === 'BUY' ? 'Total ladder allocation' : 'Target gross sale value';
  el('cancel-label').textContent = `Before live placement, cancel all active ${side} orders for this crypto on its USD and USDC spot books.`;
  el('cancel-note').textContent = `Optional and destructive. Existing ${opposite} orders are never selected. Coinbase is queried again at execution; the new ladder will not start unless cancellation is confirmed.`;
  el('preview-note').textContent = side === 'BUY' ?
    'The app checks every row, estimated fees, Trade permission, and available quote balance. Previewing does not place orders.' :
    'The app checks every row, estimated fees, Trade permission, and available crypto balance. Previewing does not place orders.';
  el('level-label').textContent = `Limit-${verb} levels`;
  el('confirmation-side-copy').textContent = `One confirmation submits the previewed rows as individual Post-only, Good ’Til Cancelled limit ${side} orders.`;
}
function syncProduct() {
  const symbol = el('asset').value.trim().toUpperCase();
  if (el('asset').value !== symbol) el('asset').value = symbol;
  const validSymbol = /^[A-Z0-9]{1,16}$/.test(symbol);
  el('asset').setCustomValidity(validSymbol ? '' : 'Enter 1–16 letters or numbers, such as BTC or UNI.');
  const asset = marketCatalog?.assets.find(item => item.symbol === symbol);
  for (const option of el('funding').options) {
    // The catalog only contains top/favorite assets. Unknown typed symbols are
    // validated by Coinbase's product endpoint when the ladder is calculated.
    option.disabled = !!asset && !asset.pairs[option.value]?.available;
    option.textContent = option.value + (option.disabled ? ' · unavailable' : '');
  }
  const quote = el('funding').value;
  el('funding').setCustomValidity(asset && !asset.pairs[quote]?.available ? 'Choose an available funding currency.' : '');
  el('product').value = validSymbol ? `${symbol}-${quote}` : '';
  const availability = marketCatalog && !asset ? ' Pair availability will be checked with Coinbase when calculated.' : '';
  el('funding-note').textContent = currentSide() === 'BUY' ?
    `API product: ${symbol || '—'}-${quote}. Budget and prices are in ${quote}. Fees are additional.${availability}` :
    `API product: ${symbol || '—'}-${quote}. Target gross value and prices are in ${quote}; Coinbase checks the available ${symbol || 'crypto'} quantity.${availability}`;
}
function selectProduct(product) {
  const [symbol, quote] = product.split('-');
  addAssetOption({symbol, name: symbol});
  el('asset').value = symbol;
  el('funding').value = quote;
  syncProduct();
}
function updateImmediateMode() {
  const armed = immediateMode();
  el('immediate-warning').hidden = !armed;
  el('coinbase-preview').textContent = armed ? 'Preview internally & place ladder immediately' : 'Preview entire ladder with Coinbase';
  el('liquidation-preview').textContent = armed ? 'Sell eligible crypto immediately' : 'Preview selling all available crypto';
  if (typeof window !== 'undefined' && typeof CustomEvent !== 'undefined') {
    window.dispatchEvent(new CustomEvent('ladder:immediate-mode', {detail: {armed}}));
  }
}
el('immediate-mode').addEventListener('change', updateImmediateMode);
updateImmediateMode();
el('asset').addEventListener('change', () => {
  // Prices for one asset must never silently carry over to another.
  el('ladder').value = '';
  syncProduct(); invalidate();
  message('Crypto changed. Previous price levels cleared; enter a new ladder.');
});
el('asset').addEventListener('input', syncProduct);
el('funding').addEventListener('change', () => { syncProduct(); invalidate(); });
['side-buy', 'side-sell'].forEach(id => el(id).addEventListener('change', () => { updateSideCopy(); syncProduct(); }));
async function refreshMarkets() {
  el('refresh-markets').disabled = true;
  try {
    const response = await fetch('/api/markets');
    if (!response.ok) throw new Error();
    const data = await response.json();
    const selected = el('asset').value;
    const previousName = marketCatalog?.assets.find(item => item.symbol === selected)?.name || selected;
    marketCatalog = data;
    assetOptions().replaceChildren();
    for (const item of data.assets) {
      addAssetOption(item);
    }
    if (!data.assets.some(item => item.symbol === selected)) {
      addAssetOption({symbol: selected, name: previousName});
    }
    el('asset').value = selected;
    syncProduct();
    el('market-status').textContent = `${data.ranking}. Updated ${new Date(data.as_of).toLocaleString()}. Refresh cached up to 60 seconds. Availability is public; account eligibility is checked at preview.`;
  } catch {
    el('market-status').textContent = marketCatalog ? 'Refresh failed. Keeping the previous list; its ranking may be stale.' : 'Market list unavailable. Check your connection and click Refresh top 10; availability is unverified.';
  } finally { el('refresh-markets').disabled = false; }
}
el('refresh-markets').addEventListener('click', refreshMarkets);
function updatePreviewButton() {
  el('coinbase-preview').disabled = !connected || previewRunning || connectionBusy;
  el('liquidation-preview').disabled = !connected || liquidationBusy || connectionBusy;
  el('liquidation-minimum').disabled = liquidationBusy || connectionBusy;
  if (typeof window !== 'undefined' && typeof CustomEvent !== 'undefined') {
    window.dispatchEvent(new CustomEvent('ladder:connection-state', {detail: {connected, busy: connectionBusy}}));
  }
}
const message = (text, error = false) => { el('message').textContent = text; el('message').className = error ? 'error' : ''; };
function invalidate() {
  generation++;
  if (pending) pending.abort();
  result = null;
  el('export').disabled = true;
  el('result').hidden = true;
  el('empty').hidden = false;
  el('calculate').disabled = false;
  previewRunning = false;
  updatePreviewButton();
  el('coinbase-results').hidden = true;
  activePlanId = null; placementPhrase = ''; placingOrders = false; ladderImmediate = false;
  el('placement-confirmation').hidden = true;
  el('placement-results').hidden = true;
  el('confirmation-input').value = '';
  el('confirm-understanding').checked = false;
  el('place-orders').disabled = true;
  message('Inputs changed. Calculate again to review the current plan.');
}
el('ladder-form').addEventListener('input', invalidate);
el('import').addEventListener('click', () => el('file').click());
el('file').addEventListener('change', async event => {
  const file = event.target.files[0];
  if (!file) return;
  invalidate();
  if (file.size > 32000) { message('Choose a file under 32 KB.', true); event.target.value = ''; return; }
  try { el('ladder').value = await file.text(); message('File loaded. Calculate to review your ladder.'); }
  catch { message('Could not read this file.', true); }
  event.target.value = '';
});
el('ladder-form').addEventListener('submit', async event => {
  event.preventDefault();
  invalidate();
  const current = generation;
  const controller = new AbortController();
  pending = controller;
  el('calculate').disabled = true;
  message('Fetching public product rules from Coinbase…');
  try {
    const response = await fetch('/api/calculate', {
      method: 'POST', signal: controller.signal,
      headers: {'Content-Type': 'application/json', 'X-CSRF-Token': document.querySelector('meta[name="csrf-token"]').content},
      body: JSON.stringify({ product: el('product').value, side: currentSide(), budget: el('budget').value, mode: 'public', ladder: el('ladder').value })
    });
    if (current !== generation) return;
    if (!response.headers.get('content-type')?.includes('application/json')) {
      throw new Error('The server could not process the request. Refresh the page and try again.');
    }
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || 'Request failed. Refresh the page and try again.');
    renderCalculation(data);
    const adjusted = data.rows.filter(row => row.price_changed).length;
    message(`${data.rows.length} ${data.side.toLowerCase()} levels calculated for ${data.product}. ${adjusted ? `${adjusted} prices rounded ${data.side === 'BUY' ? 'down' : 'up'}. ` : ''}Local calculation only — no orders submitted.`);
  } catch (error) {
    if (current === generation && error.name !== 'AbortError') message(error.message, true);
  } finally {
    if (current === generation) { el('calculate').disabled = false; pending = null; }
  }
});
function renderCalculation(data) {
    result = data;
    el('total').textContent = data.total;
    el('remaining').textContent = data.unallocated;
    el('count').textContent = data.rows.length;
    el('quote').textContent = data.product.split('-')[1];
    el('rules-description').textContent = `${data.source} · ${new Date(data.calculated_at).toLocaleTimeString()}`;
    el('rules-detail').textContent = Object.entries(data.rules).map(([key, value]) => `${key.replaceAll('_', ' ')}: ${value}`).join('\n');
    el('rows').replaceChildren();
    data.rows.forEach(row => {
      const tr = document.createElement('tr');
      if (row.price_changed) tr.className = 'changed';
      ['row', 'percent', 'requested_price', 'limit_price', 'base_size', 'notional'].forEach(key => {
        const td = document.createElement('td');
        td.textContent = ['requested_price', 'limit_price'].includes(key) ? formatPrice(row[key]) : row[key];
        tr.append(td);
      });
      el('rows').append(tr);
    });
    el('empty').hidden = true;
    el('result').hidden = false;
    el('export').disabled = false;
}
el('export').addEventListener('click', () => {
  if (!result) return;
  const columns = ['product', 'side', 'mode', 'percent', 'limit_price', 'base_size', 'notional'];
  const lines = [columns.join(','), ...result.rows.map(row => [result.product, result.side, result.mode, row.percent, row.limit_price, row.base_size, row.notional].join(','))];
  const url = URL.createObjectURL(new Blob([lines.join('\r\n')], {type: 'text/csv;charset=utf-8'}));
  const link = document.createElement('a'); link.href = url; link.download = `${result.product}-local-preview.csv`; link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
});

async function api(path, body = {}, signal) {
  const response = await fetch(path, {method: 'POST', signal,
    headers: {'Content-Type': 'application/json', 'X-CSRF-Token': document.querySelector('meta[name="csrf-token"]').content},
    body: JSON.stringify(body)});
  if (!response.headers.get('content-type')?.includes('application/json')) throw new Error('Request failed. Refresh the page and retry.');
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || 'Request failed.');
  return data;
}
if (el('trade-form')) {
function tradeProduct() {
  return `${el('trade-asset').value.trim().toUpperCase()}-${el('trade-quote').value}`;
}
function updateTradeCopy() {
  const side = el('trade-side').value;
  const type = el('trade-type').value;
  const mode = el('trade-size-mode').value;
  const asset = el('trade-asset').value.trim().toUpperCase();
  if (el('trade-asset').value !== asset) el('trade-asset').value = asset;
  el('trade-asset').setCustomValidity(/^[A-Z0-9]{1,16}$/.test(asset) ? '' : 'Enter 1–16 letters or numbers.');
  el('trade-limit-wrap').hidden = type !== 'LIMIT';
  el('trade-limit-price').required = type === 'LIMIT';
  const currency = side === 'BUY' ? el('trade-quote').value : (asset || 'crypto');
  el('trade-size-label').textContent = mode === 'PERCENT' ? `Percent of available ${currency}` : `Amount in ${currency}`;
  el('trade-size').max = mode === 'PERCENT' ? '100' : '';
  el('trade-note').textContent = `${type === 'MARKET' ? 'Market' : 'Good ’Til Cancelled limit'} ${side.toLowerCase()}: ` +
    (mode === 'PERCENT' ? `use the selected percentage of available ${currency}.` : `use a fixed ${currency} amount.`) +
    (side === 'BUY' && type === 'LIMIT' ? ' The quantity is reduced if needed to reserve the estimated fee.' : '');
  tradePlanId = null; tradePhrase = ''; tradeImmediate = false;
  el('trade-review').hidden = true;
}
['trade-side', 'trade-type', 'trade-size-mode', 'trade-quote'].forEach(id => el(id).addEventListener('change', updateTradeCopy));
el('trade-asset').addEventListener('input', updateTradeCopy);
updateTradeCopy();
function updateTradePlaceButton() {
  el('trade-place').disabled = tradeBusy || !tradePlanId ||
    (!tradeImmediate && (!el('trade-understanding').checked || el('trade-confirmation').value !== tradePhrase));
}
el('trade-understanding').addEventListener('change', updateTradePlaceButton);
el('trade-confirmation').addEventListener('input', updateTradePlaceButton);
async function placeTrade() {
  updateTradePlaceButton();
  if (el('trade-place').disabled) return;
  tradeBusy = true; updatePreviewButton(); updateTradePlaceButton();
  el('trade-status').textContent = 'Submitting the exact preview-bound order. Keep this page open…';
  try {
    const data = await api('/api/trade/place', {plan_id: tradePlanId, confirmation: el('trade-confirmation').value});
    el('trade-status').textContent = `${data.detail}${data.order_id ? ` Coinbase order ID: ${data.order_id}.` : ''}`;
    el('connection-badge').textContent = data.state === 'placed' ? 'LIVE ORDER PLACED · VERIFY COINBASE' : 'ORDER NOT CONFIRMED · VERIFY COINBASE';
  } catch (error) {
    el('trade-status').textContent = `${error.message} If submission may have started, verify Coinbase before retrying.`;
  } finally {
    tradeBusy = false; tradePlanId = null; updatePreviewButton(); updateTradePlaceButton();
  }
}
el('trade-place').addEventListener('click', placeTrade);
el('trade-form').addEventListener('submit', async event => {
  event.preventDefault();
  if (!el('trade-form').reportValidity()) return;
  tradeBusy = true; tradePlanId = null; tradePhrase = ''; tradeImmediate = false;
  el('trade-review').hidden = true; el('trade-understanding').checked = false; el('trade-confirmation').value = '';
  updatePreviewButton(); updateTradePlaceButton();
  el('trade-status').textContent = 'Checking the available balance, product rules, and Coinbase order preview…';
  try {
    const data = await api('/api/trade/preview', {
      product: tradeProduct(), side: el('trade-side').value, order_type: el('trade-type').value,
      size_mode: el('trade-size-mode').value, size: el('trade-size').value,
      limit_price: el('trade-limit-price').value, immediate: immediateMode()
    });
    tradePlanId = data.plan_id; tradePhrase = data.confirmation || ''; tradeImmediate = data.immediate;
    const sizing = data.size_mode === 'PERCENT' ? `${data.requested}% of ${data.available} available ${data.funding_currency}` : `${data.requested} ${data.funding_currency}`;
    const quantity = data.side === 'BUY' && data.order_type === 'MARKET' ? `${data.quote_size} ${data.funding_currency}` : `${data.base_size} ${data.product.split('-')[0]}`;
    el('trade-summary').textContent = `${data.order_type} ${data.side} ${data.product} · sizing ${sizing} · order amount ${quantity}` +
      `${data.limit_price ? ` · limit ${data.limit_price}` : ''} · estimated fee ${data.commission} ${data.product.split('-')[1]} · required balance ${data.required} ${data.funding_currency}.`;
    el('trade-phrase').textContent = tradePhrase;
    el('trade-review').hidden = data.immediate;
    el('trade-status').textContent = data.immediate ? 'Preview passed. Immediate mode is submitting the order…' : 'Coinbase preview passed. Review and confirm; nothing has been placed.';
    updateTradePlaceButton();
    if (data.immediate) {
      tradeBusy = false; updatePreviewButton(); updateTradePlaceButton();
      await placeTrade();
    }
  } catch (error) {
    el('trade-status').textContent = `${error.message} No order was placed.`;
  } finally {
    tradeBusy = false; updatePreviewButton(); updateTradePlaceButton();
  }
});
}
function showConnection(data) {
  connected = data.saved;
  el('connection-label').textContent = connected ? (data.tested ? '· connection verified' : '· key saved; test to verify') : '· no saved key';
  el('connection-badge').textContent = connected ? 'KEY SAVED · CONFIRMATION REQUIRED' : 'NO ACCOUNT CONNECTED';
  el('test-connection').disabled = !connected || connectionBusy;
  el('forget-key').disabled = !connected || connectionBusy;
  updatePreviewButton();
}

function updateLiquidationPlaceButton() {
  el('liquidation-place').disabled = liquidationBusy || !liquidationPlanId ||
    (!liquidationImmediate && (!el('liquidation-understanding').checked || el('liquidation-input').value !== liquidationPhrase));
}
el('liquidation-understanding').addEventListener('change', updateLiquidationPlaceButton);
el('liquidation-input').addEventListener('input', updateLiquidationPlaceButton);
el('liquidation-preview').addEventListener('click', async () => {
  if (!el('liquidation-minimum').reportValidity()) return;
  liquidationBusy = true; liquidationPlanId = null; liquidationPhrase = ''; liquidationImmediate = false;
  updatePreviewButton(); updateLiquidationPlaceButton();
  el('liquidation-review').hidden = true; el('liquidation-results').hidden = true;
  el('liquidation-rows').replaceChildren(); el('liquidation-result-rows').replaceChildren();
  el('liquidation-understanding').checked = false; el('liquidation-input').value = '';
  el('liquidation-status').textContent = 'Scanning available balances and requesting a Coinbase preview for every eligible market sale…';
  try {
    const data = await api('/api/liquidation/preview', {minimum_value: el('liquidation-minimum').value, immediate: immediateMode()});
    liquidationPlanId = data.plan_id; liquidationPhrase = data.confirmation || ''; liquidationImmediate = data.immediate;
    for (const row of data.rows) {
      const tr = document.createElement('tr');
      [row.asset, row.product, row.base_size, row.estimated_total, row.commission].forEach(value => {
        const td = document.createElement('td'); td.textContent = value; tr.append(td);
      });
      el('liquidation-rows').append(tr);
    }
    el('liquidation-skipped').textContent = data.skipped.length ?
      `Skipped: ${data.skipped.map(item => `${item.asset} ${item.available} — ${item.reason}`).join(' · ')} ${data.note}` : data.note;
    el('liquidation-phrase').textContent = liquidationPhrase;
    el('liquidation-review').hidden = data.immediate;
    el('liquidation-status').textContent = data.immediate ?
      `${data.rows.length} market sale(s) passed preview. Immediate mode is submitting them…` :
      `${data.rows.length} market sale(s) passed the ${data.minimum_value} USD/USDC minimum and Coinbase preview. Nothing has been sold.`;
    if (data.immediate) setTimeout(() => el('liquidation-place').click(), 0);
  } catch (error) {
    el('liquidation-status').textContent = error.message;
  } finally {
    liquidationBusy = false; updatePreviewButton(); updateLiquidationPlaceButton();
  }
});
el('liquidation-place').addEventListener('click', async () => {
  updateLiquidationPlaceButton();
  if (el('liquidation-place').disabled) return;
  liquidationBusy = true; updatePreviewButton(); updateLiquidationPlaceButton();
  el('liquidation-results').hidden = false;
  el('liquidation-result-rows').replaceChildren();
  el('liquidation-status').textContent = 'Submitting previewed market sales sequentially. Keep this page open…';
  try {
    const data = await api('/api/liquidation/place', {plan_id: liquidationPlanId, confirmation: el('liquidation-input').value});
    for (const row of data.results) {
      const tr = document.createElement('tr');
      [row.asset, row.product, row.status.toUpperCase(), row.order_id || '—', row.detail].forEach(value => {
        const td = document.createElement('td'); td.textContent = value; tr.append(td);
      });
      el('liquidation-result-rows').append(tr);
    }
    const complete = data.state === 'placed';
    el('liquidation-status').textContent = complete ?
      `All ${data.placed} previewed market sales were submitted. Verify fills and proceeds in Coinbase.` :
      `${data.placed} of ${data.requested} sales were submitted before the sequence stopped. Verify Coinbase before doing anything else.`;
    el('connection-badge').textContent = complete ? 'MARKET SALES SUBMITTED · VERIFY COINBASE' : 'PARTIAL RESULT · VERIFY COINBASE';
  } catch (error) {
    el('liquidation-status').textContent = `${error.message} Verify Coinbase before retrying if submission may have started.`;
  } finally {
    liquidationBusy = false; liquidationPlanId = null; liquidationImmediate = false; updatePreviewButton(); updateLiquidationPlaceButton();
  }
});
function connectionMessage(text) { el('connection-message').textContent = text; }
function setConnectionBusy(busy) {
  connectionBusy = busy;
  ['connect', 'import-key', 'key-name', 'private-key'].forEach(id => el(id).disabled = busy);
  el('test-connection').disabled = !connected || busy;
  el('forget-key').disabled = !connected || busy;
  updatePreviewButton();
}
// Password inputs discard literal newlines; preserve PEM formatting when pasting.
el('private-key').addEventListener('paste', event => {
  event.preventDefault();
  el('private-key').value = event.clipboardData.getData('text').trim().replace(/\r?\n/g, '\\n');
});
el('connection-form').addEventListener('submit', async event => {
  event.preventDefault();
  invalidate();
  setConnectionBusy(true);
  connectionMessage('Testing your key with Coinbase…');
  try {
    const data = await api('/api/connection/save', {key_name: el('key-name').value, private_key: el('private-key').value});
    showConnection(data);
    connectionMessage(`Connection verified and key saved in Windows Credential Manager. View: yes. Trade: ${data.permissions.can_trade ? 'yes' : 'no (preview only)'}. Transfer: no.`);
  } catch (error) { connectionMessage(error.message); }
  finally { el('private-key').value = ''; el('key-name').value = ''; setConnectionBusy(false); }
});
el('test-connection').addEventListener('click', async () => {
  invalidate();
  setConnectionBusy(true);
  connectionMessage('Testing the saved key…');
  try {
    const data = await api('/api/connection/test'); showConnection(data);
    connectionMessage(`Connection verified. View: yes. Trade: ${data.permissions.can_trade ? 'yes' : 'no'}. Transfer: no.`);
  } catch (error) { connectionMessage(error.message); }
  finally { setConnectionBusy(false); }
});
el('forget-key').addEventListener('click', async () => {
  if (!confirm('Remove this app’s saved key from Windows Credential Manager? This does not revoke it at Coinbase.')) return;
  invalidate(); setConnectionBusy(true);
  try { showConnection(await api('/api/connection/forget')); connectionMessage('Saved key removed from this app.'); }
  catch (error) { connectionMessage(error.message); }
  finally { setConnectionBusy(false); }
});
el('import-key').addEventListener('click', () => el('key-file').click());
el('key-file').addEventListener('change', async event => {
  const file = event.target.files[0];
  if (!file) return;
  try {
    if (file.size > 16000) throw new Error();
    const data = JSON.parse(await file.text());
    const name = data.name || data.id;
    if (typeof name !== 'string' || typeof data.privateKey !== 'string') throw new Error();
    el('key-name').value = name;
    el('private-key').value = data.privateKey.replace(/\r?\n/g, '\\n');
    connectionMessage('Key loaded into the local form. Click Save & test connection.');
  } catch { el('key-name').value = ''; el('private-key').value = ''; connectionMessage('Could not read the Coinbase key JSON. Expected name/id and privateKey fields.'); }
  finally { event.target.value = ''; }
});
el('coinbase-preview').addEventListener('click', async () => {
  if (!el('ladder-form').reportValidity()) return;
  invalidate();
  const current = generation;
  const controller = new AbortController(); pending = controller;
  previewRunning = true; updatePreviewButton(); el('calculate').disabled = true;
  message('Refreshing account product rules and preparing Coinbase previews…');
  try {
    const plan = await api('/api/preview/start', {
      product: el('product').value, side: currentSide(), budget: el('budget').value, ladder: el('ladder').value,
      cancel_existing: el('cancel-existing').checked, immediate: immediateMode()
    }, controller.signal);
    if (current !== generation) return;
    renderCalculation(plan.calculation);
    activePlanId = plan.plan_id;
    el('coinbase-results').hidden = false;
    el('preview-rows').replaceChildren(); el('preview-summary').textContent = '';
    for (let index = 0; index < plan.calculation.rows.length; index++) {
      el('preview-progress').textContent = `Checking level ${index+1} of ${plan.calculation.rows.length} with Coinbase…`;
      const response = await api('/api/preview/row', {plan_id: plan.plan_id, index}, controller.signal);
      if (current !== generation) return;
      const row = response.result;
      const tr = document.createElement('tr');
      [row.row, row.accepted ? (row.warnings.length ? 'Warnings' : 'Preview passed') : 'Rejected',
       row.commission ?? 'Unavailable', [...row.errors, ...row.warnings].join(' · ') || 'No issues reported'].forEach(value => {
        const td = document.createElement('td'); td.textContent = value; tr.append(td);
      });
      el('preview-rows').append(tr);
      if (response.summary.complete) {
        const summary = response.summary;
        el('preview-progress').textContent = `${plan.calculation.rows.length} previews completed. No orders placed.`;
        el('preview-summary').textContent = summary.fee_total === null ? 'The full fee estimate is unavailable. Review the individual results.' :
          (summary.side === 'BUY' ?
            `Estimated fees: ${summary.fee_total} ${summary.quote_currency}. Order value plus estimated fees: ${summary.estimated_cost}. Fees are additional to the entered order budget.` :
            `Estimated fees: ${summary.fee_total} ${summary.quote_currency}. Estimated net proceeds: ${summary.estimated_proceeds} ${summary.quote_currency}.`);
        if (summary.available_balance !== null) el('preview-summary').textContent += ` Available balance: ${summary.available_balance} ${summary.funding_currency}; required: ${summary.required_balance} ${summary.funding_currency}.`;
        if (summary.ready_to_place) {
          ladderImmediate = summary.immediate;
          placementPhrase = summary.confirmation_phrase || '';
          el('confirmation-phrase').textContent = placementPhrase;
          const cancellationText = summary.cancellation.enabled ?
            ` Before placement: cancel all active ${summary.cancellation.asset} ${summary.side} orders on ${summary.cancellation.scope.join(' and ')}. ${summary.cancellation.current_open_count} currently found; ${summary.side === 'BUY' ? 'SELL' : 'BUY'} orders remain untouched.` : '';
          const estimateText = summary.side === 'BUY' ? `estimated total ${summary.estimated_cost}` : `estimated net proceeds ${summary.estimated_proceeds}`;
          el('placement-summary').textContent = `${plan.calculation.rows.length} ${plan.calculation.product} ${summary.side} orders · gross order value ${plan.calculation.total} ${summary.quote_currency} · estimated fees ${summary.fee_total} · ${estimateText}.${cancellationText}`;
          el('placement-confirmation').hidden = summary.immediate;
          message(summary.immediate ? 'The whole ladder passed internal preview and funding checks. Immediate mode is submitting it…' :
            'The whole ladder passed preview and funding checks. Review it, then use the single final confirmation below. No orders placed yet.');
          if (summary.immediate) setTimeout(() => el('place-orders').click(), 0);
        } else {
          const reason = !summary.all_accepted ? 'one or more rows were rejected' : !summary.fees_known ? 'fees could not be verified' :
            summary.actionable_warnings.length ? `Coinbase returned: ${summary.actionable_warnings.join(' · ')}` : 'Trade permission or combined available balance was insufficient';
          message(`The ladder cannot be placed because ${reason}. No orders placed.`, true);
        }
      }
    }
  } catch (error) {
    if (current === generation && error.name !== 'AbortError') {
      message(error.message, true);
      el('preview-progress').textContent = 'Preview stopped before completion. Any results above are partial. No orders placed.';
    }
  } finally {
    if (current === generation) { previewRunning = false; updatePreviewButton(); el('calculate').disabled = false; pending = null; }
  }
});
function updatePlaceButton() {
  el('place-orders').disabled = placingOrders || !activePlanId ||
    (!ladderImmediate && (!el('confirm-understanding').checked || el('confirmation-input').value !== placementPhrase));
}
el('confirm-understanding').addEventListener('change', updatePlaceButton);
el('confirmation-input').addEventListener('input', updatePlaceButton);
el('place-orders').addEventListener('click', async () => {
  updatePlaceButton();
  if (el('place-orders').disabled) return;
  placingOrders = true; updatePlaceButton();
  el('placement-status').textContent = 'Submitting the previewed ladder to Coinbase. Keep this page open…';
  el('placement-results').hidden = false;
  el('placement-rows').replaceChildren();
  try {
    const response = await api('/api/orders/place', {plan_id: activePlanId, confirmation: el('confirmation-input').value});
    for (const row of response.results) {
      const tr = document.createElement('tr');
      [row.level, row.status.toUpperCase(), row.order_id || '—', row.detail].forEach(value => {
        const td = document.createElement('td'); td.textContent = value; tr.append(td);
      });
      el('placement-rows').append(tr);
    }
    const complete = response.state === 'placed';
    const cancellation = response.cancellation;
    const side = cancellation.side;
    el('cancellation-result').textContent = cancellation.enabled ?
      (cancellation.state === 'confirmed' ? `${cancellation.cancelled} existing ${cancellation.asset} ${side} order(s) were cancelled and confirmed absent before ladder placement.` :
       cancellation.state === 'none_found' ? `No existing ${cancellation.asset} ${side} orders were found at execution.` :
       `Existing ${cancellation.asset} ${side}-order cancellation status: ${cancellation.state}. No new ladder order was sent unless cancellation was confirmed.`) :
      'Existing-order cancellation was not selected.';
    el('placement-status').textContent = complete ?
      `All ${response.placed} orders were placed. Verify them now in Coinbase Advanced → Orders.` :
      `${response.placed} of ${response.requested} orders were placed before the sequence stopped. Do not retry automatically; verify Coinbase open orders first.`;
    message(complete ? 'Live ladder placed. Verify all orders directly in Coinbase.' : 'Live submission stopped with a partial or uncertain result. Verify Coinbase before taking further action.', !complete);
    el('connection-badge').textContent = complete ? 'LIVE ORDERS PLACED · VERIFY COINBASE' : 'PARTIAL RESULT · VERIFY COINBASE';
  } catch (error) {
    el('placement-status').textContent = `${error.message} If submission may have started, verify Coinbase open orders before retrying.`;
    message('Order placement did not complete. Verify Coinbase open orders before any retry.', true);
  } finally {
    placingOrders = false;
    activePlanId = null;
    ladderImmediate = false;
    updatePlaceButton();
  }
});
api('/api/connection/status').then(showConnection).catch(error => {
  el('connection-label').textContent = '· status unavailable'; connectionMessage(error.message);
});
refreshMarkets();
