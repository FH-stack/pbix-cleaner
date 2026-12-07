// Builds the web version of pbicleaner into webapp/dist (static files only, ready for Vercel).
//   npm install && npm run build      (node >= 20, no other dependency than the pyodide package)
// The local application (src/pbicleaner/web, "Lancer pbicleaner.bat") is only read, never modified.
import fs from "node:fs";
import path from "node:path";
import zlib from "node:zlib";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const repo = path.resolve(here, "..");
const dist = path.join(here, "dist");
const require = createRequire(import.meta.url);

fs.rmSync(dist, { recursive: true, force: true });
fs.mkdirSync(path.join(dist, "pyodide"), { recursive: true });

// 1. interface: the local index.html, with its start-up block swapped for the web bridge
let html = fs.readFileSync(path.join(repo, "src/pbicleaner/web/static/index.html"), "utf8");
const init = /\(async function init\(\)\{[\s\S]*?\}\)\(\);\s*(?=<\/script>)/;
if (!init.test(html)) throw new Error("index.html: bloc init() introuvable, adapter webapp/build.mjs");
html = html.replace(init, "");
html = html.replace("</body>", `<script src="bridge.js"></script>\n</body>`);
html = html.replace(/<title>[^<]*<\/title>/, "<title>pbicleaner · audit de modèles Power BI en ligne</title>");
html = html.replace("<head>", `<head>\n<meta name="description" content="Audit de modèles Power BI dans le navigateur : objets inutilisés, visuels cassés, dépendances. Les fichiers ne quittent pas l'ordinateur.">`);
fs.writeFileSync(path.join(dist, "index.html"), html);
for (const f of ["bridge.js", "worker.mjs"]) fs.copyFileSync(path.join(here, f), path.join(dist, f));

// 2. Python runtime (Pyodide), served from the same site: no third-party CDN
const pyo = path.dirname(require.resolve("pyodide/package.json"));
for (const f of ["pyodide.mjs", "pyodide.asm.mjs", "pyodide.asm.wasm", "python_stdlib.zip", "pyodide-lock.json"])
  fs.copyFileSync(path.join(pyo, f), path.join(dist, "pyodide", f));

// 3. the pbicleaner package + the web routes, as one zip unpacked by the worker
const entries = [];
function add(abs, arc) { entries.push({ name: arc, data: fs.readFileSync(abs) }); }
(function walk(dir, arc) {
  for (const e of fs.readdirSync(dir, { withFileTypes: true }).sort((a, b) => a.name.localeCompare(b.name))) {
    if (e.name === "__pycache__" || (arc === "pbicleaner/web" && e.name === "static")) continue;
    const abs = path.join(dir, e.name), a = `${arc}/${e.name}`;
    if (e.isDirectory()) walk(abs, a); else if (/\.(py|html)$/.test(e.name)) add(abs, a);
  }
})(path.join(repo, "src/pbicleaner"), "pbicleaner");
add(path.join(here, "pbicleaner_web.py"), "pbicleaner_web.py");
fs.writeFileSync(path.join(dist, "pbicleaner.zip"), makeZip(entries));

console.log(`webapp/dist prêt : ${entries.length} fichiers Python, Pyodide ${require("pyodide/package.json").version}`);

// --- minimal zip writer (deflate) ------------------------------------------------
function crc32(buf) {
  let c, crc = 0xffffffff;
  for (let n = 0; n < buf.length; n++) {
    c = (crc ^ buf[n]) & 0xff;
    for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    crc = (crc >>> 8) ^ c;
  }
  return (crc ^ 0xffffffff) >>> 0;
}
function makeZip(files) {
  const parts = [], central = [];
  let offset = 0;
  for (const f of files) {
    const name = Buffer.from(f.name, "utf8"), comp = zlib.deflateRawSync(f.data), crc = crc32(f.data);
    const local = Buffer.alloc(30);
    local.writeUInt32LE(0x04034b50, 0); local.writeUInt16LE(20, 4); local.writeUInt16LE(0x0800, 6);
    local.writeUInt16LE(8, 8); local.writeUInt32LE(0, 10); local.writeUInt32LE(crc, 14);
    local.writeUInt32LE(comp.length, 18); local.writeUInt32LE(f.data.length, 22);
    local.writeUInt16LE(name.length, 26); local.writeUInt16LE(0, 28);
    parts.push(local, name, comp);
    const cen = Buffer.alloc(46);
    cen.writeUInt32LE(0x02014b50, 0); cen.writeUInt16LE(20, 4); cen.writeUInt16LE(20, 6); cen.writeUInt16LE(0x0800, 8);
    cen.writeUInt16LE(8, 10); cen.writeUInt32LE(0, 12); cen.writeUInt32LE(crc, 16);
    cen.writeUInt32LE(comp.length, 20); cen.writeUInt32LE(f.data.length, 24); cen.writeUInt16LE(name.length, 28);
    cen.writeUInt32LE(offset, 42);
    central.push(cen, name);
    offset += 30 + name.length + comp.length;
  }
  const cdir = Buffer.concat(central), end = Buffer.alloc(22);
  end.writeUInt32LE(0x06054b50, 0); end.writeUInt16LE(files.length, 8); end.writeUInt16LE(files.length, 10);
  end.writeUInt32LE(cdir.length, 12); end.writeUInt32LE(offset, 16);
  return Buffer.concat([...parts, cdir, end]);
}
