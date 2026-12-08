# Функциональная матрица и ограничения

Статус относится к локальному коду и controlled тестам. «Реализовано» не означает live MAX proof. Точные команды и результаты находятся в PLAN checkpoint.

## Реализовано и изолированно проверено

- Native manifest/register, factory, setup/status/config validation, пассивные bounded dependencies. Настоящий PluginManager discovery и validator в отдельном home. Platform('max')/PlatformEntry, без core edits.
- Scoped credential A/empty/B/empty, strict YAML, user/chat ACL, same-process owner + scoped lock, reconnect/cancel cleanup.
- Общий bounded HTTP client: exact Authorization, rate ceiling, bounded 429/read-only retry, attachment.not.ready retry; uncertain POST не replay.
- Polling marker commit после атомарной durable admission, webhook secret-before-body/constant time/body cap/loopback fixture. Edits revision dedup, backlog/backpressure/restart/uncertain/failure.
- Нативные входящие text/image/audio/file/video; video token → GET /videos/token → deterministic MP4 → local MIME video/mp4. Main/reply/forward budgets, linked MAX MessageBody translation, автор пересылки не actor. Unknown attachment сообщает unsupported.
- Исходящие длинные Markdown/HTML, anchors/Unicode, native file/image/audio/video upload и caption/media-only. Корректный reply/edit/delete, typing, обычный core progress/edit и финал. Нет отдельного duplicated final stream.
- Реальный standalone/cron seam: native media `(path,is_voice)`, caption, force_document, несколько совместимых вложений, та же сериализация. MAX splitter владеет chunks: registry max_message_length=0 и adapter splits_long_messages=true не дают core предварительно испортить anchor. Неразбиваемый anchor длиннее wire limit отклоняется, не обрезается.
- /new /stop /status /model /sessions /resume и остальные Hermes commands передаются core. Mention/reply gate не задерживает разрешённые controls и pending clarify. Busy inline consumed receipt не превращает успешно исполненный /stop в retry.
- /id собственного бота только разрешённому текущему actor. Получение первичного ID из saved event; GET /me не human ID, GET /chats не предлагается.
- /connectmax из exact canonical home любого поддержанного messenger с явным native admin proof. Выдача → unpaired MAX claim → уведомление → typed confirm/cancel. Первый DM owner, группы только от связанного автора, точные user/chat tuples, revoke, bounded ephemeral code state и durable grants. Polling/webhook sanitization до записи raw payload. Native dispatcher, actual core authorization, factory startup/restart и profile isolation проверяются изолированно; обязательные MAX admin prerequisites описаны в CONFIGURATION.md.
- Native text fallback/resolvers approvals/slash-confirm/clarify/model/reasoning/fast. Тесты вызывают реальные core interfaces, не только mock send.
- Generic actor/session/chat/message nonce TTL одноразовые кнопки. Standard ctx.register_platform_handler + lifecycle rewire. send_card создаёт message, затем binds keyboard к возвращённому mid. Fake-mail injected read/delete/read, anchors/long text, чужой actor/replay отказ. Реальной mailbox интеграции нет.
- Project create/rename/edit/select/pin, persisted selection, ordered common/project skills, channel context, short activity menu. Core thread_id lanes и /new внутри lane. Reply delivery provenance не меняет selection. Explicit chat:ID#project=ID roundtrip, unknown project запрещён. Собственная база содержит только project metadata/provenance, не core sessions.
- New source slice (offline acceptance pending): opt-in shared project namespace with real native shared_session, per-participant selection, immutable reply/delivery provenance; independently configured same-MID managed navigator with owned-only pin lifecycle; deterministic project hashtags and indexed actual MIDs; per-project exact clean-response clipboard setting. Existing private metadata is not migrated. See CONFIGURATION.md and COPY-BUTTONS.md for limits and remaining live gates.
- TLS/SSRF/DNS pin/streaming/media/cancel/cache limits и безопасные ошибки. Native media ownership self-requeue/backoff/cancellation покрыты реальным core processing.

Подтверждение /connectmax 0.1.3: настоящие кнопки «Подключить»/«Отменить» в Telegram (PTB Application, узкий CallbackQueryHandler) и MAX (send_card → admitted canonical _callback → InteractionDispatcher). Обе ветки используют общий синхронный validator/SQLite commit с typed confirm. Текстовые confirm/cancel остаются везде, включая третью fake-messenger home без callback seam. Никакого обещания кнопок «во всех мессенджерах». Callback разрешён только исходному человеку на точном notice; MAX требует явное is_bot=false.

## Точные host gaps

1. Workdir/cwd проекта и чата сохраняется, но текущий public native messaging MessageEvent/SessionSource не имеет seam для применения per-event terminal cwd. Плагин не меняет глобальное окружение и не выдаёт advisory metadata за реальную рабочую папку. Навыки/context/lane работают независимо. Полная parity отдельной рабочей папки НЕ реализована на этом host.
2. ExecApprovalPrompt/send_exec_approval не гарантируют immutable requester. Без этого privileged native approval buttons небезопасны; используются core text fallback и core authorization. Нельзя объявлять owner-bound native approve/deny UI завершённым. Generic extension buttons с явным actor реализованы.
3. Host outbound delivery ledger не умеет terminal/quarantine receipts и может replay ambiguous/partial final response. MAX отключает этот replay-path вместо ложного success. Финальный ответ после crash может остаться не доставленным; без core расширения это не exactly-once и не полная outbound crash recovery.
4. Native internal seams, перечисленные validator как private imports, привязаны к проверенной версии Hermes. Есть исполняемые integration tests; это не обещание совместимости с любым релизом и не каталоговая публикация.
5. Hotreload подтверждающих кнопок на существующем adapter не поддержан: core deduplicates factory qualname. Unload снимает старые SDK handlers/namespaces и закрывает исходный registration handle; после reload доступен typed fallback до отдельно разрешённого reconnect/restart. Обычная замена native client привязывает новые кнопки и отказывает старым. Core и другие плагины не патчатся.

## MAX/live gates

- Round-video: отдельный документированный тип не обнаружен, реального fixture нет. Неизвестные round-типы явно unsupported. Если реальный bot event позже подтвердится как обычный video, общий путь сможет использоваться после отдельной проверки. Нативная круглая форма исходящего видео не обещается.
- MAX audio не доказывает нативную voice UI. audio_as_voice — операторская политика STT. Не обещается voice bubble.
- TLS API на этом хосте ранее требовал дополнительную цепочку. Верифицированный оператором CA не предоставлен, плагин не поставляет случайный root. Реальный API/CDN/trust/live delivery не проверены.
- Production webhook домен/TLS/subscription, реальные права групп/channel, readback MAX, device accessibility и screenreader не проверены. Loopback HTTP не равен production пилоту.
- Реальные mail_ops/мониторы не менялись; пример boundary не означает подключённую почту.
- Resumable upload deferred согласно PLAN; локальный 32 MiB cap честно ниже API maximum.
- Нативных MAX forum topics и reactions endpoints в pinned API нет. Проекты виртуальные, прогресс typing/edit, не реакция VK. Меню текстовое с короткими понятными командами, mobile a11y gate остаётся открыт.

Итог: локальный устанавливаемый коннектор реализован с перечисленными host/platform ограничениями. Абсолютная «вся VK parity без исключений» не достигнута и не заявляется. Независимые поддержанные функции завершены; файлы установлены в default-профиле, но плагин/платформа не активированы и live бот не подключён.

## Режим меток (0.1.16)

`platforms.max.extra.project_tag_mode` поддерживает `messages` (по умолчанию), `"off"` и `switch`. Необязательный `project_tag_modes` переопределяет режим только заданных чатов. Новые проекты получают сохранённые читаемые метки; прежние метки не меняются. Настройки не меняют копируемый текст или привязку сообщений к проектам. Полные правила и применение к работающему адаптеру — в [CONFIGURATION.md](CONFIGURATION.md).
