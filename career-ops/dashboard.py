"""Single-page dashboard for `career_ops.py serve`.

Self-contained HTML, CSS and JavaScript with no external requests, so it works offline.
The page talks to the JSON API that career_ops.py serves:
  GET  /api/tracker                 tracker.json plus file availability and stack info
  GET  /api/job/<job_id>/<doc>      Markdown for application_pack, tailored_resume,
                                    cover_letter or interview_prep
  POST /api/status                  {"job_id", "status"} -> updates tracker and leaderboard
  POST /api/prep/<job_id>           starts interview prep in the background
  GET  /api/prep/<job_id>           prep progress: idle | running | done | error
  POST /api/fetch-ats               {"source", "board", "query", "limit"} -> saves jobs, analyzes in background
  POST /api/add-url                 {"url"} -> saves one job page, analyzes in background
  POST /api/add-text                {"text", "title", "company"} -> saves pasted text, analyzes in background
"""

DASHBOARD_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>career-ops dashboard</title>
<style>
  :root {
    --bg: #f5f6f8; --panel: #ffffff; --ink: #1c2024; --muted: #60646c; --line: #e3e5e8;
    --accent: #3a5bd9; --apply: #1f8a4c; --apply-bg: #e3f4ea; --stretch: #a86200; --stretch-bg: #fdf0dc;
    --skip: #b42318; --skip-bg: #fbe5e3; --bar: #14171a; --bar-ink: #e8eaed; --bar-muted: #9aa0a6;
    --warn: #8a5a00; --warn-bg: #fff4d6; --radius: 10px;
  }
  * { box-sizing: border-box; }
  body { margin: 0; font: 14px/1.5 -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
         background: var(--bg); color: var(--ink); }
  button, select, input { font: inherit; }

  /* Telemetry bar */
  .bar { background: var(--bar); color: var(--bar-ink); padding: 10px 20px; display: flex; flex-wrap: wrap;
         align-items: center; gap: 8px 28px; position: sticky; top: 0; z-index: 5; }
  .bar .brand { font-weight: 650; letter-spacing: .2px; }
  .bar .stack { color: var(--bar-muted); }
  .bar .stack b { color: var(--bar-ink); font-weight: 550; }
  .bar .proc { margin-left: 6px; padding: 1px 8px; border-radius: 10px; background: #2b3036; color: #cfe3ff; font-size: 12px; }
  .metric { display: flex; flex-direction: column; line-height: 1.2; }
  .metric .k { font-size: 11px; text-transform: uppercase; letter-spacing: .6px; color: var(--bar-muted); }
  .metric .v { font-variant-numeric: tabular-nums; font-weight: 600; }
  .cpu-gpu { display: flex; align-items: center; gap: 8px; }
  .cpu-gpu .track { width: 120px; height: 6px; border-radius: 3px; background: #2b3036; overflow: hidden; display: flex; }
  .cpu-gpu .cpu { background: #7fb2ff; } .cpu-gpu .gpu { background: #ff8a5c; }
  .bar .spacer { flex: 1; }
  .toggle { display: flex; align-items: center; gap: 8px; color: var(--bar-muted); cursor: pointer; user-select: none; }
  .toggle input { accent-color: #7fb2ff; width: 16px; height: 16px; }
  .live-dot { width: 8px; height: 8px; border-radius: 50%; background: #5c636b; }
  .live-dot.on { background: #4cd07d; box-shadow: 0 0 0 3px rgba(76, 208, 125, .2); }

  /* Layout */
  main { display: grid; grid-template-columns: minmax(330px, 400px) 1fr; gap: 16px; padding: 16px 20px; align-items: start; }
  @media (max-width: 900px) { main { grid-template-columns: 1fr; } }
  .panel { background: var(--panel); border: 1px solid var(--line); border-radius: var(--radius); }
  h2.section { font-size: 12px; text-transform: uppercase; letter-spacing: .7px; color: var(--muted); margin: 0 0 8px; }

  /* Job list */
  .list { display: flex; flex-direction: column; gap: 10px; }
  .card { padding: 12px 14px; cursor: pointer; transition: border-color .12s, box-shadow .12s; }
  .card:hover { border-color: #c9cdd3; }
  .card.active { border-color: var(--accent); box-shadow: 0 0 0 3px rgba(58, 91, 217, .12); }
  .card-top { display: flex; gap: 12px; align-items: flex-start; }
  .rank { color: var(--muted); font-size: 12px; width: 18px; padding-top: 6px; }
  .score { min-width: 46px; height: 46px; border-radius: 10px; display: grid; place-items: center; font-weight: 700;
           font-size: 18px; font-variant-numeric: tabular-nums; }
  .rec-apply { background: var(--apply-bg); color: var(--apply); }
  .rec-stretch { background: var(--stretch-bg); color: var(--stretch); }
  .rec-skip { background: var(--skip-bg); color: var(--skip); }
  .title { font-weight: 600; line-height: 1.3; }
  .sub { color: var(--muted); font-size: 13px; }
  .pill { display: inline-block; font-size: 11px; font-weight: 600; text-transform: uppercase; letter-spacing: .5px;
          padding: 1px 7px; border-radius: 99px; }
  .rubric { display: grid; grid-template-columns: repeat(4, 1fr); gap: 8px; margin: 10px 0 8px; }
  .rb .lbl { font-size: 11px; color: var(--muted); display: flex; justify-content: space-between; }
  .rb .meter { height: 5px; background: #eceef1; border-radius: 3px; overflow: hidden; margin-top: 3px; }
  .rb .meter span { display: block; height: 100%; background: var(--accent); }
  .card-bottom { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  .chip { font-size: 12px; padding: 2px 8px; border-radius: 6px; background: #f0f1f3; color: var(--muted); }
  .chip.flag { background: var(--skip-bg); color: var(--skip); }
  .chip.warn { background: var(--warn-bg); color: var(--warn); }
  .chip.ok { background: var(--apply-bg); color: var(--apply); }
  .card select { margin-left: auto; }
  select.status { border: 1px solid var(--line); border-radius: 6px; padding: 3px 6px; background: #fff; cursor: pointer; }

  /* Detail */
  .detail { padding: 18px 20px 22px; min-height: 420px; }
  .detail-head { display: flex; gap: 14px; align-items: flex-start; flex-wrap: wrap; }
  .detail-head .score { min-width: 58px; height: 58px; font-size: 22px; }
  .detail-head h1 { font-size: 19px; margin: 0 0 2px; line-height: 1.3; }
  .timings { display: flex; gap: 18px; margin-left: auto; flex-wrap: wrap; }
  .timings .metric .k { color: var(--muted); }
  .tabs { display: flex; gap: 2px; border-bottom: 1px solid var(--line); margin: 16px 0 16px; overflow-x: auto; }
  .tab { border: 0; background: none; padding: 9px 14px; cursor: pointer; color: var(--muted); border-bottom: 2px solid transparent;
         margin-bottom: -1px; white-space: nowrap; }
  .tab.active { color: var(--ink); border-bottom-color: var(--accent); font-weight: 600; }
  .grid2 { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; }
  @media (max-width: 1200px) { .grid2 { grid-template-columns: 1fr; } }
  .box { border: 1px solid var(--line); border-radius: 8px; padding: 12px 14px; }
  .box ul { margin: 0; padding-left: 18px; }
  .box li { margin: 3px 0; }
  .big-rubric .rb { display: grid; grid-template-columns: 140px 1fr 34px; align-items: center; gap: 10px; margin: 6px 0; }
  .big-rubric .meter { height: 8px; margin: 0; }
  .big-rubric .val { text-align: right; font-variant-numeric: tabular-nums; font-weight: 600; }
  .term { background: var(--warn-bg); color: var(--warn); border-radius: 4px; padding: 0 5px; font-weight: 600; font-size: 12px; white-space: nowrap; }
  .empty { color: var(--muted); font-style: italic; }
  .toolbar { display: flex; gap: 8px; justify-content: flex-end; margin-bottom: 8px; }
  .btn { border: 1px solid var(--line); background: #fff; border-radius: 7px; padding: 6px 12px; cursor: pointer; }
  .btn:hover { border-color: #c4c8ce; }
  .btn.primary { background: var(--accent); border-color: var(--accent); color: #fff; }
  .btn:disabled { opacity: .6; cursor: progress; }
  details.raw summary { cursor: pointer; color: var(--muted); margin-top: 16px; }

  /* Rendered Markdown */
  .md { max-width: 860px; }
  .md h1 { font-size: 20px; margin: 4px 0 10px; } .md h2 { font-size: 16px; margin: 20px 0 8px; }
  .md h3 { font-size: 15px; margin: 16px 0 6px; }
  .md table { border-collapse: collapse; margin: 8px 0; font-size: 13px; }
  .md th, .md td { border: 1px solid var(--line); padding: 4px 8px; text-align: left; }
  .md th { background: #f6f7f9; }
  .md code { background: #f0f1f3; padding: 1px 4px; border-radius: 4px; font-size: 12.5px; }
  .md p { margin: 8px 0; }
  .md ul { padding-left: 20px; }
  .letter { white-space: normal; }

  .placeholder { display: grid; place-items: center; min-height: 380px; color: var(--muted); text-align: center; }
  .spinner { width: 16px; height: 16px; border: 2px solid #cfd4da; border-top-color: var(--accent); border-radius: 50%;
             display: inline-block; vertical-align: -3px; animation: spin .8s linear infinite; margin-right: 6px; }
  @keyframes spin { to { transform: rotate(360deg); } }
  /* Import panel */
  .import { margin: 16px 20px 0; }
  .import > summary { list-style: none; cursor: pointer; padding: 11px 16px; font-weight: 600; display: flex; align-items: center; gap: 10px; }
  .import > summary::-webkit-details-marker { display: none; }
  .import > summary::before { content: "▸"; color: var(--muted); transition: transform .15s; }
  .import[open] > summary::before { transform: rotate(90deg); }
  .import > summary .hint { font-weight: 400; color: var(--muted); font-size: 13px; }
  .import-body { padding: 4px 16px 16px; display: grid; grid-template-columns: 1.3fr 1fr; gap: 16px; }
  @media (max-width: 1000px) { .import-body { grid-template-columns: 1fr; } }
  .import form { border: 1px solid var(--line); border-radius: 8px; padding: 12px 14px; }
  .import h3 { margin: 0 0 10px; font-size: 13px; }
  .fields { display: flex; flex-wrap: wrap; gap: 10px; align-items: flex-end; }
  .field { display: flex; flex-direction: column; gap: 3px; font-size: 12px; color: var(--muted); }
  .field input, .field select { border: 1px solid var(--line); border-radius: 6px; padding: 6px 8px; color: var(--ink); background: #fff; min-width: 0; }
  .field.grow { flex: 1; min-width: 160px; }
  .result { margin-top: 8px; font-size: 13px; min-height: 20px; }
  .result.err { color: var(--skip); } .result.ok { color: var(--apply); }
  .tasks { grid-column: 1 / -1; display: flex; flex-direction: column; gap: 4px; font-size: 13px; }
  .task { display: flex; gap: 8px; align-items: center; color: var(--muted); }
  .task.error { color: var(--skip); } .task.done { color: var(--apply); }
  /* Paste Job Text modal */
  .section-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 8px; }
  .section-head h2.section { margin: 0; }
  dialog.modal { border: none; border-radius: 12px; padding: 0; width: min(720px, calc(100vw - 32px));
                 box-shadow: 0 20px 60px rgba(0, 0, 0, .25); color: var(--ink); }
  dialog.modal::backdrop { background: rgba(20, 23, 26, .45); }
  .modal form { padding: 18px 20px; display: flex; flex-direction: column; gap: 12px; }
  .modal h2 { margin: 0; font-size: 17px; }
  .modal .sub { color: var(--muted); font-size: 13px; margin: -6px 0 0; }
  .modal .row { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
  .modal textarea { width: 100%; min-height: 300px; resize: vertical; border: 1px solid var(--line); border-radius: 8px;
                    padding: 10px; font: 13px/1.5 ui-monospace, SFMono-Regular, Menlo, monospace; color: var(--ink); }
  .modal textarea:focus, .modal input:focus { outline: 2px solid #c9d4fb; border-color: var(--accent); }
  .modal .foot { display: flex; align-items: center; gap: 10px; }
  .modal .count { color: var(--muted); font-size: 12px; margin-right: auto; font-variant-numeric: tabular-nums; }
  .modal .result { margin: 0; }
  .toast { position: fixed; bottom: 18px; right: 18px; background: var(--bar); color: var(--bar-ink); padding: 9px 14px;
           border-radius: 8px; opacity: 0; transform: translateY(8px); transition: .2s; pointer-events: none; }
  .toast.show { opacity: 1; transform: none; }
</style>
</head>
<body>
<header class="bar">
  <span class="brand">career-ops</span>
  <span class="stack" id="stack">Local stack: <b>…</b></span>
  <div class="metric"><span class="k">Jobs processed</span><span class="v" id="m-jobs">–</span></div>
  <div class="metric"><span class="k">Avg CPU ms vs local LLM ms</span>
    <span class="cpu-gpu"><span class="v" id="m-cpu">–</span><span class="track"><span class="cpu" id="t-cpu"></span><span class="gpu" id="t-gpu"></span></span><span class="v" id="m-gpu">–</span></span>
  </div>
  <div class="metric"><span class="k">Avg verify ms</span><span class="v" id="m-verify">–</span></div>
  <span class="spacer"></span>
  <label class="toggle"><span class="live-dot" id="live-dot"></span><input type="checkbox" id="auto"> Auto-refresh</label>
</header>

<details class="panel import" id="import">
  <summary>Import Live Jobs <span class="hint">from a public Greenhouse or Lever board, or any job page</span></summary>
  <div class="import-body">
    <form id="ats-form">
      <h3>ATS board fetch</h3>
      <div class="fields">
        <label class="field">Source<select name="source"><option value="greenhouse">greenhouse</option><option value="lever">lever</option></select></label>
        <label class="field grow">Board token<input name="board" placeholder="e.g. acme" required pattern="[A-Za-z0-9_.\-]+" autocomplete="off"></label>
        <label class="field grow">Query<input name="query" placeholder="e.g. AI" autocomplete="off"></label>
        <label class="field" style="width:72px">Limit<input name="limit" type="number" min="1" max="20" value="3"></label>
        <button class="btn primary" type="submit">Fetch &amp; analyze</button>
      </div>
      <div class="result" id="ats-result"></div>
    </form>
    <form id="url-form">
      <h3>Single job URL</h3>
      <div class="fields">
        <label class="field grow">Job URL<input name="url" type="url" placeholder="https://…" required autocomplete="off"></label>
        <button class="btn primary" type="submit">Import &amp; analyze</button>
      </div>
      <div class="result" id="url-result"></div>
    </form>
    <div class="tasks" id="tasks"></div>
  </div>
</details>

<main>
  <section>
    <div class="section-head"><h2 class="section">Ranked jobs</h2>
      <button class="btn primary" type="button" id="paste-open">+ Paste Job Text</button></div>
    <div class="list" id="list"><div class="panel card empty">Loading…</div></div>
  </section>
  <section class="panel detail" id="detail">
    <div class="placeholder">Select a job to see its analysis.</div>
  </section>
</main>
<dialog class="modal" id="paste-modal" aria-labelledby="paste-title">
  <form id="paste-form" method="dialog">
    <h2 id="paste-title">Paste Job Text</h2>
    <p class="sub">Paste a job description from anywhere. It is saved to your jobs folder and analyzed on the local model; nothing leaves this machine.</p>
    <div class="row">
      <label class="field">Role title (optional)<input name="title" maxlength="150" autocomplete="off" placeholder="Taken from the text if empty"></label>
      <label class="field">Company (optional)<input name="company" maxlength="150" autocomplete="off" placeholder="Taken from the text if empty"></label>
    </div>
    <label class="field">Job description<textarea name="text" id="paste-text" required placeholder="About the role…&#10;&#10;Requirements…"></textarea></label>
    <div class="result" id="paste-result"></div>
    <div class="foot">
      <span class="count" id="paste-count">0 characters</span>
      <button class="btn" type="button" id="paste-cancel">Cancel</button>
      <button class="btn primary" type="submit" id="paste-submit">Save &amp; analyze</button>
    </div>
  </form>
</dialog>
<div class="toast" id="toast"></div>

<script>
const STATUSES = ["new", "ready", "applied", "interview", "rejected"];
const RUBRIC = [["skills_match", "Skills match", "S"], ["domain_alignment", "Domain alignment", "D"],
                ["seniority_fit", "Seniority fit", "Se"], ["role_clarity", "Role clarity", "C"]];
const TABS = [["overview", "Overview & Gaps"], ["resume", "Tailored Resume"], ["letter", "Cover Letter & Outreach"], ["prep", "Interview Prep"]];
const state = { data: null, selected: null, tab: "overview", docs: {}, docsKey: {}, timer: null, prepPoll: null };

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmt = (n) => (n == null || isNaN(n)) ? "–" : Math.round(n).toLocaleString();

function toast(msg) {
  const t = $("toast"); t.textContent = msg; t.classList.add("show");
  clearTimeout(t._h); t._h = setTimeout(() => t.classList.remove("show"), 2200);
}

/* Minimal Markdown renderer: headings, lists, tables, bold, italics, code, links. */
function inline(s) {
  return esc(s)
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
    .replace(/(^|[\s(])_([^_]+)_(?=[\s.,;:)]|$)/g, "$1<em>$2</em>")
    .replace(/\[([^\]]+)\]\((https?:[^)]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>')
    .replace(/\[([^\]]+)\]\(([^)]+)\)/g, "$1")
    .replace(/\[UNVERIFIED_TERM: ([^\]]+)\]/g, '<span class="term">⚠ $1</span>');
}
function md(src) {
  const lines = String(src || "").replace(/\r/g, "").split("\n");
  let html = "", para = [], list = null, table = [];
  const flushPara = () => { if (para.length) { html += "<p>" + inline(para.join(" ")) + "</p>"; para = []; } };
  const flushList = () => { if (list) { html += "<ul>" + list.map((li) => "<li>" + inline(li) + "</li>").join("") + "</ul>"; list = null; } };
  const flushTable = () => {
    if (!table.length) return;
    const rows = table.filter((r) => !/^\|\s*:?-+/.test(r)).map((r) => r.replace(/^\||\|$/g, "").split(/(?<!\\)\|/).map((c) => c.replace(/\\\|/g, "|").trim()));
    html += "<table>" + rows.map((r, i) => "<tr>" + r.map((c) => (i ? "<td>" : "<th>") + inline(c) + (i ? "</td>" : "</th>")).join("") + "</tr>").join("") + "</table>";
    table = [];
  };
  for (const line of lines) {
    const t = line.trim();
    if (t.startsWith("|")) { flushPara(); flushList(); table.push(t); continue; } else flushTable();
    const h = t.match(/^(#{1,4})\s+(.*)$/);
    if (h) { flushPara(); flushList(); html += `<h${h[1].length}>${inline(h[2])}</h${h[1].length}>`; continue; }
    const li = t.match(/^[-*]\s+(.*)$/);
    if (li) { flushPara(); (list = list || []).push(li[1]); continue; }
    if (!t) { flushPara(); flushList(); continue; }
    flushList(); para.push(t);
  }
  flushPara(); flushList(); flushTable();
  return html;
}

async function api(path, opts) {
  const res = await fetch(path, opts);
  const body = res.headers.get("content-type")?.includes("json") ? await res.json() : await res.text();
  if (!res.ok) throw new Error(body?.error || body || res.statusText);
  return body;
}

function rubricMini(r) {
  return '<div class="rubric">' + RUBRIC.map(([k, label, abbr]) => {
    const v = r?.[k];
    return `<div class="rb" title="${label}"><div class="lbl"><span>${abbr}</span><span>${v == null ? "–" : v.toFixed(1)}</span></div>
      <div class="meter"><span style="width:${v == null ? 0 : (v / 5) * 100}%"></span></div></div>`;
  }).join("") + "</div>";
}
function statusSelect(job) {
  return `<select class="status" data-job="${esc(job.job_id)}" aria-label="Status">` +
    STATUSES.map((s) => `<option${s === job.status ? " selected" : ""}>${s}</option>`).join("") + "</select>";
}
function warnChip(job) {
  const n = (job.grounding_warnings || []).length;
  return n ? `<span class="chip warn" title="Unverified names, skills or numbers in generated text">⚠ ${n} unverified</span>`
           : `<span class="chip ok">✓ grounded</span>`;
}

function renderBar() {
  const d = state.data, jobs = Object.values(d.jobs);
  const proc = d.stack.processor ? ` <span class="proc">running on ${esc(d.stack.processor)}</span>` : "";
  $("stack").innerHTML = `Local stack: <b>${esc(d.stack.hardware)}</b> · ${esc(d.stack.model)}${proc}`;
  $("m-jobs").textContent = jobs.length;
  const avg = (key) => jobs.length ? jobs.reduce((a, j) => a + (Number(j[key]) || 0), 0) / jobs.length : null;
  const cpu = avg("cpu_ms"), gpu = avg("gpu_ms"), verify = avg("verify_ms");
  $("m-cpu").textContent = cpu == null ? "–" : cpu.toFixed(1) + " CPU";
  $("m-gpu").textContent = gpu == null ? "–" : fmt(gpu) + " LLM";
  $("m-verify").textContent = verify == null ? "–" : verify.toFixed(1);
  const total = (cpu || 0) + (gpu || 0) || 1;
  $("t-cpu").style.width = Math.max(2, ((cpu || 0) / total) * 100) + "%";
  $("t-gpu").style.width = ((gpu || 0) / total) * 100 + "%";
}

function renderList() {
  const jobs = Object.values(state.data.jobs).sort((a, b) => b.fit_score - a.fit_score);
  if (!jobs.length) { $("list").innerHTML = '<div class="panel card empty">No jobs yet. Run <code>career_ops.py run</code> or start <code>--watch</code>.</div>'; return; }
  $("list").innerHTML = jobs.map((j, i) => `
    <article class="panel card${j.job_id === state.selected ? " active" : ""}" data-job="${esc(j.job_id)}">
      <div class="card-top">
        <span class="rank">${i + 1}</span>
        <span class="score rec-${esc(j.recommendation)}" title="Fit score">${j.fit_score}</span>
        <div><div class="title">${esc(j.role_title)}</div>
          <div class="sub">${esc(j.company)} · <span class="pill rec-${esc(j.recommendation)}">${esc(j.recommendation)}</span></div></div>
      </div>
      ${rubricMini(j.rubric)}
      <div class="card-bottom">
        <span class="chip${(j.red_flags || []).length ? " flag" : ""}">⚑ ${(j.red_flags || []).length} red flag${(j.red_flags || []).length === 1 ? "" : "s"}</span>
        ${warnChip(j)}
        ${statusSelect(j)}
      </div>
    </article>`).join("");
}

function list(items, empty = "None") {
  return items && items.length ? "<ul>" + items.map((x) => "<li>" + inline(x) + "</li>").join("") + "</ul>" : `<p class="empty">${empty}</p>`;
}

async function loadDoc(jobId, doc, version) {
  const key = jobId + "/" + doc;
  if (state.docs[key] !== undefined && state.docsKey[key] === version) return state.docs[key];
  try { state.docs[key] = await api(`/api/job/${encodeURIComponent(jobId)}/${doc}`); }
  catch { state.docs[key] = null; }
  state.docsKey[key] = version;
  return state.docs[key];
}

function copyButton(id, label = "Copy Markdown") { return `<button class="btn" data-copy="${id}">${label}</button>`; }

async function copyText(text) {
  try { await navigator.clipboard.writeText(text); return true; }
  catch {  // clipboard API needs a secure context (e.g. serve --host 0.0.0.0 opened over the LAN)
    const area = Object.assign(document.createElement("textarea"), { value: text });
    area.style.cssText = "position:fixed;opacity:0"; document.body.appendChild(area); area.select();
    const ok = document.execCommand("copy"); area.remove(); return ok;
  }
}

async function renderDetail() {
  const j = state.selected && state.data.jobs[state.selected];
  if (!j) { $("detail").innerHTML = '<div class="placeholder">Select a job to see its analysis.</div>'; return; }
  const version = j.analyzed_at + "|" + JSON.stringify(j.files);
  const head = `
    <div class="detail-head">
      <span class="score rec-${esc(j.recommendation)}">${j.fit_score}</span>
      <div><h1>${esc(j.role_title)}</h1>
        <div class="sub">${esc(j.company)} · <span class="pill rec-${esc(j.recommendation)}">${esc(j.recommendation)}</span>
        · LLM ${j.llm_fit_score ?? "–"} · keyword overlap ${j.keyword_overlap_pct}% · ${statusSelect(j)}</div></div>
      <div class="timings">
        <div class="metric"><span class="k">CPU ms</span><span class="v">${j.cpu_ms}</span></div>
        <div class="metric"><span class="k">LLM ms</span><span class="v">${fmt(j.gpu_ms)}</span></div>
        <div class="metric"><span class="k">Verify ms</span><span class="v">${j.verify_ms ?? "–"}</span></div>
      </div>
    </div>
    <nav class="tabs">${TABS.map(([k, label]) => `<button class="tab${state.tab === k ? " active" : ""}" data-tab="${k}">${label}</button>`).join("")}</nav>`;

  let body = "";
  if (state.tab === "overview") {
    const pack = await loadDoc(j.job_id, "application_pack", version);
    body = `
      <div class="grid2">
        <div class="box big-rubric"><h2 class="section">Rubric (1.0–5.0)</h2>${RUBRIC.map(([k, label]) => {
          const v = j.rubric?.[k];
          return `<div class="rb"><span>${label}</span><div class="meter"><span style="width:${v == null ? 0 : (v / 5) * 100}%"></span></div><span class="val">${v == null ? "–" : v.toFixed(1)}</span></div>`;
        }).join("")}</div>
        <div class="box"><h2 class="section">Red flags</h2>${list(j.red_flags, "No red flags.")}</div>
        <div class="box"><h2 class="section">Matched strengths</h2>${list(j.matched_strengths)}</div>
        <div class="box"><h2 class="section">Skill gaps</h2>${list(j.skill_gaps, "No gaps found.")}</div>
      </div>
      <div class="box" style="margin-top:16px"><h2 class="section">Grounding warnings (CPU)</h2>${list(j.grounding_warnings, "No unverified names, skills or numbers in the generated text.")}</div>
      ${pack ? `<details class="raw"><summary>Full application pack</summary><div class="md">${md(pack)}</div></details>` : ""}`;
  } else if (state.tab === "resume") {
    const doc = await loadDoc(j.job_id, "tailored_resume", version);
    state.copy = { resume: doc || "" };
    body = doc ? `<div class="toolbar">${copyButton("resume")}</div><div class="md">${md(doc)}</div>` : '<p class="empty">No tailored resume yet. Re-run this job.</p>';
  } else if (state.tab === "letter") {
    const doc = await loadDoc(j.job_id, "cover_letter", version);
    state.copy = { letter: doc || "", outreach: j.outreach_message || "" };
    body = `<div class="grid2">
        <div><div class="toolbar"><h2 class="section" style="margin-right:auto">Cover letter</h2>${copyButton("letter")}</div>
          ${doc ? `<div class="md letter">${md(doc)}</div>` : '<p class="empty">No cover letter yet.</p>'}</div>
        <div><div class="toolbar"><h2 class="section" style="margin-right:auto">Outreach note</h2>${copyButton("outreach", "Copy")}</div>
          <div class="box">${j.outreach_message ? inline(j.outreach_message) : '<span class="empty">None</span>'}</div></div>
      </div>`;
  } else if (state.tab === "prep") {
    const prepState = j.prep_state || { state: "idle" };
    const doc = j.files?.interview_prep ? await loadDoc(j.job_id, "interview_prep", version) : null;
    state.copy = { prep: doc || "" };
    const running = prepState.state === "running" || prepState.state === "queued";
    const button = `<button class="btn primary" id="prep-btn"${running ? " disabled" : ""}>${running ? '<span class="spinner"></span>' + (prepState.state === "queued" ? "Waiting for the local model…" : "Generating on the local model…") : doc ? "Regenerate interview prep" : "Generate interview prep"}</button>`;
    const error = prepState.state === "error" ? `<p class="chip flag" style="display:inline-block">${esc(prepState.message)}</p>` : "";
    body = doc ? `<div class="toolbar">${copyButton("prep")}${button}</div>${error}<div class="md">${md(doc)}</div>`
               : `<div class="placeholder"><div><p>No interview prep for this job yet.</p>${button}${error}
                  <p class="sub">Five questions with STAR talking points, verified against your profile. Takes about a minute on the local model.</p></div></div>`;
  }
  $("detail").innerHTML = head + body;
}

function detailKey() {
  const j = state.selected && state.data?.jobs[state.selected];
  return j ? JSON.stringify([state.tab, j.analyzed_at, j.status, j.files, j.prep_state]) : "none";
}

function renderTasks() {
  const tasks = (state.data.tasks || []).filter((t) => t.kind === "analyze").slice(-4).reverse();
  $("tasks").innerHTML = tasks.map((t) => {
    const icon = t.state === "running" ? '<span class="spinner"></span>' : t.state === "queued" ? "⏳" : t.state === "done" ? "✓" : "✕";
    return `<div class="task ${esc(t.state)}">${icon}<span>${esc(t.label)}${t.message ? " — " + esc(t.message) : t.state === "queued" ? " — waiting for the local model" : t.state === "running" ? " — running on the local model" : ""}</span></div>`;
  }).join("");
  // Toast once when a task finishes.
  for (const t of state.data.tasks || []) {
    const before = state.taskStates?.[t.id];
    if (before && before !== t.state && (t.state === "done" || t.state === "error")) {
      toast(t.state === "done" ? t.message : "Failed: " + t.message);
    }
  }
  // Open a pasted job as soon as its analysis is done, even if it finished between polls.
  const pasted = (state.data.tasks || []).find((t) => t.id === state.selectWhenDone);
  if (pasted && pasted.state === "done" && state.data.jobs[pasted.job_ids[0]]) {
    state.selected = pasted.job_ids[0]; state.tab = "overview"; history.replaceState(null, "", "#" + state.selected);
  }
  if (pasted && (pasted.state === "done" || pasted.state === "error")) state.selectWhenDone = null;
  state.taskStates = Object.fromEntries((state.data.tasks || []).map((t) => [t.id, t.state]));
}

function anyTaskActive() {
  return (state.data?.tasks || []).some((t) => t.state === "queued" || t.state === "running");
}

function openPaste() {
  const dialog = $("paste-modal");
  $("paste-result").className = "result"; $("paste-result").textContent = "";
  dialog.showModal(); $("paste-text").focus();  // a draft survives Cancel until it is saved
}

function updatePasteCount() {
  const n = $("paste-text").value.trim().length;
  $("paste-count").textContent = `${n.toLocaleString()} characters` + (n && n < 120 ? " (need at least 120)" : "");
}

async function submitPaste(form) {
  const data = Object.fromEntries(new FormData(form)), button = $("paste-submit"), result = $("paste-result");
  button.disabled = true; result.className = "result"; result.innerHTML = '<span class="spinner"></span>Saving…';
  try {
    const res = await api("/api/add-text", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) });
    state.selectWhenDone = res.task.id;
    form.reset(); updatePasteCount(); $("paste-modal").close();
    $("import").open = true;  // shows the task line while the model works
    toast(`${res.reused ? "Re-analyzing" : "Saved"} ${res.saved[0]} — analyzing on the local model`);
  } catch (err) {
    result.className = "result err"; result.textContent = err.message;
  } finally { button.disabled = false; }
  await refresh();
}

async function submitImport(form, path, payload, resultEl) {
  const button = form.querySelector("button");
  button.disabled = true; resultEl.className = "result"; resultEl.innerHTML = '<span class="spinner"></span>Fetching…';
  try {
    const res = await api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
    const extra = res.total != null ? ` (${res.matched} of ${res.total} open jobs matched)` : res.title ? ` “${esc(res.title)}”` : "";
    resultEl.className = "result ok";
    resultEl.innerHTML = `Saved ${res.saved.map(esc).join(", ")}${extra}. Analyzing on the local model… <span class="sub">network ${res.network_ms} ms · CPU ${res.fetch_cpu_ms} ms</span>`;
  } catch (err) {
    resultEl.className = "result err"; resultEl.textContent = err.message;
  } finally { button.disabled = false; }
  await refresh();
}

document.addEventListener("submit", async (e) => {
  e.preventDefault();
  const form = e.target, data = Object.fromEntries(new FormData(form));
  if (form.id === "paste-form") return submitPaste(form);
  if (form.id === "ats-form") await submitImport(form, "/api/fetch-ats", { ...data, limit: Number(data.limit || 3) }, $("ats-result"));
  if (form.id === "url-form") await submitImport(form, "/api/add-url", data, $("url-result"));
});

async function refresh() {
  try {
    state.data = await api("/api/tracker");
    renderTasks();
    if (!state.data.jobs[state.selected]) {
      const top = Object.values(state.data.jobs).sort((a, b) => b.fit_score - a.fit_score)[0];
      state.selected = top ? top.job_id : null;
    }
    renderBar();
    if (document.activeElement?.tagName !== "SELECT") renderList();
    // Redraw the detail only when the selected job changed, so open sections and scroll survive auto-refresh.
    if (detailKey() !== state.renderedKey && document.activeElement?.tagName !== "SELECT") {
      state.renderedKey = detailKey(); await renderDetail();
    }
    const prepActive = ["queued", "running"].includes(state.data.jobs[state.selected]?.prep_state?.state);
    if (prepActive || (anyTaskActive() && !$("auto").checked)) schedulePrepPoll();
  } catch (e) { toast("Could not load tracker: " + e.message); }
}

async function showDetail() { state.renderedKey = detailKey(); await renderDetail(); }

function schedulePrepPoll() {
  clearTimeout(state.prepPoll);
  state.prepPoll = setTimeout(refresh, 2500);
}

function setAuto(on) {
  localStorage.setItem("career-ops-auto", on ? "1" : "0");
  $("auto").checked = on; $("live-dot").classList.toggle("on", on);
  clearInterval(state.timer);
  if (on) state.timer = setInterval(refresh, 3000);
}

document.addEventListener("click", async (e) => {
  const card = e.target.closest(".card[data-job]");
  if (card && !e.target.closest("select")) {
    state.selected = card.dataset.job; history.replaceState(null, "", "#" + state.selected);
    renderList(); await showDetail(); return;
  }
  const tab = e.target.closest(".tab");
  if (tab) { state.tab = tab.dataset.tab; await showDetail(); return; }
  const copy = e.target.closest("[data-copy]");
  if (copy) {
    const text = state.copy?.[copy.dataset.copy] || "";
    if (!text) { toast("Nothing to copy yet"); return; }
    toast((await copyText(text)) ? (copy.textContent.includes("Markdown") ? "Copied Markdown" : "Copied") : "Copy failed: select the text and copy it manually");
    return;
  }
  if (e.target.closest("#paste-open")) { openPaste(); return; }
  if (e.target.closest("#paste-cancel")) { $("paste-modal").close(); return; }
  if (e.target.closest("#prep-btn")) {
    const id = state.selected;
    try { await api(`/api/prep/${encodeURIComponent(id)}`, { method: "POST" }); toast("Interview prep started"); }
    catch (err) { toast(err.message); }
    await refresh();
  }
});

document.addEventListener("input", (e) => { if (e.target.id === "paste-text") updatePasteCount(); });

document.addEventListener("change", async (e) => {
  if (e.target.id === "auto") return setAuto(e.target.checked);
  if (!e.target.matches("select.status")) return;
  const jobId = e.target.dataset.job, status = e.target.value;
  try {
    await api("/api/status", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ job_id: jobId, status }) });
    toast(`${jobId} → ${status}`);
  } catch (err) { toast("Update failed: " + err.message); }
  e.target.blur(); await refresh();
});

state.selected = decodeURIComponent(location.hash.slice(1)) || null;
setAuto(localStorage.getItem("career-ops-auto") !== "0");
refresh();
</script>
</body>
</html>
"""
