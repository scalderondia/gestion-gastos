const test = require("node:test");
const assert = require("node:assert");

// Mock browser globals for testing pure helper logic in app/static/js modules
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

const path = require("path");
const { pathToFileURL } = require("url");
const jsDir = path.join(__dirname, "../../app/static/js");
const load = (name) => import(pathToFileURL(path.join(jsDir, name)).href);

let fmtCLP, fmtMonth, esc, getCookie, buildRequestHeaders, buildHistorySnapshot, buildHashFromSnapshot,
  parseHashToSnapshot, applySnapshotToState, state, VALID_TABS, renderBillingCard, handleBillingReturnQueryParams,
  isPurgeConfirmationValid;

test.before(async () => {
  ({ fmtCLP, fmtMonth, esc, getCookie, buildRequestHeaders } = await load("utils.js"));
  ({ buildHistorySnapshot, buildHashFromSnapshot, parseHashToSnapshot, applySnapshotToState } =
    await load("navigation.js"));
  ({ state, VALID_TABS } = await load("state.js"));
  ({ renderBillingCard, handleBillingReturnQueryParams } = await load("billing.js"));
  ({ isPurgeConfirmationValid } = await load("privacy.js"));
});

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

test.describe("Frontend Unit Tests - Auth Cookie & CSRF Header Helpers", () => {
  test("getCookie parses cookie values and handles missing cookies", () => {
    global.document.cookie = "foo=bar; gg_csrf_token=tok%2B123; other=1";
    assert.strictEqual(getCookie("gg_csrf_token"), "tok+123");
    assert.strictEqual(getCookie("missing"), null);
    global.document.cookie = "";
  });

  test("buildRequestHeaders attaches X-CSRF-Token only on mutating methods", () => {
    global.document.cookie = "gg_csrf_token=secret-csrf";
    const getHeaders = buildRequestHeaders("GET", { Accept: "application/json" });
    assert.strictEqual(getHeaders["X-CSRF-Token"], undefined);

    const postHeaders = buildRequestHeaders("POST", { "Content-Type": "application/json" });
    assert.strictEqual(postHeaders["X-CSRF-Token"], "secret-csrf");
    assert.strictEqual(postHeaders["Content-Type"], "application/json");
    global.document.cookie = "";
  });
});

test.describe("Frontend Unit Tests - Billing UI Helpers", () => {
  test("renderBillingCard hides card when billing disabled or user missing", () => {
    let hidden = false;
    const prevGetEl = global.document.getElementById;
    global.document.getElementById = (id) => {
      if (id === "billingSettingsCard") {
        return { classList: { add: (c) => { if (c === "hidden") hidden = true; }, remove: () => { hidden = false; } } };
      }
      return null;
    };
    state.billing.enabled = false;
    state.auth.user = { id: "u1" };
    renderBillingCard();
    assert.strictEqual(hidden, true);
    global.document.getElementById = prevGetEl;
  });

  test("handleBillingReturnQueryParams cleans billing and session_id params", async () => {
    let replacedUrl = null;
    const prevReplace = global.window.history.replaceState;
    global.window.history.replaceState = (_st, _t, url) => { replacedUrl = url; };
    global.window.location.pathname = "/";
    global.window.location.search = "?billing=canceled&session_id=cs_123&foo=bar";
    global.window.location.hash = "#settings";

    const prevGetEl = global.document.getElementById;
    const prevSetTimeout = global.setTimeout;
    global.setTimeout = (fn) => { return 0; };
    global.document.getElementById = () => ({ appendChild() {}, classList: { add() {}, remove() {}, toggle() {} } });
    await handleBillingReturnQueryParams();
    global.document.getElementById = prevGetEl;
    global.setTimeout = prevSetTimeout;
    assert.strictEqual(replacedUrl, "/?foo=bar#settings");

    global.window.location.search = "";
    global.window.history.replaceState = prevReplace;
  });
});

test.describe("Frontend Unit Tests - Ley 21.719 Privacy Confirmation", () => {
  test("isPurgeConfirmationValid enforces ELIMINAR and password when required", () => {
    assert.strictEqual(isPurgeConfirmationValid("ELIMINAR", "secret123", true), true);
    assert.strictEqual(isPurgeConfirmationValid("  ELIMINAR  ", "secret123", true), true);
    assert.strictEqual(isPurgeConfirmationValid("eliminar", "secret123", true), false);
    assert.strictEqual(isPurgeConfirmationValid("ELIMINAR", "", true), false);
    assert.strictEqual(isPurgeConfirmationValid("ELIMINAR", "   ", true), false);
    assert.strictEqual(isPurgeConfirmationValid("ELIMINAR", "", false), true);
  });
});
