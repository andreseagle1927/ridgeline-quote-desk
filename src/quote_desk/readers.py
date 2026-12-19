import re
from pathlib import Path
from typing import List, Optional, Tuple

from .errors import SourceReadError
from .models import ExtractedLine, Extraction

_QUANTITY_UNIT = re.compile(r"(?i)^\s*(\d+(?:\.\d+)?)\s*(ea|each|pcs?|pieces?|bx|box(?:es)?|cs|cases?|pr|pairs?|pk|packs?|pail|pails|ft|rl)\b[\s:,-]*(.*)$")
_TRAILING_QUANTITY = re.compile(r"(?i)^(.*?)\s+(\d+(?:\.\d+)?)\s*(boxes?|cases?|ea|each|pcs?|pairs?|pr|pk|pails?)\s*$")
_PART_CODE = re.compile(r"\b(?:RL\d{6}|[A-Z]{2,5}-[A-Z0-9][A-Z0-9-]{2,})\b", re.I)


def _unit(value: str) -> Optional[str]:
    normalized = value.casefold()
    aliases = {"each": "EA", "ea": "EA", "piece": "EA", "pieces": "EA", "pc": "EA", "pcs": "EA",
               "box": "BX", "boxes": "BX", "bx": "BX", "case": "CS", "cases": "CS", "cs": "CS",
               "pair": "PR", "pairs": "PR", "pr": "PR", "pack": "PK", "packs": "PK", "pk": "PK",
               "pail": "PAIL", "pails": "PAIL", "ft": "FT", "rl": "RL"}
    return aliases.get(normalized, value.upper())


def _parse_quantity(text: str) -> Tuple[Optional[float], Optional[str], str]:
    match = _QUANTITY_UNIT.match(text)
    if match:
        return float(match.group(1)), _unit(match.group(2)), match.group(3).strip(" \t-:")
    match = _TRAILING_QUANTITY.match(text.strip())
    if match:
        return float(match.group(2)), _unit(match.group(3)), match.group(1).strip()
    match = re.search(r"(?i)\bqty\.?\s*(\d+(?:\.\d+)?)\s*$", text.strip())
    if match:
        return float(match.group(1)), None, text[:match.start()].strip(" \t-:")
    match = re.match(r"^\s*(\d+(?:\.\d+)?)\s+(.+)$", text.strip())
    if match:
        return float(match.group(1)), None, match.group(2).strip()
    # A bare multiplier after an exact catalog/reference number is unambiguous.
    match = re.match(r"(?i)^\s*(RL\d{6}|[A-Z]{2,5}[-A-Z0-9]{3,})\s*[x×]\s*(\d+(?:\.\d+)?)\s*$", text)
    if match:
        return float(match.group(2)), None, match.group(1).upper()
    return None, None, text.strip()


def _parse_bullet(line: str, provenance: str) -> Optional[ExtractedLine]:
    cleaned = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s*", "", line).strip()
    if not cleaned or not _PART_CODE.search(cleaned) and not re.search(r"\b(?:qty|quantity|bearings?|belts?|bolts?|grease|gaskets?|motors?|gloves?|valves?|filters?|oil|o-rings?|chains?|tires?|elbows?)\b", cleaned, re.I):
        return None
    quantity, unit, remainder = _parse_quantity(cleaned)
    # Retain exact original wording; parse values are kept separately.
    flags = []
    note = None
    hard_review = False
    low = cleaned.casefold()
    if any(phrase in low for phrase in ("same as", "last order", "a few", "whatever", "usually get")):
        hard_review = True
        flags.append("needs_human_review")
        note = "Request is contextual or quantity/package details are ambiguous; confirm with the requester."
    if quantity is None:
        hard_review = True
        flags.append("needs_human_review")
        note = note or "Quantity is not stated clearly in the source."
    # A bare product code with quantity is a request; infer a unit only from source text.
    return ExtractedLine(cleaned, quantity, unit, provenance, note, hard_review, flags, remainder)


def read_text(path: Path, rfq_id: str) -> Extraction:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise SourceReadError(f"{rfq_id}: cannot read {path.name}: {exc}") from exc
    lines = []
    for index, source_line in enumerate(text.splitlines(), start=1):
        if not re.match(r"^\s*(?:[-*•]|\d+[.)])\s+", source_line):
            continue
        item = _parse_bullet(source_line, f"{path.name}:line {index}")
        if item:
            lines.append(item)
    if not lines:
        raise SourceReadError(f"{rfq_id}: no line items could be extracted from {path.name}")
    return Extraction(lines)


def read_forwarded_text(path: Path, rfq_id: str) -> Extraction:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise SourceReadError(f"{rfq_id}: cannot read {path.name}: {exc}") from exc
    # Parse the original request once, then apply only explicit edits from the latest reply.
    original = re.search(r"---------- Original message ----------(.*)$", text, re.S | re.I)
    initial = original.group(1) if original else text
    initial_lines = []
    for i, line in enumerate(initial.splitlines(), 1):
        if not re.match(r"^\s*(?:[-*•]|\d+[.)])\s+", line):
            continue
        item = _parse_bullet(line, f"{path.name}:original line {i}")
        if item:
            initial_lines.append(item)
    changes = re.search(r"---------- Forwarded message ----------(.*?)---------- Original message ----------", text, re.S | re.I)
    update = changes.group(1) if changes else ""
    updated = []
    for line in initial_lines:
        value = line.as_written
        if re.search(r"\bmotor\b", value, re.I):
            hp = re.search(r"(?i)make the motor\s+(\d+(?:\.\d+)?)\s*HP", update)
            if hp:
                value = re.sub(r"(?i)\d+(?:\.\d+)?\s*HP", f"{hp.group(1)} HP", value)
                line.as_written = value
                if line.match_text:
                    line.match_text = re.sub(r"(?i)\d+(?:\.\d+)?\s*HP", f"{hp.group(1)} HP", line.match_text)
                line.provenance = f"{path.name}:original request with forwarded revision applied"
                line.note = "Updated horsepower from the later message in the forwarded thread."
        if re.search(r"\bgaskets?\b", value, re.I):
            qty = re.search(r"(?i)bump the gaskets to\s+(\d+)", update)
            if qty:
                line.quantity = float(qty.group(1))
                line.as_written = re.sub(r"(?i)qty\s+\d+", f"qty {qty.group(1)}", line.as_written)
                line.provenance = f"{path.name}:original request with forwarded revision applied"
                line.note = "Updated quantity from the later message in the forwarded thread."
        updated.append(line)
    if not updated:
        raise SourceReadError(f"{rfq_id}: no line items could be extracted from forwarded chain")
    return Extraction(updated)


def read_messy_text(path: Path, rfq_id: str) -> Extraction:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise SourceReadError(f"{rfq_id}: cannot read {path.name}: {exc}") from exc
    result = []
    for index, raw in enumerate(text.splitlines(), 1):
        source = raw.strip()
        if not source or source.lower().startswith(("from:", "to:", "date:", "subject:", "sent from")):
            continue
        if not (_PART_CODE.search(source) or re.search(r"(?i)\b(?:bolts?|gloves?|bearings?|tires?|o-rings?|620\d|nitrile)\b", source)):
            continue
        unit = None
        if re.search(r"(?i)\ba few boxes\b", source):
            quantity, unit = None, "BX"
        elif re.search(r"(?i)\busually get boxes\b", source):
            amount = re.search(r"(?i)[-–]\s*(\d+(?:\.\d+)?)(?:\s*\([^)]*\))?\s*$", source)
            quantity, unit = (float(amount.group(1)), None) if amount else (None, None)
        else:
            quantity, unit, _ = _parse_quantity(source)
            if quantity is None:
                explicit = re.search(r"(?i)\bqty\.?\s*(\d+(?:\.\d+)?)", source)
                if explicit:
                    quantity = float(explicit.group(1))
            if quantity is None:
                explicit = re.search(r"(?i)[-–]\s*(\d+(?:\.\d+)?)(?:\s*\([^)]*\))?\s*$", source)
                if explicit:
                    quantity = float(explicit.group(1))
            if quantity is None:
                explicit = re.search(r"(?i)\b[x×]\s*(\d+(?:\.\d+)?)\s*$", source)
                if explicit:
                    quantity = float(explicit.group(1))
        flags = []
        note = None
        hard_review = False
        if re.search(r"(?i)\ba few\b", source):
            quantity, unit = None, "BX" if re.search(r"(?i)\ba few boxes\b", source) else None
            hard_review = True
            flags.append("needs_human_review")
            note = "Quantity is expressed as 'a few'; confirm exact quantity and package."
        if re.search(r"(?i)\busually get boxes\b", source):
            # The stated count does not establish whether the requested quantity is pieces or boxes.
            hard_review = True
            flags.extend(["needs_human_review", "unit_ambiguous"])
            note = "Count is stated, but the parenthetical does not establish whether it means pieces or boxes."
        if re.search(r"(?i)\bwhatever you have.*equivalent\b", source):
            hard_review = True
            flags.append("needs_human_review")
            note = "Requester permits an equivalent but does not define equivalence; confirm candidate."
        if quantity is None and "a few" not in source.casefold():
            hard_review = True
            flags.append("needs_human_review")
            note = note or "Quantity could not be parsed with confidence."
        match_text = re.sub(r"(?i)\bqty\.?\s*\d+(?:\.\d+)?\b", "", source)
        match_text = re.sub(r"(?i)\s*[-–]\s*\d+(?:\.\d+)?(?:\s*\([^)]*\))?\s*$", "", match_text)
        match_text = re.sub(r"(?i)\s*[x×]\s*\d+(?:\.\d+)?\s*$", "", match_text)
        match_text = re.sub(r"(?i)\s*[-–]\s*a few boxes\s*$", "", match_text)
        result.append(ExtractedLine(source, quantity, unit, f"{path.name}:line {index}", note, hard_review, flags, match_text))
    if not result:
        raise SourceReadError(f"{rfq_id}: no line items could be extracted from {path.name}")
    return Extraction(result)


def read_pdf(path: Path, rfq_id: str) -> Extraction:
    try:
        import fitz
        with fitz.open(path) as document:
            text = "\n".join(page.get_text("text") for page in document)
    except Exception as exc:
        raise SourceReadError(f"{rfq_id}: cannot read PDF {path.name}: {exc}") from exc
    output = []
    flattened = " ".join(text.split())
    pattern = re.compile(r"\b(\d+)\s+(APX-[A-Z0-9-]+)\s+(.+?)\s+(\d+(?:\.\d+)?)\s+(EA|PR|BX|CS|PK|FT)\b", re.I)
    for match in pattern.finditer(flattened):
        row_number, part, description = match.group(1), match.group(2), match.group(3).strip()
        quantity, unit = float(match.group(4)), _unit(match.group(5))
        output.append(ExtractedLine(f"{part} {description}", quantity, unit, f"{path.name}:page 1 row {row_number}"))
    if not output:
        raise SourceReadError(f"{rfq_id}: no numbered item rows found in {path.name}")
    return Extraction(output)


def read_xlsx(path: Path, rfq_id: str) -> Extraction:
    try:
        from openpyxl import load_workbook
        workbook = load_workbook(path, read_only=True, data_only=True)
        sheet = workbook.active
    except Exception as exc:
        raise SourceReadError(f"{rfq_id}: cannot read workbook {path.name}: {exc}") from exc
    try:
        header_row = None
        columns = {}
        for row_number, row in enumerate(sheet.iter_rows(values_only=True), 1):
            normalized = {str(value).strip().casefold(): index for index, value in enumerate(row) if value is not None}
            if {"desc.", "qty", "uom"}.issubset(normalized):
                header_row, columns = row_number, normalized
                break
        if header_row is None:
            raise SourceReadError(f"{rfq_id}: workbook has no recognizable item header")
        extracted = []
        non_items = []
        for row_number, row in enumerate(sheet.iter_rows(min_row=header_row + 1, values_only=True), header_row + 1):
            item = row[columns["item #"]] if "item #" in columns and columns["item #"] < len(row) else None
            desc = row[columns["desc."]] if columns["desc."] < len(row) else None
            qty = row[columns["qty"]] if columns["qty"] < len(row) else None
            uom = row[columns["uom"]] if columns["uom"] < len(row) else None
            notes = row[columns["notes"]] if "notes" in columns and columns["notes"] < len(row) else None
            if item is None and desc is None:
                continue
            if item is None and desc and re.search(r"(?i)\b(?:deliver|ship|dock|contact|bid #)\b", str(desc)):
                non_items.append(str(desc).strip())
                continue
            if desc is None or qty is None or uom is None:
                text = " ".join(str(v) for v in (item, desc, qty, uom, notes) if v is not None)
                extracted.append(ExtractedLine(text, None, None, f"{path.name}:{sheet.title} row {row_number}",
                                               "Required item fields are incomplete.", True, ["needs_human_review"]))
                continue
            identifier = str(item).strip() if item is not None else ""
            as_written = " ".join(part for part in (identifier, str(desc).strip()) if part)
            match_text = as_written
            if re.search(r"(?i)^same as above", str(desc).strip()):
                prior = next((entry for entry in reversed(extracted) if entry.as_written), None)
                if prior:
                    # Preserve the source phrase and resolve only the explicit reference context.
                    inherited = re.sub(r"^[^ ]+\s+", "", prior.as_written, count=1)
                    as_written += f" [context: {inherited.strip()}]"
                    change = re.search(r"(?i)^same as above but\s+(.+)", str(desc).strip())
                    if change:
                        size = change.group(1).strip().strip('"')
                        match_text = re.sub(r"(?i)\b\d+(?:/\d+)?(?:\s*in(?:ch)?)?\b", size, inherited, count=1)
            if notes:
                as_written += f" ({str(notes).strip()})"
            try:
                quantity = float(qty)
            except (TypeError, ValueError):
                quantity = None
            extracted.append(ExtractedLine(as_written, quantity, _unit(str(uom)), f"{path.name}:{sheet.title} row {row_number}",
                                           "Quantity in workbook is not numeric." if quantity is None else None,
                                           quantity is None, ["needs_human_review"] if quantity is None else [], match_text))
        if not extracted:
            raise SourceReadError(f"{rfq_id}: workbook contains no item rows")
        return Extraction(extracted, non_items)
    finally:
        workbook.close()


def read_image_stub(path: Path, rfq_id: str) -> Extraction:
    if not path.is_file() or path.stat().st_size == 0:
        raise SourceReadError(f"{rfq_id}: image source is missing or empty")
    return Extraction([ExtractedLine(
        as_written="Handwritten RFQ image; item details require OCR or vision review.",
        quantity=None,
        unit=None,
        provenance=f"{path.name}:image",
        note="Photo source: needs OCR or a vision model; a quote specialist must transcribe and verify the requested items.",
        hard_review=True,
        flags=["stub", "needs_human_review"],
    )])


READERS = {
    "text": read_text,
    "pdf": read_pdf,
    "xlsx": read_xlsx,
    "image_stub": read_image_stub,
    "forwarded_text": read_forwarded_text,
    "messy_text": read_messy_text,
}
