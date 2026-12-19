from dataclasses import dataclass, field
import math
from typing import Any, Dict, List, Optional

from .errors import SchemaError


@dataclass
class ExtractedLine:
    as_written: str
    quantity: Optional[float] = None
    unit: Optional[str] = None
    provenance: Optional[str] = None
    note: Optional[str] = None
    hard_review: bool = False
    flags: List[str] = field(default_factory=list)
    match_text: Optional[str] = None


@dataclass
class Extraction:
    lines: List[ExtractedLine]
    non_item_rows: List[str] = field(default_factory=list)


@dataclass
class Product:
    part_number: str
    description: str
    category: str
    unit: str
    list_price: float
    status: str
    replaced_by: Optional[str]
    primary_warehouse: Optional[str]


@dataclass
class Candidate:
    product: Product
    method: str
    confidence: float
    evidence: str
    review_flags: List[str] = field(default_factory=list)
    note: Optional[str] = None


@dataclass
class QuoteLine:
    line: int
    as_written: str
    quantity: Optional[float]
    unit: Optional[str]
    ridgeline_part_number: Optional[str]
    match_method: Optional[str]
    confidence: Optional[float]
    needs_review: bool
    flags: List[str]
    note: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        value = {
            "line": self.line,
            "as_written": self.as_written,
            "quantity": self.quantity,
            "unit": self.unit,
            "ridgeline_part_number": self.ridgeline_part_number,
            "match_method": self.match_method,
            "confidence": self.confidence,
            "needs_review": self.needs_review,
            "flags": self.flags,
        }
        if self.note is not None:
            value["note"] = self.note
        return value


@dataclass
class QuoteDraft:
    rfq_id: str
    customer_id: Optional[str]
    customer_name: Optional[str]
    lines: List[QuoteLine]
    non_item_rows: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        value = {
            "rfq_id": self.rfq_id,
            "customer_id": self.customer_id,
            "customer_name": self.customer_name,
            "lines": [line.to_dict() for line in self.lines],
        }
        if self.non_item_rows:
            value["non_item_rows"] = self.non_item_rows
        return value


def validate_draft(data: Dict[str, Any], expected_id: str) -> None:
    allowed_top = {"rfq_id", "customer_id", "customer_name", "lines", "non_item_rows"}
    allowed_line = {
        "line", "as_written", "quantity", "unit", "ridgeline_part_number",
        "match_method", "confidence", "needs_review", "flags", "note",
    }
    if not isinstance(data, dict):
        raise SchemaError(f"{expected_id}: draft must be an object")
    extra = set(data) - allowed_top
    if extra:
        raise SchemaError(f"{expected_id}: unexpected fields {sorted(extra)}")
    if data.get("rfq_id") != expected_id:
        raise SchemaError(f"{expected_id}: rfq_id does not match output identifier")
    if data.get("customer_id") is not None and not isinstance(data["customer_id"], str):
        raise SchemaError(f"{expected_id}: customer_id must be a string or null")
    if data.get("customer_name") is not None and not isinstance(data["customer_name"], str):
        raise SchemaError(f"{expected_id}: customer_name must be a string or null")
    lines = data.get("lines")
    if not isinstance(lines, list) or not lines:
        raise SchemaError(f"{expected_id}: lines must be a non-empty array")
    for index, line in enumerate(lines, start=1):
        where = f"{expected_id}.lines[{index - 1}]"
        if not isinstance(line, dict):
            raise SchemaError(f"{where}: must be an object")
        extra = set(line) - allowed_line
        if extra:
            raise SchemaError(f"{where}: unexpected fields {sorted(extra)}")
        required = {"line", "as_written", "quantity", "unit", "ridgeline_part_number",
                    "match_method", "confidence", "needs_review", "flags"}
        missing = required - set(line)
        if missing:
            raise SchemaError(f"{where}: missing fields {sorted(missing)}")
        if isinstance(line["line"], bool) or not isinstance(line["line"], int) or line["line"] != index:
            raise SchemaError(f"{where}.line: expected contiguous 1-based integer")
        if not isinstance(line["as_written"], str) or not line["as_written"].strip():
            raise SchemaError(f"{where}.as_written: expected non-empty string")
        quantity = line["quantity"]
        if quantity is not None and (isinstance(quantity, bool) or not isinstance(quantity, (int, float)) or not math.isfinite(quantity)):
            raise SchemaError(f"{where}.quantity: expected finite number or null")
        for field_name in ("unit", "ridgeline_part_number", "match_method", "note"):
            if field_name in line and line[field_name] is not None and not isinstance(line[field_name], str):
                raise SchemaError(f"{where}.{field_name}: expected string or null")
        if line["match_method"] not in (None, "ridgeline_part_number", "cross_reference", "description", "llm"):
            raise SchemaError(f"{where}.match_method: unsupported matching method")
        confidence = line["confidence"]
        if confidence is not None and (isinstance(confidence, bool) or not isinstance(confidence, (int, float)) or not math.isfinite(confidence) or not 0 <= confidence <= 1):
            raise SchemaError(f"{where}.confidence: expected number in [0, 1] or null")
        if (line["ridgeline_part_number"] is None) != (line["match_method"] is None):
            raise SchemaError(f"{where}: unresolved part number and match_method must both be null")
        if line["ridgeline_part_number"] is not None and confidence is None:
            raise SchemaError(f"{where}.confidence: every proposed match needs a score")
        if not isinstance(line["needs_review"], bool):
            raise SchemaError(f"{where}.needs_review: expected boolean")
        if not isinstance(line["flags"], list) or any(not isinstance(flag, str) for flag in line["flags"]):
            raise SchemaError(f"{where}.flags: expected array of strings")
    non_items = data.get("non_item_rows", [])
    if not isinstance(non_items, list) or any(not isinstance(row, str) for row in non_items):
        raise SchemaError(f"{expected_id}.non_item_rows: expected array of strings")
