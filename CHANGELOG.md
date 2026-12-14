---

## v0.7.0-beta — Release Notes / Заметки к выпуску

---

### 🇷🇺 Русский

#### ✨ Новое

• **Панель управления репозиторием** — статистика, открытые Issues, видимость, язык, основная ветка, последний коммит и релиз.
• **Настройки репозитория** — изменение описания, сайта, Topics и основной ветки с подтверждением.
• **Просмотр изменений** — сравнение итогового снимка с целевой веткой, Git Diff, размеры, статусы и выбор файлов перед публикацией.
• **Генератор ChangeLog** — локальный диапазон коммитов, категории изменений, двуязычный редактируемый черновик и перенос в релиз.
• **Шаблоны проектов** — README.md, .gitignore, LICENSE, CONTRIBUTING.md и CHANGELOG.md для Python, JavaScript/TypeScript, Rust и универсальных проектов.
• **Проверка обновлений** — сравнение версий, включая предварительные выпуски, заметки к выпуску и скачивание совместимого установщика по запросу.
• **Об авторе** — информация о разработчике qwexhausted, локальный аватар-заглушка и переход к профилю GitHub.

#### 🐛 Исправления багов

• **Устаревшие данные** — ответы предыдущих запросов обзора и генератора не заменяют текущий выбор.
• **Частичная запись** — отображаются подтверждённые созданные файлы и конфликты; для повторной операции нужен новый предпросмотр.
• **Неопределённые операции** — обновление настроек требует повторного чтения данных, если результат не подтверждён.

#### 🔒 Безопасность

• **Проверяемая публикация** — повторная проверка выбранного снимка и целевого SHA, блокировка небезопасного выбора и отдельное подтверждение отправки дополнительной истории.
• **Безопасные шаблоны** — создание только отсутствующих файлов в выбранной папке; явный выбор лицензии и проверка предпросмотра.
• **Локальный ChangeLog** — чтение Git без сетевых операций, ограничения диапазона, фильтрация возможных секретов и изолированный Markdown-предпросмотр.
• **Загрузка обновлений** — прямое HTTPS-подключение к официальному репозиторию без токена пользователя, проверка совместимости, размера и SHA-256; автоматический запуск отсутствует.

#### ⚠️ Известные ограничения

• Выборочная публикация доступна не для всех историй Git; текстовый Diff ограничен по объёму.
• ChangeLog использует только локальные коммиты и сохраняет исходный язык заголовков, автоматического перевода нет.
• Шаблоны и загрузка обновлений требуют поддержки безопасной записи файловой системой; при частичной записи шаблонов уже созданные файлы сохраняются.
• SHA-256 не заменяет цифровую подпись; установщик Windows не подписан. Для установки необходимы Python, Git и соответствующее графическое окружение.

---

### 🇬🇧 English

#### ✨ New Features

• **Repository dashboard** — statistics, open Issues, visibility, language, default branch, latest commit and release.
• **Repository settings** — edit description, homepage, Topics and default branch with confirmation.
• **Change review** — compare the final snapshot with the target branch, inspect Git Diff, sizes and statuses, and select files before publishing.
• **Changelog generator** — local commit range, change categories, editable bilingual draft and transfer to the release editor.
• **Project templates** — README.md, .gitignore, LICENSE, CONTRIBUTING.md and CHANGELOG.md for Python, JavaScript/TypeScript, Rust and universal projects.
• **Update checks** — compare versions including prereleases, view release notes and download a compatible installer on request.
• **About Author** — developer qwexhausted, a local placeholder avatar and a link to the GitHub profile.

#### 🐛 Bug Fixes

• **Stale data** — earlier dashboard and generator responses no longer replace the current selection.
• **Partial writes** — confirmed created files and conflicts are shown; a fresh preview is required before retrying.
• **Uncertain operations** — repository settings require a refresh if an update cannot be confirmed.

#### 🔒 Security

• **Reviewed publication** — recheck the selected snapshot and target SHA, reject unsafe selections and separately confirm additional history transfer.
• **Safe templates** — create only missing files in the selected folder; require explicit license selection and preview verification.
• **Local changelog** — read Git without network operations, bound the range, filter potential secrets and isolate the Markdown preview.
• **Update downloads** — direct HTTPS to the official repository without the user's token, compatibility, size and SHA-256 verification; no automatic execution.

#### ⚠️ Known Limitations

• Partial publishing is not available for every Git history; text diff size is limited.
• Changelog generation uses local commits only and preserves the original language of subjects; no automatic translation.
• Templates and update downloads require filesystem support for safe output; already created template files remain after a partial failure.
• SHA-256 is not a digital signature; the Windows installer is unsigned. Installation requires Python, Git and the appropriate GUI runtime.

---
