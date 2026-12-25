# Журнал решений и изменений
- Владелец разрешил создать отдельную аналитическую ветку и сохранять результаты аудита для переноса контекста.
- Ветка audit/metrazh-context создана от 95ac040d969dff701528b7ffac681b8fd6a3ebd7.
- Добавлена документация аудита. Изменения рабочего кода не согласованы.
- Уточнено назначение N9N: внутренний операторский центр, не клиентский продукт.
- Введено разделение: подтверждённый дефект / гипотеза / запланированная функция / ограничение / результат теста.
- Добавлена сверка покрытия 11.14, чтобы не пропустить файлы.

- Введён обязательный цикл перечитывания документации, диагностики, коммита, проверки и отчёта. 11.2 завершён статически; следующий 11.3.

- 11.3 завершён: sources.py/import_1c.py изучены статически; модель Item подтверждает инвариант longest <= free; различены SQLite demo source 'onec' и JSON export source 'export'. Рабочий код не менялся, тесты не запускались.

- 11.4 завершён: catalog.py/excel_map.py статически изучены; описаны версии и подписи индекса, транзакционная пересборка, профиль Excel и проверки строк. Q1 закрыт в 11.3; Q2 остаётся бизнес-пограничным сценарием. Тесты не запускались.

- 11.5 завершён: reservations.py/stock.py статически изучены; прочитаны test_reservations.py и test_stock.py. Подтверждённых дефектов не зафиксировано; issued forever — документированное ограничение локального демо. Тесты не запускались.

- 11.6 завершён: mail_queue.py/spam_review.py и интеграция в gmail_test.py изучены; прочитаны test_spam_review.py, test_recovery.py, test_mailbox.py. Подтверждённых дефектов не зафиксировано; тесты не запускались.

- 11.7 завершён: dialogue.py/gemini.py и тестовые сценарии диалога/ИИ изучены статически. Подтверждённых дефектов не зафиксировано; тесты не запускались.

- 11.8 завершён: gmail_test.py прочитан полностью; режимы IMAP/SMTP, безопасность входящих, ручное подтверждение, service mode и восстановление изучены статически. Подтверждённых дефектов не зафиксировано; тесты и реальные подключения не запускались.

- 11.9 завершён: demo.py/manager.py/auth.py, docs и test_manager/test_auth прочитаны статически. Pending local delivery и global auth rate-limit подтверждены как документированное поведение; подтверждённых дефектов не зафиксировано. Тесты не запускались.

- 11.10 завершён: monitor.py/services.py/vps_credentials.py и три соответствующих тестовых модуля изучены статически. Подтверждённых дефектов не зафиксировано; тесты и внешние API не запускались.

- 11.11 завершён: start_all.py, docs/start-all.md, Windows launchers, pyproject/Makefile и Linux systemd deployment статически изучены; прочитан test_start_all.py (7 сценариев). Подтверждённых дефектов не зафиксировано; тесты и процессы не запускались.

- 11.12 завершён: N9N hub/store/schema/agent/metrics/reports/ship, node/hub systemd, install scripts, docs и 3 workflow JSON изучены статически; test_n9n.py (14 тестов) прочитан. Подтверждённых дефектов не зафиксировано; зафиксированы продуктовые пробелы VPS/API expiry и 24h event delivery window. Никакие сервисы/интеграции не запускались.

- 11.13 завершён: n9n/index.html/app.js/style.css и их API-контракты изучены статически. Небезопасных HTML sinks/XSS по статическому чтению не найдено; UI/доступность улучшения отмечены как низкоприоритетные. Браузерные и n8n тесты не запускались.

- 11.14 завершён: baseline Git tree (110 blobs) сверено с журналом; дополнительные утилиты, UI, документация, агентские инструкции, launchers и все 19 test modules классифицированы. Зафиксированы doc drift, BSL sample atomicity limitation и бинарные/lockfile exclusions. Этап 11 завершён статически; динамические проверки не запускались. Следующий блок — этап 12.

- 12.1 завершён: инвентаризированы 19 test modules и Makefile check; GitHub Actions и commit statuses для baseline отсутствуют. 12.2 заблокирован: checkout/runtime недоступны, сетевой clone/download не удался. Тесты не запускались.

- 12.2 завершён успешно: создана ветка audit/ci-validation от baseline и добавлен изолированный GitHub Actions workflow. Run 51834949585: Python 3.12.16, Ruff lint/format, ty — success; 195 unittest пройдены. Внешние сервисы не подключались. Ветки main/N9N/codex/opt-sales не менялись.
- Сверена топология: main — родитель baseline codex/opt-sales; N9N — parent merge-коммита main. Следующий блок — 13.1.

- 13.1 завершён: повторно проверены auth/session/CSRF/roles, manager API, N9N bearer scopes, node token rotation и company isolation. Найден global auth failure bucket (P2 availability risk) и defense-in-depth gap для request body без Content-Length. Код не менялся; unit tests 195/195 прошли. Следующий 13.2.

- 13.2 завершён статически: проверены почтовый allowlist/DMARC/attachments, AI input whitelist и строгая JSON-схема, plain-text email, Gmail deep links, SMTP uncertain-send recovery, credentials/logging, systemd permissions, n8n workflows и lockfile. Зафиксированы: unbounded mail journal + Dialogue.history (retention/disk growth), conditional POSIX interactive DB permissions, Telegram HTML sink hardening, mutable GitHub Actions tags. Рабочий код не менялся; реальные сервисы и security scanners не запускались. Следующий этап — 14.

- 14.1: статический анализ производительности SQLite и query plans. Выявлены full scan в reservations across supplier scopes, N9N BEGIN IMMEDIATE на GET, повторный full-company scan на integration claim, full scans/temp sorts для payment/event queries, неограниченный рост mail journal/history и полный GROUP BY jobs каждые ~30 секунд. Подтверждены ограничения benchmark_catalog.py и внешний характер backup. Выполнен только synthetic EXPLAIN QUERY PLAN на временных SQLite DDL; реальные benchmark/load/RSS/backup-restore не запускались. Рабочий код не менялся. Следующий 14.2 — offline benchmarks.

- 14.1 завершён: статически изучены SQLite mail journal, reservations, catalog, manager queue, N9N store/hub/metrics/reports; проведены in-memory синтетические query-plan/locking microbenchmarks. Зафиксированы full-scan manager search/reservations/payment report, periodic full jobs aggregation, GET-транзакции N9N с BEGIN IMMEDIATE и отсутствие CPU/RAM telemetry/resource caps. Изменений рабочего кода нет; benchmark не является VPS load test. Следующий блок — 14.2.
