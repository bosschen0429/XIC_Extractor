---
status: accepted
---

# Launch the Windows Workbench through one runtime selector

Double-clicking should open the browser, not a console. Dragged paths must
survive spaces, ampersands and literal percent signs. The VBScript launcher
runs `-m xic_workbench` from the repository root with `.venv\Scripts\python.exe`
when present and `uv run python` otherwise. It captures stdout and stderr
in `output/launcher/` and reports the log path on failure.

WScript.Run expands environment references in its command string. Keep user
arguments in process environment variables and write the references, quoted,
to a temporary batch file. Run that file with delayed expansion off so cmd
expands the arguments once. A quote inside an argument cannot be represented
by this interface and is rejected. See the [launcher](../../launch_gui.vbs).
