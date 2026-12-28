// A wrapper page can have a valid SVG, page number and fallback diagnostics
// without the PDF content. Check every included image even in import mode.
import { mkdir, writeFile } from "node:fs/promises";
import path from "node:path";

import { editSample } from "./browser_edits.mjs";

// Load lazy PDF dependencies before the cache is frozen. The only project
// handled while the network is available consists of these two owned files.
export function warmIncludedPdf() {
  const input = document.querySelector('input[type="file"][webkitdirectory]');
  if (!input || !document.querySelector('.browser-preview a[download][href^="blob:"]')) return false;
  const paint = "0 0 16 16 re f\n";
  const objects = [
    "<< /Type /Catalog /Pages 2 0 R >>",
    "<< /Type /Pages /Count 1 /Kids [3 0 R] >>",
    "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 32 32] /Resources <<>> /Contents 4 0 R >>",
    "<< /Length " + paint.length + " >>\nstream\n" + paint + "endstream",
  ];
  let pdf = "%PDF-1.4\n";
  let xref = "xref\n0 5\n0000000000 65535 f \n";
  objects.forEach((object, index) => {
    xref += String(pdf.length).padStart(10, "0") + " 00000 n \n";
    pdf += (index + 1) + " 0 obj\n" + object + "\nendobj\n";
  });
  pdf += xref + "trailer\n<< /Size 5 /Root 1 0 R >>\nstartxref\n" + pdf.length + "\n%%EOF\n";
  const tex = "\\documentclass{article}\n\\usepackage{pdfpages}\n\\begin{document}\n"
    + "\\includepdf[pages=1-last]{warm.pdf}\n\\end{document}\n";
  const files = new DataTransfer();
  files.items.add(new File([tex], "main.tex"));
  files.items.add(new File([pdf], "warm.pdf", { type: "application/pdf" }));
  input.files = files.files;
  input.dispatchEvent(new Event("change", { bubbles: true }));
  return true;
}

async function checkImage(svg) {
  const images = svg.querySelectorAll("image[href]");
  if (images.length !== 1) return false;
  const image = images[0];
  const rect = image.getBoundingClientRect();
  const page = svg.getBoundingClientRect();
  const clip = svg.closest(".browser-preview").getBoundingClientRect();
  const width = Math.min(rect.right, page.right) - Math.max(rect.left, page.left);
  const height = Math.min(rect.bottom, page.bottom) - Math.max(rect.top, page.top);
  if (width < 0.9 * page.width || height < 0.9 * page.height ||
      Math.min(rect.right, clip.right, innerWidth) <= Math.max(rect.left, clip.left, 0) ||
      Math.min(rect.bottom, clip.bottom, innerHeight) <= Math.max(rect.top, clip.top, 0) ||
      !image.checkVisibility({ opacityProperty: true, visibilityProperty: true })) return false;
  const bitmap = new Image();
  bitmap.src = image.getAttribute("href");
  try {
    await bitmap.decode();
  } catch {
    return false;
  }
  return bitmap.naturalWidth >= 612 && bitmap.naturalHeight >= 792 &&
    Math.abs(bitmap.naturalWidth / bitmap.naturalHeight - 612 / 792) < 0.001;
}

// Decode Chromium's lossless screenshots in a separate blank page. The
// standard-library Python comparator only needs the same PGM as Poppler.
async function grayscale(encoded) {
  const bytes = Uint8Array.from(atob(encoded), c => c.charCodeAt(0));
  const bitmap = await createImageBitmap(new Blob([bytes], { type: "image/png" }));
  const { width, height } = bitmap;
  const ctx = new OffscreenCanvas(width, height).getContext("2d");
  ctx.drawImage(bitmap, 0, 0);
  bitmap.close();
  const rgba = ctx.getImageData(0, 0, width, height).data;
  const gray = new Uint8Array(width * height);
  for (let p = 0; p < gray.length; p++) {
    gray[p] = (77 * rgba[4 * p] + 150 * rgba[4 * p + 1] + 29 * rgba[4 * p + 2]) >> 8;
  }
  let data = "P5\n" + width + " " + height + "\n255\n";
  for (let offset = 0; offset < gray.length; offset += 8192) {
    data += String.fromCharCode(...gray.subarray(offset, offset + 8192));
  }
  return btoa(data);
}

export async function checkIncludedPdf(page, preview, link, count, proof, result, counter) {
  result[counter] = 0;
  const pages = preview.locator(".display-list-page");
  if (await pages.count() !== count) return "page_count";
  const original = page.viewportSize();
  const decoder = proof && await page.context().newPage();
  try {
    if (proof) {
      await mkdir(proof, { recursive: true });
      // Make room for a complete sheet at one CSS pixel per PDF point.
      await page.setViewportSize({ width: 1440, height: 1400 });
      const [download] = await Promise.all([page.waitForEvent("download"), link.click()]);
      try {
        if (download.url() !== await link.getAttribute("href")) return "export";
        await download.saveAs(path.join(proof, "download.pdf"));
      } finally {
        await download.delete();
      }
      // A pointer over an image activates the source highlight (opacity and shadow).
      await page.mouse.move(0, 0);
    }
    for (let index = 0; index < count; index++) {
      const svg = pages.nth(index).locator(":scope > svg");
      const previous = await svg.evaluate((node, capture) => {
        const style = node.parentElement.style;
        const saved = style.cssText;
        if (capture) {
          style.width = Math.ceil(node.viewBox.baseVal.width) + "px";
          style.height = Math.ceil(node.viewBox.baseVal.height) + "px";
        }
        node.scrollIntoView({ block: "center", behavior: "instant" });
        if (capture) {
          // Playwright rounds fractional screenshot bounds outwards. Align
          // the SVG edge so no row of background or shadow enters the image.
          const { x, y } = node.getBoundingClientRect();
          style.transform = "translate(" + (Math.round(x) - x) + "px," + (Math.round(y) - y) + "px)";
        }
        return saved;
      }, !!proof);
      await page.waitForFunction(i =>
        document.querySelectorAll(".display-list-page")[i]?.dataset.pageRendered !== "false",
        index, { timeout: 10000 });
      if (proof && await pages.nth(index).locator(".display-list-page__diagnostics li").count()) {
        return "diagnostics";
      }
      if (!await svg.evaluate(checkImage)) return "image";
      result[counter]++;
      if (proof) {
        const png = await svg.screenshot({
          animations: "disabled", scale: "css",
          style: ".browser-preview__meta, .display-list-page__number { visibility: hidden !important }",
        });
        await svg.evaluate((node, saved) => node.parentElement.style.cssText = saved, previous);
        const pgm = await decoder.evaluate(grayscale, png.toString("base64"));
        await writeFile(path.join(proof, "preview-" + (index + 1) + ".pgm"), Buffer.from(pgm, "base64"));
      }
    }
  } finally {
    if (proof) {
      await decoder.close();
      await page.setViewportSize(original);
    }
  }
}

// Dropping a page alone just moves existing page IDs. Alternating the
// duplicated sheet changes the second visible occurrence on every edit.
function selection(index) {
  return index % 2 ? "{2,2-last}" : "{3,3-last}";
}

export async function editIncludedPdf(page, preview, index, result) {
  const editor = page.locator("textarea");
  const second = preview.locator(".display-list-page").nth(1).locator(":scope > svg");
  await second.evaluate(svg => svg.scrollIntoView({ block: "center", behavior: "instant" }));
  await second.locator("image[href]").waitFor({ state: "visible", timeout: 10000 });
  await editor.focus();
  const expected = index ? selection(index - 1) : "1-last";
  if (!await editor.evaluate((node, expected) => {
    const matches = [...node.value.matchAll(/\\includepdf\s*\[\s*pages\s*=\s*([^\s\]]+)\s*\]/g)];
    if (matches.length !== 1 || matches[0][1] !== expected) return false;
    const start = matches[0].index + matches[0][0].indexOf(expected);
    node.setSelectionRange(start, start + expected.length);
    return node.value.slice(node.selectionStart, node.selectionEnd) === expected;
  }, expected)) return "range_target";
  const previous = (await preview.getAttribute("data-page-ids")).split(",");
  const revision = Number(await preview.getAttribute("data-build-revision"));
  await page.keyboard.insertText(selection(index));
  const sample = await editSample(page, preview, revision, index, result);
  if (!sample) return "range_excluded";
  const current = (await preview.getAttribute("data-page-ids")).split(",");
  if (current.length !== previous.length + (index % 2 ? 1 : -1) || previous.includes(current[1]) ||
      !await second.evaluate(checkImage)) return "range_visibility";
  return sample;
}
