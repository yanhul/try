# MCPFS security audit harness

Target: `openai/mcpfs` at immutable commit `48b359f59fb58b7d679594d42dadaa205fd2e62c`.

This harness is intentionally separate from AIOS production code. It clones the upstream source read-only in CI, runs upstream build/tests and dependency audit, then runs static regression probes for security boundaries.

## Current review hypotheses

- MF-01: invocation path validates tool inode/handle but has no per-agent/per-tool authority allowlist.
- MF-02: read-only FUSE projection does not make remote MCP tool calls read-only.
- MF-03: a timed-out side-effecting request can have completed remotely; client timeout is not proof of rollback.
- MF-04: stdio child process inherits most of the parent environment.
- MF-05: legacy `MCPFS_BEARER_TOKEN` path does not share the explicit token validation path.
- MF-06: resource notifications invalidate resource cache, but tools catalog refresh needs independent verification.
- MF-07: dependency advisories must be checked against the pinned lockfile, not inferred from a scanner summary.

## Interpretation

Static probes are regression guards, not exploit demonstrations. A failing probe means the expected security control is not present in the inspected source. It does not by itself establish exploitability. The workflow must be read together with the upstream Rust test results and cargo-audit output.

No upstream files are modified. No production AIOS code is modified.
