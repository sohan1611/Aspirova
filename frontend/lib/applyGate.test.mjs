import assert from "node:assert/strict";
import { test } from "node:test";
import { runInNewContext } from "node:vm";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { testModuleLoader } from "../scripts/test-module.mjs";

test("the head gate still blocks a link while a different link is hydrated", () => {
  const { APPLY_GATE_SCRIPT } = testModuleLoader()("lib/applyGate.ts");
  const listeners = new Map();
  const window = { __aspirovaApplyGateReady: true };
  runInNewContext(APPLY_GATE_SCRIPT, {
    window,
    document: { addEventListener: (type, listener, capture) => {
      assert.equal(capture, true);
      listeners.set(type, listener);
    } },
  });

  function click(type, button, isHydrated) {
    let prevented = false;
    const anchor = {
      hasAttribute: name => isHydrated && name === "data-apply-gate-ready",
      getAttribute: () => "pending-link",
    };
    listeners.get(type)({
      type, button,
      target: { closest: () => anchor },
      preventDefault: () => { prevented = true; },
    });
    return prevented;
  }

  assert.equal(click("click", 0, false), true);
  assert.equal(window.__aspirovaPendingApply, "pending-link");
  assert.equal(click("auxclick", 1, false), true);
  assert.equal(click("auxclick", 2, false), false);
  assert.equal(click("click", 0, true), false);
});

test("a signed-out click blocks navigation and opens the dialog before sign-in code is ready", () => {
  let open = false;
  let stateIndex = 0;
  let prevented = false;
  let applied = false;
  const container = ({ children }) => children;
  const load = testModuleLoader({
    react: {
      useEffect: () => {},
      useEffectEvent: callback => callback,
      useId: () => "gate",
      useRef: () => ({ current: null }),
      useState: () => stateIndex++ % 2 === 0 ? [open, next => { open = next; }] : [undefined, () => {}],
    },
    "@/components/LazyAuthWidget": { __esModule: true, default: () => React.createElement("p", { role: "status" }, "Loading sign-in") },
    "@/components/ui/button": { Button: container },
    "@/components/ui/dialog": {
      Dialog: ({ open, children }) => open ? React.createElement("div", { role: "dialog" }, children) : null,
      DialogContent: container,
      DialogDescription: container,
      DialogHeader: container,
      DialogTitle: container,
    },
    "@/lib/useSession": { useSessionState: () => ({ resolved: true, session: null }) },
  });
  const gate = load("components/GatedExternalLink.tsx").default;
  const props = { href: "https://example.test/apply", children: "Apply", onApply: () => { applied = true; } };

  const [link] = gate(props).props.children;
  link.props.onClick({ defaultPrevented: false, preventDefault: () => { prevented = true; } });
  assert.equal(prevented, true);
  assert.equal(applied, false);
  assert.match(renderToStaticMarkup(gate(props)), /role="dialog".*Sign in to apply.*role="status">Loading sign-in/);
});
