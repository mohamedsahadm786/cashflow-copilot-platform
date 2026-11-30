"""E-invoicing (phase 4.3, ADR-029): PINT AE invoices, Peppol MLS status, the ASP webhook.

- `xmlsafe`: every XML from outside goes through here (defusedxml, size cap, namespace).
- `pint_ae`: parse, validate and build a PINT AE (UBL 2.1) invoice.
- `mls`: parse and build a Peppol Message Level Status (AB / AP / RE).
- `signing`: Standard Webhooks signatures (HMAC-SHA256, 5-minute window, 2 secrets).
- `provider`: the `EInvoiceProvider` interface (a real ASP later; the mock ASP now).
- `service`: submissions and the effects of an MLS status (task, outbox, collections).
- `mock_asp`: the dev-only ASP that "receives" an invoice and calls our webhook back.
"""
