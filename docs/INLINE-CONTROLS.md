# MAX inline questions, approvals and plugin actions

MAX exposes inline message keyboards. This interface is independent of projects, the native slash-command catalogue and persistent reply keyboards (not documented by MAX). A disabled project space does not disable questions or confirmations.

## Native Hermes controls

0.1.9 renders standard exec-approval choices using the core's requested action flags and exact pending request ID. Native clarification supports one selection, multiple selections with Done, Other/free-text, expiration and session reset. At most ten buttons fit one card: up to nine single-select options or eight multi-select options. Larger/open-ended questions keep the standard numbered/text fallback. Responses resolve through the existing core queues, never synthesized commands.

The core send signature lacks the initiating actor. MAX therefore matches an actual admitted ingress source snapshot to its current registered TurnRunner owner by identity and current-run predicate. It checks actor, canonical session, chat, inbound message, profile, transport and delivered card ID. It never derives the actor by parsing a session key or using a last-sender cache. A missing/restored/cloned/unprovable owner uses the safe text fallback. This read-only core seam is version-sensitive; current source tests exercise the real runner scheduling and native callbacks.

Question replacement, timeout, reset, changed transport/profile and revoked access invalidate old actions. An old pending entry cannot switch a replacement entry to text capture. Multi-select redraw revokes old choices without replacing the card's registration lease, so a first click before the initial edit acknowledgement does not kill its new keyboard.

## Third-party plugins

Register a factory with `ctx.register_platform_handler('max', factory)`. The factory receives the live native client and adapter. Use `adapter.interactions.register(namespace, handler)`; retain its returned unregister function and call it when the plugin unloads. Namespace registration has an incarnation: removing and re-registering the same name does not revive old or in-flight capabilities.

`await adapter.send_card(chat_id, text, actor_id=actor, session_key=session_key, buttons=buttons, metadata=metadata, ttl=300, on_text_delivered=callback)` sends one text card, then attaches buttons by editing its known message ID. Each button is a mapping containing `label`, `namespace`, `action` and optional plain `data`. MAX permits at most ten buttons in this helper and labels up to128 characters. Capture actor/session from a trusted, canonical native event or the plugin's explicit authorized recipient request before calling; do not infer them after await.

An optional async `on_text_delivered` receives an immutable successful SendResult snapshot before any button is attached. Durable plugins must persist the known receipt there. Callback handlers receive `Interaction` with immutable binding/data and a source from actual admitted MAX callback dispatch. The clicker is `callback.user`, not the bot that sent the card. Recheck your plugin's own pending request, lifecycle and current authorization immediately before committing an action. Do not use native approval/clarify queues for unrelated plugin operations.

Capabilities bind actor, canonical session, target and message ID, are one-use and expire; they are not persisted across reconnects. Handlers must own and drain their awaited work on unload. MAX keeps callback acknowledgement in the adapter. Plugins must not manufacture MessageEvent, management origin or slash-command dispatch.

## Delivery outcomes

A known text receipt with a failed keyboard edit is not permission to send another question. `card_text_delivered` reports that partial delivery with its known message ID. Cancellation propagates. An uncertain original POST is marked ambiguous for core prompts, never retried as a second ask. Typed answers remain a fallback; no missing source/actor is repaired by guessing.

## Deferred questions

Deferred-questions0.3.1 consumes this generic interface, using its own persisted questions/answers, not the native blocking clarify queue. It requires current MAX exact-chat grants as well as native admission; a mirrored actor allowlist is not sufficient. The text receipt is durable before buttons appear. Completed questions clear the keyboard through the existing feedback outbox. Actor/chat/message/profile mismatch, cancellation and stale capabilities cannot resolve another question.

MAX0.1.9 or later is required for deferred button receipt hooks. Earlier card APIs retain the explicit numbered text question instead. More than ten choices/over-budget labels also use that fallback. Reconnect creates fresh callback capabilities; old MAX capabilities fail closed.

## Deployment verification

Run the isolated project test runner, not real-user synthetic command events. Constrain tests to one CPU and bounded memory on this host; the core runner's `compileall -j0` otherwise fans out even with pytest-j1, so set CPU affinity as well. Keep source/native-callback tests, installed-directory validation, API card persistence and actual human clicking separate claims. New MAX runtime code still requires a genuine owner `/initmax`; handler reload alone retains the old adapter. Do not restart the gateway to avoid that boundary.
