import { readFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { runInNewContext } from "node:vm";
import { gzipSync } from "node:zlib";

const buildDir = process.argv[2] ?? fileURLToPath(new URL("../.next/", import.meta.url));
const read = (path) => readFileSync(join(buildDir, path), "utf8");
const build = JSON.parse(read("build-manifest.json"));
const paths = JSON.parse(read("app-path-routes-manifest.json"));
const routes = ["/", "/jobs", "/internships", "/opportunity/[slug]", "/research", "/calendar"];

function firstLoad(route) {
  const [entry] = Object.entries(paths).find(([entry, path]) => path === route && entry.endsWith("/page"));
  const context = {};
  runInNewContext(read(`server/app${entry}_client-reference-manifest.js`), context);
  const reference = context.__RSC_MANIFEST[entry];
  // Entry chunks cover the initial route tree (including the layout, error and
  // loading boundaries) even when Next hasn't generated an HTML file yet.
  const files = new Set([
    ...build.rootMainFiles,
    ...Object.values(reference.entryJSFiles).flat(),
  ]);

  // Prerendered HTML can also preload chunks for rendered dynamic components.
  const htmlPath = `server/app${route === "/" ? "/index" : route}.html`;
  try {
    for (const [tag] of read(htmlPath).matchAll(/<(?:script|link)\b[^>]*>/g)) {
      if (/\bnomodule\b/i.test(tag)) continue;
      const asset = tag.match(/\s(?:src|href)="(?:(?:https?:)?\/\/[^/"?#]+)?\/_next\/([^"?]+\.js)(?:\?[^" ]*)?"/);
      if (asset) files.add(asset[1]);
    }
  } catch (error) {
    if (error.code !== "ENOENT") throw error;
  }

  let raw = 0;
  let gzip = 0;
  const chunks = [...files].filter((file) => file.endsWith(".js"));
  for (const file of chunks) {
    const content = readFileSync(join(buildDir, file));
    raw += content.length;
    gzip += gzipSync(content).length;
  }
  return { route, chunks: chunks.length, raw, gzip };
}

console.log("Initial local JS in bytes (modern browser, gzip per file)");
console.table(routes.map(firstLoad));
