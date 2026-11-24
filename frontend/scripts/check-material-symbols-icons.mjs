import fs from "node:fs";
import path from "node:path";

const root = path.resolve("src");
const allowFile = path.join(root, "styles/material-symbols-icons.txt");
const allowed = new Set(
  fs
    .readFileSync(allowFile, "utf8")
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter((line) => line && !line.startsWith("#")),
);

const used = new Set();
const patterns = [
  /material-symbols-outlined[^>]*>\s*([A-Za-z0-9_]+)\s*</g,
  /<Icon\s+name=["']([^"']+)["']/g,
  /(?:^|[\s,{])icon\s*:\s*["']([^"']+)["']/g,
  /icon\s*=\s*["']([^"']+)["']/g,
];

function walk(dir) {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const file = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      walk(file);
      continue;
    }
    if (!/\.(ts|tsx)$/.test(entry.name)) continue;
    const text = fs.readFileSync(file, "utf8");
    for (const pattern of patterns) {
      for (const match of text.matchAll(pattern)) {
        const name = match[1];
        if (name && name !== "logo") used.add(name);
      }
    }
    for (const block of text.matchAll(/material-symbols-outlined[^>]*>\s*\{([^}]*)\}/g)) {
      for (const literal of block[1].matchAll(/["']([a-z][a-z0-9_]+)["']/g)) {
        if (literal[1] !== "logo") used.add(literal[1]);
      }
    }
  }
}

walk(root);
const missing = [...used].filter((name) => !allowed.has(name)).sort();
const unused = [...allowed].filter((name) => !used.has(name)).sort();

console.log(`Icon đang dùng: ${used.size}`);
console.log(`Icon trong subset: ${allowed.size}`);
if (missing.length) {
  console.error("Thiếu trong subset:", missing.join(", "));
  process.exitCode = 1;
}
if (unused.length) console.log("Có trong subset nhưng chưa dùng:", unused.join(", "));
if (!missing.length) console.log("Tất cả icon đang dùng đều có trong subset.");
