import assert from "node:assert/strict";
import test from "node:test";
import { testModuleLoader } from "../scripts/test-module.mjs";

test("JSON-LD escapes HTML-sensitive characters and line separators", () => {
  const { serializeJsonLd } = testModuleLoader()("lib/jsonLd.ts");
  const value = { description: "</script>&>\u2028\u2029" };
  const serialized = serializeJsonLd(value);

  assert.equal(
    serialized,
    String.raw`{"description":"\u003c/script\u003e\u0026\u003e\u2028\u2029"}`,
  );
  assert.deepEqual(JSON.parse(serialized), value);
});
