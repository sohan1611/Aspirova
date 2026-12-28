import assert from "node:assert/strict";
import { test } from "node:test";
import { testModuleLoader } from "../scripts/test-module.mjs";

const { applyAuthRedirect, readAuthCallback, safeApplyReturn } = testModuleLoader({}, { URL })("lib/applyReturn.ts");

test("only bounded same-origin listing paths can be used as Apply return targets", () => {
  for (const value of [
    "//evil.example", "/\\evil.example", "https:evil.example", "javascript:",
    "%2f%2fevil.example", "/%2fevil.example", "/%255cevil.example",
    "https%3aevil.example", "javascript%3a", "/opportunity/%2e%2e/%2f%2fevil.example",
    "/opportunity/role\n", "/opportunity/role?x=%0d%0a", "/opportunity/role?x=%2500",
    "/opportunity/role?x=" + "a".repeat(2100), "/reset-password", "/opportunity/a#code=x",
  ]) assert.equal(safeApplyReturn(value), null, value);
  const target = "/opportunity/role?mode=part%20time&x=1&x=2&ref=CODE";
  assert.equal(safeApplyReturn(target), target);
  for (const recovery of [false, true]) {
    const href = applyAuthRedirect(`https://example.test${target}#feed`, recovery);
    const callback = readAuthCallback(href);
    assert.equal(callback.target, target);
    assert.equal(callback.recovery, recovery);
    assert.equal(new URL(href).origin, "https://example.test");
  }
  assert.equal(readAuthCallback("https://example.test/opportunity/a?apply_return=%2Fopportunity%2Fb").target, null);
});

test("a reset token is read only from the reset page's fragment", () => {
  assert.equal(readAuthCallback("https://example.test/reset-password#token_hash=abc").tokenHash, "abc");
  assert.equal(readAuthCallback("https://example.test/reset-password?token_hash=abc").tokenHash, null);
  assert.equal(readAuthCallback("https://example.test/jobs#token_hash=abc").tokenHash, null);
});
