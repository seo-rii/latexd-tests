// One Chromium instance per worker. Each project gets a new offline context.
import { createHash } from "node:crypto";
import { existsSync } from "node:fs";
import { readFile } from "node:fs/promises";
import { createRequire } from "node:module";
import path from "node:path";
import { createInterface } from "node:readline";
import { gunzipSync } from "node:zlib";

import { checkPageGeometry } from "./browser_geometry.mjs";
import { measureEdits } from "./browser_edits.mjs";
import { checkIncludedPdf, editIncludedPdf, warmIncludedPdf } from "./browser_pdf.mjs";

const viewport = { width: 1440, height: 1000 };
const selector = '[aria-label="WebAssembly document preview"]';
const cache = new Map();

function disconnected() {
  console.log(JSON.stringify({ event: "disconnected" }));
}

async function viewerBase({ build, url }) {
  if (build) {
    // Static builds can have a deployment prefix, e.g. /latexd/.
    const html = await readFile(path.join(build, "index.html"), "utf8");
    const prefix = html.match(/href="(\/[^"]*?)wasi\/latexd-wasi/);
    return new URL(prefix?.[1] ?? "/", "https://viewer.invalid/").href;
  }
  const base = new URL(url);
  if (base.protocol !== "https:" || base.username || base.password || base.search || base.hash) {
    throw new Error("Expected an HTTPS viewer base URL");
  }
  if (!base.pathname.endsWith("/")) base.pathname += "/";
  return base.href;
}

async function loadAsset(route, build, relative) {
  if (!build) {
    const response = await route.fetch({ maxRedirects: 0 });
    if (response.status() !== 200) return null;
    return { body: await response.body(), contentType: response.headers()["content-type"] };
  }
  const name = relative || "index.html";
  if (!/^[\w./-]+$/.test(name) || name.split("/").includes("..")) return null;
  const types = {
    ".html": "text/html", ".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css",
    ".json": "application/json", ".wasm": "application/wasm",
  };
  const body = await readFile(path.join(build, name));
  return { body, contentType: types[path.extname(name)] ?? "application/octet-stream" };
}

async function openViewer(context, base, boot = false, build = null) {
  await context.routeWebSocket("**/*", socket => socket.close());
  await context.route("**/*", async route => {
    const request = route.request();
    const url = request.url();
    if (request.method() !== "GET" || !url.startsWith(base)) return route.abort();
    if (boot && !cache.has(url)) {
      const asset = await loadAsset(route, build, url.slice(base.length)).catch(() => null);
      if (asset) cache.set(url, asset);
    }
    const asset = cache.get(url);
    return asset ? route.fulfill(asset) : route.abort();
  });
  const page = await context.newPage();
  // A renderer can crash while the browser itself stays connected.
  page.once("crash", () => console.log(JSON.stringify({ event: "renderer_crash" })));
  page.once("crash", disconnected);
  await page.goto(base, { waitUntil: "domcontentloaded" });
  await page.locator('[data-build-revision="1"] .display-list-page').first().waitFor();
  return page;
}

// Hash the fetched frontend independently of the decompressed WASI module.
// Ignore delivery order, deployment origin and unrelated optional assets.
function viewerDigest(base) {
  const files = [...cache.keys()].filter(url =>
    url === base || /\.(?:html|css|m?js)$/i.test(new URL(url).pathname) ||
    (!url.startsWith(base + "wasi/") && /\.wasm$/i.test(new URL(url).pathname))
  ).sort().map(url => [
    url.slice(base.length), createHash("sha256").update(cache.get(url).body).digest("hex"),
  ]);
  if (!files.length || files[0][0] !== "") throw new Error("Missing viewer document");
  return createHash("sha256").update(JSON.stringify(files)).digest("hex");
}

async function boot(browser, base, build) {
  const context = await browser.newContext({ viewport, serviceWorkers: "block", offline: !!build });
  try {
    const page = await openViewer(context, base, true, build);
    if (await page.evaluate(warmIncludedPdf)) await waitForBuild(page, 1);
    const modules = [...cache.keys()].filter(url => url.startsWith(base + "wasi/"));
    if (modules.length !== 1) throw new Error("Expected exactly one WASI module");
    const { body } = cache.get(modules[0]);
    const gzip = modules[0].endsWith(".gzip.bin");
    const sha = createHash("sha256").update(gzip ? gunzipSync(body) : body).digest("hex");
    if (gzip && !modules[0].endsWith("/latexd-wasi-" + sha + ".gzip.bin")) {
      throw new Error("WASI asset digest does not match its filename");
    }
    return { sha, viewer_sha256: viewerDigest(base), viewport, browser: browser.version() };
  } finally {
    await context.close();
  }
}

async function waitForBuild(page, revision) {
  // The viewer keeps its last good preview and PDF after failed builds.
  await page.waitForFunction(({ selector, revision }) => {
    const current = Number(document.querySelector(selector)?.dataset.buildRevision);
    return !!document.querySelector(".editor-status__badge--error")
      || (current > revision && !!document.querySelector(".editor-status__badge--saved"));
  }, { selector, revision }, { timeout: 135_000 });
}

function countPages(preview) {
  const pages = [...preview.querySelectorAll(".display-list-page")];
  const ids = preview.dataset.pageIds?.split(",");
  if (pages.length !== ids?.length) return 0;
  const valid = pages.every((page, index) => {
    const box = page.querySelector("svg")?.viewBox.baseVal;
    return ids[index] && page.dataset.pageId === ids[index] && box?.width > 0 && box.height > 0;
  });
  return valid ? pages.length : 0;
}

// Long documents can retain correctly sized SVG viewports while deferring
// glyphs and links. Exercise the content lifecycle as well as counting slots.
async function visitRenderedPages(page, preview, count) {
  const pages = preview.locator(".display-list-page");
  const deferred = !!await preview.locator(".display-list-page[data-page-rendered]").count();
  let painted = 0;
  for (const index of new Set([0, Math.floor(count / 2), count - 1])) {
    const slot = pages.nth(index);
    await slot.evaluate(element => element.scrollIntoView({ block: "center", behavior: "instant" }));
    await page.waitForFunction(({ selector, index, deferred }) => {
      const viewport = document.querySelector(selector);
      const slot = viewport?.querySelectorAll(".display-list-page")[index];
      const svg = slot?.querySelector(":scope > svg");
      if (!svg || (deferred && slot.dataset.pageRendered !== "true")) return false;
      const box = svg.getBoundingClientRect();
      const clip = viewport.getBoundingClientRect();
      return Math.min(box.right, clip.right, innerWidth) > Math.max(box.left, clip.left, 0)
        && Math.min(box.bottom, clip.bottom, innerHeight) > Math.max(box.top, clip.top, 0);
    }, { selector, index, deferred }, { timeout: 10000 });
    // Definitions, destination anchors and transparent hit targets remain
    // mounted without ink. Check the viewer's actual output primitives.
    if (await slot.evaluate(element => {
      const svg = element.querySelector(":scope > svg");
      for (const node of svg.querySelectorAll("a path[d], a text, a image[href], :scope > rect")) {
        if (node.localName === "text" && !node.textContent.trim()) continue;
        const box = node.getBoundingClientRect();
        if (box.width > 0 && box.height > 0 &&
            node.checkVisibility({ opacityProperty: true, visibilityProperty: true })) return true;
      }
      return false;
    })) painted++;
  }
  return painted;
}

async function pdfSize(link, previous) {
  if (!link.href.startsWith("blob:") || link.href === previous) return 0;
  const pdf = await (await fetch(link.href)).blob();
  if (pdf.type !== "application/pdf" || pdf.size <= 256) return 0;
  if (await pdf.slice(0, 5).text() !== "%PDF-") return 0;
  return /%%EOF\s*$/.test(await pdf.slice(-32).text()) ? pdf.size : 0;
}

function classify(status) {
  const message = status.innerText.toLowerCase();
  if (/timed? ?out/.test(message)) return "timeout";
  return ["renewcommand", "newcommand", "failed to read", "unreachable", "missing", "memory", "stack"]
    .find(reason => message.includes(reason)) ?? "other";
}

async function inspect(browser, base, { folder, entry, edits = 0, includedPages, proof, verifyPageGeometry }) {
  const context = await browser.newContext({ viewport, serviceWorkers: "block", offline: true });
  const result = {
    automatic: false, manual: false, pages: 0, painted_pages: 0, pdf: false, pdf_bytes: 0,
    page_errors: 0, diagnostics: 0,
  };
  let stage = "boot";
  const start = performance.now();
  try {
    context.on("weberror", () => result.page_errors++);
    const page = await openViewer(context, base);
    const preview = page.locator(selector);
    const link = preview.getByRole("link", { name: "Download PDF" });
    let previous = await link.getAttribute("href");

    stage = "folder";
    await page.locator('input[type="file"][webkitdirectory]').setInputFiles(folder);
    await waitForBuild(page, 1);

    stage = "entry";
    const from = page.getByRole("combobox", { name: "Compile from" });
    const selected = await from.count() ? from : page.getByRole("combobox", { name: "LaTeX file" });
    result.automatic = await selected.inputValue() === entry;
    if (!result.automatic) {
      console.log(JSON.stringify({ event: "manual" }));
      const revision = Number(await preview.getAttribute("data-build-revision"));
      previous = await link.getAttribute("href");
      await from.selectOption(entry, { timeout: 5000 });
      await waitForBuild(page, revision);
      if (await from.inputValue() !== entry) throw new Error();
      result.manual = true;
    }

    stage = "compile";
    if (await page.locator(".editor-status__badge--error").count()) {
      const category = await page.locator(".editor-status").evaluate(classify);
      return Object.assign(result, { stage, category });
    }
    stage = "preview";
    result.pages = await preview.evaluate(countPages);
    if (result.pages === 0) throw new Error();
    result.painted_pages = await visitRenderedPages(page, preview, result.pages);
    // A single blank page may be intentional. The selected paper projects
    // must have content on at least one of the sampled pages.
    if (!result.painted_pages) throw new Error();
    result.diagnostics = await preview.locator(".browser-diagnostics p").count();
    stage = "pdf";
    result.pdf_bytes = await link.evaluate(pdfSize, previous);
    result.pdf = result.pdf_bytes > 0;
    if (!result.pdf) throw new Error();
    if (includedPages) {
      stage = "included_pdf";
      const category = await checkIncludedPdf(
        page, preview, link, includedPages, proof, result, "included_images"
      );
      if (category) return Object.assign(result, { stage, category });
    }
    if (verifyPageGeometry) {
      stage = "page_geometry";
      const sizes = await checkPageGeometry(page, preview, link, result.pages, result.pdf_bytes, proof);
      if (typeof sizes === "string") return Object.assign(result, { stage, category: sizes });
      result.page_geometry = sizes;
    }
    if (proof && !result.page_errors) {
      result.samples = [];
      result.range_edits = [];
      for (let i = 0; i < (edits || 1); i++) {
        stage = "included_pdf";
        const original = await link.getAttribute("href");
        const sample = await editIncludedPdf(page, preview, i);
        if (typeof sample === "string") return Object.assign(result, { stage, category: sample });
        const edit = {
          pages: await preview.evaluate(countPages),
          diagnostics: await preview.locator(".browser-diagnostics p").count(),
          pdf_bytes: await link.evaluate(pdfSize, original),
        };
        if (edit.diagnostics) return Object.assign(result, { stage, category: "diagnostics" });
        if (!edit.pdf_bytes) return Object.assign(result, { stage, category: "edited_export" });
        const directory = path.join(proof, "edit-" + (i + 1));
        const expected = includedPages - 1 + i % 2;
        if (edit.pages !== expected) return Object.assign(result, { stage, category: "page_count" });
        const category = await checkIncludedPdf(page, preview, link, expected, directory, edit, "images");
        if (category) return Object.assign(result, { stage, category });
        if (verifyPageGeometry) {
          stage = "page_geometry";
          const sizes = await checkPageGeometry(page, preview, link, edit.pages, edit.pdf_bytes, directory);
          if (typeof sizes === "string") return Object.assign(result, { stage, category: sizes });
          edit.page_geometry = sizes;
        }
        if (result.page_errors) break;
        if (sample[0] !== Number(await preview.getAttribute("data-build-revision"))) {
          return Object.assign(result, { stage: "included_pdf", category: "range_excluded" });
        }
        result.range_edits.push(edit);
        result.samples.push(sample);
      }
    } else if (edits && !result.page_errors) {
      stage = "edit";
      result.samples = [];
      const category = await measureEdits(page, preview, entry, edits, result.samples);
      if (category) return Object.assign(result, { stage, category });
    }
    stage = "page_error";
    if (result.page_errors) throw new Error();
    return result;
  } catch (error) {
    if (stage === "boot") throw error;
    return Object.assign(result, { stage, category: error.name === "TimeoutError" ? "timeout" : "other" });
  } finally {
    result.elapsed_ms = Math.round(performance.now() - start);
    await context.close();
  }
}

async function main() {
  const lines = createInterface({ input: process.stdin, crlfDelay: Infinity })[Symbol.asyncIterator]();
  const config = JSON.parse((await lines.next()).value);
  const base = await viewerBase(config);
  const local = path.resolve(config.viewer, "../../node_modules/.playwright");
  if (existsSync(local)) process.env.PLAYWRIGHT_BROWSERS_PATH ??= local;
  const { chromium } = createRequire(path.join(config.viewer, "package.json"))("@playwright/test");
  const browser = await chromium.launch({ downloadsPath: config.downloadsPath });
  browser.once("disconnected", disconnected);
  try {
    console.log(JSON.stringify(await boot(browser, base, config.build)));
    for await (const line of lines) {
      console.log(JSON.stringify(await inspect(browser, base, JSON.parse(line))));
    }
  } finally {
    browser.off("disconnected", disconnected);
    await browser.close();
  }
}

main().catch(error => {
  // Playwright exceptions can contain page content and local file names.
  console.error("Cannot run browser suite (" + error.name + "). Check the viewer build and Playwright.");
  process.exit(1);
});
