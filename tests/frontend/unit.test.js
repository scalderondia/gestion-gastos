const test = require("node:test");
const assert = require("node:assert");

// Mock browser globals for testing pure helper logic in app.js
global.window = {
  location: { hash: "" },
  history: {
    state: { idx: 0 },
    pushState(stateObj, title, url) {
      this.state = stateObj;
      global.window.location.hash = url;
    },
    replaceState(stateObj, title, url) {
      this.state = stateObj;
      global.window.location.hash = url;
    }
  },
  matchMedia: () => ({ addEventListener() {} }),
  addEventListener() {}
};
global.history = global.window.history;
global.document = {
  getElementById: () => ({
    querySelectorAll: () => [],
    options: [],
    addEventListener() {},
    classList: { add() {}, remove() {}, toggle() {} }
  }),
  querySelectorAll: () => [],
  addEventListener() {},
  createElement: () => ({ style: {}, classList: { add() {}, remove() {}, toggle() {} }, appendChild() {} })
};
global.localStorage = {
  store: {},
  getItem(k) { return this.store[k] || null; },
  setItem(k, v) { this.store[k] = String(v); },
  removeItem(k) { delete this.store[k]; },
  clear() { this.store = {}; }
};
global.fetch = async () => ({ ok: true, json: async () => ([]) });

const fs = require("fs");
const path = require("path");
const appJsCode = fs.readFileSync(path.join(__dirname, "../../app/static/app.js"), "utf8");

const sandboxCode = `
${appJsCode}
module.exports = {
  fmtCLP,
  fmtMonth,
  esc,
  buildHistorySnapshot,
  buildHashFromSnapshot,
  parseHashToSnapshot,
  applySnapshotToState,
  state,
  VALID_TABS
};
`;

const mod = {};
const fn = new Function("module", "exports", "require", "__dirname", "__filename", sandboxCode);
const fakeModule = { exports: mod };
fn(fakeModule, fakeModule.exports, require, path.join(__dirname, "../../app/static"), "app.js");

const {
  fmtCLP,
  fmtMonth,
  esc,
  buildHistorySnapshot,
  buildHashFromSnapshot,
  parseHashToSnapshot,
  applySnapshotToState,
  state,
  VALID_TABS
} = fakeModule.exports;

test.describe("Frontend Unit Tests - Formatting & Escaping", () => {
  test("fmtCLP formats currency correctly", () => {
    assert.strictEqual(fmtCLP(1500), "$1.500");
    assert.strictEqual(fmtCLP(-25000), "-$25.000");
    assert.strictEqual(fmtCLP(0), "$0");
    assert.strictEqual(fmtCLP("abc"), "$0");
  });

  test("fmtMonth formats YYYY-MM correctly", () => {
    assert.strictEqual(fmtMonth("2026-11"), "Noviembre 2026");
    assert.strictEqual(fmtMonth("2026-01"), "Enero 2026");
    assert.strictEqual(fmtMonth("invalid"), "invalid");
    assert.strictEqual(fmtMonth(""), "");
  });

  test("esc escapes HTML special characters", () => {
    assert.strictEqual(esc("<script>alert('xss')</script>"), "&lt;script&gt;alert('xss')&lt;/script&gt;");
    assert.strictEqual(esc('Hello & "World"'), "Hello &amp; &quot;World&quot;");
    assert.strictEqual(esc(null), "");
  });
});

test.describe("Frontend Unit Tests - Navigation & Hash Snapshot Serialisation", () => {
  test("buildHashFromSnapshot & parseHashToSnapshot roundtrip", () => {
    state.tab = "dashboard";
    state.dash.month = "2026-11";
    state.dash.accountType = "debit";
    state.dash.creditCardId = "1";

    const snap = buildHistorySnapshot(null);
    assert.strictEqual(snap.tab, "dashboard");
    assert.strictEqual(snap.dash.month, "2026-11");

    const hash = buildHashFromSnapshot(snap);
    assert.strictEqual(hash, "#dashboard?month=2026-11&acct=debit&cc=1");

    const parsed = parseHashToSnapshot(hash);
    assert.strictEqual(parsed.tab, "dashboard");
    assert.strictEqual(parsed.dash.month, "2026-11");
    assert.strictEqual(parsed.dash.accountType, "debit");
    assert.strictEqual(parsed.dash.creditCardId, "1");
  });

  test("parseHashToSnapshot handles transactions tab and filters", () => {
    const hash = "#transactions?month=2026-11&type=expense&q=super&from=dashboard";
    const parsed = parseHashToSnapshot(hash);
    assert.strictEqual(parsed.tab, "transactions");
    assert.strictEqual(parsed.txFilters.month, "2026-11");
    assert.strictEqual(parsed.txFilters.txType, "expense");
    assert.strictEqual(parsed.txFilters.search, "super");
    assert.strictEqual(parsed.cameFromDash, true);
    assert.strictEqual(parsed.returnTab, "dashboard");
  });

  test("parseHashToSnapshot handles invalid tab gracefully", () => {
    const hash = "#unknownTab?foo=bar";
    const parsed = parseHashToSnapshot(hash);
    assert.strictEqual(parsed.tab, "dashboard");
  });
});
