# Legacy 1.4 fixture

Frozen output of the CutBridge 1.4.0 CLI, used by `tests/test_preferences.py` (the A1 and O1 tests). Nothing here is edited by hand.

- `memory/`: three cases of the 1.4 memory, one per scope (sequence, edit, effect_item), user words included.
- `workspace/`: a 1.4 workspace (init, brief, proposal, intention) with its journal and documents.
- `head/`: the head copy of that workspace. Its `folder` field is a placeholder: the 1.4 tree wrote the local path there, and verify reads only `seq` and `hash`.

How it was made: `cutbridge --home <temporary home> --call ...` run from the 1.4.0 tree, with `CUTBRIDGE_MEMORY` pointing to a temporary memory folder. Total size under 3 KB; no personal path and no user name.
