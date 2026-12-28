# Timeline and submission checklist

Official dates from the Submission Guide (17 Nov 2026).

| When | What | Status |
|---|---|---|
| Early Nov 2026 | Registered on the official portal | ✅ |
| 17 Nov 2026 | Official Submission Guide read → [00_OFFICIAL_GUIDE.md](00_OFFICIAL_GUIDE.md) + [08_SUBMISSION_PLAN.md](08_SUBMISSION_PLAN.md) | ✅ |
| 29 Nov 2026 | **M3 done** (3.10: Demo 3 rehearsed live, the first article `docs/case-study/01_…`); tag `m3-done` after the docs PR | ✅ |
| 30 Nov 2026 | **4.0 done**: Salesforce CRM connector + sales hold, live on a real Developer Edition org (BUILD_LOG #048) | ✅ |
| 2 Dec 2026 | **4.1, 4.3, 4.4, 4.6 merged + Demo 4 live** (collections with AI drafts + controller final notice, e-invoice rejection pauses collections, Claude via MCP, dashboard); 7 findings fixed (#84); AI via OpenRouter → Anthropic (Anthropic credit exhausted) (BUILD_LOG #050–#054) | ✅ |
| Before 4 Dec 2026 | Read the IP terms + check the employment contract | ⬜ the user |
| **4 Dec 2026** | Submission portal opens (Canvas answers ready). **Our target:** be ready by 4 Dec and submit that day if the portal allows edits afterwards; otherwise submit when everything meets the bar, before the deadline (08 §6) | ⬜ |
| 21 Dec 2026 | Feature freeze; hosted judge demo live | ⬜ |
| 22 Dec 2026 | Mentor booked: mentor exam passed (10/10); **Moeen Ahmad (Pay10 UAE), 28 Dec 2026 9:00 am (check GST in the calendar), Google Meet, 30 min** (link kept privately, not in this public repo). Agenda + questions: [08_SUBMISSION_PLAN.md](08_SUBMISSION_PLAN.md) §7 | ✅ booked |
| 22–28 Dec 2026 | Deck, demo video (≤ 2 min), pitch video (≤ 6 min) | ⬜ |
| **28 Dec 2026** | Mentor session: the user joined 8:55–9:10 GST, the mentor did not join; a polite note sent to the organisers; **not rebooked** (mentoring is not a scoring criterion: the guide lists it only as an optional learning resource, p.12). The prep (one-page plan, questions) is reused for the pitch | ✅ closed |
| **29 Dec 2026** | **Latest planned submission date** if the portal doesn't allow edits after submitting (6 days of buffer) | ⬜ |
| **4 Jan 2027** | **Official deadline** | ⬜ |
| End of Jan 2027 | Semi-finalists announced | ⬜ |
| March 2027 | Semi-final pitch days | ⬜ |
| **6 May 2027** | Grand Finale in Dubai (the test link must work until then) | ⬜ |
| If we win | Dubai company with a trade licence needed to receive the prize (public sources; confirm) | ⬜ |

The week-by-week calendar is in [08_SUBMISSION_PLAN.md](08_SUBMISSION_PLAN.md) §5. The official final checklist is in [00_OFFICIAL_GUIDE.md](00_OFFICIAL_GUIDE.md) §13.

## Build milestones that feed the entry
| Milestone | Gives the entry | Target |
|---|---|---|
| M1 | Bank files in, rules matching, review queue, approvals, audit | ✅ 17 Nov 2026 (`m1-done`) |
| M2 | AI matching with explanations + eval numbers | ✅ 24 Nov 2026 (`m2-done`; live SSO login pending) |
| M3 | Dispute agent, prompt-injection defence, credit-note flow (Demo 3 live; the agent on an Arabic dispute is still ⬜) | ✅ 29 Nov 2026: **the competition prototype** |
| M4 | Collections (CRM connector 4.0 first), e-invoicing, real Gmail sending, sender authentication (SPF/DKIM/DMARC), MCP, observability | **✅ Done 2 Dec 2026** (tag `m4-done` after the merge): **4.0 ✅ 30 Nov** (Salesforce + sales hold, live); **4.1 ✅ 4.3 ✅ 4.4 ✅ 4.6 ✅ 4.7 ✅ 2 Dec** (Demo 4 live: collections, e-invoice pause, Claude via MCP, dashboard); **4.2 ✅** tone judge vs designed labels (κ 0.92 / 0.96 after `collection_reminder@v2`; human spot check ⬜ optional); **4.5 moved to 6.6b** (cloud cluster, ADR-032): no SLO/Grafana claim until then. **Not built yet:** real Gmail sending, SPF/DKIM/DMARC, a real ASP. Whatever is ✅ on the submission day goes in |

## Submission checklist
- [ ] Prototype runs end to end on the demo data (04_DEMO_VIDEO_SCRIPT scenes all work) — the Demo 3 scenes ran live on 29 Nov, the Demo 4 scenes on 2 Dec
- [ ] A dedicated demo Gmail account for the recording (no personal address on screen; contact registered with a plain name)
- [ ] Demo video recorded (≤ the official length)
- [ ] Pitch deck (03_PITCH_DECK_OUTLINE), every number in 06_PROOF_TRACKER ✅
- [ ] No real company or person names anywhere (demo customers checked)
- [ ] IP terms read and acceptable; employment contract checked
- [ ] Q&A rehearsed (05_JUDGE_QA)
