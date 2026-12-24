# EU AI Act

My own reading, not legal advice.

**What counts as AI here:** only Azure Document Intelligence, a pre-trained model that reads text from PDFs. Checks, matching and decisions are fixed rules with thresholds in `config.toml`. Nothing is trained.

**Risk classification:** Based on the intended purpose of this portfolio project, it does not appear to fall within the high-risk use cases listed in Annex III of the [AI Act](https://eur-lex.europa.eu/eli/reg/2024/1689/oj). It processes supplier invoices against purchase orders; it does not assess natural persons. A real deployment would need its own assessment, particularly if the intended purpose changed, for example to assess or rate individual business owners.

**Done anyway, because wrong payments are a real risk:**

| Principle | In this project |
|---|---|
| Human oversight | Anything unclear goes to a person, who sees the original beside the order and must give a reason. They can reject every invoice in the queue. |
| Logging | Every automatic and human decision is in the audit log with its reasons. |
| Transparency | Each finding has a code and a plain sentence. Reading confidence is stored per field. |
| Accuracy | Measured against ground truth, with the errors published in the README. |

**Remaining risks:** automatically approved invoices are not looked at again, so a real deployment should spot-check them. Reviewers may also start to trust the marked cells and stop reading the invoice.
