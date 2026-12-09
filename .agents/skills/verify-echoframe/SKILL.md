---
name: verify-echoframe
description: "Local end-to-end verification for EchoFrame (CLI demo/export, album server, legal/SPDX, tests)."
disable-model-invocation: true
triggers: [user]
---

# Verify EchoFrame

Local & read-only toward user data: never touch `private/profile.json`, live `data/`, USB iPhones, Amazon Photos, Echo Shows, or OpenAI keys.

## Run
```bash
python3 scripts/verify_e2e.py
```
Isolates `HOME`/workdir/temp (`ECHOFRAME_NO_UPDATE_CHECK=1 DISABLE_AUTOUPDATER=1`), runs [features/README.md](features/README.md), writes evidence to `$TMPDIR/verify-ef-evidence-<ts>/`, stops its ephemeral server, and removes scratch.
