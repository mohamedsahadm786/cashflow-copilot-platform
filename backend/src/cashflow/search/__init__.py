"""Hybrid search over a tenant's past disputes and emails (phase 3.4).

- `documents`: the text that stands for a dispute or an email (embedded and indexed);
- `index`: keep one vector per source per model, embedded once (`content_sha256` cache);
- `hybrid`: vector (pgvector HNSW) + full text (Postgres FTS) merged by RRF, results as
  structured fields only (defence layer 4);
- `backfill`: `make embed-backfill TENANT=…`, index everything a tenant has.
"""
