"""Cash matching v1, rules only (docs/BLUEPRINT.md 8; BUILD_GUIDE 1.8).

- `clean.py`: invoice numbers and payer names out of messy bank text (8.1).
- `subset_sum.py`: which 2-5 open invoices add up to a payment (R6).
- `rules.py`: R1-R6 as pure functions → a `Proposal` or `NoMatch` (8.2).
- `service.py`: the database side: build the facts, store the proposal, `apply_proposal()`
  with the money invariants and row locks (5.4).
"""
