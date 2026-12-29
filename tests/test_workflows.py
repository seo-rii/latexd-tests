from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


class WorkflowContractTests(unittest.TestCase):
    def test_licensed_corpus_installs_computer_modern_fonts(self) -> None:
        workflow = (ROOT / ".github" / "workflows" / "_test-latexd.yml").read_text(
            encoding="utf-8"
        )

        self.assertIn("texlive-fonts-recommended", workflow)
        self.assertIn('kpsewhich cmr10.tfm', workflow)
        self.assertIn('kpsewhich cmr10.pfb', workflow)

    def workflow(self, name: str) -> str:
        return (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")

    def test_weekly_browser_run_covers_every_shard_with_one_build(self) -> None:
        workflow = self.workflow("browser-corpus.yml")

        self.assertIn("  schedule:\n", workflow)
        self.assertIn("shard: [0, 1, 2, 3, 4, 5, 6, 7, 8, 9]", workflow)
        self.assertEqual(workflow.count('--shard-index "${{ matrix.shard }}" --shard-count 10'), 2)
        self.assertEqual(workflow.count("run: pnpm -C latexd/web build"), 1)
        self.assertIn('--expected-sha256 "$WASI_SHA256" --strict --require-automatic', workflow)
        self.assertIn("--verify-page-geometry --visible-edits 2", workflow)
        self.assertIn("expected_sha256: ${{ needs.build.outputs.wasi_sha256 }}", workflow)

    def test_published_viewer_is_checked_against_an_exact_module(self) -> None:
        workflow = self.workflow("_check-viewer.yml")

        self.assertIn("wasi/latexd-wasi-$EXPECTED_SHA256.gzip.bin", workflow)
        self.assertIn('--url "$VIEWER_URL" --expected-sha256 "$EXPECTED_SHA256"', workflow)

    def test_holdout_is_manual_and_uploads_totals_only(self) -> None:
        workflow = self.workflow("holdout.yml")

        triggers = workflow.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
        self.assertEqual(
            [line for line in triggers.splitlines() if line[:2] == "  " and line[2] != " "],
            ["  workflow_dispatch:"],
        )
        self.assertEqual(workflow.count("actions/upload-artifact"), 1)
        self.assertIn("path: ${{ runner.temp }}/holdout.json\n", workflow)

    def test_engine_comparison_is_manual_and_uploads_counts_only(self) -> None:
        workflow = self.workflow("engine-comparison.yml")
        self.assertIn(" feynmf ", workflow)
        self.assertIn("kpsewhich feynmp.sty", workflow)

        triggers = workflow.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
        self.assertEqual(
            [line for line in triggers.splitlines() if line[:2] == "  " and line[2] != " "],
            ["  workflow_dispatch:"],
        )
        self.assertIn("selection=(--manifest suite/corpus/holdout.json)", workflow)
        self.assertEqual(workflow.count("actions/upload-artifact"), 1)
        self.assertIn("path: ${{ runner.temp }}/engine-comparison.json\n", workflow)


if __name__ == "__main__":
    unittest.main()
