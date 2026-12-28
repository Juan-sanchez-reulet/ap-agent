# AP Agent — accounts-payable exception handling with deterministic controls

[![CI](https://github.com/Juan-sanchez-reulet/ap-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/Juan-sanchez-reulet/ap-agent/actions/workflows/ci.yml)

Supplier invoices arrive as PDFs. An LLM reads them, **deterministic accounting and tax
controls decide whether they can be trusted**, and anything doubtful is held for a human
with a diagnosis attached. Clean invoices become **draft** vendor bills in Odoo — never
posted entries — so the ERP stays the system of record.

Reading an invoice is a commodity; every ERP does OCR now. The interesting problem is the
other one: **never letting a bad invoice reach the ledger, and proving it with numbers.**
That is why the evaluation harness was built before the agent.

> **Status: an invoice goes from PDF to an Odoo draft, with human review from the command
> line.** The exception investigator, the review screen, the deployment and a pilot with a
> real company are next. See [Roadmap](#roadmap). Every number below comes from a real run.

## What it does today

```
invoice.pdf
   │
   ├─ read text layer ................................ pdfplumber (scanned PDFs are detected, not guessed at)
   ├─ extract fields ................................. Claude Haiku 5.5, structured output, 1 retry, disk cache
   │     └─ prompt rule: transcribe literally, never "fix" a wrong total
   ├─ validate (no LLM, no network, deterministic) .... arithmetic · Spanish invoicing and VAT rules · tax-ID checksums
   │                                                    vendor master (unknown vendor, changed IBAN) · duplicates
   ├─ match purchase order and goods received ........ price, quantity, already billed
   ├─ route .......................................... clean → draft · any doubt or > 1,000 € → a person
   ├─ human review ................................... approve · edit · recheck · reject, saved in Postgres
   └─ draft bill in Odoo ............................. every control runs again first; created once
```

An extraction is never trusted on its own: it is only ever *input* to code that checks it.

**If a control cannot run, the invoice is held.** A missing total, a withholding without its
rate or a page that is only an image is an issue in itself, never a skipped check. Where the
document gives another way to verify an amount (adding up the VAT bases when no subtotal is
printed), the code uses it instead of bothering a human.

## Evaluation results

> **These numbers are from 22 September 2026**, on cases G001–G010 with Gemini and prompt
> `extract-v1`. The model is now Claude Haiku 5.5, the set has 24 cases and the prompt is
> `extract-v2`; that combination has **not been measured with a live model yet**.

Ten hand-authored invoice cases: four clean (one and two VAT rates, 15% IRPF withholding
for a freelancer, 19% for rent) and six with a deliberate error, rendered across four
different layouts, one of them in English.

| | Result |
|---|---|
| Model | `gemini-3.5-flash-lite` (free tier) |
| Critical fields correct (8 fields × 10 invoices) | **100%** |
| Exception detection | **precision 100%, recall 100%** |
| False alarms on clean invoices | **0** |
| Cost / latency | 1 LLM call and ~18 s per invoice |

Detected, one case each: total that does not equal base + VAT − withholding, line total
that does not equal quantity × price, CIF with an invalid check digit, missing invoice
number, invoice addressed to another company, VAT amount that does not match its base.

**How to read that 100%.** It shows the pipeline works end to end and that the literal
transcription rule holds — the model copies a wrong total instead of silently correcting
it, which is what makes the error detectable at all. It does **not** show the extractor
generalises: ten cases, layouts authored in this repo, no scans. Still to come: invoices
built outside the repo and a real-document benchmark. Full report:
[`evals/results/`](evals/results).

Two decisions behind the harness are worth more than the score:

- **A quota error is not a failure.** A 429 from the model means a case was *not measured*;
  counting those as wrong understated accuracy at 70% and recall at 50% in the first run.
  The report separates measured from skipped cases, and a test locks that behaviour.
- **The ground truth is itself tested.** Every `expected.json` is re-run through the
  validators in CI, so a mislabelled case breaks the build instead of quietly corrupting
  the metrics.

## What happens to an invoice

| Situation | Result |
|---|---|
| Every control passes and it is 1,000 € or less | Draft in Odoo, no human |
| Only warnings, or more than 1,000 € | A person approves it |
| A blocker: wrong total, changed IBAN, duplicate, more units than received... | Held. **It cannot be approved**: correct the data, here or in the ERP, and check again, or reject it |
| The model or Odoo is down, or the process dies | `stopped`; `resume` continues from the last saved step |

Four things that could go wrong with money, and what prevents each one. All are tested.

- **Two drafts after a crash.** If the process dies after Odoo creates the draft but before
  that is saved, a plain retry would create another. Each draft carries the SHA-256 of its PDF
  in Odoo's source-document field, and the retry looks for it before writing.
- **The same invoice in two files at once.** Registering takes a Postgres lock named after the
  vendor and invoice number, so the second file waits and then sees the first as a duplicate.
- **An approval used for something else.** A decision names the exact version reviewed. If the
  invoice, its issues or the vendor's data changed since, it goes back to review.
- **Odoo adding up differently.** The draft's total is compared with the printed one. Cents from
  VAT rounded per line are settled with the printed VAT; anything else removes the draft and
  holds the invoice.

With each golden invoice's fields given as if read perfectly, no invoice with an error becomes a
draft, and the only correct ones held are a rent above 1,000 € and a credit note.

## Design

The agent being built is a **deterministic workflow with a bounded agent only where the
problem is open-ended** — the split argued in Anthropic's "Building effective agents".

```
ingest → extract → validate → match_po → assign_accounts → route
   ▲                                                         │
   │                 ┌───────────────────────────────────────┼──────────────────┐
   │                 ▼                                       ▼                  ▼
   │          investigate (blockers)              human_review (warnings,   create_draft_bill
   │          [read-only tools, 6 steps]          low confidence, >1000 €)   (clean)
   └── human edits ──┴──────────────► [interrupt] ─── approve ──────────────────┘
```

Four rules shape the code:

1. **The LLM proposes; code decides.** Every model output is schema-validated and passes
   deterministic controls before it has any effect.
2. **One writer.** Only `create_draft_bill` holds an `ErpWriter`; the investigator gets an
   `ErpReader` only — enforced by types, not by prompt wording.
3. **Drafts only.** The agent never posts or confirms a bill.
4. **Everything external is swappable**: `ErpReader`/`ErpWriter` protocols, and chat models
   behind `init_chat_model`, so tests and evals run offline with fakes and cached responses.

Full spec: [`docs/design/ap-agent-v1-design.md`](docs/design/ap-agent-v1-design.md).

### ERP integration

`OdooErp` talks to **Odoo 19 Community** over its JSON-2 API and passes the same contract
tests as `FakeErp`: vendors, orders with partial deliveries, and drafts with one or two VAT
rates, withholding for professionals and rent, exempt and reverse-charge operations, and
four-decimal prices. What Odoo has no field for (vendor type, whether it needs an order,
expense account) comes from a [policy file](config/vendor_policies.example.json); a vendor
missing from it is held. Findings from the first integration and the
traps that cost time — installing accounting before the company has a country silently
loads a generic USD chart — are in
[`docs/spikes/2026-09-odoo-json2.md`](docs/spikes/2026-09-odoo-json2.md).

## Quickstart

```bash
uv sync                      # Python 3.12 toolchain and dependencies
cp .env.example .env         # then choose how to reach Claude, see below
uv run pytest -q             # no API key and no network needed
```

Two ways to reach the model, set in `.env`:

- **Claude API** (`anthropic:claude-haiku-5-5`): a key from
  [platform.claude.com](https://platform.claude.com). Required for any deployment.
- **Your own Claude plan** (`claude_code:claude-haiku-5-5`): uses the Claude Code you are signed
  in to on this machine. For development and evals only: Anthropic does
  [not allow](https://code.claude.com/docs/en/legal-and-compliance) serving other people with it.
  Needs a recent Claude Code: 2.1.358 works, 2.1.71 lacks the `--safe-mode` option.

Process an invoice with the fictional company's data:

```bash
docker compose up -d app-db
uv run apagent submit evals/datasets/golden/G001/invoice.pdf evals/datasets/golden/G011/invoice.pdf
uv run apagent list
uv run apagent show <case>
```

Run the evaluation over the golden set (~24 LLM calls, results cached):

```bash
uv run python -m evals.run --cases evals/datasets/golden
```

Optional, a real Odoo. Create the database as described in the
[spike](docs/spikes/2026-09-odoo-json2.md) and an API key in its preferences, then:

```bash
docker compose up -d
ODOO_API_KEY=... uv run python -m scripts.seed_odoo
ODOO_API_KEY=... uv run pytest tests/erp
```

## Layout

```
src/apagent/
  domain/       Invoice, LineItem, TaxLine, Issue, Vendor, PostedBill  (Decimal money, no floats)
  validation/   tax_id · iban · arithmetic · formal · fiscal · vendor · duplicates — pure, offline
  extraction/   pdf (text-layer detection) · schema (LLM-facing types + conversion) · extractor
  matching.py   invoice ↔ purchase order ↔ goods received
  controls.py   every control together, and the invoice as a bill
  erp/          ErpReader / ErpWriter, FakeErp, OdooErp
  flow/         LangGraph graph, review decisions, locks
  cli.py        submit, list, show, approve, edit, recheck, reject, resume
  llm.py        chat model with rate limiting · claude_code.py: the same through Claude Code
  cache.py      content-hashed disk cache for model responses
  world.py      the fictional company's master data
evals/          golden dataset, metrics, runner, markdown reports
docs/           design spec, integration spike
```

## Testing

Offline by default: table-driven validator tests, `hypothesis` property tests asserting
that the arithmetic checks never fire on a correctly computed invoice (four-decimal prices,
mixed VAT rates, VAT rounded per line or per total) and never accept a wrong total, scripted fake chat models
that assert the retry carries the validation error back to the model, PDF fixtures generated
at test time, and the ground-truth consistency check described above. The flow is
attacked too: forged and replayed approvals, crashes around the write, two copies at once. CI
runs ruff, `mypy --strict` and the suite with a real Postgres on every pull request; the Odoo
half of the contract tests runs locally.

## Limitations

- Scanned invoices, and PDFs where any page has graphics but no text, are held, not read.
- Euro invoices only. Tax IDs from outside Spain are checked by format, not by checksum, and
  IDs from outside Europe are not recognised.
- The golden set is small and its layouts are self-made; see the caveat above.
- Single tenant, no authentication: the reviewer's name is typed, not verified.
- Every line of a vendor goes to the same expense account. Credit notes are held.
- The PDF is not attached to the Odoo draft yet.
- Reverse-charge purchases are registered at the general 21% rate.
- Spain only: Spanish VAT rates, IRPF withholding and the PGC chart of accounts.

## Roadmap

1. **Measure** — the 24 golden cases with Claude Haiku 5.5, then invoices made outside this repo.
2. **Exception investigator** — bounded agent with read-only tools, compared against a
   fixed-rule baseline.
3. **Deployment** — review UI, AWS, traces and cost per invoice.
4. **Pilot** — real invoices with a real user, before/after numbers, case study.
