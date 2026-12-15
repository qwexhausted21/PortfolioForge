# ChangeLog / История изменений

## v0.9.0-beta — Release Notes / Заметки к выпуску

### 🇷🇺 Русский

#### ✨ Новое

- Отдельная страница настроек с выбором русского или английского языка, светлой или тёмной темы и информацией об авторе.
- Сохранение языка и темы между запусками.
- Добавление, переключение и удаление аккаунтов GitHub; отдельная библиотека и последняя папка каждого аккаунта.
- Встроенный просмотр репозиториев, веток, текстовых файлов, коммитов и релизов.
- Пошаговый мастер публикации с шестью экранами: проект, параметры, оформление, проверка, ход публикации и результат. Сведения об аккаунте, метаданные и журнал доступны в сворачиваемых разделах.
- Библиотека в единой дизайн-системе с поиском и переходом к встроенному просмотру.

#### 🐛 Исправления багов

- Кнопка просмотра изменений остаётся доступной при фильтрации навигации. Убраны дубли входов в выбор репозитория и проверку обновлений.
- В окне релизов автоматически определяется подтверждённое полное имя репозитория и загружаются теги; при неоднозначности доступен ручной ввод.
- Устаревшие ответы, черновики и подтверждения предыдущего аккаунта не используются после переключения.
- Компоновка адаптируется к размеру окна, язык интерфейса не изменяет пользовательские тексты.

#### 🔒 Безопасность

- Хранилище аккаунтов с правами владельца на Linux и DPAPI текущего пользователя на Windows. Перенос прежней библиотеки выполняется без удаления исходных данных после подтверждения личности аккаунта.
- Изоляция локального API, Git-транспорта управляемого аккаунта и подтверждений по контексту аккаунта.
- Выбор существующего репозитория привязан к точному owner/repo. Публикация в репозиторий другого владельца требует подтверждённого просмотра изменений.
- Просмотр файлов проверяет Git-объект и отображает содержимое как текст.

#### Известные ограничения

- Нативный Windows-установщик не подписан. Linux-хранилище токенов защищено правами доступа, но не шифруется.
- Удаление аккаунта не отзывает токен GitHub и не удаляет старые данные. Автоматический перенос недействительного прежнего токена не выполняется.
- Встроенный просмотр ограничен страницами списков, размером дерева и текстовыми файлами до 256 КиБ. Произвольный внешний HTML не исполняется.
- Сообщения внешних инструментов и пользовательское содержимое могут оставаться на исходном языке.

### 🇬🇧 English

#### ✨ New Features

- Dedicated Settings page for Russian or English, light or dark appearance, and author information.
- Language and appearance preferences persist between launches.
- Add, switch, and remove GitHub accounts, with a separate saved library and last folder for each account.
- Built-in repository browser for branches, text files, commits, and releases.
- A six-screen publication wizard: project, settings, documentation, review, progress, and result. Account details, metadata, and logs are available in collapsible sections.
- Unified library design with search and in-app repository browsing.

#### 🐛 Bug Fixes

- The change-review button remains accessible when filtering navigation. Duplicate repository-selection and update-check entry points are removed.
- Releases automatically resolve the confirmed full repository name and load tags, with manual entry when the target is ambiguous.
- Stale responses, drafts, and confirmations from the previous account are not reused after switching.
- Responsive layout and language switching preserve user content.

#### 🔒 Security

- Owner-only account storage on Linux and current-user DPAPI on Windows. Legacy library data is copied after account verification without deleting the original.
- Account-scoped local API, managed Git transport, and publication confirmations.
- Existing repository selection binds the exact owner/repo. Publishing to another owner's repository requires a confirmed change review.
- File previews verify the Git object and render its content as text.

#### Known Limitations

- The native Windows installer is unsigned. Linux token storage uses access permissions rather than encryption.
- Removing an account does not revoke its GitHub token or delete old data. Invalid legacy tokens are not migrated automatically.
- Repository browsing has list, tree, and 256 KiB UTF-8 file limits; arbitrary remote HTML is not executed.
- External tool diagnostics and user content may remain in their original language.
