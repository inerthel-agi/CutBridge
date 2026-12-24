"""Schemas of the documents a direction workspace holds since 1.5.0, one file per subject.

Each file defines DOCUMENTS {type: (fields, required)} at version 1, and may define LATER {(type, version): (fields, required)} for a
new version of a type that existed before. SUB_ITEMS {type: {collection: letter}} asks for server-made ids of listed items. Data only:
the rules between fields are in the module that writes the document.
"""

from . import assets, brief, media, memory, music, panel, plan, protection, reference, reframe, repair, revision, story, variants

PARTS = (assets, brief, media, memory, music, panel, plan, protection, reference, reframe, repair, revision, story, variants)
DOCUMENTS, LATER, SUB_ITEMS = {}, {}, {}
for _part in PARTS:
    for _table, _name in ((DOCUMENTS, "DOCUMENTS"), (LATER, "LATER"), (SUB_ITEMS, "SUB_ITEMS")):
        for _key, _value in getattr(_part, _name, {}).items():
            if _key in _table:
                raise ValueError(f"{_name} defines {_key} twice")
            _table[_key] = _value
