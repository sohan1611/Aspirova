import assert from "node:assert/strict";
import { test } from "node:test";
import { testModuleLoader } from "../scripts/test-module.mjs";

function browser({ href = "https://example.test/jobs", storage = {}, session = null, exchange = false, exchangedSession = session, tabStorage = new Map() } = {}) {
  const effects = new Set();
  const events = new Map();
  let sdkLoads = 0;
  let emitAuth;
  const redirects = [];
  const window = {
    location: { href },
    history: { state: {}, replaceState: (_state, _title, path) => {
      redirects.push(path);
      window.location.href = new URL(path, window.location.href).href;
    } },
    sessionStorage: {
      getItem: key => tabStorage.get(key) ?? null,
      setItem: (key, value) => tabStorage.set(key, value),
      removeItem: key => tabStorage.delete(key),
    },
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
      createClient(_url, _key, { auth: options }) {
        sdkLoads++;
        let subscriptions = [];
        emitAuth = (event, nextSession) => {
          for (const listener of subscriptions) listener(event, nextSession);
        };
        return {
          auth: {
            exchangeCodeForSession: async () => {
              if (!exchange) return { data: { session: null }, error: new Error("Expired") };
              const isRecovery = new URL(window.location.href).pathname === "/reset-password";
              emitAuth(isRecovery ? "PASSWORD_RECOVERY" : "SIGNED_IN", exchangedSession);
              return { data: { session: exchangedSession } };
            },
            getSession: async () => {
              if (exchange && options.detectSessionInUrl) {
                const url = new URL(window.location.href);
                url.searchParams.delete("code");
                window.location.href = url.href;
              }
              return { data: { session } };
            },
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
    continuation: (target, userId) => load("lib/applyReturn.ts").takeApplyContinuation(target, userId),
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

test("successful Apply callback restores the exact query and makes one continuation for the account", async () => {
  const target = "/opportunity/student-role?b=a%20b&x=1&x=2";
  const marker = encodeURIComponent(target);
  const tab = browser({
    href: `https://example.test/opportunity/student-role?apply_return=${marker}&code=good`,
    exchange: true,
    session: { user: { id: "alice" } },
  });
  const otherTab = browser({ href: `https://example.test${target}`, session: { user: { id: "bob" } } });
  assert.equal(tab.useSessionState().resolved, false);
  otherTab.useSessionState();
  await Promise.all([tab.flush(), otherTab.flush()]);
  assert.deepEqual(tab.redirects, [target]);
  assert.equal(tab.useSessionState().applyReturnFailed, false);
  assert.equal(otherTab.continuation(target, "bob"), false);
  assert.equal(tab.continuation(target, "alice"), true);
  assert.equal(tab.continuation(target, "alice"), false);
});

test("cancelled, failed and expired callbacks keep the listing and leave its gate closed", async () => {
  const target = "/opportunity/student-role?ref=test";
  for (const suffix of ["&error=access_denied", "#error_code=otp_expired", "&code=stale", ""]) {
    const tab = browser({
      href: `https://example.test/opportunity/student-role?apply_return=${encodeURIComponent(target)}${suffix}`,
      session: { user: { id: "other-account" } },
    });
    tab.useSessionState();
    await tab.flush();
    assert.deepEqual(tab.redirects, [target]);
    assert.equal(tab.useSessionState().applyReturnFailed, true);
    assert.equal(tab.continuation(target, "other-account"), false);
  }
});

test("changing accounts clears an unconsumed continuation", async () => {
  const target = "/opportunity/student-role";
  const tab = browser({
    href: `https://example.test${target}?apply_return=${encodeURIComponent(target)}&code=good`,
    exchange: true,
    session: { user: { id: "alice" } },
  });
  tab.useSessionState();
  await tab.flush();
  tab.emitAuth("SIGNED_IN", { user: { id: "bob" } });
  assert.equal(tab.continuation(target, "bob"), false);
  assert.equal(tab.continuation(target, "alice"), false);
});

test("a recovery screen requires a successful exchange even if another account is signed in", async () => {
  const target = "/opportunity/student-role?q=design";
  for (const exchange of [false, true]) {
    const tab = browser({
      href: `https://example.test/reset-password?apply_return=${encodeURIComponent(target)}&code=recovery`,
      exchange,
      session: { user: { id: "alice" } },
    });
    tab.useSessionState();
    await tab.flush();
    assert.equal(tab.useSessionState().recovery.verified, exchange);
    assert.equal(tab.useSessionState().recovery.target, target);
    assert.equal(tab.continuation(target, "alice"), false);
  }
});

test("a session from a different tab cannot take ownership of a successful code exchange", async () => {
  const target = "/opportunity/student-role?ref=example";
  const tab = browser({
    href: `https://example.test/opportunity/student-role?apply_return=${encodeURIComponent(target)}&code=alice`,
    exchange: true,
    exchangedSession: { user: { id: "alice" } },
    session: { user: { id: "bob" } },
  });
  tab.useSessionState();
  await tab.flush();
  assert.deepEqual(tab.redirects, [target]);
  assert.equal(tab.useSessionState().applyReturnFailed, true);
  assert.equal(tab.continuation(target, "bob"), false);
});

test("a verified reset survives a reload of the same tab, and only for the same account", async () => {
  const target = "/opportunity/student-role?q=1";
  const alice = { user: { id: "alice" } };
  const tabStorage = new Map();
  const visit = async (href, session, exchange = false) => {
    const tab = browser({ href, session, exchange, tabStorage, storage: { "sb-test-auth-token": "stored" } });
    tab.useSessionState();
    await tab.flush();
    await tab.flush();
    return tab.useSessionState().recovery;
  };
  const page = "https://example.test/reset-password";
  assert.equal((await visit(page, alice)).verified, false);

  const first = await visit(`${page}?apply_return=${encodeURIComponent(target)}&code=good`, alice, true);
  assert.equal(first.verified, true);
  const reloaded = await visit(page, alice);
  assert.equal(reloaded.verified, true);
  assert.equal(reloaded.target, target);

  assert.equal((await visit(`${page}?error=access_denied`, alice)).verified, false);
  assert.equal((await visit(page, alice)).verified, false);

  await visit(`${page}?code=good`, alice, true);
  assert.equal((await visit(page, { user: { id: "bob" } })).verified, false);
  assert.equal((await visit(page, alice)).verified, false);
});
