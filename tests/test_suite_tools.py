from __future__ import annotations

import io
import json
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from audit_repository import audit_repository  # noqa: E402
from fetch_corpus import safe_extract, sha256  # noqa: E402
from manifest import ManifestError, read_manifest, select_cases, validate_manifest  # noqa: E402
from run_suite import unexpected_findings, write_summary  # noqa: E402


class ManifestTests(unittest.TestCase):
    def test_repository_manifest_is_valid_and_separates_smoke_tier(self) -> None:
        payload = read_manifest(ROOT / "corpus" / "famous-arxiv-non-cc0.json")
        smoke = select_cases(payload, "smoke", set())
        full = select_cases(payload, "full", set())
        self.assertGreaterEqual(len(full), 7)
        self.assertGreaterEqual(len(smoke), 3)
        self.assertLess(len(smoke), len(full))
        self.assertTrue(all(case["redistribution"] == "remote_only" for case in full))

    def test_manifest_rejects_unpinned_or_redistributable_artifact(self) -> None:
        payload = json.loads(
            (ROOT / "corpus" / "famous-arxiv-non-cc0.json").read_text(encoding="utf-8")
        )
        payload["cases"][0]["redistribution"] = "vendored"
        payload["cases"][0]["source_url"] = "https://arxiv.org/e-print/1706.03762"
        with self.assertRaises(ManifestError):
            validate_manifest(payload)


class RepositoryAuditTests(unittest.TestCase):
    def test_audit_rejects_disguised_and_named_paper_artifacts(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "paper.tex").write_text("paper", encoding="utf-8")
            (root / "payload.bin").write_bytes(b"%PDF-1.7\n")
            findings = audit_repository(root, [Path("paper.tex"), Path("payload.bin")])
            self.assertTrue(any("paper.tex" in finding for finding in findings))
            self.assertTrue(any("tracked PDF artifact" in finding for finding in findings))

    def test_audit_accepts_harness_source_and_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "manifest.json").write_text("{}", encoding="utf-8")
            (root / "harness.py").write_text("pass\n", encoding="utf-8")
            self.assertEqual(
                audit_repository(root, [Path("manifest.json"), Path("harness.py")]), []
            )


class ExtractionTests(unittest.TestCase):
    def test_safe_extract_writes_regular_files_and_marker(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive = root / "source.tar"
            content = b"\\documentclass{article}\n"
            with tarfile.open(archive, "w") as output:
                member = tarfile.TarInfo("main.tex")
                member.size = len(content)
                output.addfile(member, io.BytesIO(content))
            target = root / "source"
            safe_extract(archive, target, "main.tex", False)
            self.assertEqual((target / "main.tex").read_bytes(), content)
            self.assertEqual(
                (target / ".latexd-tests-source-sha256").read_text(encoding="ascii").strip(),
                sha256(archive),
            )

    def test_safe_extract_rejects_path_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive = root / "source.tar"
            with tarfile.open(archive, "w") as output:
                member = tarfile.TarInfo("../escape.tex")
                member.size = 1
                output.addfile(member, io.BytesIO(b"x"))
            with self.assertRaisesRegex(ValueError, "unsafe archive member path"):
                safe_extract(archive, root / "source", "main.tex", False)

    def test_safe_extract_rejects_symbolic_links(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive = root / "source.tar"
            with tarfile.open(archive, "w") as output:
                member = tarfile.TarInfo("main.tex")
                member.type = tarfile.SYMTYPE
                member.linkname = "/etc/passwd"
                output.addfile(member)
            with self.assertRaisesRegex(ValueError, "unsupported archive member type"):
                safe_extract(archive, root / "source", "main.tex", False)


class SummaryTests(unittest.TestCase):
    def test_summary_does_not_copy_paths_or_extracted_text(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "summary.json"
            write_summary(
                {
                    "strict": True,
                    "cases": [
                        {
                            "arxiv_id": "1706.03762",
                            "title": "Attention Is All You Need",
                            "internal_text": "/private/article.txt",
                            "missing_token_sample": ["copyrighted", "sample"],
                            "metric_findings": [],
                        }
                    ],
                },
                output,
            )
            summary = output.read_text(encoding="utf-8")
            self.assertNotIn("/private/article.txt", summary)
            self.assertNotIn("copyrighted", summary)

    def test_known_findings_allow_improvements_but_reject_new_regressions(self) -> None:
        case = {"allowed_findings": ["build_failed"]}
        self.assertEqual(unexpected_findings(case, {"metric_findings": []}), set())
        self.assertEqual(
            unexpected_findings(case, {"metric_findings": ["timed_out"]}), {"timed_out"}
        )


if __name__ == "__main__":
    unittest.main()
