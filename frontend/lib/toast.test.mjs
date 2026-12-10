import assert from "node:assert/strict";
import { test } from "node:test";
import { testModuleLoader } from "../scripts/test-module.mjs";

test("requests activate the toaster once and preserve delivery order and actions", () => {
  const { toast, connectToaster, hasToastRequest, subscribeToToastRequests } = testModuleLoader()("lib/toast.ts");
  const delivered = [];
  let activations = 0;
  subscribeToToastRequests(() => activations++);
  const show = Object.assign(message => delivered.push(message), {
    success: (message, options) => delivered.push([message, options]),
    error: message => delivered.push(message),
  });
  const action = { label: "Undo", onClick() {} };

  assert.equal(hasToastRequest(), false);
  toast("First");
  toast.success("Second", { action });
  assert.equal(hasToastRequest(), true);
  assert.equal(activations, 1);
  assert.deepEqual(delivered, []);

  const disconnect = connectToaster(show);
  assert.deepEqual(delivered, ["First", ["Second", { action }]]);
  toast.error("Third");
  disconnect();
  toast("Fourth");
  connectToaster(show);
  assert.deepEqual(delivered, ["First", ["Second", { action }], "Third", "Fourth"]);
  assert.equal(activations, 1);
});
