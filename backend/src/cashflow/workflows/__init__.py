"""Durable workflows on Temporal (docs/BLUEPRINT.md 9, ADR-005).

    types.py       the inputs and outputs (plain dataclasses: safe inside the workflow sandbox)
    policies.py    task queues, timeouts and retry policies (BLUEPRINT 9.1, 9.2)
    activities.py  the steps that touch Postgres / S3 (the `io` queue)
    bank.py        BankStatementIngest and CashApplication (the `wf` queue)
    runner.py      how the upload API hands a bank file over: inline or to Temporal
    worker.py      the worker process (`make worker`)

The split that makes it durable: **workflow code only decides** (no I/O, no clock, no
random), so Temporal can replay it from its history after a crash; **activities do the
work** and must be safe to run twice. Workflows pass ids and S3 keys, never file bytes.
"""
