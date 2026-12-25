# METRAZH — план аудита
Базовый снимок: 95ac040d969dff701528b7ffac681b8fd6a3ebd7 (codex/opt-sales).
Роли: аналитика и технический менеджмент. Рабочий код не менять без отдельного согласования.
## Прогресс
Этапы 1–7 ранее отмечены завершёнными в диалоге; точные исходные формулировки и доказательства необходимо восстановить, не считать независимо подтверждёнными. Темы: продукт, бизнес-процессы, экономика, технический менеджмент.
8. Архитектурная карта — статическое исследование, отчёт имеется.
9. Модель данных — статическое исследование, отчёт имеется.
10. Интеграции — статическое исследование, отчёт имеется.
11. Построчный аудит — статическое чтение и инвентаризация baseline tree завершены (11.1–11.14). Динамические тесты не запускались.
- 11.1 quantities.py, order_text.py, options.py — прочитаны полностью.
- 11.2 quotes.py, demo_goods.py — статическое чтение завершено; гипотезы Q1–Q4 в AUDIT_LOG.
- 11.3 sources.py, import_1c.py — статическое чтение завершено; Q1 закрыт инвариантом Item, Q2 оставлен как бизнес-пограничный сценарий.
- 11.4 catalog.py, excel_map.py — статическое чтение завершено; архитектура индекса и профиля описана в AUDIT_LOG.
- 11.5 reservations.py, stock.py — статическое чтение завершено; сценарии резервов и локальной модели описаны в AUDIT_LOG.
- 11.6 mail_queue.py, spam_review.py — статическое чтение завершено; очередь, восстановление SMTP и ручной спам-review описаны в AUDIT_LOG.
- 11.7 dialogue.py, gemini.py — статическое чтение завершено; состояние диалога, строгая структурированная проверка ИИ и fallback описаны в AUDIT_LOG.
- 11.8 gmail_test.py — статическое чтение завершено; IMAP/SMTP, режимы, контроль отправки и recovery описаны в AUDIT_LOG.
- 11.9 demo.py, manager.py, auth.py — статическое чтение завершено; локальная почта/панель/роли/сессии описаны в AUDIT_LOG.
- 11.10 monitor.py, services.py, vps_credentials.py — статическое чтение завершено; OpenRouter monitor, Telegram binding и systemd credentials описаны в AUDIT_LOG.
- 11.11 start_all.py, запуск и развёртывание — статическое чтение завершено; локальные, Windows и systemd entrypoints описаны в AUDIT_LOG.
- 11.12 N9N и агент — статическое чтение завершено; hub/store/schema/agent/metrics/reports/ship, systemd и workflows описаны в AUDIT_LOG. VPS/API expiry dates не реализованы в текущей схеме; уведомления требуют включённых workflows.
- 11.13 HTML/CSS/JS/n8n — статическое чтение завершено; operator UI, API bindings, DOM safety и workflow presentation описаны в AUDIT_LOG.
- 11.14 Сверка полного дерева файлов с журналом, дополнительные файлы и исключения — завершена; 110 tracked blobs сверены, ограничения и исключения перечислены в AUDIT_LOG.
12. Тесты — завершены: 12.1 инвентаризированы 19 модулей; 12.2 выполнен в GitHub Actions на изолированной ветке audit/ci-validation. Python 3.12.16; Ruff, форматирование, ty и все 195 unittest пройдены. Внешние интеграции не проверялись.
13. Надёжность и безопасность — статический аудит завершён (13.1–13.2): проверены auth/session/roles/N9N, email, prompt injection, HTML/URL, secrets/logging, queue/recovery и supply chain. Открытые hardening items: global auth throttle (P2), hub body cap gap, unbounded mail journal/history, conditional POSIX local file permissions, Telegram HTML sink hardening, pin GitHub Actions SHAs. Код не менялся; интеграции и penetration test не выполнялись. Следующий этап 14 — производительность и масштабирование.
14. Производительность и масштабирование — 14.1 завершён: статически изучены SQLite mail journal, reservations, catalog, manager search, N9N transactions/reports. Проведены in-memory synthetic query-plan/microbenchmarks (Python 3.13.5, SQLite 3.46.1): manager search 100k messages ~675ms count+page; payments export 150k rows ~155ms; jobs group count 150k ~7ms; reservation scan 100k rows ~10ms, partial-index candidate ~7ms in one selectivity distribution. Подтверждены full-scan manager search/reservations/payment aggregation, periodic jobs aggregation, BEGIN IMMEDIATE на N9N GET routes, full company scan в overview/claim. Это не deployed VPS SLO. Код не менялся. Следующий 14.2 — CPU/RAM, process model, concurrency, soak/load limits, p50/p95/p99, RSS and DB size on a representative target workload.
15. Итоговая модель развития и приоритеты.
## Критерии
Для каждого файла: SHA, диапазон строк, назначение, зависимости, инварианты, побочные эффекты, находки и тесты. Чтение не равно запуску. Отсутствие будущей функции не равно дефекту. Не утверждать полное покрытие до сверки дерева. После каждого блока обновлять журнал. Не запускать реальные платежи, рассылки или развёртывания.
