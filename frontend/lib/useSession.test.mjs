import assert from "node:assert/strict";
import { test } from "node:test";
import { testModuleLoader } from "../scripts/test-module.mjs";

function browser({ href = "https://example.test/jobs", storage = {}, session = null } = {}) {
  const effects = new Set();
  const events = new Map();
  let sdkLoads = 0;
  let emitAuth;
  const redirects = [];
  const window = {
    location: { href },
    history: { state: {}, replaceState: (_state, _title, path) => redirects.push(path) },
    localStorage: {
      length: Object.keys(storage).length,
      key: index => Object.keys(storage)[index],
      removeItem: key => delete storage[key],
    },
    addEventListener: (event, listener) => events.set(event, listener),
    removeEventListener: event => events.delete(event),
  };
  const load = testModuleLoader({
    react: {
      useEffect: effect => effects.add(effect),
      useSyncExternalStore: (_subscribe, snapshot) => snapshot(),
    },
    "@supabase/supabase-js": {
      createClient() {
        sdkLoads++;
        let subscriptions = [];
        emitAuth = (event, nextSession) => {
          for (const listener of subscriptions) listener(event, nextSession);
        };
        return {
          auth: {
            getSession: async () => ({ data: { session } }),
            onAuthStateChange: listener => {
              subscriptions = [...subscriptions, listener];
              return { data: { subscription: { unsubscribe() {} } } };
            },
          },
        };
      },
    },
  }, { window, URL });
  const { useSessionState } = load("lib/useSession.ts");
  const flush = async () => {
    for (const effect of effects) effect();
    effects.clear();
    await new Promise(setImmediate);
  };
  return {
    useSessionState,
    flush,
    sdkLoads: () => sdkLoads,
    redirects,
    storageEvent: event => events.get("storage")?.(event),
    openAuthWidget: () => load("lib/supabase/client.ts").createClient(),
    emitAuth: (event, value) => emitAuth(event, value),
  };
}

test("a fresh session resolves signed out without downloading the SDK", async () => {
  const tab = browser();
  assert.equal(tab.useSessionState().resolved, false);
  await tab.flush();
  assert.equal(tab.useSessionState().resolved, true);
  assert.equal(tab.useSessionState().session, null);
  assert.equal(tab.sdkLoads(), 0);
});

test("returning sessions and OAuth redirects load the SDK during startup", async () => {
  const session = { user: { id: "student" } };
  for (const inputs of [
    { storage: { "sb-test-auth-token": "stored-session" } },
    { href: "https://example.test/jobs?q=design&code=pkce-code" },
  ]) {
    const tab = browser({ ...inputs, session });
    assert.equal(tab.useSessionState().resolved, false);
    await tab.flush();
    assert.equal(tab.useSessionState().resolved, true);
    assert.equal(tab.useSessionState().session, session);
    assert.equal(tab.sdkLoads(), 1);
    assert.deepEqual(tab.redirects, inputs.href ? ["/jobs?q=design"] : []);
  }
});

test("opening sign-in or signing in from another tab starts shared session updates", async () => {
  const session = { user: { id: "student" } };
  for (const loadClient of [
    tab => tab.openAuthWidget(),
    tab => tab.storageEvent({ key: "sb-test-auth-token", newValue: "stored-session" }),
  ]) {
    const tab = browser();
    tab.useSessionState();
    await tab.flush();
    loadClient(tab);
    await tab.flush();
    tab.emitAuth("SIGNED_IN", session);
    assert.equal(tab.useSessionState().session, session);
    tab.emitAuth("SIGNED_OUT", null);
    assert.equal(tab.useSessionState().session, null);
    assert.equal(tab.sdkLoads(), 1);
  }
});
