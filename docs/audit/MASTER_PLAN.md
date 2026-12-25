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
14. Производительность и масштабирование — 14.1 статический анализ SQLite/query plans завершён. Подтверждены full scan в резервах across scopes, BEGIN IMMEDIATE на read-only N9N endpoints, full-company scan на каждом integration claim, scans/temp sorts в платежах/events, unbounded mail journal/history. Benchmark script на 100k catalog есть, но не запускался; нагрузка/память/backup-restore не измерены. Следующий 14.2 — воспроизводимые offline benchmarks и измерения p50/p95/p99, RSS, DB size.
15. Итоговая модель развития и приоритеты.
## Критерии
Для каждого файла: SHA, диапазон строк, назначение, зависимости, инварианты, побочные эффекты, находки и тесты. Чтение не равно запуску. Отсутствие будущей функции не равно дефекту. Не утверждать полное покрытие до сверки дерева. После каждого блока обновлять журнал. Не запускать реальные платежи, рассылки или развёртывания.
