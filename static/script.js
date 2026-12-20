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
  let folderLoading = false;
  let accountGeneration = null, accountDirectoryState = null, accountChanging = false, accountReady = false;
  let libraryItems = [], librarySaved = true, browseItems = [], browsePageNumber = 1, browseMore = false;
  let browseListRequest = 0, browseRequest = 0, browseTarget = null, browseData = null;
  let currentPage = "homePage", preferenceRequest = 0, preferenceChain = Promise.resolve();
  let wizardStep = 0, wizardRenderedStep = 0;
  let uiLanguage = "ru";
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
  let dashOverview = null;
  let dashReview = null;
  let dashNotes = null;
  let dashEvents = [];
  let account = null, accountRequest = 0, accountLoading = false;
  let profileReceipt = null, profileBaseline = null, profileRequest = 0, profileLoading = false, profileSaving = false;
  let autoMerge = null;
  let mergeState = null;
  let mergeRequest = 0;
  const PREFLIGHT_TIMEOUT_MS = 60_000;
  const activeStates = new Set(["validating", "running", "cancelling", "committing"]);
  const terminalStates = new Set(["succeeded", "cancelled", "failed", "conflict", "uncertain"]);
  const isActive = job => !!job && activeStates.has(job.state);
  const isId = value => typeof value === "string" && /^[a-f0-9]{32}$/.test(value);
  const isOid = value => typeof value === "string" && /^(?:[a-f0-9]{40}|[a-f0-9]{64})$/.test(value);

  async function api(url, options) {
    if (!sessionSecret) throw new Error(translate("Откройте интерфейс в окне PortfolioForge."));
    const target = new URL(url, `${window.location.origin}/`);
    if (target.origin !== window.location.origin) throw new Error(translate("Недопустимый адрес API."));
    const headers = new Headers(options?.headers);
    headers.set("X-PortfolioForge-Session", sessionSecret);
    if (accountGeneration) headers.set("X-PortfolioForge-Account", accountGeneration);
    const generation = accountGeneration;
    const response = await fetch(target, {
      ...options, headers, mode: "same-origin", credentials: "omit", redirect: "error",
      // WebKit serializes POST Origin as "null" under no-referrer.
      // Only local, same-origin API requests may send a referrer.
      referrerPolicy: "same-origin",
    });
    const data = await response.json();
    if (generation !== accountGeneration) throw new Error(translate("Аккаунт изменился. Обновите контекст приложения."));
    if (!response.ok) {
      const error = new Error(data.message || data.error || trFormat("Ошибка запроса ({0}).", response.status));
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
    uiText(element, text);
  }

  function uiText(element, text) {
    if(window.PortfolioForgeI18n) window.PortfolioForgeI18n.put(element, text, uiLanguage);
    else element.textContent=text;
  }

  function trFormat(source,...args) {
    return window.PortfolioForgeI18n?.format(source,args,uiLanguage) ?? source.replace(/\{(\d+)\}/g,(_,i)=>String(args[Number(i)]??""));
  }

  function syncControls() {
    const active = isActive(currentJob);
    const ready = !!sessionSecret && accountReady && !accountChanging;
    const busy = !ready || localBusy > 0 || currentVersion < 0 || startPending || active || profileSaving;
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
    $("openTokenModalBtn").disabled = !ready || profileSaving;
    $("viewTagsBtn").disabled = !ready || tokenSaving || folderLoading;
    const releaseBlocked = !ready || tokenSaving || startPending || active || profileSaving || releaseCreating || releaseWriting || libraryWriting || overviewWriting;
    $("createReleaseBtn").disabled = releaseBlocked;
    $("addReleaseBtn").disabled = releaseBlocked || releaseResolving || !validReleaseRepo(currentReleaseRepo);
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
    for (const tile of document.querySelectorAll("[data-stack]")) tile.disabled = $("templatesBtn").disabled;
    $("mergeBtn").disabled = busy || releaseCreating || releaseWriting || libraryWriting || overviewWriting;
    syncMerge();
    syncTemplates();
    $("appSettingsBtn").disabled = !sessionSecret;
    $("accountSwitchBtn").disabled = !sessionSecret || accountChanging;
    $("openReposBtn").disabled = !ready;
    $("settingsUpdateBtn").disabled = !ready;
    $("repoBrowseUse").disabled = busy || !browseData;
    $("repoBrowseSettings").disabled = !ready || !browseData || overviewWriting;
    $("repoBrowseBranchGo").disabled = !ready || !browseData;
    $("repoBrowseRefresh").disabled = !ready;
    $("repoBrowseMore").disabled = !ready;
    for (const button of $("accountList").querySelectorAll("button")) button.disabled = accountMutationBlocked();
    $("openTokenModalBtn").disabled = accountMutationBlocked();
    $("tokenInput").readOnly=tokenSaving;
    $("saveTokenBtn").disabled=$("validateTokenBtn").disabled=tokenSaving||accountChanging;
    $("authorOpenBtn").disabled = !ready || authorOpening;
    syncUpdate();
    $("createReleaseCancelBtn").disabled = releaseCreating;
    const assetsBlocked = releaseBlocked || !$("releaseAssetsView").dataset.ready;
    $("releaseAssetUploadBtn").disabled = assetsBlocked || !assetQueue.length;
    $("releaseAssetFile").disabled = assetsBlocked;
    $("releaseAssetName").disabled = assetsBlocked || assetQueue.length !== 1;
    document.querySelectorAll("[data-asset-action]").forEach(button => { button.disabled = assetsBlocked; });
    document.querySelectorAll("[data-asset-queue-action]").forEach(button => { button.disabled = releaseWriting || releaseCreating; });
    $("releaseRefreshBtn").disabled = !ready || releaseWriting || releaseCreating || releaseResolving || !validReleaseRepo(currentReleaseRepo);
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
    cancelBtn.textContent = currentJob?.state === "committing" ? translate("Отмена недоступна: операция на GitHub") :
      currentJob?.state === "cancelling" ? translate("Отмена запрошена…") : translate("Отменить публикацию");
    const publishing = active || startPending;
    $("publishSpinner").hidden = !publishing;
    $("progressSection").hidden = !publishing;
    publishBtn.querySelector("span").textContent = publishing ? translate("Публикуем…") : translate("Опубликовать на GitHub");
    syncWizard();
    renderDashboard();
    syncProfile();
  }

  function working(busy) {
    localBusy = Math.max(0, localBusy + (busy ? 1 : -1));
    syncControls();
  }

  function showReadme(text, label) {
    readme = text;
    uiText($("readmeState"),label || "Сгенерируем из данных проекта");
    invalidatePreflight();
  }

  function progress(percent, label) {
    $("progressBar").value = percent;
    $("wizardPercent").textContent = percent + "%";
    uiText($("progressLabel"),label);
  }

  function addLog(text, jobId) {
    const logs = $("logsContainer");
    const line = document.createElement("div");
    if (jobId) line.dataset.jobId = jobId;
    uiText(line,text);
    logs.append(line);
    if (logs.childElementCount > 200) logs.firstElementChild.remove();
    logs.scrollTop = logs.scrollHeight;
  }

  function validPublication(frame) {
    if (!frame || frame.type !== "publication" || !Number.isSafeInteger(frame.version) ||
        frame.version < 0) return false;
    const job = frame.job;
    if (job === null) return true;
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
    const previousState = currentJob?.state;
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
      if (isActive(job)) wizardStep = 4;
      else if (newJob || previousState !== job.state || wizardStep === 4) wizardStep = 5;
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
          uiText($("pushConflictMessage"),job.message);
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
    if (!accountReady || accountChanging || logsSocket) return;
    const protocols = ["portfolioforge.v1", sessionSecret];
    if (accountGeneration) protocols.push(accountGeneration);
    const socket = new WebSocket(`ws://${location.host}/ws/logs`, protocols);
    logsSocket = socket;
    const status = $("wsStatus");
    socket.onopen = () => {
      if (logsSocket !== socket) return;
      status.dataset.state = "ok";
      status.lastElementChild.textContent = translate("Подключён");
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
      status.lastElementChild.textContent = translate("Переподключение…");
      refreshPublication();
      setTimeout(() => { if (!logsSocket) connectLogs(); }, 3000);
    };
  }

  function resetBranches() {
    branchRequest++;
    branchLoading = false;
    const select = $("existingBranches");
    select.replaceChildren(new Option(translate("Выберите существующую ветку"), ""));
    select.hidden = true;
    $("branchHint").textContent = translate("Введите новую ветку или загрузите существующие.");
    syncControls();
  }

  async function loadBranches() {
    if ($("loadBranchesBtn").disabled) return;
    const name = $("projectName").value.trim();
    const target = selectedRepo;
    if (!/^[A-Za-z0-9_.-]{1,100}$/.test(name)) {
      $("branchHint").textContent = translate("Сначала укажите корректное имя репозитория.");
      return;
    }
    resetBranches();
    const request = ++branchRequest;
    branchLoading = true;
    syncControls();
    $("branchHint").textContent = translate("Получаем ветки…");
    try {
      const { branches } = await api(`/repos/branches?name=${encodeURIComponent(name)}`+(target?"&full_name="+encodeURIComponent(target):""));
      if (request !== branchRequest || name !== $("projectName").value.trim() || target!==selectedRepo) return;
      if (!Array.isArray(branches) || !branches.every(branch => typeof branch === "string")) {
        throw new Error(translate("Некорректный список веток."));
      }
      const select = $("existingBranches");
      for (const branch of [...new Set(branches)]) {
        select.append(new Option(branch, branch));
      }
      select.hidden = branches.length === 0;
      $("branchHint").textContent = branches.length
        ? translate("Выберите ветку из списка или введите новую вручную.")
        : translate("Существующие ветки не найдены. Можно ввести новую.");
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
    folderLoading = true;
    working(true);
    message("publishMessage", "");
    try {
      const { path, repo_name, warning } = await post("/select-folder");
      if (!path || path === folder) return;
      folder = path;
      dashOverview = null;
      dashNotes = null;
      $("folderPath").textContent = path;
      invalidatePreflight();
      showReadme(null);
      // Keep an explicitly selected GitHub repository only when the
      // newly chosen local directory names that same project.
      if (!repo_name || !selectedRepo || selectedRepo.split("/").at(-1).toLowerCase() !== repo_name.toLowerCase()) {
        selectedRepo = null;
      }
      resetBranches();
      if (repo_name) {
        $("projectName").value = repo_name;
      }
      await loadProjectReadme(path);
      if (selectedRepo) refreshHomeOverview(selectedRepo);
      if (warning) message("publishMessage", warning, "info");
    } catch (error) {
      message("publishMessage", error.message, "error");
    } finally {
      folderLoading = false;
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
    if (!name.validity.valid) { setWizardStep(0); return name.reportValidity(); }
    const demo = $("demoLink");
    if (!demo.validity.valid) { setWizardStep(1); return demo.reportValidity(); }
    return true;
  }

  function basePublishData() {
    return {
      ...projectData(), folder_path: folder,
      update_if_exists: $("updateExisting").checked, readme_content: readme,
      ...(validReleaseRepo(selectedRepo) ? {repository: selectedRepo} : {}),
      ...(autoMerge ? {auto_merge: autoMerge} : {}),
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
    uiText(preflightResult,text);
  }

  function invalidatePreflight() {
    projectRevision++;
    dashReview = null;
    autoMerge = null;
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
    renderDashboard();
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
      [data.errors, translate("Ошибки"), "errors"], [data.warnings, translate("Предупреждения"), "warnings"],
    ]) {
      if (!items.length) continue;
      const group = document.createElement("div");
      group.className = `preflight-group preflight-${type}`;
      const title = document.createElement("strong");
      title.textContent = label;
      const list = document.createElement("ul");
      for (const item of items) {
        const li = document.createElement("li");
        uiText(li,item);
        list.append(li);
      }
      group.append(title, list);
      preflightResult.append(group);
    }
    recordDashboardEvent(allowed ? "Проверка проекта пройдена" : "Проверка проекта выявила ошибки");
    renderDashboard();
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
          reject(new Error(translate("Проверка не завершилась за 60 секунд. Публикация заблокирована. Повторите проверку или исключите ненужные файлы.")));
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
      if (!isPreflightResult(result)) throw new Error(translate("Некорректный ответ проверки проекта."));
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

  $("goToRepoBtn").addEventListener("click", event => {
    event.preventDefault();
    const url=githubUrl(event.currentTarget.href);
    const target=url?new URL(url).pathname.replace(/^\/|\/$/g,""):"";
    if(validReleaseRepo(target))openBrowse(target);
  });

  async function publish(event) {
    event.preventDefault();
    if (publishBtn.disabled || wizardStep !== 3 || currentPage !== "homePage") return;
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
      const size = value => value === null ? "—" : value.toLocaleString("ru-RU") + translate(" Б");
      meta.textContent = ({added: translate("Добавлен"), modified: translate("Изменён"), deleted: translate("Удалён")})[file.status] +
        " · " + size(file.old_size) + " → " + size(file.new_size) + (file.binary ? translate(" · Бинарный") : "");
      name.append(meta);
      label.append(check, name);
      const diff = repoAction("Diff", () => {
        $("changesDiffTitle").textContent = "Git Diff — " + file.path;
        $("changesDiff").textContent = file.diff ?? (file.binary ? translate("Бинарный файл.") : translate("Текстовый diff недоступен или ограничен."));
      });
      row.append(label, diff);
      list.append(row);
    }
    if (!filtered.length) list.textContent = reviewDraft.files.length ? translate("Нет совпадений.") : translate("Нет изменений файлов.");
    $("changesPage").textContent = `${reviewPage + 1} / ${pages}`;
    $("changesPrevBtn").disabled = reviewPage === 0;
    $("changesNextBtn").disabled = reviewPage + 1 >= pages;
    updateReviewCount();
  }

  function updateReviewCount() {
    $("changesCount").textContent = trFormat("Выбрано: {0} из {1}", reviewChosen.size, reviewDraft?.files.length || 0);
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
    $("changesMergeInfo").hidden = true;
    $("changesSearch").value = "";
    $("changesConfirmHistory").checked = false;
    $("changesDiffTitle").textContent = "Git Diff";
    $("changesDiff").textContent = translate("Выберите файл для просмотра.");
    $("changesModal").showModal();
    message("reviewSummary", "Просмотр изменений не подтверждён.");
    message("changesResult", "Проверяем содержимое и сравниваем снимок…");
    syncControls();
    let timer;
    try {
      const deadline = new Promise((_, reject) => {
        timer = setTimeout(() => {
          controller.abort();
          reject(new Error(translate("Просмотр не завершился. Закройте окно и повторите после завершения проверки.")));
        }, 180000);
      });
      const result = await Promise.race([post("/publish/preview", data, {signal: controller.signal}), deadline]);
      if (request !== reviewRequest || revision !== projectRevision || !$("changesModal").open) return;
      if (!validReview(result)) throw new Error(translate("Некорректный ответ просмотра изменений."));
      if (data.auto_merge) {
        if (result.partial_allowed || !result.history_transfer || !validMergeConflicts(result.merge_conflicts) ||
            !(result.merge_base === null || isOid(result.merge_base))) throw new Error(translate("Некорректный результат слияния."));
        $("changesMergeInfo").hidden = false;
        $("changesMergeBase").textContent = translate("Общая база: ") + (result.merge_base?.slice(0,12) || translate("нет (независимые истории)"));
        renderMergeList("changesMergeConflicts", result.merge_conflicts, conflictLabel, translate("Конфликтов нет."));
      }
      reviewDraft = result;
      reviewDraftRevision = revision;
      dashReview = {revision, total: result.files.length, added: 0, modified: 0, deleted: 0};
      for (const file of result.files) dashReview[file.status]++;
      recordDashboardEvent(translate("Просмотр изменений: ") + dashReview.total + translate(" файлов"));
      reviewChosen = new Set(result.files.map(file => file.id));
      $("changesTarget").textContent = result.repository + " · " + data.branch +
        (result.target ? translate(" · База ") + result.target.slice(0, 12) : translate(" · Целевая ветка отсутствует"));
      $("changesRestriction").textContent = result.partial_allowed
        ? translate("Можно выбрать файлы. Содержимое и целевая ревизия будут проверены повторно перед отправкой.")
        : translate("Выбор отдельных файлов небезопасен для этой истории или слияния. Доступна отправка всех изменений.");
      $("changesContent").hidden = false;
      message("changesResult", "");
      renderReviewList();
    } catch (error) {
      if (request === reviewRequest && $("changesModal").open) {
        message("changesResult", error.message, "error");
        if (data.auto_merge && validMergeConflicts(error.response?.merge_conflicts)) {
          $("changesMergeInfo").hidden = false;
          $("changesMergeBase").textContent = translate("Слияние не подтверждено.");
          renderMergeList("changesMergeConflicts", error.response.merge_conflicts, conflictLabel, translate("Результат недоступен."));
        }
      }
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
    if (dashReview) dashReview.revision = projectRevision;
    preflightStatus("Выбор файлов изменён. Перед отправкой снимок проверяется повторно.");
    message("reviewSummary", trFormat("Подтверждено файлов: {0} из {1}.", reviewChosen.size, reviewDraft.files.length), "ok");
    $("changesModal").close();
    syncControls();
  });
  activate("changesResetBtn", () => {
    if (!confirm(translate("Отказаться от выборочной отправки? Будет использоваться обычная публикация всего проекта."))) return;
    reviewRequired = false;
    autoMerge = null;
    reviewReceipt = null;
    invalidatePreflight();
    message("reviewSummary", "");
    $("changesModal").close();
    syncControls();
  });

  async function publishChecked(data, revision) {
    if (publishBtn.disabled) return;
    if(data.repository && account && data.repository.split("/")[0].toLowerCase()!==account.login.toLowerCase() && !data.review) {
      message("publishMessage", "Для репозитория другого владельца подтвердите просмотр изменений.", "error");
      return;
    }
    setWizardStep(3);
    let attempt;
    working(true);
    try {
      const passed = await runPreflight(data, revision);
      if (!passed || !snapshotIsCurrent(data, revision) || isActive(currentJob) || releaseCreating || releaseWriting || libraryWriting || overviewWriting) return;
      if (!validProject() || !folder) {
        if (!folder) {
          message("publishMessage", "Выберите папку с проектом.", "error");
          setWizardStep(0);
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
      progress(0, translate("Подготовка публикации…"));
      message("publishMessage", "Запускаем публикацию…");
    } finally {
      working(false);
    }
    try {
      const frame = await post("/publish", { ...data, request_id: attempt.requestId });
      if (!applyPublication(frame)) throw new Error(translate("Запуск не подтверждён сервером."));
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
    uiText($("tokenStatusText"),text);
  }

  function accountMutationBlocked() {
    return !sessionSecret || !accountReady || accountChanging || tokenSaving || localBusy>0 ||
      startPending || isActive(currentJob) || releaseCreating || releaseWriting ||
      libraryWriting || overviewWriting || profileSaving || mergeState?.applying || mergeState?.picking ||
      templateState?.saving || templateState?.picking || updateState?.downloading || reviewLoading ||
      accountLoading || branchLoading || overviewLoading || profileLoading || releaseResolving ||
      markdownImports.size>0;
  }

  function validAccountDirectory(data) {
    return data && typeof data.managed==="boolean" && /^[a-f0-9]{32}$/.test(data.generation) &&
      Array.isArray(data.accounts) && data.accounts.length<=32 &&
      data.accounts.every(row=>validAccount(row)) &&
      (data.active===null || data.accounts.some(row=>row.id===data.active));
  }

  function renderAccountList() {
    const list=$("accountList");list.replaceChildren();
    const state=accountDirectoryState;
    if(!state?.managed) {
      const line=document.createElement("p");line.className="hint";
      line.textContent=account?("@"+account.login+" · "+translate("Активный аккаунт")):translate("Аккаунты ещё не добавлены.");
      list.append(line);
      if(account) {
        const hint=document.createElement("p");hint.className="hint";
        hint.textContent=translate("При добавлении аккаунта прежний подтверждённый аккаунт и библиотека будут перенесены. Исходные данные сохранятся.");
        list.append(hint);
      }
      return;
    }
    if(!state.accounts.length) {const line=document.createElement("p");line.className="hint";line.textContent=translate("Аккаунты ещё не добавлены.");list.append(line);}
    for(const row of state.accounts) {
      const active=row.id===state.active, item=document.createElement("div");item.className="account-row";
      if(active)item.setAttribute("aria-current","true");
      const info=document.createElement("div"),name=document.createElement("strong"),status=document.createElement("p");
      name.textContent="@"+row.login;status.className="hint";
      status.textContent=translate(active?(account?.id===row.id?"Активный · авторизован":"Активный · требуется проверка"):"Сохранён · проверка при переключении");
      info.append(name,status);
      const actions=document.createElement("div");actions.className="account-actions";
      if(!active)actions.append(repoAction(translate("Переключить"),()=>changeAccount("switch",row.id,row.login)));
      actions.append(repoAction(translate("Удалить аккаунт"),()=>changeAccount("remove",row.id,row.login)));
      for(const button of actions.querySelectorAll("button"))button.disabled=accountMutationBlocked();
      item.append(info,actions);list.append(item);
    }
  }

  function clearAccountContext() {
    accountRequest++;account=null;accountLoading=false;
    profileRequest++;profileReceipt=null;profileBaseline=null;profileLoading=false;
    $("profileReadmeEditor").value="";$("profilePreview").srcdoc="";
    overviewRequest++;overviewData=null;overviewTarget=null;overviewLoading=false;homeOverviewRequest++;
    libraryRequest++;libraryItems=[];$("libraryReposList").replaceChildren();
    browseListRequest++;browseRequest++;browseItems=[];browseTarget=null;browseData=null;
    $("repoBrowseList").replaceChildren();$("repoBrowseContent").hidden=true;$("repoBrowseFileText").textContent="";
    readmeRequest++;selectedRepo=null;folder="";importedMetadata={};
    for(const id of projectFields)$(id).value="";
    $("folderPath").textContent=translate("Папка не выбрана");$("repoBranch").value="main";
    $("publishForm").repoVisibility.value="public";$("updateExisting").checked=false;
    $("readmeEditor").value="";showReadme(null);resetBranches();
    dashOverview=null;dashNotes=null;dashReview=null;dashEvents=[];renderDashboardEvents();
    reviewRequired=false;reviewReceipt=null;reviewDraft=null;reviewRequest++;
    reviewController?.abort();reviewController=null;reviewLoading=false;autoMerge=null;
    generatorRequest++;generator=null;templateRequest++;templateState=null;mergeRequest++;mergeState=null;
    releaseTarget=null;invalidateReleaseTarget();$("releaseRepoName").value="";
    $("createReleaseBody").value="";$("createReleaseTag").value="";
    clearConflict();clearPublished();startAttempt=null;startPending=false;currentVersion=-1;currentJob=null;
    wizardStep=0;
    $("logsContainer").replaceChildren();$("progressSection").hidden=true;cancelBtn.hidden=true;
    preflightResult.replaceChildren();delete preflightResult.dataset.state;
    message("publishMessage","");message("reviewSummary","");
    renderAccount();syncControls();
  }

  function disconnectLogs() {
    const previous=logsSocket;logsSocket=null;
    if(previous)previous.close();
  }

  async function initializeAccounts() {
    try {
      const state=await api("/accounts");
      if(!validAccountDirectory(state))throw new Error(translate("Не удалось подтвердить контекст аккаунтов."));
      accountGeneration=state.generation;accountDirectoryState=state;accountReady=true;
      renderAccountList();syncControls();
      restoreLastFolder();connectLogs();loadAccount();refreshPublication();loadPreferences();
      const generation=accountGeneration;
      api("/last-published").then(({url})=>{
        if(generation===accountGeneration&&!currentJob&&!startPending&&currentVersion<=0)showRepoLink(url);
      }).catch(()=>{});
    } catch(error) {
      message("accountListResult",error.message,"error");
      message("accountResult",error.message,"error");
      accountReady=false;syncControls();
    }
  }

  async function changeAccount(action,value,login="") {
    if(accountMutationBlocked())return;
    const prompt=action==="remove"?translate("Удалить сохранённые учётные данные аккаунта? Репозитории на GitHub и локальная библиотека не удаляются."):
      translate("Подтвердите смену аккаунта. Текущий черновик формы и неподтверждённые операции будут сброшены.");
    if(!confirm((login?"@"+login+" · ":"")+prompt))return;
    accountChanging=true;tokenSaving=action==="add";syncControls();
    message("accountListResult","Проверяем аккаунт…");
    if(action==="add")message("tokenResult","Проверяем токен…");
    // Discard any queued renderer requests from the old generation.
    disconnectLogs();
    let changed=false;
    try {
      const body=action==="add"?{token:value,confirm:true}:{id:value,confirm:true};
      const state=await post("/accounts/"+action,body);
      if(state.ok!==true||!validAccountDirectory(state))throw new Error(translate("Смена аккаунта не подтверждена."));
      accountGeneration=state.generation;accountDirectoryState=state;
      changed=true;
      if(action==="add"){$("tokenInput").value="";$("tokenModal").close();}
      message("accountListResult","Аккаунты обновлены.","ok");
    } catch(error) {
      // A lost response may follow a committed credential change; bootstrap
      // authoritative state instead of resending the mutation.
      try {
        const state=await api("/accounts");
        if(!validAccountDirectory(state))throw new Error(translate("Контекст не подтверждён."));
        changed=state.generation!==accountGeneration;
        accountGeneration=state.generation;accountDirectoryState=state;
        if(changed&&action==="add"){$("tokenInput").value="";$("tokenModal").close();}
      } catch {
        accountReady=false;changed=true;
      }
      message("accountListResult",error.message,"error");
      if(action==="add"&&$("tokenModal").open) message("tokenResult",error.message,"error");
    } finally {
      if(changed)clearAccountContext();
      accountChanging=false;tokenSaving=false;renderAccountList();syncControls();
      if(accountReady){
        connectLogs();refreshPublication();loadAccount();
        if(changed)restoreLastFolder();
      }
    }
  }

  async function submitToken(save) {
    const value=$("tokenInput").value.trim();
    if(!value){message("tokenResult","Введите токен GitHub.","error");return;}
    if(save){await changeAccount("add",value);return;}
    const controls=[$("tokenInput"),$("validateTokenBtn"),$("saveTokenBtn")];
    controls.forEach(control=>control.disabled=true);
    message("tokenResult","Проверяем токен…");
    try {
      const data=await post("/validate-token",{token:value});
      message("tokenResult",data.message,data.ok?"ok":"error");
    } catch(error){message("tokenResult",error.message,"error");}
    finally{controls.forEach(control=>control.disabled=false);}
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
    dashOverview = null;
    dashNotes = null;
    selectedRepo = repo.full_name || null;
    $("projectName").value = repo.name || "";
    $("description").value = repo.description || "";
    $("techStack").value = "";
    $("demoLink").value = repo.homepage || "";
    $("publishForm").repoVisibility.value = repo.private ? "private" : "public";
    $("updateExisting").checked = false;
    folder = "";
    $("folderPath").textContent = translate("Папка не выбрана");
    resetBranches();
    showReadme(null);
    message("publishMessage", "");
    showHome();
    setWizardStep(0);
    $("projectName").focus();
    if(selectedRepo) refreshHomeOverview(selectedRepo);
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
      if (canonical) actions.append(repoAction(translate("Открыть репозиторий"), () => openBrowse(canonical)));
      const fill = repoAction(translate("Заполнить форму"), () => fillProject(repo));
      fill.dataset.projectDependent = "true";
      actions.append(fill);
      if (canonical) actions.append(repoAction(translate("Обзор"), () => openRepoOverview(canonical)));
      if (saved) {
        const removeLocal = repoAction(translate("Удалить из библиотеки"), () => libraryWrite(async () => {
          if (!confirm(trFormat("Удалить «{0}» из библиотеки?", name))) return;
          try {
            await api(canonical ? `/repos?full_name=${encodeURIComponent(canonical)}` : `/repos/${encodeURIComponent(name)}`, { method: "DELETE" });
            await loadRepos(true);
          } catch (error) {
            message("libraryResult", error.message, "error");
          }
        }));
        removeLocal.dataset.libraryWrite = "true";
        actions.append(removeLocal);
        const removeRemote = repoAction(translate("Удалить с GitHub"), () => libraryWrite(async () => {
          if (!confirm(trFormat("Удалить репозиторий «{0}» с GitHub? Это действие нельзя отменить.", name))) return;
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
    libraryItems = [];
    librarySaved = saved;
    $("libraryReposList").replaceChildren();
    $("loadSavedReposBtn").setAttribute("aria-pressed", String(saved));
    $("loadUserReposBtn").setAttribute("aria-pressed", String(!saved));
    message("libraryResult", "Загружаем репозитории…");
    try {
      const result = await api(saved ? "/repos" : "/user-repos");
      if (request !== libraryRequest) return;
      message("libraryResult", "");
      const items = saved ? result : result.repos;
      if (!Array.isArray(items)) throw new Error(translate("Некорректный список репозиториев."));
      libraryItems = items;
      librarySaved = saved;
      applyLibraryFilter();
    } catch (error) {
      if (request === libraryRequest) message("libraryResult", error.message, "error");
    }
  }

  function renderRepoOverview(repo) {
    if (!repo || !Number.isSafeInteger(repo.id) || repo.id <= 0 ||
        typeof repo.full_name !== "string" || repo.full_name.toLowerCase() !== overviewTarget.toLowerCase() ||
        !repo.settings || !Array.isArray(repo.settings.topics)) {
      throw new Error(translate("Некорректный ответ обзора."));
    }
    overviewData = repo;
    dashOverview = repo;
    const settings = repo.settings;
    $("overviewRepoName").textContent = repo.full_name;
    $("overviewDescription").textContent = settings.description || translate("Описание не указано.");
    const stats = $("overviewStats");
    stats.replaceChildren();
    for (const [label, value] of [[translate("Звёзды"), repo.stars], [translate("Форки"), repo.forks],
          [translate("Issues (поиск)"), repo.open_issues], [translate("Размер, КиБ"), repo.size_kib]]) {
      const card = document.createElement("div");
      card.className = "overview-stat";
      const number = document.createElement("strong"), caption = document.createElement("span");
      number.textContent = Number.isFinite(value) ? value.toLocaleString("ru-RU") : "—";
      caption.className = "hint";
      caption.textContent = label;
      card.append(number, caption);
      stats.append(card);
    }
    $("overviewVisibility").textContent = ({private: translate("Закрытый"), public: translate("Публичный"), internal: translate("Внутренний")})[repo.visibility] || translate("Не указана");
    $("overviewLanguage").textContent = repo.language || translate("Не указан");
    $("overviewBranch").textContent = settings.default_branch || translate("Нет ветки");
    $("overviewCommit").textContent = repo.commit
      ? [repo.commit.sha?.slice(0, 12), repo.commit.title, repo.commit.date].filter(Boolean).join(" · ")
      : translate("Нет данных о коммите");
    $("overviewRelease").textContent = repo.release
      ? [repo.release.tag, repo.release.title, repo.release.draft ? translate("Черновик") : repo.release.prerelease ? "Pre-release" : ""].filter(Boolean).join(" · ")
      : translate("Нет данных о релизе");
    uiText($("overviewWarnings"), Array.isArray(repo.warnings) ? repo.warnings.join("\n") : "");
    $("overviewPermission").textContent = repo.can_edit
      ? translate("Изменения сохраняются на GitHub после подтверждения.")
      : translate("Настройки доступны только для просмотра.");
    $("overviewEditDescription").value = settings.description;
    $("overviewHomepage").value = settings.homepage;
    $("overviewTopics").value = settings.topics.join(", ");
    $("overviewDefaultBranch").value = settings.default_branch;
    $("overviewContent").hidden = false;
    renderDashboard();
  }

  async function loadRepoOverview() {
    if (!overviewTarget || overviewWriting || !$("repoOverviewModal").open) return;
    const target = overviewTarget, request = ++overviewRequest;
    overviewLoading = true;
    overviewData = null;
    dashOverview = null;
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
      ? trFormat("Сохранить настройки {0} и сменить основную ветку с «{1}» на «{2}»?", target, prior.settings.default_branch, desired.default_branch)
      : trFormat("Сохранить настройки репозитория {0}?", target))) return;
    overviewWriting = true;
    invalidatePreflight();
    syncControls();
    message("overviewResult", "Сохраняем настройки…");
    try {
      const result = await post(`/repos/settings?full_name=${encodeURIComponent(target)}`, {
        repository_id: prior.id, expected: prior.settings, desired, confirm_default_branch: changedBranch,
      });
      if (result.ok !== true || !result.settings) throw new Error(translate("Сохранение не подтверждено."));
      renderRepoOverview({...prior, settings: result.settings, commit: changedBranch ? null : prior.commit});
      message("overviewResult", "Настройки сохранены. Обновите обзор для актуальной статистики.", "ok");
    } catch (error) {
      // The write may have partially succeeded; require a fresh baseline.
      overviewData = null;
      message("overviewResult", translate(error.message) + translate(" Обновите обзор перед повтором."), "error");
    } finally {
      overviewWriting = false;
      invalidatePreflight();
      syncControls();
    }
  });

  function closeDialog(dialog) {
    if (dialog.id === "tokenModal" && tokenSaving) return;
    if (dialog.id === "profileModal" && (profileSaving || !confirmProfileDiscard())) return;
    if (dialog.id === "mergeModal" && (mergeState?.applying || mergeState?.picking)) return;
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
      if (dialog.id === "tokenModal" && tokenSaving) event.preventDefault();
      if (dialog.id === "profileModal" && (profileSaving || !confirmProfileDiscard())) event.preventDefault();
      if (dialog.id === "mergeModal" && (mergeState?.applying || mergeState?.picking)) event.preventDefault();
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
      content.textContent = translate("Не удалось безопасно отобразить предпросмотр.");
    }
    const theme = document.documentElement.dataset.theme === "dark" ? "dark" : "light";
    const head = $("readmePreviewHead").innerHTML; // статический шаблон, не содержимое README
    frame.srcdoc = `<!doctype html><html lang="${uiLanguage}" data-theme="${theme}"><head>${head}</head><body>${content.outerHTML}</body></html>`;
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
  $("projectName").addEventListener("input", () => { selectedRepo = null; dashOverview = null; resetBranches(); });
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
    showPage("libraryDrawer");
    $("librarySearch").value = "";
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
    folderLoading = true;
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
      folderLoading = false;
      working(false);
    }
  }

  let currentReleaseRepo = "";
  let currentReleaseTag = "";
  let releaseReadRequest = 0;
  let releaseTagsRequest = 0;
  let releaseResolveRequest = 0;
  let releaseResolving = false;
  const validReleaseRepo = name => typeof name === "string" && /^[A-Za-z0-9-]{1,39}\/[A-Za-z0-9_.-]{1,100}$/.test(name) && ![".", ".."].includes(name.split("/")[1]);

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

  async function openReleaseModal(repoName = "") {
    if (releaseWriting || releaseCreating || tokenSaving || $("releaseModal").open) return;
    // Заполняем поле полного имени репозитория
    releaseResolveRequest++;
    releaseResolving = false;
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
    if (validReleaseRepo(repoName)) {
      await loadReleaseTags();
      return;
    }
    const name = $("projectName").value.trim();
    if (!name) {
      await loadReleaseTags();
      return;
    }
    const request = ++releaseResolveRequest;
    const credential = accountRequest;
    const context = () => ({project_name: $("projectName").value.trim(), selected_repo: selectedRepo || "", folder});
    const snapshot = context();
    const contextMatches = () => credential === accountRequest && JSON.stringify(snapshot) === JSON.stringify(context());
    releaseResolving = true;
    syncControls();
    message("releaseTagsResult", "Определяем репозиторий…");
    const stillCurrent = () => request === releaseResolveRequest && $("releaseModal").open &&
      contextMatches() && !$("releaseRepoName").value;
    try {
      const result = await post("/repos/resolve-release-target", snapshot);
      if (!stillCurrent()) return;
      if (!validReleaseRepo(result.full_name) ||
          result.full_name.split("/")[1].toLowerCase() !== snapshot.project_name.toLowerCase())
        throw new Error(translate("Репозиторий не подтверждён."));
      currentReleaseRepo = result.full_name;
      $("releaseRepoName").value = currentReleaseRepo;
      await loadReleaseTags();
    } catch (error) {
      if (stillCurrent()) message("releaseTagsResult", error.message, "error");
    } finally {
      if (request === releaseResolveRequest) {
        releaseResolving = false;
        if ($("releaseModal").open && !contextMatches() && !$("releaseRepoName").value)
          message("releaseTagsResult", "Данные проекта изменились. Откройте релизы заново или укажите owner/repo вручную.");
        syncControls();
      }
    }
  }

  async function loadReleaseTags() {
    const list = $("releaseTagsList");
    const repo = currentReleaseRepo;
    const request = ++releaseTagsRequest;
    list.replaceChildren();
    if (!validReleaseRepo(repo)) {
      message("releaseTagsResult", "Укажите полное имя репозитория (owner/repo).");
      return;
    }
    message("releaseTagsResult", "Загружаем теги…");
    try {
      const { tags, error } = await api(`/repos/tags?full_name=${encodeURIComponent(repo)}`);
      if (request !== releaseTagsRequest || repo !== currentReleaseRepo || !$("releaseModal").open) return;
      if (error) {
        message("releaseTagsResult", error, "error");
        return;
      }
      message("releaseTagsResult", "");
      if (!tags.length) {
        list.textContent = translate("Тегов пока нет. Нажмите «Добавить релиз».");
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
        actions.append(releaseTagAction(translate("Файлы"), () => openReleaseAssets(t.name)));
        actions.append(releaseTagAction(translate("Создать релиз на теге"), () => openCreateReleaseModal(repo, t.name)));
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
      list.textContent = translate("Сначала выберите тег из списка выше.");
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
        list.textContent = translate("Файлов пока нет. Загрузите первый.");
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
          link.textContent = translate("Скачать");
          link.target = "_blank";
          link.rel = "noopener noreferrer";
          item.append(link);
        }
        if (Number.isSafeInteger(a.id) && a.id > 0) {
          const remove = releaseTagAction(translate("Удалить"), () => deleteReleaseAsset(repo, tag, a));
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
        message("releaseAssetsResult", translate(error.message) + translate(" Нажмите «Обновить», очередь сохранена."), "error");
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
    btn.textContent = translate("Сохраняем…");
    try {
      const result = await api(`/repos/releases/${encodeURIComponent(tag)}/body?full_name=${encodeURIComponent(repo)}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ body: editor.value }),
      });
      if (result.ok !== true) throw new Error(translate("Сохранение ChangeLog не подтверждено. Проверьте релиз."));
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
      label.textContent = trFormat("{0} · {1} КиБ", file.name, (file.size / 1024).toFixed(1));
      const remove = releaseTagAction(translate("Убрать"), () => {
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
        btn.textContent = trFormat("Загрузка {0}/{1}…", completed + 1, files.length);
        const form = new FormData();
        form.append("file", file);
        if (customName) form.append("asset_name", customName);
        const result = await api(`/repos/releases/${encodeURIComponent(tag)}/assets?full_name=${encodeURIComponent(repo)}`, {
          method: "POST", body: form,
        });
        if (result.ok !== true) throw new Error(translate("Загрузка не подтверждена."));
        completed++;
        if (revision === assetQueueRevision) {
          assetQueue = assetQueue.filter(item => item !== file);
          renderAssetQueue();
          syncControls();
        }
      }
      $("releaseAssetName").value = "";
      const refreshed = await loadReleaseAssets(tag);
      message("releaseAssetsResult", trFormat("Загружено файлов: {0} из {1}.", completed, files.length) +
        (refreshed ? "" : translate(" Список не обновлён. Нажмите «Обновить».")), refreshed ? "ok" : "error");
    } catch (error) {
      // Stop on uncertainty. Do not retry or overwrite an asset automatically.
      const refreshed = await loadReleaseAssets(tag);
      message("releaseAssetsResult", trFormat("Подтверждено: {0} из {1}. {2} Проверьте список файлов перед повтором.", completed, files.length, error.message) +
        (refreshed ? "" : translate(" Нажмите «Обновить», очередь сохранена.")), "error");
    } finally {
      releaseWriting = false;
      syncControls();
      btn.textContent = translate("Загрузить файлы");
    }
  }

  async function deleteReleaseAsset(repo, tag, asset) {
    if (releaseWriting || releaseCreating || libraryWriting || startPending || isActive(currentJob) ||
        repo !== currentReleaseRepo || tag !== currentReleaseTag || !$("releaseAssetsView").dataset.ready) return;
    if (!confirm(trFormat("Удалить файл «{0}» из релиза {1} репозитория {2}? Действие необратимо.", asset.name, tag, repo))) return;
    releaseWriting = true;
    syncControls();
    try {
      const query = new URLSearchParams({full_name: repo, name: asset.name});
      const result = await api(`/repos/releases/${encodeURIComponent(tag)}/assets/${asset.id}?${query}`, {method: "DELETE"});
      if (result.ok !== true) throw new Error(translate("Удаление не подтверждено."));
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
      openMerge("remote");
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
    btn.textContent = translate("Создаём…");
    try {
      const result = await post(`/repos/releases/${encodeURIComponent(tag)}?full_name=${encodeURIComponent(repo)}`, { tag_name: tag, body, use_existing_tag: reuse });
      if (result.ok !== true) throw new Error(translate("Создание релиза не подтверждено."));
      $("createReleaseModal").close();
      if ($("releaseModal").open && currentReleaseRepo === repo) {
        switchReleaseTab("tags");
        await loadReleaseTags();
        message("releaseTagsResult", trFormat("Релиз {0} создан.", tag), "ok");
      } else {
        message("publishMessage", trFormat("Релиз {0} создан в {1}.", tag, repo), "ok");
      }
    } catch (error) {
      message("createReleaseResult", error.message, "error");
    } finally {
      releaseCreating = false;
      syncControls();
      btn.textContent = translate("Создать релиз");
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
        if (typeof content !== "string") throw new Error(translate("Некорректный Markdown."));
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
    if ($("settingsUpdateBtn").disabled || $("updatesModal").open) return;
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
      if (typeof result.current !== "string" || typeof result.available !== "boolean") throw new Error(translate("Некорректный ответ проверки."));
      $("updatesCurrent").textContent = translate("Установленная версия: ") + result.current;
      if (!result.available) { message("updatesResult", "Более новая версия не найдена.", "ok"); return; }
      if (typeof result.version !== "string" || typeof result.notes !== "string") throw new Error(translate("Некорректные данные выпуска."));
      $("updatesVersion").textContent = result.version + (result.notes_truncated ? translate(" (заметки сокращены)") : "");
      renderPreview(result.notes, "updatesNotes", false);
      $("updatesDetails").hidden = false;
      const selection = result.selection;
      if (selection && selection.version === result.version && typeof selection.name === "string" &&
          /^[a-f0-9]{64}$/.test(selection.sha256) && Number.isSafeInteger(selection.size) && selection.size > 0 &&
          Number.isSafeInteger(selection.id) && /^[a-f0-9]{64}$/.test(result.proof) && Number.isSafeInteger(result.expires)) {
        state.receipt = {selection, proof: result.proof, expires: result.expires};
        $("updatesAsset").textContent = selection.name + " · " + selection.size.toLocaleString("ru-RU") + translate(" Б · SHA-256: ") + selection.sha256;
      } else {
        $("updatesAsset").textContent = typeof result.warning === "string" && result.warning ? result.warning : translate("Проверенный совместимый установщик недоступен.");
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
    if (!confirm(translate("Скачать ") + receipt.selection.name + translate("? Выберите папку сохранения. Установщик не будет запущен."))) return;
    state.downloading = true;
    syncUpdate();
    $("updatesSaved").textContent = "";
    message("updatesResult", "Выберите папку. После загрузки будет проверен SHA-256…");
    try {
      const result = await post("/updates/download", {...receipt, confirm: true});
      if (result.cancelled === true) { message("updatesResult", "Загрузка отменена."); return; }
      if (result.ok !== true || result.sha256 !== receipt.selection.sha256 || typeof result.path !== "string") throw new Error(translate("Сохранение не подтверждено."));
      $("updatesSaved").textContent = translate("Сохранён файл: ") + result.path;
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

  $("updatesCheckBtn").addEventListener("click", checkUpdates);
  $("updatesDownloadBtn").addEventListener("click", downloadUpdates);
  $("updatesModal").addEventListener("close", () => {
    if ($("updatesModal").open) return;
    updateRequest++;
    updateState = null;
    syncUpdate();
  });
  $("authorOpenBtn").addEventListener("click", async () => {
    if ($("authorOpenBtn").disabled) return;
    authorOpening = true;
    syncControls();
    try {
      const result = await post("/author/open", {});
      if (result.ok !== true) throw new Error(translate("Открытие браузера не подтверждено."));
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
    $("templatesSource").textContent = folder ? translate("Папка назначения: ") + folder : translate("Сначала выберите папку проекта.");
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
      if (folder !== state.source) throw new Error(translate("Папка изменилась. Откройте шаблоны заново."));
      if (!result.files || !Array.isArray(result.existing) ||
          !/^[a-f0-9]{64}$/.test(result.proof) || !Number.isSafeInteger(result.expires) ||
          Object.keys(result.files).length !== data.files.length ||
          data.files.some(name => typeof result.files[name] !== "string") ||
          result.existing.some(name => !data.files.includes(name))) throw new Error(translate("Некорректный результат."));
      state.receipt = {data, proof: result.proof, expires: result.expires, files: result.files, existing: result.existing};
      const select = $("templatesPreviewFile");
      select.replaceChildren();
      for (const name of data.files) {
        const option = document.createElement("option");
        option.value = name;
        option.textContent = name + (result.existing.includes(name) ? translate(" (существует)") : "");
        select.append(option);
      }
      $("templatesPreviewText").value = result.files[select.value];
      $("templatesExisting").textContent = result.existing.length ?
        translate("Уже существуют: ") + result.existing.join(", ") + translate(". Снимите их выбор и повторите предпросмотр.") : translate("Все выбранные файлы отсутствуют.");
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
    if (!confirm(translate("Создать в ") + state.source + translate(" файлы: ") + receipt.data.files.join(", ") + translate("? Существующие файлы не будут заменены."))) return;
    state.saving = true;
    syncTemplates();
    message("templatesResult", "Создаём файлы…");
    try {
      const result = await post("/templates/save", {data: receipt.data, proof: receipt.proof, expires: receipt.expires, confirm: true});
      if (result.ok !== true || !Array.isArray(result.created)) throw new Error(translate("Запись не подтверждена."));
      message("templatesResult", translate("Созданы: ") + result.created.join(", ") + translate(". README в редакторе не заменялся."), "ok");
      invalidatePreflight();
    } catch (error) {
      const known = Array.isArray(error.response?.created) &&
        new Set(error.response.created).size === error.response.created.length &&
        error.response.created.every(name => receipt.data.files.includes(name));
      const conflicts = Array.isArray(error.response?.existing) &&
        error.response.existing.every(name => receipt.data.files.includes(name)) ? error.response.existing : [];
      let detail = known ? (error.response.created.length ? translate(" Созданы: ") + error.response.created.join(", ") + "." : translate(" Новые файлы не созданы.")) :
        translate(" Проверьте папку: итог записи не подтверждён.");
      if (conflicts.length) detail += translate(" Уже существуют: ") + conflicts.join(", ") + ".";
      if (!known || error.response.created.length) invalidatePreflight();
      message("templatesResult", error.message + detail + translate(" Повторите предпросмотр."), "error");
    } finally {
      state.saving = false;
      state.receipt = null;
      $("templatesPreviewArea").hidden = true;
      syncTemplates();
    }
  }

  for (const tile of document.querySelectorAll("[data-stack]")) {
    tile.addEventListener("click", () => {
      openTemplates();
      if ($("templatesModal").open) {
        $("templatesStack").value = tile.dataset.stack;
        invalidateTemplates();
      }
    });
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
    $("changelogSource").textContent = state.source ? translate("Локальный источник: ") + state.source : translate("Сначала выберите папку проекта в главном окне.");
    $("changelogDestination").textContent = destination ? translate("Назначение: ") + destination.repo + " · " + destination.tag : translate("Локальный черновик: текст можно скопировать вручную.");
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
      if (!Array.isArray(result.refs) || typeof result.has_head !== "boolean") throw new Error(translate("Некорректный список ревизий."));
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
    if ($("changelogDraft").value && !confirm(translate("Заменить текущий черновик результатом генерации?"))) return;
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
          (result.base !== null && !/^(?:[a-f0-9]{40}|[a-f0-9]{64})$/.test(result.base))) throw new Error(translate("Некорректный результат генерации."));
      $("changelogDraft").value = result.body;
      $("changelogRange").textContent = (result.base ? result.base.slice(0, 12) : translate("Начало истории")) + " → " +
        result.target.slice(0, 12) + translate(" · Коммитов: ") + result.count;
      if (!$("changelogPreview").hidden) renderPreview(result.body, "changelogPreview", false);
      state.ready = true;
      dashNotes = {source: state.source, version: data.version, body: result.body,
        count: result.count, base: result.base, target: result.target};
      recordDashboardEvent(translate("Сформирован черновик ChangeLog ") + data.version);
      renderDashboard();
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
    if (!confirm(translate("Перенести черновик из выбранной локальной истории в ") + dest.repo + " · " + dest.tag +
        (state.before ? translate("? Текущее описание будет заменено.") : "?"))) return;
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
    if (generator?.ready && dashNotes?.source === generator.source) {
      dashNotes.body = $("changelogDraft").value;
      renderDashboard();
    }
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

  function validMergeConflicts(items) {
    return Array.isArray(items) && items.length <= 12000 && items.every(item => item &&
      typeof item.path === "string" && typeof item.kind === "string" &&
      ["blocked","local","remote"].includes(item.resolution));
  }

  function conflictLabel(item) {
    const kinds = {"text":translate("Пересекающиеся строки"),"add/add":translate("Оба добавили файл"),"modify/delete":translate("Изменение / удаление"),
      "binary-or-large":translate("Бинарный или большой файл"),"rename-ambiguous":translate("Неоднозначное переименование")};
    return item.path + " · " + (kinds[item.kind] || translate("Конфликт")) + " · " +
      ({local:translate("Приоритет A"),remote:translate("Приоритет B"),blocked:translate("Заблокирован")})[item.resolution];
  }

  function renderMergeList(id, items, formatter, empty) {
    const list = $(id);
    list.replaceChildren();
    for (const item of items.slice(0, 4000)) {
      const li = document.createElement("li"); li.textContent = formatter(item); list.append(li);
    }
    if (!items.length) { const li = document.createElement("li"); li.textContent = empty; list.append(li); }
    if (items.length > 4000) { const li = document.createElement("li"); li.textContent = translate("Показаны первые 4000 записей."); list.append(li); }
  }

  function mergeData() {
    const tickets = mergeState?.tickets || {};
    return {left:tickets.left?.path || "",right:tickets.right?.path || "",
      left_revision:$("mergeLeftRevision").value.trim(),right_revision:$("mergeRightRevision").value.trim(),
      policy:$("mergePolicy").value,allow_unrelated:$("mergeUnrelated").checked,
      destination:tickets.destination?.path || "",name:$("mergeName").value.trim()};
  }

  function syncMerge() {
    const state = mergeState;
    const active = state && $("mergeModal").open;
    const locked = !active || state.loading || state.applying || state.picking;
    const remote = $("mergeMode").value === "remote";
    $("mergeLocal").hidden = remote;
    $("mergeRemote").hidden = !remote;
    for (const id of ["mergeMode","mergePolicy","mergeUnrelated","mergeLeftBtn","mergeRightBtn","mergeDestinationBtn",
                       "mergeLeftRevision","mergeRightRevision","mergeName"]) $(id).disabled = locked;
    const data = mergeData();
    $("mergePreviewBtn").disabled = locked || (remote ?
      !folder || !$("projectName").value.trim() || !$("repoBranch").value.trim() || isActive(currentJob) || startPending :
      !data.left || !data.right || !data.destination || !data.name || !data.left_revision || !data.right_revision);
    $("mergeApplyBtn").disabled = locked || remote || !state.receipt || !$("mergeConfirmHistory").checked ||
      isActive(currentJob) || startPending;
    $("mergeRemoteTarget").textContent = (folder || translate("Папка не выбрана")) + " → " +
      ($("projectName").value.trim() || translate("репозиторий не выбран")) + " / " + ($("repoBranch").value.trim() || translate("ветка не выбрана"));
  }

  function invalidateMerge() {
    if (!mergeState || mergeState.applying || mergeState.loading || mergeState.picking) return;
    mergeState.receipt = null;
    $("mergePlan").hidden = true;
    $("mergeConfirmHistory").checked = false;
    $("mergeSaved").textContent = "";
    message("mergeResult","");
    syncMerge();
  }

  function openMerge(mode="local") {
    if (!sessionSecret || $("mergeBtn").disabled || $("mergeModal").open) return;
    mergeState = {tickets:{},loading:false,applying:false,picking:false,receipt:null};
    mergeRequest++;
    $("mergeMode").value = mode;
    $("mergePolicy").value = "stop";
    $("mergeUnrelated").checked = false;
    $("mergeLeftRevision").value = $("mergeRightRevision").value = "WORKTREE";
    $("mergeName").value = "merged-project";
    for (const key of ["Left","Right","Destination"]) $("merge"+key+"Path").textContent = translate("Не выбрана");
    for (const key of ["Left","Right"]) {
      const list = $("merge"+key+"Refs"); list.replaceChildren();
      for (const ref of ["WORKTREE","HEAD"]) { const option = document.createElement("option");option.value=ref;list.append(option); }
    }
    $("mergePlan").hidden = true;
    $("mergeConfirmHistory").checked = false;
    $("mergeSaved").textContent = "";
    message("mergeResult","");
    $("mergeModal").showModal();
    syncMerge();
  }

  async function pickMergeFolder(key) {
    const state = mergeState;
    if (!state || state.picking || state.loading || state.applying) return;
    const cap = key[0].toUpperCase()+key.slice(1), request = ++mergeRequest;
    state.picking = true;
    syncMerge();
    try {
      const ticket = await post("/merge/select-folder",{});
      if (mergeState !== state || request !== mergeRequest || !$("mergeModal").open || ticket.cancelled) return;
      if (typeof ticket.path !== "string" || !ticket.path || !/^[a-f0-9]{64}$/.test(ticket.proof) || !Number.isSafeInteger(ticket.expires))
        throw new Error(translate("Выбор папки не подтверждён."));
      state.tickets[key] = {path:ticket.path,proof:ticket.proof,expires:ticket.expires};
      $("merge"+cap+"Path").textContent = ticket.path;
      state.receipt = null; $("mergePlan").hidden = true; $("mergeConfirmHistory").checked = false;
      if (key !== "destination") {
        const list = $("merge"+cap+"Refs"); list.replaceChildren();
        $("merge"+cap+"Revision").value = "WORKTREE";
        const values = ["WORKTREE","HEAD"];
        try {
          const refs = await post("/changelog/refs",{folder:ticket.path});
          if (Array.isArray(refs.refs)) values.push(...refs.refs.filter(r => typeof r.ref === "string").map(r => r.ref));
        } catch { /* Plain folders have no Git refs. */ }
        if (mergeState !== state || request !== mergeRequest || !$("mergeModal").open) return;
        for (const ref of values) { const option=document.createElement("option");option.value=ref;list.append(option); }
      }
      message("mergeResult","");
    } catch (error) { if (mergeState === state) message("mergeResult",error.message,"error"); }
    finally { if (mergeState === state && request === mergeRequest) { state.picking=false;syncMerge(); } }
  }

  async function previewMerge() {
    if ($("mergePreviewBtn").disabled) return;
    if ($("mergeMode").value === "remote") {
      if (!confirm(translate("Подготовить слияние с существующей веткой GitHub? Публикация будет выполнена только после отдельного подтверждения."))) return;
      $("updateExisting").checked = true;
      invalidatePreflight();
      autoMerge = {policy:$("mergePolicy").value,allow_unrelated:$("mergeUnrelated").checked};
      reviewRequired = true;
      $("mergeModal").close();
      showHome();
      setWizardStep(3);
      syncControls();
      openReview();
      return;
    }
    const state=mergeState, request=++mergeRequest, data=mergeData();
    const tickets={...state.tickets};
    state.loading=true;state.receipt=null;
    $("mergePlan").hidden=true;$("mergeConfirmHistory").checked=false;
    syncMerge();message("mergeResult","Готовим изолированный снимок…");
    try {
      const result=await post("/merge/preview",{data,tickets});
      if (mergeState!==state || request!==mergeRequest || !$("mergeModal").open) return;
      if (typeof result.blocked!=="boolean" || !validMergeConflicts(result.conflicts) ||
          !Array.isArray(result.changes) || result.changes.length>8000 ||
          result.changes.some(item=>!item || typeof item.path!=="string" || !["added","modified","deleted"].includes(item.status)) ||
          !(result.base===null || isOid(result.base))) throw new Error(translate("Некорректный план слияния."));
      if (!result.blocked) {
        if (!isOid(result.tree) || !/^[a-f0-9]{64}$/.test(result.stamp) || !/^[a-f0-9]{64}$/.test(result.proof) ||
            !Number.isSafeInteger(result.expires) || !Number.isSafeInteger(result.file_count)) throw new Error(translate("Результат слияния не подтверждён."));
        state.receipt={data,tickets,stamp:result.stamp,proof:result.proof,expires:result.expires};
        state.outputName=typeof result.output_name==="string"?result.output_name:data.name;
      }
      $("mergeSummary").textContent=translate("База: ")+(result.base?.slice(0,12)||translate("нет (независимые истории)"))+
        " · A: "+(result.left_head?.slice(0,12)||translate("рабочие файлы"))+" · B: "+(result.right_head?.slice(0,12)||translate("рабочие файлы"))+
        (result.blocked?"":translate(" · Итоговых файлов: ")+result.file_count+translate(" · Дерево ")+result.tree.slice(0,12));
      renderMergeList("mergeConflicts",result.conflicts,conflictLabel,translate("Конфликтов нет."));
      renderMergeList("mergeChanges",result.changes,item=>({added:"+",modified:"~",deleted:"−"})[item.status]+" "+item.path,translate("Нет изменений относительно B."));
      $("mergePlan").hidden=false;
      message("mergeResult",result.blocked?"Есть неразрешимые конфликты. Измените стратегию или источники.":translate("План готов. Результат: ")+state.outputName+translate(". Проверьте перед созданием."),result.blocked?"error":"ok");
    } catch(error) {
      if (mergeState===state && request===mergeRequest) message("mergeResult",error.message,"error");
    } finally { if (mergeState===state && request===mergeRequest) {state.loading=false;syncMerge();} }
  }

  async function applyMerge() {
    if ($("mergeApplyBtn").disabled) return;
    const state=mergeState, receipt=state.receipt;
    if (JSON.stringify(mergeData())!==JSON.stringify(receipt.data)) {invalidateMerge();return;}
    if (!confirm(translate("Создать результат слияния ")+state.outputName+translate(" в ")+receipt.data.destination+translate("? Исходники останутся без изменений."))) return;
    state.applying=true;syncMerge();message("mergeResult","Повторно проверяем и создаём объединённый проект…");
    try {
      const result=await post("/merge/apply",{...receipt,confirm:true,confirm_history:true});
      if(result.ok!==true || typeof result.path!=="string" || !isOid(result.commit) || !isOid(result.tree)) throw new Error(translate("Создание не подтверждено."));
      $("mergeSaved").textContent=result.path+translate(" · Коммит ")+result.commit.slice(0,12);
      message("mergeResult",state.outputName===receipt.data.name?"Новый объединённый проект создан. Его можно выбрать в форме публикации.":"ZIP с объединённым проектом и Git-историей создан. Распакуйте в отдельную папку.","ok");
      recordDashboardEvent("Создан объединённый локальный проект");
    } catch(error) {
      message("mergeResult",translate(error.message)+translate(" Повторите предпросмотр перед следующей попыткой."),"error");
    } finally {state.applying=false;state.receipt=null;$("mergeConfirmHistory").checked=false;syncMerge();}
  }

  activate("mergeBtn",()=>openMerge());
  activate("changesMergeBtn",()=>{$("changesModal").close();openMerge("remote");});
  for (const key of ["left","right","destination"]) activate("merge"+key[0].toUpperCase()+key.slice(1)+"Btn",()=>pickMergeFolder(key));
  activate("mergePreviewBtn",previewMerge);
  activate("mergeApplyBtn",applyMerge);
  for (const id of ["mergeMode","mergePolicy","mergeUnrelated","mergeLeftRevision","mergeRightRevision","mergeName"]) $(id).addEventListener("input",invalidateMerge);
  $("mergeConfirmHistory").addEventListener("input",syncMerge);
  $("mergeModal").addEventListener("close",()=>{if(!$("mergeModal").open){mergeRequest++;mergeState=null;syncMerge();}});

  function recordDashboardEvent(text) {
    dashEvents.unshift({text, time: new Date().toLocaleTimeString("ru-RU", {hour:"2-digit", minute:"2-digit"})});
    dashEvents = dashEvents.slice(0, 5);
    renderDashboardEvents();
  }

  function renderDashboardEvents() {
    const list = $("dashActivity");
    list.replaceChildren();
    if (!dashEvents.length) {
      const item=document.createElement("li");item.textContent=translate("Операций пока нет.");list.append(item);
    }
    for (const event of dashEvents) {
      const item = document.createElement("li");
      item.textContent = event.time + " · " + translate(event.text);
      list.append(item);
    }
  }

  function renderDashboard() {
    const set = (id, value) => { $(id).textContent = value === null || value === undefined || value === "" ? "—" : String(value); };
    const repo = selectedRepo && dashOverview?.full_name?.toLowerCase() === selectedRepo.toLowerCase() ? dashOverview : null;
    const changes = dashReview?.revision === projectRevision ? dashReview : null;
    const notes = folder && dashNotes?.source === folder ? dashNotes : null;
    const status = preflightResult.dataset.state;
    const name = $("projectName").value.trim();
    const target = selectedRepo || (currentJob?.state==="succeeded" && startAttempt && currentJob.request_id===startAttempt.requestId && snapshotIsCurrent(startAttempt.data,startAttempt.revision) ? publishedRepoFullName : null);
    set("heroProjectName", name || translate("Публикация проекта"));
    $("heroProjectContext").hidden = !target;
    $("heroProjectContext").textContent = target || "";
    $("repositorySummary").hidden = !folder && !target && !name;
    $("repositoryStats").hidden = !repo;
    $("releaseSummary").hidden = !notes;
    filterNavigation();
    set("metaRepo",target?.split("/")[1] || name);
    set("metaOwner",target?.split("/")[0]);
    set("metaVisibility",repo?.visibility ? translate(({public:"Публичный",private:"Закрытый",internal:"Внутренний"})[repo.visibility]||"Не указана") : null);
    set("metaBranch",folder||target?$("repoBranch").value.trim():null);
    set("metaCommit",repo?.commit ? [repo.commit.sha?.slice(0,12),repo.commit.title].filter(Boolean).join(" · ") : null);
    $("metaStatus").dataset.state=status||"info";
    set("metaStatus",translate(status==="ok"?"Проверка пройдена":status==="warning"?"Есть предупреждения":status==="error"?"Проверка не пройдена":"Проверка не выполнена"));
    set("dashDefaultBranch", repo?.settings?.default_branch);
    set("dashLatestRelease", repo?.release?.tag);
    set("dashIssues", repo?.open_issues);
    set("dashStars", repo?.stars);
    set("dashForks", repo?.forks);
    set("dashSize", repo?.size_kib);
    set("dashReviewState", translate(changes ? "Последний проверенный снимок; перед отправкой повторная проверка" : "Снимок ещё не проверен"));
    for (const [id,key] of [["dashFileCount","total"],["dashAdded","added"],["dashModified","modified"],["dashDeleted","deleted"]]) set(id, changes?.[key]);
    set("dashNotes", notes?.body?.slice(0,12000) || translate("Черновик ещё не сформирован."));
    set("dashReleaseTarget", notes?.version || translate("Версия не задана"));
    set("dashReleaseFiles", notes?.count);
    set("dashNotesRange", notes ? (notes.base?.slice(0,12) || translate("Начало истории")) + " → " + notes.target.slice(0,12) : null);
    set("dashSelection", reviewReceipt && changes ? reviewReceipt.selected.length + translate(" из ") + changes.total : translate("Не подтверждён"));
    $("dashStepRepo").dataset.done = String(!!folder && !!name);
    $("dashStepSettings").dataset.done = String(!!folder && !!name && wizardStep > 1);
    $("dashStepNotes").dataset.done = String(!!notes);
    $("dashStepScan").dataset.done = String((status === "ok" || status === "warning") && (!reviewRequired || !!reviewReceipt));
    const succeeded = currentJob?.state === "succeeded" && startAttempt && currentJob.request_id === startAttempt.requestId && snapshotIsCurrent(startAttempt.data,startAttempt.revision);
    $("dashStepPublish").dataset.done = $("dashStepResult").dataset.done = String(!!succeeded);
  }

  // The wizard only controls presentation. The existing publication state machine
  // remains the sole authority for cancellation, success and request recovery.
  function syncWizard() {
    const locked = startPending || isActive(currentJob);
    if (locked) wizardStep = 4;
    else if (wizardStep === 4) wizardStep = 3; // rejected or fenced start
    const focused = document.activeElement;
    const changed = wizardRenderedStep !== wizardStep;
    wizardRenderedStep = wizardStep;
    for (const panel of document.querySelectorAll("[data-wizard-panel]")) {
      panel.hidden = !panel.dataset.wizardPanel.split(" ").includes(String(wizardStep));
    }
    for (const button of document.querySelectorAll("[data-wizard-step]")) {
      const step = Number(button.dataset.wizardStep);
      button.disabled = locked || step >= 4;
      if (step === wizardStep) button.setAttribute("aria-current", "step");
      else button.removeAttribute("aria-current");
    }
    $("wizardNavigation").hidden = wizardStep === 4;
    $("wizardBackBtn").hidden = wizardStep === 0 || wizardStep >= 4;
    $("wizardNextBtn").hidden = wizardStep === 3 || wizardStep === 4;
    publishBtn.hidden = wizardStep !== 3;
    uiText($("wizardNextBtn"), wizardStep === 5 ? "К проекту" : "Далее");
    const runningLabel = {
      validating: "Проверка данных", running: "Подготовка проекта",
      cancelling: "Отмена публикации", committing: "Операция на GitHub"
    }[currentJob?.state];
    uiText($("wizardRunState"), runningLabel || "Ожидаем подтверждение сервера");
    const resultLabel = {
      succeeded: "Проект опубликован", cancelled: "Публикация отменена",
      failed: "Публикация не выполнена", conflict: "Конфликт публикации",
      uncertain: "Результат требует проверки"
    }[currentJob?.state];
    uiText($("wizardResultState"), resultLabel || "Результат публикации");
    $("wizardResultState").dataset.state = currentJob?.state || "";
    $("forgeDashboard").dataset.step = String(wizardStep);
    if (currentPage === "homePage" && !document.querySelector("dialog[open]") &&
        changed && focused && (focused === document.body || focused.closest("#forgeDashboard,.forge-steps"))) {
      document.querySelector(".wizard-panel:not([hidden]) h2")?.focus();
    }
  }

  function setWizardStep(step, focus = false) {
    if (startPending || isActive(currentJob) || !Number.isInteger(step) || step < 0 || step > 3) return;
    if (wizardStep === 5 && step !== 5) message("publishMessage", "");
    wizardStep = step;
    syncWizard();
    renderDashboard();
    if (focus && currentPage === "homePage") {
      document.querySelector(".wizard-panel:not([hidden]) h2")?.focus();
    }
  }

  for (const button of document.querySelectorAll("[data-wizard-step]")) {
    button.addEventListener("click", () => setWizardStep(Number(button.dataset.wizardStep), true));
  }
  activate("wizardBackBtn", () => setWizardStep(wizardStep - 1, true));
  activate("wizardNextBtn", () => setWizardStep(wizardStep === 5 ? 0 : wizardStep + 1, true));

  const pageTitles = {homePage:"Главная", settingsPage:"Настройки", libraryDrawer:"Библиотека", reposPage:"Репозитории"};
  const pageNavigation = {homePage:"dashboard", settingsPage:"app-settings", libraryDrawer:"library", reposPage:"repos"};
  function showPage(page) {
    if (!Object.hasOwn(pageTitles, page)) return;
    currentPage = page;
    for (const id of Object.keys(pageTitles)) $(id).hidden = id !== page;
    for (const button of $("forgeNav").querySelectorAll("[data-nav]")) {
      if (button.dataset.nav === pageNavigation[page]) {
        button.setAttribute("aria-current", "page");
        button.hidden = false;
      } else button.removeAttribute("aria-current");
    }
    $("sectionTitle").textContent = translate(pageTitles[page]);
    document.querySelector("body > main.wrap").scrollTop = 0;
  }
  function showHome() { showPage("homePage"); }
  function openSettings() {
    showPage("settingsPage");
    renderAccountList();
  }
  activate("appSettingsBtn", openSettings);
  activate("accountSwitchBtn", () => {
    openSettings();
    $("settingsAccounts").focus();
  });
  activate("settingsUpdateBtn", openUpdate);
  activate("openReposBtn", () => openBrowse());
  $("librarySearch").addEventListener("input", applyLibraryFilter);
  function applyLibraryFilter() {
    const query = $("librarySearch").value.trim().toLocaleLowerCase();
    const filtered = libraryItems.filter(repo => (canonicalRepo(repo) || repo.name || "").toLocaleLowerCase().includes(query));
    renderRepos(filtered, librarySaved);
    if (query && !filtered.length && libraryItems.length) message("libraryResult", "Совпадений нет.");
    else if (filtered.length) message("libraryResult", "");
  }

  const searchHidden = window.matchMedia("(max-width:740px), (max-height:560px)");
  const menuLabels = $("menuLabels");
  function collapseMenu() {
    menuLabels.setAttribute("aria-expanded", "false");
  }
  menuLabels.addEventListener("click", () => {
    const expanded = menuLabels.getAttribute("aria-expanded") === "true";
    menuLabels.setAttribute("aria-expanded", String(!expanded));
  });
  document.addEventListener("click", event => {
    if (!event.composedPath().includes(menuLabels)) collapseMenu();
  });
  document.addEventListener("focusin", event => {
    if (!event.composedPath().includes(menuLabels.parentElement)) collapseMenu();
  });
  document.addEventListener("keydown", event => {
    if (event.key === "Escape" && menuLabels.getAttribute("aria-expanded") === "true") {
      collapseMenu();
      menuLabels.focus();
    }
  });
  window.matchMedia("(max-width:1090px)").addEventListener("change", collapseMenu);
  searchHidden.addEventListener("change", () => {
    if (searchHidden.matches) {
      $("forgeSearch").value = "";
      filterNavigation();
    }
  });

  function forgeSettings() {
    if (sessionSecret && selectedRepo) openRepoOverview(selectedRepo);
  }

  document.querySelector('[data-nav="dashboard"]').addEventListener("click", showHome);
  activate("repositorySettings", forgeSettings);
  for (const button of $("forgeNav").querySelectorAll("button")) {
    button.setAttribute("aria-label", button.textContent.trim());
    button.title = button.textContent.trim();
  }
  function filterNavigation() {
    const query = $("forgeSearch").value.trim().toLocaleLowerCase(uiLanguage);
    for (const button of $("forgeNav").querySelectorAll("button")) {
      if (button.id === "reviewChangesBtn") continue;
      button.hidden = (button.id === "repositorySettings" && !selectedRepo) ||
        !button.textContent.toLocaleLowerCase(uiLanguage).includes(query);
    }
  }
  $("forgeSearch").addEventListener("input", filterNavigation);
  document.addEventListener("keydown", event => {
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k" && !searchHidden.matches && !document.querySelector("dialog[open]")) {
      event.preventDefault();
      $("forgeSearch").focus();
    }
  });

  function openBrowse(target = null) {
    if (!sessionSecret || !accountReady || accountChanging) return;
    showPage("reposPage");
    if (target && validReleaseRepo(target)) {
      browseTarget = target;
      loadBrowse(target);
    } else {
      browseRequest++;
      browseTarget = null; browseData = null;
      $("repoBrowseContent").hidden = true;
      $("repoBrowseName").textContent = translate("Репозиторий не выбран");
      $("repoBrowseDescription").textContent = "";
      $("repoBrowseSearch").value = "";
      message("repoBrowseResult", "");
    }
    loadBrowseList(true);
  }

  function renderBrowseList() {
    const list = $("repoBrowseList"), query = $("repoBrowseSearch").value.trim().toLocaleLowerCase();
    list.replaceChildren();
    for (const repo of browseItems) {
      if (!validReleaseRepo(repo.full_name) || !repo.full_name.toLocaleLowerCase().includes(query)) continue;
      const button = repoAction(repo.full_name, () => {
        browseTarget = repo.full_name;
        loadBrowse(browseTarget);
        renderBrowseList();
      });
      button.classList.add("repo-browser-item");
      if (browseTarget?.toLowerCase() === repo.full_name.toLowerCase()) button.setAttribute("aria-current","true");
      list.append(button);
    }
    if (!list.childElementCount) {
      const empty = document.createElement("p"); empty.className="hint";
      empty.textContent = translate(query ? "Совпадений нет." : "В аккаунте нет репозиториев.");
      list.append(empty);
    }
    $("repoBrowseMore").hidden = !browseMore;
  }

  async function loadBrowseList(reset) {
    const request = ++browseListRequest, credential = accountGeneration;
    if (reset) {
      browseItems = []; browsePageNumber = 1; browseMore = false;
      $("repoBrowseList").replaceChildren();
    }
    const page = browsePageNumber;
    $("repoBrowseMore").disabled = true;
    message("repoBrowseListResult", "Загружаем репозитории…");
    try {
      const result = await api("/repos/browse-list?page=" + page);
      if (request !== browseListRequest || credential !== accountGeneration) return;
      if (!Array.isArray(result.repos) || result.repos.length > 50 || typeof result.more !== "boolean") throw new Error(translate("Некорректный список репозиториев."));
      const prior = new Set(browseItems.map(repo=>repo.full_name?.toLowerCase()));
      browseItems.push(...result.repos.filter(repo=>validReleaseRepo(repo.full_name)&&!prior.has(repo.full_name.toLowerCase())));
      browseMore = result.more && page < 100;
      browsePageNumber = page + 1;
      renderBrowseList();
      message("repoBrowseListResult", "");
    } catch (error) {
      if (request === browseListRequest) message("repoBrowseListResult", error.message, "error");
    } finally { if (request === browseListRequest) syncControls(); }
  }

  function renderBrowse(result) {
    const repo = result.repo;
    if (!repo || !validReleaseRepo(repo.full_name) || repo.full_name.toLowerCase() !== browseTarget.toLowerCase() ||
        !Number.isSafeInteger(repo.id) || !Array.isArray(result.branches) || !Array.isArray(result.items) ||
        result.items.length > 1000 || typeof result.path !== "string" ||
        typeof result.branch !== "string" || !["files","commits","releases"].includes(result.view) ||
        !(result.head === null || isOid(result.head)) ||
        !(result.text === null || typeof result.text === "string")) throw new Error(translate("Некорректный ответ просмотра репозитория."));
    browseData = result;
    $("repoBrowseName").textContent = repo.full_name;
    $("repoBrowseDescription").textContent = repo.description || "";
    $("repoBrowseVisibility").textContent = translate(({public:"Публичный",private:"Закрытый",internal:"Внутренний"})[repo.visibility] || "Не указана");
    $("repoBrowseLanguage").textContent = repo.language || "—";
    $("repoBrowseHead").textContent = result.head?.slice(0,12) || "—";
    $("repoBrowseBranch").value = result.branch;
    const choices = $("repoBrowseBranches"); choices.replaceChildren();
    for (const branch of result.branches) if (typeof branch === "string") {
      const option = document.createElement("option");option.value = branch;choices.append(option);
    }
    for (const [view, tab, panel] of [["files","repoFilesTab","repoFilesPanel"],["commits","repoCommitsTab","repoCommitsPanel"],["releases","repoReleasesTab","repoReleasesPanel"]]) {
      $(tab).setAttribute("aria-pressed", String(view === result.view));$(panel).hidden = view !== result.view;
    }
    $("repoBrowsePath").textContent = "/" + result.path;
    $("repoBrowseUp").disabled = !result.path;
    $("repoBrowseFileText").hidden = result.text === null;
    $("repoBrowseFileText").textContent = result.text ?? "";
    const list = $(result.view === "files" ? "repoBrowseFiles" : result.view === "commits" ? "repoCommitsPanel" : "repoReleasesPanel");
    list.replaceChildren();
    for (const item of result.items) {
      if (!item || typeof item !== "object") continue;
      if (result.view === "files" && typeof item.name === "string") {
        const name = item.name, row = document.createElement("div");row.className="repo-browser-item";
        const button = repoAction((item.kind==="dir"?"📁 ":"") + name, () => loadBrowse(browseTarget,result.branch,[result.path,name].filter(Boolean).join("/"),"files"));
        button.disabled = item.kind !== "dir" && item.kind !== "file" || item.kind==="file" && (!Number.isSafeInteger(item.size)||item.size>262144);
        row.append(button);
        const info=document.createElement("small");info.textContent=item.kind==="unsupported"?translate("Не поддерживается"):item.kind==="file"&&Number.isFinite(item.size)?item.size+" B":"";
        row.append(info);list.append(row);
      } else if (result.view === "commits" && isOid(item.sha)) {
        const row=document.createElement("div");row.className="repo-browser-item";
        row.textContent=item.sha.slice(0,12)+" · "+(typeof item.title==="string"?item.title:"");list.append(row);
      } else if (result.view==="releases" && typeof item.tag==="string") {
        const row=document.createElement("div");row.className="repo-browser-item";
        row.textContent=item.tag+" · "+(typeof item.title==="string"?item.title:"")+(item.draft?" · "+translate("Черновик"):"")+(item.prerelease?" · Pre-release":"");list.append(row);
      }
    }
    if (!result.items.length && result.text===null) {
      const empty=document.createElement("p");empty.className="hint";empty.textContent=translate("Нет данных.");list.append(empty);
    }
    $("repoBrowseContent").hidden=false;
    message("repoBrowseResult", result.limited || result.branches_limited ? "Показана первая часть списка; ветку можно ввести вручную." : "");
    syncControls();
  }

  async function loadBrowse(target, branch="", path="", view="files") {
    if (!validReleaseRepo(target) || accountChanging) return;
    const request=++browseRequest, credential=accountGeneration;
    browseTarget=target; browseData=null;
    $("repoBrowseContent").hidden=true;
    $("repoBrowseName").textContent=target;
    $("repoBrowseDescription").textContent="";
    message("repoBrowseResult","Загружаем репозиторий…");
    syncControls();
    try {
      const query=new URLSearchParams({full_name:target,branch,path,view});
      const result=await api("/repos/browse?"+query);
      if(request!==browseRequest||credential!==accountGeneration||browseTarget!==target) return;
      renderBrowse(result);
    } catch(error) {
      if(request===browseRequest) {
        message("repoBrowseResult",error.message,"error");
        // Preserve the last successful snapshot as a navigable read-only state on a failed path.
        $("repoBrowseContent").hidden=true;
      }
    } finally { if(request===browseRequest) syncControls(); }
  }

  $("repoBrowseSearch").addEventListener("input",renderBrowseList);
  activate("repoBrowseMore",()=>loadBrowseList(false));
  activate("repoBrowseRefresh",()=>{loadBrowseList(true);if(browseTarget)loadBrowse(browseTarget);});
  activate("repoBrowseUse",()=>{
    if(!browseData||$("repoBrowseUse").disabled)return;
    const selected=browseData;
    fillProject(selected.repo);
    $("repoBranch").value=selected.branch;
    invalidatePreflight();
  });
  activate("repoBrowseSettings",()=>{if(browseData)openRepoOverview(browseData.repo.full_name);});
  activate("repoBrowseBranchGo",()=>{if(browseData)loadBrowse(browseTarget,$("repoBrowseBranch").value.trim(),"","files");});
  activate("repoBrowseUp",()=>{if(browseData)loadBrowse(browseTarget,browseData.branch,browseData.path.split("/").slice(0,-1).join("/"),"files");});
  for(const [id,view] of [["repoFilesTab","files"],["repoCommitsTab","commits"],["repoReleasesTab","releases"]])
    activate(id,()=>{if(browseData)loadBrowse(browseTarget,browseData.branch,"",view);});

  let homeOverviewRequest=0;
  async function refreshHomeOverview(target) {
    const request=++homeOverviewRequest, credential=accountGeneration;
    if(!validReleaseRepo(target)) return;
    dashOverview=null;renderDashboard();
    try {
      const result=await api("/repos/overview?full_name="+encodeURIComponent(target));
      if(request!==homeOverviewRequest||credential!==accountGeneration||selectedRepo?.toLowerCase()!==target.toLowerCase())return;
      if(result.repo?.full_name?.toLowerCase()!==target.toLowerCase())return;
      dashOverview=result.repo;
      renderDashboard();
    } catch { /* Leave unavailable data blank, never invent a value. */ }
  }

  function validAccount(value) {
    return value && Number.isSafeInteger(value.id) && value.id > 0 &&
      typeof value.login === "string" && /^[A-Za-z0-9-]{1,39}$/.test(value.login);
  }

  function renderAccount() {
    $("accountName").textContent = account?.name || translate("Аккаунт GitHub");
    $("accountLogin").textContent = account ? "@" + account.login : translate("Не подключён");
    $("topAccount").textContent = $("accountLogin").textContent;
    $("accountBio").textContent = account?.bio || "";
    $("accountBio").hidden = !account?.bio;
    const details = $("accountDetails");
    details.replaceChildren();
    details.hidden = !account;
    if (account) {
      for (const [label, key] of [[translate("Компания"),"company"],[translate("Местоположение"),"location"],[translate("Сайт"),"blog"],
          ["X / Twitter","twitter_username"],[translate("Публичные репозитории"),"public_repos"],
          [translate("Публичные Gists"),"public_gists"],[translate("Подписчики"),"followers"],[translate("Подписки"),"following"],[translate("На GitHub с"),"created_at"]]) {
        const value = account[key];
        if (typeof value !== "string" && typeof value !== "number") continue;
        if (value === "") continue;
        const dt = document.createElement("dt"), dd = document.createElement("dd");
        dt.textContent = label;
        dd.textContent = key === "created_at" ? String(value).slice(0,10) : String(value);
        details.append(dt,dd);
      }
    }
    syncProfile();
  }

  function syncProfile() {
    const ready = !!sessionSecret && accountReady && !accountChanging && !tokenSaving && !profileSaving;
    $("accountRefreshBtn").disabled = !ready || accountLoading;
    $("profileBtn").disabled = !ready || !account || accountLoading;
    $("profileReloadBtn").disabled = !ready || profileLoading || !account;
    const edit = ready && !profileLoading && !!profileReceipt;
    $("profileReadmeEditor").readOnly = !edit;
    $("profileConfirm").disabled = !edit;
    $("profilePreviewBtn").disabled = !edit;
    $("profileSaveBtn").disabled = !edit || !$("profileConfirm").checked ||
      $("profileReadmeEditor").value === profileReceipt?.original ||
      isActive(currentJob) || startPending || releaseCreating || releaseWriting || libraryWriting || overviewWriting;
  }

  async function loadAccount() {
    if (!sessionSecret || tokenSaving || profileSaving) return;
    const request = ++accountRequest;
    accountLoading = true; account = null;
    profileRequest++; profileReceipt = null; profileLoading = false;
    renderAccount();
    message("accountResult", "Загружаем аккаунт…");
    try {
      const result = await api("/profile");
      if (request !== accountRequest) return;
      if (!validAccount(result.account)) throw new Error(translate("Аккаунт не подтверждён."));
      if(accountDirectoryState?.managed && result.account.id!==accountDirectoryState.active) throw new Error(translate("Аккаунт не подтверждён."));
      account = result.account;
      tokenStatus(true, "GitHub подключён");
      message("accountResult", "");
    } catch (error) {
      if (request !== accountRequest) return;
      tokenStatus(false, "Аккаунт GitHub недоступен");
      message("accountResult", error.message, "error");
    } finally {
      if (request === accountRequest) { accountLoading = false; renderAccount(); renderAccountList(); syncControls(); }
    }
  }

  function confirmProfileDiscard() {
    return profileBaseline === null || $("profileReadmeEditor").value === profileBaseline ||
      confirm(translate("Отбросить несохранённые изменения README профиля?"));
  }

  async function loadProfileReadme() {
    if (!account || profileSaving || !$("profileModal").open) return;
    if (!confirmProfileDiscard()) return;
    const request = ++profileRequest, accountId = account.id, login = account.login;
    profileReceipt = null; profileLoading = true;
    // Keep the existing draft until a replacement is successfully loaded.
    $("profileConfirm").checked = false;
    $("profilePreview").hidden = true;
    $("profilePreview").srcdoc = "";
    message("profileResult", "Загружаем README…"); syncProfile();
    try {
      const result = await api("/profile/readme");
      if (request !== profileRequest || !$("profileModal").open) return;
      const identity = result.identity;
      if (!identity || identity.account_id !== accountId || identity.login !== login ||
          !Number.isSafeInteger(identity.repo_id) || !isOid(identity.head) ||
          !(identity.sha === null || isOid(identity.sha)) || typeof identity.branch !== "string" ||
          typeof result.content !== "string" || !/^[a-f0-9]{64}$/.test(result.proof) ||
          !Number.isSafeInteger(result.expires)) throw new Error(translate("Не удалось подтвердить профильный README."));
      profileReceipt = {identity, proof:result.proof, expires:result.expires, original:result.content};
      $("profileIdentity").textContent = login + "/" + login + " · " + identity.branch;
      $("profileReadmeEditor").value = result.content;
      profileBaseline = result.content;
      $("profileEditorPanel").hidden = false;
      message("profileResult", identity.sha === null ? "README отсутствует. Можно создать файл в существующем профильном репозитории." : "");
    } catch (error) {
      if (request === profileRequest) message("profileResult", error.message, "error");
    } finally {
      if (request === profileRequest) { profileLoading = false; syncProfile(); }
    }
  }

  async function saveProfileReadme() {
    if ($("profileSaveBtn").disabled || !profileReceipt) return;
    const receipt = profileReceipt, content = $("profileReadmeEditor").value;
    if (new TextEncoder().encode(content).length > 262144) {
      message("profileResult", "README превышает 256 КиБ.", "error"); return;
    }
    if (!confirm(translate("Сохранить публичный README в ") + receipt.identity.login + "/" + receipt.identity.login + "?")) return;
    profileSaving = true; syncControls();
    message("profileResult", "Сохраняем на GitHub…");
    try {
      const result = await post("/profile/readme", {identity:receipt.identity, proof:receipt.proof,
        expires:receipt.expires, content, confirm:true});
      if (result.ok !== true) throw new Error(translate("Сохранение не подтверждено."));
      profileBaseline = content;
      message("profileResult", result.changed ? "README профиля сохранён." : "Изменений нет.", "ok");
      if (result.changed) recordDashboardEvent("README профиля сохранён");
    } catch (error) {
      message("profileResult", translate(error.message) + translate(" Черновик сохранён в редакторе. Скопируйте текст перед повторной загрузкой."), "error");
    } finally {
      // Keep draft text visible after failure, but never reuse a stale receipt.
      profileReceipt = null; profileSaving = false; $("profileConfirm").checked = false; syncControls();
    }
  }

  activate("accountRefreshBtn", loadAccount);
  activate("profileBtn", () => {
    if (!account || $("profileBtn").disabled) return;
    $("profileIdentity").textContent = "@" + account.login;
    $("profileLink").href = "https://github.com/" + account.login;
    $("profileModal").showModal(); loadProfileReadme();
  });
  activate("profileReloadBtn", loadProfileReadme);
  activate("profileSaveBtn", saveProfileReadme);
  activate("profilePreviewBtn", () => {
    if ($("profilePreviewBtn").disabled) return;
    $("profilePreview").hidden = false;
    renderPreview($("profileReadmeEditor").value, "profilePreview", false);
  });
  $("profileConfirm").addEventListener("change", syncProfile);
  $("profileReadmeEditor").addEventListener("input", () => {
    $("profileConfirm").checked = false;
    if (!$("profilePreview").hidden) renderPreview($("profileReadmeEditor").value, "profilePreview", false);
    syncProfile();
  });
  $("profileModal").addEventListener("close", () => {
    profileRequest++; profileLoading = false; profileReceipt = null; profileBaseline = null;
    $("profileReadmeEditor").value = ""; $("profilePreview").srcdoc = "";
    $("profileEditorPanel").hidden = true; $("profileConfirm").checked = false;
    syncProfile();
  });

  function translate(value) { return window.PortfolioForgeI18n?.t(value, uiLanguage) ?? value; }
  function applyTheme(theme) {
    const dark=theme==="dark";
    document.documentElement.dataset.theme=dark?"dark":"light";
    themeBtn.querySelector("use").setAttribute("href",dark?"#i-sun":"#i-moon");
    $("themeLabel").textContent=translate(dark?"Тёмная тема":"Светлая тема");
  }
  function applyLanguage(language) {
    uiLanguage=language==="en"?"en":"ru";
    document.documentElement.lang=uiLanguage;
    $("languageSelect").value=uiLanguage;
    window.PortfolioForgeI18n?.apply(uiLanguage);
    applyTheme(document.documentElement.dataset.theme);
    for(const button of $("forgeNav").querySelectorAll("button")) {
      button.setAttribute("aria-label",button.textContent.trim());button.title=button.textContent.trim();
    }
    filterNavigation();
    $("sectionTitle").textContent=translate(pageTitles[currentPage]);
    renderDashboard();
    renderAccount();
    renderAccountList();
    renderDashboardEvents();
    if(currentPage==="libraryDrawer" && libraryItems.length)applyLibraryFilter();
    if(currentPage==="reposPage" && browseData)renderBrowse(browseData);
    syncControls();
  }
  function initTheme() {
    let saved=null, lang=null;
    try {saved=window.localStorage?.getItem("portfolioforge-theme");lang=window.localStorage?.getItem("portfolioforge-language");}catch{
      // Private webviews can deny storage; use system defaults.
    }
    applyTheme(saved==="dark"||(!saved&&window.matchMedia("(prefers-color-scheme: dark)").matches)?"dark":"light");
    applyLanguage(lang==="en"?"en":"ru");
  }
  async function loadPreferences() {
    const request=preferenceRequest;
    try {
      const data=await api("/app/preferences");
      if(request!==preferenceRequest)return;
      if(["light","dark"].includes(data.theme))applyTheme(data.theme);
      if(["ru","en"].includes(data.language))applyLanguage(data.language);
    } catch { /* Existing local preference remains usable. */ }
  }
  function savePreferences() {
    preferenceRequest++;
    const value={theme:document.documentElement.dataset.theme,language:uiLanguage};
    try {window.localStorage?.setItem("portfolioforge-theme",value.theme);window.localStorage?.setItem("portfolioforge-language",value.language);}catch{
      // Storage is optional; the application preferences remain authoritative.
    }
    if(!accountReady||accountChanging)return;
    preferenceChain=preferenceChain.catch(()=>{}).then(async()=>{
      try { await post("/app/preferences",value);message("preferencesResult",""); }
      catch(error){message("preferencesResult",error.message,"error");}
    });
  }
  themeBtn.addEventListener("click",()=>{applyTheme(document.documentElement.dataset.theme==="dark"?"light":"dark");savePreferences();});
  $("languageSelect").addEventListener("change",()=>{applyLanguage($("languageSelect").value);savePreferences();});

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
  function invalidateReleaseTarget() {
    releaseResolveRequest++;
    releaseTagsRequest++;
    releaseResolving = false;
    currentReleaseRepo = "";
    resetReleaseSelection();
    $("releaseTagsList").replaceChildren();
    switchReleaseTab("tags");
  }
  $("releaseRepoName").addEventListener("input", () => {
    if (releaseWriting || releaseCreating) return;
    invalidateReleaseTarget();
    message("releaseTagsResult", "Подтвердите имя репозитория.");
  });
  $("releaseModal").addEventListener("close", () => {
    if (!$("releaseModal").open) invalidateReleaseTarget();
  });
  $("releaseRepoName").addEventListener("change", async () => {
    if (releaseWriting || releaseCreating) return;
    const name = $("releaseRepoName").value.trim();
    invalidateReleaseTarget();
    currentReleaseRepo = name;
    syncControls();
    $("releaseRepoInfo").hidden = true;
    await loadReleaseTags();
  });
  $("viewTagsBtn").addEventListener("click", () => {
    // A successful job may belong to a prior project or restored session.
    // Only an exact current, locally initiated publication snapshot wins.
    const known = startAttempt && currentJob?.state === "succeeded" &&
      currentJob.request_id === startAttempt.requestId &&
      snapshotIsCurrent(startAttempt.data, startAttempt.revision) &&
      validReleaseRepo(publishedRepoFullName);
    openReleaseModal(known ? publishedRepoFullName : "");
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
    initializeAccounts();
    // Recover even when WS delivery fails or the initial POST response is lost.
    setInterval(() => {
      if(!accountReady||accountChanging)return;
      if (startAttempt?.recovering) resolveSubmission(startAttempt);
      if (currentVersion < 0 || startPending || isActive(currentJob) ||
          logsSocket?.readyState !== WebSocket.OPEN) refreshPublication();
    }, 2000);
  };
})();
