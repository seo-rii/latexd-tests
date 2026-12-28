// Compare physical page sizes on the same revision. Only bounded numerical
// evidence or a fixed failure category can cross the worker pipe.
import { execFile } from "node:child_process";
import { stat } from "node:fs/promises";
import path from "node:path";
import { promisify } from "node:util";

const run = promisify(execFile);

function previewSizes(root, count) {
  const raw = root.dataset.pageSizes;
  const slots = root.querySelectorAll(".display-list-page");
  if (!raw || raw.length > count * 64 || slots.length !== count) return null;
  const sizes = raw.split(",");
  if (sizes.length !== count) return null;
  const out = [];
  for (const [i, slot] of slots.entries()) {
    const match = /^(\d+(?:\.\d+)?)x(\d+(?:\.\d+)?)$/.exec(sizes[i]);
    const sheets = slot.querySelectorAll(":scope > svg");
    if (!match || sheets.length !== 1) return null;
    const { width, height } = sheets[0].viewBox.baseVal;
    const values = [Number(match[1]), Number(match[2]), width, height];
    if (!values.every(n => Number.isFinite(n) && n > 0 && n <= 100000)) return null;
    out.push(values);
  }
  return out;
}

function compareSizes(sizes, info) {
  const counts = [...info.matchAll(/^Pages:[ \t]+(\d+)[ \t]*$/gm)];
  if (counts.length !== 1 || Number(counts[0][1]) !== sizes.length) return "page_count";
  const boxes = [...info.matchAll(/^Page +(\d+) size: +(\d+(?:\.\d+)?) x (\d+(?:\.\d+)?) pts\b/gm)];
  const rotations = [...info.matchAll(/^Page +(\d+) rot: +(\d+)[ \t]*$/gm)];
  if (boxes.length !== sizes.length || rotations.length !== sizes.length) return "pdfinfo";
  let worst = 0;
  for (const [i, [width, height, svgWidth, svgHeight]] of sizes.entries()) {
    const rotation = Number(rotations[i][2]);
    if (Number(boxes[i][1]) !== i + 1 || Number(rotations[i][1]) !== i + 1 ||
        ![0, 90, 180, 270].includes(rotation)) return "pdfinfo";
    let w = Number(boxes[i][2]);
    let h = Number(boxes[i][3]);
    if (!(w > 0 && h > 0 && w <= 100000 && h <= 100000)) return "pdfinfo";
    if (rotation === 90 || rotation === 270) [w, h] = [h, w];
    // Bound every pair, including metadata vs SVG when the PDF lies between them.
    worst = Math.max(worst,
      Math.max(w, width, svgWidth) - Math.min(w, width, svgWidth),
      Math.max(h, height, svgHeight) - Math.min(h, height, svgHeight));
  }
  if (worst > 0.05) return "dimensions";
  return { pages: boxes.length, max_error_pt: Number(worst.toFixed(6)) };
}

export async function checkPageGeometry(page, preview, link, count, bytes, proof) {
  if (!Number.isSafeInteger(count) || count < 1 || count > 1024 ||
      !Number.isSafeInteger(bytes) || bytes <= 256 || bytes > 128 * 1024 * 1024) return "limit";
  const sizes = await preview.evaluate(previewSizes, count);
  if (!sizes) return "metadata";

  // The included-PDF proof already clicked Download PDF for this revision.
  // Other projects need only Playwright's temporary file, never a second copy.
  let download;
  try {
    let file;
    if (proof) {
      file = path.join(proof, "download.pdf");
    } else {
      const href = await link.getAttribute("href");
      [download] = await Promise.all([page.waitForEvent("download", { timeout: 10000 }), link.click()]);
      if (!href?.startsWith("blob:") || download.url() !== href) return "download";
      file = await download.path();
    }
    if (!file || (await stat(file)).size !== bytes) return "download";
    try {
      const { stdout, stderr } = await run("pdfinfo", ["-f", "1", "-l", String(count), file], {
        env: { ...process.env, LC_ALL: "C" }, windowsHide: true, timeout: 10000, maxBuffer: 1024 * 1024,
      });
      return stderr.trim() ? "pdfinfo" : compareSizes(sizes, stdout);
    } catch {
      return "pdfinfo";
    }
  } finally {
    await download?.delete();
  }
}
