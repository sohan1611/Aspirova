// Copies the live site's static files into this site, because Render's edge caches
// files it hosts but not files it rewrites to another origin. Anything missing here
// still works: the rewrite in render.yaml pulls it through from www.
import { mkdir, readFile, writeFile } from "node:fs/promises";
import { dirname, join } from "node:path";

const SITE = "https://www.aspirova.org";
const OUT = "public";

const list = await readFile("asset-list.txt", "utf8");
const paths = [...new Set(list.split(/\s+/).filter(Boolean))];
if (!paths.length) throw new Error("The asset list is empty");

async function copy(path) {
  if (!/^\/_next\/static\/[\w.~/-]+$/.test(path) || path.includes("..")) throw new Error(`Unexpected path ${path}`);
  const response = await fetch(SITE + path, { redirect: "error" });
  if (!response.ok) throw new Error(`${path} returned ${response.status}`);
  const file = join(OUT, path);
  await mkdir(dirname(file), { recursive: true });
  const body = Buffer.from(await response.arrayBuffer());
  await writeFile(file, body);
  return body.length;
}

const sizes = [];
const queue = [...paths];
await Promise.all(Array.from({ length: 8 }, async () => {
  for (let path; (path = queue.shift()); ) sizes.push(await copy(path));
}));
console.log(`Copied ${sizes.length} files, ${sizes.reduce((sum, size) => sum + size, 0)} bytes`);
