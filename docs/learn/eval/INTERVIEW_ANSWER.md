# The 2.4b interview answer, rebuilt sentence by sentence

> Part of the 2.4b learning set (`docs/learn/eval/`). Each sentence maps to a file in this folder. Practise: say ① to ⑧ from notes, then without notes, then answer every follow-up without looking.

## The answer (about 45 seconds)
> **①** "Our rules auto-match the easy bank payments; for the hard ones, an LLM suggests the invoice and a person approves.
> **②** Before letting the AI apply money on its own, I built an eval: 300 synthetic hard payments with known answers, run through the real pipeline on Haiku and Sonnet.
> **③** The answers were recorded once, for about a dollar, and are replayed free in CI on every pull request.
> **④** The model writes its own confidence, so I calibrated it: an isotonic lookup table fitted on 60% of the lines, measured on the other 40%.
> **⑤** Calibration error, ECE, fell from 0.14 to 0.05 for Sonnet, and from 0.21 to 0.02 for Haiku: the numbers became honest.
> **⑥** But honest isn't safe. AUROC stayed at 0.88, so some wrong answers still score as high as right ones.
> **⑦** And to prove 99% precision with a 95% lower bound you need 299 right in a row; the best we got proved 93%.
> **⑧** So the AI stays review-only. The gate opens only on real labelled corrections, for that exact prompt and model.
> **⑨** The error analysis found why the wrong answers happened: the quarantined extractor read 'VAT REFUND' but had no field to pass it on. Version 2 adds a fixed-choice payment-kind field, so it stays injection-safe, and code stops non-customer credits before the matcher. Wrong answers on the 300 hard lines went from 12 to 0, and without the extractor there were 8, so the extra call earns its keep. 57 right in a row still proves only 95%, so it stays review-only."

## Each sentence: what it means, where it comes from, the likely follow-up
| # | Sentence (short) | What it really means | File | Likely follow-up, and the answer |
|---|---|---|---|---|
| ① | Rules match the easy ones; the LLM suggests the hard ones; a person approves | R1 (number + amount + payer = 0.99) auto-applies; the other rules and every AI suggestion wait for a person | `MATCHING_FLOW.md` | *"How do you stop prompt injection?"* → The raw note only reaches a no-tools reader (Haiku); code checks its JSON; the chooser (Sonnet) never sees the raw text and only picks from ≤ 20 candidates code found |
| ② | 300 synthetic hard payments, known answers, the real pipeline, both models | A question paper of hard **credit** lines in 10 kinds, built from the demo data; every one is a line the rules can't decide | `BANK_FILE.md`, `SPLIT.md` | *"Why synthetic?"* → The demo data has only 10 hard lines; real ones come from customer corrections, and the gate refuses synthetic evidence |
| ③ | Recorded once (~$1), replayed free in CI | API answers saved as fixtures; CI has no key and replays them; any changed answer turns CI red | `CI.md` | *"Isn't replay testing stale answers?"* → It tests **our** code around the model (prompt, candidates, checks, maths); changing the prompt forces a fresh recording on purpose |
| ④ | The model writes its own confidence; isotonic table on 60%, measured on 40% | The prompt asks for a 0–1 "how sure"; on the practice answers, group by number, **join the dips** so the table never goes down; check it on unseen exam answers | `SPLIT.md`, `ECE.md` | *"Why split if you don't train?"* → The table **is** learned from data; testing it on the same lines would be marking your own answer key |
| ⑤ | ECE 0.14 → 0.05 (Sonnet), 0.21 → 0.02 (Haiku) | The same 52 exam answers measured on a **fixed ruler** twice: with Sonnet's own numbers, then with the table's | `ECE.md` | *"How is ECE computed?"* → Fixed 10 bins; per bin \|average confidence − share right\|; weight by bin size |
| ⑥ | Honest isn't safe; AUROC 0.88 | 46 right × 6 wrong = 276 pairs; the right one is higher in 242.5 → 0.879. The table can't fix ordering | `AUROC.md` | *"Then how do you improve it?"* → Better input, not a better table (⑨) |
| ⑦ | 99% with a 95% lower bound needs 299 in a row; we proved 93% | 0.99ⁿ = 0.05 → n = 299. Haiku 40/40 → 0.05^(1/40) = 0.928. Sonnet 32/33 → 0.864 | `LOWER_BOUND.md` | *"Why not use the 100% you saw?"* → Small samples lie; for money we use the pessimistic end |
| ⑧ | Review-only; the gate opens only on real corrections for that exact prompt + model | `auto_apply_allowed()`: real evidence + a proven threshold + the same prompt version + the same model + above the tenant's threshold | `LOWER_BOUND.md` | *"What if the provider falls back to OpenAI?"* → No calibration for that model → review, automatically |
| ⑨ | The extractor dropped "refund"; v2 adds a checked payment-kind (built, 2.4d: wrong 12 → 0) | A typo'd payment and a VAT refund looked **identical** to Sonnet; a fixed list of 5 words can pass the quarantine safely, free text can't | `MATCHING_FLOW.md`, `SPLIT.md` | *"Doesn't that break the quarantine?"* → No: an enum can't carry an instruction; free text could |

## Three lengths
| When | Say |
|---|---|
| **15 seconds** (a quick screen) | "I didn't trust the LLM's confidence: I calibrated it on a held-out split and required a 95% lower bound of 99% precision before auto-applying money. It isn't there yet, so a person approves, and the eval found the exact trap to fix next." |
| **45 seconds** (the usual) | ① to ⑧ |
| **2 minutes** (an FDE or AI deep-dive) | All 9, then offer a worked example: "for example, 40 out of 40 right only proves 93%…" |

## Words to use correctly
| Say | Not |
|---|---|
| "synthetic hard lines" | "real customer data" |
| "stated confidence" vs "calibrated confidence" | "accuracy" for both |
| "ECE fell, so the numbers became **honest**" | "the model got better" (the model didn't change) |
| "proved at least 93%" | "93% accurate" |
| "review-only" | "it failed" (it's a safety decision, backed by evidence) |
| "isotonic: the lookup table never goes down" | "isotonic regression trained the model" |
