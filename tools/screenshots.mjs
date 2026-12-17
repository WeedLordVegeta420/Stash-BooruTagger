// Takes the README screenshots (docs/screenshots/*.png) with headless Chrome, driven over the
// DevTools protocol (Node 22+, no packages needed).
//
//   node tools/screenshots.mjs --url http://127.0.0.1:7860 --job 10 [--out docs/screenshots] [--chrome <path>]
//                              [--only library.png,tagging.png]
//
// Point it at a copy of the app whose settings have "Blur all images" on. The script also blurs
// tag, performer and series names, image titles and file paths, so screenshots of a real library
// can be shared. --job picks the batch job shown on the Batch and Missing tags pages, and whose
// review queue the Tagging page opens. Tag details shows a performer without an image; Tag
// hierarchy shows its first suggestion (its Danbooru answers should be fetched already). The
// Library shows the Galleries tab, newest first. --only takes just the named shots (--job is then
// needed only for tagging, batch-job and missing-tags).
import { spawn } from "node:child_process";
import { mkdtempSync, mkdirSync, rmSync, writeFileSync, existsSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";

const args = Object.fromEntries(
  process.argv.slice(2).reduce((pairs, a, i, all) => (a.startsWith("--") ? [...pairs, [a.slice(2), all[i + 1]]] : pairs), []));
const BASE = (args.url || "http://127.0.0.1:7860").replace(/\/$/, "");
const JOB = args.job;
const OUT = resolve(args.out || "docs/screenshots");
const ONLY = args.only ? args.only.split(",").map((s) => s.trim()) : null;
const want = (name) => !ONLY || ONLY.includes(name);
const WIDTH = 1440, HEIGHT = 900;
const CHROME = args.chrome || [
  "C:/Program Files/Google/Chrome/Application/chrome.exe",
  "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
  "/usr/bin/google-chrome", "/usr/bin/chromium",
  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
].find(existsSync);
if (!JOB && ["tagging.png", "batch-job.png", "missing-tags.png"].some(want)) throw new Error("Pass --job <id>: the batch job to show.");
if (!CHROME) throw new Error("Chrome not found: pass --chrome <path>.");

// Names and paths from the library, blurred for screenshots only (the app's own labels stay sharp).
const PRIVATE = [
  // Tagging page: the image's title and info, its tags and performers, suggestions, why queued.
  "#img-title", "#img-info", "#current .chip", "#current-perfs .chip", "#suggestions .name",
  "#suggestions-low .name", "#review-box .reasons", "#review-box li", "#save-summary",
  // Batch page: the job's filter, top tags, missing tags, why-queued lists, log and results.
  ".job-head > .row + .muted", ".job-row .muted", ".job-head .chip", ".log", ".result-body",
  ".batch-columns > :not(:first-child) .bl-name", // missing and top tags (not "Why images were queued")
  ".chips .chip", // tags and performers the job created
  ".results .chip", ".reasons li",
  // Missing tags page: the names, and their Danbooru links.
  ".mname", ".mname + a",
  // Tag details and Tag hierarchy: the list, the entry's name and links, descriptions, tag names.
  ".details-list .dl-name", ".de-head h2", ".de-head a", ".de-existing", "#de-text", ".de-block p a",
  ".hi-name", ".hi-child > .muted", ".de-block p b", ".hi-above .chip", ".de-block input[type=text]",
  // Library: the galleries' names and their studio / pages / rating line, and a chosen studio,
  // performer or tag in the filters.
  ".lib-card-name", ".lib-card-meta", ".pick-chip",
  // Search boxes holding a path or name (marked by the BLUR script below; empty ones stay sharp).
  "input.shot-has-text",
].join(", ");
const CSS = `html { scroll-behavior: auto !important; }
${PRIVATE} { filter: blur(5px) !important; }
img:not(.brand-icon), video { filter: blur(60px) !important; clip-path: inset(0); }`;

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const profile = mkdtempSync(join(tmpdir(), "bt-shots-"));
const chrome = spawn(CHROME, ["--headless=new", "--remote-debugging-port=9333", `--user-data-dir=${profile}`,
  "--hide-scrollbars", "--force-dark-mode", `--window-size=${WIDTH},${HEIGHT}`, "about:blank"], { stdio: "ignore" });

let ws, nextId = 0;
const pending = new Map();
const waiters = [];
function send(method, params = {}) {
  const id = ++nextId;
  ws.send(JSON.stringify({ id, method, params }));
  return new Promise((ok, fail) => pending.set(id, { ok, fail, method }));
}
function nextEvent(name) { return new Promise((ok) => waiters.push({ name, ok })); }
async function evaluate(expr) {
  const r = await send("Runtime.evaluate", { expression: expr, returnByValue: true, awaitPromise: true });
  return r.result.value;
}
async function waitFor(expr, what, ms = 60000) {
  for (const end = Date.now() + ms; Date.now() < end; await sleep(250)) if (await evaluate(expr)) return;
  throw new Error(`Timed out waiting for ${what}`);
}
async function open(path) {
  const loaded = nextEvent("Page.loadEventFired");
  await send("Page.navigate", { url: BASE + path });
  await loaded;
}
// Adds the blur styles (again: harmless) and checks they're in force, so nothing goes out unblurred.
const BLUR = `{
  if (!document.getElementById("shot-blur")) {
    const s = document.createElement("style");
    s.id = "shot-blur";
    s.textContent = ${JSON.stringify(CSS)};
    document.head.appendChild(s);
  }
  document.documentElement.classList.add("blur-images");
  for (const box of document.querySelectorAll("#search, #filter, #q, input[name=q]")) box.classList.toggle("shot-has-text", !!box.value);
}`;

async function shot(name) {
  await sleep(1500); // let thumbnails and late requests settle
  await evaluate(BLUR);
  const sharp = await evaluate(`[...document.querySelectorAll(${JSON.stringify(PRIVATE)})]
    .filter((e) => e.offsetParent && !getComputedStyle(e).filter.includes("blur")).length`);
  if (sharp) throw new Error(`${name}: ${sharp} private elements aren't blurred`);
  const { data } = await send("Page.captureScreenshot", { format: "png" });
  writeFileSync(join(OUT, name), Buffer.from(data, "base64"));
  console.log("saved", join(OUT, name));
}

try {
  let target;
  for (let i = 0; i < 50 && !target; i++, await sleep(200)) {
    try {
      target = (await (await fetch("http://127.0.0.1:9333/json/list")).json()).find((t) => t.type === "page");
    } catch { /* Chrome still starting */ }
  }
  if (!target) throw new Error("Chrome didn't start");
  ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((ok, fail) => { ws.onopen = ok; ws.onerror = fail; });
  ws.onmessage = (m) => {
    const msg = JSON.parse(m.data);
    if (msg.id && pending.has(msg.id)) {
      const p = pending.get(msg.id);
      pending.delete(msg.id);
      msg.error ? p.fail(new Error(`${p.method}: ${msg.error.message}`)) : p.ok(msg.result);
    } else if (msg.method) {
      const i = waiters.findIndex((w) => w.name === msg.method);
      if (i >= 0) waiters.splice(i, 1)[0].ok(msg.params);
    }
  };
  await send("Page.enable");
  await send("Runtime.enable");
  await send("Emulation.setDeviceMetricsOverride", { width: WIDTH, height: HEIGHT, deviceScaleFactor: 1, mobile: false });
  // Blur from the first paint (the document only exists once parsing starts), and again before each shot.
  await send("Page.addScriptToEvaluateOnNewDocument", { source: `document.addEventListener("DOMContentLoaded", () => ${BLUR});` });
  mkdirSync(OUT, { recursive: true });

  if (want("tagging.png")) {
    // Tagging page: the first image waiting in the job's review queue, with its suggestions.
    await open(`/tagging?mode=review&job=${JOB}`);
    await waitFor(`!!document.querySelector("#grid .thumb")`, "the review queue");
    await evaluate(`document.querySelector("#grid .thumb").click()`);
    await waitFor(`document.querySelectorAll("#suggestions .row").length > 0`, "suggestions", 120000);
    // Bring the model's suggestions (with their scores) into view, under the image's own tags.
    await evaluate(`document.getElementById("suggest-title").scrollIntoView({ block: "center" })`);
    await shot("tagging.png");
  }

  if (want("batch-job.png")) {
    // Batch page, on the job.
    await open(`/batch?job=${JOB}`);
    await waitFor(`!!document.querySelector(".barlist li, .barlist .bl-name")`, "the job's lists");
    await shot("batch-job.png");
  }

  if (want("missing-tags.png")) {
    // Missing tags, for the job.
    await open(`/missing?job=${JOB}`);
    await waitFor(`!!document.querySelector(".mname")`, "the missing tags");
    await shot("missing-tags.png");
  }

  if (want("tag-details.png")) {
    // Tag details: a performer without an image, with random pictures to choose from.
    await evaluate(`localStorage.setItem("details-image-mode", "random")`);
    // The first performer without an image that has pictures to pick (some have only clips).
    const needsImage = await evaluate(`(async () => {
      const list = await (await fetch("/api/details?kind=performer&missing=image")).json();
      for (const it of list.items.slice(0, 20)) {
        const pics = await (await fetch(\`/api/details/performer/\${it.id}/images?mode=random&seed=1\`)).json();
        if (pics.items.length) return it.id;
      }
    })()`);
    if (!needsImage) throw new Error("No performer without an image has pictures to choose from.");
    await open(`/details?kind=performer&id=${needsImage}`);
    await waitFor(`document.querySelectorAll(".de-choice").length > 0`, "picture choices", 120000);
    await evaluate(`document.querySelector(".de-choice").click()`); // shows the crop preview
    await waitFor(`!!document.querySelector(".de-preview img")?.complete`, "the crop preview");
    await shot("tag-details.png");
  }

  if (want("tag-hierarchy.png")) {
    // Tag hierarchy: the first parent to review.
    await open(`/hierarchy`);
    await waitFor(`!!document.querySelector(".hi-child")`, "the parent suggestions", 300000);
    await shot("tag-hierarchy.png");
  }

  if (want("library.png")) {
    // Library: the Galleries tab, newest first, with no filters.
    await open(`/library?sort=added&direction=desc&per_page=60`);
    await waitFor(`document.querySelectorAll("#grid .lib-card img").length > 10`, "the galleries");
    await waitFor(`[...document.querySelectorAll("#grid .lib-card img")].slice(0, 14).every((i) => i.complete)`, "the covers");
    await shot("library.png");
  }
} finally {
  ws?.close();
  chrome.kill();
  await sleep(500);
  try { rmSync(profile, { recursive: true, force: true }); } catch { /* Chrome may still hold it */ }
}
