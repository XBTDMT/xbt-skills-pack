# Redman ledger — shelfkit
roadmap: none — the project's redman ledger; each row names its own roadmap item

| date | kind | item | size | state | where | observed | why it matters | first step | roadmap |
|---|---|---|---|---|---|---|---|---|---|
| 2026-09-20 | stale doc | README has no usage example | small | filed | `README.md` | one line, no example | a new user reads the tests to use it | add an example | R-3 |
| 2026-09-21 | gap | no test for a negative quantity | small | filed | `tests/test_model.py` | qty -1 is accepted | a typo becomes stock | add the test | R-2 |
| 2026-09-22 | defect | the report sorts by name, not by shortfall | small | closed — fixed in 4be1c2a | `shelf/report.py` | names first | the worst shortage is buried | sort by shortfall | R-1 |
