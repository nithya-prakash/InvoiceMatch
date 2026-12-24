# InvoiceMatch

Invoice-to-PO matching for German accounts payable. It reads supplier invoices (PDF, ZUGFeRD, XRechnung), checks them against § 14 UStG and the purchase order, books the clean ones into a DATEV file and sends everything else to a person. A portfolio project, not a product.

> **What is real and what is not:** all companies, people and invoices are made up. The 140 PDF invoices were processed using the real Azure Document Intelligence service. The resulting responses are saved in the repository so the demo and tests can run without credentials. The purchase orders in the results are **local files in SAP OData format, not live SAP orders**; a separate client for the SAP sandbox exists and is described below.

[![CI](https://github.com/nithya-prakash/InvoiceMatch/actions/workflows/ci.yml/badge.svg)](https://github.com/nithya-prakash/InvoiceMatch/actions/workflows/ci.yml) ![Python 3.12](https://img.shields.io/badge/python-3.12-blue) ![License MIT](https://img.shields.io/badge/license-MIT-green)

![Reviewing two invoices: the PDF beside the order lines, one approved and one rejected with a comment](docs/demo.gif)

*The review screen, driven by a script. The person in it is made up.*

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

- **E-invoices need no OCR** and had no reading error, so every clean one was approved.
- **The three clean invoices that went to review:** in two, Azure returned no material number for some lines, and descriptions like "Größe L" and "Größe XL" are too similar to match safely. In one, the order number was read with confidence 0.78, below the limit of 0.80. The rules were not loosened to win these back.
- **These numbers are optimistic.** The invoices come from a generator with four layouts, and the "scans" are only slightly rotated and noisy. Real paper would read worse.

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
uv run pytest
```

Only new PDFs need Azure. Put `AZURE_DI_ENDPOINT` and `AZURE_DI_KEY` into a git-ignored `.env`; the free F0 tier is enough. `--sap sandbox` reads orders from the SAP S/4HANA Cloud sandbox and needs `SAP_API_KEY`. `uv run python scripts/make_invoices.py` rebuilds the data set.

## Design decisions

- **Fail closed.** A missing value, a crashed check, SAP or Azure being down, or an unreadable file all lead to review. While one file is unread, later invoices wait too, because they could be duplicates of it.
- **The ground truth never touches the pipeline.** The generator writes the expected result from its own scenario, and separate test code recalculates every invoice.
- **Money is `Decimal` everywhere.** Azure returns amounts as floats, so they are taken from the printed text instead.
- **Low confidence on table lines is accepted only with proof:** quantity × price must give every line total, and the lines must add up to the net amount to the cent. Azure often scores correct table cells low.
- **Services sit behind small interfaces.** Local orders, the SAP sandbox and recorded answers are interchangeable, which is why CI runs without keys.
- **The audit log is the only state.** Every entry carries the hash of the one before it, and a separate checkpoint file shows when entries are missing at the end.
- **Each invoice is exported to DATEV once.** Every export gets a new number and holds only what no earlier export had. Finished files are never written again.
- **Untrusted input.** XML with a DOCTYPE is refused, files have a size limit, PDFs are shown as pictures, and Excel never reads invoice text as a formula.

## Compliance notes

- [EU AI Act](docs/eu_ai_act.md): why this should not be high-risk, and what is done anyway
- [GoBD](docs/gobd.md): audit trail, unchanged originals, short procedure description
- [Data protection and § 14 UStG](docs/data.md): what is processed, where, and which fields are checked

## Limitations

- Synthetic data only, made by the person who built the pipeline. There is no independent test set, each faulty invoice has only one error, and other kinds of errors or fraud were not tested.
- The scans are easy: four layouts, slight rotation and noise, no stamps, handwriting or photos.
- No run against a productive SAP system. The automated tests use made-up SAP answers, so they would not notice if SAP changed its format. SAP sandbox suppliers have no DATEV creditor number, so their invoices always go to review.
- The DATEV files follow the published format but were not imported into a real DATEV system. The program cannot stop someone from importing the same file twice.
- Passing the KoSIT validator is a technical check of the XML, not a certification. The pipeline itself does not run it on incoming invoices. The ZUGFeRD PDFs were not checked for PDF/A-3.
- Credit notes, foreign currency and invoices with several VAT rates always go to review.
- A reviewer cannot correct a misread field, only approve or reject.
- **The review screen is a local demonstration.** It has no login, roles or encryption, only answers on the same computer, and does not verify the reviewer's name. Do not put it on a network.
- The audit log shows tampering, it does not prevent it. Someone who can rewrite the log and its checkpoint together leaves no trace, unless the last hash, which every run prints, is kept elsewhere.
- The notes on the AI Act, GoBD and GDPR are my own reading, not legal advice.

## License

MIT, see [LICENSE](LICENSE).
