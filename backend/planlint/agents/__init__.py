"""Review agents: tool-using readers over the link graph — explain an asset's
verdicts, answer questions about the set, learn a drawing set's tag conventions.

Every tool is read-only and project-scoped, every output passes deterministic
grounding checks (`grounding.py`), and every run is stored as an `AgentRun` a
reviewer can audit. No agent decides compliance: the checker stays the sole
verdict authority, and an agent may not even *claim* a verdict it didn't reach.
"""
