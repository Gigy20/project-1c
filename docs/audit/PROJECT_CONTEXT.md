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
