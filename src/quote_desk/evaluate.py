"""Evaluation-only code. This module is the only pipeline module that loads answer_key."""
import argparse
import json
from pathlib import Path
from .pipeline import _atomic_json

from .config import load_config
from .errors import QuoteDeskError
from .pipeline import build_pipeline


def evaluate(config_path: Path, write_results: bool = True) -> dict:
    config = load_config(config_path)
    pipeline = build_pipeline(config)
    total_facts = correct_facts = 0
    expected_matches = proposed_matches = correct_matches = 0
    no_match_expected = correct_no_match = 0
    reviewed_lines = actual_line_count = 0
    per_rfq = {}
    for spec in config.rfqs:
        answer_path = config.root / "answer_key" / f"{spec.rfq_id}.json"
        if not answer_path.exists():
            continue
        expected = json.loads(answer_path.read_text(encoding="utf-8"))
        actual = pipeline.run_one(spec, write=False).to_dict()
        expected_lines, actual_lines = expected["lines"], actual["lines"]
        reviewed_lines += sum(bool(line["needs_review"]) for line in actual_lines)
        actual_line_count += len(actual_lines)
        proposed_matches += sum(line.get("ridgeline_part_number") is not None for line in actual_lines)
        rfq_facts = rfq_correct = 0
        same_length = len(expected_lines) == len(actual_lines)
        total_facts += 1
        rfq_facts += 1
        if same_length:
            correct_facts += 1
            rfq_correct += 1
        for index, expected_line in enumerate(expected_lines):
            actual_line = actual_lines[index] if index < len(actual_lines) else None
            total_facts += 1
            rfq_facts += 1
            expected_text = " ".join(str(expected_line.get("as_written", "")).casefold().split())
            actual_text = " ".join(str(actual_line.get("as_written", "")).casefold().split()) if actual_line else ""
            if expected_text and expected_text in actual_text:
                correct_facts += 1
                rfq_correct += 1
            for key in ("quantity", "unit"):
                total_facts += 1
                rfq_facts += 1
                if actual_line and actual_line.get(key) == expected_line.get(key):
                    correct_facts += 1
                    rfq_correct += 1
            expected_part = expected_line.get("expected_part_number")
            actual_part = actual_line.get("ridgeline_part_number") if actual_line else None
            if expected_part is None:
                no_match_expected += 1
                flags = actual_line.get("flags", []) if actual_line else []
                if actual_part is None and ("needs_human_review" in flags or "not_carried" in flags):
                    correct_no_match += 1
            else:
                expected_matches += 1
                if actual_part is not None:
                    if actual_part == expected_part:
                        correct_matches += 1
        per_rfq[spec.rfq_id] = {
            "line_count_expected": len(expected_lines),
            "line_count_actual": len(actual_lines),
            "extraction_fact_accuracy": round(rfq_correct / rfq_facts, 4) if rfq_facts else 0.0,
            "correct_matches": sum(1 for expected_line, actual_line in zip(expected_lines, actual_lines)
                                    if expected_line.get("expected_part_number") and
                                    actual_line.get("ridgeline_part_number") == expected_line["expected_part_number"]),
        }
    result = {
        "threshold": config.review_threshold,
        "extraction_accuracy": round(correct_facts / total_facts, 4) if total_facts else 0.0,
        "match_precision": round(correct_matches / proposed_matches, 4) if proposed_matches else 0.0,
        "match_recall": round(correct_matches / expected_matches, 4) if expected_matches else 0.0,
        "additional_metrics": {
            "extraction_fact_definition": "RFQ line-count agreement plus per-line source phrase identity/order, quantity, and unit agreement",
            "review_rate": round(reviewed_lines / max(1, actual_line_count), 4),
            "expected_no_match_count": no_match_expected,
            "correct_no_match_count": correct_no_match,
            "per_rfq": per_rfq,
        },
    }
    if write_results:
        output = config.root / "evaluation" / "results.json"
        _atomic_json(output, result)
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate drafts against isolated answer keys.")
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    args = parser.parse_args(argv)
    try:
        result = evaluate((args.repo / "config.json").resolve())
        print(json.dumps(result, indent=2))
        return 0
    except (QuoteDeskError, OSError, ValueError, KeyError) as exc:
        parser.exit(1, f"evaluation failed: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
