import argparse
import json
import logging
from pathlib import Path


class StructuredFormatter(logging.Formatter):
    FIELDS = ("run_id", "rfq_id", "stage", "duration_ms", "line_count", "matched_count", "review_count", "match_methods", "outcome")

    def format(self, record):
        value = {"timestamp": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
                 "level": record.levelname, "event": record.getMessage()}
        for field in self.FIELDS:
            if hasattr(record, field):
                value[field] = getattr(record, field)
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))

from .config import load_config
from .errors import QuoteDeskError
from .pipeline import build_pipeline


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Build reviewable Ridgeline quote drafts.")
    parser.add_argument("--repo", type=Path, default=Path.cwd(), help="project root (default: current directory)")
    parser.add_argument("--config", type=Path, help="configuration JSON path")
    parser.add_argument("--rfq", help="process one RFQ id; default is every configured RFQ")
    parser.add_argument("--no-write", action="store_true", help="validate and report without writing drafts")
    parser.add_argument("--verbose", action="store_true", help="enable debug logging")
    args = parser.parse_args(argv)
    config_path = (args.config or (args.repo / "config.json")).resolve()
    try:
        config = load_config(config_path)
        handler = logging.StreamHandler()
        handler.setFormatter(StructuredFormatter())
        logging.basicConfig(level=logging.DEBUG if args.verbose else getattr(logging, config.log_level, logging.INFO),
                            handlers=[handler], force=True)
        pipeline = build_pipeline(config)
        specs = config.rfqs
        if args.rfq:
            specs = [spec for spec in specs if spec.rfq_id == args.rfq]
            if not specs:
                parser.error(f"unknown RFQ id: {args.rfq}")
        failures = []
        for spec in specs:
            try:
                draft = pipeline.run_one(spec, write=not args.no_write)
                review_count = sum(line.needs_review for line in draft.lines)
                print(f"{spec.rfq_id}: {len(draft.lines)} lines, {review_count} need review" +
                      (" (not written)" if args.no_write else ""))
            except QuoteDeskError as exc:
                logging.error("rfq_failed", extra={"rfq_id": spec.rfq_id, "stage": "pipeline", "outcome": "failed"})
                failures.append((spec.rfq_id, str(exc)))
        if failures:
            for rfq_id, message in failures:
                print(f"ERROR {rfq_id}: {message}")
            return 1
        return 0
    except QuoteDeskError as exc:
        parser.exit(2, f"configuration error: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
