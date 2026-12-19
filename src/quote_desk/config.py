import json
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Dict, List

from .errors import ConfigurationError


@dataclass(frozen=True)
class RfqSpec:
    rfq_id: str
    filename: str
    format: str


@dataclass(frozen=True)
class AppConfig:
    root: Path
    config_file: Path
    rfq_dir: Path
    customers: Path
    products: Path
    cross_reference: Path
    output_dir: Path
    review_threshold: float
    minimum_description_score: float
    minimum_candidate_margin: float
    cross_reference_max_age_days: int
    description_coverage_weight: float
    description_precision_weight: float
    numeric_attribute_weight: float
    confidence_base: float
    confidence_slope: float
    confidence_cap: float
    cross_reference_confidence: float
    cross_reference_caution_confidence: float
    reference_as_of_date: date
    log_level: str
    rfqs: List[RfqSpec]


def load_config(path: Path) -> AppConfig:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigurationError(f"cannot load config {path}: {exc}") from exc
    try:
        root = path.resolve().parent
        paths = raw["paths"]
        matching = raw["matching"]
        logging = raw["logging"]
        entries = raw["rfqs"]
        if not isinstance(entries, list) or not entries:
            raise ValueError("rfqs must be a non-empty array")
        rfqs = [RfqSpec(str(item["id"]), str(item["file"]), str(item["format"])) for item in entries]
        for rfq in rfqs:
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", rfq.rfq_id):
                raise ValueError(f"invalid RFQ id: {rfq.rfq_id}")
            source_name = Path(rfq.filename)
            if source_name.is_absolute() or ".." in source_name.parts or len(source_name.parts) != 1:
                raise ValueError(f"RFQ source must be a basename: {rfq.filename}")
        ids = [r.rfq_id for r in rfqs]
        files = [r.filename for r in rfqs]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate RFQ id")
        if len(files) != len(set(files)):
            raise ValueError("duplicate RFQ source filename")
        allowed_formats = {"text", "pdf", "xlsx", "image_stub", "forwarded_text", "messy_text"}
        if any(rfq.format not in allowed_formats for rfq in rfqs):
            raise ValueError("rfq format must be one of the configured reader formats")
        threshold = float(matching["review_threshold"])
        description_score = float(matching["minimum_description_score"])
        margin = float(matching["minimum_candidate_margin"])
        stale_days = int(matching["cross_reference_max_age_days"])
        coverage_weight = float(matching["description_coverage_weight"])
        precision_weight = float(matching["description_precision_weight"])
        numeric_weight = float(matching["numeric_attribute_weight"])
        confidence_base = float(matching["confidence_base"])
        confidence_slope = float(matching["confidence_slope"])
        confidence_cap = float(matching["confidence_cap"])
        xref_confidence = float(matching["cross_reference_confidence"])
        xref_caution_confidence = float(matching["cross_reference_caution_confidence"])
        as_of_date = date.fromisoformat(matching["reference_as_of_date"])
        for name, value in (("review_threshold", threshold), ("minimum_description_score", description_score),
                            ("minimum_candidate_margin", margin), ("description_coverage_weight", coverage_weight),
                            ("description_precision_weight", precision_weight), ("numeric_attribute_weight", numeric_weight),
                            ("confidence_base", confidence_base), ("confidence_slope", confidence_slope),
                            ("confidence_cap", confidence_cap), ("cross_reference_confidence", xref_confidence),
                            ("cross_reference_caution_confidence", xref_caution_confidence)):
            if not 0 <= value <= 1:
                raise ValueError(f"{name} must be in [0, 1]")
        if stale_days < 0:
            raise ValueError("cross_reference_max_age_days must be non-negative")
        if abs(coverage_weight + precision_weight - 1) > 1e-9:
            raise ValueError("description coverage and precision weights must sum to 1")
        if confidence_base > confidence_cap:
            raise ValueError("confidence_base must not exceed confidence_cap")
        resolved_files = [(root / paths[name]).resolve() for name in ("customers", "products", "cross_reference")]
        resolved_files.extend((root / paths["rfq_dir"] / rfq.filename).resolve() for rfq in rfqs)
        if len(resolved_files) != len(set(resolved_files)):
            raise ValueError("configured inputs resolve to duplicate paths")
        output_dir = (root / paths["output_dir"]).resolve()
        if output_dir == (root / paths["rfq_dir"]).resolve() or output_dir in resolved_files:
            raise ValueError("output_dir collides with an input path")
        return AppConfig(
            root=root,
            config_file=path.resolve(),
            rfq_dir=(root / paths["rfq_dir"]).resolve(),
            customers=(root / paths["customers"]).resolve(),
            products=(root / paths["products"]).resolve(),
            cross_reference=(root / paths["cross_reference"]).resolve(),
            output_dir=(root / paths["output_dir"]).resolve(),
            review_threshold=threshold,
            minimum_description_score=description_score,
            minimum_candidate_margin=margin,
            cross_reference_max_age_days=stale_days,
            description_coverage_weight=coverage_weight,
            description_precision_weight=precision_weight,
            numeric_attribute_weight=numeric_weight,
            confidence_base=confidence_base,
            confidence_slope=confidence_slope,
            confidence_cap=confidence_cap,
            cross_reference_confidence=xref_confidence,
            cross_reference_caution_confidence=xref_caution_confidence,
            reference_as_of_date=as_of_date,
            log_level=str(logging.get("level", "INFO")).upper(),
            rfqs=rfqs,
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise ConfigurationError(f"invalid config structure: {exc}") from exc
