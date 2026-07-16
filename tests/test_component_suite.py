from __future__ import annotations

import json
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from audit_repository import audit_repository  # noqa: E402
from component_manifest import (  # noqa: E402
    ComponentManifestError,
    read_component_manifest,
    select_component_cases,
    validate_component_manifest,
)
from pdf_diff import GrayscaleRaster, compare_pdfs  # noqa: E402
from run_component_suite import (  # noqa: E402
    evaluate_render_layers,
    observed_render_layers,
    resolve_named_executable,
)


class ComponentManifestTests(unittest.TestCase):
    def test_repository_manifest_covers_distinct_component_categories(self) -> None:
        payload = read_component_manifest(ROOT / "fixtures" / "components" / "manifest.json")
        cases = select_component_cases(payload, "smoke", set())
        categories = {str(case["category"]) for case in cases}
        self.assertGreaterEqual(len(cases), 17)
        self.assertIn("table-resizebox", {str(case["id"]) for case in cases})
        self.assertTrue(
            {"text", "structure", "lists", "math", "tables", "citations", "layout"}
            <= categories
        )

    def test_manifest_rejects_sources_outside_owned_fixture_root(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "paper.tex"
            source.write_text("% SPDX-License-Identifier: MIT\n", encoding="utf-8")
            payload = {
                "schema_version": 1,
                "suite_license": "MIT",
                "fixture_policy": "vendored_mit_sources",
                "cases": [
                    {
                        "id": "escape",
                        "title": "Escape",
                        "category": "text",
                        "source": "paper.tex",
                    }
                ],
            }
            with self.assertRaisesRegex(ComponentManifestError, "fixtures/components"):
                validate_component_manifest(payload, repository_root=root)

    def test_manifest_rejects_invalid_thresholds(self) -> None:
        payload = json.loads(
            (ROOT / "fixtures" / "components" / "manifest.json").read_text(
                encoding="utf-8"
            )
        )
        payload["cases"][0]["min_mean_page_ink_iou"] = 1.01
        with self.assertRaisesRegex(ComponentManifestError, "must be between 0 and 1"):
            validate_component_manifest(payload)

    def test_fixtures_pin_pdf_media_box_and_meaningful_raster_floor(self) -> None:
        payload = read_component_manifest(
            ROOT / "fixtures" / "components" / "manifest.json"
        )
        for case in payload["cases"]:
            source = (ROOT / case["source"]).read_text(encoding="utf-8")
            self.assertIn("\\pdfpagewidth=\\paperwidth", source, case["id"])
            self.assertIn("\\pdfpageheight=\\paperheight", source, case["id"])
            self.assertGreaterEqual(case["min_page_ink_iou"], 0.035, case["id"])
            self.assertGreaterEqual(case["min_mean_page_ink_iou"], 0.035, case["id"])

    def test_display_math_pins_high_fidelity_raster_floor(self) -> None:
        payload = read_component_manifest(
            ROOT / "fixtures" / "components" / "manifest.json"
        )
        display_math = next(
            case for case in payload["cases"] if case["id"] == "display-math"
        )
        self.assertGreaterEqual(display_math["min_page_ink_iou"], 0.9)
        self.assertGreaterEqual(display_math["min_mean_page_ink_iou"], 0.9)


class ComponentLayerTests(unittest.TestCase):
    def test_layer_observation_reads_each_stable_render_boundary(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            (output / "events.json").write_text(
                json.dumps({"events": [{"event": {"kind": "heading"}}]})
            )
            (output / "document-ir.json").write_text(
                json.dumps({"blocks": [{"kind": "heading"}]})
            )
            (output / "page-display-list.json").write_text(
                json.dumps([{"ops": [{"kind": "text_run"}, "save"]}])
            )
            self.assertEqual(
                observed_render_layers(output),
                {
                    "event_kinds": ["heading"],
                    "ir_block_kinds": ["heading"],
                    "draw_ops": ["save", "text_run"],
                },
            )

    def test_layer_contract_localizes_missing_and_fallback_output(self) -> None:
        case = {
            "expected_event_kinds": ["heading", "text"],
            "expected_ir_block_kinds": ["heading"],
            "expected_draw_ops": ["text_run", "named_destination"],
            "forbidden_event_kinds": ["raw_fallback"],
            "forbidden_ir_block_kinds": ["raw_fallback"],
        }
        observed = {
            "event_kinds": ["heading", "raw_fallback"],
            "ir_block_kinds": ["heading", "raw_fallback"],
            "draw_ops": ["text_run"],
        }
        self.assertEqual(
            evaluate_render_layers(case, observed),
            [
                "missing_event_kind:text",
                "missing_draw_op:named_destination",
                "forbidden_event_kind:raw_fallback",
                "forbidden_ir_block_kind:raw_fallback",
            ],
        )


class ComponentArtifactTests(unittest.TestCase):
    def test_named_executable_keeps_tex_format_selecting_symlink_name(self) -> None:
        with patch("run_component_suite.shutil.which", return_value="/usr/bin/pdflatex"):
            self.assertEqual(resolve_named_executable("pdflatex"), Path("/usr/bin/pdflatex"))

    def test_pdf_comparison_retains_viewable_page_and_diff_pngs(self) -> None:
        latexd = GrayscaleRaster(2, 1, bytes([0, 255]))
        pdflatex = GrayscaleRaster(2, 1, bytes([255, 0]))
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            with (
                patch("pdf_diff.pdf_page_count", side_effect=[1, 1]),
                patch("pdf_diff.rasterize_pages", side_effect=[[latexd], [pdflatex]]),
                patch("pdf_diff.normalized_pdf_tokens", side_effect=[["a"], ["a"]]),
            ):
                comparison = compare_pdfs(
                    Path("latexd.pdf"),
                    Path("pdflatex.pdf"),
                    artifact_dir=output,
                    raster_dpi=36,
                )

            artifacts = comparison["all_pages_raster"]["pages"][0]["artifacts"]
            self.assertEqual(
                set(artifacts), {"latexd", "pdflatex", "diff"}
            )
            for name in artifacts.values():
                payload = (output / name).read_bytes()
                self.assertTrue(payload.startswith(b"\x89PNG\r\n\x1a\n"))
                self.assertEqual(struct.unpack(">II", payload[16:24]), (2, 1))

    def test_repository_audit_allows_only_small_mit_component_tex_sources(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            fixture = root / "fixtures" / "components" / "owned.tex"
            fixture.parent.mkdir(parents=True)
            fixture.write_text(
                "% SPDX-License-Identifier: MIT\n\\documentclass{article}\n",
                encoding="utf-8",
            )
            unowned = fixture.with_name("unowned.tex")
            unowned.write_text("\\documentclass{article}\n", encoding="utf-8")
            findings = audit_repository(
                root,
                [
                    Path("fixtures/components/owned.tex"),
                    Path("fixtures/components/unowned.tex"),
                ],
            )
            self.assertFalse(
                any("fixtures/components/owned.tex" in item for item in findings)
            )
            self.assertTrue(
                any("fixtures/components/unowned.tex" in item for item in findings)
            )


if __name__ == "__main__":
    unittest.main()
