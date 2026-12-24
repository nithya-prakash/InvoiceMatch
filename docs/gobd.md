# GoBD

This project shows GoBD-style techniques. It is not certified, and using it does not make anyone's bookkeeping compliant.

## Audit trail

- `audit.db` (SQLite) only accepts new entries; triggers block changes and deletions.
- Each entry contains the SHA-256 hash of the previous one. The chain is verified before every run and every decision, and a changed entry stops the program.
- `audit.head` holds the number and hash of the newest entry. If entries are cut off the end, or the checkpoint is missing, the program stops.
- An entry holds the time (UTC), file, file hash, all fields read, findings, decision, and for manual decisions the reviewer and comment.
- **Limits:** someone who can write to both files could recompute the whole chain and the checkpoint. Every run prints the last hash; keeping it somewhere else makes that visible too. A production system would add write-once storage or a signed timestamp.

## Unchanged originals

Each file is copied byte for byte to `originals/<sha256>` before its result is logged. For e-invoices this includes the XML, which is the part that counts. Files that are too large, or links, are refused and logged by name only.

## Short procedure description

1. Invoices are placed in the inbox folder.
2. `invoicematch run` reads, checks and matches each file. A file with a known hash is skipped and logged.
3. Invoices that pass every check are approved; all others wait for a person.
4. A reviewer approves or rejects with a comment. The checks run again first, so a decision never rests on old information.
5. After each run, or with a button on the review screen, approved invoices that were not exported before are written to a new numbered DATEV export. The log records which export each invoice is in. The Excel report is rebuilt.
6. The accountant imports each DATEV file once. Bookings are not marked as final (`Festschreibung` 0), so that step stays with them.

## Retention

German retention periods depend on the type of document. Invoices are generally kept for eight years under [§ 14b UStG](https://www.gesetze-im-internet.de/ustg_1980/__14b.html). Booking vouchers are generally kept for eight years, books and relevant organisational documents for ten years, and other tax-relevant documents for six years under [§ 147 AO](https://www.gesetze-im-internet.de/ao_1977/__147.html). Periods generally begin at the end of the calendar year specified by law. Longer periods or exceptions may apply. This project does not implement retention or deletion management.
