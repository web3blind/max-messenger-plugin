# Passive comment observation

`platforms.max.extra.comment_watch_chats` is an explicit YAML list of canonical numeric channel IDs. Default `[]` disables observation. This does not enable ordinary assistant access, group grants, replies, commands or cron delivery into comments.

For a watched channel the webhook subscription must include `comment_created`, `comment_edited`, `comment_removed` in addition to the existing four update types. `comment_watch.subscription_events(settings)` defines the expected types for initial setup and native MAX-only runtime replacement. A confirmed subscription's type change is an explicit operator reconciliation, not an automatic /initmax migration. Preserve the exact owned URL, secret and unrelated types; never delete a foreign subscription or retry an ambiguous POST without readback.

The real adapter handles comments before ordinary message routing and records metadata in its owning `state_dir/comment-watch.sqlite3`: event digest/type, channel ID, parent post ID, comment ID, optional actor ID/is_bot and original timestamp. The store retains at most2000 records. Raw comment text, attachments, location, callback capabilities and user profile fields are not copied into it. Anonymous channel comments retain a null actor and never acquire human authority.

Created/edited events use the documented `message.recipient.post_id` and `message.body.mid`; removal uses top-level `chat_id`, `post_id`, `message_id`, `user_id`. Both `chat` and `channel` recipient types are observed; neither is reinterpreted as authority. Foreign channels and malformed metadata are ignored. Duplicates are idempotent. A storage error does not acknowledge a successful observation; the existing ingress uncertainty contract remains unchanged.

Deployment order:

1. Back up/hash affected files and install only the tested MAX changes.
2. Obtain permission for the native profile-wide plugin-handler reload; it reloads ALL plugins, not only MAX, and does not replace the live adapter.
3. Atomically add the explicit channel ID to comment_watch_chats without changing allowlists, grants, ordinary-channel permissions or existing cron destinations.
4. Reconcile only the existing owned webhook subscription to the exact expected event types with a no-retry client, preserving its secret and URL; independently GET/readback. Do not print either secret or URL.
5. Reload handlers only through the authorized native path. Require the real owner to send `/initmax` from an already trusted private home on another messenger. Do not synthesize that command or stop MAX from its own incoming turn.
6. After successful replacement request one fresh personal-profile comment under the known test section. Confirm the real observed channel/post/comment/actor IDs in the observer store. Synthetic tests or reading old comments through GET do not prove webhook delivery.

With comment_watch_chats alone, observation deliberately does NOT dispatch comments into Hermes. Optional conversations are configured independently through platforms.max.extra.comment_chats (see CONFIGURATION.md); the post ID is encoded in native SessionSource.thread_id as max-comment-v1-<post-id>. Native sessions, queues, commands, prompt/skill fields and durable admission remain owned by Hermes; there is no second conversation store. Name is display-only, and anonymous/channel actors never inherit a configured user's identity.

Comment delivery uses POST /messages/{post-id}/comments, never an ordinary /messages reply masquerading as a comment. It validates the configured channel/post, live existing owner authorization and same-parent reply anchors, then independently reads back each returned comment. A private bounded provenance store supports comment PUT/edit routing; unknown/disabled provenance refuses rather than using the ordinary-message edit endpoint. Uncertain sends remain terminal and never authorize replay. Initial support is plain text with literal URLs, no attachments/forwarding/mentions/inline keyboards, and no channel-wide typing. Configured discussion-channel sends require an explicit post lane, avoiding accidental root publication when thread metadata is lost.

Offline implementation, installation, handler reload, live adapter replacement, real comment admission/reply and separate post histories are distinct acceptance gates. Do not claim a working conversation simply from enabling passive observation. Existing cron destinations stay unchanged unless separately requested.
