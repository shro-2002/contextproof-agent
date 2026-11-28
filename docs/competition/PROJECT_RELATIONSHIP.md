# Relationship between ContextProof (research) and ContextProof Agent (this repository)

Written 2026-11-28 by the architect session. This is a factual disclosure, not an eligibility ruling.
Separate repositories do not by themselves make a project eligible for two competitions.

## The two projects

| | ContextProof (research) | ContextProof Agent (this repository) |
|---|---|---|
| Competition | Adaptive Intelligence Challenge (HackCulture x Adaption), 2026-11-19 to 2026-12-21; final submissions 2026-12-10 to 2026-12-17 | Agentware 2026 (Hackathon Raptors), 2026-11-27 18:00 UTC to 2026-11-30 18:00 UTC |
| Deliverable | A fine-tuned small model (Qwen3.5-4B LoRA via Adaption AutoScientist) that labels an instruction-file entry against a code change | An autonomous GitHub agent that monitors repository changes, labels instruction entries, opens evidence-backed repair pull requests and guards policy entries |
| Location | `/Users/shroddhaghosh/Desktop/Hackathons/Adaptive Intelligence Challenge/` (workspace folder; `contextproof/` scripts, `docs/research/`, `data/contextproof/`) | `/Users/shroddhaghosh/Desktop/Hackathons/contextproof-agent/` (sibling of that workspace) |
| Version control | Not a git repository at the time of inspection (2026-11-28) | Independent git repository, initialised 2026-11-28 09:05 UTC |
| Model dependency | Is the model | Uses a general hosted LLM (Anthropic Claude) through a provider interface; works without the research model |

## What was shared, and what was not

**Read, read-only, by the architect:** `contextproof/PHASE0_REPORT.md`, `contextproof/CODEBOOK.md`, and the head of `docs/research/GO_NO_GO.md`.
Nothing in that workspace was modified, moved, renamed, deleted or executed. No running process was touched.

**Carried over as ideas (permitted by the Agentware brief: "your skills, ideas and experience come with you; the code is new"):**

- The five-label taxonomy `VALID`, `STALE_FACT`, `SUPERSEDED_DECISION`, `POLICY_CONFLICT`, `INSUFFICIENT_EVIDENCE` and its boundary rule: "a contradiction between code and an instruction is not automatically STALE_FACT: a rule the code breaks is POLICY_CONFLICT".
- The model input shape: entry, neighbouring lines, code diff, path-existence checks before and after; commit subjects and PR descriptions excluded because they leak labels.
- Evaluation lessons: use opaque item ids (descriptive ids leak labels to LLM judges); path checks must handle paths relative to `.github/` and must not strip leading dots.
- Published prior art cited in the problem statement (arXiv 2606.09090, 2610.30571, 2611.09802, 2611.18582). These are public papers.

**Not carried over:**

- No code. No file from `contextproof/*.py`, `tarifflens/` or `scripts/` is copied, adapted or imported. All code in this repository is written after Agentware kickoff.
- No data. No mined candidate, audit sheet, `HUMAN_REVIEW_SHEET.csv`, Zenodo download or pilot result is copied. Test fixtures here are authored from scratch.
- No credentials. The research workspace's `.env` was not read.

## Future integration (not built for Agentware)

The future-model adapter and shadow mode were removed from this plan (finding COMP-07): no provider for the fine-tuned research model is built during the Agentware window, and the submission uses only Anthropic models.
If one is ever added after the competition, AGENT.md must name the model, its training data licence, and the fact that it was trained for a different competition.

## Eligibility questions

1. **Agentware: answered 2026-11-28 (about 09:30 UTC).** The organisers told the owner that the project is fine as long as it is built during the 72-hour window. Source: the owner's report of the organisers' reply. **Pending owner action OWN-1:** save the message (screenshot or link) as `docs/competition/eligibility-answer.*` before submission; until then eligibility rests on recollection (finding COMP-08, deferred until the owner supplies it). Consequence: keep every commit inside the window (first commit 2026-11-28 09:05 UTC, freeze 2026-11-30 18:00 UTC) and keep copying no code or data from the research workspace.
2. Adaptive Intelligence Challenge: its rules (verified 2026-11-27) do not mention exclusivity, but the architect did not re-read its full terms in this session. Re-check before submission.
3. Adaption is a partner of Agentware. Opting into the Adaption partner challenge with a model trained for the Adaption challenge could look like double counting. Still open: the organisers' answer covers build timing, not the partner challenge. Decision: **do not opt in** to the Adaption partner challenge.
   Separately, the brief awards Adaption credits to "top teams overall" by placement, with no opt-in. If this entry places, it would receive an Adaption prize automatically; that is a placement prize, not a partner-challenge entry, and it is disclosed here so nobody reads it as double counting.
4. Disclose this relationship in AGENT.md and in the submission form's free-text field (paragraph prepared in SUBMISSION_CHECKLIST.md, T-2h).

## Timestamps relevant to "new code only"

- Agentware kickoff: 2026-11-27 18:00 UTC.
- ContextProof research file modification times observed: 2026-11-28 between about 07:28 and 08:56 UTC (local IST 12:58 to 14:26). These files are not used here.
- This repository's first commit: 2026-11-28, after kickoff. Every later commit carries its own timestamp; commit often (the brief: "a steady history from kickoff to freeze shows the code is new").
