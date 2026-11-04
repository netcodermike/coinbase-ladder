// Minimal DOM harness: verifies picker wiring without network or credentials.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const elements = new Map();
const storage = new Map();
class Element {
  constructor() { this.value = ''; this.options = []; this.children = []; this.dataset = {}; this.listeners = {}; }
  addEventListener(name, callback) { this.listeners[name] = callback; }
  add(option) { this.options.push(option); }
  append(option) { this.children.push(option); }
  replaceChildren() { this.options = []; this.children = []; }
  setCustomValidity(message) { this.validityMessage = message; }
}
const element = id => {
  if (!elements.has(id)) elements.set(id, new Element());
  return elements.get(id);
};
element('ladder').value = '2,100';
element('asset-options').children = [{value: 'BTC'}, {value: 'SUI'}, {value: 'ZEC'}, {value: 'UNI'}];
element('asset').value = 'BTC';
element('funding').value = 'USDC';
element('funding').options = [{value: 'USD'}, {value: 'USDC'}];
element('budget').value = '1000';
element('cancel-existing').checked = true;
element('side-buy').checked = true;
element('side-sell').checked = false;
const context = vm.createContext({
  document: {documentElement: {dataset: {}}, getElementById: element, querySelector: () => ({content: 'test'}), createElement: () => new Element()},
  localStorage: {getItem: key => storage.get(key) ?? null, setItem: (key, value) => storage.set(key, value)},
  Option: function(text, value) { this.textContent = text; this.value = value; },
  fetch: () => new Promise(() => {}),
  console,
});
vm.runInContext(fs.readFileSync('static/app.js', 'utf8'), context);
assert.equal(context.document.documentElement.dataset.theme, 'dark');
assert.equal(element('theme').value, 'dark');
element('theme').value = 'light';
element('theme').listeners.change();
assert.equal(context.document.documentElement.dataset.theme, 'light');
assert.equal(storage.get('coinbase-ladder-theme'), 'light');
assert.equal(vm.runInContext("assetLabel({symbol:'ZEC',name:'Zcash',rank:2,favorite:true})", context), 'ZEC - Zcash');
assert.equal(element('asset-options').children.some(option => option.value === 'UNI'), true);
element('side-buy').checked = false;
element('side-sell').checked = true;
element('side-sell').listeners.change();
assert.equal(element('plan-kind').textContent, 'Sell orders · Good until canceled · Post-only intent');
assert.match(element('cancel-label').textContent, /SELL orders/);
assert.match(element('cancel-note').textContent, /BUY orders are never selected/);
element('side-buy').checked = true;
element('side-sell').checked = false;
element('asset').value = 'ETH';
element('asset').listeners.change();
assert.equal(element('product').value, 'ETH-USDC');
assert.equal(element('ladder').value, '');
element('ladder').value = '100,100';
element('funding').value = 'USD';
element('funding').listeners.change();
assert.equal(element('product').value, 'ETH-USD');
assert.equal(element('ladder').value, '100,100');
element('asset').value = 'SUI';
vm.runInContext("marketCatalog = {assets: [{symbol:'SUI',pairs:{USD:{available:true}}}]}; syncProduct();", context);
assert.equal(element('funding').options[1].disabled, true);
element('asset').value = 'aave';
element('asset').listeners.input();
assert.equal(element('asset').value, 'AAVE');
assert.equal(element('product').value, 'AAVE-USD');
assert.equal(element('funding').options.every(option => !option.disabled), true);
vm.runInContext("activePlanId='plan'; placementPhrase='PLACE 2 ZEC-USDC BUY ORDERS';", context);
element('confirmation-input').value = 'PLACE 2 ZEC-USDC BUY ORDERS';
element('confirm-understanding').checked = true;
element('confirmation-input').listeners.input();
assert.equal(element('place-orders').disabled, false);
console.log('Picker tests passed: theme, side copy, asset change, currency change, unavailable pair.');
