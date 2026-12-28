// Advance a fake clock across the old wait, both viewer deadlines and the
// harness's polling allowance without spending minutes in unit tests.
import assert from "node:assert/strict";
import { editSample } from "../scripts/browser_edits.mjs";

async function probe({ elapsed = 45_000, sample = {}, current = 3, excluded = {}, stale = false } = {}) {
  let now = 0;
  const record = {
    mode: "wasi", inputs: 1, revision: 3,
    editToSubmitMs: 1, submitToCommitMs: elapsed - 3, commitToVisibleMs: 2, editToVisibleMs: elapsed,
    ...sample,
  };
  globalThis.window = {
    latexdPreviewLatency: () => ({
      pending: now < elapsed, excluded,
      samples: now < elapsed || stale ? [] : [record],
    }),
  };
  const page = {
    async waitForFunction(ready, arg, { timeout }) {
      assert.equal(timeout, 152_000);
      for (const instant of [0, 32_001, Math.min(elapsed, timeout)]) {
        now = instant;
        if (ready(arg)) return;
      }
      throw Object.assign(new Error("clock expired"), { name: "TimeoutError" });
    },
    async evaluate(fn) { return fn(); },
  };
  const preview = { async getAttribute() { return String(current); } };
  const evidence = {};
  const value = await editSample(page, preview, 2, 0, evidence);
  return { value, evidence };
}

assert.deepEqual((await probe()).value, [3, 1000, 44997000, 2000, 45000000]);
assert.equal((await probe({ elapsed: 150_000 })).value.at(-1), 150000000);
await assert.rejects(probe({ elapsed: 152_001 }), { name: "TimeoutError" });
for (const reason of ["failed", "superseded", "unchanged", "notVisible", "timedOut"]) {
  assert.deepEqual(await probe({ excluded: { [reason]: 1 }, stale: true }), {
    value: null, evidence: { edit_exclusion: reason },
  });
}
for (const options of [
  { stale: true }, { current: 4 }, { current: 2, sample: { revision: 2 } },
  { sample: { inputs: 2 } }, { sample: { mode: "daemon" } },
  { excluded: { failed: 1, unchanged: 1 } }, { excluded: { private: 1 } },
]) {
  assert.deepEqual(await probe(options), { value: null, evidence: {} });
}
