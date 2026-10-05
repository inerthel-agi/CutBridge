# Contributing

Read `AGENTS.md` and `docs/protocol.md` first. Rules that matter:

- Python standard library only. Do not add dependencies.
- All VEGAS API calls stay on the VEGAS UI thread.
- Never replay a failed or interrupted editing job automatically.
- Code and documentation are in English.

Before a pull request, run both checks and say which tests ran where:

```powershell
python -m unittest discover -s tests -v
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\Build-Vegas.ps1
```

`scripts/Test-Vegas.ps1 -OfflineOnly` runs the C# protocol and session tests
without VEGAS. These are simulated: do not describe them as tested in VEGAS.
Behaviour that needs a real editor is checked with the live scripts in
`scripts/` and noted in `docs/verification.md` with the VEGAS build.

Run `python scripts/check-publication.py` before publishing: it must print
`0 finding(s)`.
