// Use an exact source span on a rendered word. Neither document text nor
// the selected path is copied into the metrics returned by the worker.
async function findWord(slot, entry) {
  const editor = document.querySelector("textarea");
  let attempts = 0;
  for (const node of slot.querySelectorAll("svg a > [data-source-key][data-text-rendering]")) {
    const key = /^(.*):(\d+):(\d+)$/.exec(node.dataset.sourceKey);
    const text = node.dataset.textContent ?? node.textContent;
    if (!key || (key[1] !== entry && !/\.tex$/i.test(key[1])) || !/^[A-Za-z]{4,24}$/.test(text)) continue;
    if (!node.getBoundingClientRect().width) continue;
    if (++attempts > 32) break;
    // Use the viewer's selection because the browser normalizes newlines.
    node.scrollIntoView({ block: "center", behavior: "instant" });
    node.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
    await new Promise(resolve => requestAnimationFrame(resolve));
    const offset = editor.selectionStart;
    if (document.activeElement === editor && editor.value[offset - 1] !== "\\"
        && editor.value.slice(offset, editor.selectionEnd) === text) {
      return { offset, length: text.length };
    }
  }
}

// Verify the edited word itself, even if other pages changed at the same time.
function markerVisible(preview, marker) {
  const clip = preview.getBoundingClientRect();
  for (const node of preview.querySelectorAll("svg a > [data-text-rendering]")) {
    if ((node.dataset.textContent ?? node.textContent) !== marker) continue;
    const box = node.getBoundingClientRect();
    if (Math.min(box.bottom, clip.bottom, innerHeight) > Math.max(box.top, clip.top, 0)
        && Math.min(box.right, clip.right, innerWidth) > Math.max(box.left, clip.left, 0)) return true;
  }
  return false;
}

const exclusions = new Set(["failed", "superseded", "unchanged", "notVisible", "timedOut"]);

// Allow the viewer's 120 s WASI compile and 30 s commit/paint deadlines
// plus two seconds for polling. Python still bounds the whole attempt.
export async function editSample(page, preview, revision, i, result) {
  await page.waitForFunction(() => !window.latexdPreviewLatency().pending, null, { timeout: 152_000 });
  const trace = await page.evaluate(() => window.latexdPreviewLatency());
  const rejected = Object.entries(trace.excluded).filter(([, count]) => count);
  if (rejected.length) {
    const [[reason, count]] = rejected;
    if (rejected.length === 1 && exclusions.has(reason) && Number.isSafeInteger(count) && count > 0) {
      result.edit_exclusion = reason;
    }
    return null;
  }
  const sample = trace.samples[i];
  if (trace.pending || trace.samples.length !== i + 1 || sample?.mode !== "wasi" || sample.inputs !== 1
      || !Number.isSafeInteger(sample.revision) || sample.revision <= revision
      || sample.revision !== Number(await preview.getAttribute("data-build-revision"))) return null;
  const times = [sample.editToSubmitMs, sample.submitToCommitMs,
    sample.commitToVisibleMs, sample.editToVisibleMs];
  return [sample.revision, ...times.map(value => Math.round(value * 1000))];
}

export async function measureEdits(page, preview, entry, count, result) {
  const editor = page.locator("textarea");
  const pages = preview.locator(".display-list-page");
  const size = await pages.count();
  let target;
  // A title page may contain only generated content. Choose the target
  // before typing and never restart an edit sequence to obtain a sample.
  // Preserve the original three choices first. Front matter, graphics or
  // bibliography-only pages can have no selectable words. Bound discovery
  // independently of the size of the project.
  const indices = new Set([
    0, Math.floor(size / 2), size - 1, 1, 2, size - 2,
    Math.floor(size / 4), Math.floor(3 * size / 4)
  ]);
  for (const index of indices) {
    if (index < 0 || index >= size) continue;
    const slot = pages.nth(index);
    await slot.evaluate(element => element.scrollIntoView({ block: "center", behavior: "instant" }));
    await page.waitForFunction(index =>
      document.querySelectorAll(".display-list-page")[index]?.dataset.pageRendered !== "false", index);
    target = await slot.evaluate(findWord, entry);
    if (target) break;
  }
  if (!target) return "no_target";
  await editor.focus();
  let revision = Number(await preview.getAttribute("data-build-revision"));
  for (let i = 0; i < count; i++) {
    const marker = "LatexdProbe" + String.fromCharCode(65 + i);
    if (await preview.evaluate(markerVisible, marker)) return "ambiguous";
    await editor.evaluate((node, { offset, length }) => {
      node.setSelectionRange(offset, offset + length);
    }, target);
    await page.keyboard.insertText(marker);
    target.length = marker.length;
    const sample = await editSample(page, preview, revision, i, result);
    if (!sample) return "excluded";
    if (!await preview.evaluate(markerVisible, marker)) return "not_visible";
    result.samples.push(sample);
    revision = sample[0];
  }
}
