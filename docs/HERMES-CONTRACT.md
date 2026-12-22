# Контракт Hermes для MAX

При включённом `compression.progress_notices` в Hermes 1.0.7 MAX показывает одно сообщение при возобновлении после простоя или начале сжатия. Ежеминутные сигналы остаются внутри Hermes. При получении `compacted` адаптер обновляет исходное сообщение. Если MAX отклонил правку, новое сообщение взамен не отправляется. Если идентификатор начала неизвестен, завершение отправляется отдельно. Объединение требует ключа сессии с номером запуска; другие статусы, предупреждения и обычные ответы проходят как раньше.

Актуализация полной локальной реализации: native manifest/register, adapter, transports, media, standalone, проекты и generic callbacks теперь реализованы. Ниже сохранены результаты раннего исследования host contracts; фразы «будущий», «ещё нет» и «только foundation» описывают прежний checkpoint, а не текущий код. Актуальная приёмка — PLAN раздел 10 и docs/PARITY.md. Проверки native loader/validator и настоящих core путей находятся в tests/test_plugin_contract.py, test_native_validation.py, test_adapter_repairs.py, test_lifecycle.py, test_media_handoff.py, test_standalone_media.py.

Host gaps остались точными: per-event cwd не применяется; у privileged native prompt нет обязательного initiator для безопасных кнопок; outbound ledger не поддерживает terminal/quarantine admission, поэтому автоматический replay отключён. Generic callback buttons используют явный actor и не наследуют этот gap. Import/register не подключаются к MAX. Проверка происхождения CA и live fixtures не подменены synthetic тестами.

## Исходный контракт foundation (исторические наблюдения)

Проверено на локальном Hermes HEAD `4497944fd245a0821d16c48d38a7977f45ff24a8` и открытой официальной странице https://hermes-agent.nousresearch.com/docs/developer-guide/adding-platform-adapters (HTTP 200). Локальные файлы ниже — проверенный фактический контракт, а не обещание совместимости со всеми версиями Hermes.

## Решение по интеграции

- Отдельный устанавливаемый plugin repository. Платформа `max`, имя будущего манифеста `max-platform`. Сейчас манифеста и устанавливаемого адаптера ещё нет. Не создавать фиктивный entrypoint, выдающий каркас за транспорт.
- `PluginContext.register_platform(name, label, adapter_factory, check_fn, **entry_kwargs)` — штатная регистрация: `hermes_cli/plugins.py:787`. Factory принимает `PlatformConfig`, возвращает `BasePlatformAdapter`. Probe зависимостей пассивный, не делает HTTP и не устанавливает пакеты.
- In-process запуск обязателен: `hermes_cli/plugin_isolation.py:HOST_UNSUPPORTED_CTX_METHODS` не поддерживает `register_platform` внутри subprocess-host. Не эмулировать gateway своим сервером агента.
- Каноническая конфигурация: `platforms.max.enabled` и `platforms.max.extra`. При установке добавлен только выключенный `platforms.max` с пустыми разрешениями; остальные настройки не изменены. Не вводить альтернативный top-level `max` и новые не-секретные переменные окружения.
- Реальный `gateway.config.load_gateway_config()` сохраняет вложенный `extra`, включая списки ID и `require_mention: false`. Проверено в временном home, с кратковременной probe-регистрацией `PlatformEntry`. Это тест loader, не доказательство discovery нашего будущего плагина.
- Секреты: `MAX_BOT_TOKEN`, `MAX_WEBHOOK_SECRET`. Читать только через `gateway.platforms._shared.get_scoped_secret`; `PlatformConfig.token` допустим как уже разрешённое значение текущего профиля. Секреты исключены из `repr(Settings)`. Не копировать их в логи, JSON примеры и сообщения.
- Настройки поведения только в YAML: transport, allowed_users, allowed_chats, require_mention, allow_channels. Внутренний default transport `polling` означает будущий тестовый локальный режим; это не production-рекомендация и не автоматический fallback при ошибке webhook.

## Идентификаторы

- `source.user_id` — десятичный нативный ID автора MAX, а не ID чата/бота и не пересланного автора.
- `source.chat_id` — однозначный target `chat:<chat_id>` для входящего диалога, группы и канала. `source.chat_type`: Hermes `dm` для MAX `dialog`; Hermes `group` для MAX `chat`. Каналы по умолчанию запрещены; отдельное включение не отменяет actor policy.
- Outbound target: только `user:<user_id>` или `chat:<chat_id>`. Перевод к HTTP query `user_id`/`chat_id` выполняет один codec. Голое число отклоняется как неоднозначное. Это собственный формат targets плагина, не формат интерфейса приложения MAX.
- ID валидируется как каноническая десятичная строка signed int64. Не округлять через float/JavaScript number. Не исправлять пробелы, ведущие нули, `+`, `-0` и экспоненциальную запись.
- `PlatformEntry.parse_target_ref_fn` возвращает `(qualified_target, None)`; `validate_target_ref_fn` повторно отвергает неоднозначные значения после directory fallback. При добавлении `target_ref_syntax_fn` надо возвращать `NOT_EXPLICIT` для голых чисел, иначе generic core parser считает их явными numeric ID. Сейчас эта wiring ещё не реализована.
- Имена платформы и ID не складывать в самодельный session key: штатный `build_source(...)`, затем identity canonicalization и `_event_session_key(event)` у ядра.
- Нет cache peer type и требования сначала написать боту для определения вида target. Ограничение MAX «бот не может первым начать разговор» остаётся платформенным и не обходится codec.

## Доступ

Текущая `Settings.permits` проверяет identity policy до будущей загрузки медиа/LLM:

- Личка: автор в `allowed_users`.
- Группа: и автор в `allowed_users`, и чат в `allowed_chats`.
- Канал: дополнительно `allow_channels: true`; отсутствующий actor отклоняется. Проект не обещает обработку posts без проверенного пользователя.
- Пустые списки, неизвестный chat_type и malformed ID означают отказ.
- Mention gate — следующий этап нормализации события; наличие настройки не означает, что уже существует обработчик упоминаний.
- Дополнительный gate не заменяет штатную авторизацию Hermes. Будущий `allow_from` ядра задаётся отдельно; никакого `trusted_inbound=True` или общего allow-all.

Проверка двух credential scopes и пустого scope выполнена на настоящем `agent.secret_scope` и `_shared` без установки плагина. Пустой scoped профиль не получает ambient MAX токен. Это не полный multiplex gateway E2E: scope runtime, discovery, lifecycle и owner binding будущего адаптера ещё предстоит проверить.

## Сессии, очередь, команды, подтверждения

- `BasePlatformAdapter.handle_message` возвращается после запуска session processing, не после durable обработки (`base.py:4002`). `_gateway_accepted` выставляется ядром. Webhook 200 сразу после `await handle_message` не доказывает durable admission. До безопасного webhook ACK нужно проверить настоящий путь admission/повтора; не заявлять exactly-once.
- Ядро canonicalizes identity до session key и выполняет busy bypass команд (`_handle_message_while_active`). Не создавать свою очередь команд и не подавлять `/stop`/`/approve` mention-gate.
- `ExecApprovalPrompt` содержит session key, текст/actions и произвольную metadata; отдельного поля immutable requester ID нет. `send_exec_approval` тоже не принимает requester. `gateway/run_turn_runner.py:708` передаёт `_status_thread_metadata`, но не гарантирует акторский binding.
- Реальный probe вызвал `send_exec_approval(..., metadata=None)` и получил prompt без user binding. Запрещено выводить владельца approval из «последнего пользователя» общего чата или только из session_key. Нативные approval-кнопки отложены до безопасного binding; штатный текстовый fallback — отдельный acceptance test, не автоматическое доказательство actor binding.
- Проекты хранят только cwd/context будущего плагина. История сообщений, agent, token usage и conversation state остаются в ядре.

## Lifecycle и зависимости

- `connect(*, is_reconnect=False) -> bool`, `disconnect()`, `send(...) -> SendResult`, `get_chat_info()` — обязательные методы base adapter. Нет установки/запуска этих методов в текущем проходе.
- В `connect` использовать scoped credential lock из `gateway.status.acquire_scoped_lock`, освобождать в disconnect; отдельно учитывать boot credential fingerprint ядра. Lock разрешает self-reacquire тем же PID, поэтому сам по себе не доказывает отсутствие второго adapter instance внутри процесса.
- Общий HTTP-клиент после проверки зависимостей текущего Hermes, без нового MAX SDK. TLS не отключать; unverified CA не включать в package.
- Media ingress: использовать штатные `MessageEvent.media_urls/media_types`, cache helpers и ограничения размера. STT остаётся ядру. Никаких предположений о round-video из расширения файла.

## Что фактически выполнено

Есть рабочие локальные `hermes_max.targets`, `hermes_max.config`, `hermes_max.ids` и изолированный `scripts/run_tests.sh`. Это foundation Phase 0, не работающий MAX adapter.

Нет HTTP client/transport, listener, webhook subscription, нативной регистрации, установки, live сообщений, media ingress, кнопок и проектов. Следующие этапы не закрыты. Реальных обезличенных media fixtures нет. Synthetic данные в тестах не заменяют эти fixtures.
