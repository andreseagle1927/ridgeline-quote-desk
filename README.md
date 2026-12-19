# Ridgeline Quote Desk

## Repository

Public GitHub repository: https://github.com/andreseagle1927/ridgeline-quote-desk

The pipeline creates draft quotes for human review from the supplied RFQs. It does not send quotes, reserve stock, or guarantee list price or availability. See [spec.md](spec.md) for the full implementation contract and limitations.

## How to Run

Use Python 3.10 or later. Install the two document-reader dependencies, then run from the project root:

```bash
python3 -m pip install -r requirements.txt
PYTHONPATH=src python3 -m quote_desk --repo .
```

Process one RFQ or validate without writing drafts:

```bash
PYTHONPATH=src python3 -m quote_desk --repo . --rfq rfq_03_tricounty
PYTHONPATH=src python3 -m quote_desk --repo . --no-write
```

Run the isolated evaluator and the unit suite:

```bash
PYTHONPATH=src python3 -m quote_desk.evaluate --repo .
PYTHONPATH=src python3 -m unittest discover -s tests -v
python3 check_submission.py
```

Drafts are written to `outputs/` with stable JSON serialization and atomic replacement. A failed RFQ returns a non-zero status and leaves its previous output untouched. The pipeline continues to process other RFQs so the summary can report independent failures.

## Approach

`config.json` declares input paths, RFQ IDs and formats, matching thresholds, and log level. CSV repositories validate customers, products, and cross-reference rows at startup. Format-specific readers for text, PDF, and Excel return a common canonical extraction model with internal source provenance. The handwritten image produces the permitted one-line review stub.

The matcher checks exact Ridgeline part numbers, then the competitor cross-reference table, then a deterministic catalog-description score. It rejects candidates without meaningful text evidence, marks close alternatives and stale or annotated cross-references for review, follows catalog replacements explicitly, and never substitutes an unknown part number. No LLM is enabled. Confidence is a deterministic score, not a guarantee; `matching.review_threshold` in `config.json` is 0.80. Quantity and unit ambiguity, discontinued items, and source uncertainty remain visible in flags and notes.

The core pipeline lives in `src/quote_desk/`. Readers, reference repositories, matching, schema validation, orchestration, and serialization have separate responsibilities. `evaluation.py` is the only module that reads `answer_key/`; normal extraction and matching do not load evaluation labels. Structured logs contain run-stage identifiers, durations, counts, and outcomes without copying RFQ bodies or contact data.

## Evaluation

Run `PYTHONPATH=src python3 -m quote_desk.evaluate --repo .` to regenerate `evaluation/results.json`. The evaluator processes only RFQ 01–03 and compares pipeline output to the answer keys after no semantic normalization. `extraction_accuracy` scores line-count agreement plus source phrase identity and order, quantity, and unit equality per expected line. `match_precision` is correct proposed part matches divided by all proposals (including false positives on expected no-match lines); `match_recall` is correct expected matches divided by expected-match lines. Expected no-match lines are counted separately in `additional_metrics` and are correct only when left unmatched and flagged for review or unavailable status. The image, forwarded chain, and messy email are not included in answer-key accuracy.

The evaluation set contains three RFQs and is too small to establish statistically reliable confidence calibration. Review rates and per-RFQ counts are supplemental diagnostics. Passing `check_submission.py` means the output format meets the submission contract; it does not mean product decisions are factually correct.

## Production

This is a local batch draft pipeline. Typed errors identify failed RFQs; a failed item never overwrites its previous valid draft, while other RFQs continue and the CLI returns a non-zero status. Structured console logs report a stable input fingerprint, stage duration, line counts, match methods, review counts, and outcomes. No LLM is enabled, so there is no model provider, region, inference cost, or network dependency. Runtime is measured per RFQ in the logs; this small sample does not establish a latency target. Reviewer decisions are not yet captured as feedback data. Next steps for production are a larger labeled set, a controlled process for catalog and cross-reference updates, authorized customer-specific pricing, persisted reviewer feedback, operational approval, and a separately evaluated quote-sending integration. Current list prices and warehouses are reference data only and are intentionally not included as quote commitments in the output schema.

```mermaid
flowchart LR
  RFQ[RFQ sources] --> Readers[Format readers]
  Readers --> Schema[Canonical extraction and validation]
  Customers[customers.csv] --> Draft[Quote draft service]
  Catalog[products.csv] --> Matcher[Exact, cross-reference, description match]
  Xref[cross_reference.csv] --> Matcher
  Schema --> Draft
  Matcher --> Draft
  Draft --> Output[outputs per RFQ]
  Output --> Review[Human review JSON drafts]
  Keys[answer_key, evaluation only] --> Eval[Isolated evaluator]
  Draft --> Eval
```
