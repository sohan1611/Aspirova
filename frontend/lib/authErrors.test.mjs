import assert from "node:assert/strict";
import { test } from "node:test";
import { AuthApiError, AuthRetryableFetchError } from "@supabase/supabase-js";
import { testModuleLoader } from "../scripts/test-module.mjs";

const { AUTH_CONNECTION_ERROR, resetLinkRetryMessage } = testModuleLoader()("lib/authErrors.ts");

test("only a refused reset link is called invalid; an unchecked one can be tried again", () => {
  assert.equal(resetLinkRetryMessage(new AuthApiError("Email link is invalid or has expired", 403, "otp_expired")), null);
  assert.equal(resetLinkRetryMessage(new AuthRetryableFetchError("Failed to fetch", 0)), AUTH_CONNECTION_ERROR);
  assert.match(resetLinkRetryMessage(new AuthRetryableFetchError("Bad gateway", 502)), /try again/);
  assert.match(resetLinkRetryMessage(new AuthApiError("Too many requests", 429, "over_request_rate_limit")), /Wait a minute/);
});
