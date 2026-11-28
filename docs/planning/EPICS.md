# Epics (lanes)

Epics are the execution lanes of revision 2 (REMEDIATION_REGISTER §1). Each lane is one Sonnet session that merges to `main` on green gates; a lane may run a second session on packages its file lists mark as concurrent.

| Lane | Goal | Packages (order) | Size | Effort | Starts | File |
|---|---|---|---|---|---|---|
| S0 Skeleton | A running stub pipeline with final contracts and a permanent end-to-end gate; durable, cancellation-safe store | WP-01, WP-02 | M, M | 7 h | R0 closed (Nov 28 ~13:00) | packages/S0-skeleton.md |
| 1 Truth | Entries, evidence, policy guard, code-built repairs, honest report | WP-03, WP-04 + WP-05, WP-06 + WP-07, then WP-24 scenario authoring | M, M, M, L, M | 21 h | Gate S0 | packages/lane1-truth.md |
| 2 Runtime | Audit, kill switch, gateway, worker, dashboard | WP-08 + WP-09, WP-10 + WP-11, WP-12 | M, M, L, L, M | 24.5 h | WP-02 merged | packages/lane2-runtime.md |
| 3 Edges | Egress, forges, ingress, providers, classify, verify | WP-13, WP-14, WP-20 / WP-17 probe, WP-16, WP-17, WP-15, WP-18, WP-19 | M, L, L, M, M, S, M, S | 31 h | Gate S0 | packages/lane3-edges.md |
| Proof | Judge path, live GitHub, Trap Pack, benign and bake-off, video, submission | WP-21, WP-22, WP-23, WP-24, WP-25, WP-26 | M, M, L, L, M, S | 26 h | Gate V1 | packages/proof.md |
| P1 | Breakers, CLI monitoring, Trap scorer, extra formats | WP-P1a, WP-P1b, WP-P1c, WP-P1d | S x4 | 6 h | all P0 accepted | packages/P1.md |
| **P0 total** | | 26 packages | S 3, M 16, L 7 | **109.5 h** | | |

Priority definitions: P0 is mandatory competition functionality, safety and proof; P1 starts only after every P0 acceptance criterion passes; P2 (Near Miss write-up) happens after submission.
