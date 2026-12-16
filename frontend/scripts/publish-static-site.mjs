import { execFile } from "node:child_process";
import { createHash } from "node:crypto";
import { copyFile, cp, mkdir, mkdtemp, readFile, readdir, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { dirname, join, posix, resolve } from "node:path";
import { setTimeout as delay } from "node:timers/promises";
import { fileURLToPath, pathToFileURL } from "node:url";
import { promisify } from "node:util";
import { parseStaticAssetOrigin } from "../lib/staticAssetOrigin.ts";

const staticPath = "/_next/static";
const listPath = `${staticPath}/asset-list.txt`;
const requestTimeout = 15_000;
const daysToKeep = 30;
const wrangler = fileURLToPath(new URL("../node_modules/wrangler/bin/wrangler.js", import.meta.url));

function parseList(body, label, allowDates = false) {
  const lines = body.toString("utf8").split("\n");
  if (lines.at(-1) === "") lines.pop();
  if (!lines.length) throw new Error(`${label} asset list is empty`);

  const assets = new Map();
  for (const [index, line] of lines.entries()) {
    const invalid = () => new Error(`Invalid ${label} asset list line ${index + 1}`);
    const match = /^([a-f0-9]{64})  (\/_next\/static\/[\w.~/-]+)(?:  (\d{4}-\d{2}-\d{2}))?$/.exec(line);
    if (match?.[0] !== line) throw invalid();
    const [, hash, path, date] = match;
    if (path.includes("..") || path === listPath || path.endsWith("/") || posix.normalize(path) !== path) {
      throw invalid();
    }
    if (date) {
      const day = new Date(date);
      if (!allowDates || Number.isNaN(day.getTime()) || day.toISOString().slice(0, 10) !== date) throw invalid();
    }
    if (assets.has(path)) throw new Error(`Duplicate ${label} asset path ${path}`);
    assets.set(path, { hash, path, date });
  }
  return assets;
}

function request(origin, path, timeout = requestTimeout) {
  return fetch(`${origin}${path}`, { redirect: "error", signal: AbortSignal.timeout(timeout) });
}

async function readAsset(origin, path, { allowMissing = false, timeout } = {}) {
  const response = await request(origin, path, timeout);
  if (response.status === 200) return Buffer.from(await response.arrayBuffer());
  await response.body?.cancel();
  if (allowMissing && response.status === 404) return null;
  throw new Error(`HTTP ${response.status}`);
}

async function download(origin, path, { hash, allowMissing } = {}) {
  for (let attempt = 1; ; attempt++) {
    try {
      const body = await readAsset(origin, path, { allowMissing });
      if (hash && createHash("sha256").update(body).digest("hex") !== hash) throw new Error("SHA-256 mismatch");
      return body;
    } catch (error) {
      if (attempt === 3) throw new Error(`Could not download ${path}: ${error.message}`);
      await delay(2000);
    }
  }
}

async function prepareStaticSite(origin, source, output) {
  const current = parseList(await readFile(join(source, listPath)), "build");
  const previousList = await download(origin, listPath, { allowMissing: true });
  const previous = previousList ? parseList(previousList, "host", true) : new Map();

  await cp(join(source, staticPath), join(output, staticPath), { recursive: true });
  await copyFile(join(source, "_headers"), join(output, "_headers"));
  await writeFile(join(output, "404.html"), `<!doctype html>
<meta charset="utf-8">
<title>File not found</title>
<p>File not found. <a href="https://www.aspirova.org">Go to Aspirova</a>.</p>
`);

  const today = new Date().toISOString().slice(0, 10);
  const cutoff = new Date(Date.parse(today) - daysToKeep * 86_400_000).toISOString().slice(0, 10);
  const pending = previous.values();
  const carried = new Map();
  await Promise.all(Array.from({ length: 8 }, async () => {
    for (const { path, hash, date = today } of pending) {
      if (current.has(path) || date < cutoff) continue;
      let body;
      try {
        body = await download(origin, path, { hash });
      } catch (error) {
        console.warn(`Skipping old asset. ${error.message}`);
        continue;
      }
      const file = join(output, path);
      await mkdir(dirname(file), { recursive: true });
      await writeFile(file, body);
      carried.set(path, `${hash}  ${path}  ${date}`);
    }
  }));

  const paths = [...current.keys()].sort();
  const lines = paths.map((path) => `${current.get(path).hash}  ${path}`);
  for (const path of [...carried.keys()].sort()) lines.push(carried.get(path));
  const list = Buffer.from(`${lines.join("\n")}\n`);
  await writeFile(join(output, listPath), list);
  console.log(`Prepared ${current.size} current assets and ${carried.size} older assets`);
  return { list, paths };
}

async function checkAsset(origin, path) {
  try {
    const response = await request(origin, path);
    await response.body?.cancel();
    if (response.status !== 200) throw new Error(`HTTP ${response.status}`);
    if (response.headers.get("access-control-allow-origin") !== "*") {
      throw new Error("expected Access-Control-Allow-Origin: *");
    }
    const cache = response.headers.get("cache-control") ?? "";
    if (!cache.split(",").some((value) => value.trim().toLowerCase() === "immutable")) {
      throw new Error("expected immutable caching");
    }
    const type = response.headers.get("content-type") ?? "";
    if (/\.m?js$/.test(path) && !/^(?:text|application)\/(?:x-)?(?:java|ecma)script(?:\s*;|$)/i.test(type)) {
      throw new Error("expected a JavaScript content type");
    }
  } catch (error) {
    throw new Error(`Pages asset check failed for ${path}: ${error.message}`);
  }
}

export async function waitForStaticSite(origin, list, paths, { timeoutMs = 180_000, pollMs = 2000 } = {}) {
  const js = paths.find((path) => path.endsWith(".js"));
  const css = paths.find((path) => path.endsWith(".css"));
  const font = paths.find((path) => path.endsWith(".woff2"));
  if (!js || !css) throw new Error("The build asset list must include a .js and a .css file for verification");
  const checks = [js, css, font, ...paths.filter((path) => path.endsWith(".mjs"))].filter(Boolean);

  const deadline = performance.now() + timeoutMs;
  let remaining;
  let lastStatus;
  // A new upload may not reach every server at once, so retry the list and the file checks together.
  while ((remaining = Math.ceil(deadline - performance.now())) > 0) {
    try {
      const liveList = await readAsset(origin, listPath, { timeout: Math.min(requestTimeout, remaining) });
      if (!liveList.equals(list)) throw new Error("the served list differs from the upload");
      for (const path of checks) await checkAsset(origin, path);
      return;
    } catch (error) {
      lastStatus = error.message;
    }
    const pause = Math.min(pollMs, deadline - performance.now());
    if (pause > 0) await delay(pause);
  }
  throw new Error(`Pages did not serve the upload correctly within ${timeoutMs / 1000} seconds: ${lastStatus}`);
}

async function upload(output) {
  const args = ["pages", "deploy", ".", "--project-name", "aspirova-static", "--branch", "master", "--commit-dirty=true"];
  if (process.env.GITHUB_SHA) args.push("--commit-hash", process.env.GITHUB_SHA);
  try {
    // Wrangler prints the default deployment address. Only the custom domain is used here.
    await promisify(execFile)(process.execPath, [wrangler, ...args], { cwd: output });
  } catch (error) {
    // Wrangler's own message is the only clue to a failed upload.
    console.error(`${error.stdout ?? ""}${error.stderr ?? ""}`.trim());
    throw new Error(`Wrangler Pages upload failed (${error.code ?? error.signal ?? "unknown error"})`);
  }
}

async function main() {
  const args = process.argv.slice(2);
  const prepareOnly = args.length === 2 && args[0] === "--prepare-only" && Boolean(args[1]);
  if (args.length && !prepareOnly) throw new Error("Usage: node scripts/publish-static-site.mjs [--prepare-only <dir>]");
  const origin = parseStaticAssetOrigin(process.env.STATIC_ASSET_ORIGIN);
  if (!origin) throw new Error("STATIC_ASSET_ORIGIN is required");
  if (/(?:^|\.)pages\.dev\.?$/.test(new URL(origin).hostname)) {
    throw new Error("STATIC_ASSET_ORIGIN must use the custom Pages domain");
  }

  const source = resolve(process.env.STATIC_ASSETS_DIR ?? ".open-next/assets");
  const output = prepareOnly
    ? resolve(args[1])
    : await mkdtemp(join(resolve(process.env.RUNNER_TEMP || tmpdir()), "aspirova-pages-"));
  try {
    if (prepareOnly) {
      await mkdir(output, { recursive: true });
      if ((await readdir(output)).length) throw new Error("--prepare-only requires an empty output directory");
    }
    const { list, paths } = await prepareStaticSite(origin, source, output);
    if (prepareOnly) return;
    await upload(output);
    await waitForStaticSite(origin, list, paths);
    console.log("Pages is serving the new static files");
  } finally {
    if (!prepareOnly) await rm(output, { recursive: true, force: true });
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  try {
    await main();
  } catch (error) {
    console.error(error.message);
    process.exitCode = 1;
  }
}
