import assert from "node:assert/strict";
import { test } from "node:test";
import { parseStaticAssetOrigin } from "./staticAssetOrigin.ts";

test("leaves the static asset origin unset when the variable is absent or empty", () => {
  assert.equal(parseStaticAssetOrigin(undefined), undefined);
  assert.equal(parseStaticAssetOrigin(""), undefined);
});

test("normalizes HTTPS and permits HTTP on the two local hosts", () => {
  assert.equal(parseStaticAssetOrigin("HTTPS://Static.Example.org:443/"), "https://static.example.org");
  assert.equal(parseStaticAssetOrigin("http://localhost:3000"), "http://localhost:3000");
  assert.equal(parseStaticAssetOrigin("http://127.0.0.1:3000/"), "http://127.0.0.1:3000");
});

test("rejects invalid origins with an error naming the variable", () => {
  for (const value of [
    " ", "static.example.org", "https://", "https://[broken", "https:///static.example.org",
    "https://static.example.org\n", "https://static.example.org:70000", "https://static;example.org",
    "ftp://static.example.org", "http://static.example.org", "http://127.1", "http://localhost.example.org",
    "https://static.example.org/assets", "https://static.example.org/.",
    "https://static.example.org/?v=1", "https://static.example.org/?", "https://static.example.org/#",
    "https://static.example.org/#assets", "https://user:password@static.example.org", "https://@static.example.org",
  ]) {
    assert.throws(() => parseStaticAssetOrigin(value), /STATIC_ASSET_ORIGIN must be an HTTPS origin/, value);
  }
});
