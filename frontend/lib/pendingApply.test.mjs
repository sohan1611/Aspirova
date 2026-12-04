import assert from "node:assert/strict";
import { test } from "node:test";
import { testModuleLoader } from "../scripts/test-module.mjs";

const LEGACY_KEY = "aspirova:pending-apply";

function setup() {
  const values = new Map();
  const storage = {
    get length() { return values.size; },
    key: (index) => [...values.keys()][index] ?? null,
    getItem: (key) => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, value),
    removeItem: (key) => values.delete(key),
  };
  let now = 2 * 86_400_000;
  let authListener;
  const load = testModuleLoader({
    "@supabase/supabase-js": {
      createClient: () => ({
        auth: { onAuthStateChange(listener) { authListener = listener; } },
      }),
    },
  }, {
    window: { localStorage: storage, sessionStorage: storage, dispatchEvent() {} },
    Date: { now: () => now },
    Event,
  });
  return {
    load,
    storage,
    pending: load("lib/pendingApply.ts"),
    advance: (duration) => { now += duration; },
    authEvent: (...args) => authListener(...args),
  };
}

test("three pending slugs can be confirmed or dismissed in any order", () => {
  const { pending, advance } = setup();
  for (const slug of ["first", "second", "third"]) {
    pending.recordPendingApply("alice", slug);
    advance(1);
  }

  for (const slug of ["second", "third", "first"]) {
    assert.equal(typeof pending.getPendingApply("alice", slug), "number");
    assert.equal(pending.getPendingApply("bob", slug), undefined);
    pending.clearPendingApply("alice", slug);
    assert.equal(pending.getPendingApply("alice", slug), undefined);
  }
});

test("entries expire after 24 hours and are pruned on read", () => {
  const { pending, storage, advance } = setup();
  pending.recordPendingApply("alice", "expired-first");
  advance(1);
  pending.recordPendingApply("bob", "current");
  advance(pending.DAY_MS - 1);
  assert.equal(typeof pending.getPendingApply("alice", "expired-first"), "number");
  advance(1);

  assert.equal(pending.getPendingApply("alice", "expired-first"), undefined);
  const stored = JSON.parse(storage.getItem(pending.PENDING_APPLY_KEY));
  assert.deepEqual(Object.keys(stored), ["bob"]);
  assert.equal(typeof pending.getPendingApply("bob", "current"), "number");
  advance(1);
  assert.equal(pending.getPendingApply("bob", "current"), undefined);
  assert.equal(storage.getItem(pending.PENDING_APPLY_KEY), null);
});

test("each account retains its own 20 most recent entries", () => {
  const { pending, storage, advance } = setup();
  pending.recordPendingApply("bob", "kept");
  for (let index = 0; index < 21; index++) {
    advance(1);
    pending.recordPendingApply("alice", `slug-${index}`);
  }

  assert.equal(pending.getPendingApply("alice", "slug-0"), undefined);
  assert.equal(typeof pending.getPendingApply("alice", "slug-20"), "number");
  assert.equal(typeof pending.getPendingApply("bob", "kept"), "number");
  const stored = JSON.parse(storage.getItem(pending.PENDING_APPLY_KEY));
  assert.equal(Object.keys(stored.alice).length, 20);
});

test("corrupt JSON and storage errors degrade safely", () => {
  const { pending, storage } = setup();
  storage.setItem(pending.PENDING_APPLY_KEY, "{broken");
  assert.equal(pending.getPendingApply("alice", "first"), undefined);
  pending.recordPendingApply("alice", "first");
  assert.equal(typeof pending.getPendingApply("alice", "first"), "number");

  storage.getItem = () => { throw new Error("storage blocked"); };
  assert.doesNotThrow(() => pending.recordPendingApply("alice", "second"));
  assert.equal(pending.getPendingApply("alice", "second"), undefined);
});

test("initial auth removes legacy storage and sign-out clears the signed-out account", () => {
  const { load, pending, storage, authEvent } = setup();
  storage.setItem(LEGACY_KEY, JSON.stringify({ slug: "old", at: 0 }));
  pending.recordPendingApply("alice", "first");
  pending.recordPendingApply("bob", "second");
  load("lib/supabase/client.ts").createClient();
  authEvent("INITIAL_SESSION", { user: { id: "alice" } });
  assert.equal(storage.getItem(LEGACY_KEY), null);

  authEvent("SIGNED_OUT", null);
  assert.equal(pending.getPendingApply("alice", "first"), undefined);
  assert.equal(typeof pending.getPendingApply("bob", "second"), "number");
});

test("account deletion clears that account's pending applies", () => {
  const { load, pending } = setup();
  pending.recordPendingApply("alice", "first");
  pending.recordPendingApply("bob", "second");
  load("lib/accountDeletion.ts").clearDeletedAccountStorage("alice");

  assert.equal(pending.getPendingApply("alice", "first"), undefined);
  assert.equal(typeof pending.getPendingApply("bob", "second"), "number");
});
