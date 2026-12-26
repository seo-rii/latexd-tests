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
    evaluate_pdf_navigation,
    evaluate_render_layers,
    observed_render_layers,
    resolve_named_executable,
    source_anchors,
)


class ComponentManifestTests(unittest.TestCase):
    def test_repository_manifest_covers_distinct_component_categories(self) -> None:
        payload = read_component_manifest(ROOT / "fixtures" / "components" / "manifest.json")
        cases = select_component_cases(payload, "smoke", set())
        categories = {str(case["category"]) for case in cases}
        self.assertGreaterEqual(len(cases), 19)
        self.assertTrue(
            {"forced-break-labels", "included-navigation"}
            <= {str(case["id"]) for case in cases}
        )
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

    def test_companion_inputs_must_be_small_declared_mit_sources(self) -> None:
        payload = read_component_manifest(ROOT / "fixtures/components/manifest.json")
        case = next(case for case in payload["cases"] if case["id"] == "included-navigation")
        payload["cases"] = [case]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            main = root / case["source"]
            main.parent.mkdir(parents=True)
            main.write_bytes((ROOT / case["source"]).read_bytes())
            companion = root / case["inputs"][0]
            companion.write_text("unlicensed")
            with self.assertRaisesRegex(ComponentManifestError, "MIT SPDX"):
                validate_component_manifest(payload, repository_root=root)
            companion.write_bytes(b"% SPDX-License-Identifier: MIT\n" + b"A" * 16384)
            with self.assertRaisesRegex(ComponentManifestError, "unsafe fixture"):
                validate_component_manifest(payload, repository_root=root)
            companion.write_bytes((ROOT / case["inputs"][0]).read_bytes())
            validate_component_manifest(payload, repository_root=root)
            for inputs in [
                ["fixtures/components/../outside.tex"],
                [case["source"]],
                case["inputs"] * 2,
                [],
            ]:
                with self.subTest(inputs=inputs), self.assertRaises(ComponentManifestError):
                    validate_component_manifest(
                        {**payload, "cases": [{**case, "inputs": inputs}]},
                        repository_root=root,
                    )

    def test_manifest_rejects_unrecognized_breaks_and_ambiguous_anchors(self) -> None:
        payload = read_component_manifest(ROOT / "fixtures/components/manifest.json")
        case = next(case for case in payload["cases"] if case["id"] == "forced-break-labels")
        anchor = case["expected_source_anchors"][0]
        for change in [
            {"expected_page_breaks": ["typo"]},
            {"expected_source_anchors": [anchor, anchor]},
            {"expected_source_anchors": [{**anchor, "page": 0}]},
            {"expected_source_anchors": [{**anchor, "file": "../other.tex"}]},
        ]:
            with self.subTest(change=change), self.assertRaises(ComponentManifestError):
                validate_component_manifest({**payload, "cases": [{**case, **change}]})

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
    def test_navigation_requires_distinct_display_page_ids_and_pdf_page_parity(self) -> None:
        case = {"expected_page_breaks": ["new_page"]}
        observed = {
            "event_kinds": [],
            "ir_block_kinds": [],
            "draw_ops": [],
            "event_page_breaks": ["new_page"],
            "ir_page_breaks": ["new_page"],
            "page_ids": ["first", "second"],
        }
        self.assertEqual(evaluate_render_layers(case, observed), [])
        for ids in (["first", "first"], ["first", ""], [None, "second"], []):
            with self.subTest(ids=ids):
                self.assertEqual(
                    evaluate_render_layers(case, {**observed, "page_ids": ids}),
                    ["invalid_display_page_ids"],
                )
        self.assertEqual(
            evaluate_pdf_navigation(case, observed, Path("a.pdf"), Path("b.pdf"), 3),
            ["display_pdf_page_count_mismatch"],
        )

    def test_pdf_navigation_tracks_each_named_destination_and_heading_across_pages(self) -> None:
        case = {
            "expected_source_anchors": [
                {"page": 1, "file": "main.tex", "text": "North Harbor", "label": "sec:north"},
                {"page": 2, "file": "child.tex", "text": "South Harbor", "label": "sec:south"},
            ]
        }
        titles = b"1 North\nHarbor\n\f2 South Harbor\n\f"
        swapped = b"1 South Harbor\n\f2 North Harbor\n\f"
        destinations = (
            b'Page  Destination                 Name\n'
            b'   1 [ XYZ   75  623 null      ] "sec:north"\n'
            b'   2 [ XYZ   75  623 null      ] "sec:south"\n'
        )
        observed = {
            "page_ids": ["one", "two"],
            "destination_points": [
                {"page": 1, "file": "main.tex", "label": "sec:north", "pdf_x": 75, "pdf_y": 623},
                {"page": 2, "file": "child.tex", "label": "sec:south", "pdf_x": 75, "pdf_y": 623},
            ],
        }

        def findings(
            names: bytes = destinations, latexd: bytes = titles, pdflatex: bytes = titles
        ) -> list[str]:
            def poppler(command: list[str]) -> bytes:
                if command == ["pdfinfo", "-dests", "a.pdf"]:
                    return names
                self.assertEqual(command[0], "pdftotext")
                return {"a.pdf": latexd, "b.pdf": pdflatex}[command[-2]]

            with patch("run_component_suite.run_pdf_tool", side_effect=poppler):
                return evaluate_pdf_navigation(case, observed, Path("a.pdf"), Path("b.pdf"), 2)

        self.assertEqual(findings(), [])
        self.assertEqual(
            findings(names=destinations.replace(b"   2 [", b"   1 [")),
            ["pdf_destination_mismatch:2:sec:south"],
        )
        self.assertEqual(
            findings(names=destinations + b'  2 [ XYZ 1 2 null ] "sec:north"\n'),
            ["pdf_destination_mismatch:1:sec:north"],
        )
        self.assertEqual(
            findings(names=b""),
            ["pdf_destination_mismatch:1:sec:north", "pdf_destination_mismatch:2:sec:south"],
        )
        self.assertEqual(
            findings(latexd=titles.replace(b"South Harbor", b"South Harbors")),
            ["pdf_heading_mismatch:latexd:2:South Harbor"],
        )
        for renderer in ("latexd", "pdflatex"):
            with self.subTest(renderer=renderer):
                self.assertEqual(
                    findings(**{renderer: swapped}),
                    [
                        f"pdf_heading_mismatch:{renderer}:1:North Harbor",
                        f"pdf_heading_mismatch:{renderer}:2:South Harbor",
                    ],
                )

    def test_pdf_navigation_checks_xyz_for_labels_sharing_a_page(self) -> None:
        case = {
            "expected_source_anchors": [
                {"page": 1, "file": "main.tex", "text": "Map", "label": "sec:map"},
                {"page": 1, "file": "child.tex", "text": "Bend", "label": "sec:bend"},
            ]
        }
        page = {"page_id": "one", "width_pt": 612, "height_pt": 792, "ops": [], "source_spans": []}
        sources = {}
        for anchor, y in zip(case["expected_source_anchors"], (72.5, 144.2)):
            name, label = anchor["file"], anchor["label"]
            sources[name] = label.encode()
            span = {"path": name, "start_utf8": 0, "end_utf8": len(label)}
            page["source_spans"].append(span)
            page["ops"].append({
                "kind": "named_destination", "name": label, "point": {"x": 72.25, "y": y},
                "source": {"primary": {"kind": "file", **span}},
            })
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            (output / "events.json").write_text('{"events":[]}')
            (output / "document-ir.json").write_text('{"blocks":[]}')
            (output / "page-display-list.json").write_text(json.dumps([page]))
            observed = observed_render_layers(output, sources=sources)
        self.assertEqual(observed["destination_points"][0], {
            "page": 1, "file": "main.tex", "label": "sec:map", "pdf_x": 72.25, "pdf_y": 719.5,
        })

        def findings(first="XYZ 72 720 null", second="XYZ 72 648 null"):
            listing = f'1 [ {first} ] "sec:map"\n1 [ {second} ] "sec:bend"\n'.encode()
            with patch("run_component_suite.run_pdf_tool", side_effect=[listing, b"Map Bend", b"Map Bend"]):
                return evaluate_pdf_navigation(case, observed, Path("a.pdf"), Path("b.pdf"), 1)

        self.assertEqual(findings(), [])
        self.assertEqual(findings("XYZ 72.25 719.5 null"), [])
        self.assertEqual(
            findings("XYZ 72 648 null", "XYZ 72 720 null"),
            [
                "pdf_destination_xyz_mismatch:1:sec:map:expected=(72.250,719.500):actual=[XYZ 72 648 null]",
                "pdf_destination_xyz_mismatch:1:sec:bend:expected=(72.250,647.800):actual=[XYZ 72 720 null]",
            ],
        )
        for spec in ("XYZ 73 720 null", "XYZ 72 -500 null", "XYZ null 720 null", "XYZ 72 null null", "Fit"):
            with self.subTest(spec=spec):
                self.assertEqual(findings(spec), [
                    f"pdf_destination_xyz_mismatch:1:sec:map:expected=(72.250,719.500):actual=[{spec}]"
                ])
        observed["destination_points"].pop()
        self.assertEqual(findings(), ["display_destination_point_mismatch:1:sec:bend"])

    def test_page_break_kind_order_and_multiplicity_must_survive_both_layers(self) -> None:
        expected = ["new_page", "clear_page", "new_page"]
        observed = {
            "event_kinds": ["page_break"],
            "ir_block_kinds": ["page_break"],
            "draw_ops": [],
            "event_page_breaks": expected,
            "ir_page_breaks": expected,
        }
        case = {"expected_page_breaks": expected}
        self.assertEqual(evaluate_render_layers(case, observed), [])
        observed["event_page_breaks"] = expected[1:]
        observed["ir_page_breaks"] = sorted(expected)
        self.assertEqual(
            evaluate_render_layers(case, observed),
            ["event_page_breaks_mismatch", "ir_page_breaks_mismatch"],
        )

    def test_anchor_needs_the_correct_file_page_bytes_and_visible_point(self) -> None:
        contents = "길 Bend sec:bend".encode()
        sources = {"child.tex": contents, "main.tex": contents}
        page = {"width_pt": 100, "height_pt": 120, "ops": [], "source_spans": []}
        for kind, key, name, location in [
            ("text_run", "text", "Bend", "origin"),
            ("named_destination", "name", "sec:bend", "point"),
        ]:
            start = contents.index(name.encode())
            span = {"path": "child.tex", "start_utf8": start, "end_utf8": start + len(name)}
            page["source_spans"].append(span)
            page["ops"].append(
                {
                    "kind": kind,
                    key: name,
                    location: {"x": 20, "y": 25},
                    "source": {"primary": {"kind": "file", **span}},
                }
            )
        anchor = {"page": 1, "file": "child.tex", "text": "Bend", "label": "sec:bend"}
        case = {"expected_source_anchors": [anchor]}
        observed = {"event_kinds": [], "ir_block_kinds": [], "draw_ops": []}

        def findings(pages: list[dict]) -> list[str]:
            observed["source_anchors"] = source_anchors(pages, sources)
            return evaluate_render_layers(case, observed)

        self.assertEqual(findings([page]), [])
        self.assertEqual(len(findings([{"ops": []}, page])), 2)
        text = page["ops"][0]["source"]["primary"]
        text["path"] = "main.tex"
        page["source_spans"][0]["path"] = "main.tex"
        self.assertEqual(findings([page]), ["source_anchor_mismatch:child.tex:1:Bend"])
        text["path"] = page["source_spans"][0]["path"] = "child.tex"
        text["start_utf8"] = page["source_spans"][0]["start_utf8"] = 2
        self.assertEqual(findings([page]), ["source_anchor_mismatch:child.tex:1:Bend"])
        text["start_utf8"] = page["source_spans"][0]["start_utf8"] = 4
        page["ops"][1]["point"]["x"] = 101
        self.assertEqual(findings([page]), ["source_anchor_mismatch:child.tex:1:sec:bend"])
        page["ops"][1]["point"]["x"] = 20
        page["source_spans"].pop()
        self.assertEqual(findings([page]), ["source_anchor_mismatch:child.tex:1:sec:bend"])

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
                json.dumps([{"page_id": "stable", "ops": [{"kind": "text_run"}, "save"]}])
            )
            navigation = observed_render_layers(output, sources={})
            self.assertEqual(navigation["page_ids"], ["stable"])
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
        alias = ROOT / "bin" / "pdflatex"
        with (
            patch("run_component_suite.shutil.which", return_value=str(alias)),
            patch.object(Path, "resolve", return_value=alias.with_name("pdftex")),
        ):
            self.assertEqual(resolve_named_executable("pdflatex"), alias)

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
