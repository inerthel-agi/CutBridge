"""A person's answer in the review panel (lot N9): one typed answer, kept once with the panel state it answered.

The router (panel.route) checks the answer against the current state before anything is applied; the document only records that
the person said so. A plan unit or a repair stays unapplied: its answer is the approval an agent cites, and apply checks all the rest.
"""

from ..schemas import TEXT
from .common import strings

DIGEST = {"type": "string", "pattern": "^[0-9a-f]{64}$"}
DOCUMENTS = {
    "panel_answer": ({"decision": {"type": "string", "pattern": "^dec_[0-9a-f]{12}$"}, "kind": strings("question", "pick", "plan_unit", "repair"),
                      "target": TEXT, "proposal": {"type": "string", "pattern": "^[0-9a-f]{16}$"}, "answer": strings("accept", "refuse", "defer"), "state": DIGEST, "utc": TEXT, "by": strings("user")},
                     ("decision", "kind", "target", "proposal", "answer", "state", "utc", "by")),
}
LATER = {}
SUB_ITEMS = {}
