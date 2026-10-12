"""The fake desktop world: a complete in-process KDE stand-in.

The REAL orchestrator, executor, policy, fast path, app index and decision
validation run against these fakes - only the desktop itself is simulated.
This is what lets the whole engine be integration-tested headlessly, in CI,
with zero display, microphone or model endpoint. The fakes are deliberately
simple and observable: every action leaves a trace that assertions check."""
