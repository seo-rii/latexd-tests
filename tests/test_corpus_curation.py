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

from refresh_licensed_manifest import detect_toplevel, read_seed  # noqa: E402


class CurationSeedTests(unittest.TestCase):
    def test_seed_and_generated_manifest_cover_the_same_hundred_papers(self) -> None:
        seed, selected = read_seed(ROOT / "corpus" / "famous-arxiv-non-cc0.seed.json")
        manifest = json.loads(
            (ROOT / "corpus" / "famous-arxiv-non-cc0.json").read_text(encoding="utf-8")
        )
        expected = [(field, arxiv_id) for field, arxiv_id in selected]
        actual = [(case["field"], case["arxiv_id"]) for case in manifest["cases"]]
        self.assertEqual(actual, expected)
        self.assertEqual(len(actual), 100)
        self.assertEqual(len({arxiv_id for _, arxiv_id in actual}), 100)
        self.assertEqual(
            {case["arxiv_id"] for case in manifest["cases"] if case["ci_tier"] == "smoke"},
            set(seed["smoke_ids"]),
        )

    def test_seed_rejects_unsafe_toplevel_override(self) -> None:
        seed = json.loads(
            (ROOT / "corpus" / "famous-arxiv-non-cc0.seed.json").read_text(
                encoding="utf-8"
            )
        )
        seed["overrides"]["1703.03400"]["toplevel"] = "../escape.tex"
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "seed.json"
            path.write_text(json.dumps(seed), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "safe path"):
                read_seed(path)

    def test_toplevel_detection_prefers_root_main_document(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            archive = Path(temporary) / "source.tar"
            files = {
                "sections/introduction.tex": b"Section text\n",
                "supplement.tex": (
                    b"\\documentclass{article}\n"
                    b"\\begin{document}\nSupplement\n\\end{document}\n"
                ),
                "main.tex": (
                    b"\\documentclass{article}\n"
                    b"\\title{Main paper}\n"
                    b"\\begin{document}\nPaper\n\\end{document}\n"
                ),
            }
            with tarfile.open(archive, "w") as output:
                for name, content in files.items():
                    member = tarfile.TarInfo(name)
                    member.size = len(content)
                    output.addfile(member, io.BytesIO(content))
            self.assertEqual(detect_toplevel(archive, None), "main.tex")
            self.assertEqual(detect_toplevel(archive, "supplement.tex"), "supplement.tex")

    def test_toplevel_detection_rejects_pdf_only_source(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "source"
            source.write_bytes(b"%PDF-1.7\n")
            with self.assertRaisesRegex(ValueError, "PDF instead of TeX"):
                detect_toplevel(source, None)

    def test_toplevel_detection_accepts_latex_209_documentstyle(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "source"
            source.write_bytes(
                b"\\documentstyle[12pt]{article}\n"
                b"\\begin{document}\nLegacy paper\n\\end{document}\n"
            )
            self.assertEqual(detect_toplevel(source, None), "main.tex")

    def test_toplevel_detection_uses_official_title_in_multi_document_archive(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            archive = Path(temporary) / "source.tar"
            files = {
                "old_notes.tex": (
                    b"\\documentclass{article}\n"
                    b"\\title{Unrelated Old Notes}\n"
                    b"\\begin{document}\nDraft\n\\end{document}\n"
                ),
                "conference.tex": (
                    b"\\documentclass{article}\n"
                    b"\\icmltitle{Model-Agnostic Meta-Learning for Fast Adaptation}\n"
                    b"\\begin{document}\nPaper\n\\end{document}\n"
                ),
            }
            with tarfile.open(archive, "w") as output:
                for name, content in files.items():
                    member = tarfile.TarInfo(name)
                    member.size = len(content)
                    output.addfile(member, io.BytesIO(content))
            self.assertEqual(
                detect_toplevel(
                    archive,
                    None,
                    "Model-Agnostic Meta-Learning for Fast Adaptation",
                ),
                "conference.tex",
            )


if __name__ == "__main__":
    unittest.main()
