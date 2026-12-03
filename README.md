\# Prana Smart Home Bridge (Yandex Cloud + YDB)



Облачный интеграционный мост для подключения рекуператоров \*\*Prana\*\* и датчиков микроклимата (встроенных и внешних \*\*Tuya\*\*) к \*\*Умному дому Яндекса (УДЯ)\*\*. Решение реализовано в бессерверной архитектуре на базе \*\*Yandex Cloud Functions\*\*, \*\*Yandex API Gateway\*\* и \*\*YDB\*\*.



\---



\## Возможности



\* \*\*Полное управление в УДЯ:\*\* включение/выключение (`on\_off`), выбор пресетов скорости (`quiet`, `low`, `medium`, `high`, `turbo`) и переключение режима догрева/программы (`normal`, `heat`).

\* \*\*Передача телеметрии:\*\* трансляция уровня $\\text{CO}\_2$ (ppm), температуры (°C) и влажности (%) в интерфейс Яндекса.

\* \*\*Автоматизация по $\\text{CO}\_2$ (`cron`):\*\* фоновая регулировка скорости притока/вытяжки по пороговым зонам (зелёная / жёлтая / красная) с учётом гистерезиса.

\* \*\*Двусторонняя синхронизация (`telemetry`):\*\* отслеживание ручных изменений с физического пульта или родного приложения Prana с защитой от гонок команд (cooldown).

\* \*\*Веб-интерфейс привязки (`/settings` и `/oauth/authorize`):\*\* выбор рекуператоров, привязка источников $\\text{CO}\_2$ и настройка авторежима без правки кода.



\---



\## Архитектура и потоки данных



1\. \*\*Умный дом Яндекса $\\leftrightarrow$ API Gateway $\\leftrightarrow$ Cloud Function (`index.handler`):\*\*

&#x20;  \* `GET/POST /oauth/authorize` и `POST /oauth/token` — OAuth 2.0 авторизация при связке аккаунтов в приложении «Дом с Алисой».

&#x20;  \* `GET/POST /settings` — панель управления привязанными рекуператорами и выбора датчиков.

&#x20;  \* `GET /v1.0/user/devices`, `POST /v1.0/user/devices/query`, `POST /v1.0/user/devices/action`, `POST /v1.0/user/unlink` — стандартный протокол Smart Home API Яндекса.

2\. \*\*Таймер-триггеры Yandex Cloud $\\rightarrow$ Cloud Function:\*\*

&#x20;  \* `trigger: cron` — периодический опрос датчиков ($\\text{CO}\_2$ внутренний или Tuya OpenAPI), расчёт целевой скорости и отправка RPC-команд `buttonClicked` в облако Prana.

&#x20;  \* `trigger: telemetry` — опрос фактического состояния моторов (`motorsSup`, `motorsExt`) и флагов (`powerPosition`, `heaterPosition`, `defrostingPosition`) для актуализации базы при управлении с физического пульта.

3\. \*\*Хранение состояния (YDB Serverless):\*\*

&#x20;  \* `user\_credentials` — учётные данные пользователей облака Prana.

&#x20;  \* `device\_states` — конфигурация устройств, привязки датчиков, текущее состояние и метки времени последних команд.

&#x20;  \* `telemetry\_points` — временной ряд телеметрии и решений автоматизации с автоматическим TTL.



\---



\## Структура репозитория



```text

prana-yandex-bridge/

├── .github/workflows/       # CI/CD пайплайны (GitHub Actions)

├── releases/                # Локальные архивы сборок

├── src/

│   ├── index.py             # Единая точка входа (index.handler), маршрутизация HTTP и триггеров

│   ├── yandex\_oauth.py      # OAuth 2.0 и веб-страница настроек (/settings)

│   ├── yandex\_ui\_api.py     # Обработка запросов УДЯ (discovery, query, action, unlink)

│   ├── automation.py        # Логика RPC-команд Prana и авто-регулировки по CO₂

│   ├── telemetry\_trigger.py # Фоновая сверка состояния устройства с облаком Prana

│   ├── sensors.py           # HTTP-клиенты Prana Cloud (ThingsBoard) и Tuya OpenAPI

│   ├── storage.py           # Слой работы с YDB и логирование

│   ├── config.py            # Конфигурация, пресеты кнопок и пороги CO₂

│   ├── prana-api-gw.yaml    # OpenAPI-спецификация Yandex API Gateway

│   └── requirements.txt     # Зависимости Python (ydb)

├── .gitignore

└── README.md



