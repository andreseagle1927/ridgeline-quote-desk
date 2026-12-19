import hashlib
import json
import logging
import os
import re
import tempfile
import time
from pathlib import Path
from typing import List, Optional

from .config import AppConfig, RfqSpec
from .errors import OutputWriteError, SourceReadError
from .matching import ProductMatcher
from .models import ExtractedLine, QuoteDraft, QuoteLine, validate_draft
from .readers import READERS
from .repositories import CrossReferenceRepository, CustomerRepository, ProductRepository

LOGGER = logging.getLogger("quote_desk")


def _source_context(path: Path, format_name: str) -> str:
    try:
        if format_name in {"text", "forwarded_text", "messy_text"}:
            return path.read_text(encoding="utf-8-sig")
        if format_name == "pdf":
            import fitz
            with fitz.open(path) as document:
                return "\n".join(page.get_text("text") for page in document)
        if format_name == "xlsx":
            from openpyxl import load_workbook
            workbook = load_workbook(path, read_only=True, data_only=True)
            try:
                return "\n".join(" ".join(str(value) for value in row if value is not None)
                                for sheet in workbook for row in sheet.iter_rows(values_only=True))
            finally:
                workbook.close()
    except Exception as exc:
        raise SourceReadError(f"cannot inspect source context {path.name}: {exc}") from exc
    return ""


def _atomic_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    temp_name = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="\n", dir=path.parent,
                                         prefix=f".{path.name}.", suffix=".tmp", delete=False) as handle:
            temp_name = handle.name
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
    except OSError as exc:
        if temp_name:
            try:
                os.unlink(temp_name)
            except OSError:
                pass
        raise OutputWriteError(f"cannot atomically write {path}: {exc}") from exc


class QuotePipeline:
    def __init__(self, config: AppConfig, customers: CustomerRepository, products: ProductRepository,
                 cross_references: CrossReferenceRepository):
        self.config = config
        self.run_id = input_fingerprint(config)[:16]
        self.customers = customers
        self.products = products
        self.matcher = ProductMatcher(products, cross_references, config.review_threshold,
                                      config.minimum_description_score, config.minimum_candidate_margin,
                                      config.cross_reference_max_age_days, config.reference_as_of_date,
                                      config.description_coverage_weight, config.description_precision_weight,
                                      config.numeric_attribute_weight, config.confidence_base,
                                      config.confidence_slope, config.confidence_cap,
                                      config.cross_reference_confidence, config.cross_reference_caution_confidence)

    def run_one(self, spec: RfqSpec, write: bool = True) -> QuoteDraft:
        started = time.monotonic()
        source = self.config.rfq_dir / spec.filename
        reader = READERS.get(spec.format)
        if reader is None:
            raise SourceReadError(f"{spec.rfq_id}: unsupported configured format {spec.format}")
        extraction = reader(source, spec.rfq_id)
        customer = None
        if spec.format != "image_stub":
            context = _source_context(source, spec.format)
            normalized_context = "".join(ch.casefold() for ch in context if ch.isalnum())
            for record in self.customers.by_id.values():
                normalized_name = "".join(ch.casefold() for ch in record["name"] if ch.isalnum())
                if normalized_name and normalized_name in normalized_context:
                    customer = record
                    break
            # Email domains may omit spaces and punctuation from the customer name.
            if customer is None:
                for record in self.customers.by_id.values():
                    compact = "".join(ch.casefold() for ch in record["name"] if ch.isalnum())
                    if compact and compact in normalized_context:
                        customer = record
                        break
        quote_lines = []
        method_counts = {}
        for index, extracted in enumerate(extraction.lines, start=1):
            quote_lines.append(self._quote_line(index, extracted, method_counts))
        draft = QuoteDraft(spec.rfq_id, customer["customer_id"] if customer else None,
                           customer["name"] if customer else None, quote_lines, extraction.non_item_rows)
        validated = draft.to_dict()
        validate_draft(validated, spec.rfq_id)
        if write:
            _atomic_json(self.config.output_dir / f"{spec.rfq_id}.json", validated)
        reviewed = sum(line.needs_review for line in quote_lines)
        LOGGER.info("pipeline_complete", extra={"rfq_id": spec.rfq_id, "stage": "complete",
                                                "run_id": self.run_id,
                                                "duration_ms": round((time.monotonic() - started) * 1000),
                                                "line_count": len(quote_lines), "matched_count": len(quote_lines) - sum(line.ridgeline_part_number is None for line in quote_lines),
                                                "review_count": reviewed, "match_methods": method_counts,
                                                "outcome": "success"})
        return draft

    def _quote_line(self, index: int, extracted: ExtractedLine, method_counts: dict) -> QuoteLine:
        candidate = None if "stub" in extracted.flags else self.matcher.match(extracted)
        flags = list(dict.fromkeys(extracted.flags))
        note_parts = [extracted.note] if extracted.note else []
        if candidate:
            flags.extend(candidate.review_flags)
            if candidate.note:
                note_parts.append(candidate.note)
            if candidate.confidence < self.config.review_threshold:
                flags.append("low_confidence")
            method_counts[candidate.method] = method_counts.get(candidate.method, 0) + 1
            hard_review = extracted.hard_review or bool(candidate.review_flags) or candidate.confidence < self.config.review_threshold
            if extracted.unit and candidate.product.unit != extracted.unit and not _compatible_unit(extracted.unit, candidate.product.unit):
                if _pail_maps_to_each(extracted.unit, candidate.product):
                    note_parts.append("One explicitly described gallon pail corresponds to one catalog EA.")
                else:
                    flags.append("unit_mismatch")
                    note_parts.append(f"Requested unit {extracted.unit} differs from catalog unit {candidate.product.unit}; confirm package conversion.")
                    hard_review = True
            unit = candidate.product.unit if _pail_maps_to_each(extracted.unit, candidate.product) else (extracted.unit or
                (None if "unit_ambiguous" in extracted.flags else candidate.product.unit))
            pn, method, confidence = candidate.product.part_number, candidate.method, candidate.confidence
        else:
            pn, method, confidence, unit = None, None, None, extracted.unit
            flags.append("needs_human_review")
            if re.search(r"\b(?:RL\d{6}|[A-Z]{2,5}-[A-Z0-9][A-Z0-9-]{2,})\b", extracted.as_written, re.I) and \
                    not re.search(r"(?i)\b(?:whatever|equivalent)\b", extracted.as_written):
                flags.append("not_carried")
                note_parts.append("No catalog or cross-reference match exists for the stated code; confirm whether the item is not carried.")
            if not note_parts:
                note_parts.append("No sufficiently supported catalog match was found; quote specialist review required.")
            hard_review = True
        if extracted.as_written.casefold().find("not carried") >= 0:
            flags.append("not_carried")
        return QuoteLine(index, extracted.as_written, extracted.quantity, unit, pn, method, confidence,
                         bool(hard_review), list(dict.fromkeys(flags)), " ".join(note_parts) or None)


def _compatible_unit(source: str, catalog: str) -> bool:
    aliases = {"EACH": "EA", "PC": "EA", "PCS": "EA", "BOX": "BX", "CASE": "CS", "PAIR": "PR", "PACK": "PK"}
    return aliases.get(source.upper(), source.upper()) == aliases.get(catalog.upper(), catalog.upper())


def _pail_maps_to_each(source: Optional[str], product) -> bool:
    return bool(source and source.upper() == "PAIL" and product.unit == "EA" and
                re.search(r"\b\d+(?:\.\d+)?\s+gallon pail\b", product.description, re.I))


def build_pipeline(config: AppConfig) -> QuotePipeline:
    customers = CustomerRepository(config.customers)
    products = ProductRepository(config.products)
    cross_references = CrossReferenceRepository(config.cross_reference, products)
    return QuotePipeline(config, customers, products, cross_references)


def input_fingerprint(config: AppConfig) -> str:
    digest = hashlib.sha256()
    paths = [config.config_file, config.customers, config.products, config.cross_reference]
    paths.extend(config.rfq_dir / spec.filename for spec in config.rfqs)
    for path in paths:
        try:
            relative = str(path.relative_to(config.root))
        except ValueError:
            relative = str(path)
        digest.update(relative.encode())
        if path.is_file():
            digest.update(path.read_bytes())
        else:
            digest.update(b"<missing>")
    return digest.hexdigest()
