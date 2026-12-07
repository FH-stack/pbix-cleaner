// pbicleaner web: runs Python (Pyodide) in a background thread so the page stays responsive.
// The files the user picks only live in this worker's memory: nothing is uploaded anywhere.
import { loadPyodide } from "./pyodide/pyodide.mjs";

let api = null;
const ready = (async () => {
  const base = new URL("./", import.meta.url);
  const py = await loadPyodide({ indexURL: new URL("pyodide/", base).href });
  const code = await (await fetch(new URL("pbicleaner.zip", base))).arrayBuffer();
  py.unpackArchive(new Uint8Array(code), "zip", { extractDir: "/lib/pbicleaner" });
  py.runPython(`import sys; sys.path.insert(0, "/lib/pbicleaner")`);
  api = py.pyimport("pbicleaner_web");
  return py;
})();

function reply(id, data, transfer) { postMessage({ id, ...data }, transfer || []); }

onmessage = async (ev) => {
  const { id, type } = ev.data;
  let py;
  try { py = await ready; }
  catch (e) { reply(id, { error: "Le moteur d'analyse n'a pas pu se charger : " + (e.message || e) }); return; }
  try {
    if (type === "ping") { reply(id, { ok: true }); return; }
    if (type === "load") {
      // ev.data.files = [{path: "Dossier/sous/x.tmdl", data: ArrayBuffer}]
      const root = api.new_session();
      for (const f of ev.data.files) {
        const rel = f.path.replace(/\\/g, "/").replace(/^\/+/, "");
        if (rel.split("/").some(p => p === ".." || p === "")) throw new Error("Nom de fichier refusé : " + f.path);
        const full = root + "/" + rel;
        py.FS.mkdirTree(full.slice(0, full.lastIndexOf("/")));
        py.FS.writeFile(full, new Uint8Array(f.data));
        f.data = null;
      }
      const out = JSON.parse(api.handle("/api/_prepare", JSON.stringify({ display: ev.data.display })));
      reply(id, out);
      return;
    }
    // type === "api"
    const out = JSON.parse(api.handle(ev.data.route, JSON.stringify(ev.data.body ?? {})));
    if (out && out.__file__) {
      const bytes = py.FS.readFile(out.__file__);
      reply(id, { file: { name: out.name, mime: out.mime, bytes: bytes.buffer } }, [bytes.buffer]);
      return;
    }
    reply(id, { result: out });
  } catch (e) {
    reply(id, { error: String(e.message || e) });
  }
};
