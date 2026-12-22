Real responses captured on 22 Dec 2026 (public data, trimmed: NSDL to its tables, Cboe and Treasury to recent rows).
tests/test_contracts.py parses them, so a parser change that breaks on the real format fails a test.
Refresh them when a source changes its format.
