# Mac Input MCP maintenance rules

The server runs locally over stdio. Keep the MCP client in control of the network
boundary. Document what clients receive and which operations can change the desktop.

- Default to background delivery. Resolve the target app and apply the app guard before
  reading or acting. Refuse unknown targets. Keep authorization and login hosts blocked.
- Keep input exclusive to a single lock holder. Check STOP before events, including during
  waits, and release any held keys and buttons on interruption.
- Give the user priority. Check for activity in the target while posting background input.
  Foreground input requires an explicit request, an idle user and an unlocked session.
  Stop when the user takes over. Leave the user's cursor and focus alone on takeover.
- Preserve screenshot coordinates across scaling and display offsets. Report target dialogs
  and let the caller verify the effect of an action before retrying.
- Treat logs, screen contents, accessibility data and live test output as sensitive. Use
  synthetic identifiers and fixtures. Keep personal paths and live evidence out of Git.
- Keep the safety guidance in the README, server instructions and agent skill consistent.

## Verification

Run `.venv/bin/python -m pytest -q tests` on macOS. Add regression tests for changes
to safety behavior. Unit tests must never send real input. Live checks require explicit
permission, an unlocked test Mac and an available driver lock. Use disposable documents
and catalogs. Keep unverified capabilities clearly marked in the documentation.

For release, have independent reviewers rerun the checks in a clean environment and
score readiness out of 10. Resolve blocking findings and require at least 9/10.
