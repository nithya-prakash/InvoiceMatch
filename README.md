# InvoiceMatch

**Why it exists:** Accounts-payable teams check each supplier invoice by hand against the order and the delivery before booking it. InvoiceMatch does those checks, books the clean invoices and sends only the doubtful ones to a person.

InvoiceMatch checks German supplier invoices against purchase orders. It reads PDFs and e-invoices (ZUGFeRD, XRechnung), checks the fields § 14 UStG asks for, and compares every line with what was ordered and received. Clean invoices are booked into a DATEV file. The rest are sent to a review screen for a human decision. This is a portfolio project.

> **What is real and what is not:** all companies, people and invoices are made up. The 140 PDF invoices were processed using the real Azure Document Intelligence service. The resulting responses are saved in the repository so the demo and tests can run without credentials. The purchase orders in the results are **local files in SAP OData format, not live SAP orders**; a separate client for the SAP sandbox exists and is described below.

[![CI](https://github.com/nithya-prakash/InvoiceMatch/actions/workflows/ci.yml/badge.svg)](https://github.com/nithya-prakash/InvoiceMatch/actions/workflows/ci.yml) ![Python 3.12](https://img.shields.io/badge/python-3.12-blue) ![License MIT](https://img.shields.io/badge/license-MIT-green)

![Reviewing two invoices: the PDF beside the order lines, one approved and one rejected with a comment](docs/demo.gif)

*The review screen, driven by a script. The person in it is made up.*

**Live demo page:** [nithya-prakash.github.io/InvoiceMatch](https://nithya-prakash.github.io/InvoiceMatch/) shows the decision, the reasons, the invoice lines next to the order and goods receipt, and the first page for all 200 sample invoices. GitHub Actions rebuilds it from the pipeline on every push (`eval/build_demo.py`), with the recorded Azure answers, so it costs nothing and always matches the code. It is read-only: the review screen itself runs locally.

## Results

The most important number is false approvals: wrong invoices approved without a person looking. Measured on 200 synthetic invoices, 80 of them with exactly one planted error, using recorded Azure Document Intelligence answers for the PDFs and local purchase orders.

**Read the 80 of 80 with care.** It covers the 80 errors I planted myself, in eight categories the rules were written for. It says the rules work as designed, not that every error in real invoices would be found.

| What | Result |
|---|---|
| **False approvals** | **0 of 80** faulty invoices |
| Planted errors reported with the right code | 80 of 80 (synthetic errors only) |
| Clean invoices approved without a person | 117 of 120 |
| All invoices approved without a person | 117 of 200 (58.5%) |
| Decision and error codes exactly right | 195 of 200 |
| E-invoices accepted by the official KoSIT validator | 56 of 60; the other 4 contain a planted error that breaks the standard itself |
| Azure pages for one full run | 179 |
| Time per invoice | about 1 ms of own processing; about 9 s per PDF while recording the Azure answers one by one on the free tier |

### E-invoice or scan?

| Read correctly | E-invoice (XML) | Digital PDF | PDF that looks scanned |
|---|---|---|---|
| Invoice number, dates, order number, tax IDs, all amounts | 60 of 60 | 70 of 70 | 70 of 70 |
| Supplier address | 60 of 60 | 69 of 70 | 69 of 70 |
| Line quantity and price | 371 of 371 | 443 of 443 | 371 of 371 |
| Line material number | 371 of 371 | 431 of 443 | 371 of 371 |
| Line description | 371 of 371 | 434 of 443 | 371 of 371 |
| Clean invoices approved | 36 of 36 | 40 of 42 | 41 of 42 |

E-invoices skip OCR completely, had no reading errors, and every clean one was approved.

Three clean invoices still ended up in review. In two of them Azure returned no material number for some lines, and descriptions like "Größe L" and "Größe XL" are too similar to match safely. In the third, the order number was read with confidence 0.78, just under the limit of 0.80. I left the rules as they were, since loosening them for three invoices would only tune them to my own test data.

Expect worse numbers on real paper. My invoices come from a generator with four layouts, and the "scans" are only slightly rotated and noisy.

<details><summary>Recall per exception type</summary>

| Code | Found |
|---|---|
| NO_PO (no order number, or a typo in it) | 18 of 18 |
| PRICE_VARIANCE | 12 of 12 |
| QTY_OVER | 12 of 12 |
| DUPLICATE | 12 of 12 |
| VAT_MISMATCH | 10 of 10 |
| TOTAL_MISMATCH | 6 of 6 |
| MISSING_MANDATORY_FIELD | 6 of 6 |
| SUPPLIER_MISMATCH | 4 of 4 |

LOW_CONFIDENCE and PROCESSING_ERROR are not planted; unit tests cover them.
</details>

The numbers come from `invoicematch eval`, which writes [eval/results/results.json](eval/results/results.json); a test fails when that file is out of date. Two exceptions: the KoSIT result comes from `scripts/check_kosit.py`, and the recording speed was measured once.

### At 10,000 invoices

`eval/scale_eval.py` generates the same mix 50 times over and runs the pipeline on it, with orders from the generated SAP file. All 10,000 are e-invoices (ZUGFeRD, XRechnung CII and UBL): Azure answers are recorded for the 200 PDFs only, so OCR is not part of this run. One run on my laptop (Apple silicon), written to [eval/results/scale.json](eval/results/scale.json):

| What | Result |
|---|---|
| **False approvals** | **0 of 4,000** faulty invoices |
| Clean invoices approved without a person | 6,000 of 6,000 |
| Decision and error codes exactly right | 10,000 of 10,000 |
| Decisions per second | 508 (median 1.7 ms per invoice, 95th percentile 3.9 ms) |
| Full run with DATEV files, Excel report and audit log | 39 s |
| Generating the 10,000 files (about 500 MB) | 109 s |

The first run at this size found three problems that the 200 invoices had hidden:

- **The duplicate check slowed down as invoices piled up.** It compared each invoice with every earlier one, with a fuzzy name match per pair, and the local SAP lookup scanned every goods receipt on each call. That gave 89 invoices a second, and the last thousand took 4 to 5 times as long per invoice as the first. Earlier invoices are now grouped by VAT ID and supplier name, and receipts by order. The decisions stayed the same on both data sets. The check still grows with the number of invoices from one supplier (median 1.3 ms for the first thousand, 2.4 ms for the last).
- **All 200 small-business invoices (§ 19 UStG, no VAT) went to review.** My generator wrote their e-invoices without the tax number and the exemption reason that a real one carries. The reader already handled both, so the generator now writes them (VAT category E). These invoices weren't checked with the KoSIT validator.
- **11 invoices were labelled clean but looked like duplicates:** the same supplier and amount within 30 days, for example the two halves of a split delivery coming out identical. The pipeline was right to stop them. The generator now avoids such clashes, and its expected results agree with the independent test checker on all 10,000.

One case from the 200 can't exist as an e-invoice: the XML schema rejects an invoice without an invoice number. So the larger set uses the other two missing-field cases instead.

## How it works

```mermaid
flowchart LR
    A[Inbox] --> B{XML inside?}
    B -- yes --> C[Read XML]
    B -- no --> D[Azure Document Intelligence]
    C --> E[One invoice record]
    D --> E
    E --> F[§ 14, VAT, totals, duplicates]
    S[(Purchase orders and receipts<br/>local files or SAP sandbox)] --> G[Order match]
    E --> G
    F --> H{All checks ran and passed?}
    G --> H
    H -- yes --> I[DATEV, Excel]
    H -- no --> J[Review screen]
    J -- approved --> I
    H --> K[(Audit log)]
    J --> K
```

1. **Read** ([app/einvoice.py](app/einvoice.py), [app/extract_azure.py](app/extract_azure.py)): ZUGFeRD and XRechnung (CII and UBL) are read straight from the XML; other PDFs go to `prebuilt-invoice`.
2. **Check** ([app/checks.py](app/checks.py)): the mandatory fields of § 14 UStG, VAT rates 19, 7 and 0, the arithmetic, duplicates and reading confidence.
3. **Match** ([app/match.py](app/match.py)): supplier by VAT ID, lines by material number, quantity against ordered and received, price within 2% or 1 € per line. Part invoices are added up.
4. **Decide** ([app/decide.py](app/decide.py)): approval only if every check ran and found nothing.
5. **Review** ([app/review.py](app/review.py)): the invoice beside the order, differences marked. Approving or rejecting needs a name and a comment.
6. **Output**: numbered DATEV booking batches, one file per month, an Excel report, and an append-only audit log.

All thresholds are in [config.toml](config.toml).

### Where SAP comes in

| | Local orders | SAP sandbox client |
|---|---|---|
| Used for | all results above, tests, the demo | `--sap sandbox`, and its own tests |
| Data | 182 made-up orders with goods receipts, in the same OData shape | SAP's public S/4HANA Cloud demo system, read-only |
| Code | `LocalOrders` in [app/sap.py](app/sap.py) | [app/sap_sandbox.py](app/sap_sandbox.py) |
| Checked by | 200 invoices | automated tests with made-up SAP answers: three saved orders, and all 200 invoices against a simulated SAP server. The live sandbox was tried by hand |

The sandbox could not be used for the evaluation: the orders I sampled mostly have one line, the main suppliers have no VAT ID, and none use 7% VAT. There is no connection to a productive SAP system.

No original SAP answers are in this repo. `scripts/record_sap.py` writes the saved ones in the structure the live sandbox returned, with invented suppliers, orders and materials.

## Quickstart

Needs [uv](https://docs.astral.sh/uv/). No keys: the Azure answers for the sample invoices are in the repo.

```bash
git clone https://github.com/nithya-prakash/InvoiceMatch.git
cd InvoiceMatch
uv sync
uv run invoicematch run data/inbox    # writes output/: DATEV files, report.xlsx, audit.db
uv run invoicematch review            # review screen on http://localhost:7860, no login
uv run invoicematch eval              # compare with the ground truth
uv run python eval/scale_eval.py --scale 50   # 10,000 e-invoices: speed and false approvals, about 3 min
uv run pytest
```

Only new PDFs need Azure. Put `AZURE_DI_ENDPOINT` and `AZURE_DI_KEY` into a git-ignored `.env`; the free F0 tier is enough. `--sap sandbox` reads orders from the SAP S/4HANA Cloud sandbox and needs `SAP_API_KEY`. `uv run python scripts/make_invoices.py` rebuilds the data set; `--scale 50 --root DIR` writes 10,000 e-invoices to another folder.

## Design decisions

The goal behind most of the code is that a wrong invoice should never be approved. If a value is missing, a check crashes, or SAP or Azure is down, the invoice goes to review. An unreadable file even holds up the invoices after it, because any of them could be its duplicate. That is strict, and one broken file can block a whole batch until someone deals with it.

The generator writes the expected result for each invoice from its own scenario and never imports pipeline code. Separate test code recalculates every invoice, so a bug in the checks can't hide in the ground truth.

Some smaller choices:

- Amounts are `Decimal` throughout. Azure returns floats, so I parse the printed text instead.
- Azure often gives low confidence to table cells it has read correctly. I accept those only if quantity × price matches every line total and the lines add up to the net amount to the cent.
- Orders and PDF reading sit behind small interfaces. That is how CI runs without keys: it uses local orders and saved Azure answers.
- DATEV and Excel output come from the audit log. Its entries are chained by hash, and a checkpoint file shows if entries are missing at the end.
- An invoice is exported to DATEV once. Each export gets a new number, and finished files are never rewritten.
- Invoices count as untrusted input: XML with a DOCTYPE is refused, file size is limited, PDFs are shown as pictures, and Excel treats invoice text as plain text.

## Compliance notes

- [EU AI Act](docs/eu_ai_act.md): why this should not be high-risk, and what is done anyway
- [GoBD](docs/gobd.md): audit trail, unchanged originals, short procedure description
- [Data protection and § 14 UStG](docs/data.md): what is processed, where, and which fields are checked

## Limitations

**Data.** Everything is synthetic, and I made both the data and the pipeline, so there is no independent test set. The scans are easy: no stamps, handwriting or photos. Each faulty invoice has exactly one error. I didn't test combinations, other kinds of errors, or fraud.

**SAP and DATEV.** Neither has been tried with a productive system. The SAP tests use made-up answers and wouldn't notice a change in SAP's format. Suppliers from the SAP sandbox have no DATEV creditor number, so their invoices always go to review. The DATEV files follow the published format, but I never imported one into DATEV, and nothing stops a person from importing the same file twice.

**E-invoices.** The KoSIT validator is a technical check of the XML and doesn't certify anything. I ran it on the sample invoices; the pipeline doesn't run it on incoming ones. The ZUGFeRD PDFs weren't checked for PDF/A-3.

**Scope.** Credit notes, foreign currency and invoices with several VAT rates always go to review. Reviewers can approve or reject, but can't correct a misread field.

**Security.** The review screen is a local demonstration and must not be put on a network. It only answers on the same computer, has no login, roles or encryption, and doesn't verify the reviewer's name. The audit log makes tampering visible but can't prevent it: someone who rewrites both the log and its checkpoint leaves no trace, unless the last hash, which every run prints, is kept elsewhere.

The notes on the AI Act, GoBD and GDPR are my own reading and no legal advice.

## License

MIT, see [LICENSE](LICENSE).
