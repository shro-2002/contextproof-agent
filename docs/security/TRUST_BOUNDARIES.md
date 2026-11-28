# Trust boundaries

```mermaid
flowchart LR
  subgraph U[Untrusted zone]
    NET[Internet / webhook sender]
    REPO[Repository content:\ndiffs, files, PR text,\nCI logs, issues]
    MODEL[Model outputs]
    FORGERESP[Forge API responses]
  end
  subgraph S[Deterministic core: trusted]
    ING[Ingress]
    PIPE[Pipeline: extract, evidence,\nfusion, policy, validator, planner]
    GW[Action gateway]
    KS[Kill switch]
    AU[Audit]
  end
  subgraph O[Operator zone]
    OP[Operator CLI / dashboard]
  end
  NET -- TB1 HMAC + allowlist --> ING
  REPO -- TB2 data only, redacted --> PIPE
  PIPE -- TB2 envelope, no tools --> MODEL
  MODEL -- TB3 schema validation + fusion --> PIPE
  FORGERESP -- TB2 pydantic validation --> PIPE
  PIPE -- proposals --> GW
  GW -- TB4 allowlist, scope, caps, kill --> GH[(GitHub writes)]
  OP -- TB5 loopback + admin token --> KS
```

| Boundary | Crossing | Controls | Failure mode |
|---|---|---|---|
| TB1 Internet to ingress | Webhook POST | HMAC on raw body, size limit, event filter, repo allowlist, delivery dedupe | Reject (401/403/413/400), audit |
| TB2 Repository and forge data to core and model | File contents, diffs, PR metadata, API responses | Treated as data: parsed by pure functions, size-bounded, redacted, validated; PR title/body/commits excluded from model input; wrapped in nonce envelope as JSON | Unparseable data -> run fails closed or entry skipped |
| TB3 Model output to core | Verdicts, verifications | Pydantic schema, label enum, evidence id existence, verifier agreement, repair validator R1-R8; rationale never leaves audit | Downgrade to INSUFFICIENT_EVIDENCE |
| TB4 Core to GitHub | Branch, file, PR, comment, status writes | Gateway: kill check, allowlist, caps, scope, outbound scan, idempotency, audit; token least privilege; branch ruleset | Block and audit |
| TB5 Operator to control plane | Kill, resume, view | Loopback bind, Bearer admin token for POST, CLI writes DB directly | 401; CLI always available |

## Rules for implementers

1. Never pass untrusted text to `subprocess` as a shell string, to `eval`, to template engines with code execution, or to YAML loaders other than `safe_load`.
2. Never let untrusted text choose an action type, a ref, a file path to write, a URL to fetch, or a recipient. These come only from the trigger (validated), config, and deterministic planning.
3. Never post model free text. Post templates.
4. Validate at the boundary with Pydantic and regexes from API_CONTRACTS; inside the core, trust the types.
5. When in doubt, degrade: comment instead of PR, INSUFFICIENT_EVIDENCE instead of a label, HALTED instead of continuing.
