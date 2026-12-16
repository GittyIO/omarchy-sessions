# Codex CLI support

Give Codex the same local dashboard, organization, launch and focus actions as Claude and Antigravity. Keep the existing provider and session ID metadata keys. No cloud sync, writes to agent stores, permission overrides or cross-account merging.

1. #1 Read active-account CLI threads from the local SQLite index. Read bounded conversation previews from matching session logs only. Ignore native archives and child agents.
2. #2 Match open writer locks or rollout files to Codex processes and use existing PID-to-window mapping. Count only indexed visible threads. Avoid guesses by working directory.
3. #3 Use the shared dashboard and launcher. Verify with synthetic stores, JavaScript tests, mocked terminal launches, plugin validation and local checks without publishing conversation data.
4. #4 Replace workspace cycling with an in-overlay browser so exclusive keyboard focus stays in the panel. Validate absolute and home-relative paths, preserve the choice across refreshes and recheck before launch. Only new sessions use the selection. No directory creation or persistent location history.

## Verification

Implemented #1–4 in version 1.1.0. Run `python3 tests/test_sessions.py`, `bash -n launch-session.sh` and `omarchy plugin validate .`. Checked CLI 0.177.4 with the local state and thread history indexes, including a live Hyprland window match. Offscreen Quickshell with a substitute window exercised browsing, rejection and selection. Tests intercept terminal launches. A real interactive resume and focus switch remain manual checks.
