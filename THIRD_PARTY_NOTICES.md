# Third-party notices

CutBridge itself is MIT licensed (see `LICENSE`). The items below are not
covered by that license or carry their own terms.

## Brand marks in the connector window

`vegas/SvgIcons.cs` draws the Claude and OpenAI marks from SVG path data of the
Simple Icons project (https://simpleicons.org, slugs `claude` and `openai`).
Simple Icons publishes these icon files under CC0-1.0. CC0 covers the artwork
files, not the trademarks: the marks belong to Anthropic and OpenAI and appear
only to show which agent declared a session. CutBridge is not affiliated with
either company. If an owner objects, remove the marks: the window already falls
back to a letter avatar for any agent.

TODO: record the exact Simple Icons release the path data was taken from.

## VEGAS Pro scripting API

The connector compiles against `ScriptPortal.Vegas.dll` from your own VEGAS Pro
installation. That library belongs to its vendor. It is not part of this
repository and must never be committed or redistributed with it.

## Logo

`assets/cutbridge-mark.png` was generated with an AI image tool, see
`assets/logo-prompt.md`. The file embeds a C2PA content-credentials manifest
from the generating tool and is published unchanged under this repository's MIT
license, to the extent any rights exist in it.

## Media downloads

`cutbridge_download_asset` saves media you ask an agent to fetch. License and
credit fields are stored as supplied and are not verified. The downloaded media
keeps its own license.
