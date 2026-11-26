"""Contracts and policies as section trees, and the clause lookup (phase 3.5, ADR-009).

- `parse`: a PDF → its section tree, by the documents' own numbering (no model);
- `summaries`: one summary of at most 60 words per section (`summarize_section`, Haiku),
  cached by (input sha256, prompt version);
- `index`: store the PDF (`tenants/{t}/documents/{sha256}.pdf`), write `documents` and
  `document_nodes`; `corpus` + `index_documents`: the demo tenant's 13 PDFs
  (`make index-documents TENANT=…`);
- `lookup`: `find_clause`, the model navigates the outline (titles + summaries) of the
  customer's MSA and the tenant's policies and names at most 3 sections; code checks each.
"""
