import csv
import math
from datetime import date
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .errors import ReferenceDataError
from .models import Product


def _read_csv(path: Path, required: set) -> List[dict]:
    try:
        with path.open(newline="", encoding="utf-8-sig") as handle:
            reader = csv.DictReader(handle)
            headers = set(reader.fieldnames or [])
            missing = required - headers
            if missing:
                raise ReferenceDataError(f"{path.name}: missing columns {sorted(missing)}")
            rows = list(reader)
            if not rows:
                raise ReferenceDataError(f"{path.name}: contains no data rows")
            for row_number, row in enumerate(rows, 2):
                if None in row:
                    raise ReferenceDataError(f"{path.name}:{row_number}: row contains more values than the header")
            return rows
    except OSError as exc:
        raise ReferenceDataError(f"cannot read {path}: {exc}") from exc


class CustomerRepository:
    def __init__(self, path: Path):
        self.by_id = {}
        self.by_normalized_name = {}
        for row_number, row in enumerate(_read_csv(path, {"customer_id", "name", "region", "pricing_tier"}), 2):
            customer_id = (row.get("customer_id") or "").strip()
            name = (row.get("name") or "").strip()
            if not customer_id or not name or not (row.get("region") or "").strip() or not (row.get("pricing_tier") or "").strip():
                raise ReferenceDataError(f"{path.name}:{row_number}: customer_id, name, region, and pricing_tier are required")
            if customer_id in self.by_id:
                raise ReferenceDataError(f"{path.name}:{row_number}: duplicate customer_id {customer_id}")
            self.by_id[customer_id] = {"customer_id": customer_id, "name": name}
            self.by_normalized_name[self.normalize(name)] = customer_id

    @staticmethod
    def normalize(value: str) -> str:
        return " ".join(value.casefold().replace(".", "").split())

    def find_name(self, name: str) -> Optional[dict]:
        customer_id = self.by_normalized_name.get(self.normalize(name))
        return self.by_id.get(customer_id) if customer_id else None


class ProductRepository:
    REQUIRED = {"part_number", "description", "category", "unit", "list_price", "status", "replaced_by", "primary_warehouse"}

    def __init__(self, path: Path):
        self.products: Dict[str, Product] = {}
        for row_number, row in enumerate(_read_csv(path, self.REQUIRED), 2):
            try:
                pn = (row["part_number"] or "").strip().upper()
                description = (row["description"] or "").strip()
                category = (row["category"] or "").strip()
                unit = (row["unit"] or "").strip()
                status = (row["status"] or "").strip().lower()
                price = float(row["list_price"])
                if not pn or not description or not category or not unit or status not in {"active", "discontinued"}:
                    raise ValueError("required product field is blank or invalid")
                if not math.isfinite(price) or price < 0:
                    raise ValueError("list_price must be a finite non-negative number")
                if pn in self.products:
                    raise ValueError(f"duplicate part number {pn}")
                self.products[pn] = Product(pn, description, category, unit, price, status,
                                            (row["replaced_by"] or "").strip().upper() or None,
                                            (row["primary_warehouse"] or "").strip() or None)
            except (KeyError, ValueError) as exc:
                raise ReferenceDataError(f"{path.name}:{row_number}: invalid product row: {exc}") from exc
        for product in self.products.values():
            if product.replaced_by and product.replaced_by not in self.products:
                raise ReferenceDataError(f"{path.name}: {product.part_number} replacement {product.replaced_by} is missing")

    def get(self, part_number: str) -> Optional[Product]:
        return self.products.get(part_number.strip().upper())

    def all(self) -> List[Product]:
        return list(self.products.values())


class CrossReferenceRepository:
    REQUIRED = {"competitor", "competitor_part_number", "ridgeline_part_number", "notes", "last_verified"}

    def __init__(self, path: Path, products: ProductRepository):
        self.rows: Dict[Tuple[str, str], List[dict]] = {}
        self.by_part: Dict[str, List[dict]] = {}
        for row_number, row in enumerate(_read_csv(path, self.REQUIRED), 2):
            competitor = (row["competitor"] or "").strip().casefold()
            external = (row["competitor_part_number"] or "").strip().upper()
            target = (row["ridgeline_part_number"] or "").strip().upper()
            if not competitor or not external or not target:
                raise ReferenceDataError(f"{path.name}:{row_number}: competitor and part numbers are required")
            if target not in products.products:
                raise ReferenceDataError(f"{path.name}:{row_number}: unknown Ridgeline target {target}")
            verified = (row["last_verified"] or "").strip()
            if verified:
                try:
                    date.fromisoformat(verified)
                except ValueError as exc:
                    raise ReferenceDataError(f"{path.name}:{row_number}: invalid last_verified date") from exc
            record = {"competitor": competitor, "external": external, "target": target,
                      "notes": (row["notes"] or "").strip(), "last_verified": verified or None}
            self.rows.setdefault((competitor, external), []).append(record)
            self.by_part.setdefault(external, []).append(record)

    def find(self, external: str, competitor: Optional[str] = None) -> List[dict]:
        external = external.strip().upper()
        if competitor:
            return list(self.rows.get((competitor.strip().casefold(), external), []))
        return list(self.by_part.get(external, []))
