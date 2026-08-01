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


if __name__ == "__main__":
    unittest.main()
