import { createHash } from "node:crypto";
import { readdir, readFile, writeFile } from "node:fs/promises";
import { join } from "node:path";

const root = join(process.argv[2] ?? ".open-next/assets", "_next", "static");
const listName = "asset-list.txt";
const paths = [];

async function collect(directory = "") {
  for (const entry of await readdir(join(root, directory), { withFileTypes: true })) {
    const path = directory + entry.name;
    if (entry.isDirectory()) await collect(`${path}/`);
    else if (entry.isFile() && path !== listName) paths.push(path);
  }
}

await collect();
if (!paths.length) throw new Error(`No static files in ${root}`);

let bytes = 0;
const lines = [];
for (const path of paths.sort()) {
  const body = await readFile(join(root, path));
  const hash = createHash("sha256").update(body).digest("hex");
  lines.push(`${hash}  /_next/static/${path}`);
  bytes += body.length;
}

await writeFile(join(root, listName), `${lines.join("\n")}\n`);
console.log(`Listed ${paths.length} static files, ${bytes} bytes`);
