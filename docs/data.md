# Data

## Synthetic data

Every supplier, person, address, VAT ID, IBAN, invoice and local order is made up by `scripts/make_invoices.py`. Names are obvious placeholders ("Muster Metallbau GmbH"), and the postcodes and bank codes do not exist.

The SAP answers used by the automated tests are made up too, by `scripts/record_sap.py`: they keep the structure of the real service but contain no SAP records. The live SAP sandbox was only tried by hand, and nothing from it is stored in this repo.

## With real invoices

- **Personal data:** a company's invoice contains little, but a sole trader's name, address, tax number and bank details are personal data under the GDPR. So are contact persons and the reviewer's name in the audit log.
- **Purpose and legal basis** (my own reading, not legal advice): paying invoices and keeping records. Art. 6(1)(b) (contract) can apply only where the person is a party to the contract, such as a sole trader. Contact persons and employees may need a different basis, for example legitimate interests (Art. 6(1)(f)). Keeping records that the law requires can rest on a legal obligation (Art. 6(1)(c)).
- **Minimisation:** only fields needed for checks and booking are kept. Azure also returns IBANs; they are ignored. E-invoices never leave the machine; only PDFs without XML are sent to Azure.
- **Region:** the Azure resource is in Germany West Central. According to [Microsoft](https://learn.microsoft.com/en-us/azure/foundry/responsible-ai/document-intelligence/data-privacy-security), input and results are stored for 24 hours, then deleted, and not used for any other purpose. A data processing agreement would be needed.
- **Retention and deletion** (my own reading, not legal advice): retention periods depend on the type of document, see [gobd.md](gobd.md). The exception to the right to erasure in Art. 17(3)(b) applies only as far as the processing is necessary to meet a legal obligation. Each deletion request therefore needs its own assessment, including whether the data can be restricted or separated from other processing. This project supports neither: its audit log is append-only.
- **Access:** there is no login, and the audit log and originals are not encrypted. The program is a local demonstration; a real deployment needs a login, roles and encryption.

## Fields checked under § 14 (4) UStG

| [§ 14 (4)](https://www.gesetze-im-internet.de/ustg_1980/__14.html) | Checked |
|---|---|
| No. 1: name and address of supplier and customer | present; the customer must be the configured company |
| No. 2: tax number or VAT ID | one of them present |
| No. 3: issue date | present and readable |
| No. 4: invoice number | present; duplicates are reported |
| No. 5: quantity and description | present on every line, quantity above zero |
| No. 6: date of supply | present |
| No. 7: net amount per tax rate | present; invoices with several rates go to review |
| No. 8: tax rate and amount, or a note on the exemption | present and recalculated; 0% needs the small-business note (§ 19 UStG) |

Not checked: agreed discounts (No. 7), the special cases in No. 9 and 10, whether a VAT ID is really registered, and the simplified rules for small invoices up to 250 €.
