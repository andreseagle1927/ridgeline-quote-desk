# Ridgeline Quote Desk Pipeline Specification

## 1. Purpose

Build a deterministic pipeline that turns the six supplied RFQs into reviewable quote drafts. The pipeline extracts requested items, resolves customer and product references using the supplied data, and makes uncertainty visible. It does not submit quotes, contact suppliers, reserve inventory, or treat a product match as a confirmed price or availability commitment.

The three RFQs with answer keys (`rfq_01_email`, `rfq_02_clearwater`, and `rfq_03_tricounty`) must be fully processed. The forwarded chain (`rfq_05_forwarded_chain`) and messy email (`rfq_06_messy`) must be processed as received. The handwritten image (`rfq_04_handwritten`) may be represented by one explicit review stub.

## 2. Repository inputs and deliverables

### Inputs

- `rfqs/`: six source documents in TXT, PDF, XLSX, and PNG formats.
- `customers.csv`: customer identifiers, names, regions, and pricing tiers.
- `products.csv`: 200 product records, including descriptions, units, list prices, statuses, replacements, and warehouses.
- `cross_reference.csv`: competitor part-number mappings, notes, and verification dates.
- `answer_key/`: three evaluation references. These are evaluation-only and must not be loaded by extraction, matching, or normal pipeline execution.

### Required deliverables

- `outputs/rfq_01_email.json`
- `outputs/rfq_02_clearwater.json`
- `outputs/rfq_03_tricounty.json`
- `outputs/rfq_04_handwritten.json`
- `outputs/rfq_05_forwarded_chain.json`
- `outputs/rfq_06_messy.json`
- `evaluation/results.json`
- Updated `README.md` with the required run, approach, evaluation, and production documentation.
- A test suite that exercises the pipeline and its failure cases.

The output filenames and fields are fixed by the supplied submission checker. Source filenames and mappings must be declared in configuration or discovered from input manifests, not embedded throughout business logic.

## 3. Architecture and module boundaries

Keep the application divided by responsibility. Core domain and matching logic must not depend on file formats, the CLI, or a particular model provider.

Suggested package layout:

```text
src/quote_desk/
  cli.py                 # argument parsing and process exit codes
  config.py              # validated TOML/config loading and path resolution
  domain/
    models.py            # validated domain and output models
    errors.py            # typed domain and adapter errors
  ports/
    source_reader.py     # source-reader interfaces
    repositories.py      # catalog/customer/reference interfaces
    matcher.py           # product matcher interface
  adapters/
    readers/             # TXT, PDF, XLSX, image/stub readers
    csv_repositories.py  # catalog, customer, cross-reference loading
    output_json.py       # stable JSON serialization and atomic writes
  services/
    extraction.py        # orchestration and canonicalization
    matching.py          # match strategy ordering and confidence policy
    quote_draft.py       # pipeline coordination and review decisions
  evaluation/            # isolated evaluator; sole runtime reader of answer_key
tests/
```

Use dependency injection at service boundaries. Each reader implements one source-reader interface and returns the same canonical extraction model. Catalog, customer, and cross-reference access are injected repositories. Matching strategies implement a common interface and return a candidate plus evidence. The orchestration service depends on these abstractions, not concrete libraries.

Prefer cohesive classes or small pure functions; avoid one large script, hidden global state, parallel implementations of the same parsing rule, and catch-all exception handling that discards errors. Use a typed application error hierarchy so the CLI can report actionable failures while preserving the original exception as context.

## 4. Configuration and data handling

Use a validated configuration file (for example `config.toml`) for input paths, output paths, RFQ manifest entries, parser options, matching threshold, and logging level. Resolve paths relative to the project root or an explicit `--repo` path, never the caller's current directory by accident. Reject missing required paths, malformed configuration, duplicate RFQ IDs, and path collisions before processing.

Do not hardcode customer names, product data, competitor mappings, price values, RFQ quantities, or product-specific answers in source code. Load them from the supplied data files. Parsing rules specific to document structure belong in the corresponding reader adapter. Keep match weights, confidence thresholds, and review policy in validated configuration with documented defaults.

Validate CSV headers and rows on load. Reject duplicate Ridgeline part numbers and malformed required fields. Preserve optional blank values as null. Do not silently drop malformed rows: report the source file, row number, and field, then fail startup for invalid reference data rather than producing unreliable quotes.

## 5. Canonical schema and validation

Use one canonical schema internally and validate it both after extraction and immediately before serialization. JSON Schema or an equivalent typed validation layer may implement the schema, but one source of truth must govern input models and output validation. Validation errors must identify the RFQ, line, field path, and invalid value without logging secrets.

### RFQ draft

Each output is a UTF-8 JSON object with these allowed top-level fields:

| Field | Type | Rules |
|---|---|---|
| `rfq_id` | string | Must match the output filename stem. |
| `customer_id` | string or null | Must be resolved from `customers.csv` when supported by the source. |
| `customer_name` | string or null | Resolved display name where known. |
| `lines` | array of line objects | Must contain at least one line, including a review stub for the image RFQ. |
| `non_item_rows` | array of strings, optional | Delivery instructions and other relevant text that is not a requested product. |

Do not emit undeclared top-level or line fields. In particular, do not emit `expected_part_number`; that field belongs to evaluation reference files only.

### Quote line

| Field | Type | Rules |
|---|---|---|
| `line` | integer | 1-based, contiguous source order. |
| `as_written` | non-empty string | Source text retained faithfully; normalize whitespace only. |
| `quantity` | finite number or null | Null when absent or genuinely ambiguous; never infer a quantity. |
| `unit` | string or null | Preserve a source unit if known; otherwise use the matched Ridgeline unit only when the conversion is unambiguous. |
| `ridgeline_part_number` | string or null | A validated active part or explicit discontinued/replacement decision; null if unresolved. |
| `match_method` | string or null | One of `ridgeline_part_number`, `cross_reference`, `description`, `llm`; null if no match was made. |
| `confidence` | number in [0, 1] or null | Calibrated confidence for a proposed match; null when there is no candidate. |
| `needs_review` | boolean | True when extraction, unit, quantity, candidate, status, or substitution needs human action. |
| `flags` | array of strings | Machine-readable reasons, such as `needs_human_review`, `not_carried`, `discontinued_replaced`, `unit_mismatch`, or `stub`. |
| `note` | string or null, optional | Concise evidence, ambiguity, or required reviewer action. |

The exact allowed `match_method` values and required fields must remain compatible with `check_submission.py`. A candidate may have low confidence and still be returned, but it must have `needs_review: true`. An unresolved line has null `ridgeline_part_number`, `match_method`, and `confidence`, plus a review flag and explanatory note. Every proposed match must have a numeric confidence score.

Do not invent values to satisfy required fields. If a line cannot be parsed, preserve the available source wording, set unknown quantity/unit to null, return no match, flag it for review, and explain what is missing.

## 6. Extraction behavior

Readers produce canonical, ordered line candidates and non-item notes. They must distinguish line items from headers, addresses, ship-to instructions, contact details, deadlines, and email history. Preserve provenance internally (source file, page/sheet/message and row or text span) for logs and evaluation; the submission JSON remains limited to the checker schema.

- **RFQ 01, email TXT:** extract all five requested lines, including the unresolved reference to a prior grease order. Do not guess what “same grease cartridges as last order” means.
- **RFQ 02, Clearwater PDF:** extract the six numbered lines, units, and quantities. Preserve the request's acceptance of equivalents as context; do not infer that a discontinued item is acceptable without recording the substitution.
- **RFQ 03, Tri-County XLSX:** extract the eight requested rows in order. Resolve “same as above but 1/2-inch” from its explicit reference to the preceding item. Store the delivery instruction as a non-item row. Preserve unit and package notes such as “pail” and “case of 12.”
- **RFQ 04, handwritten PNG:** one output line may stub the whole RFQ with `flags: ["stub"]`, `needs_review: true`, and a note stating that the photo needs OCR or a vision model. The checker requires exactly one line for a stubbed RFQ.
- **RFQ 05, forwarded email:** use the latest applicable requested changes in the thread. Treat the forwarded correction of motor horsepower and gasket quantity as superseding the earlier values; retain unchanged grease request. Preserve the final source wording and note thread-based resolution in provenance.
- **RFQ 06, messy email:** extract explicit lines conservatively. Phrases such as “a few boxes,” “whatever you have that's equivalent,” and “we usually get boxes” are not precise quantities or package conversions. Set unknown values to null and request review rather than inventing them.

Parser errors must be localized: a malformed line should not discard successfully parsed lines from the same RFQ. A corrupt or unreadable source should produce a failed run for that RFQ with a structured error; it must not produce a seemingly complete empty quote. A run with any failed RFQ must exit non-zero and must not replace that RFQ's last valid output.

## 7. Matching and review policy

For each extracted line, apply matching strategies in this order:

1. **Exact Ridgeline part number:** normalize case and surrounding whitespace, then require an exact catalog key. Do not fuzzy-correct a nearly matching part number.
2. **Cross-reference:** look up the exact competitor and competitor part number in `cross_reference.csv`. Validate the target against `products.csv`. Check product status and `replaced_by` before returning a quoteable candidate. If mappings conflict, are stale under configured policy, or contain unresolved notes, mark for review and retain the evidence.
3. **Description fallback:** compare normalized, tokenized source description with catalog description and relevant attributes. Use a simple deterministic method (for example token similarity with weighted exact attribute agreement). Require a configurable minimum score and a clear margin over the next candidate. Record the candidate evidence and score. Do not match solely on broad category terms when distinguishing attributes are absent.
4. **Optional LLM fallback:** may be added behind the matcher interface, disabled by default. It must return structured candidate data, use only provided catalog candidates, never invent a part number, record provider/model/configuration and a redacted request identifier, and always leave uncertain results for review. Deterministic strategies must continue to work if the model is unavailable.

All final candidates must exist in the catalog. Inactive items must not be silently presented as active. When a discontinued cross-reference has a replacement, return the replacement only when the data explicitly identifies it, set `discontinued_replaced`, set `needs_review: true`, and explain the original and replacement in `note`.

Confidence must be a calibrated estimate of the correctness of the proposed product match, not a match-method label. Start with transparent deterministic score components and calibrate them against the three answer-key RFQs in evaluation. Define the review threshold in configuration. A candidate below threshold, a close runner-up, an ambiguous package/unit, or uncertain source extraction requires review. A high score cannot clear a hard ambiguity, discontinued status, or explicit review flag. Never assign a high confidence merely because an exact cross-reference row exists if its target is invalid or problematic.

Units and package quantities must not be silently converted unless the product data or source explicitly supports the conversion. Keep `quantity` in the requested selling unit and use the schema's `unit` consistently. Record unresolved conversions for the quote specialist.

## 8. Pipeline flow, errors, and idempotency

For each run:

1. Load and validate configuration and reference data.
2. Discover or validate the configured RFQ manifest.
3. Read each source through its adapter and extract canonical candidates.
4. Validate extracted candidates and preserve parse issues as review flags.
5. Match candidates using the ordered strategy chain.
6. Apply review policy and validate final drafts.
7. Serialize each successful output deterministically and atomically.
8. Emit a run summary and evaluation only when evaluation was explicitly requested.

The same input bytes, configuration, and reference data must produce byte-for-byte identical draft JSON (stable key order, line order, whitespace, and no volatile timestamps in quote outputs). Write to a temporary file in the destination directory, flush and close, then atomically replace the destination. Do not leave partial JSON on failure. Calculate input/config/reference hashes in run metadata to identify stale outputs. A repeated run must not duplicate lines, append duplicate records, or mutate the source inputs.

Support selecting one RFQ or all RFQs and explicit input/output roots. Return non-zero process status on configuration, reference data, source-read, schema, or output-write failures. Continue processing independent RFQs after a per-RFQ failure, report all failures in the summary, and preserve each failed RFQ's prior valid output. Avoid logging sensitive values; this sample contains contact data, so keep operational logs focused on identifiers and redacted excerpts.

## 9. Observability

Use structured logs with timestamp, severity, run ID, RFQ ID, stage, duration, and outcome. Log counts for extracted lines, matched lines by method, review-required lines, non-item rows, and errors. Include source location and field paths on actionable errors. Do not log full email bodies, private contact details, environment values, credentials, or model prompts containing unnecessary personal data.

Provide a concise CLI summary per RFQ and for the full run. Make verbosity configurable. Do not add a background monitoring service for this batch pipeline; logs and run summaries are sufficient for this scope.

## 10. Evaluation isolation and metrics

Normal extraction and matching must not import `answer_key`, read expected answers, or change behavior based on evaluation mode. The evaluation package is the only component allowed to load answer keys. It invokes the production pipeline as a black box against the three keyed RFQs and compares produced drafts after normalizing only documented, non-semantic formatting differences.

Evaluation artifacts belong under `evaluation/`; never place expected part numbers or labels in `outputs/`, production configuration, logs, or runtime caches. Keep evaluation results separate from quote drafts and clearly distinguish measured quality from checker-format success.

Report these required numeric metrics, each in [0, 1], in `evaluation/results.json`:

- `threshold`: the configured confidence review threshold used for the evaluated run.
- `extraction_accuracy`: correctly extracted required line facts divided by all scored required facts, with the fact definition documented (line presence/order, quantity, and unit).
- `match_precision`: correct proposed matches divided by all proposed matches.
- `match_recall`: correctly matched answer-key lines divided by all answer-key lines with an expected match.
- `additional_metrics`: object with documented metrics such as line-detection precision/recall, review rate, unresolved rate, and per-RFQ results.

Lines whose answer key explicitly expects no match are scored as correct only when the system leaves them unmatched and clearly flags review or unavailable status. The image RFQ has no answer key and is excluded from accuracy denominators. RFQ 05 and 06 may have manual review notes, but do not claim answer-key accuracy for them. Document the small evaluation set and avoid treating the resulting confidence calibration as statistically conclusive.

## 11. Testing requirements

Use isolated unit tests for pure logic and fixture-based adapter tests. Tests must not require network access, production credentials, or a live LLM. If an LLM adapter is implemented, test it with a fake provider and malformed, unavailable, and out-of-catalog responses.

Required test coverage:

- Schema acceptance/rejection, null handling, finite numeric values, confidence bounds, contiguous line numbers, and forbidden extra fields.
- CSV loading: valid input, missing headers, malformed rows, duplicate part numbers, unknown customer, and invalid replacement targets.
- Text, PDF, and workbook readers: expected line order/count, non-item rows, empty/corrupt files, and source-location provenance.
- Forwarded-thread precedence: revised values win; unchanged original lines remain; quoted or superseded content is not duplicated.
- Messy/ambiguous extraction: unknown quantities and units remain null and trigger review.
- Image stub: exactly one review line, required reason, and compatibility with checker rules.
- Matcher precedence and evidence for exact Ridgeline part numbers, cross-reference matches, description fallback, no-match, ambiguity, discontinued items, and replacement products.
- Review threshold behavior, unit/package mismatch, deterministic confidence, and invalid candidate rejection.
- Idempotency: repeated run produces identical JSON and no duplicate or partial output.
- Error handling: one corrupt RFQ does not corrupt successful outputs; a failed RFQ does not overwrite its last valid file; CLI returns a non-zero status.
- Evaluation isolation: pipeline modules do not load answer-key data; only evaluator tests may use answer-key fixtures.
- End-to-end outputs satisfy `check_submission.py`'s required files, JSON contract, and stub policy.

Tests should assert behavior and public interfaces rather than private implementation details. Keep synthetic fixtures small and avoid copying answer-key labels into production test fixtures. Evaluation tests may compare to the answer keys in the isolated evaluation package.

## 12. Acceptance criteria

The implementation is ready for specialist review when:

1. All six required output JSON files exist and pass the supplied checker schema.
2. RFQ 01–03 are fully extracted without stubs; uncertain facts are explicitly flagged rather than guessed.
3. RFQ 05 reflects the latest forwarded changes, RFQ 06 preserves ambiguity, and RFQ 04 uses an allowed review stub with a reason.
4. Matching checks exact internal part numbers first, then cross-references, then a deterministic description fallback; every proposed match has a numeric confidence and every unresolved line has a clear review reason.
5. No output leaks answer-key-only fields or reads the answer keys during normal pipeline execution.
6. Re-running with unchanged inputs is idempotent and produces stable output.
7. Unit and integration tests cover the cases in Section 11, and the evaluation results are reproducible and documented.
8. README documents commands, architecture, matching and threshold decisions, evaluation definitions, limitations, and a production-flow diagram.

## 13. Known limits

The source set is small, the evaluation set has only three labeled RFQs, and the cross-reference data includes dated or ambiguous notes. Confidence numbers therefore require explicit calibration and must not be presented as guarantees. The handwritten RFQ is intentionally a stub until OCR or vision support is implemented and evaluated. The outputs are quote drafts for human review, not approved customer quotes.
