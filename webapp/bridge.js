/* pbicleaner web — adapts the local interface (index.html, unchanged) to the browser-only version.
 * Loaded right after the interface's own script, it replaces the few functions that talked to the
 * local Python server: calls now go to Python running in a Web Worker (Pyodide). Files are read
 * from the user's disk into the worker's memory and never leave the browser. */
"use strict";

const WEB = { worker: null, seq: 0, pending: new Map(), engine: "loading", engineError: "", modified: false };
const MAX_WARN = 300 * 1024 * 1024; // above this, a .pbix may not fit in the browser's memory

function startEngine(){
  WEB.worker = new Worker("worker.mjs", { type: "module" });
  WEB.worker.onmessage = ev => {
    const p = WEB.pending.get(ev.data.id); if(!p) return;
    WEB.pending.delete(ev.data.id); p(ev.data);
  };
  WEB.worker.onerror = ev => { WEB.engine = "error"; WEB.engineError = ev.message || "erreur inconnue"; if(!S.data) render(); };
  call({ type: "ping" }).then(r => {
    WEB.engine = r.error ? "error" : "ready"; WEB.engineError = r.error || "";
    if(!S.data) render();
  });
}
function call(msg, transfer){
  const id = ++WEB.seq;
  return new Promise(res => { WEB.pending.set(id, res); WEB.worker.postMessage({ id, ...msg }, transfer || []); });
}
function saveBlob(bytes, name, mime){
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([bytes], { type: mime || "application/octet-stream" }));
  a.download = name; document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 30000);
}

/* ---------- same signature as the local server call ---------- */
async function api(route, body){
  const r = await call({ type: "api", route, body: body || {} });
  if(r.error) throw new Error(r.error);
  if(r.file){ saveBlob(r.file.bytes, r.file.name, r.file.mime); return { downloaded: r.file.name }; }
  const j = r.result;
  if(j && j.error) throw new Error(j.error);
  if(route === "/api/execute" && j && !j.rolled_back && j.validation?.ok !== false) WEB.modified = true;
  if(route === "/api/folders/apply" && j && !j.rolled_back) WEB.modified = true;
  if(route === "/api/restore") WEB.modified = true;
  if(route === "/api/clear-data" && j){
    if(j.pbit) await api("/api/file", { file: j.pbit });
    else WEB.modified = true;
  }
  return j;
}

async function exportFile(fmt){
  loading(true, fmt==="xlsx" ? "Création du classeur Excel…" : "Création du rapport HTML…");
  try{
    await api("/api/export", { path: S.data.path, reports: reportsOf(), format: fmt });
    toast2(fmt==="xlsx" ? "Classeur Excel téléchargé." : "Rapport HTML téléchargé (s'ouvre dans n'importe quel navigateur).");
  }catch(e){ toast(e.message); } finally{ loading(false); }
}
async function downloadProject(){
  loading(true, "Préparation du projet optimisé…");
  try{ await api("/api/download", { path: S.data.path }); toast2("Projet optimisé téléchargé (.zip). Décompresse-le puis ouvre le .pbip dans Power BI Desktop."); }
  catch(e){ toast(e.message); } finally{ loading(false); }
}

/* ---------- opening files ---------- */
function pick(mode){
  const inp = document.createElement("input");
  inp.type = "file";
  if(mode === "folder"){ inp.webkitdirectory = true; inp.multiple = true; }
  else inp.accept = ".pbix,.pbit,.vpax,.bim,.zip";
  inp.onchange = () => {
    const list = [...inp.files];
    if(!list.length) return;
    const files = list.map(f => ({ file: f, path: f.webkitRelativePath || f.name }));
    openFiles(files, mode === "folder" ? (list[0].webkitRelativePath || "").split("/")[0] || "dossier" : list[0].name);
  };
  inp.click();
}
async function openFiles(files, display){
  if(WEB.engine === "error"){ toast("Le moteur d'analyse n'a pas pu se charger : " + WEB.engineError); return; }
  files = files.filter(f => !/(^|\/)(\.git|node_modules|_pbicleaner_backups)(\/|$)/.test(f.path));
  if(!files.length){ toast("Aucun fichier à analyser."); return; }
  const total = files.reduce((a, f) => a + f.file.size, 0);
  const pbix = files.find(f => /\.pbix$/i.test(f.path));
  if(pbix && pbix.file.size > 30*1024*1024 && total <= MAX_WARN)
    toast(`Le modèle d'un .pbix de ${fmtSize(pbix.file.size)} est décompressé dans le navigateur : compte environ une minute par 100 Mo. Un .pbit s'analyse instantanément.`);
  if(total > MAX_WARN) toast(`Fichier volumineux (${fmtSize(total)}) : l'analyse peut être longue ou dépasser la mémoire du navigateur. Un .pbit ou un .vpax est bien plus léger.`);
  loading(true, WEB.engine === "ready" ? "Lecture des fichiers…" : "Chargement du moteur d'analyse (une seule fois, ~15 Mo)…");
  try{
    const payload = [];
    for(const f of files) payload.push({ path: f.path, data: await f.file.arrayBuffer() });
    const r = await call({ type: "load", files: payload, display }, payload.map(p => p.data));
    if(r.error) throw new Error(r.error);
    const res = r.result || r;
    if(res.error) throw new Error(res.error);
    WEB.modified = false;
    loading(false);
    S.view = "overview";
    await analyze(res.path, []);
  }catch(e){ loading(false); toast(e.message); }
}
async function filesFromDrop(dt){
  const items = [...(dt.items || [])].map(i => i.webkitGetAsEntry && i.webkitGetAsEntry()).filter(Boolean);
  if(!items.length) return { files: [...dt.files].map(f => ({ file: f, path: f.name })), display: dt.files[0]?.name || "" };
  const out = [];
  async function walk(entry, prefix){
    if(entry.isFile){
      const f = await new Promise((res, rej) => entry.file(res, rej));
      out.push({ file: f, path: prefix + f.name });
    }else if(entry.isDirectory){
      const reader = entry.createReader();
      let batch;
      do{
        batch = await new Promise((res, rej) => reader.readEntries(res, rej));
        for(const e of batch) await walk(e, prefix + entry.name + "/");
      }while(batch.length);
    }
  }
  for(const e of items) await walk(e, "");
  return { files: out, display: items[0].name };
}
function bindDrop(){
  let depth = 0;
  const zone = () => $(".drop");
  document.addEventListener("dragenter", e => { e.preventDefault(); depth++; zone()?.classList.add("over"); document.body.classList.add("dragging"); });
  document.addEventListener("dragleave", e => { if(--depth <= 0){ depth = 0; zone()?.classList.remove("over"); document.body.classList.remove("dragging"); } });
  document.addEventListener("dragover", e => e.preventDefault());
  document.addEventListener("drop", async e => {
    e.preventDefault(); depth = 0; zone()?.classList.remove("over"); document.body.classList.remove("dragging");
    try{ const { files, display } = await filesFromDrop(e.dataTransfer); openFiles(files, display); }
    catch(err){ toast("Impossible de lire ce qui a été déposé : " + err.message); }
  });
}

/* ---------- functions that only make sense locally ---------- */
async function pickReport(){ toast("Dans la version web, dépose un .zip contenant le modèle et tous ses rapports."); }
async function loadDesktop(){ S.desktop = { available: false, instances: [] }; }
function desktopCard(){ return ""; }
async function goHome(){ S.data = null; render(); }

/* ---------- small text adaptations around the shared interface ---------- */
const _topbar = topbar;
topbar = function(navHtml){
  let h = _topbar(navHtml);
  h = h.replace("Audit et optimisation de modèles Power BI, sur ton poste", "Audit de modèles Power BI, directement dans ton navigateur");
  if(S.data){
    h = h.replace(`title="${esc(S.data.path)}"`, `title="${esc(S.data.display || "")}"`)
         .replace(`>${esc(S.data.path)}<`, `>${esc(S.data.display || S.data.path.split("/").pop())}<`);
    if(WEB.modified) h = h.replace(`<button class="btn primary" onclick="goHome()">`,
      `<button class="btn accent" onclick="downloadProject()" title="Télécharger le projet avec les modifications">${ic("download")}<span class="lbl">Télécharger le projet</span></button><button class="btn primary" onclick="goHome()">`);
  }
  return h;
};
const _modal = modal;
modal = function(html){
  html = html
    .replace(/<li>\s*<b>Ferme le projet dans Power BI Desktop<\/b>[^<]*(<[^l][^>]*>[^<]*)*?<\/li>/g,
      `<li>Les changements sont faits sur une <b>copie en mémoire</b> : ton fichier d'origine n'est jamais modifié. Tu télécharges ensuite le projet optimisé.</li>`)
    .replace(/Ferme Power BI Desktop avant de continuer\./g, "");
  return _modal(html);
};
const hideWork = h => h.replace(/>\/work\/s\d+\//g, ">");  // in-memory paths are meaningless to the user
const _backupsView = backupsView;
backupsView = function(){
  return hideWork(_backupsView().replace("à côté du projet, dans le dossier", "dans la mémoire de ce navigateur (perdues à la fermeture de l'onglet), dossier"));
};
const _dataView = dataView;
dataView = function(){ return hideWork(_dataView()); };
const _optimize = optimize;
optimize = function(){
  const h = _optimize();
  if(S.data?.cleanup_supported) return h;
  return h.replace(/<div class="banner warn">[\s\S]*?<\/div>/, `<div class="banner warn"><div>En ligne, l'optimisation est possible sur un projet <b>.pbip</b> (format TMDL) : dépose son dossier ou un .zip de ce dossier, puis télécharge le projet nettoyé. Pour ce fichier : dans Power BI Desktop, Fichier › Enregistrer sous › « Projet Power BI (*.pbip) », avec l'option de préversion « Stocker le modèle sémantique au format TMDL ». Tu peux aussi utiliser la version locale de pbicleaner, qui sait modifier un .pbix ouvert dans Power BI Desktop.</div></div>`);
};
const _resultPanel = resultPanel;
resultPanel = function(r){
  let h = hideWork(_resultPanel(r));
  if(WEB.modified && !S.data?.live) h += `<div class="card mb"><div class="row"><div style="flex:1"><b>Récupère ton projet optimisé</b><div class="muted" style="font-size:13px">Un .zip avec le .pbip et ses dossiers, à décompresser puis à ouvrir dans Power BI Desktop.</div></div>
    <button class="btn accent" onclick="downloadProject()">${ic("download")}Télécharger le projet</button></div></div>`;
  return h;
};

/* ---------- home page ---------- */
function home(){
  const eng = WEB.engine === "ready" ? `<span class="badge ok">Moteur prêt</span>`
    : WEB.engine === "error" ? `<span class="badge err" title="${esc(WEB.engineError)}">Moteur indisponible</span>`
    : `<span class="badge"><span class="spinner" style="width:11px;height:11px;border-width:2px;display:inline-block;vertical-align:-1px;margin-right:6px"></span>Chargement du moteur…</span>`;
  const formats = [
    ["pbip","Projet .pbip (dossier ou .zip)","Analyse complète et optimisation. Tu télécharges ensuite le projet nettoyé.",["Analyse","Suppression","Masquage","Power Query"]],
    ["pbix","Fichier .pbix","Modèle lu directement dans le fichier, en lecture seule. Copie .pbit sans données.",["Analyse","Tailles","Copie .pbit"]],
    ["pbit","Modèle .pbit","Analyse complète (modèle + rapport). Fichier léger, idéal en ligne.",["Analyse"]],
    ["vpax","Export .vpax","Fichier de DAX Studio ou Bravo : modèle et tailles mémoire.",["Analyse","Tailles"]],
  ];
  return `<div class="home">
    ${WEB.engine === "error" ? `<div class="banner err mb">${ic("alert")}<div>Le moteur d'analyse n'a pas pu se charger (${esc(WEB.engineError)}). Recharge la page ; si le problème continue, essaie un autre navigateur récent (Chrome, Edge, Firefox).</div></div>` : ""}
    <div class="home-hero">
      <h1>Ce qui sert, ce qui traîne.<span class="second">Ton modèle Power BI, au propre.</span></h1>
      <p class="sub">Mesures, colonnes et tables inutilisées, visuels cassés, dépendances, tailles mémoire. L'analyse se fait dans ton navigateur : ton fichier n'est envoyé nulle part.</p>
    </div>
    <div class="grid home-grid">
      <div class="card">
        <div class="drop">
          <div class="t">Dépose ton rapport Power BI ici</div><div class="muted" style="font-size:13px;margin-bottom:18px">.pbix · .pbit · .vpax · dossier de projet .pbip ou son .zip</div>
          <div class="row" style="justify-content:center">
            <button class="btn accent lg" onclick="pick('file')">Choisir un fichier<span class="go">${ic("arrow")}</span></button>
            <button class="btn lg" onclick="pick('folder')">${ic("folder")}Choisir un dossier .pbip</button>
          </div>
          <div style="margin-top:16px">${eng}</div>
        </div>
      </div>
      <div class="card" style="align-self:start">
        <h2>Tes fichiers restent chez toi</h2>
        <ul class="muted" style="padding-left:18px;line-height:1.7;margin:0;font-size:13.5px">
          <li>Le fichier est lu <b>par ton navigateur</b>, sur ton ordinateur.</li>
          <li><b>Aucun envoi</b> vers un serveur, aucune copie conservée.</li>
          <li>Fermer l'onglet efface tout.</li>
          <li>Ton fichier d'origine n'est <b>jamais modifié</b> : les optimisations se font sur une copie que tu télécharges.</li>
        </ul>
        <p class="muted" style="font-size:12.5px;margin-top:14px">Pour lire un .pbix ouvert dans Power BI Desktop ou le modifier directement, utilise la version locale de pbicleaner.</p>
      </div>
    </div>
    <div class="section-h"><h2>Comment ça marche</h2></div>
    <div class="grid steps">
      <div class="card step"><div class="num">01</div><b>Déposer</b><p class="muted">Glisse un .pbix, un .pbit, un .vpax ou ton dossier .pbip sur cette page.</p></div>
      <div class="card step"><div class="num">02</div><b>Comprendre</b><p class="muted">Score de santé, objets inutilisés, visuels cassés, et pour chaque objet <i>pourquoi</i> il est conservé.</p></div>
      <div class="card step"><div class="num">03</div><b>Optimiser</b><p class="muted">Pour un .pbip : coche, prévisualise, applique, puis télécharge le projet nettoyé.</p></div>
      <div class="card step"><div class="num">04</div><b>Partager</b><p class="muted">Exporte un rapport HTML interactif ou un classeur Excel pour ton équipe.</p></div>
    </div>
    <div class="section-h"><h2>Formats pris en charge</h2></div>
    <div class="grid formats">${formats.map(([e,t,d,caps])=>`<div class="card fmt"><div class="row" style="gap:10px;flex-wrap:nowrap"><span class="file-ico ${e}">${e}</span><b>${t}</b></div>
      <p class="muted">${d}</p><div class="chips">${caps.map(c=>`<span class="badge">${c}</span>`).join("")}</div></div>`).join("")}</div>
    <p class="muted" style="margin-top:26px;font-size:12.5px">Astuce : un .pbix contient souvent beaucoup de données. Pour une analyse rapide, exporte-le en .pbit (Fichier › Exporter › Modèle Power BI) ou enregistre-le en .pbip (Fichier › Enregistrer sous).</p>
  </div>`;
}

(function initWeb(){
  const st = document.createElement("style");
  st.textContent = `.drop.over{outline:2px dashed var(--accent,#ee6a2c);outline-offset:6px;background:color-mix(in srgb,var(--accent,#ee6a2c) 6%,transparent)}`;
  document.head.appendChild(st);
  initTheme();
  S.state = { recent: [], dialogs: true, windows: false, web: true };
  S.desktop = { available: false, instances: [] };
  bindDrop();
  startEngine();
  render();
})();
