import json
import io
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from pathlib import Path
import check_submission
import check_submission
from quote_desk.cli import main as cli_main

from quote_desk.config import RfqSpec, load_config
from quote_desk.errors import ReferenceDataError, SchemaError, SourceReadError
from quote_desk.matching import ProductMatcher
from quote_desk.models import ExtractedLine, validate_draft
from quote_desk.pipeline import build_pipeline
from quote_desk.readers import read_forwarded_text, read_image_stub, read_messy_text, read_pdf, read_text, read_xlsx
from quote_desk.repositories import ProductRepository

ROOT = Path(__file__).resolve().parents[1]


class SchemaTests(unittest.TestCase):
    def test_valid_draft_accepts_null_unmatched_line(self):
        value = {"rfq_id": "case", "customer_id": None, "customer_name": None, "lines": [{
            "line": 1, "as_written": "unclear", "quantity": None, "unit": None,
            "ridgeline_part_number": None, "match_method": None, "confidence": None,
            "needs_review": True, "flags": ["needs_human_review"], "note": "clarify",
        }]}
        validate_draft(value, "case")

    def test_rejects_expected_answer_field_and_nonfinite_confidence(self):
        base = {"rfq_id": "case", "customer_id": None, "customer_name": None, "lines": [{
            "line": 1, "as_written": "item", "quantity": 1, "unit": "EA",
            "ridgeline_part_number": "RL000001", "match_method": "description", "confidence": 0.8,
            "needs_review": False, "flags": [],
        }]}
        bad = json.loads(json.dumps(base))
        bad["lines"][0]["expected_part_number"] = "RL000001"
        with self.assertRaises(SchemaError):
            validate_draft(bad, "case")
        bad = json.loads(json.dumps(base))
        bad["lines"][0]["line"] = 2
        with self.assertRaises(SchemaError):
            validate_draft(bad, "case")
        bad = json.loads(json.dumps(base))
        bad["lines"][0]["confidence"] = float("nan")
        with self.assertRaises(SchemaError):
            validate_draft(bad, "case")
        bad = json.loads(json.dumps(base))
        bad["lines"][0]["confidence"] = 1.1
        with self.assertRaises(SchemaError):
            validate_draft(bad, "case")


class ReaderTests(unittest.TestCase):
    def test_required_format_readers_extract_ordered_lines(self):
        text_result = read_text(ROOT / "rfqs/rfq_01_email.txt", "rfq_01_email")
        pdf_result = read_pdf(ROOT / "rfqs/rfq_02_clearwater.pdf", "rfq_02_clearwater")
        self.assertEqual(len(text_result.lines), 5)
        self.assertEqual(len(pdf_result.lines), 6)
        self.assertIn("line", text_result.lines[0].provenance)
        self.assertIn("page 1 row", pdf_result.lines[0].provenance)
        spreadsheet = read_xlsx(ROOT / "rfqs/rfq_03_tricounty.xlsx", "rfq_03_tricounty")
        self.assertEqual(len(spreadsheet.lines), 8)
        self.assertEqual(len(spreadsheet.non_item_rows), 1)

    def test_forwarded_changes_apply_without_duplicating_original_lines(self):
        result = read_forwarded_text(ROOT / "rfqs/rfq_05_forwarded_chain.txt", "rfq_05_forwarded_chain")
        self.assertEqual(len(result.lines), 3)
        self.assertIn("5 HP", result.lines[0].as_written)
        self.assertEqual(result.lines[1].quantity, 40.0)
        self.assertEqual(result.lines[2].quantity, 3.0)

    def test_messy_unknowns_and_image_stub_are_reviewable(self):
        messy = read_messy_text(ROOT / "rfqs/rfq_06_messy.txt", "rfq_06_messy")
        self.assertEqual(len(messy.lines), 6)
        self.assertTrue(messy.lines[0].hard_review)
        self.assertIsNone(messy.lines[1].quantity)
        stub = read_image_stub(ROOT / "rfqs/rfq_04_handwritten.png", "rfq_04_handwritten")
        self.assertEqual(len(stub.lines), 1)
        self.assertIn("stub", stub.lines[0].flags)

    def test_corrupt_source_raises_typed_error(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "broken.pdf"
            path.write_text("not a pdf")
            with self.assertRaises(SourceReadError):
                read_pdf(path, "broken")
            workbook_path = Path(directory) / "broken.xlsx"
            workbook_path.write_text("not a workbook")
            with self.assertRaises(SourceReadError):
                read_xlsx(workbook_path, "broken")


class RepositoryAndMatcherTests(unittest.TestCase):
    def test_invalid_reference_data_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "products.csv"
            path.write_text("part_number,description\nRL000001,item\n")
            with self.assertRaises(ReferenceDataError):
                ProductRepository(path)

    def test_duplicate_products_and_invalid_replacements_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "products.csv"
            path.write_text("part_number,description,category,unit,list_price,status,replaced_by,primary_warehouse\n"
                            "RL000001,first,Test,EA,1,active,,DAL\n"
                            "RL000001,duplicate,Test,EA,1,active,,DAL\n")
            with self.assertRaises(ReferenceDataError):
                ProductRepository(path)
            path.write_text("part_number,description,category,unit,list_price,status,replaced_by,primary_warehouse\n"
                            "RL000001,first,Test,EA,1,discontinued,RL999999,DAL\n")
            with self.assertRaises(ReferenceDataError):
                ProductRepository(path)

    def test_unknown_customer_does_not_create_a_guess(self):
        config = load_config(ROOT / "config.json")
        pipeline = build_pipeline(config)
        self.assertIsNone(pipeline.customers.find_name("Unknown Organization"))

    def test_matcher_returns_evidence_and_respects_exact_internal_code(self):
        config = load_config(ROOT / "config.json")
        pipeline = build_pipeline(config)
        line = ExtractedLine("RL159429 x 2", 2, None, match_text="RL159429")
        candidate = pipeline.matcher.match(line)
        self.assertIsNotNone(candidate)
        self.assertEqual(candidate.method, "ridgeline_part_number")
        self.assertEqual(candidate.product.part_number, "RL159429")
        self.assertGreater(candidate.confidence, 0.9)

    def test_matcher_uses_cross_reference_and_description_fallback(self):
        config = load_config(ROOT / "config.json")
        pipeline = build_pipeline(config)
        external = pipeline.matcher.match(ExtractedLine("APX-VB-B55 V-belt B55", match_text="V-belt B55"))
        descriptive = pipeline.matcher.match(ExtractedLine("6204-2RS bearings", match_text="6204-2RS bearings"))
        self.assertEqual(external.method, "cross_reference")
        self.assertEqual(descriptive.method, "description")
        self.assertTrue(0 <= external.confidence <= 1)
        self.assertTrue(0 <= descriptive.confidence <= 1)

    def test_conflicting_cross_reference_and_unsupported_description_stay_unmatched(self):
        config = load_config(ROOT / "config.json")
        pipeline = build_pipeline(config)
        duplicate = pipeline.matcher.match(ExtractedLine("NF-610338", match_text="NF-610338"))
        unsupported = pipeline.matcher.match(ExtractedLine("unlisted laboratory instrument", match_text="unlisted laboratory instrument"))
        self.assertIsNone(duplicate)
        self.assertIsNone(unsupported)

    def test_discontinued_cross_reference_returns_explicit_replacement(self):
        config = load_config(ROOT / "config.json")
        pipeline = build_pipeline(config)
        candidate = pipeline.matcher.match(ExtractedLine("APX-HF-JIC08-90 elbow"))
        self.assertIn("discontinued_replaced", candidate.review_flags)
        self.assertIn(candidate.product.part_number, candidate.note)

    def test_stale_cross_reference_confidence_is_capped_for_review(self):
        config = load_config(ROOT / "config.json")
        pipeline = build_pipeline(config)
        candidate = pipeline.matcher.match(ExtractedLine("NF-220418 brass ball valve"))
        self.assertIn("cross_reference_stale", candidate.review_flags)
        self.assertLessEqual(candidate.confidence, config.review_threshold)

    def test_stale_cross_reference_confidence_is_capped_for_review(self):
        config = load_config(ROOT / "config.json")
        pipeline = build_pipeline(config)
        candidate = pipeline.matcher.match(ExtractedLine("NF-220418 brass ball valve"))
        self.assertIn("cross_reference_stale", candidate.review_flags)
        self.assertLessEqual(candidate.confidence, config.review_threshold)


class PipelineTests(unittest.TestCase):
    def test_all_generated_drafts_satisfy_submission_contract(self):
        config = load_config(ROOT / "config.json")
        pipeline = build_pipeline(config)
        for spec in config.rfqs:
            draft = pipeline.run_one(spec, write=False).to_dict()
            fails, _ = check_submission._validate_output(draft, spec.rfq_id)
            self.assertEqual(fails, [], spec.rfq_id)

    def test_all_generated_drafts_satisfy_submission_contract(self):
        config = load_config(ROOT / "config.json")
        pipeline = build_pipeline(config)
        for spec in config.rfqs:
            draft = pipeline.run_one(spec, write=False).to_dict()
            fails, _ = check_submission._validate_output(draft, spec.rfq_id)
            self.assertEqual(fails, [], spec.rfq_id)

    def test_repeat_runs_are_byte_identical(self):
        config = load_config(ROOT / "config.json")
        with tempfile.TemporaryDirectory() as directory:
            pipeline = build_pipeline(replace(config, output_dir=Path(directory)))
            spec = next(item for item in config.rfqs if item.rfq_id == "rfq_01_email")
            pipeline.run_one(spec)
            target = Path(directory) / f"{spec.rfq_id}.json"
            first = target.read_bytes()
            pipeline.run_one(spec)
            self.assertEqual(first, target.read_bytes())

    def test_failed_source_does_not_replace_previous_output(self):
        config = load_config(ROOT / "config.json")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output_dir = root / "outputs"
            output_dir.mkdir()
            target = output_dir / "broken.json"
            target.write_text('{"previous": true}')
            broken = replace(config, rfq_dir=root, output_dir=output_dir)
            pipeline = build_pipeline(broken)
            with self.assertRaises(SourceReadError):
                pipeline.run_one(RfqSpec("broken", "missing.txt", "text"))
            self.assertEqual(target.read_text(), '{"previous": true}')

    def test_cli_returns_nonzero_when_selected_source_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ("customers.csv", "products.csv", "cross_reference.csv"):
                shutil.copy(ROOT / name, root / name)
            (root / "rfqs").mkdir()
            (root / "rfqs/broken.txt").write_text("")
            (root / "config.json").write_text(json.dumps({
                "paths": {"rfq_dir": "rfqs", "customers": "customers.csv", "products": "products.csv",
                          "cross_reference": "cross_reference.csv", "output_dir": "outputs"},
                "matching": json.loads((ROOT / "config.json").read_text())["matching"],
                "logging": {"level": "CRITICAL"},
                "rfqs": [{"id": "broken", "file": "broken.txt", "format": "text"}],
            }))
            (root / "outputs").mkdir()
            target = root / "outputs/broken.json"
            target.write_text('{"previous": true}')
            with redirect_stdout(io.StringIO()):
                self.assertEqual(cli_main(["--repo", str(root)]), 1)
            self.assertEqual(target.read_text(), '{"previous": true}')

    def test_normal_pipeline_does_not_reference_evaluation_labels(self):
        source = (ROOT / "src/quote_desk/pipeline.py").read_text()
        self.assertNotIn("answer_key", source)

    def test_description_candidate_below_threshold_is_forced_to_review(self):
        config = load_config(ROOT / "config.json")
        strict = replace(config, review_threshold=0.99)
        pipeline = build_pipeline(strict)
        spec = next(item for item in config.rfqs if item.rfq_id == "rfq_01_email")
        draft = pipeline.run_one(spec, write=False)
        self.assertTrue(draft.lines[0].needs_review)
        self.assertIn("low_confidence", draft.lines[0].flags)


class EvaluationTests(unittest.TestCase):
    def test_answer_key_comparison_is_isolated_and_reproducible(self):
        from quote_desk.evaluate import evaluate
        config_path = ROOT / "config.json"
        first = evaluate(config_path, write_results=False)
        second = evaluate(config_path, write_results=False)
        self.assertEqual(first, second)
        self.assertEqual(first["extraction_accuracy"], 1.0)
        self.assertEqual(first["match_precision"], 1.0)
        self.assertEqual(first["match_recall"], 1.0)
        self.assertEqual(first["additional_metrics"]["correct_no_match_count"], 2)
        self.assertEqual(first["additional_metrics"]["correct_no_match_count"], 2)


if __name__ == "__main__":
    unittest.main()
