# Prompts

One folder per prompt and one file per version: `{name}/v{n}.md`. The loader and its rules
are in `cashflow/llm/prompts.py`.

- **Never edit a version that fixtures or eval baselines use.** Copy it to `v{n+1}.md`,
  change the copy, and point the caller at the new version in the same PR.
- The `<!-- system -->` part has no variables, so providers can cache it.
- The `<!-- user -->` part uses `$name` placeholders; `$$` is a literal `$`.

The first real prompt arrives with phase 2.4 (`match_ambiguous`).
