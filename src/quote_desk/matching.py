import re
from datetime import date
from typing import List, Optional, Tuple

from .models import Candidate, ExtractedLine, Product
from .repositories import CrossReferenceRepository, ProductRepository

_STOP = {"a", "an", "the", "and", "or", "of", "in", "to", "for", "as", "with", "same", "above", "but", "qty", "quantity", "ea", "each", "box", "boxes", "case", "cases", "cs", "bx", "pr", "pk", "x"}
_SYNONYMS = {"bolt": "screw", "bolts": "screw", "screws": "screw"}


def _tokens(text: str) -> set:
    normalized = text.casefold().replace("×", "x").replace('"', " in ")
    values = re.findall(r"[a-z]+\d+[a-z0-9]*|\d+[a-z]+[a-z0-9]*|[a-z]+|\d+(?:\.\d+)?(?:/\d+)?", normalized)
    normalized_values = set()
    for token in values:
        if token in _STOP:
            continue
        if token in {"gr5", "gr8"}:
            normalized_values.update({"grade", token[-1]})
            continue
        token = _SYNONYMS.get(token, token)
        if len(token) > 4 and token.endswith("ies"):
            token = token[:-3] + "y"
        elif len(token) > 4 and token.endswith("s") and not token.endswith("ss"):
            token = token[:-1]
        normalized_values.add(token)
    return normalized_values


def _description_score(query: str, product: Product, coverage_weight: float,
                       precision_weight: float, numeric_weight: float) -> float:
    left = _tokens(query)
    right = _tokens(product.description)
    if not left or not right:
        return 0.0
    overlap = left & right
    alpha_overlap = {token for token in overlap if not any(char.isdigit() for char in token)}
    if not alpha_overlap:
        return 0.0
    # Query coverage favors the attributes explicitly requested while limiting broad matches.
    coverage = len(overlap) / len(left)
    precision = len(overlap) / len(right)
    score = coverage_weight * coverage + precision_weight * precision
    numeric = {token for token in left if any(ch.isdigit() for ch in token)}
    if numeric:
        score = (1 - numeric_weight) * score + numeric_weight * (len(numeric & right) / len(numeric))
    return min(1.0, score)


class ProductMatcher:
    """Deterministic exact, cross-reference, and catalog-description matcher."""

    def __init__(self, products: ProductRepository, cross_references: CrossReferenceRepository,
                 review_threshold: float, minimum_description_score: float, minimum_margin: float,
                 stale_days: int, as_of_date, coverage_weight: float, precision_weight: float,
                 numeric_weight: float, confidence_base: float, confidence_slope: float, confidence_cap: float,
                 xref_confidence: float, xref_caution_confidence: float):
        self.products = products
        self.cross_references = cross_references
        self.review_threshold = review_threshold
        self.minimum_description_score = minimum_description_score
        self.minimum_margin = minimum_margin
        self.stale_days = stale_days
        self.as_of_date = as_of_date
        self.coverage_weight = coverage_weight
        self.precision_weight = precision_weight
        self.numeric_weight = numeric_weight
        self.confidence_base = confidence_base
        self.confidence_slope = confidence_slope
        self.confidence_cap = confidence_cap
        self.xref_confidence = xref_confidence
        self.xref_caution_confidence = xref_caution_confidence

    def match(self, line: ExtractedLine) -> Optional[Candidate]:
        query = line.match_text or line.as_written
        if re.search(r"(?i)\b(?:last order|same grease|a few|whatever you have)\b", query):
            return None
        internal = re.search(r"(?i)\b(RL\d{6})\b", line.as_written)
        if internal:
            product = self.products.get(internal.group(1))
            if product:
                return self._validate_product(product, "ridgeline_part_number", 0.995,
                                              f"Exact Ridgeline part number {internal.group(1).upper()}.")

        codes = [code.upper() for code in re.findall(r"\b([A-Z]{2,5}-[A-Z0-9][A-Z0-9-]{2,})\b", line.as_written, re.I)
                 if not code.upper().startswith("RL")]
        for code in codes:
            rows = self.cross_references.find(code)
            if not rows:
                continue
            targets = {row["target"] for row in rows}
            if len(targets) != 1:
                return None
            row = rows[0]
            product = self.products.get(row["target"])
            if not product:
                continue
            candidate = self._validate_product(product, "cross_reference", self.xref_confidence,
                                               f"{row['competitor']} part {code} maps to {row['target']}.")
            caution = bool(row["notes"])
            if row["notes"]:
                candidate.review_flags.append("cross_reference_note")
                candidate.note = f"Cross-reference note: {row['notes']}."
            if row["last_verified"]:
                age = (self.as_of_date - date.fromisoformat(row["last_verified"])).days
                if age > self.stale_days:
                    caution = True
                    candidate.review_flags.append("cross_reference_stale")
                    candidate.note = (candidate.note + " " if candidate.note else "") + \
                        f"Mapping is older than the configured {self.stale_days}-day limit; verify it."
            if caution:
                candidate.confidence = min(candidate.confidence, self.xref_caution_confidence)
            return candidate

        ranked: List[Tuple[float, Product]] = sorted(
            ((_description_score(query, product, self.coverage_weight, self.precision_weight, self.numeric_weight), product)
             for product in self.products.all()
             if product.status == "active"), key=lambda item: (-item[0], item[1].part_number))
        if not ranked or ranked[0][0] < self.minimum_description_score:
            return None
        score, product = ranked[0]
        next_score = ranked[1][0] if len(ranked) > 1 else 0.0
        margin = score - next_score
        confidence = min(self.confidence_cap, max(self.confidence_base, self.confidence_base + self.confidence_slope * score))
        flags = []
        if margin < self.minimum_margin:
            flags.append("ambiguous_match")
        if "bearing" in _tokens(query) and not ({"2rs", "zz"} & _tokens(query)):
            flags.append("missing_discriminating_attribute")
        return Candidate(product, "description", round(confidence, 3),
                         f"Description similarity {score:.3f}; margin over next candidate {margin:.3f}.", flags)

    def _validate_product(self, product: Product, method: str, confidence: float, evidence: str) -> Candidate:
        if product.status == "discontinued":
            if product.replaced_by:
                replacement = self.products.get(product.replaced_by)
                if replacement and replacement.status == "active":
                    return Candidate(replacement, method, round(confidence * 0.82, 3), evidence,
                                     ["discontinued_replaced"],
                                     f"Matched discontinued {product.part_number}; catalog replacement is {replacement.part_number}.")
            return Candidate(product, method, round(confidence * 0.55, 3), evidence,
                             ["discontinued_item"], "Matched item is discontinued; confirm an acceptable replacement.")
        return Candidate(product, method, round(confidence, 3), evidence)
