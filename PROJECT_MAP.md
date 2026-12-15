# PortfolioForge — карта проекта

PortfolioForge — настольное приложение для публикации локального проекта на GitHub. `pywebview` открывает интерфейс локального сервера FastAPI/Uvicorn. Интерфейс отправляет команды по HTTP и получает прогресс и сообщения через WebSocket.

**Стек:** Python 3.11+, FastAPI, Uvicorn, pywebview, PyGithub, Git CLI, python-dotenv, HTML/CSS/JavaScript. Тесты — pytest; сборка приложения — PyInstaller.

| Файл или каталог | Назначение |
| --- | --- |
| `app.py` | Точка входа, HTTP API и WebSocket, запуск окна и сервера, оркестрация публикации, настройки и история. |
| `github_manager.py` | Проверка токена, создание и обновление репозиториев, локальные Git-команды и отправка, операции с тегами и релизами. |
| `project_scan.py` | Локальная проверка публикуемых файлов, метаданных, Git-истории и итогового коммита: секреты, конфиденциальные пути, размеры, артефакты сборки. |
| `readme_generator.py` | Формирование README из метаданных проекта. |
| `templates/`, `static/` | Разметка, стили и клиентская логика интерфейса. |
| `.env.example`, `requirements.txt` | Образец настроек и зависимости. Рабочий `.env` содержит локальный токен. |
| `saved_repos.json`, `last_folder.json`, `logs/` | Локальная история репозиториев, последняя папка и журналы; при установленном запуске — в отдельном пользовательском data-каталоге. |
| `tests/` | Тесты API, менеджера GitHub и генератора README. |
| `forge_dispatch.py`, `opencode.json`, `docs/agents/TEAM.md` | Контролируемый запуск специалистов OpenCode (прямой NVIDIA, приватный ledger, лимит вызовов); native subagent отключён. |
| `run.bat`, `run.sh` | Скрипты запуска для Windows и Unix-подобных систем. |
| `portfolio-forge.spec` | Историческая конфигурация PyInstaller, не является текущим проверенным способом выпуска. |
| `packaging/`, `release-candidates/` | Сборка установщиков из явного списка исходных файлов, тесты упаковки и кандидаты релиза. |

**Путь публикации:** форма → `POST /publish/preflight` → `POST /publish` атомарно резервирует задачу и повторяет локальную проверку → фоновая задача в `app.py` → `GitHubManager` повторно проверяет параметры и затем проверяет токен и репозиторий на GitHub → готовит временный снимок, записывает README и выполняет Git-операции только в нём → удаляет снимок → сохраняет итог задачи. Исходное дерево и его Git-конфигурация не изменяются. Состояние, прогресс и итог привязаны к ID задачи; UI получает актуальный снимок через HTTP и WebSocket.

**Preflight:** защищённый локальным секретом `POST /publish/preflight` использует общую нормализацию параметров и метод `GitHubManager.preflight`. Ответ содержит `ok`, `errors`, `warnings`; критические ошибки блокируют запуск публикации (HTTP 400 на `/publish`), предупреждения не блокируют. Проверяются директория, имя репозитория, ветка, наличие Git и токена; сама проверка не обращается к GitHub и не меняет дерево проекта. Интерфейс инвалидирует результат при изменении данных, а перед обычной и принудительной публикацией выполняет свежую проверку. Действительность токена и состояние удалённого репозитория проверяются при публикации.

**Жизненный цикл публикации (PF-DEV-003):** `PublicationTasks` в app.py владеет единственным активным слотом процесса. Активные состояния validating → running → committing; validating/running могут перейти в cancelling, а worker подтверждает cancelled только до начала внешнего изменения. Терминальные состояния succeeded, cancelled, failed, conflict и uncertain. Один замок защищает резервацию, переходы, отмену и границу первого необратимого вызова. Менеджер вызывает callback непосредственно перед созданием нового GitHub-репозитория либо фактическим push существующего, после соответствующих проверок. Поздняя отмена отклоняется, ошибки после перехода committing дают uncertain, без автоматического повтора. Слот освобождается после работы, очистки временного снимка, обработки истории и закрытия клиента GitHub.

**Контракт задач:** GET /publish/status и сообщения WS типа publication содержат `{type, version, job}`; job имеет id, request_id, state, percent, message, cancellable, url и expected_remote_oid. Version монотонна в рамках процесса; job=null до первого запуска. POST /publish возвращает снимок принятой задачи (не подтверждение успеха); параллельный или повторный старт — HTTP 409. POST /publish/cancel принимает конкретный id и возвращает актуальное состояние; нельзя отменить новую задачу старым id. POST /publish/resolve принимает request_id, атомарно возвращает accepted/discarded и запрещает поздний POST для уже отклонённого ID. Реестр не вытесняется, ограничен 16 384 ID до перезапуска, legacy POST без ID не использует этот механизм. Все маршруты защищены прежней локальной сессией.

**Восстановление UI:** script.js принимает только более новые версии состояния, использует подтверждённый URL из succeeded, не считает 100% прогресса завершением, блокирует повтор при неопределённом POST до получения серверного подтверждения или совпадающей принятой задачи. WS начинает с актуального снимка; публикационные логи получают job_id, старые строки удаляются и запоздавшие/повторно доставленные логи другой задачи отбрасываются. HTTP status восстанавливает состояние при переподключении и потерянной доставке. Force-повтор привязан к исходной форме и конфликту конкретной задачи, с новой локальной проверкой; восстановленный конфликт без исходной формы не авторизует force. Состояние и receipts не сохраняются при перезапуске процесса; отмена кооперативна, неизвестные внешние последствия проверяет пользователь.

**Проверка содержимого (PF-DEV-002):** `project_scan.scan_project` использует Git для выбора отслеживаемых и неигнорируемых файлов. Для обычной папки Git-метаданные создаются исключительно во временном каталоге вне исходного проекта. Проверяются содержимое, имена, метаданные публикации и достижимая из HEAD локальная история; файл, уже отслеживаемый Git, не становится безопасным от добавления в .gitignore. Незакоммиченный неотслеживаемый .env исключается приложением; если его не исключает .gitignore, выдаётся рекомендация. Блокируются распознанные секреты, конфиденциальные файлы, файлы свыше 100 МиБ и неполная проверка; от 50 МиБ, артефакты сборки, архивы и ссылки — предупреждения. Содержимое целевых файлов символических ссылок не читается. Сообщения не содержат найденных значений; подозрительные имена редактируются, история идентифицируется по SHA. Лимиты на один проход: 20 000 файлов, 50 000 объектов, 512 МиБ проверенных данных, 2 МиБ на каждое текстовое поле; Git-команда ограничена 30 секундами. Эвристики не распознают все виды секретов и не распаковывают архивы.

**Серверные барьеры:** проверка повторяется при входе в менеджер, затем `scan_revision` проверяет фактически созданный временный коммит до изменения репозитория через API, а также всю достижимую историю итогового коммита непосредственно перед отправкой, включая полученных удалённых предков. Локальные grafts и replace-объекты не подменяют проверяемую историю. На POSIX копирование использует проверенные открытые дескрипторы исходных файлов и не проходит через ссылки; ранее скопированные ссылки не могут быть родителями файлов снимка. Описание существующего репозитория обновляется после успешной отправки. Невозможность проверки блокирует отправку; сырые диагностические сообщения Git не передаются в журнал публикации. Исходные файлы и Git не исправляются автоматически.

**Ограничение ожидания Preflight (PF-FIX-PREFLIGHT-001):** общий монотонный кооперативный дедлайн каждого скана — 45 s, тайм-аут Git не больше остатка. Литеральные предикаты ускоряют поиск, сохраняя прежние regex и все барьеры. Дедлайн не прерывает блокирующий syscall внутри ОС. Ручная проверка удерживает отдельный lock до завершения worker/cleanup; повтор при незавершённой проверке — 409. UI прекращает ожидание read-only Preflight через 60 s и не запускает публикацию, игнорируя поздний ответ. Это не тайм-аут внешнего изменения GitHub. Длинные списки находок прокручиваются внутри панели.

**Статус приёмки 14.12.2026:** PF-INFRA-006 — PASS контролируемого диспетчера NVIDIA (native subagent отключён; подтверждены остановка по тайм-ауту и проверка итоговой сессии). PF-DEV-002/PF-DEV-002-R1 — PASS: устранены обход истории и гонка копирования, независимая статическая Security-приёмка завершена, итоговый Docker — 215 passed, 4 skipped. Детали и дальнейший этап — BACKLOG.md. Windows fallback сохраняет остаточное окно гонки; нативная Windows-проверка, распаковка архивов, универсальное обнаружение секретов и проверка внешних LFS-объектов не заявляются.

**Приёмка PF-DEV-003 (14.12.2026): PASS.** Независимые статические QA и Security после исправлений — PASS. Итоговый Docker: целевой 219 passed, полный 239 passed, 4 прежних пропуска, 0 failures. Подробности и остаточные ограничения — BACKLOG.md.

**Настройки токена:** `POST /save-token` проверяет новый токен до записи. При успешном сохранении обновляются .env, текущий клиент и переменная процесса, чтобы новые экземпляры менеджера использовали новый токен. Явное сохранение через интерфейс заменяет текущий токен процесса; внешнее изменение .env во время работы не гарантирует его обновления.

**Повторная публикация:** менеджер загружает только целевую ветку и переносит на её вершину разницу между прежним и новым снимками через `rebase` без `stash`. Контрольный коммит хранит исходный снимок как родителя, чтобы при следующих публикациях не считать чужие изменения локальными удалениями. Обычная отправка продвигает ветку без переписывания истории. Если контрольной точки и общей истории нет, требуется ручное объединение. Старый `/git/pull-rebase` возвращает `410`.

**Граница доверия локального API:** `app.py` резервирует порт на `127.0.0.1` до открытия окна. HTML и статика доступны локально без секрета; приватное окно pywebview передаёт случайный ключ процесса только основному документу ожидаемого origin. `script.js` хранит его в памяти и отправляет в заголовке HTTP либо в списке протоколов рукопожатия WebSocket (сервер подтверждает только публичное имя протокола). Сервер проверяет loopback, `Host`, `Origin` и ключ; для WebSocket `Origin` обязателен. Обычный браузер без нативного запуска не получает ключ. Авторизация не заменяет изоляцию недоверенного содержимого.

**Совместимость desktop (Windows/Linux):** API fetch в script.js использует `mode: same-origin`, `credentials: omit`, `redirect: error` и `referrerPolicy: same-origin` для запросов к собственному origin. Это устраняет `Origin: null` у WebKitGTK без ослабления серверных проверок и общей политики документа no-referrer. Выбор папки выполняется через `create_file_dialog(webview.FileDialog.FOLDER)` существующего окна pywebview в threadpool; параллельный диалог запрещён, отмена сохраняет прежний выбор. Восстановление последней папки принимает только существующую абсолютную директорию текущей ОС. Нативный GTK проверен, нативная Windows-проверка остаётся отдельной ручной задачей.

**Упаковка и хранение (PF-RELEASE-001):** packaging/build_release.py формирует zipapp из явного списка исходников, UI и документов, с SHA-256 каждого файла. Go bootstrap без внешних модулей собирается для linux/amd64 и windows/amd64 и запускает zipapp системным Python 3.11+. Это установщики исходников, не frozen-приложения. Установка в отдельный каталог версии, venv создаётся на месте, pip не наследует PIP_* и пользовательскую конфигурацию. Опциональный явный --wheelhouse позволяет установить доверенные локальные wheels. Удаление проверяет маркер версии, не трогает data. Установленный запуск (PORTFOLIOFORGE_INSTALLED=1 или frozen) использует отдельный пользовательский каталог data, проверяет его и родителей внутри продукта на ссылки/reparse points до записи; запуск из исходников сохраняет старое расположение данных. Windows: LOCALAPPDATA/PortfolioForge; Linux: XDG_DATA_HOME/portfolioforge (с обычным fallback). Автоматическая миграция старых токенов не выполняется.

**Чистый исходный экспорт:** packaging/build_release.py SOURCE_FILES формирует отдельный ZIP текущих исходников, тестов и ресурсов по allowlist, независимо от Git-индекса и истории; локальные агентские файлы, .git, окружения и пользовательские данные не включаются. SHA256SUMS.txt охватывает ZIP и два установщика. Docker-тесты из чистого экспорта не требуют приватной пары forge_dispatch/test_forge_dispatch. Старый Git checkout и чистый экспорт не эквивалентны; untrack не переписывает историю. Статус финальной приёмки — BACKLOG.md.

**Предпросмотр README:** локальные Marked и DOMPurify (`static/vendor/`) преобразуют Markdown и очищают HTML. Результат показывается в `iframe` с непрозрачным origin, без скриптов, форм и переходов по ссылкам. Оригинальный Markdown не меняется. Изображения и бейджи загружаются по абсолютным HTTP(S)-адресам без referrer; внешний CDN для JavaScript не требуется.

## Запуск и тестирование

Из корня проекта, с Git 2.38+ и активированным виртуальным окружением:

```sh
python -m pip install -r requirements.txt
python app.py
python -m pytest -q
python -m pytest tests/test_github_manager.py -q
```

Для проверки публикации используйте заглушки Git и GitHub API, а не реальные репозитории.

На Linux предпочтительно изолированное окружение PF-INFRA-005 (PASS), которое не использует рабочие токены, пользовательское дерево или Windows venv:

```sh
bash tests/build-test-image.sh
docker run --rm --network none --cap-drop ALL --security-opt no-new-privileges --shm-size=256m portfolioforge-linux-tests:local
```

Подробности: `tests/README.docker.md`. Финальная приёмка PF-DEV-001-R1 (PASS, 14.12.2026): 166 тестов прошли, 4 штатно пропущены, независимый статический Security QA — PASS.

Для браузерных регрессий (опциональные тестовые зависимости):

```sh
python -m pip install playwright
python -m playwright install chromium
python -m pytest tests/test_readme_preview.py -q
```

## Следующее обновление — v0.6.0-beta (предложенная версия, Unreleased)

- **Релизы:** create_release проверяет наличие релиза и тега, требует явное use_existing_tag для уже существующего тега без релиза, не перезаписывает существующий релиз. Для нового тега используются SHA default branch и отдельное создание ref; конфликт гонки останавливает запрос. POST /repos/releases/{tag} сериализуется, сканирует Markdown, возвращает 409 при конфликте, очищает клиент. Редактирование ChangeLog выполняется отдельным маршрутом. Внешние изменения ref между вызовами не покрыты атомарной транзакцией.
- **Markdown:** create/edit ChangeLog поддерживают локальные .md/.markdown до 2 МиБ, строгий UTF-8, предварительный просмотр через локальные marked/DOMPurify и sandbox iframe без загрузки внешних изображений; импорт не отправляет файл автоматически. Исходный текст доступен для редактирования.
- **Ветки/README:** GET /repos/branches?name=... получает до 500 веток репозитория авторизованного пользователя; ручной ввод остаётся доступен, stale ответы не применяются. POST /readme/load возвращает content и metadata.description/tech_stack; bounded safe read README, известные RU/EN секции, без перезаписи вручную введённых значений.
- **Интерфейс:** компактная рабочая область desktop с закреплёнными действиями, отдельными прокручиваемыми результатами и журналом, адаптивный fallback для маленьких окон. Зависимые операции блокируются независимо. Токен, список репозиториев и upload asset обслуживаются threadpool.
- **Библиотека:** DELETE /repos?full_name=owner/repo&remote=true|false, каноническая идентичность без регистра, history upsert не смешивает владельцев; неоднозначный legacy short name отклоняется. Перед удалением GitHub repo.full_name сверяется с подтверждённым именем. Read-modify-write защищён lock, удалённый вызов не удерживает его. JSON запись не атомарна; legacy details остаётся синхронным.
- **Приёмка:** PF-DEV-004 PASS; функциональное обновление PARTIAL (см. BACKLOG). Целевой Docker 244 passed, 1 skipped, включая Chromium; последняя проверка имени перед удалением отдельно 2/2 на заглушках, независимый повтор после неё отсутствует. Нативные окна и установщики следующей версии ещё не проверены. Опубликованная v0.5.1-beta не изменена.

### PF-RELEASE-002 — изменения после ручной проверки

- **Нативный импорт Markdown:** защищённый POST /select-markdown вызывает pywebview.FileDialog.OPEN в threadpool; общий lock с выбором папки, без пути из запроса, чтение обычного выбранного файла .md/.markdown в UTF-8 (до 2 МиБ), отказ от ссылок на уровне самого файла. Клиент проверяет поколение выбора, ревизию редактора и контекст диалога перед применением текста.
- **Файлы релиза:** GET /repos/releases/{tag} включает asset ID. Очередь File на клиенте поддерживает несколько файлов, удаление до отправки, последовательный multipart POST существующего маршрута, остановку на первой ошибке без автоматического повтора, сохранение оставшейся очереди и обновление списка без её сброса. DELETE /repos/releases/{tag}/assets/{asset_id}?full_name=...&name=... требует подтверждения в UI; менеджер сверяет каноническое имя, тег, принадлежность asset ID релизу и имя файла. Загрузка также сверяет имя репозитория и тег. Создание релиза и мутации файлов используют общий lock. Внешние изменения на GitHub между запросами не атомарны.
- **Версионирование:** v0.6.0-beta в UI, build_release.py, install.py, bootstrap.go и историческом spec; новая сборка отдельно от v0.5.1-beta. Тема списка веток оформлена через переменные и CSS color-scheme; нативная проверка popup/файлового диалога остаётся ручной.
- **Кандидат:** release-candidates/v0.6.0-beta, три артефакта SHA256 PASS, чистый source/PortfolioForge без находок. Финальный Docker 324 passed, 1 skipped, упаковка 9/9; независимые QA и Security PASS. Статус PARTIAL до нативной приёмки, без публикации.

### v0.6.1-beta — изменение ChangeLog

- **PF-061-001:** POST /repos/releases/{tag}/body использует общий release mutation lock. Менеджер проверяет каноническое имя и точный тег, вызывает GitRelease.update_release (PyGithub 2.1.1) с сохранением прочитанных name/draft/prerelease/tag, проверяет возвращённые body/tag. UI требует явного ok=true. Сканирование текста, локальная авторизация и безопасные сообщения сохранены. Внешние параллельные изменения релиза не образуют атомарную транзакцию; автоматического повтора мутации нет.

### v0.7.0-beta — PF-070-001/004

- **Обзор:** GET /repos/overview?full_name=owner/repo, существующий локальный session API, threadpool, закрытие клиента. Каноническое имя и ID; settings + видимость, язык, stars/forks/size, открытые Issues через поиск is:issue is:open (не включает PR), последний коммит default_branch, последний доступный релиз, предупреждения и can_edit. Диалог repoOverviewModal из библиотеки, request generation защищает от устаревших ответов.
- **Настройки:** POST /repos/settings?full_name=owner/repo с repository_id, expected, desired, confirm_default_branch. Разрешены только description/homepage/topics/default_branch; валидация, secret scan, проверка admin/not archived, текущего ID и expected, подтверждение существующей ветки. Узкий stdlib HTTPS PATCH /repos/owner/repo и PUT /repos/owner/repo/topics, фиксированный api.github.com, TLS, без SDK-инъекции имени/redirect/retry. Промежуточный readback перед вторым запросом и итоговый readback. Не атомарно на внешнем GitHub; ошибка требует обновления baseline, UI не повторяет мутацию автоматически.
- **Конкурентность:** настройки и удаление удалённого репозитория берут _release_create_lock, затем PublicationTasks.begin_settings; резервирование публикации отклоняется, включая receipt fence, пока операция активна. Освобождение после закрытия клиента. Локальное удаление из библиотеки не требует этой блокировки. UI сохраняет независимость чтения; конфликтующие действия блокируются.


### v0.7.0-beta — PF-070-002

- POST /publish/preview использует threadpool и общий manual preflight lock; временный workspace с исходным HEAD и безопасным снимком, read-only remote fetch + существующая интеграция. Список — дельта целевого и итогового деревьев, opaque file IDs, bounded literal-path Git diff, проверка достижимой истории до отображения. HMAC receipt на нормализованные поля, stamp и expiry; выбранные IDs/confirm_history проверяются заново. UI changesModal, пагинация, поколение запроса и invalidatePreflight; без скрытого перехода от выборки к полной отправке.
- Reviewed publish повторяет preflight, строит тот же план и проверяет stamp до внешней мутации. Частичные деревья строятся в изолированном индексе по allowlist дельт, selected checkpoint сохраняет базу следующих публикаций, исключённые локальные объекты не становятся родителями. Частичный режим только для безопасной ancestry и совпадающих локальных/интегрированных дельт. Полная отправка дополнительной истории требует явного согласия. scan_revision + проверка fast-forward + точный ref lease; не переписывает ветку. Повторное подтверждение canonical repo/id перед push; HTTPS-only reviewed transport с TLS, отключёнными redirects и global/system config, PAT в дочернем env для github.com. Остаточный внешний race идентичности/рефа не атомарен. Legacy publish без receipt сохранён.

### v0.7.0-beta — PF-070-003

- changelog_generator.py читает локальные теги/ветки и диапазон коммитов по разрешённым refs/HEAD/full SHA, проверяет ancestry и формирует редактируемый RU/EN Markdown с исходными subjects и честной классификацией; неизвестные категории — Other. Перед Git: ограниченная lstat-проверка .git, отказ links/reparse/special, alternates/worktree и shallow/partial; явный config без includes из временного каталога, opt-in isolated_config для project_scan._git, network/lazy fetch/replacement/graft deny. Bounded Report, limits, secret heuristics включая inline assignments. Нет записей в исходный проект, GitHub-вызовов или автоматического перевода.
- POST /changelog/refs и /changelog/generate — существующий локальный session API, потоковый лимит 32 КиБ, strict JSON, threadpool и общий _changelog_lock. UI changelogModal из главного меню и create/edit release; источник — выбранный локальный folder, явный диапазон или first release, исходный текст + sandboxed Markdown без изображений. Request generation, localBusy и source invalidation защищают от stale response; перенос только при совпадении repo/tag/editor/generation, с явным confirm, без сохранения релиза. Существующая проверка содержимого при сохранении остаётся обязательной. Генератор и тест добавлены в source allowlist, модуль — в runtime и test build context.

### v0.7.0-beta — PF-070-007

- project_templates.py: детерминированные 5 имён файлов, 4 стека, explicit MIT/0BSD, bilingual single-version stub; raw metadata/secret checks. POST /templates/preview, /templates/save: bounded JSON, session, _templates_lock, native-selected last-folder, HMAC domain/data/directory identity/expiry, confirm, проверка конфликтов, PublicationTasks.begin_settings для записи. Частичный результат по именам, preflight invalidation. UI templatesModal, per-file text preview, stale receipt invalidation, no overwrite.
- local_output.py — общий safe local output для шаблонов и проверенных загрузок: Linux held directory fd/no-follow, O_TMPFILE + fsync + procfd linkat; Windows held directory handles/reparse reject, exclusive stage, handle-based non-replacing rename/disposition. Нет fallback к опасному overwrite. Windows native и часть FS требуют проверки; multi-file operation не атомарна.

### v0.7.0-beta — PF-070-005/006

- update_checker.py: CURRENT_VERSION, exact official repo, version_key, installer_name, bounded anonymous public release discovery, exact names and unique checksum manifest, validate_selection. _network_file запускает текущий Python -I -S с allowlist env, subprocess timeout и ограниченным temporary stdout; child fixed HTTPSConnection, TLS, redirects только GitHub asset CDN, no token/proxy. download_update проверяет размер/SHA-256 перед безопасной записью через local_output. No autoexecute, frozen updater unavailable.
- POST /updates/check, /updates/download: local session, lock, HMAC selection/expiry, explicit confirm, native folder chooser без изменения last-folder, no overwrite. UI updatesModal, manual check, safe notes, request generation, confirmation, success only after verified save. About modal offline QW placeholder, author name qwexhausted, POST /author/open fixed HTTPS profile only. Version sync footer/updater/install/build/bootstrap/spec; modules/test allowlist updated. 


### v0.8.0-beta — PF-080-001/002/003

- UI: templates/index.html, static/style.css, static/script.js: forge sidebar/hero/dashboard/right cards, светлая и тёмная темы, компактный scrollable fallback, локальный поиск, прокси существующих действий без автопубликации. dashOverview/dashReview/dashNotes/dashEvents используют подтверждённые данные, очищаются при изменении источника/токена/контекста; отдельные метрики reviewed files и draft commits. Состояние/отмена задачи сохранены.
- merge_engine.py: raw tree snapshot и pack-import в private workspace, common_base только по Git ancestry, bounded merge-file без внешних drivers, стратегии stop/local/remote, path/size/structure/rename gates, secret scan всех достижимых историй, exact tree and commit, originals untouched. Local output: native folder tickets, HMAC plan proof, explicit history/confirm, rerun and verify, private owned Linux destination + FD/hash exact staged tree + renameat2 no-replace; Windows ZIP with .git through pinned exclusive file writer (native unverified).
- app.py: /merge/select-folder, /merge/preview, /merge/apply, _merge_lock and PublicationTasks reservation; UI mergeModal и changesMergeInfo. GitHub reviewed publish auto_merge опционален, existing branch only, isolated preflight/review/diff/ancestry, exact target lease + fast-forward, full selection/history confirmation, no marker trust; legacy paths сохранены. project_scan optional isolated_config. packaging allowlist includes merge_engine and tests/test_merge_engine.py.
- Кандидат release-candidates/v0.8.0-beta; финальный Docker 504 passed/1 legacy skip, packaging 11/11, 47 source files, 3/3 SHA256. Детальные проверки, независимые замечания и остающиеся gates в BACKLOG.md. Статус PARTIAL до финальной независимой и ручной приёмки, без публикации.

### PF-080-004 — единая «Главная» и профиль
- templates/index.html, static/style.css, static/script.js: один Home layout с единственной формой публикации, реальными данными аккаунта и read-only сводками; инструменты в sidebar, без data-action proxies. Профильный редактор отделён от README проекта, sandbox preview, account/profile request generation, token invalidation, explicit save, independent draft baseline.
- app.py: GET /profile, GET/POST /profile/readme, protected local session, expiring credential-bound receipt, scan + token/settings/release locks. github_manager.py: fixed HTTPS GitHub API, whitelist /user, own public login/login exact repo, pinned head/tree/blob and content hash, SHA conditional PUT, no redirects/retries. Limit 256 KiB UTF-8; absent profile repo requires user creation; no implicit repo creation; external race not fully atomic.
- Revised candidate release-candidates/v0.8.0-beta-home-r2, old candidates preserved. See BACKLOG for verification.

### PF-090-008/009 — видимость изменений и разрешение цели релиза
- static/script.js: reviewChangesBtn остаётся в навигации при поиске; существующая блокировка busy сохранена. Открытие релизов ждёт загрузки локального проекта, использует результат собственной текущей успешной публикации только при совпадении request_id и снимка формы; иначе POST /repos/resolve-release-target. Проверка актуальности по имени, folder, selectedRepo и поколению credentials/request; ручной ввод, закрытие диалога и смена токена инвалидируют запросы, теги и редакторы/очередь файлов.
- app.py: POST /repos/resolve-release-target — read-only local-session endpoint, bounded JSON; `_release_origin` читает explicit Git config только последней native-selected папки через изолированный Git/no-includes. Strict GitHub HTTPS/SSH origin, отказ при нескольких URL/несовпадающих владельцах/имени, fallback текущий login/name только без origin. Canonical full_name проверяется fixed HTTPS GET, без создания/изменения репозиториев и релизов.

### PF-090-001–007 — настройки, аккаунты и встроенный просмотр (v0.9.0-beta)
- UI: templates/index.html, static/style.css, static/script.js — отдельные Home, Settings, Repositories и Library, общая боковая навигация, контекст выбранного owner/repo и активного аккаунта, пять фактических этапов подготовки публикации. About, выбор темы и языка в Settings. Существующие формы, диалоги, профиль README и журнал остаются доступны. Dashboard использует подтверждённые данные, а не имитирует статистику.
- static/i18n.js — локальный RU/EN-каталог статических текстов, UI-диагностик и форматируемых сообщений; перевод не применяется к пользовательским описаниям и содержимому файлов. GET/POST /app/preferences — сохранение языка и темы вне origin временного HTTP-порта.
- account_store.py — приватное хранилище DATA_DIR/secrets/accounts.json: POSIX owner-only, Windows DPAPI текущего пользователя, ограниченные проверенные чтения, атомарные записи и блокировка, digest обнаруживает изменение из другого экземпляра. Legacy-переход после подтверждения GitHub id; исходные .env/библиотека не удаляются. DATA_DIR/secrets/profiles/<id> — отдельные saved_repos.json/last_folder.json. Удаление активного аккаунта отключает его, не откатывает выбор к legacy .env.
- app.py — GET /accounts bootstrap, POST /accounts/add|switch|remove, session + X-PortfolioForge-Account, блокировка смены в активном HTTP/публикации, ротация receipt key и поколения, сброс задач и log buffer, закрытие старых WS. _manager() выбирает явный managed token; устаревшие ответы клиентом отклоняются. Legacy /save-token сохраняется для unmigrated context, запрещён после миграции.
- github_manager.py — /repos/browse-list и /repos/browse: fixed HTTPS API чтения, проверка canonical owner/repo, ограниченные списки и дерево, pinned SHA и hash blob UTF-8 <=256 КиБ, без исполнения HTML. Клиент отображает файлы через textContent. Библиотека открывает внутренний просмотр. Выбор существующей цели переносится в публикацию как repository и входит в receipt; org/другой владелец требует reviewed publish, отсутствие выбранной цели не создаёт одноимённый личный repo. Managed remote transport — scoped credential, isolated Git config, fast-forward/lease; старый обычный workflow сохранён до миграции.
- packaging/build_release.py — account_store.py и static/i18n.js в runtime/source allowlist; текущая версия v0.9.0-beta, отдельные Linux/Windows Go wrappers и чистый ZIP. Windows native остаётся отдельной ручной проверкой. Результаты текущей приёмки — BACKLOG.md.

### PF-090-010 — пошаговый интерфейс публикации (v0.9.0-beta)
- templates/index.html, static/style.css, static/script.js: единая форма сохраняет значения между шестью экранами (проект, параметры, оформление, проверка, публикация, результат). Локальное состояние wizardStep управляет видимостью и фокусом; переходы по подготовительным экранам не выполняют публикацию. Во время startPending или активной задачи показывается экран прогресса; терминальный экран определяется принятым состоянием задачи, а не процентом. При отказе запуска возвращается проверка; смена аккаунта сбрасывает этап. Существующие preflight, receipts, cancel, HTTP/WS и API не заменены. Выбор существующего репозитория выполняется в «Репозиториях», проверка обновлений — в «Настройках». Сводка и журнал раскрываются по необходимости; RU/EN-каталог дополнен.

### Главная панель PortfolioForge
- В templates/index.html первый шаг мастера объединяет выбор проекта, обзор репозитория, изменения, ChangeLog, шаблоны, активность и боковую сводку. На следующих шагах сводка скрывается.
- В static/script.js renderDashboard обновляет копии полей data-copy из текущего состояния. Кнопки data-shortcut вызывают существующие элементы управления, а data-stack открывает диалог шаблонов с выбранным стеком. Переход «К проверке» не запускает публикацию.

### Проверка перед добавлением аккаунта
- В app.py маршруты POST /validate-token и POST /accounts/add вызывают _verify_account_addition. Оба проверяют профиль через GitHubManager.profile_account и при первичном переносе подтверждают прежний аккаунт. Одинаковый токен проверяется один раз за запрос.
- Проверка не сохраняет аккаунт. Добавление заново проверяет данные и только после подтверждения личности вызывает account_store.save.
