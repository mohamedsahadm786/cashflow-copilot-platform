# Prompts

One folder per prompt and one file per version: `{name}/v{n}.md`. The loader and its rules
are in `cashflow/llm/prompts.py`.

- **Never edit a version that fixtures or eval baselines use.** Copy it to `v{n+1}.md`,
  change the copy, and point the caller at the new version in the same PR.
- The `<!-- system -->` part has no variables, so providers can cache it.
- The `<!-- user -->` part uses `$name` placeholders; `$$` is a literal `$`.

Prompts: `bank_reference` (2.1b, quarantined extract; v2 in 2.4d adds `payment_kind`), `match_ambiguous` (2.4a, decides on checked facts only; v2 in 2.4d sees the payment kind). v1 of both stays for its recordings (the 2.1b smoke replay uses `bank_reference` v1). `classify_email` (3.2, quarantined: sorts an AR email into one of six classes; the email is delimited data in the user part). `extract_email_facts` (3.3, quarantined, the same input as `classify_email`: writes the email's facts as `EmailFacts`; written from the field definitions, not tuned on eval emails; code checks every invoice number and amount against the email afterwards). `summarize_section` (3.5, not quarantined: the tenant's own contracts and policies; one section → at most 60 words with its key terms; examples in it are generic, not eval values). `navigate_tree` (3.5: the question + the candidate documents' outline, titles and summaries only → at most 3 sections; code drops any pick not in the outline). `dispute_agent` (3.6, not quarantined, **the only prompt with tools**, through `LlmGateway.complete_turn`: the dispute's validated fields as one JSON case → read-only tool calls → `DisputeRecommendation`; the decision rules are the policy's, written before any eval run, not tuned on eval cases; code checks every citation and amount afterwards).
