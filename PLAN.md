# Hermes MAX plugin: scope and verification

## Purpose

Provide a native MAX bot platform for Hermes using native platform registration,
profile isolation, sessions, admission, commands and media processing. Do not
replace the Hermes agent loop or create a parallel conversation engine.

The package version is defined in plugin.yaml and pyproject.toml. Installation,
plugin discovery, adapter replacement and successful delivery are separate gates.

## Functional scope

- Polling and webhook transports with bounded durable ingress and deduplication.
- Profile-scoped credentials, explicit access policy and checked TLS.
- /connectmax personal and group grants with trusted-home owner confirmation.
- Native confirmation buttons where supported, with text fallback.
- /initmax for authorised setup and replacement of this plugin's runtime.
- Text, supported media, replies, forwards and passive attachment descriptions.
- Configurable project routing using native Hermes sessions and chat controls.
- Actor-bound native inline approval and clarification controls.
- Location integration and bounded, owner-requested read-only message history.
- Gateway and standalone sending, including uncertain-delivery handling.

See docs/PARITY.md, docs/CONFIGURATION.md and docs/HERMES-CONTRACT.md for details.

## Security invariants

1. Derive identity from authenticated native ingress, not display names, forwarded
   authors, mutable last-sender state or caller-supplied metadata.
2. Keep ordinary conversation permission separate from management permission.
3. Check profile, chat, thread, actor and callback ownership at the final
   privileged transition. Expired, revoked and stale callbacks fail closed.
4. Preserve user/chat/type grant boundaries at every ingress, including groups
   with an explicitly confirmed all-participant grant.
5. Exclude credentials, private configuration, transcripts, operational receipts
   and personal location data from the repository and distribution archives.
6. Verify TLS and media origins. Do not forward credentials to arbitrary hosts.
7. Never retry uncertain sends as if cancellation proved that nothing was sent.
8. Do not change unrelated adapters or restart the gateway without authorisation.

## Verification

Run bash scripts/run_tests.sh with a compatible Hermes checkout and runtime.
Set MAX_HERMES_SOURCE to a complete compatible source checkout when the
importable Hermes runtime lacks source files or locale resources.
The runner creates disposable, credential-free homes.

Build with python scripts/build_artifact.py, then verify the exact archive with
bash scripts/smoke_artifact.sh dist/max-platform-<version>.tar.gz.

Coverage includes installed native discovery outside source PYTHONPATH, profile
and access isolation, SDK dispatch with controlled remote I/O, callback lifecycle,
runtime replacement, media policy and cancellation handling. Offline tests are
not proof of live delivery or screen-reader usability.

## Remaining integration checks

- Recheck version-sensitive private host API dependencies for each target Hermes.
- Verify real application rendering and accessibility after authorised setup.
- Confirm voice and video-note visibility on the selected MAX transport; never
  manufacture media or identities when the Bot API does not expose them.
- Exercise public ingress only with an authorised HTTPS endpoint.

## Publication policy

Keep this plan product-focused. Exclude local deployment history, personal IDs,
private domains, host paths, transcripts and real conversation fixtures. Use
synthetic examples in tests. Public visibility alone grants no open-source
licence; no additional licence grant is made by this publication.
