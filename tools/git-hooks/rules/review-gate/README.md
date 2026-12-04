# review-gate

The rule is the synchronous local pre-push gate. It runs lint and read-only Pi review against the exact target commit, then sends the review assessment and the implementation-side agent's responses to JEV for scoring.

## Inputs

The hook supplies the push destination and target commit. For a fast-forward update of an existing branch, the gate queries `refs/heads/main` at the push destination. If that advertised commit is locally available in the candidate's history and merges cleanly with the branch's advertised old tip, the gate uses the resulting tree as the review baseline. This removes the automatic integration of already published main changes from the diff and keeps all differences introduced by the candidate, including edits to those same paths. The log records the old tip, remote main, baseline tree, and candidate SHA.

When the read URL would differ from the push destination, or verification or the merge fails, the gate uses the push adapter's original range. The merge uses committed attributes from the old tip, ignoring user and system attributes; a repository-local `info/attributes` file or an external merge driver also triggers fallback. New branches, non-fast-forward updates, and non-branch refs use the original range. The selected diff and candidate snapshot are the basis for lint, Pi review, and all subsequent assessment.

Enable it explicitly in the consumer repository:

```toml
[push]
rules = ["review-gate", "format", "secrets"]
```

The reviewer command is configured through environment variables.

- `BBT_REVIEW_BASE_URL` is the OpenAI-compatible endpoint.
- `BBT_REVIEW_API_KEY` is the API key. It is read by `pi` through the temporary pi configuration and is never written to the repository or command line.
- `BBT_REVIEW_MODEL` defaults to `deepseek-flash`.
- `BBT_REVIEW_THINKING` defaults to `medium`.
- `BBT_REVIEW_MECHANICAL_MODEL` overrides the model for the mechanical lane. It falls back to `BBT_REVIEW_MODEL`.
- `BBT_REVIEW_MECHANICAL_THINKING` defaults to `low`.
- `BBT_REVIEW_COMPLEX_MODEL` overrides the model for the three reasoning lanes. It falls back to `BBT_REVIEW_MODEL`.
- `BBT_REVIEW_COMPLEX_THINKING` defaults to `high`.
- `BBT_REVIEW_PI_PROVIDER` defaults to `review`.
- `BBT_REVIEW_PI` and `BBT_REVIEW_JEV` override the executable paths for testing.
- `BBT_REVIEW_JEV_POLICY` defaults to `evaluator-default`.

Each active lane runs in its own process and temporary session. C/C++ changes up to 20KB use four lanes for mechanical rules, interface and compatibility, ownership and concurrency, and behavior and verification. Larger C/C++ changes use deterministic lint for mechanical rules and three pi lanes for the reasoning-heavy checks, so a low-value mechanical model call does not become the bottleneck. Pure documentation changes use the mechanical lane with a documentation-focused prompt and skip C++ lint. Other source or configuration changes use the three reasoning lanes. The harnesses use a dedicated read-only system prompt instead of pi's default coding-agent system prompt. They run with no extensions, no skills, no project context loading, and no themes. They start in the same temporary target-commit snapshot with separate persisted temporary sessions and only the `read`, `grep`, `find`, and `ls` tools enabled. Each receives the review rules, repository rules, lint JSON, and complete diff as its initial prompt. The sessions can make multiple read-only tool rounds before returning JSON results. If any active lane fails, the gate fails closed.

The review rules are maintained in [review-rules.md](review-rules.md). They are written in Chinese and organized as numbered `R-xxx` entries. Each entry records the check, evidence boundary, examples, finding shape, and source. Rule IDs are append-only so later entries can be added without changing the meaning of existing review records. The file summarizes the pub and toolkit rules, while the cited source files remain the complete rule bodies.

## Pass condition

The gate runs lexical lint in `--review-evidence` mode. Preprocessor constructs and declarations beyond the scanner's coverage stay in the report as `T000` entries and `partial_files` for Pi review. A changed C/C++ path missing from the snapshot stops the gate unless Git records it as deleted. Deletions go to review through the original diff. Lexical lint runs when the changes include C/C++ source in the target commit and stops the gate on unreadable input, lexical errors, invalid configuration, or zero scanned files.

The review result must be schema version 1, contain no P0 or P1 findings, and include arrays for checked surfaces, unavailable checks, and verification gaps. A `fail` verdict with only P2/P3 findings is retained as a non-blocking review result. A `fail` verdict without findings still blocks. Every finding must include a valid `R-xxx` `rule_id` that exists in [review-rules.md](review-rules.md), together with its priority, repository-relative path, positive integer line, summary, and evidence. The gate enforces these conditions before asking for feedback or a score.

When suggestions remain, a separate read-only Pi session checks each one against the same snapshot from the implementer's perspective. It returns one `accept` or `reject` with a short reason per suggestion. Acceptance does not claim a fix, rejection does not rewrite the review, and neither can clear a local blocker. With no suggestions, the feedback session is skipped.

JEV receives only the review verdict, coverage counts, and each suggestion's rule, priority, location, summary, and response. The complete diff, lint report, and raw evidence stay out of this request. Missing, duplicate, or invalid responses stop the gate. If all suggestions do not fit the JEV input budget, the gate stops rather than dropping suggestions. JEV must return `status=ok` and `action=continue`. All other actions, timeouts, malformed output, missing credentials, and tool errors fail closed.

## Scope

The rule does not persist job state, retry runs, call GitHub, modify the worktree, create commits, or publish a ticket. A later remote control plane can own those responsibilities while reusing the review bundle and result schema.
