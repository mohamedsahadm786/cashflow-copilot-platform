"""The LLM gateway: the only way the app talks to a language model (docs/BLUEPRINT.md §13).

    result = await gateway.complete(
        task=LlmTask.REASON, tenant_id=tenant, prompt=PromptRef("match_ambiguous", 2),
        variables={...}, schema=MatchVerdict, ctx=CallContext(workflow_id=..., trace_id=...),
    )
    result.value          # a validated MatchVerdict, never raw text

Modules:
- `types`: the request/answer types and the errors callers handle
- `catalog`: which providers each residency tier may use, the models and their prices
  (`models.toml`: config, not code)
- `prompts`: versioned prompt files, `prompts/{name}/v{n}.md`
- `fixtures`: record/replay files, so tests and CI never call a real model
- `budget`: the per-tenant daily spend counter (reserve before, settle after)
- `providers`: the interface every provider adapter implements
- `usage`: tenant policy (tier + budget) and the `llm_usage` row
- `gateway`: the steps of section 13.2, in order

Provider SDKs are imported only under `cashflow.llm.providers` (the architecture rule).
"""
