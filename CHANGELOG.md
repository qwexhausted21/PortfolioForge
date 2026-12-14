# Changelog

---

## v0.6.0-beta — Release Notes / Заметки к выпуску

---

### 🇷🇺 Русский

#### ✨ Новое

• **Менеджер релизов** — добавление релиза для существующего репозитория, импорт ChangeLog из файлов `.md` и `.markdown`, редактирование и Markdown-предпросмотр.
• **Несколько файлов релиза** — выбор нескольких файлов, очередь последовательной загрузки, удаление элементов из очереди и удаление уже загруженных файлов с подтверждением.
• **Выбор ветки** — загрузка существующих веток GitHub или ручной ввод новой ветки.
• **Метаданные README** — автоматическое заполнение описания и стека технологий из локального README.md без перезаписи ручного ввода.
• **Компактный интерфейс** — двухколоночная рабочая область, закреплённые кнопки публикации и проверки, отдельная прокрутка результатов и журнала. Независимые действия остаются доступны во время публикации.
• **Сборки для Linux и Windows** — обновлены установщики x86_64/x64 и чистый архив исходников; контрольные суммы SHA-256 включены в комплект.

#### 🐛 Исправления багов

• **GitHub API 422 — Reference already exists** — существующий тег можно использовать с явным подтверждением, существующий релиз не перезаписывается автоматически.
• **Выбор ChangeLog не открывался** — браузерный файловый элемент заменён нативным диалогом pywebview; поддерживается UTF-8.
• **Светлый список веток в тёмной теме** — оформление списка соответствует выбранной теме.
• **Частичная загрузка файлов** — оставшиеся файлы сохраняются в очереди; список релиза можно обновить без повторного выбора файлов. Автоматический повтор не выполняется.
• **Устаревшие ответы** — результаты загрузки веток, README и релизов не применяются к другому выбранному проекту или релизу.
• **Блокировка интерфейса** — сетевые операции библиотеки и менеджера релизов перенесены в рабочие потоки; независимые элементы больше не блокируются вместе с публикацией.

#### 🔒 Безопасность

• **Защита релизов** — перед удалением файла проверяются репозиторий, тег, идентификатор и имя файла; перед удалением репозитория проверяется его фактическое полное имя.
• **Безопасный Markdown** — изолированный предпросмотр без исполнения скриптов и загрузки внешних изображений; проверка текста ChangeLog перед отправкой.
• **Локальный API и Preflight** — сохранены авторизация локальной сессии, проверка содержимого и истории Git, защита временного снимка и ограничения отмены внешних операций.
• **Чистый исходный архив** — без локальных данных, агентских настроек, старых сборок и истории Git.

#### 🧪 Проверка

• 324 автоматических теста пройдены, 1 пропущен; 9 из 9 тестов упаковки пройдены. Независимые QA и Security — PASS; ручная приёмка исправлений владельцем — PASS.
• Установщики требуют Python, Git и соответствующее графическое окружение. Нативная установка Windows отдельно не подтверждена; установщик Windows не подписан.

---

### 🇬🇧 English

#### ✨ New Features

• **Release manager** — create releases for existing repositories, import changelogs from `.md` and `.markdown` files, edit the text and preview Markdown.
• **Multiple release assets** — select multiple files, queue sequential uploads, remove queued files and delete uploaded assets with confirmation.
• **Branch selection** — load existing GitHub branches or enter a new branch manually.
• **README metadata** — automatically fill the description and technology stack from the local README.md without overwriting manual input.
• **Compact interface** — two-column workspace, fixed publish and preflight actions, independently scrollable results and logs. Unrelated controls remain available during publication.
• **Linux and Windows builds** — updated x86_64/x64 installers and a clean source archive, with SHA-256 checksums.

#### 🐛 Bug Fixes

• **GitHub API 422 — Reference already exists** — existing tags can be reused with explicit confirmation; existing releases are not automatically overwritten.
• **ChangeLog file picker not opening** — replaced the browser file input with a native pywebview dialog supporting UTF-8.
• **Light branch selector in dark mode** — selector styling follows the active theme.
• **Partial asset uploads** — remaining files stay in the queue; refresh the release asset list without selecting the files again. No automatic retries.
• **Stale responses** — branch, README and release responses are not applied to another selected project or release.
• **Interface blocking** — library and release network operations run in worker threads; unrelated controls are no longer disabled during publication.

#### 🔒 Security

• **Release protection** — verify the repository, tag, asset ID and filename before asset deletion; verify the actual full repository name before repository deletion.
• **Safe Markdown** — isolated preview without script execution or external images; changelog content is checked before submission.
• **Local API and preflight** — local session authentication, content and Git history scanning, snapshot safeguards and external-operation cancellation limits are preserved.
• **Clean source archive** — excludes local data, agent settings, old builds and Git history.

#### 🧪 Verification

• 324 automated tests passed, 1 skipped; 9 of 9 packaging tests passed. Independent QA and Security passed; owner manual acceptance of the fixes passed.
• Installers require Python, Git and the appropriate GUI runtime. Native Windows installation has not been independently verified; the Windows installer is unsigned.

---

## v0.5.1-beta — кандидат на обновление, 14 декабря 2026

### Добавлено

- Preflight: локальная проверка папки, Git, параметров репозитория и ветки до публикации.
- Сканирование файлов и достижимой истории Git на возможные секреты, конфиденциальные пути и размеры.
- Уникальные идентификаторы публикаций, явные состояния, атомарное ограничение параллельных задач и корректное восстановление интерфейса.
- Идентификаторы запросов для разрешения потерянного HTTP-ответа без повторной публикации.
- Раздельные установщики-кандидаты для Linux x86_64 и Windows x64, отдельное хранение данных установленной версии.

### Исправлено

- Обновление существующего репозитория требует отдельного разрешения; обычный push не переписывает историю.
- README и Git-операции выполняются во временном снимке, а не в исходном проекте.
- Закрыт обход сканирования истории через Git grafts; на POSIX усилено копирование с проверенными файловыми дескрипторами.
- Итоговая проверка включает всю достижимую историю отправляемого коммита.
- Отмена после начала необратимого изменения GitHub больше не выдаётся за успешную отмену.
- Устаревшие HTTP/WS-результаты и логи не изменяют состояние следующей задачи.
- GTK/WebKit: запуск без localStorage, корректный локальный Origin, нативный выбор папки, игнорирование устаревших путей другой ОС.
- Раздельные виртуальные окружения для запуска исходников на Windows и Linux.
- PF-FIX-PREFLIGHT-001: ускорена проверка блоков без обязательных признаков секретов, добавлены общий дедлайн сканирования и ограничение ожидания ответа в интерфейсе. Незавершённая проверка не разрешает публикацию.
- Устранены ложные совпадения на строке маршрута токена и тестовых значениях без отключения защитных правил; длинный список результатов прокручивается внутри панели.

### Безопасность

- Защищённый loopback API, контроль Host/Origin и случайный ключ локальной сессии.
- Очищенный предпросмотр Markdown в sandbox iframe.
- Повторная серверная проверка перед отправкой, безопасная обработка ссылок и диагностики.
- Установщики собираются по явному списку файлов без токенов, истории пользователя и старых сборок.
- Чистый ZIP исходников без прежней Git-истории и локальных агентских файлов; расширен .gitignore.

### Известные ограничения

- Ручная приёмка владельцем — PASS; независимая нативная установка и работа на Windows отдельно не подтверждены.
- Сканер секретов эвристический, не распаковывает архивы и не проверяет все внешние LFS-объекты.
- Windows fallback копирования сохраняет остаточное окно гонки.
- Публикация после неопределённого внешнего результата требует ручной проверки GitHub.
- Установщики требуют системный Python, Git, графическое окружение и доступ к индексу Python-пакетов.
