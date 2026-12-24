# Releasing

1. Set the version in `cutbridge/__init__.py`, `cutbridge/bridge.py`
   (`EXPECTED_CONNECTOR`), `vegas/Protocol.cs` and `docs/protocol.md`; a test
   fails if they disagree.
2. `python -m unittest discover -s tests -v`.
3. `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\Build-Vegas.ps1`
   and `scripts\Test-Vegas.ps1`.
4. Run the live scripts in a VEGAS session (`docs/live-checks.md`) and record each result, the VEGAS
   build and the connector DLL SHA-256 in `docs/verification.md`.
5. `python scripts/check-publication.py` must print `0 finding(s)`.
6. Tag the commit. Do not attach DLLs unless you also publish their SHA-256 and
   check that the build contains no `ScriptPortal.Vegas.dll`.

Version 1.5.0 was tested with VEGAS Pro 23.0 build 302 (Steam), Windows 11, Python 3.14.10,
FFmpeg 8.1 (with `libplacebo` and Vulkan, for the effects engine). Update this
line at each release.
