import '@testing-library/jest-dom/vitest';

class MockWebSocket {
  static OPEN = 1;
  readyState = MockWebSocket.OPEN;
  addEventListener() {}
  send() {}
  close() {}
}

Object.defineProperty(globalThis, 'WebSocket', { value: MockWebSocket, writable: true });
