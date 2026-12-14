(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const activate = (id, callback) => $(id).addEventListener("click", callback);
  const projectFields = ["projectName", "description", "techStack", "demoLink"];
  const publishBtn = $("publishBtn");
  const preflightBtn = $("preflightBtn");
  const preflightResult = $("preflightResult");
  const cancelBtn = $("cancelPublishBtn");
  const themeBtn = $("toggleThemeBtn");
  const projectButtons = [publishBtn, preflightBtn, $("selectFolderBtn"), $("toggleReadmeEditorBtn")];
  let folder = "";
  let readme = null;
  let libraryRequest = 0;
  let pendingPublishData = null;
  let publishedRepoFullName = null;
  let sessionSecret = null;
  let projectRevision = 0;
  let pendingPublishRevision = null;
  let pendingConflictJob = null;
  let tokenSaving = false;
  let localBusy = 0;
  let currentVersion = -1;
  let currentJob = null;
  let startAttempt = null;
  let startPending = false;
  let cancelRequest = null;
  let logsSocket = null;
  let branchRequest = 0;
  let branchLoading = false;
  let readmeRequest = 0;
  let importedMetadata = {};
  let selectedRepo = null;
  let releaseCreating = false;
  let releaseWriting = false;
  let releaseTarget = null;
  let libraryWriting = false;
  let overviewTarget = null;
  let overviewRequest = 0;
  let overviewData = null;
  let overviewLoading = false;
  let overviewWriting = false;
  let reviewRequired = false;
  let reviewReceipt = null;
  let reviewDraft = null;
  let reviewDraftRevision = null;
  let reviewRequest = 0;
  let reviewLoading = false;
  let reviewController = null;
  let reviewPage = 0;
  let reviewChosen = new Set();
  const markdownImports = new Set();
  let generator = null;
  let generatorRequest = 0;
  let templateState = null;
  let templateRequest = 0;
  let updateState = null;
  let updateRequest = 0;
  let authorOpening = false;
  let assetQueue = [];
  let assetQueueRevision = 0;
  let loadedAssetNames = new Set();
  let markdownGeneration = 0;
  const PREFLIGHT_TIMEOUT_MS = 60_000;
  const activeStates = new Set(["validating", "running", "cancelling", "committing"]);
  const terminalStates = new Set(["succeeded", "cancelled", "failed", "conflict", "uncertain"]);
  const isActive = job => !!job && activeStates.has(job.state);
  const isId = value => typeof value === "string" && /^[a-f0-9]{32}$/.test(value);
  const isOid = value => typeof value === "string" && /^(?:[a-f0-9]{40}|[a-f0-9]{64})$/.test(value);

  async function api(url, options) {
    if (!sessionSecret) throw new Error("Откройте интерфейс в окне PortfolioForge.");
    const target = new URL(url, `${window.location.origin}/`);
    if (target.origin !== window.location.origin) throw new Error("Недопустимый адрес API.");
    const headers = new Headers(options?.headers);
    headers.set("X-PortfolioForge-Session", sessionSecret);
    const response = await fetch(target, {
      ...options, headers, mode: "same-origin", credentials: "omit", redirect: "error",
      // WebKit serializes POST Origin as "null" under no-referrer.
      // Only local, same-origin API requests may send a referrer.
      referrerPolicy: "same-origin",
    });
    const data = await response.json();
    if (!response.ok) {
      const error = new Error(data.message || data.error || `Ошибка запроса (${response.status}).`);
      if (data.ok === false && isPreflightResult(data)) error.preflight = data;
      error.response = data;
      error.status = response.status;
      throw error;
    }
    return data;
  }

  const post = (url, body, options = {}) => api(url, {
    ...options,
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });

  function message(id, text, state = "info") {
    const element = $(id);
    element.hidden = !text;
    element.dataset.state = state;
    element.textContent = text;
  }

  function syncControls() {
    const active = isActive(currentJob);
    const ready = !!sessionSecret;
    const busy = !ready || localBusy > 0 || currentVersion < 0 || startPending || active;
    projectButtons.forEach(button => { button.disabled = busy; });
    publishBtn.disabled = busy || releaseCreating || releaseWriting || libraryWriting || overviewWriting;
    publishBtn.disabled ||= reviewRequired && !reviewReceipt;
    $("reviewChangesBtn").disabled = busy || reviewLoading || tokenSaving;
    const historyConfirmation = !!reviewDraft?.history_transfer && reviewChosen.size === reviewDraft.files.length;
    $("changesHistoryWarning").hidden = !historyConfirmation;
    if (!historyConfirmation) $("changesConfirmHistory").checked = false;
    $("changesUseBtn").disabled = reviewLoading || !reviewDraft || reviewDraftRevision !== projectRevision ||
      (!reviewChosen.size && !!reviewDraft?.files.length) || (historyConfirmation && !$("changesConfirmHistory").checked);
    $("changesAllBtn").disabled = $("changesNoneBtn").disabled = !reviewDraft?.partial_allowed || reviewLoading;
    $("loadBranchesBtn").disabled = !ready || branchLoading || startPending || active;
    $("openLibraryBtn").disabled = !ready;
    $("viewTagsBtn").disabled = !ready;
    const releaseBlocked = !ready || startPending || active || releaseCreating || releaseWriting || libraryWriting || overviewWriting;
    $("createReleaseBtn").disabled = releaseBlocked;
    $("addReleaseBtn").disabled = releaseBlocked;
    $("createReleaseConfirmBtn").disabled = releaseBlocked || markdownImports.has("createReleaseBody");
    const changelogReady = !!$("releaseChangelogEditor").dataset.tag;
    $("releaseChangelogSaveBtn").disabled = releaseBlocked || !changelogReady || markdownImports.has("releaseChangelogEditor");
    $("releaseChangelogEditor").readOnly = !changelogReady || releaseWriting;
    $("releaseChangelogFile").disabled = !changelogReady || releaseWriting || markdownImports.has("releaseChangelogEditor");
    $("createReleaseTag").disabled = releaseCreating;
    $("reuseReleaseTag").disabled = releaseCreating;
    $("createReleaseBody").readOnly = releaseCreating;
    $("createReleaseFile").disabled = releaseCreating || markdownImports.has("createReleaseBody");
    $("generateChangelogBtn").disabled = !ready || localBusy > 0;
    $("releaseGenerateChangelogBtn").disabled = !ready || localBusy > 0 || !changelogReady || releaseWriting || markdownImports.has("releaseChangelogEditor");
    $("createGenerateChangelogBtn").disabled = !ready || localBusy > 0 || releaseCreating || markdownImports.has("createReleaseBody");
    syncGenerator();
    $("templatesBtn").disabled = busy || releaseCreating || releaseWriting || libraryWriting || overviewWriting;
    syncTemplates();
    $("updatesBtn").disabled = !ready;
    $("aboutAuthorBtn").disabled = !ready;
    $("authorOpenBtn").disabled = !ready || authorOpening;
    syncUpdate();
    $("createReleaseCancelBtn").disabled = releaseCreating;
    const assetsBlocked = releaseBlocked || !$("releaseAssetsView").dataset.ready;
    $("releaseAssetUploadBtn").disabled = assetsBlocked || !assetQueue.length;
    $("releaseAssetFile").disabled = assetsBlocked;
    $("releaseAssetName").disabled = assetsBlocked || assetQueue.length !== 1;
    document.querySelectorAll("[data-asset-action]").forEach(button => { button.disabled = assetsBlocked; });
    document.querySelectorAll("[data-asset-queue-action]").forEach(button => { button.disabled = releaseWriting || releaseCreating; });
    $("releaseRefreshBtn").disabled = !ready || releaseWriting || releaseCreating;
    $("releaseRepoName").disabled = releaseWriting || releaseCreating;
    document.querySelectorAll("[data-project-dependent]").forEach(button => {
      button.disabled = busy;
    });
    document.querySelectorAll("[data-library-write]").forEach(button => {
      button.disabled = busy || libraryWriting || releaseCreating || releaseWriting || overviewWriting;
    });
    const editOverview = ready && overviewData?.can_edit === true && !overviewLoading && !overviewWriting;
    for (const id of ["overviewEditDescription", "overviewHomepage", "overviewTopics", "overviewDefaultBranch"]) {
      $(id).disabled = !editOverview;
    }
    $("overviewSaveBtn").disabled = !editOverview || busy || tokenSaving || libraryWriting || releaseWriting || releaseCreating;
    $("overviewRefreshBtn").disabled = !ready || overviewWriting || overviewLoading;
    cancelBtn.hidden = !active;
    cancelBtn.disabled = !active || !currentJob.cancellable || cancelRequest === currentJob.id;
    cancelBtn.textContent = currentJob?.state === "committing" ? "Отмена недоступна: операция на GitHub" :
      currentJob?.state === "cancelling" ? "Отмена запрошена…" : "Отменить публикацию";
    const publishing = active || startPending;
    $("publishSpinner").hidden = !publishing;
    $("progressSection").hidden = !publishing;
    publishBtn.querySelector("span").textContent = publishing ? "Публикуем…" : "Опубликовать на GitHub";
  }

  function working(busy) {
    localBusy = Math.max(0, localBusy + (busy ? 1 : -1));
    syncControls();
  }

  function showReadme(text, label) {
    readme = text;
    $("readmeState").textContent = label || "Сгенерируем из данных проекта";
    invalidatePreflight();
  }

  function progress(percent, label) {
    $("progressBar").value = percent;
    $("progressLabel").textContent = label;
  }

  function addLog(text, jobId) {
    const logs = $("logsContainer");
    const line = document.createElement("div");
    if (jobId) line.dataset.jobId = jobId;
    line.textContent = text;
    logs.append(line);
    if (logs.childElementCount > 200) logs.firstElementChild.remove();
    logs.scrollTop = logs.scrollHeight;
  }

  function validPublication(frame) {
    if (!frame || frame.type !== "publication" || !Number.isSafeInteger(frame.version) ||
        frame.version < 0) return false;
    const job = frame.job;
    if (job === null) return frame.version === 0;
    return job && frame.version > 0 && isId(job.id) &&
      (job.request_id === null || isId(job.request_id)) &&
      (activeStates.has(job.state) || terminalStates.has(job.state)) &&
      typeof job.message === "string" && typeof job.cancellable === "boolean" &&
      job.cancellable === ["validating", "running"].includes(job.state) &&
      Number.isInteger(job.percent) && job.percent >= 0 && job.percent <= 100 &&
      (job.expected_remote_oid === null || isOid(job.expected_remote_oid)) &&
      (job.url === null || typeof job.url === "string");
  }

  function clearConflict() {
    pendingPublishData = null;
    pendingPublishRevision = null;
    pendingConflictJob = null;
    if ($("pushConflictModal").open) $("pushConflictModal").close();
  }

  function clearPublished() {
    showRepoLink(null);
    publishedRepoFullName = null;
    $("createReleaseBtn").hidden = true;
    // The release dialog owns its own immutable target, not the current job.
  }

  function applyPublication(frame) {
    if (!validPublication(frame)) return false;
    if (frame.version <= currentVersion) return true;
    const job = frame.job;
    const newJob = job?.id !== currentJob?.id;
    currentVersion = frame.version;
    currentJob = job;
    if (job && startAttempt && job.request_id === startAttempt.requestId) {
      startPending = false;
      startAttempt.recovering = false;
    }
    if (newJob) {
      clearConflict();
      clearPublished();
      // The global journal may retain generic operations, but not a previous
      // publication's messages. Tagged replay/live frames are filtered too.
      $("logsContainer").querySelectorAll("[data-job-id]").forEach(line => line.remove());
    }
    if (job) {
      progress(job.percent, job.message);
      const state = job.state === "succeeded" ? "ok" :
        ["failed", "conflict", "uncertain"].includes(job.state) ? "error" : "info";
      message("publishMessage", job.message, state);
      if (job.state === "succeeded") {
        const url = githubUrl(job.url);
        showRepoLink(url);
        if (url) {
          publishedRepoFullName = new URL(url).pathname.slice(1);
          $("createReleaseBtn").hidden = false;
        }
      } else if (job.state === "conflict") {
        // Only the original form snapshot can authorize a force retry.
        if (startAttempt && job.request_id === startAttempt.requestId) {
          pendingPublishData = { ...startAttempt.data, expected_remote_oid: job.expected_remote_oid };
          pendingPublishRevision = startAttempt.revision;
          pendingConflictJob = job.id;
          $("pushConflictForceBtn").disabled =
            !!pendingPublishData.review || !pendingPublishData.update_if_exists || !isOid(job.expected_remote_oid);
          $("pushConflictMessage").textContent = job.message;
          if (!$("pushConflictModal").open) $("pushConflictModal").showModal();
        }
      }
    }
    syncControls();
    return true;
  }

  async function refreshPublication() {
    try {
      return applyPublication(await api("/publish/status"));
    } catch {
      return false;
    }
  }

  async function resolveSubmission(attempt) {
    if (startAttempt !== attempt || !attempt.recovering || attempt.resolving) return;
    attempt.resolving = true;
    try {
      // A status sample is NOT proof that a delayed POST was rejected.
      // Resolve atomically on the server: either it was accepted already, or
      // its request ID is fenced out permanently before allowing retry.
      const frame = await post("/publish/resolve", { request_id: attempt.requestId });
      if (!validPublication(frame) || frame.resolved_request_id !== attempt.requestId ||
          !["accepted", "discarded"].includes(frame.resolution)) return;
      applyPublication(frame);
      if (startAttempt !== attempt || !attempt.recovering) return;
      attempt.recovering = false;
      startPending = false;
      if (frame.resolution === "discarded" && !isActive(currentJob) &&
          currentVersion === attempt.baseVersion) {
        message("publishMessage", "Запрос не был принят сервером. Можно повторить публикацию.", "error");
      }
      syncControls();
    } catch { /* remain blocked until the server confirms the receipt */ }
    finally { attempt.resolving = false; }
  }

  function connectLogs() {
    const socket = new WebSocket(`ws://${location.host}/ws/logs`, ["portfolioforge.v1", sessionSecret]);
    logsSocket = socket;
    const status = $("wsStatus");
    socket.onopen = () => {
      if (logsSocket !== socket) return;
      status.dataset.state = "ok";
      status.lastElementChild.textContent = "Подключён";
      refreshPublication();
    };
    socket.onmessage = ({ data }) => {
      if (logsSocket !== socket) return;
      try {
        const frame = JSON.parse(data);
        if (frame.type === "log" && typeof frame.message === "string") {
          if (frame.job_id === undefined || (isId(frame.job_id) && frame.job_id === currentJob?.id)) {
            addLog(frame.message, frame.job_id);
          }
        } else applyPublication(frame);
      } catch { /* malformed frames have no effect */ }
    };
    socket.onclose = () => {
      if (logsSocket !== socket) return;
      logsSocket = null;
      status.dataset.state = "error";
      status.lastElementChild.textContent = "Переподключение…";
      refreshPublication();
      setTimeout(() => { if (!logsSocket) connectLogs(); }, 3000);
    };
  }

  function resetBranches() {
    branchRequest++;
    branchLoading = false;
    const select = $("existingBranches");
    select.replaceChildren(new Option("Выберите существующую ветку", ""));
    select.hidden = true;
    $("branchHint").textContent = "Введите новую ветку или загрузите существующие.";
    syncControls();
  }

  async function loadBranches() {
    if ($("loadBranchesBtn").disabled) return;
    const name = $("projectName").value.trim();
    if (!/^[A-Za-z0-9_.-]{1,100}$/.test(name)) {
      $("branchHint").textContent = "Сначала укажите корректное имя репозитория.";
      return;
    }
    resetBranches();
    const request = ++branchRequest;
    branchLoading = true;
    syncControls();
    $("branchHint").textContent = "Получаем ветки…";
    try {
      const { branches } = await api(`/repos/branches?name=${encodeURIComponent(name)}`);
      if (request !== branchRequest || name !== $("projectName").value.trim()) return;
      if (!Array.isArray(branches) || !branches.every(branch => typeof branch === "string")) {
        throw new Error("Некорректный список веток.");
      }
      const select = $("existingBranches");
      for (const branch of [...new Set(branches)]) {
        select.append(new Option(branch, branch));
      }
      select.hidden = branches.length === 0;
      $("branchHint").textContent = branches.length
        ? "Выберите ветку из списка или введите новую вручную."
        : "Существующие ветки не найдены. Можно ввести новую.";
    } catch (error) {
      if (request === branchRequest) $("branchHint").textContent = error.message;
    } finally {
      if (request === branchRequest) {
        branchLoading = false;
        syncControls();
      }
    }
  }

  async function loadProjectReadme(path) {
    const request = ++readmeRequest;
    const revision = projectRevision;
    const { content, metadata } = await post("/readme/load", { folder_path: path });
    if (request !== readmeRequest || folder !== path) return;
    // Explicit edits made during the request have priority over automatic import.
    if (revision !== projectRevision) return;
    if (typeof content === "string") showReadme(content, "Загружен из папки проекта");
    for (const [id, key] of [["description", "description"], ["techStack", "tech_stack"]]) {
      const input = $(id);
      if (input.value.trim() && input.value !== importedMetadata[id]) continue;
      const value = typeof metadata?.[key] === "string" ? metadata[key] : "";
      input.value = value;
      importedMetadata[id] = value;
    }
    invalidatePreflight();
  }

  async function selectFolder() {
    if ($("selectFolderBtn").disabled) return;
    working(true);
    message("publishMessage", "");
    try {
      const { path, repo_name, warning } = await post("/select-folder");
      if (!path || path === folder) return;
      folder = path;
      $("folderPath").textContent = path;
      invalidatePreflight();
      showReadme(null);
      selectedRepo = null;
      resetBranches();
      if (repo_name) {
        $("projectName").value = repo_name;
      }
      await loadProjectReadme(path);
      if (warning) message("publishMessage", warning, "info");
    } catch (error) {
      message("publishMessage", error.message, "error");
    } finally {
      working(false);
    }
  }

  function projectData() {
    const [project_name, description, tech_stack, demo_link] = projectFields.map((id) => $(id).value.trim());
    return { project_name, description, tech_stack, demo_link, branch: $("repoBranch").value.trim() || "main", private: $("publishForm").repoVisibility.value === "private" };
  }

  function validProject() {
    const name = $("projectName");
    name.value = name.value.trim();
    return name.reportValidity() && $("demoLink").reportValidity();
  }

  function basePublishData() {
    return {
      ...projectData(), folder_path: folder,
      update_if_exists: $("updateExisting").checked, readme_content: readme,
    };
  }

  function publishData() {
    return {...basePublishData(), ...(reviewReceipt ? {review: reviewReceipt} : {})};
  }

  function snapshotIsCurrent(data, revision) {
    const { force_push, expected_remote_oid, ...base } = data;
    return !tokenSaving && revision === projectRevision &&
      JSON.stringify(base) === JSON.stringify(publishData());
  }

  function preflightStatus(text, state = "info") {
    preflightResult.dataset.state = state;
    preflightResult.textContent = text;
  }

  function invalidatePreflight() {
    projectRevision++;
    reviewReceipt = null;
    if (reviewRequired) {
      reviewDraft = null;
      reviewDraftRevision = null;
      if ($("changesModal").open) {
        $("changesContent").hidden = true;
        message("changesResult", "Данные проекта изменились. Закройте окно и повторите просмотр.", "error");
      }
      message("reviewSummary", "Просмотр устарел. Откройте «Изменения» заново.");
      syncControls();
    }
    if (preflightResult.hasChildNodes()) {
      preflightStatus("Данные проекта изменились. Повторите проверку.");
    }
  }

  function isPreflightResult(data) {
    return data && typeof data.ok === "boolean" &&
      [data.errors, data.warnings].every(items =>
        Array.isArray(items) && items.every(item => typeof item === "string"));
  }

  function renderPreflight(data) {
    const allowed = data.ok && !data.errors.length;
    preflightStatus(allowed
      ? (data.warnings.length ? "Проверка пройдена с предупреждениями. Публикация разрешена." : "Проверка пройдена.")
      : "Проверка не пройдена. Публикация заблокирована.",
      allowed ? (data.warnings.length ? "warning" : "ok") : "error");
    for (const [items, label, type] of [
      [data.errors, "Ошибки", "errors"], [data.warnings, "Предупреждения", "warnings"],
    ]) {
      if (!items.length) continue;
      const group = document.createElement("div");
      group.className = `preflight-group preflight-${type}`;
      const title = document.createElement("strong");
      title.textContent = label;
      const list = document.createElement("ul");
      for (const item of items) {
        const li = document.createElement("li");
        li.textContent = item;
        list.append(li);
      }
      group.append(title, list);
      preflightResult.append(group);
    }
    return allowed;
  }

  async function runPreflight(data, revision) {
    if (!snapshotIsCurrent(data, revision)) {
      preflightStatus("Данные проекта изменились. Повторите проверку.");
      return false;
    }
    preflightStatus("Проверяем проект…");
    const controller = new AbortController();
    let timer;
    try {
      // Only a read-only preflight may be abandoned here. Never infer the
      // result of a publication or external GitHub operation from a timeout.
      const deadline = new Promise((_, reject) => {
        timer = setTimeout(() => {
          reject(new Error("Проверка не завершилась за 60 секунд. Публикация заблокирована. Повторите проверку или исключите ненужные файлы."));
          controller.abort();
        }, PREFLIGHT_TIMEOUT_MS);
      });
      const result = await Promise.race([
        post("/publish/preflight", data, { signal: controller.signal }), deadline,
      ]);
      if (!snapshotIsCurrent(data, revision)) {
        preflightStatus("Данные проекта изменились. Повторите проверку.");
        return false;
      }
      if (!isPreflightResult(result)) throw new Error("Некорректный ответ проверки проекта.");
      return renderPreflight(result);
    } catch (error) {
      if (!snapshotIsCurrent(data, revision)) {
        preflightStatus("Данные проекта изменились. Повторите проверку.");
      } else if (error.preflight) {
        renderPreflight(error.preflight);
      } else {
        preflightStatus(error.message, "error");
      }
      return false;
    } finally {
      clearTimeout(timer);
    }
  }

  async function checkProject() {
    if (preflightBtn.disabled) return;
    working(true);
    try {
      await runPreflight(publishData(), projectRevision);
    } finally {
      working(false);
    }
  }

  function showRepoLink(rawUrl) {
    const link = $("goToRepoBtn");
    const url = githubUrl(rawUrl);
    link.hidden = !url;
    if (url) link.href = url;
    else link.removeAttribute("href");
  }

  async function publish(event) {
    event.preventDefault();
    if (publishBtn.disabled) return;
    message("publishMessage", "");
    await publishChecked(publishData(), projectRevision);
  }

  function validReview(data) {
    return data && /^[a-f0-9]{64}$/.test(data.stamp) && /^[a-f0-9]{64}$/.test(data.proof) &&
      Number.isSafeInteger(data.expires) && typeof data.repository === "string" &&
      (data.target === null || isOid(data.target)) && typeof data.partial_allowed === "boolean" &&
      typeof data.history_transfer === "boolean" &&
      Array.isArray(data.files) && data.files.length <= 20000 &&
      new Set(data.files.map(file => file?.id)).size === data.files.length &&
      data.files.every(file => file && /^[a-f0-9]{64}$/.test(file.id) &&
        typeof file.path === "string" && ["added", "modified", "deleted"].includes(file.status) &&
        [file.old_size, file.new_size].every(size => size === null || Number.isSafeInteger(size) && size >= 0) &&
        typeof file.binary === "boolean" && (file.diff === null || typeof file.diff === "string"));
  }

  function renderReviewList() {
    if (!reviewDraft) return;
    const filter = $("changesSearch").value.toLowerCase();
    const filtered = reviewDraft.files.filter(file => file.path.toLowerCase().includes(filter));
    const pages = Math.max(1, Math.ceil(filtered.length / 100));
    reviewPage = Math.max(0, Math.min(reviewPage, pages - 1));
    const list = $("changesList");
    list.replaceChildren();
    for (const file of filtered.slice(reviewPage * 100, (reviewPage + 1) * 100)) {
      const row = document.createElement("div");
      row.className = "changes-row";
      const label = document.createElement("label");
      const check = document.createElement("input");
      check.type = "checkbox";
      check.checked = reviewChosen.has(file.id);
      check.disabled = !reviewDraft.partial_allowed;
      check.addEventListener("change", () => {
        if (check.checked) reviewChosen.add(file.id);
        else reviewChosen.delete(file.id);
        updateReviewCount();
      });
      const name = document.createElement("span");
      name.textContent = file.path;
      const meta = document.createElement("span");
      meta.className = "hint";
      const size = value => value === null ? "—" : value.toLocaleString("ru-RU") + " Б";
      meta.textContent = ({added: "Добавлен", modified: "Изменён", deleted: "Удалён"})[file.status] +
        " · " + size(file.old_size) + " → " + size(file.new_size) + (file.binary ? " · Бинарный" : "");
      name.append(meta);
      label.append(check, name);
      const diff = repoAction("Diff", () => {
        $("changesDiffTitle").textContent = "Git Diff — " + file.path;
        $("changesDiff").textContent = file.diff ?? (file.binary ? "Бинарный файл." : "Текстовый diff недоступен или ограничен.");
      });
      row.append(label, diff);
      list.append(row);
    }
    if (!filtered.length) list.textContent = reviewDraft.files.length ? "Нет совпадений." : "Нет изменений файлов.";
    $("changesPage").textContent = `${reviewPage + 1} / ${pages}`;
    $("changesPrevBtn").disabled = reviewPage === 0;
    $("changesNextBtn").disabled = reviewPage + 1 >= pages;
    updateReviewCount();
  }

  function updateReviewCount() {
    $("changesCount").textContent = `Выбрано: ${reviewChosen.size} из ${reviewDraft?.files.length || 0}`;
    syncControls();
  }

  async function openReview() {
    if ($("reviewChangesBtn").disabled || $("changesModal").open) return;
    reviewRequired = true;
    reviewReceipt = null;
    reviewDraft = null;
    reviewDraftRevision = null;
    reviewChosen = new Set();
    reviewPage = 0;
    const revision = ++projectRevision, request = ++reviewRequest;
    const data = basePublishData();
    const controller = new AbortController();
    reviewController = controller;
    reviewLoading = true;
    $("changesContent").hidden = true;
    $("changesSearch").value = "";
    $("changesConfirmHistory").checked = false;
    $("changesDiffTitle").textContent = "Git Diff";
    $("changesDiff").textContent = "Выберите файл для просмотра.";
    $("changesModal").showModal();
    message("reviewSummary", "Просмотр изменений не подтверждён.");
    message("changesResult", "Проверяем содержимое и сравниваем снимок…");
    syncControls();
    let timer;
    try {
      const deadline = new Promise((_, reject) => {
        timer = setTimeout(() => {
          controller.abort();
          reject(new Error("Просмотр не завершился. Закройте окно и повторите после завершения проверки."));
        }, 180000);
      });
      const result = await Promise.race([post("/publish/preview", data, {signal: controller.signal}), deadline]);
      if (request !== reviewRequest || revision !== projectRevision || !$("changesModal").open) return;
      if (!validReview(result)) throw new Error("Некорректный ответ просмотра изменений.");
      reviewDraft = result;
      reviewDraftRevision = revision;
      reviewChosen = new Set(result.files.map(file => file.id));
      $("changesTarget").textContent = result.repository + " · " + data.branch +
        (result.target ? " · База " + result.target.slice(0, 12) : " · Целевая ветка отсутствует");
      $("changesRestriction").textContent = result.partial_allowed
        ? "Можно выбрать файлы. Содержимое и целевая ревизия будут проверены повторно перед отправкой."
        : "Выбор отдельных файлов небезопасен для этой истории или слияния. Доступна отправка всех изменений.";
      $("changesContent").hidden = false;
      message("changesResult", "");
      renderReviewList();
    } catch (error) {
      if (request === reviewRequest && $("changesModal").open) message("changesResult", error.message, "error");
    } finally {
      clearTimeout(timer);
      if (request === reviewRequest) {
        reviewLoading = false;
        reviewController = null;
        syncControls();
      }
    }
  }

  $("changesModal").addEventListener("close", () => {
    if ($("changesModal").open) return;
    reviewRequest++;
    reviewController?.abort();
    reviewController = null;
    reviewLoading = false;
    reviewDraft = null;
    reviewDraftRevision = null;
    syncControls();
  });
  activate("reviewChangesBtn", openReview);
  $("changesSearch").addEventListener("input", () => { reviewPage = 0; renderReviewList(); });
  $("changesConfirmHistory").addEventListener("change", syncControls);
  activate("changesPrevBtn", () => { reviewPage--; renderReviewList(); });
  activate("changesNextBtn", () => { reviewPage++; renderReviewList(); });
  activate("changesAllBtn", () => {
    if (!reviewDraft?.partial_allowed) return;
    reviewChosen = new Set(reviewDraft.files.map(file => file.id));
    renderReviewList();
  });
  activate("changesNoneBtn", () => {
    if (!reviewDraft?.partial_allowed) return;
    reviewChosen.clear();
    renderReviewList();
  });
  activate("changesUseBtn", () => {
    if ($("changesUseBtn").disabled || !reviewDraft || ! $("changesModal").open) return;
    reviewReceipt = {stamp: reviewDraft.stamp, proof: reviewDraft.proof, expires: reviewDraft.expires,
                     selected: [...reviewChosen].sort(), confirm_history: $("changesConfirmHistory").checked};
    projectRevision++;
    preflightStatus("Выбор файлов изменён. Перед отправкой снимок проверяется повторно.");
    message("reviewSummary", `Подтверждено файлов: ${reviewChosen.size} из ${reviewDraft.files.length}.`, "ok");
    $("changesModal").close();
    syncControls();
  });
  activate("changesResetBtn", () => {
    if (!confirm("Отказаться от выборочной отправки? Будет использоваться обычная публикация всего проекта.")) return;
    reviewRequired = false;
    reviewReceipt = null;
    invalidatePreflight();
    message("reviewSummary", "");
    $("changesModal").close();
    syncControls();
  });

  async function publishChecked(data, revision) {
    if (publishBtn.disabled) return;
    let attempt;
    working(true);
    try {
      const passed = await runPreflight(data, revision);
      if (!passed || !snapshotIsCurrent(data, revision) || isActive(currentJob) || releaseCreating || releaseWriting || libraryWriting || overviewWriting) return;
      if (!validProject() || !folder) {
        if (!folder) {
          message("publishMessage", "Выберите папку с проектом.", "error");
          $("selectFolderBtn").focus();
        }
        return;
      }
      attempt = {
        requestId: Array.from(crypto.getRandomValues(new Uint8Array(16)),
          n => n.toString(16).padStart(2, "0")).join(""),
        data, revision, baseVersion: currentVersion, recovering: false,
      };
      startAttempt = attempt;
      startPending = true;
      clearConflict();
      clearPublished();
      progress(0, "Подготовка публикации…");
      message("publishMessage", "Запускаем публикацию…");
    } finally {
      working(false);
    }
    try {
      const frame = await post("/publish", { ...data, request_id: attempt.requestId });
      if (!applyPublication(frame)) throw new Error("Запуск не подтверждён сервером.");
      if (startAttempt === attempt) {
        startPending = false;
        syncControls();
      }
      // The response can predate execution of the worker.
      refreshPublication();
    } catch (error) {
      const valid = applyPublication(error.response);
      if (startAttempt !== attempt) return;
      if (error.status === 400 || valid) {
        startPending = false;
        if (currentVersion === attempt.baseVersion || currentJob?.request_id === attempt.requestId) {
          if (error.preflight && snapshotIsCurrent(data, revision)) renderPreflight(error.preflight);
          if (!valid || (currentVersion === attempt.baseVersion &&
              currentJob?.request_id !== attempt.requestId && !isActive(currentJob))) {
            message("publishMessage", error.message, "error");
          }
        }
        syncControls();
      } else if (currentJob?.request_id !== attempt.requestId) {
        attempt.recovering = true;
        await resolveSubmission(attempt);
      }
    }
  }

  cancelBtn.addEventListener("click", async () => {
    const id = currentJob?.id;
    if (!isActive(currentJob) || !currentJob.cancellable || cancelRequest === id) return;
    cancelRequest = id;
    syncControls();
    try {
      applyPublication(await post("/publish/cancel", { id }));
    } catch (error) {
      applyPublication(error.response);
      if (currentJob?.id === id) await refreshPublication();
    } finally {
      if (cancelRequest === id) cancelRequest = null;
      syncControls();
    }
  });

  async function generateReadme() {
    const editor = $("readmeEditor");
    const data = projectData();
    if (!data.project_name) {
      message("readmeResult", "Чтобы сгенерировать README, укажите название репозитория в форме проекта.");
      return;
    }
    const buttons = [$("generateReadmeBtn"), $("saveReadmeBtn")];
    buttons.forEach((button) => { button.disabled = true; });
    editor.readOnly = true;
    message("readmeResult", "Генерируем README…");
    try {
      const { content } = await post("/generate-readme", data);
      if ($("readmeModal").open) {
        editor.value = content;
        invalidatePreflight();
      }
      message("readmeResult", "");
    } catch (error) {
      message("readmeResult", error.message, "error");
    } finally {
      editor.readOnly = false;
      buttons.forEach((button) => { button.disabled = false; });
    }
  }

  function tokenStatus(ok, text) {
    $("tokenStatus").dataset.state = ok ? "ok" : "error";
    $("tokenStatusText").textContent = text;
  }

  async function checkToken() {
    try {
      const result = await post("/validate-token", { token: "" });
      tokenStatus(result.ok, result.ok ? "GitHub подключён" : "GitHub не подключён");
    } catch {
      tokenStatus(false, "Не удалось проверить GitHub");
    }
  }

  async function submitToken(save) {
    const token = $("tokenInput").value.trim();
    if (!token) {
      message("tokenResult", "Введите токен GitHub.", "error");
      return;
    }
    const controls = [$("tokenInput"), $("validateTokenBtn"), $("saveTokenBtn")];
    if (save) {
      tokenSaving = true;
      invalidatePreflight();
    }
    controls.forEach((control) => { control.disabled = true; });
    message("tokenResult", "Проверяем токен…");
    try {
      const action = save ? "save" : "validate";
      const data = await post(`/${action}-token`, { token });
      message("tokenResult", data.message, data.ok ? "ok" : "error");
      if (save && data.ok) {
        $("tokenInput").value = "";
        tokenStatus(true, "GitHub подключён");
        resetBranches();
      }
    } catch (error) {
      message("tokenResult", error.message, "error");
    } finally {
      if (save) {
        tokenSaving = false;
        invalidatePreflight();
      }
      controls.forEach((control) => { control.disabled = false; });
    }
  }

  function githubUrl(value) {
    try {
      const url = new URL(value);
      if (url.origin === "https://github.com" && !url.username && !url.password) return url.href;
    } catch { /* Invalid or absent URL. */ }
    return null;
  }

  function repoAction(label, callback) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "button";
    button.textContent = label;
    button.addEventListener("click", callback);
    return button;
  }

  function fillProject(repo) {
    if ($("selectFolderBtn").disabled) return;
    readmeRequest++;
    importedMetadata = {};
    selectedRepo = repo.full_name || null;
    $("projectName").value = repo.name || "";
    $("description").value = repo.description || "";
    $("techStack").value = "";
    $("demoLink").value = repo.homepage || "";
    $("publishForm").repoVisibility.value = repo.private ? "private" : "public";
    $("updateExisting").checked = false;
    folder = "";
    $("folderPath").textContent = "Папка не выбрана";
    resetBranches();
    showReadme(null);
    message("publishMessage", "");
    $("libraryDrawer").close();
    $("projectName").focus();
  }

  async function libraryWrite(operation) {
    if (localBusy || startPending || isActive(currentJob) || libraryWriting || releaseCreating || releaseWriting || overviewWriting) return;
    libraryWriting = true;
    syncControls();
    try { await operation(); }
    finally { libraryWriting = false; syncControls(); }
  }

  function canonicalRepo(repo) {
    const pattern = /^[A-Za-z0-9-]{1,39}\/[A-Za-z0-9_.-]{1,100}$/;
    if (pattern.test(repo.full_name || "")) return repo.full_name;
    const url = githubUrl(repo.url);
    const name = url ? new URL(url).pathname.replace(/^\/|\/$/g, "") : "";
    return pattern.test(name) ? name : "";
  }

  function renderRepos(repos, saved) {
    const list = $("libraryReposList");
    list.replaceChildren();
    if (!repos.length) {
      message("libraryResult", saved ? "Библиотека пуста. Добавьте репозиторий по ссылке." : "В аккаунте нет репозиториев.");
      return;
    }
    for (const repo of repos) {
      const canonical = canonicalRepo(repo);
      const name = canonical || repo.name;
      const item = document.createElement("article");
      const title = document.createElement("strong");
      const description = document.createElement("p");
      const actions = document.createElement("div");
      item.className = "repo-item";
      title.textContent = name;
      description.className = "hint";
      description.textContent = repo.description || "";
      actions.className = "repo-actions";
      const url = githubUrl(repo.url);
      if (url) {
        const link = document.createElement("a");
        link.className = "button";
        link.href = url;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        link.textContent = "Открыть на GitHub";
        actions.append(link);
      }
      const fill = repoAction("Заполнить форму", () => fillProject(repo));
      fill.dataset.projectDependent = "true";
      actions.append(fill);
      if (canonical) actions.append(repoAction("Обзор", () => openRepoOverview(canonical)));
      if (saved) {
        const removeLocal = repoAction("Удалить из библиотеки", () => libraryWrite(async () => {
          if (!confirm(`Удалить «${name}» из библиотеки?`)) return;
          try {
            await api(canonical ? `/repos?full_name=${encodeURIComponent(canonical)}` : `/repos/${encodeURIComponent(name)}`, { method: "DELETE" });
            await loadRepos(true);
          } catch (error) {
            message("libraryResult", error.message, "error");
          }
        }));
        removeLocal.dataset.libraryWrite = "true";
        actions.append(removeLocal);
        const removeRemote = repoAction("Удалить с GitHub", () => libraryWrite(async () => {
          if (!confirm(`Удалить репозиторий «${name}» с GitHub? Это действие нельзя отменить.`)) return;
          try {
            await api(`/repos?full_name=${encodeURIComponent(canonical)}&remote=true`, { method: "DELETE" });
            await loadRepos(true);
          } catch (error) {
            message("libraryResult", error.message, "error");
          }
        }));
        removeRemote.dataset.libraryWrite = "true";
        if (canonical) actions.append(removeRemote);
      }
      item.append(title, description, actions);
      list.append(item);
    }
    syncControls();
  }

  async function loadRepos(saved) {
    const request = ++libraryRequest;
    $("libraryReposList").replaceChildren();
    $("loadSavedReposBtn").setAttribute("aria-pressed", String(saved));
    $("loadUserReposBtn").setAttribute("aria-pressed", String(!saved));
    message("libraryResult", "Загружаем репозитории…");
    try {
      const result = await api(saved ? "/repos" : "/user-repos");
      if (request !== libraryRequest) return;
      message("libraryResult", "");
      renderRepos(saved ? result : result.repos, saved);
    } catch (error) {
      if (request === libraryRequest) message("libraryResult", error.message, "error");
    }
  }

  function renderRepoOverview(repo) {
    if (!repo || !Number.isSafeInteger(repo.id) || repo.id <= 0 ||
        typeof repo.full_name !== "string" || repo.full_name.toLowerCase() !== overviewTarget.toLowerCase() ||
        !repo.settings || !Array.isArray(repo.settings.topics)) {
      throw new Error("Некорректный ответ обзора.");
    }
    overviewData = repo;
    const settings = repo.settings;
    $("overviewRepoName").textContent = repo.full_name;
    $("overviewDescription").textContent = settings.description || "Описание не указано.";
    const stats = $("overviewStats");
    stats.replaceChildren();
    for (const [label, value] of [["Звёзды", repo.stars], ["Форки", repo.forks],
          ["Issues (поиск)", repo.open_issues], ["Размер, КиБ", repo.size_kib]]) {
      const card = document.createElement("div");
      card.className = "overview-stat";
      const number = document.createElement("strong"), caption = document.createElement("span");
      number.textContent = Number.isFinite(value) ? value.toLocaleString("ru-RU") : "—";
      caption.className = "hint";
      caption.textContent = label;
      card.append(number, caption);
      stats.append(card);
    }
    $("overviewVisibility").textContent = ({private: "Закрытый", public: "Публичный", internal: "Внутренний"})[repo.visibility] || "Не указана";
    $("overviewLanguage").textContent = repo.language || "Не указан";
    $("overviewBranch").textContent = settings.default_branch || "Нет ветки";
    $("overviewCommit").textContent = repo.commit
      ? [repo.commit.sha?.slice(0, 12), repo.commit.title, repo.commit.date].filter(Boolean).join(" · ")
      : "Нет данных о коммите";
    $("overviewRelease").textContent = repo.release
      ? [repo.release.tag, repo.release.title, repo.release.draft ? "Черновик" : repo.release.prerelease ? "Pre-release" : ""].filter(Boolean).join(" · ")
      : "Нет данных о релизе";
    $("overviewWarnings").textContent = Array.isArray(repo.warnings) ? repo.warnings.join("\n") : "";
    $("overviewPermission").textContent = repo.can_edit
      ? "Изменения сохраняются на GitHub после подтверждения."
      : "Настройки доступны только для просмотра.";
    $("overviewEditDescription").value = settings.description;
    $("overviewHomepage").value = settings.homepage;
    $("overviewTopics").value = settings.topics.join(", ");
    $("overviewDefaultBranch").value = settings.default_branch;
    $("overviewContent").hidden = false;
  }

  async function loadRepoOverview() {
    if (!overviewTarget || overviewWriting || !$("repoOverviewModal").open) return;
    const target = overviewTarget, request = ++overviewRequest;
    overviewLoading = true;
    overviewData = null;
    $("overviewContent").hidden = true;
    message("overviewResult", "Загружаем обзор…");
    syncControls();
    try {
      const result = await api(`/repos/overview?full_name=${encodeURIComponent(target)}`);
      if (request !== overviewRequest || target !== overviewTarget || !$("repoOverviewModal").open) return;
      renderRepoOverview(result.repo);
      message("overviewResult", "");
    } catch (error) {
      if (request === overviewRequest && $("repoOverviewModal").open) message("overviewResult", error.message, "error");
    } finally {
      if (request === overviewRequest) {
        overviewLoading = false;
        syncControls();
      }
    }
  }

  function openRepoOverview(target) {
    if (overviewWriting || $("repoOverviewModal").open) return;
    overviewTarget = target;
    $("overviewRepoName").textContent = target;
    $("overviewSettings").open = false;
    $("repoOverviewModal").showModal();
    loadRepoOverview();
  }

  $("repoOverviewModal").addEventListener("close", () => {
    if ($("repoOverviewModal").open) return;
    overviewRequest++;
    overviewTarget = null;
    overviewData = null;
    overviewLoading = false;
    syncControls();
  });
  activate("overviewRefreshBtn", loadRepoOverview);
  $("overviewSettingsForm").addEventListener("submit", async event => {
    event.preventDefault();
    if ($("overviewSaveBtn").disabled || !overviewData || !$("repoOverviewModal").open) return;
    const target = overviewTarget, prior = overviewData;
    const desired = {
      description: $("overviewEditDescription").value,
      homepage: $("overviewHomepage").value,
      topics: $("overviewTopics").value.split(",").map(value => value.trim()).filter(Boolean).sort(),
      default_branch: $("overviewDefaultBranch").value,
    };
    const changedBranch = desired.default_branch !== prior.settings.default_branch;
    if (!confirm(changedBranch
      ? `Сохранить настройки ${target} и сменить основную ветку с «${prior.settings.default_branch}» на «${desired.default_branch}»?`
      : `Сохранить настройки репозитория ${target}?`)) return;
    overviewWriting = true;
    invalidatePreflight();
    syncControls();
    message("overviewResult", "Сохраняем настройки…");
    try {
      const result = await post(`/repos/settings?full_name=${encodeURIComponent(target)}`, {
        repository_id: prior.id, expected: prior.settings, desired, confirm_default_branch: changedBranch,
      });
      if (result.ok !== true || !result.settings) throw new Error("Сохранение не подтверждено.");
      renderRepoOverview({...prior, settings: result.settings, commit: changedBranch ? null : prior.commit});
      message("overviewResult", "Настройки сохранены. Обновите обзор для актуальной статистики.", "ok");
    } catch (error) {
      // The write may have partially succeeded; require a fresh baseline.
      overviewData = null;
      message("overviewResult", error.message + " Обновите обзор перед повтором.", "error");
    } finally {
      overviewWriting = false;
      invalidatePreflight();
      syncControls();
    }
  });

  function closeDialog(dialog) {
    if (dialog.id === "templatesModal" && templateState?.saving) return;
    if (dialog.id === "updatesModal" && updateState?.downloading) return;
    if (dialog.id === "repoOverviewModal" && overviewWriting) return;
    if (dialog.id === "createReleaseModal" && releaseCreating) return;
    if (dialog.id === "releaseModal" && (releaseWriting || releaseCreating)) return;
    dialog.close();
  }
  document.querySelectorAll("dialog").forEach((dialog) => {
    dialog.querySelectorAll("[data-close]").forEach(button => button.addEventListener("click", () => closeDialog(dialog)));
    dialog.addEventListener("click", (event) => { if (event.target === dialog) closeDialog(dialog); });
    dialog.addEventListener("cancel", event => {
      if (dialog.id === "templatesModal" && templateState?.saving) event.preventDefault();
      if (dialog.id === "updatesModal" && updateState?.downloading) event.preventDefault();
      if (dialog.id === "repoOverviewModal" && overviewWriting) event.preventDefault();
      if ((dialog.id === "createReleaseModal" && releaseCreating) ||
          (dialog.id === "releaseModal" && (releaseCreating || releaseWriting))) event.preventDefault();
    });
  });

  const readmePurifier = window.DOMPurify?.(window);
  const readmeMarkdown = window.marked && new window.marked.Marked({
    gfm: true,
    renderer: { checkbox: ({ checked }) => checked ? "☑ " : "☐ " },
  });
  readmePurifier?.addHook("uponSanitizeAttribute", (element, attribute) => {
    if (attribute.attrName !== "src") return;
    attribute.keepAttr = false;
    if (element.nodeName !== "IMG") return;
    try {
      const url = new URL(attribute.attrValue);
      if (!["https:", "http:"].includes(url.protocol) || url.username || url.password) return;
      attribute.attrValue = url.href;
      attribute.keepAttr = true;
    } catch {
      // Без абсолютного HTTP(S) URL изображение не загружается.
    }
  });

  function renderPreview(text, frameId = "readmePreviewContent", allowImages = true) {
    const frame = $(frameId);
    const content = document.createElement("main");
    try {
      if (!readmePurifier?.isSupported || !readmeMarkdown) throw new Error("Preview unavailable");
      content.append(readmePurifier.sanitize(readmeMarkdown.parse(text || ""), {
        ALLOWED_TAGS: [
          "h1", "h2", "h3", "h4", "h5", "h6", "p", "br", "hr", "b", "strong", "i", "em",
          "s", "del", "u", "mark", "sub", "sup", "blockquote", "pre", "code", "kbd", "ul",
          "ol", "li", "table", "thead", "tbody", "tfoot", "tr", "th", "td", "a", ...(allowImages ? ["img"] : []),
          "details", "summary", "span", "div",
        ],
        // href/target намеренно отсутствуют: ссылки в предпросмотре не навигируют.
        ALLOWED_ATTR: ["src", "alt", "title", "class", "align", "width", "height", "start", "open"],
        ALLOW_DATA_ATTR: false,
        ALLOW_ARIA_ATTR: false,
        SANITIZE_NAMED_PROPS: true,
        RETURN_DOM_FRAGMENT: true,
      }));
    } catch {
      content.textContent = "Не удалось безопасно отобразить предпросмотр.";
    }
    const theme = document.documentElement.dataset.theme === "dark" ? "dark" : "light";
    const head = $("readmePreviewHead").innerHTML; // статический шаблон, не содержимое README
    frame.srcdoc = `<!doctype html><html lang="ru" data-theme="${theme}"><head>${head}</head><body>${content.outerHTML}</body></html>`;
  }

  function switchReadmeTab(tab) {
    const isEdit = tab === "edit";
    $("tabEdit").classList.toggle("active", isEdit);
    $("tabPreview").classList.toggle("active", !isEdit);
    $("readmeEditView").hidden = !isEdit;
    $("readmePreviewView").hidden = isEdit;
    if (!isEdit) renderPreview($("readmeEditor").value);
  }

  $("tabEdit").addEventListener("click", () => switchReadmeTab("edit"));
  $("tabPreview").addEventListener("click", () => switchReadmeTab("preview"));

  $("readmeEditor").addEventListener("input", () => {
    invalidatePreflight();
    if ($("tabPreview").classList.contains("active")) renderPreview($("readmeEditor").value);
  });

  activate("selectFolderBtn", selectFolder);
  activate("preflightBtn", checkProject);
  activate("loadBranchesBtn", loadBranches);
  $("existingBranches").addEventListener("change", () => {
    const value = $("existingBranches").value;
    if (value) {
      $("repoBranch").value = value;
      invalidatePreflight();
    }
  });
  $("projectName").addEventListener("input", () => { selectedRepo = null; resetBranches(); });
  for (const id of ["description", "techStack"]) {
    $(id).addEventListener("input", () => { delete importedMetadata[id]; });
  }
  $("publishForm").addEventListener("input", invalidatePreflight);
  $("publishForm").addEventListener("change", invalidatePreflight);
  $("publishForm").addEventListener("submit", publish);
  activate("clearLogsBtn", () => $("logsContainer").replaceChildren());
  activate("toggleReadmeEditorBtn", () => {
    $("readmeEditor").value = readme ?? "";
    message("readmeResult", "");
    $("readmeModal").showModal();
    $("readmeEditor").focus();
    switchReadmeTab("edit");
    if (readme === null && !$("generateReadmeBtn").disabled) generateReadme();
  });
  activate("generateReadmeBtn", generateReadme);
  activate("saveReadmeBtn", () => {
    showReadme($("readmeEditor").value, "Сохранён в редакторе");
    $("readmeModal").close();
  });
  activate("openTokenModalBtn", () => {
    message("tokenResult", "");
    $("tokenModal").showModal();
    $("tokenInput").focus();
  });
  $("tokenModal").addEventListener("close", () => { $("tokenInput").value = ""; });
  $("tokenInput").addEventListener("input", invalidatePreflight);
  activate("validateTokenBtn", () => submitToken(false));
  activate("saveTokenBtn", () => submitToken(true));
  activate("openLibraryBtn", () => {
    $("libraryDrawer").showModal();
    loadRepos(true);
  });
  activate("loadSavedReposBtn", () => loadRepos(true));
  activate("loadUserReposBtn", () => loadRepos(false));
  $("manualAddForm").addEventListener("submit", async (event) => {
    event.preventDefault();
    const input = $("manualRepoUrl");
    await libraryWrite(async () => {
      try {
        await post("/repos/manual", { url: input.value.trim() });
        input.value = "";
        await loadRepos(true);
      } catch (error) {
        message("libraryResult", error.message, "error");
      }
    });
  });

  async function restoreLastFolder() {
    working(true);
    try {
      const { folder: saved } = await api("/last-folder");
      if (saved) {
        folder = saved;
        $("folderPath").textContent = saved;
        if (!$("projectName").value) {
          const basename = saved.split(/[\\/]/).filter(Boolean).pop();
          if (basename && /^[A-Za-z0-9_.-]{1,100}$/.test(basename)) $("projectName").value = basename;
        }
        invalidatePreflight();
        await loadProjectReadme(saved);
      }
    } catch {
      // Игнорируем — папка будет выбрана вручную
    } finally {
      working(false);
    }
  }

  let currentReleaseRepo = "";
  let currentReleaseTag = "";
  let releaseReadRequest = 0;
  let releaseTagsRequest = 0;

  function resetReleaseSelection() {
    releaseReadRequest++;
    markdownGeneration++;
    currentReleaseTag = "";
    const editor = $("releaseChangelogEditor");
    delete editor.dataset.tag;
    delete editor.dataset.repo;
    editor.value = "";
    markdownImports.delete("releaseChangelogEditor");
    $("releaseChangelogPreview").hidden = true;
    $("releaseChangelogPreviewBtn").setAttribute("aria-pressed", "false");
    editor.hidden = false;
    $("releaseAssetsList").replaceChildren();
    delete $("releaseAssetsView").dataset.ready;
    $("releaseAssetFile").value = "";
    $("releaseAssetName").value = "";
    assetQueue = [];
    loadedAssetNames = new Set();
    assetQueueRevision++;
    renderAssetQueue();
    message("releaseChangelogResult", "");
    message("releaseAssetsResult", "");
    syncControls();
  }

  async function openReleaseModal(repoName) {
    if (releaseWriting || releaseCreating || $("releaseModal").open) return;
    // Заполняем поле полного имени репозитория
    $("releaseRepoName").value = repoName;
    currentReleaseRepo = repoName;
    resetReleaseSelection();
    $("releaseRepoInfo").hidden = true;
    $("releaseTagsList").replaceChildren();
    $("releaseAssetsList").replaceChildren();
    $("releaseChangelogEditor").value = "";
    $("releaseTagsView").hidden = false;
    $("releaseChangelogView").hidden = true;
    $("releaseAssetsView").hidden = true;
    $("releaseTabTags").classList.add("active");
    $("releaseTabChangelog").classList.remove("active");
    $("releaseTabAssets").classList.remove("active");
    $("releaseModal").showModal();
    await loadReleaseTags();
  }

  async function loadReleaseTags() {
    const list = $("releaseTagsList");
    const repo = currentReleaseRepo;
    const request = ++releaseTagsRequest;
    list.replaceChildren();
    if (!/^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/.test(repo)) {
      message("releaseTagsResult", "Укажите полное имя репозитория (owner/repo).");
      return;
    }
    message("releaseTagsResult", "Загружаем теги…");
    try {
      const { tags, error } = await api(`/repos/tags?full_name=${encodeURIComponent(repo)}`);
      if (request !== releaseTagsRequest || repo !== currentReleaseRepo) return;
      if (error) {
        message("releaseTagsResult", error, "error");
        return;
      }
      message("releaseTagsResult", "");
      if (!tags.length) {
        list.textContent = "Тегов пока нет. Нажмите «Добавить релиз».";
        return;
      }
      for (const t of tags) {
        const item = document.createElement("div");
        item.className = "release-tag-item";
        const nameEl = document.createElement("div");
        nameEl.className = "tag-name";
        nameEl.textContent = t.name;
        const shaEl = document.createElement("div");
        shaEl.className = "tag-sha";
        shaEl.textContent = t.sha ? `Commit: ${t.sha.substring(0, 7)}` : "";
        const actions = document.createElement("div");
        actions.className = "tag-actions";
        actions.append(releaseTagAction("ChangeLog", () => openReleaseChangelog(t.name)));
        actions.append(releaseTagAction("Файлы", () => openReleaseAssets(t.name)));
        actions.append(releaseTagAction("Создать релиз на теге", () => openCreateReleaseModal(repo, t.name)));
        item.append(nameEl, shaEl, actions);
        list.append(item);
      }
    } catch (error) {
      if (request === releaseTagsRequest) message("releaseTagsResult", error.message, "error");
    }
  }

  async function openReleaseChangelog(tag) {
    if (releaseWriting || releaseCreating) return;
    resetReleaseSelection();
    currentReleaseTag = tag;
    const repo = currentReleaseRepo;
    const request = ++releaseReadRequest;
    $("releaseTagsView").hidden = true;
    $("releaseChangelogView").hidden = false;
    $("releaseAssetsView").hidden = true;
    $("releaseTabTags").classList.remove("active");
    $("releaseTabChangelog").classList.add("active");
    $("releaseTabAssets").classList.remove("active");
    try {
      const { release, error } = await api(`/repos/releases/${encodeURIComponent(tag)}?full_name=${encodeURIComponent(repo)}`);
      if (request !== releaseReadRequest || repo !== currentReleaseRepo || tag !== currentReleaseTag) return;
      if (error) {
        message("releaseChangelogResult", error, "error");
        $("releaseChangelogEditor").value = "";
        return;
      }
      $("releaseChangelogEditor").value = release.body || "";
      $("releaseChangelogResult").hidden = true;
      $("releaseChangelogEditor").dataset.tag = tag;
      $("releaseChangelogEditor").dataset.repo = repo;
    } catch (error) {
      if (request === releaseReadRequest) message("releaseChangelogResult", error.message, "error");
    } finally {
      syncControls();
    }
  }

  async function openReleaseAssets(tag) {
    if (releaseWriting || releaseCreating) return;
    resetReleaseSelection();
    currentReleaseTag = tag;
    $("releaseTagsView").hidden = true;
    $("releaseChangelogView").hidden = true;
    $("releaseAssetsView").hidden = false;
    $("releaseTabTags").classList.remove("active");
    $("releaseTabChangelog").classList.remove("active");
    $("releaseTabAssets").classList.add("active");
    await loadReleaseAssets(tag);
  }

  async function loadReleaseAssets(tag) {
    const repo = currentReleaseRepo;
    const request = ++releaseReadRequest;
    const list = $("releaseAssetsList");
    delete $("releaseAssetsView").dataset.ready;
    loadedAssetNames = new Set();
    syncControls();
    list.replaceChildren();
    if (!tag) {
      list.textContent = "Сначала выберите тег из списка выше.";
      return false;
    }
    try {
      const { release, error } = await api(`/repos/releases/${encodeURIComponent(tag)}?full_name=${encodeURIComponent(repo)}`);
      if (request !== releaseReadRequest || repo !== currentReleaseRepo || tag !== currentReleaseTag) return false;
      if (error) {
        message("releaseAssetsResult", error, "error");
        return false;
      }
      const assets = release.assets || [];
      loadedAssetNames = new Set(assets.map(asset => asset.name));
      $("releaseAssetsView").dataset.ready = "true";
      if (!assets.length) {
        list.textContent = "Файлов пока нет. Загрузите первый.";
        return true;
      }
      for (const a of assets) {
        const item = document.createElement("div");
        item.className = "release-asset-item";
        const info = document.createElement("div");
        const nameEl = document.createElement("div");
        nameEl.className = "asset-name";
        nameEl.textContent = a.name;
        const sizeEl = document.createElement("div");
        sizeEl.className = "asset-size";
        sizeEl.textContent = a.size ? `${(a.size / 1024).toFixed(1)} KB` : "";
        info.append(nameEl, sizeEl);
        item.append(info);
        const url = githubUrl(a.url);
        if (url) {
          const link = document.createElement("a");
          link.href = url;
          link.textContent = "Скачать";
          link.target = "_blank";
          link.rel = "noopener noreferrer";
          item.append(link);
        }
        if (Number.isSafeInteger(a.id) && a.id > 0) {
          const remove = releaseTagAction("Удалить", () => deleteReleaseAsset(repo, tag, a));
          remove.classList.add("asset-delete");
          remove.dataset.assetAction = "true";
          item.append(remove);
        }
        list.append(item);
      }
      return true;
    } catch (error) {
      if (request === releaseReadRequest) {
        delete $("releaseAssetsView").dataset.ready;
        message("releaseAssetsResult", error.message + " Нажмите «Обновить», очередь сохранена.", "error");
      }
      return false;
    } finally {
      syncControls();
    }
  }

  async function saveReleaseChangelog() {
    const editor = $("releaseChangelogEditor");
    const tag = editor.dataset.tag;
    const repo = editor.dataset.repo;
    if (!tag || repo !== currentReleaseRepo || tag !== currentReleaseTag || $("releaseChangelogSaveBtn").disabled) return;
    const btn = $("releaseChangelogSaveBtn");
    const original = btn.textContent;
    releaseWriting = true;
    syncControls();
    btn.textContent = "Сохраняем…";
    try {
      const result = await api(`/repos/releases/${encodeURIComponent(tag)}/body?full_name=${encodeURIComponent(repo)}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ body: editor.value }),
      });
      if (result.ok !== true) throw new Error("Сохранение ChangeLog не подтверждено. Проверьте релиз.");
      message("releaseChangelogResult", "ChangeLog сохранён.", "ok");
    } catch (error) {
      message("releaseChangelogResult", error.message, "error");
    } finally {
      releaseWriting = false;
      syncControls();
      btn.textContent = original;
    }
  }

  function renderAssetQueue() {
    const list = $("releaseAssetQueue");
    list.replaceChildren();
    for (const file of assetQueue) {
      const row = document.createElement("div");
      row.className = "asset-queue-row";
      const label = document.createElement("span");
      label.textContent = `${file.name} · ${(file.size / 1024).toFixed(1)} КиБ`;
      const remove = releaseTagAction("Убрать", () => {
        if (releaseWriting) return;
        assetQueue = assetQueue.filter(item => item !== file);
        assetQueueRevision++;
        $("releaseAssetName").value = "";
        renderAssetQueue();
        syncControls();
      });
      remove.dataset.assetQueueAction = "true";
      row.append(label, remove);
      list.append(row);
    }
  }

  $("releaseAssetFile").addEventListener("change", () => {
    const input = $("releaseAssetFile");
    if (input.disabled) return;
    for (const file of Array.from(input.files || [])) {
      if (!assetQueue.some(item => item.name === file.name && item.size === file.size && item.lastModified === file.lastModified)) {
        assetQueue.push(file);
      }
    }
    input.value = "";
    assetQueueRevision++;
    if (assetQueue.length !== 1) $("releaseAssetName").value = "";
    renderAssetQueue();
    syncControls();
  });

  async function uploadReleaseAsset() {
    if ($("releaseAssetUploadBtn").disabled || !currentReleaseTag) return;
    const files = [...assetQueue];
    const customName = files.length === 1 ? $("releaseAssetName").value.trim() : "";
    const names = files.map(file => customName || file.name);
    if (new Set(names).size !== names.length) {
      message("releaseAssetsResult", "В очереди есть одинаковые имена файлов. Уберите дубликаты.", "error");
      return;
    }
    if (names.some(name => loadedAssetNames.has(name))) {
      message("releaseAssetsResult", "Файл с таким именем уже есть в релизе. Уберите его из очереди или задайте другое имя.", "error");
      return;
    }
    const btn = $("releaseAssetUploadBtn");
    const repo = currentReleaseRepo, tag = currentReleaseTag;
    const revision = assetQueueRevision;
    let completed = 0;
    releaseWriting = true;
    syncControls();
    try {
      for (const file of files) {
        btn.textContent = `Загрузка ${completed + 1}/${files.length}…`;
        const form = new FormData();
        form.append("file", file);
        if (customName) form.append("asset_name", customName);
        const result = await api(`/repos/releases/${encodeURIComponent(tag)}/assets?full_name=${encodeURIComponent(repo)}`, {
          method: "POST", body: form,
        });
        if (result.ok !== true) throw new Error("Загрузка не подтверждена.");
        completed++;
        if (revision === assetQueueRevision) {
          assetQueue = assetQueue.filter(item => item !== file);
          renderAssetQueue();
          syncControls();
        }
      }
      $("releaseAssetName").value = "";
      const refreshed = await loadReleaseAssets(tag);
      message("releaseAssetsResult", `Загружено файлов: ${completed} из ${files.length}.` +
        (refreshed ? "" : " Список не обновлён. Нажмите «Обновить»."), refreshed ? "ok" : "error");
    } catch (error) {
      // Stop on uncertainty. Do not retry or overwrite an asset automatically.
      const refreshed = await loadReleaseAssets(tag);
      message("releaseAssetsResult", `Подтверждено: ${completed} из ${files.length}. ${error.message} Проверьте список файлов перед повтором.` +
        (refreshed ? "" : " Нажмите «Обновить», очередь сохранена."), "error");
    } finally {
      releaseWriting = false;
      syncControls();
      btn.textContent = "Загрузить файлы";
    }
  }

  async function deleteReleaseAsset(repo, tag, asset) {
    if (releaseWriting || releaseCreating || libraryWriting || startPending || isActive(currentJob) ||
        repo !== currentReleaseRepo || tag !== currentReleaseTag || !$("releaseAssetsView").dataset.ready) return;
    if (!confirm(`Удалить файл «${asset.name}» из релиза ${tag} репозитория ${repo}? Действие необратимо.`)) return;
    releaseWriting = true;
    syncControls();
    try {
      const query = new URLSearchParams({full_name: repo, name: asset.name});
      const result = await api(`/repos/releases/${encodeURIComponent(tag)}/assets/${asset.id}?${query}`, {method: "DELETE"});
      if (result.ok !== true) throw new Error("Удаление не подтверждено.");
      const refreshed = await loadReleaseAssets(tag);
      message("releaseAssetsResult", refreshed ? "Файл удалён." : "Файл удалён. Список не обновлён, нажмите «Обновить».", refreshed ? "ok" : "error");
    } catch (error) {
      await loadReleaseAssets(tag);
      message("releaseAssetsResult", error.message, "error");
    } finally {
      releaseWriting = false;
      syncControls();
    }
  }

  function releaseTagAction(label, callback) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "button";
    btn.textContent = label;
    btn.addEventListener("click", callback);
    return btn;
  }

  function switchReleaseTab(tab) {
    $("releaseTagsView").hidden = tab !== "tags";
    $("releaseChangelogView").hidden = tab !== "changelog";
    $("releaseAssetsView").hidden = tab !== "assets";
    $("releaseTabTags").classList.toggle("active", tab === "tags");
    $("releaseTabChangelog").classList.toggle("active", tab === "changelog");
    $("releaseTabAssets").classList.toggle("active", tab === "assets");
  }

  async function resolvePushConflict(action) {
    $("pushConflictModal").close();
    if (!pendingPublishData || pendingConflictJob !== currentJob?.id ||
        currentJob.state !== "conflict") return;
    const { expected_remote_oid, ...data } = pendingPublishData;
    const revision = pendingPublishRevision;
    clearConflict();
    if (action === "force") {
      if (data.review || !data.update_if_exists || !isOid(expected_remote_oid)) return;
      await publishChecked({ ...data, force_push: true, expected_remote_oid }, revision);
    } else if (action === "merge") {
      message("publishMessage", "Объедините изменения с целевой веткой вручную, затем повторите публикацию.", "info");
    }
  }

  function openCreateReleaseModal(repo = publishedRepoFullName, existingTag = "") {
    if (releaseCreating || releaseWriting || libraryWriting || startPending || isActive(currentJob) || $("createReleaseModal").open) return;
    if (!repo || !/^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/.test(repo)) {
      message("releaseTagsResult", "Укажите полное имя репозитория.", "error");
      return;
    }
    releaseTarget = repo;
    $("createReleaseTarget").textContent = repo;
    $("createReleaseTag").value = existingTag;
    $("createReleaseBody").value = "";
    $("reuseReleaseTag").checked = !!existingTag;
    markdownGeneration++;
    markdownImports.delete("createReleaseBody");
    $("createReleasePreview").hidden = true;
    $("createReleasePreviewBtn").setAttribute("aria-pressed", "false");
    $("createReleaseBody").hidden = false;
    $("createReleaseResult").hidden = true;
    $("createReleaseModal").showModal();
    syncControls();
  }

  async function confirmCreateRelease() {
    if ($("createReleaseConfirmBtn").disabled || !releaseTarget || !$("createReleaseModal").open) return;
    const tag = $("createReleaseTag").value.trim();
    const body = $("createReleaseBody").value.trim();
    if (!tag || !$("createReleaseTag").reportValidity()) {
      message("createReleaseResult", "Укажите имя тега.", "error");
      return;
    }
    const btn = $("createReleaseConfirmBtn");
    const repo = releaseTarget;
    const reuse = $("reuseReleaseTag").checked;
    releaseCreating = true;
    syncControls();
    btn.textContent = "Создаём…";
    try {
      const result = await post(`/repos/releases/${encodeURIComponent(tag)}?full_name=${encodeURIComponent(repo)}`, { tag_name: tag, body, use_existing_tag: reuse });
      if (result.ok !== true) throw new Error("Создание релиза не подтверждено.");
      $("createReleaseModal").close();
      if ($("releaseModal").open && currentReleaseRepo === repo) {
        switchReleaseTab("tags");
        await loadReleaseTags();
        message("releaseTagsResult", `Релиз ${tag} создан.`, "ok");
      } else {
        message("publishMessage", `Релиз ${tag} создан в ${repo}.`, "ok");
      }
    } catch (error) {
      message("createReleaseResult", error.message, "error");
    } finally {
      releaseCreating = false;
      syncControls();
      btn.textContent = "Создать релиз";
    }
  }

  function setupMarkdownImport(fileId, editorId, previewId, buttonId, resultId, dialogId) {
    const input = $(fileId), editor = $(editorId), frame = $(previewId), button = $(buttonId);
    let revision = 0;
    editor.addEventListener("input", () => {
      revision++;
      if (!frame.hidden) renderPreview(editor.value, previewId, false);
    });
    $(dialogId).addEventListener("close", () => {
      revision++; markdownImports.delete(editorId); syncControls();
    });
    input.addEventListener("click", async () => {
      if (input.disabled) return;
      const request = ++revision;
      const generation = markdownGeneration;
      const before = editor.value;
      const tag = editor.dataset.tag, repo = editor.dataset.repo;
      const target = releaseTarget;
      markdownImports.add(editorId);
      syncControls();
      try {
        const {content, cancelled} = await post("/select-markdown", {});
        if (request !== revision || generation !== markdownGeneration || editor.value !== before ||
            editor.dataset.tag !== tag || editor.dataset.repo !== repo || !$(dialogId).open ||
            (dialogId === "createReleaseModal" && target !== releaseTarget)) return;
        if (cancelled) return;
        if (typeof content !== "string") throw new Error("Некорректный Markdown.");
        editor.value = content;
        if (!frame.hidden) renderPreview(content, previewId, false);
        message(resultId, "Markdown загружен. Проверьте текст перед отправкой.", "ok");
      } catch (error) {
        if (request === revision && generation === markdownGeneration && $(dialogId).open) message(resultId, error.message, "error");
      } finally {
        if (generation === markdownGeneration) {
          markdownImports.delete(editorId);
          syncControls();
        }
      }
    });
    button.addEventListener("click", () => {
      const preview = frame.hidden;
      frame.hidden = !preview;
      editor.hidden = preview;
      button.setAttribute("aria-pressed", String(preview));
      if (preview) renderPreview(editor.value, previewId, false);
    });
  }

  function syncUpdate() {
    const active = updateState && $("updatesModal").open;
    const busy = !active || updateState.loading || updateState.downloading;
    $("updatesCheckBtn").disabled = busy;
    $("updatesDownloadBtn").disabled = busy || !updateState.receipt;
  }

  function openUpdate() {
    if ($("updatesBtn").disabled || $("updatesModal").open) return;
    updateState = {loading: false, downloading: false, receipt: null};
    updateRequest++;
    $("updatesDetails").hidden = true;
    $("updatesCurrent").textContent = "";
    $("updatesSaved").textContent = "";
    message("updatesResult", "Нажмите «Проверить обновления».");
    $("updatesModal").showModal();
    syncUpdate();
  }

  async function checkUpdates() {
    if ($("updatesCheckBtn").disabled) return;
    const state = updateState, request = ++updateRequest;
    state.loading = true;
    state.receipt = null;
    $("updatesDetails").hidden = true;
    $("updatesSaved").textContent = "";
    syncUpdate();
    message("updatesResult", "Проверяем публичные релизы…");
    try {
      const result = await post("/updates/check", {});
      if (updateState !== state || request !== updateRequest || !$("updatesModal").open) return;
      if (typeof result.current !== "string" || typeof result.available !== "boolean") throw new Error("Некорректный ответ проверки.");
      $("updatesCurrent").textContent = "Установленная версия: " + result.current;
      if (!result.available) { message("updatesResult", "Более новая версия не найдена.", "ok"); return; }
      if (typeof result.version !== "string" || typeof result.notes !== "string") throw new Error("Некорректные данные выпуска.");
      $("updatesVersion").textContent = result.version + (result.notes_truncated ? " (заметки сокращены)" : "");
      renderPreview(result.notes, "updatesNotes", false);
      $("updatesDetails").hidden = false;
      const selection = result.selection;
      if (selection && selection.version === result.version && typeof selection.name === "string" &&
          /^[a-f0-9]{64}$/.test(selection.sha256) && Number.isSafeInteger(selection.size) && selection.size > 0 &&
          Number.isSafeInteger(selection.id) && /^[a-f0-9]{64}$/.test(result.proof) && Number.isSafeInteger(result.expires)) {
        state.receipt = {selection, proof: result.proof, expires: result.expires};
        $("updatesAsset").textContent = selection.name + " · " + selection.size.toLocaleString("ru-RU") + " Б · SHA-256: " + selection.sha256;
      } else {
        $("updatesAsset").textContent = typeof result.warning === "string" && result.warning ? result.warning : "Проверенный совместимый установщик недоступен.";
      }
      message("updatesResult", "Доступен новый выпуск.", "ok");
    } catch (error) {
      if (updateState === state && request === updateRequest) message("updatesResult", error.message, "error");
    } finally {
      if (updateState === state && request === updateRequest) { state.loading = false; syncUpdate(); }
    }
  }

  async function downloadUpdates() {
    if ($("updatesDownloadBtn").disabled) return;
    const state = updateState, receipt = state.receipt;
    if (!confirm("Скачать " + receipt.selection.name + "? Выберите папку сохранения. Установщик не будет запущен.")) return;
    state.downloading = true;
    syncUpdate();
    $("updatesSaved").textContent = "";
    message("updatesResult", "Выберите папку. После загрузки будет проверен SHA-256…");
    try {
      const result = await post("/updates/download", {...receipt, confirm: true});
      if (result.cancelled === true) { message("updatesResult", "Загрузка отменена."); return; }
      if (result.ok !== true || result.sha256 !== receipt.selection.sha256 || typeof result.path !== "string") throw new Error("Сохранение не подтверждено.");
      $("updatesSaved").textContent = "Сохранён файл: " + result.path;
      message("updatesResult", "SHA-256 совпадает. Запустите установщик самостоятельно, если доверяете источнику.", "ok");
      state.receipt = null;
    } catch (error) {
      message("updatesResult", error.message, "error");
      state.receipt = null;
    } finally {
      state.downloading = false;
      syncUpdate();
    }
  }

  $("updatesBtn").addEventListener("click", openUpdate);
  $("updatesCheckBtn").addEventListener("click", checkUpdates);
  $("updatesDownloadBtn").addEventListener("click", downloadUpdates);
  $("updatesModal").addEventListener("close", () => {
    if ($("updatesModal").open) return;
    updateRequest++;
    updateState = null;
    syncUpdate();
  });
  $("aboutAuthorBtn").addEventListener("click", () => {
    if ($("aboutAuthorBtn").disabled || $("aboutAuthorModal").open) return;
    message("authorResult", "");
    $("aboutAuthorModal").showModal();
  });
  $("authorOpenBtn").addEventListener("click", async () => {
    if ($("authorOpenBtn").disabled) return;
    authorOpening = true;
    syncControls();
    try {
      const result = await post("/author/open", {});
      if (result.ok !== true) throw new Error("Открытие браузера не подтверждено.");
      message("authorResult", "Профиль передан системному браузеру.", "ok");
    } catch (error) {
      message("authorResult", error.message, "error");
    } finally {
      authorOpening = false;
      syncControls();
    }
  });

  function templateData() {
    const files = [...$("templatesFiles").querySelectorAll("input:checked")].map(input => input.value);
    return {folder: templateState?.source || "", stack: $("templatesStack").value,
      name: $("templatesName").value.trim(), version: $("templatesVersion").value.trim(),
      license: files.includes("LICENSE") ? $("templatesLicense").value : "",
      holder: files.includes("LICENSE") ? $("templatesHolder").value.trim() : "",
      year: files.includes("LICENSE") ? $("templatesYear").value.trim() : "", files};
  }

  function syncTemplates() {
    const state = templateState;
    const active = state && $("templatesModal").open;
    const locked = !active || state.loading || state.saving;
    const data = templateData();
    $("templatesLicenseFields").hidden = !data.files.includes("LICENSE");
    for (const id of ["templatesStack", "templatesName", "templatesVersion", "templatesLicense", "templatesHolder", "templatesYear", "templatesFiles"]) $(id).disabled = locked;
    $("templatesPreviewBtn").disabled = locked || !data.folder || folder !== data.folder || !data.files.length ||
      !data.name || !data.version || (data.files.includes("LICENSE") && (!data.license || !data.holder || !data.year));
    $("templatesSaveBtn").disabled = locked || !state.receipt || folder !== data.folder ||
      state.receipt.existing.length > 0 || isActive(currentJob) || startPending;
  }

  function openTemplates() {
    if ($("templatesBtn").disabled || $("templatesModal").open) return;
    templateState = {source: folder, loading: false, saving: false, receipt: null};
    templateRequest++;
    $("templatesSource").textContent = folder ? "Папка назначения: " + folder : "Сначала выберите папку проекта.";
    $("templatesName").value = $("projectName").value;
    $("templatesVersion").value = "v0.1.0";
    $("templatesStack").value = "universal";
    $("templatesLicense").value = "";
    $("templatesHolder").value = "";
    $("templatesYear").value = String(new Date().getFullYear());
    $("templatesFiles").querySelectorAll("input").forEach(input => { input.checked = input.value !== "LICENSE"; });
    $("templatesPreviewArea").hidden = true;
    message("templatesResult", "");
    $("templatesModal").showModal();
    syncTemplates();
  }

  function invalidateTemplates() {
    if (!templateState || templateState.loading || templateState.saving) return;
    templateState.receipt = null;
    $("templatesPreviewArea").hidden = true;
    message("templatesResult", "");
    syncTemplates();
  }

  async function previewTemplates() {
    if ($("templatesPreviewBtn").disabled) return;
    const state = templateState, request = ++templateRequest, data = templateData();
    state.loading = true;
    state.receipt = null;
    $("templatesPreviewArea").hidden = true;
    syncTemplates();
    message("templatesResult", "Подготавливаем файлы…");
    try {
      const result = await post("/templates/preview", {data});
      if (templateState !== state || request !== templateRequest || !$("templatesModal").open) return;
      if (folder !== state.source) throw new Error("Папка изменилась. Откройте шаблоны заново.");
      if (!result.files || !Array.isArray(result.existing) ||
          !/^[a-f0-9]{64}$/.test(result.proof) || !Number.isSafeInteger(result.expires) ||
          Object.keys(result.files).length !== data.files.length ||
          data.files.some(name => typeof result.files[name] !== "string") ||
          result.existing.some(name => !data.files.includes(name))) throw new Error("Некорректный результат.");
      state.receipt = {data, proof: result.proof, expires: result.expires, files: result.files, existing: result.existing};
      const select = $("templatesPreviewFile");
      select.replaceChildren();
      for (const name of data.files) {
        const option = document.createElement("option");
        option.value = name;
        option.textContent = name + (result.existing.includes(name) ? " (существует)" : "");
        select.append(option);
      }
      $("templatesPreviewText").value = result.files[select.value];
      $("templatesExisting").textContent = result.existing.length ?
        "Уже существуют: " + result.existing.join(", ") + ". Снимите их выбор и повторите предпросмотр." : "Все выбранные файлы отсутствуют.";
      $("templatesPreviewArea").hidden = false;
      message("templatesResult", "Проверьте содержимое каждого файла.", "ok");
    } catch (error) {
      if (templateState === state && request === templateRequest) message("templatesResult", error.message, "error");
    } finally {
      if (templateState === state && request === templateRequest) { state.loading = false; syncTemplates(); }
    }
  }

  async function saveTemplates() {
    if ($("templatesSaveBtn").disabled) return;
    const state = templateState, receipt = state.receipt;
    if (JSON.stringify(templateData()) !== JSON.stringify(receipt.data)) { invalidateTemplates(); return; }
    if (!confirm("Создать в " + state.source + " файлы: " + receipt.data.files.join(", ") + "? Существующие файлы не будут заменены.")) return;
    state.saving = true;
    syncTemplates();
    message("templatesResult", "Создаём файлы…");
    try {
      const result = await post("/templates/save", {data: receipt.data, proof: receipt.proof, expires: receipt.expires, confirm: true});
      if (result.ok !== true || !Array.isArray(result.created)) throw new Error("Запись не подтверждена.");
      message("templatesResult", "Созданы: " + result.created.join(", ") + ". README в редакторе не заменялся.", "ok");
      invalidatePreflight();
    } catch (error) {
      const known = Array.isArray(error.response?.created) &&
        new Set(error.response.created).size === error.response.created.length &&
        error.response.created.every(name => receipt.data.files.includes(name));
      const conflicts = Array.isArray(error.response?.existing) &&
        error.response.existing.every(name => receipt.data.files.includes(name)) ? error.response.existing : [];
      let detail = known ? (error.response.created.length ? " Созданы: " + error.response.created.join(", ") + "." : " Новые файлы не созданы.") :
        " Проверьте папку: итог записи не подтверждён.";
      if (conflicts.length) detail += " Уже существуют: " + conflicts.join(", ") + ".";
      if (!known || error.response.created.length) invalidatePreflight();
      message("templatesResult", error.message + detail + " Повторите предпросмотр.", "error");
    } finally {
      state.saving = false;
      state.receipt = null;
      $("templatesPreviewArea").hidden = true;
      syncTemplates();
    }
  }

  $("templatesBtn").addEventListener("click", openTemplates);
  $("templatesPreviewBtn").addEventListener("click", previewTemplates);
  $("templatesSaveBtn").addEventListener("click", saveTemplates);
  for (const id of ["templatesStack", "templatesName", "templatesVersion", "templatesLicense", "templatesHolder", "templatesYear", "templatesFiles"]) $(id).addEventListener("input", invalidateTemplates);
  $("templatesPreviewFile").addEventListener("change", () => {
    if (templateState?.receipt) $("templatesPreviewText").value = templateState.receipt.files[$("templatesPreviewFile").value] || "";
  });
  $("templatesModal").addEventListener("close", () => {
    if ($("templatesModal").open) return;
    templateRequest++;
    templateState = null;
    syncTemplates();
  });

  function generatorDestination(mode) {
    if (mode === "create") return {dialog: "createReleaseModal", editor: "createReleaseBody",
      repo: releaseTarget, tag: $("createReleaseTag").value.trim()};
    if (mode === "edit") return {dialog: "releaseModal", editor: "releaseChangelogEditor",
      repo: $("releaseChangelogEditor").dataset.repo, tag: $("releaseChangelogEditor").dataset.tag};
    return null;
  }

  function syncGenerator() {
    const active = generator && $("changelogModal").open;
    if (active && folder !== generator.source) {
      generator.invalid = true;
      generator.loading = false;
      generator.ready = false;
      message("changelogResult", "Локальный источник изменился. Откройте генератор заново.", "error");
    }
    const loading = !!active && generator.loading;
    $("changelogGenerate").disabled = !active || loading || generator.invalid || !generator.source ||
      !$("changelogVersion").value.trim() || !$("changelogTarget").value.trim() ||
      (!$("changelogInitial").checked && !$("changelogBase").value.trim());
    $("changelogBase").disabled = loading || $("changelogInitial").checked;
    $("changelogTarget").disabled = $("changelogInitial").disabled = loading;
    $("changelogVersion").readOnly = loading || !!generator?.destination;
    $("changelogDraft").readOnly = loading;
    $("changelogUseBtn").disabled = !active || loading || generator.invalid || !generator.ready ||
      !$("changelogDraft").value.trim() || !generator.destination;
  }

  function generatorCurrent(state, request) {
    return generator === state && generatorRequest === request && $("changelogModal").open && !state.invalid &&
      folder === state.source;
  }

  async function openGenerator(mode) {
    if (!sessionSecret || localBusy > 0 || $("changelogModal").open) return;
    const destination = generatorDestination(mode);
    if (destination && (!destination.repo || !destination.tag)) {
      message(mode === "create" ? "createReleaseResult" : "releaseChangelogResult", "Сначала укажите тег релиза.", "error");
      return;
    }
    const state = generator = {mode, source: folder, destination, generation: markdownGeneration,
      before: destination ? $(destination.editor).value : "", loading: true, ready: false};
    const request = ++generatorRequest;
    $("changelogSource").textContent = state.source ? "Локальный источник: " + state.source : "Сначала выберите папку проекта в главном окне.";
    $("changelogDestination").textContent = destination ? "Назначение: " + destination.repo + " · " + destination.tag : "Локальный черновик: текст можно скопировать вручную.";
    $("changelogVersion").value = destination?.tag || "";
    $("changelogBase").value = "";
    $("changelogInitial").checked = false;
    $("changelogTarget").value = "HEAD";
    $("changelogDraft").value = "";
    $("changelogDraft").hidden = false;
    $("changelogPreview").hidden = true;
    $("changelogPreviewBtn").setAttribute("aria-pressed", "false");
    $("changelogRefs").replaceChildren();
    $("changelogRange").textContent = "";
    $("changelogUseBtn").hidden = !destination;
    message("changelogResult", state.source ? "Читаем локальные теги и ветки…" : "Выберите папку проекта.", state.source ? "info" : "error");
    $("changelogModal").showModal();
    syncGenerator();
    try {
      if (!state.source) return;
      const result = await post("/changelog/refs", {folder: state.source});
      if (!generatorCurrent(state, request)) return;
      if (!Array.isArray(result.refs) || typeof result.has_head !== "boolean") throw new Error("Некорректный список ревизий.");
      const refs = ["HEAD", ...result.refs.map(ref => ref.ref)];
      for (const ref of refs) {
        if (typeof ref !== "string") continue;
        const option = document.createElement("option");
        option.value = ref;
        $("changelogRefs").append(option);
      }
      message("changelogResult", result.has_head ? "Выберите диапазон." : "В репозитории пока нет коммитов.");
    } catch (error) {
      if (generatorCurrent(state, request)) message("changelogResult", error.message, "error");
    } finally {
      if (generator === state && generatorRequest === request && $("changelogModal").open) {
        state.loading = false;
        syncGenerator();
      }
    }
  }

  async function generateDraft() {
    if ($("changelogGenerate").disabled || !generator) return;
    const state = generator;
    if ($("changelogDraft").value && !confirm("Заменить текущий черновик результатом генерации?")) return;
    const data = {folder: state.source, base: $("changelogInitial").checked ? "" : $("changelogBase").value.trim(),
      target: $("changelogTarget").value.trim(), version: $("changelogVersion").value.trim()};
    const request = ++generatorRequest;
    state.loading = true;
    state.ready = false;
    syncGenerator();
    message("changelogResult", "Формируем черновик…");
    try {
      const result = await post("/changelog/generate", data);
      if (!generatorCurrent(state, request)) return;
      if (typeof result.body !== "string" || result.version !== data.version ||
          !Number.isInteger(result.count) || result.count < 0 ||
          !/^(?:[a-f0-9]{40}|[a-f0-9]{64})$/.test(result.target) ||
          (result.base !== null && !/^(?:[a-f0-9]{40}|[a-f0-9]{64})$/.test(result.base))) throw new Error("Некорректный результат генерации.");
      $("changelogDraft").value = result.body;
      $("changelogRange").textContent = (result.base ? result.base.slice(0, 12) : "Начало истории") + " → " +
        result.target.slice(0, 12) + " · Коммитов: " + result.count;
      if (!$("changelogPreview").hidden) renderPreview(result.body, "changelogPreview", false);
      state.ready = true;
      message("changelogResult", "Черновик готов. Проверьте и отредактируйте текст.", "ok");
    } catch (error) {
      if (generatorCurrent(state, request)) message("changelogResult", error.message, "error");
    } finally {
      if (generator === state && generatorRequest === request && $("changelogModal").open) {
        state.loading = false;
        syncGenerator();
      }
    }
  }

  function useGeneratedDraft() {
    if ($("changelogUseBtn").disabled || !generator) return;
    const state = generator, dest = state.destination, current = generatorDestination(state.mode);
    if (!current || !$(dest.dialog).open || folder !== state.source || markdownGeneration !== state.generation ||
        current.repo !== dest.repo || current.tag !== dest.tag || $(dest.editor).value !== state.before ||
        markdownImports.has(dest.editor) || releaseCreating || releaseWriting) {
      message("changelogResult", "Источник или редактор изменились. Откройте генератор заново.", "error");
      return;
    }
    if (!confirm("Перенести черновик из выбранной локальной истории в " + dest.repo + " · " + dest.tag +
        (state.before ? "? Текущее описание будет заменено." : "?"))) return;
    $(dest.editor).value = $("changelogDraft").value;
    $(dest.editor).dispatchEvent(new Event("input", {bubbles: true}));
    message(state.mode === "create" ? "createReleaseResult" : "releaseChangelogResult", "Черновик перенесён. Проверьте его перед сохранением релиза.", "ok");
    $("changelogModal").close();
  }

  $("generateChangelogBtn").addEventListener("click", () => openGenerator("standalone"));
  $("createGenerateChangelogBtn").addEventListener("click", () => openGenerator("create"));
  $("releaseGenerateChangelogBtn").addEventListener("click", () => openGenerator("edit"));
  $("changelogGenerate").addEventListener("click", generateDraft);
  $("changelogUseBtn").addEventListener("click", useGeneratedDraft);
  for (const id of ["changelogBase", "changelogTarget", "changelogInitial", "changelogVersion"]) {
    $(id).addEventListener("input", () => {
      if (generator) { generator.ready = false; $("changelogRange").textContent = ""; }
      syncGenerator();
    });
  }
  $("changelogDraft").addEventListener("input", () => {
    if (!$("changelogPreview").hidden) renderPreview($("changelogDraft").value, "changelogPreview", false);
    syncGenerator();
  });
  $("changelogPreviewBtn").addEventListener("click", () => {
    const preview = $("changelogPreview").hidden;
    $("changelogPreview").hidden = !preview;
    $("changelogDraft").hidden = preview;
    $("changelogPreviewBtn").setAttribute("aria-pressed", String(preview));
    if (preview) renderPreview($("changelogDraft").value, "changelogPreview", false);
  });
  $("changelogModal").addEventListener("close", () => {
    if ($("changelogModal").open) return;
    generatorRequest++;
    generator = null;
    syncGenerator();
  });

  function initTheme() {
    // Private GTK/WebKit windows can omit storage entirely.
    // Theme persistence must never prevent desktop session initialization.
    let saved = null;
    try { saved = window.localStorage?.getItem("portfolioforge-theme"); } catch { }
    const dark = saved === "dark" || (!saved && window.matchMedia("(prefers-color-scheme: dark)").matches);
    if (dark) {
      document.documentElement.dataset.theme = "dark";
      themeBtn.querySelector("use").setAttribute("href", "#i-sun");
    } else {
      document.documentElement.dataset.theme = "light";
      themeBtn.querySelector("use").setAttribute("href", "#i-moon");
    }
  }

  themeBtn.addEventListener("click", () => {
    const isDark = document.documentElement.dataset.theme === "dark";
    if (isDark) {
      document.documentElement.dataset.theme = "light";
      try { window.localStorage?.setItem("portfolioforge-theme", "light"); } catch { }
      themeBtn.querySelector("use").setAttribute("href", "#i-moon");
    } else {
      document.documentElement.dataset.theme = "dark";
      try { window.localStorage?.setItem("portfolioforge-theme", "dark"); } catch { }
      themeBtn.querySelector("use").setAttribute("href", "#i-sun");
    }
  });

  $("releaseTabTags").addEventListener("click", () => switchReleaseTab("tags"));
  $("releaseTabChangelog").addEventListener("click", () => switchReleaseTab("changelog"));
  $("releaseTabAssets").addEventListener("click", () => switchReleaseTab("assets"));
  $("releaseRefreshBtn").addEventListener("click", async () => {
    if ($("releaseRefreshBtn").disabled) return;
    if (!$("releaseAssetsView").hidden) {
      message("releaseAssetsResult", "Обновляем список файлов…");
      if (await loadReleaseAssets(currentReleaseTag)) message("releaseAssetsResult", "Список обновлён.", "ok");
    } else {
      await loadReleaseTags();
    }
  });
  $("releaseChangelogSaveBtn").addEventListener("click", saveReleaseChangelog);
  $("releaseAssetUploadBtn").addEventListener("click", uploadReleaseAsset);
  $("releaseRepoName").addEventListener("change", async () => {
    if (releaseWriting || releaseCreating) return;
    const name = $("releaseRepoName").value.trim();
    currentReleaseRepo = name;
    resetReleaseSelection();
    switchReleaseTab("tags");
    $("releaseRepoInfo").hidden = true;
    await loadReleaseTags();
  });
  $("viewTagsBtn").addEventListener("click", () => {
    openReleaseModal(selectedRepo || publishedRepoFullName || "");
  });

  $("pushConflictMergeBtn").addEventListener("click", () => resolvePushConflict("merge"));
  $("pushConflictForceBtn").addEventListener("click", () => resolvePushConflict("force"));
  $("createReleaseBtn").addEventListener("click", () => openCreateReleaseModal());
  $("addReleaseBtn").addEventListener("click", () => openCreateReleaseModal(currentReleaseRepo));
  $("createReleaseConfirmBtn").addEventListener("click", confirmCreateRelease);
  $("createReleaseCancelBtn").addEventListener("click", () => closeDialog($("createReleaseModal")));
  setupMarkdownImport("createReleaseFile", "createReleaseBody", "createReleasePreview", "createReleasePreviewBtn", "createReleaseResult", "createReleaseModal");
  setupMarkdownImport("releaseChangelogFile", "releaseChangelogEditor", "releaseChangelogPreview", "releaseChangelogPreviewBtn", "releaseChangelogResult", "releaseModal");

  initTheme();
  syncControls();
  // Только нативное окно передаёт ключ; в HTML и браузерном хранилище его нет.
  window.portfolioForgeStart = (secret) => {
    if (!/^[A-Za-z0-9_-]{43}$/.test(secret)) return;
    sessionSecret = secret;
    delete window.portfolioForgeStart;
    $("desktopSessionNotice").hidden = true;
    syncControls();
    restoreLastFolder();
    connectLogs();
    checkToken();
    refreshPublication();
    // Recover even when WS delivery fails or the initial POST response is lost.
    setInterval(() => {
      if (startAttempt?.recovering) resolveSubmission(startAttempt);
      if (currentVersion < 0 || startPending || isActive(currentJob) ||
          logsSocket?.readyState !== WebSocket.OPEN) refreshPublication();
    }, 2000);
    api("/last-published").then(({ url }) => {
      if (!currentJob && !startPending && currentVersion <= 0) showRepoLink(url);
    }).catch(() => {});
  };
})();
