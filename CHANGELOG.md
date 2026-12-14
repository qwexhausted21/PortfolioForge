---

## v0.6.1-beta — Release Notes / Заметки к выпуску

---

### 🇷🇺 Русский

#### ✨ Новое

• **Обновлённое оформление** — отдельные панели данных проекта и публикации, нейтральная светлая и графитово-синяя тёмная темы, контрастные кнопки, состояния и поля ввода.
• **Меню релизов** — кнопка «Теги и релизы» переименована в «Релизы». Управление тегами, ChangeLog и файлами сохранено.

#### 🐛 Исправления багов

• **Сохранение ChangeLog** — исправлен вызов API PyGithub при редактировании описания существующего релиза. Название, тег и признаки черновика и предварительного выпуска сохраняются.
• **Ошибки сохранения** — добавлены понятные сообщения при отсутствии доступа, недоступном релизе или отклонённом запросе. Введённый Markdown остаётся в редакторе, если сохранение не подтверждено.

#### 🔒 Безопасность

• **Редактирование релиза** — проверяются фактическое имя репозитория и тег; операции с релизом сериализованы. Сканирование текста ChangeLog сохранено.
• **Подтверждение результата** — успех отображается только после подтверждения API. Неопределённая операция не повторяется автоматически.

#### ⚠️ Известные ограничения

• Не изменяйте метаданные одного релиза одновременно в нескольких клиентах: внешние запросы GitHub не образуют атомарную транзакцию.
• Установщик Windows не имеет цифровой подписи. Для установки необходимы Python, Git и соответствующее графическое окружение.

---

### 🇬🇧 English

#### ✨ New Features

• **Refreshed appearance** — separate project and publishing panels, neutral light and graphite-blue dark themes, high-contrast buttons, states and input fields.
• **Releases menu** — renamed the main «Tags and Releases» button to «Releases». Tag, changelog and asset management remains available.

#### 🐛 Bug Fixes

• **Changelog saving** — corrected the PyGithub API call for editing an existing release description. The release title, tag, draft and prerelease flags are preserved.
• **Save errors** — clearer messages for missing permissions, unavailable releases and rejected requests. Markdown remains in the editor when saving is not confirmed.

#### 🔒 Security

• **Release editing** — verifies the actual repository name and tag; release operations are serialized. Changelog content scanning is preserved.
• **Result confirmation** — success is displayed only after API confirmation. Uncertain mutations are not retried automatically.

#### ⚠️ Known Limitations

• Avoid editing the same release metadata concurrently in multiple clients: external GitHub requests do not form an atomic transaction.
• The Windows installer is unsigned. Installation requires Python, Git and the appropriate GUI runtime.

---
