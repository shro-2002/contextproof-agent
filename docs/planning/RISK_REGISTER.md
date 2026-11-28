# Risk register

Likelihood and impact: H/M/L. Owner is the human owner unless stated.

| ID | Risk | L | I | Mitigation | Trigger / contingency |
|---|---|---|---|---|---|
| R01 | Integration (CPA-054) slips because nine stories must land first | H | H | Lanes with disjoint directories; contracts frozen after R1; integration session starts with fakes for late components | Gate V missed by 3 h: cut line 2 (IMPLEMENTATION_ROADMAP) |
| R02 | Eligibility challenge over the related Adaption project | L | H | Organisers confirmed 2026-11-28: fine if built in the 72-hour window. PROJECT_RELATIONSHIP.md; no shared code/data; all commits inside the window | If organisers object, decide before submission; do not opt into Adaption partner challenge |
| R03 | Replay mode perceived as "hardcoded outputs" | M | M | ADR-006 hash keying; clear labelling; live demo video; live traces committed | Ask organisers (JUDGING_CRITERIA §8 Q3) |
| R04 | Model misclassifies semantic cases (low recall) | M | M | Deterministic evidence in prompt; Opus classifier; benign suite measures it | Report measured recall honestly; tune prompt in R5 |
| R05 | Over-rewrite of VALID entries | L | H | Blind verifier, validator R1-R8, human merge | Benign over-rewrite > 5%: raise verifier strictness (require confidence >= 0.7) via ADR |
| R06 | `messages.parse` + `effort` incompatibility in installed SDK | M | L | CPA-031 live check; fallback omit effort | Record ADR note |
| R07 | Fine-grained PAT cannot post PR comments without Issues permission | M | L | CPA-081 live check | Add Issues: write only; document |
| R08 | `gh webhook forward` unavailable or unstable | M | M | smee.io alternative documented | Fall back to local mode for demo, state it |
| R09 | Live model spend exceeds the approved $25 total | L | L | Harness daily budget $15; cumulative spend reported before each live session; Sonnet verifier; entry cap | Run variant A only |
| R10 | Trap Pack contamination by implementers opening answers | M | H (credibility) | ADR-015 rules in AGENTS.md/CLAUDE.md; zip kept unextracted; contamination test | If it happens, disclose in RESULTS.md |
| R11 | Kill switch cancellation flaky in tests (timing) | M | M | Deterministic fake forge with events; grace wait; generous but bounded timeouts (1 s) | Use `asyncio.Event` synchronisation, no sleeps in assertions |
| R12 | SQLite contention between worker, ingress, watcher | L | M | Single connection with write lock; WAL; busy timeout | Profile; serialise more |
| R13 | GitHub API rate limits during demo | L | M | < 60 calls per run; retries honour Retry-After | Pause demo; re-record |
| R14 | Clean-machine setup exceeds 15 minutes (Python/uv missing) | M | M | README prerequisites; uv installs Python; no compiled deps | Provide `pip install -e .` fallback |
| R15 | Owner unavailable for reviews, merges pile up | M | H | Stories small; merge order documented; CI gates automate checks | Integration session may merge lane PRs that pass gates |
| R16 | Committed secret | L | H (disqualification) | `.gitignore`, gate G5 scan, PAT expiry 7 days | Rotate immediately; rewrite history before making repo public |
| R17 | Model provider outage (owner has Claude API access; key never committed) | L | M | Degraded path; replay for tests | Demo in replay with disclosure as last resort |
| R18 | Spec gaps cause Sonnet to improvise | M | M | LLD §16 clarifications; stories list gaps; Fable review | New gaps go to architect, recorded in LLD §16 |
