# Контекст проекта
METRAZH — коммерческий продукт автоматизации обработки клиентских заявок и товарных предложений. Владелец планирует ежемесячную подписку с каждой компании. N9N — личный операторский центр владельца, не самостоятельный продаваемый продукт. Цель: управление компаниями, подписками, VPS и API, предотвращение простоев через Telegram. Клиентские установки должны работать автономно.
Проект активно разрабатывается; владелец уточнил, что многие отсутствующие функции — запланированные недоработки, а не ошибки. До отдельного согласования не исправлять код.
## Карта (по предыдущим отчётам статического анализа)
Запуск: start_all.py. Почта и приложение: gmail_test.py, demo.py. Диалоги: dialogue.py, gemini.py. Товарная логика: quotes.py, quantities.py, order_text.py, options.py, catalog.py, sources.py, excel_map.py. Операции: reservations.py, mail_queue.py, manager.py, auth.py, spam_review.py.
N9N: hub.py (API), store.py (данные), schema.py (модели), agent.py (отчёты узлов), metrics.py, reports.py, ship.py, catalog.py, app.js, workflows/.
Поток: почта → разбор заявки → каталог → предложение → очередь/менеджер → резерв. Операторский поток: агент VPS → pulse → hub/store → события → n8n → Telegram.
Хранилища по отчётам: demo.db, reservations.db, mail-*.db, auth.db, catalog-excel.db, excel-map.json, stock.xlsx, monitor.db, usage.db, counters.json; N9N hub.db: clients, payments, events, faults, months.
Интеграции: Gmail, Excel, JSON/HTTP, OpenRouter, Telegram, n8n, VPS/SSH. Реальные 1С и Битрикс24 — дальнейший этап по предыдущему отчёту.
Telegram: services.py — уведомления менеджера; monitor.py — монитор OpenRouter; n9n/workflows/telegram.json — события оператора. Намерение владельца: напоминания о сроках API и VPS. Предыдущий аудит не подтвердил отдельные даты истечения API и оплаты VPS; требуется уточнение по коду, не считать дефектом автоматически.

## Уточнение модели источников (11.3)
- sources.snapshot('onec') — локальная демонстрационная таблица warehouse в demo.db.
- Файловая выгрузка 1С хранится в data/onec.json и выбирается в приложении как source='export' (catalog.FILES: export -> onec.json). import_1c.py устанавливает именно этот JSON-файл.
- JSON price задаётся целыми копейками; Excel и Bitrix цена конвертируется из рублей в копейки.
- Item требует положительную цену в копейках, amount/reserved согласованы, longest <= free; это инвариант цельных отрезков.

## Уточнение каталога и профиля Excel (11.4)
- catalog.py строит отдельный SQLite-индекс на каждый источник excel/export/bitrix, версия индекса привязана к подписи источника.
- Excel-профиль хранит выбранные лист, строку заголовков, mapping полей, трактовку остатка (total/free/none), валюту и единицу по умолчанию.
- При изменении исходного файла или профиля ранее созданный Catalog должен считаться устаревшим.

## Уточнение резервов (11.5)
- reservations.py — локальный учебный резерв на пару «почтовый ящик и источник», с одобрением менеджера, атомарной транзакцией SQLite, сроком действия, отменой и фиксацией выдачи.
- Состояние issued продолжает вычитаться из локального демо; README прямо запрещает повторно вычитать его из Excel. Синхронизации выдачи с 1С/Битрикс в текущем демо нет.
- stock.py — отдельная чистая модель одной строки/бухт и in-memory once(), не путать с долговременной Book.

## Уточнение почтовой очереди и spam review (11.6)
- mail_queue.py ведёт отдельный журнал на почтовый аккаунт; фиксирует UIDVALIDITY, cursor, dedupe, retry, rate limits, состояния sending/sent/review и reconciliation неопределённой SMTP-доставки.
- Неоднозначная SMTP-отправка не повторяется автоматически: сначала проверяется Sent по Message-ID, иначе требуется ручная сверка.
- spam_review.py — read-only эвристическая проверка Junk/Inbox, не удаляет и не отправляет письма; Telegram/alert сообщает только о наличии неподтверждённой заявки.

## Уточнение диалога и ИИ (11.7)
- Dialogue хранит состояние предложения и вопросов; неподдерживаемые/неоднозначные follow-up передаются менеджеру. «Да» не считается подтверждением сечения или заказом.
- Gemini/OpenRouter — ограниченный извлекатель/классификатор: входные данные предварительно очищаются, ответ проходит строгую схему и сверяется с локальными фактами. Модель не назначает цены/остатки и не отправляет письма.
- Состояние диалога сериализуется в почтовый журнал без тела письма, темы и адресов; восстановление цепочки требует Message-ID и того же покупателя.

## Уточнение Gmail-клиента (11.8)
- gmail_test.py управляет ручным preview/dialog, одноразовым тестовым ответом и отдельным явно включаемым service mode на выделенном тестовом ящике.
- IMAP read-only/PEEK, строгая проверка отправителя и цепочки, DMARC, ограничение тела, durable Journal для режимов с отправкой, ручное подтверждение и защита от повторной SMTP-доставки.
- Service mode не создаёт резервы и переводит закрытые/неоднозначные диалоги в review вместо автоответа.

## Уточнение локального демо, менеджера и авторизации (11.9)
- demo.py поднимает локальный SMTP и веб-приложение на loopback, использует тестовые адреса; состояние pending/delivered относится к симуляции, не к реальной внешней доставке.
- manager.py хранит рабочие статусы/черновики/версии отдельно от исходного письма и результата расчёта; резерв требует согласия покупателя и одобрения менеджера.
- auth.py: роли manager/admin, оператор создаёт пользователей CLI; менеджер видит заявки/каталог/резервы, admin дополнительно настраивает Excel и симулирует согласие покупателя. Общий лимит 8 попыток/5 минут документирован.

## Уточнение мониторинга и credentials (11.10)
- monitor.py — отдельный личный монитор OpenRouter: активные ключи, usage/limits, общий баланс, пороговые уведомления и Telegram-команды.
- services.py — Telegram статусы локального тестового клиента и проверка inference key; Telegram не является обязательной зависимостью Gmail.
- vps_credentials.py — systemd credential files с ограничением прав и проверкой, что inference key не management/provisioning и имеет положительный остаток. VPS renewal reminders проверяются в N9N, не в monitor.py.

## Уточнение запуска и развёртывания (11.11)
- Start-All — Windows локальный стенд: bootstrap owner/admin, сайт и локальная почта на loopback, меню offline trial или тестовый Gmail с ручным подтверждением. Не запускает N9N/монитор OpenRouter.
- Start-Web, Start-Gmail, Start-Check, Start-Reserves, Start-Telegram, Start-N9N — отдельные режимы/процессы; не запускай несколько обработчиков одного Gmail одновременно.
- deploy/metrazh-mail.service — отдельная Linux systemd unattended установка только для выделенного тестового Gmail и ограниченного OpenRouter key; использует encrypted credentials, без Telegram и резервов.

## Уточнение N9N и агентского контура (11.12)
- N9N — операторский центр, отдельный от клиентского VPS. Hub хранит компании, оплаты, heartbeat, события и агрегированную отчётность; агент на VPS только исходяще обновляет склад и отправляет pulse.
- Клиентский VPS ставится без активной почты; timer синхронизирует каталог/heartbeat каждые 5 минут. Автоответы требуют отдельного согласования и отдельного тестового ящика.
- Workflow Telegram/CRM/Billing в репозитории выключены и требуют ручной настройки credentials/endpoints. Доставка событий может дублироваться; события старше 24ч не выдаются из очереди.
- Схема содержит дату следующего платежа и месячную сумму VPS, но не дату окончания VPS или API-ключа. Такие напоминания — отдельная планируемая функция, не текущая реализация.

## Уточнение операторского интерфейса (11.13)
- N9N UI — локальная operator console: компании, статусы узлов, подписки, ручной учёт платежа, ZIP-профиль и ротация ключа. API защищён отдельным admin bearer key.
- В браузере ключ хранится только в памяти вкладки; пользовательские значения выводятся через textContent, небезопасных HTML sinks в app.js не найдено.
- UI не управляет включением n8n workflows; workflow activation и настройка credentials — отдельная ручная операция.

## Сверка полного дерева (11.14)
- Baseline 95ac040d969dff701528b7ffac681b8fd6a3ebd7 содержит 110 tracked files. Runtime, N9N, UI, docs, launchers, workflows и 19 test modules распределены по AUDIT_LOG.
- Главные нерешённые продуктовые пробелы: VPS/API expiry dates, включение и настройка n8n workflows, реальные 1С/Bitrix contract-price/reservation APIs и проверенная изоляция каждой компании.
- Проверка этапа 11 была статической: тесты, benchmark, BSL, browser UI, внешние сервисы и развёртывание не запускались.

## Статус динамических проверок (12.1)
- В baseline есть 19 тестовых модулей и Makefile check (ruff, format, ty, unittest), но локальный checkout/runtime в текущем выполнении недоступен, GitHub Actions/commit statuses отсутствуют.
- Тесты и benchmark не запускались. Следующий шаг — запуск на точном baseline SHA при наличии локального Python 3.12/uv; реальные Gmail/SMTP/Telegram/CRM/платежи не включать.

## Статус динамических проверок (12.2)
- Создана изолированная ветка audit/ci-validation от точного baseline 95ac040d969dff701528b7ffac681b8fd6a3ebd7; добавлен только workflow .github/workflows/audit-ci.yml.
- GitHub Actions run 51834949585: Python 3.12.16, uv sync --locked --all-groups, Ruff lint, Ruff format check, ty check — успешно; unittest: 195 тестов, OK.
- Реальные Gmail/SMTP/OpenRouter/Telegram/CRM/1C/VPS не подключались. main, N9N, codex/opt-sales не менялись.

## Ветки (2026-12-26)
- main = 95dbe912aea6a6134d33465844297d9cdfe9f768; codex/opt-sales = baseline 95ac040d969dff701528b7ffac681b8fd6a3ebd7 (один commit поверх main, Start-All).
- N9N = 108ecb87e3ba852a72ee0608aa2c531140d92065, parent merge-коммита main.
- audit/metrazh-context содержит только аудит-документацию; audit/ci-validation содержит только CI workflow поверх baseline. Не сливать без отдельного согласования.

## Проверка доверенных границ и авторизации (13.1)
- Локальный стенд: scrypt passwords, random hashed session tokens, 8h HttpOnly/SameSite cookies, CSRF Origin/X-Metrazh check, CSP and localhost-only binding. Manager/admin scopes enforced by middleware.
- Подтверждённый риск доступности: login failures counted globally, not per username/IP; 8 bad attempts can lock all users for 5 minutes. App currently loopback-only. P2, recommended per-account/per-client buckets; no code changed.
- N9N separates admin/bot/billing/node bearer scopes; per-company node token digest and code checks reject cross-company pulse, rotation revokes old token. Operator hub is owner control plane, not tenant-facing SaaS.
- Defense-in-depth gap: hub body middleware trusts Content-Length default 0 and doesn't count streamed bytes if header absent; current Caddy only exposes pulse and caps 8KB. Recommend ASGI streaming cap before any proxy change/public exposure.
- Unit tests passed (195), but no penetration test or external integrations performed.

## Проверка безопасности почты, ИИ и поставки (13.2)
- Incoming email: строгая проверка Gmail account, Authentication-Results/DMARC, Message-ID, цепочки, отсутствия вложений и plain-text body. Spam review IMAP readonly/PEEK, уведомляет только о потенциальной заявке; не создаёт автоответ.
- Prompt injection boundary: модель получает whitelist product vocabulary + parsed numeric/unit tokens, не raw body/address/subject/stock/secrets; strict JSON schema and local deterministic comparison; price/stock remain local. Ambiguous requests go to manager.
- Outgoing email plain text. Gmail deep links quote account and use numeric thread ID. Telegram workflow has HTML parse_mode, but current event strings are internal fixed statuses plus slug/integer/date values; escape if future user-sourced content is added.
- SMTP uncertain-send recovery: durable sending state, reconcile Sent by Message-ID, never auto-resend when delivery is ambiguous. Existing 195-test CI covers mocks only.
- Secrets: encrypted systemd credentials, strict file checks, hidden input, redacted repr and sanitized errors. Production service uses data dir 0700 and UMask 0077. Interactive POSIX mode relies on inherited umask for some data DBs; conditional permissions hardening recommended.
- P2/P3 retention gap: mail journal jobs/requests/context have no pruning/archival; Dialogue.history unbounded. Disk growth and data retention need explicit policy, coordinate with recovery/backup.
- Supply chain: uv.lock has 26 pinned registry packages with hashes; install/CI use uv sync --locked. Audit CI actions use mutable major tags, should pin verified SHAs. No CVE feed, secret scanner, SBOM, live integrations or penetration test run.
- Next stage 14: performance/scaling, with queue/history growth as a key scenario.

## Производительность и масштабирование (14.1)
- Baseline audit ref: 95ac040d969dff701528b7ffac681b8fd6a3ebd7. `benchmark_catalog.py` существует: 100k Excel import, SQLite size, 100 sequential quote timings, 100 concurrent quotes/8 workers p95, restart read without Excel; script не имеет latency/memory acceptance thresholds и не запускался в этом цикле.
- Catalog has indexed products/names and bounded query methods; full rebuild occurs in a transaction. No measured import/search latency yet.
- Mail journal is one SQLite DB per supplier, synchronous=FULL, EXCLUSIVE lock, default journal mode; ready/copies indexes exist. Existing recovery tests verify 100 auto replies across restart with mocks, not throughput. `jobs`, `requests`, `notices`, serialized `context` and Dialogue.history are unbounded; `metrics.queue` scans/group-bys all jobs every ~30s.
- `reservations.db` is shared across suppliers/scopes. `_held` and `active` have no `(scope,state,deadline)`-type index; query-plan check confirms full table scans. Issued records are intentionally retained as permanent local stock deductions; don't delete without preserving aggregate deduction semantics.
- N9N hub uses `BEGIN IMMEDIATE` for all transaction contexts including GET overview/months/package, serializing readers with writes. Integration claim invokes full `overview(scan=True)` on every Telegram/CRM poll, looping all clients and updating monthly snapshots. Payment report aggregation/recent sorting and event claim sorting require scans/temp B-trees; payment retention absent; event cleanup only occurs when a claim triggers scan=True. Systemd resource caps are not explicit.
- Backup is an external procedure: agent reads `backup.ok` marker only; no automatic backup/restore runner was found. VPS doc requires external copy + restore verification; N9N README advises SQLite Online Backup API or stopping service.
- Synthetic sqlite3 EXPLAIN QUERY PLAN on exact DDL/SQL confirmed these structural scans/temp sorts. No actual 100k catalog benchmark, load test, memory profile, DB growth, backup/restore or VPS measurement was performed.
- Next 14.2: offline benchmark on temp DBs with 10k/100k mail jobs, reservations across scopes, N9N clients/events/payments, concurrent reads/writes; record p50/p95/p99, CPU/RSS, DB size. Don't change production code without separate approval.

## Производительность и масштабирование (14.1)
- Mail Journal: indexes `ready(state,due,uid)` and `copies(digest,received)` exist. Ready query uses index but temp-sorts UID; alternative `(state,uid,due)` is workload-dependent because due-time selectivity trades off against sorting. `pending` and `sending` also use the existing state-leading index. Jobs/requests/notices/context are unbounded; `metrics.queue` groups all jobs at most once per 30s.
- Reservations: `orders` has request/code unique indexes only; `_held` and `active` filter by scope/state/deadline without composite index. `_held` parses JSON for matching issued and active rows; issued rows remain part of the scan indefinitely. Synthetic 100k-row experiment: scan ~10ms for 5k matching rows; partial indexes ~7ms in that distribution, but another selectivity distribution showed index overhead can outweigh gains.
- Manager requests: free-text `_queue` calls `fold(body)` + `instr` and repeats the filter for stage counts and page query. No FTS index. Synthetic 100k messages ~675ms for counts+page; plan scans all messages.
- N9N hub: all `store.transaction` calls use `BEGIN IMMEDIATE`, including GET `/api/overview`, `/api/months`, package download. Hub default rollback journal mode; isolated lock experiment shows read-like IMMEDIATE blocks writer acquisition. Deferred read + WAL can improve concurrency in isolated SQLite, but WAL must not be enabled without backup/restore/checkpoint compatibility tests.
- N9N reports: payments export groups all payment rows by code and `strftime(received)`; no suitable month/received index. Synthetic 150k payments + 6k monthly snapshots ~155ms, full scan and temp B-tree. Payments should not be pruned without accounting policy.
- N9N overview materializes all companies; no pagination. Events are indexed for channel queues and pruned after 90 days. `months` is one row per company/month.
- Runtime telemetry includes free disk and queue/AI counters, not CPU/RAM/RSS/SQLite size or latency. Systemd units do not set MemoryMax/CPUQuota/TasksMax. No target VPS specs or load/soak tests available.
- Benchmarks ran in memory on Python 3.13.5 / SQLite 3.46.1 Linux; they are synthetic query-plan/microbenchmark evidence only, not deployed service SLOs. No code/tests/working branches changed.
- Next 14.2: CPU/RAM, process model, concurrency and soak/load limits; agree target VPS/workload before capacity claims.
