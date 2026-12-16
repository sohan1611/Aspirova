import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import { createHash } from "node:crypto";
import { once } from "node:events";
import { mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";
import { waitForStaticSite } from "./publish-static-site.mjs";

const run = promisify(execFile);
const publish = fileURLToPath(new URL("./publish-static-site.mjs", import.meta.url));
const listPath = "/_next/static/asset-list.txt";
const headers = "/_next/static/*\n  Access-Control-Allow-Origin: *\n";

function assetLine(path, body, date) {
  const hash = createHash("sha256").update(body).digest("hex");
  return `${hash}  ${path}${date ? `  ${date}` : ""}\n`;
}

async function serve(t, handler) {
  const server = createServer(handler);
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  t.after(() => new Promise((resolve, reject) => {
    server.close((error) => error ? reject(error) : resolve());
  }));
  return `http://127.0.0.1:${server.address().port}`;
}

async function setup(t, host, current = [["/_next/static/current.js", "current"]]) {
  const root = await mkdtemp(join(tmpdir(), "publish-static-test-"));
  t.after(() => rm(root, { recursive: true, force: true }));
  const source = join(root, "worker-assets");
  const output = join(root, "publish");
  const origin = await serve(t, host);
  for (const [path, body] of current) {
    const file = join(source, path);
    await mkdir(dirname(file), { recursive: true });
    await writeFile(file, body);
  }
  const list = current.map(([path, body]) => assetLine(path, body)).join("");
  await writeFile(join(source, listPath), list);
  await writeFile(join(source, "_headers"), headers);
  return {
    list,
    readSourceList: () => readFile(join(source, listPath), "utf8"),
    readOutput: (path) => readFile(join(output, path), "utf8"),
    prepare: () => run(process.execPath, [publish, "--prepare-only", output], {
      cwd: root,
      env: { ...process.env, STATIC_ASSETS_DIR: source, STATIC_ASSET_ORIGIN: origin },
    }),
  };
}

test("first publish copies the build and headers and adds a 404 page", async (t) => {
  const fixture = await setup(t, (_request, response) => response.writeHead(404).end());
  await fixture.prepare();
  assert.equal(await fixture.readOutput(listPath), fixture.list);
  assert.equal(await fixture.readOutput("/_next/static/current.js"), "current");
  assert.equal(await fixture.readOutput("_headers"), headers);
  assert.match(await fixture.readOutput("404.html"), /href="https:\/\/www\.aspirova\.org"/);
});

test("a later publish dates retired assets, preserves recent ones, and prefers returning files", async (t) => {
  const returning = "/_next/static/returning.js";
  const retired = "/_next/static/z-retired.js";
  const recent = "/_next/static/a-recent.css";
  const expired = "/_next/static/expired.js";
  const day = (age) => new Date(Date.now() - age * 86_400_000).toISOString().slice(0, 10);
  const recentDate = day(10);
  const oldList = assetLine(retired, "retired") + assetLine(recent, "recent", recentDate) +
    assetLine(expired, "expired", day(31)) + assetLine(returning, "old content", day(5));
  const bodies = new Map([[listPath, oldList], [retired, "retired"], [recent, "recent"]]);
  const requests = [];
  const fixture = await setup(t, (request, response) => {
    requests.push(request.url);
    const body = bodies.get(request.url);
    response.writeHead(body === undefined ? 404 : 200).end(body);
  }, [[returning, "new content"], ["/_next/static/current.js", "current"]]);
  const startDate = day(0);

  await fixture.prepare();

  const expected = assetLine("/_next/static/current.js", "current") + assetLine(returning, "new content") +
    assetLine(recent, "recent", recentDate);
  const publishedList = await fixture.readOutput(listPath);
  assert.ok([startDate, day(0)].some((date) => publishedList === expected + assetLine(retired, "retired", date)));
  assert.equal(await fixture.readOutput(retired), "retired");
  assert.equal(await fixture.readOutput(recent), "recent");
  assert.equal(await fixture.readOutput(returning), "new content");
  await assert.rejects(fixture.readOutput(expired), { code: "ENOENT" });
  assert.deepEqual(requests.sort(), [listPath, recent, retired].sort());
  assert.equal(await fixture.readSourceList(), fixture.list);
});

test("an old asset with corrupt bytes is retried and skipped", async (t) => {
  const corrupt = "/_next/static/corrupt.js";
  let attempts = 0;
  const fixture = await setup(t, (request, response) => {
    if (request.url === listPath) return response.end(assetLine(corrupt, "expected"));
    attempts++;
    response.end("corrupt");
  });
  const { stderr } = await fixture.prepare();
  assert.match(stderr, /Skipping old asset.*corrupt\.js: SHA-256 mismatch/);
  assert.equal(attempts, 3);
  assert.equal(await fixture.readOutput(listPath), fixture.list);
  await assert.rejects(fixture.readOutput(corrupt), { code: "ENOENT" });
});

test("a host asset list returning HTTP 500 fails preparation after three tries", async (t) => {
  let attempts = 0;
  const fixture = await setup(t, (_request, response) => {
    attempts++;
    response.writeHead(500).end();
  });
  await assert.rejects(fixture.prepare(), { code: 1, stderr: /Could not download .*asset-list\.txt: HTTP 500/ });
  assert.equal(attempts, 3);
  await assert.rejects(fixture.readOutput(listPath), { code: "ENOENT" });
});

test("a host asset list pointing outside /_next/static/ is refused", async (t) => {
  const requests = [];
  const fixture = await setup(t, (request, response) => {
    requests.push(request.url);
    response.end(assetLine("/_next/outside.js", "outside"));
  });
  await assert.rejects(fixture.prepare(), { code: 1, stderr: /Invalid host asset list line 1/ });
  assert.deepEqual(requests, [listPath]);
});

const paths = ["app.js", "style.css", "font.woff2", "a.mjs", "b.mjs"].map((name) => `/_next/static/${name}`);
const list = Buffer.from(paths.map((path) => assetLine(path, "asset")).join(""));
const assetHeaders = {
  "access-control-allow-origin": "*",
  "cache-control": "public, max-age=31536000, immutable",
  "content-type": "text/javascript; charset=utf-8",
};

test("waits for an exact list match before checking current assets", async (t) => {
  let listRequests = 0;
  const checked = [];
  const origin = await serve(t, (request, response) => {
    if (request.url === listPath) {
      return response.end(++listRequests === 1 ? list.subarray(0, -1) : list);
    }
    checked.push(request.url);
    response.writeHead(200, assetHeaders).end("asset");
  });
  await waitForStaticSite(origin, list, paths, { timeoutMs: 2000, pollMs: 10 });
  assert.equal(listRequests, 2);
  assert.deepEqual(checked, paths);
});

test("fails verification when a module is served as HTML", async (t) => {
  let listRequests = 0;
  const origin = await serve(t, (request, response) => {
    // Later tries are still waiting when the time runs out. The error must keep the real reason.
    if (request.url === listPath) return void setTimeout(() => response.end(list), listRequests++ ? 500 : 0);
    const type = request.url.endsWith("b.mjs") ? "text/html" : assetHeaders["content-type"];
    response.writeHead(200, { ...assetHeaders, "content-type": type }).end("asset");
  });
  await assert.rejects(
    waitForStaticSite(origin, list, paths, { timeoutMs: 200, pollMs: 10 }),
    /b\.mjs: expected a JavaScript content type/,
  );
});

test("retries an asset that is not live yet when the list is", async (t) => {
  let cssRequests = 0;
  const origin = await serve(t, (request, response) => {
    if (request.url === listPath) return response.end(list);
    if (request.url.endsWith("style.css") && ++cssRequests === 1) return response.writeHead(404).end();
    response.writeHead(200, assetHeaders).end("asset");
  });
  await waitForStaticSite(origin, list, paths, { timeoutMs: 2000, pollMs: 10 });
  assert.equal(cssRequests, 2);
});
