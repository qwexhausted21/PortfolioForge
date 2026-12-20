"""Isolated Chromium regression tests: no API or image requests leave the browser."""

import base64
import json
import mimetypes
from pathlib import Path
from urllib.parse import urlsplit

import pytest

playwright = pytest.importorskip("playwright.sync_api")
ROOT = Path(__file__).resolve().parent.parent
ORIGIN = "http://127.0.0.1:8081"
IMAGE = "https://assets.example.invalid/badge.png"
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII="
)


@pytest.fixture(scope="module")
def chromium():
    with playwright.sync_playwright() as driver:
        if not Path(driver.chromium.executable_path).exists():
            pytest.skip("Install test browser with python -m playwright install chromium")
        browser = driver.chromium.launch(headless=True)
        try:
            yield browser
        finally:
            browser.close()


@pytest.fixture
def ws_routes():
    return []


@pytest.fixture
def preview_page(chromium, request, ws_routes):
    context = chromium.new_context(service_workers="block")
    requests = []

    def handle(route):
        url = route.request.url
        requests.append(url)
        parsed = urlsplit(url)
        if url == IMAGE:
            route.fulfill(body=PNG, content_type="image/png")
        elif url == f"{ORIGIN}/":
            route.fulfill(path=ROOT / "templates/index.html", content_type="text/html; charset=utf-8",
                          headers={"Referrer-Policy": "no-referrer"})
        elif url.startswith(f"{ORIGIN}/static/"):
            path = (ROOT / parsed.path.lstrip("/")).resolve()
            assert path.is_relative_to(ROOT / "static")
            if getattr(request, "param", False) is True and path.name.endswith(".purify.min.js"):
                route.abort()
                return
            content_type = "text/javascript" if path.suffix == ".js" else mimetypes.guess_type(path)[0]
            route.fulfill(path=path, content_type=content_type)
        elif url == f"{ORIGIN}/publish/status":
            route.fulfill(json={"type": "publication", "version": 0, "job": None})
        elif url == f"{ORIGIN}/accounts":
            route.fulfill(json={"managed":False,"active":None,"accounts":[],"generation":"a"*32})
        elif url == f"{ORIGIN}/app/preferences":
            route.fulfill(json={})
        elif url == f"{ORIGIN}/profile":
            route.fulfill(json={"account": {"id": 123, "login": "fixture-user", "name": "Fixture User", "bio": "Profile bio", "public_repos": 12, "followers": 4, "following": 2}})
        elif url in {f"{ORIGIN}/last-folder", f"{ORIGIN}/validate-token", f"{ORIGIN}/last-published"}:
            route.fulfill(json={})
        else:
            route.abort()

    context.route("**/*", handle)
    context.route_web_socket("**/*", lambda route: ws_routes.append(route))
    context.add_init_script("if (window.top === window) window.pywebview = {api: {}};")
    storage_mode = getattr(request, "param", None)
    if storage_mode == "no-storage":
        context.add_init_script("Object.defineProperty(window, 'localStorage', {value: undefined});")
    elif storage_mode == "blocked-storage":
        context.add_init_script("Object.defineProperty(window, 'localStorage', {get() { throw new DOMException('Denied', 'SecurityError'); }});")
    page = context.new_page()
    page.goto(ORIGIN)
    page.evaluate("window.portfolioForgeStart('t'.repeat(43))")
    playwright.expect(page.locator("#desktopSessionNotice")).to_be_hidden()
    try:
        yield page, requests
    finally:
        context.close()


# Existing interaction regressions enter the relevant wizard screen using its
# actual navigation controls. Assertions still inspect the real DOM and requests.
WIZARD_STEPS = {
    "#selectFolderBtn": "dashStepRepo", "#projectName": "dashStepRepo",
    "#description": "dashStepSettings", "#techStack": "dashStepSettings",
    "#demoLink": "dashStepSettings", "#repoBranch": "dashStepSettings",
    "#loadBranchesBtn": "dashStepSettings", "#existingBranches": "dashStepSettings",
    "#updateExisting": "dashStepSettings", "#viewTagsBtn": "dashStepSettings",
    "#toggleReadmeEditorBtn": "dashStepNotes",
    "#preflightBtn": "dashStepScan", "#publishBtn": "dashStepScan",
}


def wizard_control(page, selector):
    step = WIZARD_STEPS.get(selector)
    if step:
        button = page.locator("#" + step)
        if button.get_attribute("aria-current") != "step":
            button.click()
    return page.locator(selector)


def open_updates(page):
    page.locator("#appSettingsBtn").click()
    page.locator("#settingsUpdateBtn").click()


def open_preview(page, markdown):
    wizard_control(page, "#toggleReadmeEditorBtn").click()
    page.locator("#readmeEditor").fill(markdown)
    page.locator("#tabPreview").click()
    frame = page.frame_locator("#readmePreviewContent")
    playwright.expect(frame.locator("main")).to_be_visible()
    return frame


@pytest.mark.parametrize("preview_page", ["no-storage", "blocked-storage"], indirect=True)
def test_desktop_session_and_theme_work_without_local_storage(preview_page):
    page, _ = preview_page
    playwright.expect(page.locator("#desktopSessionNotice")).to_be_hidden()
    playwright.expect(page.locator("#selectFolderBtn")).to_be_enabled()
    theme = page.locator("html").get_attribute("data-theme")
    page.locator("#appSettingsBtn").click()
    page.locator("#toggleThemeBtn").click()
    page.locator("[data-nav=dashboard]").click()
    expected = "light" if theme == "dark" else "dark"
    playwright.expect(page.locator("html")).to_have_attribute("data-theme", expected)
    playwright.expect(page.locator("#toggleThemeBtn use")).to_have_attribute(
        "href", "#i-sun" if expected == "dark" else "#i-moon"
    )
    prepare_project(page)
    playwright.expect(page.locator("#folderPath")).to_have_text("/synthetic/project")


def test_local_posts_preserve_origin_without_relaxing_document_referrer_policy(preview_page):
    page, _ = preview_page
    requests = []

    def token_route(route):
        requests.append(route.request)
        route.fulfill(json={"ok": True, "message": "Synthetic token accepted"})

    page.route(f"{ORIGIN}/validate-token", token_route)
    def add_account(route):
        requests.append(route.request)
        route.fulfill(json={"ok":True,"managed":True,"active":123,"accounts":[{"id":123,"login":"fixture-user"}],"generation":"b"*32})
    page.route(f"{ORIGIN}/accounts/add", add_account)
    page.locator("#appSettingsBtn").click()
    page.once("dialog", lambda dialog: dialog.accept())
    playwright.expect(page.locator("#openTokenModalBtn")).to_be_enabled()
    page.locator("#openTokenModalBtn").click()
    page.locator("#tokenInput").fill("fixture-token")
    page.locator("#validateTokenBtn").click()
    playwright.expect(page.locator("#tokenResult")).to_have_text("Synthetic token accepted")
    page.locator("#saveTokenBtn").click()
    playwright.expect(page.locator("#tokenInput")).to_have_value("")
    playwright.expect(page.locator("#tokenStatusText")).to_have_text("GitHub подключён")
    assert len(requests) == 2
    for request in requests:
        assert request.headers.get("origin") == ORIGIN
        assert request.headers.get("x-portfolioforge-session") == "t" * 43
        assert request.headers.get("referer") == ORIGIN + "/"


def test_markdown_renders_in_sandbox_without_cdn(preview_page):
    page, requests = preview_page
    markdown = f"""# Release

**Bold** and *italic*.

- [x] Ready

| Name | State |
| --- | --- |
| README | ready |

![Badge]({IMAGE})

```html
<button>example</button>
```
"""
    frame = open_preview(page, markdown)
    playwright.expect(frame.locator("h1")).to_have_text("Release")
    playwright.expect(frame.locator("strong")).to_have_text("Bold")
    playwright.expect(frame.locator("em")).to_have_text("italic")
    playwright.expect(frame.locator("li")).to_have_text("☑ Ready")
    playwright.expect(frame.locator("table td").last).to_have_text("ready")
    playwright.expect(frame.locator("pre code")).to_have_text("<button>example</button>")
    image = frame.get_by_alt_text("Badge")
    playwright.expect(image).to_have_attribute("src", IMAGE)
    image.evaluate("(img) => img.decode()")
    assert image.evaluate("(img) => img.naturalWidth") == 1
    assert all(url.startswith(ORIGIN + "/") or url == IMAGE for url in requests)
    page.locator("#tabEdit").click()
    playwright.expect(page.locator("#readmeEditor")).to_have_value(markdown)


def test_removes_active_markup_and_disables_navigation(preview_page):
    page, requests = preview_page
    frame = open_preview(page, f"""# Untrusted

<script>void(0)</script>
<img src="{IMAGE}" onload="void(0)" style="color:red" srcset="https://unexpected.example.invalid/image.png" alt="Safe image">
<img src="javascript:void(0)" alt="Script scheme">
<img src="data:image/gif;base64,R0lGODlh" alt="Data scheme">
<img src="//unexpected.example.invalid/image.png" alt="Relative scheme">
<svg><foreignObject><p>Untrusted SVG</p></foreignObject></svg>
<iframe src="https://unexpected.example.invalid/"></iframe>
<form action="/publish"><input></form>
<meta http-equiv="refresh" content="0;url=https://unexpected.example.invalid/">
<base href="https://unexpected.example.invalid/">

[Script link](javascript:void%280%29)

<a href="https://unexpected.example.invalid/" target="_top" ping="/save-token" id="portfolioForgeStart">External link</a>
""")
    playwright.expect(frame.locator("main script, main iframe, main object, main svg, "
                                   "main form, main input, main meta, main base")).to_have_count(0)
    playwright.expect(frame.locator("[onload], [srcset], [style], [ping], [target], [href]")).to_have_count(0)
    playwright.expect(frame.locator("img[src]")).to_have_count(1)
    playwright.expect(frame.get_by_alt_text("Safe image")).to_have_attribute("src", IMAGE)
    assert not frame.locator("#portfolioForgeStart").count()
    frame.get_by_text("External link").click()
    assert page.url == f"{ORIGIN}/"
    assert len(page.context.pages) == 1
    assert not any("unexpected.example.invalid" in url or "/save-token" in url or
                   ("/publish" in url and urlsplit(url).path != "/publish/status") for url in requests)


def test_preview_has_opaque_origin_and_no_access_to_native_bridge(preview_page):
    page, _ = preview_page
    frame = open_preview(page, "# Isolated")
    playwright.expect(page.locator("#readmePreviewContent")).to_have_attribute("sandbox", "")
    playwright.expect(frame.locator('meta[http-equiv="Content-Security-Policy"]')).to_have_attribute(
        "content", "default-src 'none'; img-src https: http:; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'",
    )
    # Playwright can evaluate for inspection; page-provided scripts cannot run.
    assert frame.locator("main").evaluate("""() => {
        try { void parent.pywebview; return false; }
        catch (error) { return error.name === "SecurityError"; }
    }""")
    assert page.evaluate("Boolean(window.pywebview.api) && !('portfolioForgeStart' in window)")


@pytest.mark.parametrize("preview_page", [True], indirect=True)
def test_missing_sanitizer_does_not_render_any_user_markup(preview_page):
    page, _ = preview_page
    frame = open_preview(page, "# Never render this\n\n<script>void(0)</script>")
    playwright.expect(frame.locator("main")).to_have_text("Не удалось безопасно отобразить предпросмотр.")


def prepare_project(page):
    page.route(f"{ORIGIN}/select-folder", lambda route: route.fulfill(
        json={"path": "/synthetic/project", "repo_name": "sample"}
    ))
    page.route(f"{ORIGIN}/readme/load", lambda route: route.fulfill(json={"content": "# Sample"}))
    wizard_control(page, "#selectFolderBtn").click()
    playwright.expect(page.locator("#preflightBtn")).to_be_enabled()
    wizard_control(page, "#projectName").fill("sample")


def publication_frame(version, state="running", *, job_id="1" * 32,
                      request_id=None, message=None, percent=None, url=None, oid=None):
    return {"type": "publication", "version": version, "job": {
        "id": job_id, "request_id": request_id, "state": state,
        "message": message or state, "percent": percent if percent is not None else
        (100 if state == "succeeded" else 10),
        "cancellable": state in {"validating", "running"},
        "url": url, "expected_remote_oid": oid,
    }}


def intercept_publish(page, preflight, publish=None):
    calls = []

    def handle(route):
        body = route.request.post_data_json
        assert route.request.method == "POST"
        assert route.request.headers["x-portfolioforge-session"] == "t" * 43
        path = urlsplit(route.request.url).path
        calls.append((path, body))
        if path.endswith("/preflight"):
            preflight(route)
        elif publish is not None:
            publish(route)
        else:
            count = sum(path == "/publish" for path, _ in calls)
            route.fulfill(json=publication_frame(count * 10, job_id=f"{count:032x}",
                                                 request_id=body["request_id"]))

    page.route(f"{ORIGIN}/publish/preflight", handle)
    page.route(f"{ORIGIN}/publish", handle)
    return calls


def test_manual_preflight_reports_missing_fields_without_native_validation(preview_page):
    page, _ = preview_page
    unsafe = '<img src=x onerror="alert(1)">'
    calls = intercept_publish(page, lambda route: route.fulfill(json={
        "ok": False, "errors": ["Укажите папку", "Укажите имя", unsafe], "warnings": ["Нет описания"]
    }))
    wizard_control(page, "#preflightBtn").click()
    result = page.locator("#preflightResult")
    playwright.expect(result).to_have_attribute("data-state", "error")
    playwright.expect(result.locator(".preflight-errors li")).to_have_text(
        ["Укажите папку", "Укажите имя", unsafe]
    )
    playwright.expect(result.locator(".preflight-warnings li")).to_have_text(["Нет описания"])
    playwright.expect(result.locator("img, script")).to_have_count(0)
    assert [path for path, _ in calls] == ["/publish/preflight"]
    assert calls[0][1]["project_name"] == ""
    assert calls[0][1]["folder_path"] == ""


@pytest.mark.parametrize("button", ["preflightBtn", "publishBtn"])
def test_stalled_preflight_unblocks_ui_without_starting_publication(preview_page, button):
    page, _ = preview_page
    prepare_project(page)
    page.evaluate("""() => {
        const original = window.setTimeout;
        window.setTimeout = (fn, delay, ...args) =>
            original(fn, delay === 60000 ? 500 : delay, ...args);
    }""")
    pending = []
    calls = intercept_publish(page, pending.append)
    wizard_control(page, "#" + button).click()
    result = page.locator("#preflightResult")
    playwright.expect(result).to_have_attribute("data-state", "error")
    playwright.expect(result).to_contain_text("60 секунд")
    playwright.expect(page.locator("#preflightBtn")).to_be_enabled()
    playwright.expect(page.locator("#publishBtn")).to_be_enabled()
    assert [path for path, _ in calls] == ["/publish/preflight"]
    # A fresh attempt can succeed even though the previous fetch was abandoned.
    page.route(f"{ORIGIN}/publish/preflight", lambda route: route.fulfill(
        json={"ok": True, "errors": [], "warnings": []}))
    wizard_control(page, "#preflightBtn").click()
    playwright.expect(result).to_have_attribute("data-state", "ok")


def test_many_preflight_findings_scroll_inside_result(preview_page):
    page, _ = preview_page
    prepare_project(page)
    errors = ["Fixture error " + str(i) for i in range(30)]
    intercept_publish(page, lambda route: route.fulfill(
        json={"ok": False, "errors": errors, "warnings": []}))
    wizard_control(page, "#preflightBtn").click()
    result = page.locator("#preflightResult")
    playwright.expect(result.locator("li")).to_have_count(30)
    assert result.evaluate("(el) => el.scrollHeight > el.clientHeight && el.clientHeight <= 340")
    playwright.expect(page.locator("#publishBtn")).to_be_enabled()


@pytest.mark.parametrize("response", [
    {"ok": False, "errors": ["Нельзя публиковать"], "warnings": []},
    {"ok": True, "errors": ["Противоречивый ответ"], "warnings": []},
    {"ok": True, "warnings": []},
])
def test_automatic_preflight_blocks_critical_or_invalid_result(preview_page, response):
    page, _ = preview_page
    prepare_project(page)
    calls = intercept_publish(page, lambda route: route.fulfill(json=response))
    wizard_control(page, "#publishBtn").click()
    playwright.expect(page.locator("#preflightResult")).to_have_attribute("data-state", "error")
    playwright.expect(page.locator("#publishBtn")).to_be_enabled()
    assert [path for path, _ in calls] == ["/publish/preflight"]


def test_warnings_allow_publish_and_manual_result_is_not_reused(preview_page):
    page, _ = preview_page
    prepare_project(page)
    calls = intercept_publish(page, lambda route: route.fulfill(json={
        "ok": True, "errors": [], "warnings": ["Нет описания"]
    }))
    wizard_control(page, "#preflightBtn").click()
    playwright.expect(page.locator("#preflightResult")).to_have_attribute("data-state", "warning")
    wizard_control(page, "#description").fill("New description")
    playwright.expect(page.locator("#preflightResult")).to_contain_text("Данные проекта изменились")
    with page.expect_response(f"{ORIGIN}/publish"):
        wizard_control(page, "#publishBtn").click()
    playwright.expect(page.locator("#progressSection")).to_be_visible()
    playwright.expect(page.locator("#preflightResult")).to_have_attribute("data-state", "warning")
    assert [path for path, _ in calls] == ["/publish/preflight", "/publish/preflight", "/publish"]
    assert calls[0][1]["description"] == ""
    assert calls[1][1]["description"] == "New description"
    assert calls[1][1] == {k: v for k, v in calls[2][1].items() if k != "request_id"}
    assert len(calls[2][1]["request_id"]) == 32
    assert calls[2][1]["readme_content"] == "# Sample"


@pytest.mark.parametrize("edit", ["form", "token"])
def test_edit_during_preflight_discards_result_and_blocks_publish(preview_page, edit):
    page, _ = preview_page
    prepare_project(page)
    pending = []
    calls = intercept_publish(page, pending.append)
    with page.expect_request(f"{ORIGIN}/publish/preflight"):
        wizard_control(page, "#publishBtn").click()
    playwright.expect(page.locator("#preflightResult")).to_have_text("Проверяем проект…")
    if edit == "form":
        wizard_control(page, "#projectName").fill("changed")
        # A change followed by a revert still invalidates the in-flight check.
        wizard_control(page, "#projectName").fill("sample")
    else:
        page.locator("#appSettingsBtn").click()
        playwright.expect(page.locator("#openTokenModalBtn")).to_be_disabled()
        page.locator("[data-nav=dashboard]").click()
        wizard_control(page, "#projectName").fill("changed")
        wizard_control(page, "#projectName").fill("sample")
    assert len(pending) == 1
    pending[0].fulfill(json={"ok": True, "errors": [], "warnings": ["Устаревший ответ"]})
    playwright.expect(page.locator("#publishBtn")).to_be_enabled()
    playwright.expect(page.locator("#preflightResult")).to_have_text(
        "Данные проекта изменились. Повторите проверку."
    )
    assert [path for path, _ in calls] == ["/publish/preflight"]


def test_readme_and_folder_changes_invalidate_manual_result(preview_page):
    page, _ = preview_page
    prepare_project(page)
    intercept_publish(page, lambda route: route.fulfill(json={"ok": True, "errors": [], "warnings": []}))
    wizard_control(page, "#preflightBtn").click()
    playwright.expect(page.locator("#preflightResult")).to_have_attribute("data-state", "ok")
    wizard_control(page, "#toggleReadmeEditorBtn").click()
    page.locator("#readmeEditor").fill("# Changed")
    page.locator("#saveReadmeBtn").click()
    playwright.expect(page.locator("#preflightResult")).to_contain_text("Данные проекта изменились")
    wizard_control(page, "#preflightBtn").click()
    playwright.expect(page.locator("#preflightResult")).to_have_attribute("data-state", "ok")
    page.route(f"{ORIGIN}/select-folder", lambda route: route.fulfill(
        json={"path": "/synthetic/other", "repo_name": "other"}
    ))
    wizard_control(page, "#selectFolderBtn").click()
    playwright.expect(page.locator("#folderPath")).to_have_text("/synthetic/other")
    playwright.expect(page.locator("#preflightResult")).to_contain_text("Данные проекта изменились")


def test_publish_gate_error_is_rendered_after_successful_preflight(preview_page):
    page, _ = preview_page
    prepare_project(page)
    calls = intercept_publish(
        page,
        lambda route: route.fulfill(json={"ok": True, "errors": [], "warnings": []}),
        lambda route: route.fulfill(status=400, json={
            "error": "Проверка не пройдена", "ok": False,
            "errors": ["Файл изменился"], "warnings": ["Проверьте README"],
        }),
    )
    wizard_control(page, "#publishBtn").click()
    result = page.locator("#preflightResult")
    playwright.expect(result).to_have_attribute("data-state", "error")
    playwright.expect(result.locator(".preflight-errors li")).to_have_text(["Файл изменился"])
    playwright.expect(result.locator(".preflight-warnings li")).to_have_text(["Проверьте README"])
    playwright.expect(page.locator("#publishBtn")).to_be_enabled()
    assert [path for path, _ in calls] == ["/publish/preflight", "/publish"]


def test_critical_scanner_result_blocks_publish_request(preview_page):
    page, _ = preview_page
    prepare_project(page)
    calls = intercept_publish(page, lambda route: route.fulfill(json={
        "ok": False,
        "errors": ["config/secrets.env: потенциально конфиденциальный файл. Исключите из публикации.", "<img src=x onerror=alert(1)>"],
        "warnings": [],
    }))
    wizard_control(page, "#publishBtn").click()
    result = page.locator("#preflightResult")
    playwright.expect(result).to_have_attribute("data-state", "error")
    playwright.expect(result.locator(".preflight-errors li")).to_have_text(
        ["config/secrets.env: потенциально конфиденциальный файл. Исключите из публикации.", "<img src=x onerror=alert(1)>"]
    )
    # Безопасный текст: никакой разметки не вставляется.
    playwright.expect(result.locator("img, script, iframe")).to_have_count(0)
    # Критический результат сканера блокирует запрос публикации.
    assert [path for path, _ in calls] == ["/publish/preflight"]


def test_warning_build_large_permits_publish_after_fresh_preflight(preview_page):
    page, _ = preview_page
    prepare_project(page)
    calls = intercept_publish(page, lambda route: route.fulfill(json={
        "ok": True,
        "errors": [],
        "warnings": ["build/output.bin: крупный файл (от 50 МиБ). Рекомендуется исключить его или использовать Git LFS."],
    }))
    wizard_control(page, "#preflightBtn").click()
    result = page.locator("#preflightResult")
    playwright.expect(result).to_have_attribute("data-state", "warning")
    playwright.expect(result.locator(".preflight-warnings li")).to_contain_text("от 50 МиБ")
    playwright.expect(result.locator("img, script, iframe")).to_have_count(0)
    # Предупреждение не блокирует: fresh preflight при публикации разрешает /publish.
    with page.expect_response(f"{ORIGIN}/publish"):
        wizard_control(page, "#publishBtn").click()
    playwright.expect(page.locator("#progressSection")).to_be_visible()
    assert [path for path, _ in calls] == ["/publish/preflight", "/publish/preflight", "/publish"]


@pytest.mark.parametrize("allowed", [True, False])
def test_force_retry_runs_fresh_preflight_with_expected_oid(preview_page, ws_routes, allowed):
    page, _ = preview_page
    prepare_project(page)
    wizard_control(page, "#updateExisting").check()
    oid = "a" * 40

    def preflight(route):
        force = route.request.post_data_json.get("force_push", False)
        ok = not force or allowed
        route.fulfill(json={"ok": ok, "errors": [] if ok else ["Ветка изменилась"], "warnings": []})

    calls = intercept_publish(page, preflight)
    with page.expect_response(f"{ORIGIN}/publish"):
        wizard_control(page, "#publishBtn").click()
    ws_routes[0].send(json.dumps(publication_frame(
        11, "conflict", job_id=f"{1:032x}", request_id=calls[1][1]["request_id"],
        oid=oid, message="Конфликт",
    )))
    playwright.expect(page.locator("#pushConflictModal")).to_be_visible()
    if allowed:
        with page.expect_response(f"{ORIGIN}/publish"):
            page.locator("#pushConflictForceBtn").click()
        playwright.expect(page.locator("#progressSection")).to_be_visible()
        assert [path for path, _ in calls] == ["/publish/preflight", "/publish", "/publish/preflight", "/publish"]
        assert calls[2][1] == {k: v for k, v in calls[3][1].items() if k != "request_id"}
        assert calls[1][1]["request_id"] != calls[3][1]["request_id"]
    else:
        page.locator("#pushConflictForceBtn").click()
        playwright.expect(page.locator("#preflightResult")).to_have_attribute("data-state", "error")
        playwright.expect(page.locator("#publishBtn")).to_be_enabled()
        assert [path for path, _ in calls] == ["/publish/preflight", "/publish", "/publish/preflight"]
    assert calls[2][1]["force_push"] is True
    assert calls[2][1]["expected_remote_oid"] == oid


def test_force_retry_rejects_changed_project_after_original_publish(preview_page, ws_routes):
    page, _ = preview_page
    prepare_project(page)
    wizard_control(page, "#updateExisting").check()
    calls = intercept_publish(page, lambda route: route.fulfill(json={
        "ok": True, "errors": [], "warnings": []
    }))
    with page.expect_response(f"{ORIGIN}/publish"):
        wizard_control(page, "#publishBtn").click()
    playwright.expect(page.locator("#dashStepSettings")).to_be_disabled()
    page.evaluate("""() => {
        const input = document.getElementById("description");
        input.value = "Changed during publication";
        input.dispatchEvent(new Event("input", {bubbles: true}));
    }""")
    ws_routes[0].send(json.dumps(publication_frame(
        11, "conflict", job_id=f"{1:032x}", request_id=calls[1][1]["request_id"],
        oid="a" * 40, message="Конфликт",
    )))
    playwright.expect(page.locator("#pushConflictModal")).to_be_visible()
    page.locator("#pushConflictForceBtn").click()
    playwright.expect(page.locator("#preflightResult")).to_contain_text("Данные проекта изменились")
    playwright.expect(page.locator("#publishBtn")).to_be_enabled()
    assert [path for path, _ in calls] == ["/publish/preflight", "/publish"]


def test_publication_stale_events_and_cancel_response_cannot_override_new_job(preview_page, ws_routes):
    page, _ = preview_page
    prepare_project(page)
    calls = intercept_publish(page, lambda route: route.fulfill(json={"ok": True, "errors": [], "warnings": []}))
    cancel_routes = []
    page.route(f"{ORIGIN}/publish/cancel", lambda route: cancel_routes.append(route))
    wizard_control(page, "#publishBtn").click()
    playwright.expect(page.locator("#cancelPublishBtn")).to_be_enabled()
    first = f"{1:032x}"
    request = calls[1][1]["request_id"]
    ws_routes[0].send(json.dumps({"type": "log", "job_id": first, "message": "old publication log"}))
    playwright.expect(page.locator("#logsContainer")).to_contain_text("old publication log")
    with page.expect_request(f"{ORIGIN}/publish/cancel") as cancel:
        page.locator("#cancelPublishBtn").click()
    assert cancel.value.post_data_json == {"id": first}
    ws_routes[0].send(json.dumps(publication_frame(11, "cancelled", job_id=first,
                                                  request_id=request, message="Отменено")))
    playwright.expect(page.locator("#publishBtn")).to_be_enabled()
    wizard_control(page, "#publishBtn").click()
    playwright.expect(page.locator("#cancelPublishBtn")).to_be_enabled()
    second = f"{2:032x}"
    assert calls[3][1]["request_id"] != request
    ws_routes[0].send(json.dumps({"type": "log", "job_id": first, "message": "late old log"}))
    ws_routes[0].send(json.dumps({"type": "log", "job_id": second, "message": "current publication log"}))
    playwright.expect(page.locator("#logsContainer")).to_contain_text("current publication log")
    playwright.expect(page.locator("#logsContainer")).not_to_contain_text("old publication log")
    playwright.expect(page.locator("#logsContainer")).not_to_contain_text("late old log")
    cancel_routes[0].fulfill(json=publication_frame(11, "cancelled", job_id=first, request_id=request))
    ws_routes[0].send(json.dumps(publication_frame(12, "conflict", job_id=first,
                                                  request_id=request, oid="a" * 40)))
    ws_routes[0].send(json.dumps(publication_frame(13, "succeeded", job_id=first,
                                                  request_id=request, url="https://github.com/user/old")))
    ws_routes[0].send(json.dumps({"type": "progress", "percent": 100, "message": "legacy"}))
    ws_routes[0].send("not-json")
    # A new current snapshot is authoritative; old task events do not show
    # a success URL or conflict dialog, or unlock the active job.
    ws_routes[0].send(json.dumps(publication_frame(21, "committing", job_id=second,
                                                  request_id=calls[3][1]["request_id"],
                                                  message="Отмена недоступна", percent=99)))
    playwright.expect(page.locator("#progressLabel")).to_have_text("Отмена недоступна")
    playwright.expect(page.locator("#publishBtn")).to_be_disabled()
    playwright.expect(page.locator("#cancelPublishBtn")).to_be_disabled()
    playwright.expect(page.locator("#pushConflictModal")).to_be_hidden()
    playwright.expect(page.locator("#goToRepoBtn")).to_be_hidden()
    ws_routes[0].send(json.dumps(publication_frame(22, "succeeded", job_id=second,
                                                  request_id=calls[3][1]["request_id"],
                                                  url="https://github.com/user/new")))
    playwright.expect(page.locator("#goToRepoBtn")).to_have_attribute("href", "https://github.com/user/new")
    playwright.expect(page.locator("#publishBtn")).to_be_enabled()


def test_publication_reconnect_restores_latest_state_from_http_and_ws(preview_page, ws_routes):
    page, _ = preview_page
    job_id = "a" * 32
    state = [publication_frame(5, "running", job_id=job_id, message="Recovered running")]
    page.route(f"{ORIGIN}/publish/status", lambda route: route.fulfill(json=state[0]))
    ws_routes[0].send(json.dumps(state[0]))
    playwright.expect(page.locator("#progressLabel")).to_have_text("Recovered running")
    playwright.expect(page.locator("#publishBtn")).to_be_disabled()
    playwright.expect(page.locator("#cancelPublishBtn")).to_be_enabled()
    state[0] = publication_frame(6, "committing", job_id=job_id, message="Recovered remote")
    ws_routes[0].close()
    playwright.expect(page.locator("#progressLabel")).to_have_text("Recovered remote")
    playwright.expect(page.locator("#cancelPublishBtn")).to_be_disabled()
    page.wait_for_function("document.querySelector('#wsStatus').dataset.state === 'ok'", timeout=8000)
    assert len(ws_routes) >= 2
    state[0] = publication_frame(7, "uncertain", job_id=job_id, message="Проверьте GitHub перед повтором")
    ws_routes[-1].send(json.dumps(state[0]))
    playwright.expect(page.locator("#publishMessage")).to_have_text("Проверьте GitHub перед повтором")
    playwright.expect(page.locator("#publishBtn")).to_be_enabled()
    playwright.expect(page.locator("#goToRepoBtn")).to_be_hidden()


def test_publication_terminal_before_post_response_does_not_regress(preview_page, ws_routes):
    page, _ = preview_page
    prepare_project(page)
    pending = []
    calls = intercept_publish(
        page, lambda route: route.fulfill(json={"ok": True, "errors": [], "warnings": []}),
        pending.append,
    )
    with page.expect_request(f"{ORIGIN}/publish") as sent:
        wizard_control(page, "#publishBtn").click()
    request_id = sent.value.post_data_json["request_id"]
    job_id = "b" * 32
    ws_routes[0].send(json.dumps(publication_frame(3, "succeeded", job_id=job_id,
                                                  request_id=request_id,
                                                  url="https://github.com/user/done")))
    playwright.expect(page.locator("#publishBtn")).to_be_enabled()
    playwright.expect(page.locator("#goToRepoBtn")).to_have_attribute("href", "https://github.com/user/done")
    pending[0].fulfill(json=publication_frame(1, "validating", job_id=job_id, request_id=request_id))
    # A stale HTTP acknowledgement must not resurrect the active state.
    playwright.expect(page.locator("#publishBtn")).to_be_enabled()
    playwright.expect(page.locator("#goToRepoBtn")).to_have_attribute("href", "https://github.com/user/done")


def test_lost_publish_response_recovers_running_job_and_cancel_id(preview_page):
    page, _ = preview_page
    prepare_project(page)
    state = [{"type": "publication", "version": 0, "job": None}]
    job_id = "d" * 32
    page.route(f"{ORIGIN}/publish/status", lambda route: route.fulfill(json=state[0]))
    page.route(f"{ORIGIN}/publish/resolve", lambda route: route.fulfill(json={
        **state[0], "resolved_request_id": route.request.post_data_json["request_id"],
        "resolution": "accepted",
    }))

    def lost(route):
        state[0] = publication_frame(3, "running", job_id=job_id,
                                     request_id=route.request.post_data_json["request_id"],
                                     message="Recovered after lost response")
        route.abort()

    intercept_publish(page, lambda route: route.fulfill(json={"ok": True, "errors": [], "warnings": []}), lost)
    wizard_control(page, "#publishBtn").click()
    playwright.expect(page.locator("#progressLabel")).to_have_text("Recovered after lost response")
    playwright.expect(page.locator("#publishBtn")).to_be_disabled()

    def cancel(route):
        assert route.request.post_data_json == {"id": job_id}
        state[0] = publication_frame(4, "cancelling", job_id=job_id, message="Cancelling")
        route.fulfill(json=state[0])

    page.route(f"{ORIGIN}/publish/cancel", cancel)
    page.locator("#cancelPublishBtn").click()
    playwright.expect(page.locator("#progressLabel")).to_have_text("Cancelling")
    playwright.expect(page.locator("#cancelPublishBtn")).to_be_disabled()
    playwright.expect(page.locator("#publishBtn")).to_be_disabled()


def test_recovered_conflict_without_form_context_cannot_force(preview_page, ws_routes):
    page, _ = preview_page
    ws_routes[0].send(json.dumps(publication_frame(
        1, "conflict", job_id="e" * 32, request_id="f" * 32, oid="a" * 40, message="Recovered conflict",
    )))
    playwright.expect(page.locator("#publishMessage")).to_have_text("Recovered conflict")
    playwright.expect(page.locator("#pushConflictModal")).to_be_hidden()
    playwright.expect(page.locator("#publishBtn")).to_be_enabled()


def test_ambiguous_submission_remains_blocked_until_server_fences_it(preview_page):
    page, _ = preview_page
    prepare_project(page)
    pending = []
    calls = intercept_publish(
        page, lambda route: route.fulfill(json={"ok": True, "errors": [], "warnings": []}),
        lambda route: route.abort(),
    )
    page.route(f"{ORIGIN}/publish/resolve", lambda route: pending.append(route))
    with page.expect_request(f"{ORIGIN}/publish/resolve") as resolve:
        wizard_control(page, "#publishBtn").click()
    request_id = resolve.value.post_data_json["request_id"]
    assert request_id == calls[1][1]["request_id"]
    # Repeated unchanged GET snapshots cannot unlock a retry while the
    # original POST may still be admitted by the server.
    playwright.expect(page.locator("#publishBtn")).to_be_disabled()
    page.wait_for_timeout(2200)
    playwright.expect(page.locator("#publishBtn")).to_be_disabled()
    assert len(pending) == 1
    pending[0].fulfill(json={"type": "publication", "version": 0, "job": None,
                            "resolved_request_id": request_id, "resolution": "discarded"})
    playwright.expect(page.locator("#publishBtn")).to_be_enabled()
    playwright.expect(page.locator("#publishMessage")).to_contain_text("Можно повторить")
    assert [path for path, _ in calls] == ["/publish/preflight", "/publish"]


def test_branch_selector_and_manual_branch_are_bound_to_current_repository(preview_page):
    page, _ = preview_page
    prepare_project(page)
    delayed = []
    page.route(f"{ORIGIN}/repos/branches?name=sample", lambda route: delayed.append(route))
    page.route(f"{ORIGIN}/repos/branches?name=other", lambda route: route.fulfill(
        json={"branches": ["main", "feature/current"]}))
    with page.expect_request(f"{ORIGIN}/repos/branches?name=sample"):
        wizard_control(page, "#loadBranchesBtn").click()
    wizard_control(page, "#projectName").fill("other")
    wizard_control(page, "#loadBranchesBtn").click()
    playwright.expect(page.locator("#existingBranches")).to_be_visible()
    wizard_control(page, "#existingBranches").select_option("feature/current")
    playwright.expect(page.locator("#repoBranch")).to_have_value("feature/current")
    delayed[0].fulfill(json={"branches": ["obsolete"]})
    playwright.expect(page.locator("#existingBranches option")).to_have_count(3)
    wizard_control(page, "#repoBranch").fill("feature/new")
    calls = intercept_publish(page, lambda route: route.fulfill(
        json={"ok": True, "errors": [], "warnings": []}))
    wizard_control(page, "#publishBtn").click()
    playwright.expect(page.locator("#cancelPublishBtn")).to_be_visible()
    assert calls[-1][1]["branch"] == "feature/new"


def test_readme_metadata_fills_only_unchanged_fields(preview_page):
    page, _ = preview_page
    wizard_control(page, "#description").fill("Manual description")
    page.route(f"{ORIGIN}/select-folder", lambda route: route.fulfill(
        json={"path": "/synthetic/project", "repo_name": "sample"}))
    page.route(f"{ORIGIN}/readme/load", lambda route: route.fulfill(json={
        "content": "# Sample", "metadata": {"description": "Imported description", "tech_stack": "Python, FastAPI"}}))
    wizard_control(page, "#selectFolderBtn").click()
    playwright.expect(page.locator("#techStack")).to_have_value("Python, FastAPI")
    playwright.expect(page.locator("#description")).to_have_value("Manual description")
    playwright.expect(page.locator("#readmeState")).to_contain_text("Загружен")


def test_release_markdown_import_preview_conflict_and_explicit_reuse(preview_page):
    page, requests = preview_page
    playwright.expect(page.locator("#viewTagsBtn")).to_be_enabled()
    page.route(f"{ORIGIN}/repos/tags?full_name=user%2Fproject", lambda route: route.fulfill(
        json={"tags": [{"name": "v1", "sha": "a" * 40}]}))
    submissions = []
    def create(route):
        body = route.request.post_data_json
        submissions.append(body)
        if not body["use_existing_tag"]:
            route.fulfill(status=409, json={"error": "Тег уже существует."})
        else:
            route.fulfill(json={"ok": True, "message": "Created"})
    page.route(f"{ORIGIN}/repos/releases/v1?full_name=user%2Fproject", create)
    wizard_control(page, "#viewTagsBtn").click()
    page.locator("#releaseRepoName").fill("user/project")
    page.locator("#releaseRepoName").press("Tab")
    playwright.expect(page.locator("#releaseTagsList")).to_contain_text("v1")
    page.locator("#addReleaseBtn").click()
    page.locator("#createReleaseTag").fill("v1")
    markdown = "# Changes\n\n**Fixed**\n\n<script>window.top.bad=true</script>\n\n![image](https://unexpected.example.invalid/image.png)"
    page.route(f"{ORIGIN}/select-markdown", lambda route: route.fulfill(json={"name": "CHANGELOG.md", "content": markdown}))
    page.locator("#createReleaseFile").click()
    playwright.expect(page.locator("#createReleaseBody")).to_have_value(markdown)
    page.locator("#createReleasePreviewBtn").click()
    frame = page.frame_locator("#createReleasePreview")
    playwright.expect(frame.locator("h1")).to_have_text("Changes")
    playwright.expect(frame.locator("strong")).to_have_text("Fixed")
    assert frame.locator("script, img").count() == 0
    assert not any("unexpected.example.invalid" in url for url in requests)
    page.locator("#createReleaseConfirmBtn").click()
    playwright.expect(page.locator("#createReleaseResult")).to_have_text("Тег уже существует.")
    page.locator("#reuseReleaseTag").check()
    page.locator("#createReleaseConfirmBtn").click()
    playwright.expect(page.locator("#createReleaseModal")).to_be_hidden()
    assert [body["use_existing_tag"] for body in submissions] == [False, True]
    assert all(body["body"] == markdown for body in submissions)


@pytest.mark.parametrize("viewport", [{"width": 1000, "height": 700}, {"width": 1250, "height": 850}])
def test_desktop_layout_keeps_actions_visible_and_unrelated_buttons_enabled(preview_page, viewport):
    page, _ = preview_page
    page.set_viewport_size(viewport)
    prepare_project(page)
    pending = []
    intercept_publish(page, pending.append)
    with page.expect_request(f"{ORIGIN}/publish/preflight"):
        wizard_control(page, "#preflightBtn").click()
    playwright.expect(page.locator("#preflightBtn")).to_be_disabled()
    playwright.expect(page.locator("#toggleThemeBtn")).to_be_enabled()
    playwright.expect(page.locator("#openLibraryBtn")).to_be_enabled()
    playwright.expect(page.locator("#viewTagsBtn")).to_be_enabled()
    page.locator("#appSettingsBtn").click()
    page.locator("#toggleThemeBtn").click()
    page.locator("[data-nav=dashboard]").click()
    pending[0].fulfill(json={"ok": False, "errors": ["Fixture " + str(i) for i in range(40)], "warnings": []})
    playwright.expect(page.locator("#preflightResult")).to_have_attribute("data-state", "error")
    assert page.evaluate("document.documentElement.scrollHeight <= innerHeight + 1")
    for selector in ("#publishBtn", "#preflightBtn", "#selectFolderBtn", "#toggleReadmeEditorBtn"):
        item = wizard_control(page, selector)
        item.scroll_into_view_if_needed()
        rect = item.bounding_box()
        assert rect and rect["y"] >= -1 and rect["y"] + rect["height"] <= viewport["height"] + 1


def test_library_delete_uses_canonical_query(preview_page):
    page, _ = preview_page
    repo = {"name": "same", "full_name": "alice/same", "url": "https://github.com/alice/same"}
    page.route(f"{ORIGIN}/repos", lambda route: route.fulfill(json=[repo]))
    deletes = []
    def remove(route):
        deletes.append(route.request.method)
        route.fulfill(json={"ok": True})
    page.route(f"{ORIGIN}/repos?full_name=alice%2Fsame", remove)
    page.on("dialog", lambda dialog: dialog.accept())
    page.locator("#openLibraryBtn").click()
    with page.expect_response(f"{ORIGIN}/repos?full_name=alice%2Fsame"):
        page.get_by_role("button", name="Удалить из библиотеки", exact=True).click()
    assert deletes == ["DELETE"]


def open_fixture_release(page, assets=None):
    page.route(f"{ORIGIN}/repos/tags?full_name=user%2Fproject", lambda route: route.fulfill(
        json={"tags": [{"name": "v1", "sha": "a" * 40}]}))
    page.route(f"{ORIGIN}/repos/releases/v1?full_name=user%2Fproject", lambda route: route.fulfill(
        json={"release": {"body": "# Old", "assets": assets or []}}))
    wizard_control(page, "#viewTagsBtn").click()
    playwright.expect(page.get_by_role("dialog", name="Релизы", exact=True)).to_be_visible()
    page.locator("#releaseRepoName").fill("user/project")
    page.locator("#releaseRepoName").press("Tab")
    playwright.expect(page.locator("#releaseTagsList")).to_contain_text("v1")


def test_edit_changelog_native_import_cancel_keeps_text(preview_page):
    page, _ = preview_page
    open_fixture_release(page)
    page.get_by_role("button", name="ChangeLog", exact=True).last.click()
    playwright.expect(page.locator("#releaseChangelogEditor")).to_have_value("# Old")
    page.route(f"{ORIGIN}/select-markdown", lambda route: route.fulfill(json={"content": "# New", "name": "CHANGELOG.md"}))
    page.locator("#releaseChangelogFile").click()
    playwright.expect(page.locator("#releaseChangelogEditor")).to_have_value("# New")
    page.unroute(f"{ORIGIN}/select-markdown")
    page.route(f"{ORIGIN}/select-markdown", lambda route: route.fulfill(json={"cancelled": True}))
    page.locator("#releaseChangelogFile").click()
    playwright.expect(page.locator("#releaseChangelogFile")).to_be_enabled()
    playwright.expect(page.locator("#releaseChangelogEditor")).to_have_value("# New")


def test_edit_changelog_requires_confirmed_save_and_keeps_draft(preview_page):
    page, _ = preview_page
    open_fixture_release(page)
    page.get_by_role("button", name="ChangeLog", exact=True).last.click()
    editor = page.locator("#releaseChangelogEditor")
    playwright.expect(editor).to_have_value("# Old")
    editor.fill("# New notes")
    calls = []
    def save(route):
        calls.append(route.request.post_data_json)
        route.fulfill(json={"ok": len(calls) == 2})
    page.route(f"{ORIGIN}/repos/releases/v1/body?full_name=user%2Fproject", save)
    button = page.locator("#releaseChangelogSaveBtn")
    button.click()
    playwright.expect(page.locator("#releaseChangelogResult")).to_contain_text("не подтверждено")
    playwright.expect(editor).to_have_value("# New notes")
    button.click()
    playwright.expect(page.locator("#releaseChangelogResult")).to_have_text("ChangeLog сохранён.")
    assert calls == [{"body": "# New notes"}] * 2


def test_release_asset_queue_multiple_remove_upload_and_delete(preview_page):
    page, _ = preview_page
    open_fixture_release(page, [{"id": 7, "name": "old.zip", "size": 20}])
    page.get_by_role("button", name="Файлы", exact=True).click()
    playwright.expect(page.locator("#releaseAssetFile")).to_be_enabled()
    files = [{"name": name, "mimeType": "application/octet-stream", "buffer": name.encode()} for name in ("a.zip", "b.zip", "c.zip")]
    page.locator("#releaseAssetFile").set_input_files(files)
    playwright.expect(page.locator(".asset-queue-row")).to_have_count(3)
    page.locator(".asset-queue-row").filter(has_text="b.zip").get_by_role("button", name="Убрать").click()
    playwright.expect(page.locator(".asset-queue-row")).to_have_count(2)
    uploaded = []
    def upload(route):
        uploaded.append(route.request.post_data)
        route.fulfill(json={"ok": True})
    page.route(f"{ORIGIN}/repos/releases/v1/assets?full_name=user%2Fproject", upload)
    page.locator("#releaseAssetUploadBtn").click()
    playwright.expect(page.locator("#releaseAssetsResult")).to_contain_text("2 из 2")
    assert len(uploaded) == 2 and "a.zip" in uploaded[0] and "c.zip" in uploaded[1]
    playwright.expect(page.locator(".asset-queue-row")).to_have_count(0)
    page.evaluate("document.documentElement.dataset.theme = 'dark'")
    assert page.locator("#releaseAssetsList .asset-delete").evaluate(
        "el => { const p = document.createElement('span'); p.style.color = 'var(--error)'; document.body.append(p); const ok = getComputedStyle(el).color === getComputedStyle(p).color; p.remove(); return ok; }")
    page.on("dialog", lambda dialog: dialog.accept())
    delete_url = f"{ORIGIN}/repos/releases/v1/assets/7?full_name=user%2Fproject&name=old.zip"
    page.route(delete_url, lambda route: route.fulfill(json={"ok": True}))
    with page.expect_request(delete_url) as request:
        page.locator("#releaseAssetsList").get_by_role("button", name="Удалить").click()
    assert request.value.method == "DELETE"
    playwright.expect(page.locator("#releaseAssetsResult")).to_have_text("Файл удалён.")


def test_branch_select_uses_theme_colors(preview_page):
    page, _ = preview_page
    prepare_project(page)
    page.route(f"{ORIGIN}/repos/branches?name=sample", lambda route: route.fulfill(json={"branches": ["main"]}))
    wizard_control(page, "#loadBranchesBtn").click()
    selector = page.locator("#existingBranches")
    playwright.expect(selector).to_be_visible()
    page.evaluate("document.documentElement.dataset.theme = 'dark'")
    assert selector.evaluate("el => getComputedStyle(el).backgroundColor === getComputedStyle(document.querySelector('.project')).backgroundColor")
    assert selector.evaluate("el => getComputedStyle(el).color === getComputedStyle(document.documentElement).color")
    page.evaluate("document.documentElement.dataset.theme = 'light'")
    assert selector.evaluate("el => getComputedStyle(el).backgroundColor") == "rgb(255, 255, 255)"


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_forge_dashboard_navigation_and_real_empty_data(preview_page, theme):
    page, requests = preview_page
    page.set_viewport_size({"width": 1536, "height": 960})
    page.evaluate("(theme) => document.documentElement.dataset.theme = theme", theme)
    page.locator("#forgeNav [data-nav='dashboard']").click()
    playwright.expect(page.locator("#forgeDashboard")).to_be_visible()
    playwright.expect(page.locator("#dashStars")).to_have_text("—")
    playwright.expect(page.locator("#dashFileCount")).to_have_text("—")
    playwright.expect(page.locator("#dashStepScan")).to_have_attribute("data-done", "false")
    playwright.expect(page.locator("#dashNotes")).to_contain_text("ещё не")
    page.locator("#forgeSearch").fill("шаблоны")
    playwright.expect(page.locator("#forgeNav #templatesBtn")).to_be_visible()
    playwright.expect(page.locator("#forgeNav [data-nav='dashboard']")).to_be_hidden()
    page.locator("#forgeSearch").fill("")
    playwright.expect(page.locator("#forgeNav [data-nav='dashboard']")).to_have_attribute("aria-current", "page")
    playwright.expect(page.locator("#accountLogin")).to_have_text("@fixture-user")
    assert page.locator("[data-action]").count() == 0
    playwright.expect(page.locator("#publishForm")).to_be_visible()
    playwright.expect(page.locator("#publishBtn")).to_be_hidden()
    playwright.expect(page.locator("#wizardNextBtn")).to_be_visible()
    assert not any(url.endswith("/publish") for url in requests)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    page.locator("#forgeNav [data-nav='dashboard']").click()
    playwright.expect(page.locator("#forgeDashboard")).to_be_visible()


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_workspace_theme_has_readable_action_and_status_colors(preview_page, theme):
    page, _ = preview_page
    page.set_viewport_size({"width": 1000, "height": 700})
    prepare_project(page)
    page.evaluate("(theme) => document.documentElement.dataset.theme = theme", theme)
    wizard_control(page, "#publishBtn").hover()
    ratios = page.evaluate(r"""() => {
        const luminance = color => {
            const values = color.match(/\d+/g).slice(0, 3).map(Number).map(v => {
                v /= 255;
                return v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4;
            });
            return values[0] * 0.2126 + values[1] * 0.7152 + values[2] * 0.0722;
        };
        const ratio = (a, b) => {
            const pair = [luminance(a), luminance(b)].sort((x, y) => y - x);
            return (pair[0] + .05) / (pair[1] + .05);
        };
        const colors = selector => getComputedStyle(document.querySelector(selector));
        const style = colors("html");
        const probe = document.createElement("div");
        document.body.append(probe);
        const resolve = token => {
            probe.style.color = token;
            return getComputedStyle(probe).color;
        };
        const pairs = [
            [colors("#publishBtn").color, colors("#publishBtn").backgroundColor],
            [colors(".project").color, colors(".project").backgroundColor],
            [colors(".dispatch").color, colors(".dispatch").backgroundColor],
            [resolve("var(--muted)"), resolve("var(--panel-tint)")],
            [resolve("var(--teal)"), resolve("var(--success-bg)")],
            [resolve("var(--error)"), resolve("var(--error-bg)")],
            [resolve("var(--warning)"), resolve("var(--white)")],
            [resolve("var(--indigo)"), resolve("var(--lavender)")],
        ];
        probe.remove();
        return {values: pairs.map(([a, b]) => ratio(a, b)), scheme: style.colorScheme};
    }""")
    assert min(ratios["values"]) >= 4.5, ratios
    assert ratios["scheme"] == theme
    assert page.evaluate("document.documentElement.scrollHeight <= innerHeight + 1")
    release = wizard_control(page, "#viewTagsBtn")
    playwright.expect(release).to_be_visible()
    release.click()
    playwright.expect(page.get_by_role("dialog", name="Релизы", exact=True)).to_be_visible()


def test_asset_queue_survives_partial_upload_and_failed_list_refresh(preview_page):
    page, _ = preview_page
    open_fixture_release(page)
    calls = []
    def assets(route):
        if len(calls) == 2:
            route.fulfill(status=502, json={"error": "Offline"})
        else:
            route.fulfill(json={"release": {"body": "", "assets": [{"id": 8, "name": "a.zip", "size": 20}] if calls else []}})
    page.route(f"{ORIGIN}/repos/releases/v1?full_name=user%2Fproject", assets)
    page.get_by_role("button", name="Файлы", exact=True).click()
    playwright.expect(page.locator("#releaseAssetFile")).to_be_enabled()
    page.locator("#releaseAssetFile").set_input_files([
        {"name": name, "mimeType": "application/octet-stream", "buffer": name.encode()}
        for name in ("a.zip", "b.zip", "c.zip")
    ])
    def upload(route):
        calls.append(route.request.post_data)
        if len(calls) == 2:
            route.fulfill(status=502, json={"error": "Offline"})
        else:
            route.fulfill(json={"ok": True})
    page.route(f"{ORIGIN}/repos/releases/v1/assets?full_name=user%2Fproject", upload)
    page.locator("#releaseAssetUploadBtn").click()
    playwright.expect(page.locator("#releaseAssetsResult")).to_contain_text("очередь сохранена")
    playwright.expect(page.locator(".asset-queue-row")).to_have_count(2)
    playwright.expect(page.locator("#releaseAssetUploadBtn")).to_be_disabled()
    playwright.expect(page.locator(".asset-queue-row").first.get_by_role("button")).to_be_enabled()
    page.unroute(f"{ORIGIN}/repos/releases/v1?full_name=user%2Fproject")
    page.route(f"{ORIGIN}/repos/releases/v1?full_name=user%2Fproject", lambda route: route.fulfill(
        json={"release": {"body": "", "assets": [{"id": 8, "name": "a.zip", "size": 20}]}}))
    page.locator("#releaseRefreshBtn").click()
    playwright.expect(page.locator("#releaseAssetUploadBtn")).to_be_enabled()
    page.locator("#releaseAssetUploadBtn").click()
    playwright.expect(page.locator("#releaseAssetsResult")).to_contain_text("2 из 2")
    assert len(calls) == 4
    assert "a.zip" in calls[0] and "b.zip" in calls[1] and "b.zip" in calls[2] and "c.zip" in calls[3]
    playwright.expect(page.locator(".asset-queue-row")).to_have_count(0)


def overview_fixture(name="user/project", can_edit=True):
    return {"id": 42, "full_name": name, "settings": {
        "description": "Fixture description", "homepage": "", "topics": ["python"], "default_branch": "main"},
        "visibility": "public", "language": "Python", "stars": 8, "forks": 3,
        "open_issues": 2, "size_kib": 100, "commit": None, "release": None,
        "warnings": [], "can_edit": can_edit}


def open_overview_fixture(page):
    page.route(f"{ORIGIN}/repos", lambda route: route.fulfill(json=[
        {"name": "project", "full_name": "user/project", "url": "https://github.com/user/project"},
        {"name": "other", "full_name": "user/other", "url": "https://github.com/user/other"}]))
    page.locator("#openLibraryBtn").click()
    page.locator(".repo-item").filter(has_text="user/project").get_by_role("button", name="Обзор").click()


def test_repository_overview_settings_confirmation_and_save(preview_page):
    page, _ = preview_page
    fixture = overview_fixture()
    page.route(f"{ORIGIN}/repos/overview?full_name=user%2Fproject", lambda route: route.fulfill(json={"repo": fixture}))
    open_overview_fixture(page)
    playwright.expect(page.locator("#overviewContent")).to_be_visible()
    playwright.expect(page.locator("#overviewStats")).to_contain_text("Issues")
    playwright.expect(page.locator("#overviewCommit")).to_have_text("Нет данных о коммите")
    page.locator("#overviewSettings summary").click()
    page.locator("#overviewDefaultBranch").fill("feature/new")
    calls = []
    def save(route):
        data = route.request.post_data_json
        calls.append(data)
        route.fulfill(json={"ok": True, "settings": data["desired"]})
    page.route(f"{ORIGIN}/repos/settings?full_name=user%2Fproject", save)
    page.once("dialog", lambda dialog: dialog.dismiss())
    page.locator("#overviewSaveBtn").click()
    assert not calls
    page.once("dialog", lambda dialog: dialog.accept())
    page.locator("#overviewSaveBtn").click()
    playwright.expect(page.locator("#overviewResult")).to_contain_text("Настройки сохранены")
    assert calls[0]["repository_id"] == 42 and calls[0]["confirm_default_branch"] is True
    assert calls[0]["desired"]["default_branch"] == "feature/new"


def test_repository_overview_readonly_and_stale_response(preview_page):
    page, _ = preview_page
    delayed = []
    page.route(f"{ORIGIN}/repos/overview?full_name=user%2Fproject", lambda route: delayed.append(route))
    page.route(f"{ORIGIN}/repos/overview?full_name=user%2Fother", lambda route: route.fulfill(json={"repo": overview_fixture("user/other", False)}))
    with page.expect_request(f"{ORIGIN}/repos/overview?full_name=user%2Fproject"):
        open_overview_fixture(page)
    page.locator("#repoOverviewModal [data-close]").click()
    page.locator(".repo-item").filter(has_text="user/other").get_by_role("button", name="Обзор").click()
    playwright.expect(page.locator("#overviewContent")).to_be_visible()
    delayed[0].fulfill(json={"repo": overview_fixture()})
    page.locator("#overviewSettings summary").click()
    playwright.expect(page.locator("#overviewSaveBtn")).to_be_disabled()
    playwright.expect(page.locator("#overviewRepoName")).to_have_text("user/other")


def publication_review_fixture(partial=True, history=False):
    return {"stamp": "a" * 64, "proof": "b" * 64, "expires": 9999999999,
            "repository": "user/sample", "target": None, "partial_allowed": partial, "history_transfer": history,
            "files": [
                {"id": "c" * 64, "path": "keep.txt", "status": "added", "old_size": None,
                 "new_size": 5, "binary": False, "diff": "+<img src=x onerror=alert(1)>"},
                {"id": "d" * 64, "path": "skip.bin", "status": "added", "old_size": None,
                 "new_size": 3, "binary": True, "diff": None},
            ]}


def test_publication_review_selects_files_and_passes_receipt(preview_page):
    page, _ = preview_page
    prepare_project(page)
    page.route(f"{ORIGIN}/publish/preview", lambda route: route.fulfill(json=publication_review_fixture()))
    calls = intercept_publish(page, lambda route: route.fulfill(json={"ok": True, "errors": [], "warnings": []}))
    page.locator("#reviewChangesBtn").click()
    playwright.expect(page.locator("#changesContent")).to_be_visible()
    playwright.expect(page.locator("#changesTarget")).to_contain_text("Целевая ветка отсутствует")
    row = page.locator(".changes-row").filter(has_text="keep.txt")
    row.get_by_role("button", name="Diff").click()
    playwright.expect(page.locator("#changesDiff")).to_have_text("+<img src=x onerror=alert(1)>")
    playwright.expect(page.locator("#changesDiff img")).to_have_count(0)
    page.locator(".changes-row").filter(has_text="skip.bin").get_by_role("checkbox").uncheck()
    page.locator("#changesUseBtn").click()
    playwright.expect(page.locator("#reviewSummary")).to_contain_text("1 из 2")
    with page.expect_response(f"{ORIGIN}/publish"):
        wizard_control(page, "#publishBtn").click()
    assert calls[-1][1]["review"]["selected"] == ["c" * 64]
    assert calls[0][1]["review"] == calls[-1][1]["review"]


def test_publication_review_invalidated_by_form_change(preview_page):
    page, _ = preview_page
    prepare_project(page)
    page.route(f"{ORIGIN}/publish/preview", lambda route: route.fulfill(json=publication_review_fixture()))
    page.locator("#reviewChangesBtn").click()
    playwright.expect(page.locator("#changesUseBtn")).to_be_enabled()
    page.locator("#changesUseBtn").click()
    wizard_control(page, "#repoBranch").fill("other")
    playwright.expect(page.locator("#publishBtn")).to_be_disabled()
    playwright.expect(page.locator("#reviewSummary")).to_contain_text("устарел")
    page.locator("#reviewChangesBtn").click()
    playwright.expect(page.locator("#changesUseBtn")).to_be_enabled()
    page.locator("#changesModal [data-close]").click()
    playwright.expect(page.locator("#publishBtn")).to_be_disabled()


def test_publication_review_disallows_partial_when_unsafe(preview_page):
    page, _ = preview_page
    prepare_project(page)
    page.route(f"{ORIGIN}/publish/preview", lambda route: route.fulfill(json=publication_review_fixture(False)))
    page.locator("#reviewChangesBtn").click()
    playwright.expect(page.locator("#changesRestriction")).to_contain_text("небезопасен")
    playwright.expect(page.locator(".changes-row").first.get_by_role("checkbox")).to_be_disabled()
    playwright.expect(page.locator("#changesNoneBtn")).to_be_disabled()
    playwright.expect(page.locator("#changesUseBtn")).to_be_enabled()
    page.locator("#changesUseBtn").click()
    playwright.expect(page.locator("#reviewSummary")).to_contain_text("2 из 2")


def test_publication_review_requires_explicit_history_confirmation(preview_page):
    page, _ = preview_page
    prepare_project(page)
    fixture = publication_review_fixture(False, True)
    fixture["files"] = []
    page.route(f"{ORIGIN}/publish/preview", lambda route: route.fulfill(json=fixture))
    page.locator("#reviewChangesBtn").click()
    playwright.expect(page.locator("#changesHistoryWarning")).to_be_visible()
    playwright.expect(page.locator("#changesUseBtn")).to_be_disabled()
    page.locator("#changesConfirmHistory").check()
    playwright.expect(page.locator("#changesUseBtn")).to_be_enabled()
    page.locator("#changesUseBtn").click()
    playwright.expect(page.locator("#reviewSummary")).to_contain_text("0 из 0")


def mock_changelog_generator(page, calls):
    page.route(f"{ORIGIN}/changelog/refs", lambda route: route.fulfill(json={
        "refs": [{"ref": "refs/tags/v0", "name": "v0", "kind": "tag"}], "has_head": True}))
    def generate(route):
        data = route.request.post_data_json
        calls.append(data)
        route.fulfill(json={"body": "# Draft\n![image](https://assets.example.invalid/badge.png)\n<script>alert(1)</script>",
                            "version": data["version"], "count": 1,
                            "base": "a" * 40 if data["base"] else None, "target": "b" * 40})
    page.route(f"{ORIGIN}/changelog/generate", generate)


def test_changelog_generator_standalone_requires_explicit_range(preview_page):
    page, requests = preview_page
    prepare_project(page)
    calls = []
    mock_changelog_generator(page, calls)
    page.locator("#generateChangelogBtn").click()
    playwright.expect(page.locator("#changelogSource")).to_contain_text("/synthetic/project")
    playwright.expect(page.locator("#changelogResult")).to_have_text("Выберите диапазон.")
    page.locator("#changelogVersion").fill("v2")
    playwright.expect(page.locator("#changelogGenerate")).to_be_disabled()
    page.locator("#changelogInitial").check()
    page.locator("#changelogGenerate").click()
    playwright.expect(page.locator("#changelogDraft")).to_have_value("# Draft\n![image](https://assets.example.invalid/badge.png)\n<script>alert(1)</script>")
    playwright.expect(page.locator("#changelogRange")).to_contain_text("Коммитов: 1")
    assert calls == [{"folder": "/synthetic/project", "base": "", "target": "HEAD", "version": "v2"}]
    page.locator("#changelogPreviewBtn").click()
    frame = page.frame_locator("#changelogPreview")
    playwright.expect(frame.locator("main")).to_contain_text("Draft")
    playwright.expect(frame.locator("img, script")).to_have_count(0)
    assert IMAGE not in requests
    playwright.expect(page.locator("#changelogUseBtn")).to_be_hidden()


def test_changelog_generator_transfer_requires_confirmation_and_does_not_save(preview_page):
    page, requests = preview_page
    prepare_project(page)
    open_fixture_release(page)
    page.get_by_role("button", name="ChangeLog", exact=True).last.click()
    playwright.expect(page.locator("#releaseChangelogEditor")).to_have_value("# Old")
    calls = []
    mock_changelog_generator(page, calls)
    page.locator("#releaseGenerateChangelogBtn").click()
    playwright.expect(page.locator("#changelogDestination")).to_contain_text("user/project · v1")
    playwright.expect(page.locator("#changelogVersion")).to_have_value("v1")
    page.locator("#changelogBase").fill("refs/tags/v0")
    page.locator("#changelogGenerate").click()
    playwright.expect(page.locator("#changelogUseBtn")).to_be_enabled()
    page.locator("#changelogDraft").fill("# Edited manually")
    page.once("dialog", lambda dialog: dialog.dismiss())
    page.locator("#changelogUseBtn").click()
    playwright.expect(page.locator("#changelogModal")).to_be_visible()
    playwright.expect(page.locator("#releaseChangelogEditor")).to_have_value("# Old")
    page.once("dialog", lambda dialog: dialog.accept())
    page.locator("#changelogUseBtn").click()
    playwright.expect(page.locator("#releaseChangelogEditor")).to_have_value("# Edited manually")
    assert calls[0]["version"] == "v1"
    assert not any("/body?" in url for url in requests)


def test_changelog_generator_create_release_transfer_and_stale_editor(preview_page):
    page, requests = preview_page
    prepare_project(page)
    open_fixture_release(page)
    page.locator("#addReleaseBtn").click()
    page.locator("#createReleaseTag").fill("v2")
    calls = []
    mock_changelog_generator(page, calls)
    page.locator("#createGenerateChangelogBtn").click()
    page.locator("#changelogBase").fill("refs/tags/v0")
    page.locator("#changelogGenerate").click()
    playwright.expect(page.locator("#changelogUseBtn")).to_be_enabled()
    page.locator("#createReleaseTag").evaluate("el => el.value = 'v3'")
    page.locator("#changelogUseBtn").click()
    playwright.expect(page.locator("#changelogResult")).to_contain_text("изменились")
    playwright.expect(page.locator("#createReleaseBody")).to_have_value("")
    page.locator("#changelogModal [data-close]").first.click()
    page.locator("#createGenerateChangelogBtn").click()
    playwright.expect(page.locator("#changelogVersion")).to_have_value("v3")
    page.locator("#changelogBase").fill("refs/tags/v0")
    page.locator("#changelogGenerate").click()
    playwright.expect(page.locator("#changelogUseBtn")).to_be_enabled()
    page.locator("#changelogDraft").fill("# New release draft")
    page.once("dialog", lambda dialog: dialog.accept())
    page.locator("#changelogUseBtn").click()
    playwright.expect(page.locator("#createReleaseBody")).to_have_value("# New release draft")
    assert not any("/repos/releases/v3?" in url for url in requests)


def test_changelog_generator_blocks_pending_folder_change_and_ignores_old_response(preview_page):
    page, _ = preview_page
    prepare_project(page)
    pending = []
    page.route(f"{ORIGIN}/select-folder", lambda route: pending.append(route))
    with page.expect_request(f"{ORIGIN}/select-folder"):
        wizard_control(page, "#selectFolderBtn").click()
    playwright.expect(page.locator("#generateChangelogBtn")).to_be_disabled()
    pending.pop().fulfill(json={"path": "/synthetic/new", "repo_name": "new"})
    playwright.expect(page.locator("#generateChangelogBtn")).to_be_enabled()
    page.route(f"{ORIGIN}/changelog/refs", lambda route: pending.append(route))
    with page.expect_request(f"{ORIGIN}/changelog/refs"):
        page.locator("#generateChangelogBtn").click()
    playwright.expect(page.locator("#changelogSource")).to_contain_text("/synthetic/new")
    page.locator("#changelogModal [data-close]").first.click()
    page.route(f"{ORIGIN}/changelog/refs", lambda route: route.fulfill(json={"refs": [], "has_head": True}))
    page.locator("#generateChangelogBtn").click()
    playwright.expect(page.locator("#changelogResult")).to_have_text("Выберите диапазон.")
    pending.pop().fulfill(json={"refs": [{"ref": "refs/tags/stale"}], "has_head": False})
    page.locator("#changelogVersion").fill("v2")
    page.locator("#changelogInitial").check()
    playwright.expect(page.locator("#changelogGenerate")).to_be_enabled()
    playwright.expect(page.locator("#changelogRefs option[value='refs/tags/stale']")).to_have_count(0)


def test_project_templates_preview_conflict_then_create_only_explicitly(preview_page):
    page, _ = preview_page
    prepare_project(page)
    previews, saves = [], []
    def preview(route):
        data = route.request.post_data_json["data"]
        previews.append(data)
        route.fulfill(json={"files": {name: "Fixture content for " + name for name in data["files"]},
                            "existing": ["README.md"] if "README.md" in data["files"] else [],
                            "proof": "a" * 64, "expires": 9999999999})
    def save(route):
        data = route.request.post_data_json
        saves.append(data)
        route.fulfill(json={"ok": True, "created": data["data"]["files"]})
    page.route(f"{ORIGIN}/templates/preview", preview)
    page.route(f"{ORIGIN}/templates/save", save)
    page.locator("#templatesBtn").click()
    playwright.expect(page.locator("#templatesSource")).to_contain_text("/synthetic/project")
    page.locator("#templatesStack").select_option("rust")
    page.locator("#templatesPreviewBtn").click()
    playwright.expect(page.locator("#templatesExisting")).to_contain_text("README.md")
    playwright.expect(page.locator("#templatesSaveBtn")).to_be_disabled()
    page.locator("#templatesFiles input[value='README.md']").uncheck()
    page.locator("#templatesFiles input[value='LICENSE']").check()
    playwright.expect(page.locator("#templatesPreviewBtn")).to_be_disabled()
    page.locator("#templatesLicense").select_option("MIT")
    page.locator("#templatesHolder").fill("Example Owner")
    page.locator("#templatesYear").fill("2026")
    page.locator("#templatesPreviewBtn").click()
    playwright.expect(page.locator("#templatesSaveBtn")).to_be_enabled()
    page.locator("#templatesPreviewFile").select_option("LICENSE")
    playwright.expect(page.locator("#templatesPreviewText")).to_have_value("Fixture content for LICENSE")
    page.once("dialog", lambda dialog: dialog.dismiss())
    page.locator("#templatesSaveBtn").click()
    assert not saves
    page.once("dialog", lambda dialog: dialog.accept())
    page.locator("#templatesSaveBtn").click()
    playwright.expect(page.locator("#templatesResult")).to_contain_text("Созданы:")
    assert saves[0]["confirm"] is True and saves[0]["data"] == previews[-1]
    assert "README.md" not in saves[0]["data"]["files"]


@pytest.mark.parametrize("created,existing,expected", [([], ["README.md"], "Новые файлы не созданы."),
                                                     (["README.md"], [], "Созданы: README.md.")])
def test_project_templates_reports_exact_failed_batch(preview_page, created, existing, expected):
    page, _ = preview_page
    prepare_project(page)
    page.route(f"{ORIGIN}/templates/preview", lambda route: route.fulfill(json={
        "files": {name: "Fixture" for name in route.request.post_data_json["data"]["files"]},
        "existing": [], "proof": "a" * 64, "expires": 9999999999}))
    page.route(f"{ORIGIN}/templates/save", lambda route: route.fulfill(status=409, json={
        "error": "Fixture", "created": created, "existing": existing}))
    page.locator("#templatesBtn").click()
    page.locator("#templatesPreviewBtn").click()
    playwright.expect(page.locator("#templatesSaveBtn")).to_be_enabled()
    page.once("dialog", lambda dialog: dialog.accept())
    page.locator("#templatesSaveBtn").click()
    playwright.expect(page.locator("#templatesResult")).to_contain_text(expected)
    if existing:
        playwright.expect(page.locator("#templatesResult")).to_contain_text("Уже существуют: README.md.")
    playwright.expect(page.locator("#templatesSaveBtn")).to_be_disabled()


def mock_update_checker(page, calls, *, available=True):
    selection = {"version": "v9.0.0-beta", "name": "PortfolioForge-v9.0.0-beta-linux-x86_64.run",
                 "size": 123, "sha256": "a" * 64, "id": 42}
    page.route(f"{ORIGIN}/updates/check", lambda route: route.fulfill(json={
        "current": "v0.7.0-beta", "available": available, "version": selection["version"] if available else None,
        "notes": "# Release\n![image](https://assets.example.invalid/badge.png)\n<script>alert(1)</script>",
        "notes_truncated": False, "selection": selection if available else None,
        "proof": "b" * 64, "expires": 9999999999, "warning": ""}))
    def download(route):
        calls.append(route.request.post_data_json)
        route.fulfill(json={"ok": True, "path": "/synthetic/downloads/" + selection["name"], "sha256": selection["sha256"]})
    page.route(f"{ORIGIN}/updates/download", download)
    return selection


def test_update_checker_manual_download_and_safe_notes(preview_page):
    page, requests = preview_page
    calls = []
    selection = mock_update_checker(page, calls)
    open_updates(page)
    playwright.expect(page.locator("#updatesDownloadBtn")).to_be_disabled()
    assert not any("/updates/check" in url for url in requests)
    page.locator("#updatesCheckBtn").click()
    playwright.expect(page.locator("#updatesVersion")).to_contain_text(selection["version"])
    frame = page.frame_locator("#updatesNotes")
    playwright.expect(frame.locator("main")).to_contain_text("Release")
    playwright.expect(frame.locator("script,img")).to_have_count(0)
    assert IMAGE not in requests
    playwright.expect(page.locator("#updatesDownloadBtn")).to_be_enabled()
    page.once("dialog", lambda dialog: dialog.dismiss())
    page.locator("#updatesDownloadBtn").click()
    assert not calls
    page.once("dialog", lambda dialog: dialog.accept())
    page.locator("#updatesDownloadBtn").click()
    playwright.expect(page.locator("#updatesResult")).to_contain_text("SHA-256 совпадает")
    playwright.expect(page.locator("#updatesSaved")).to_contain_text(selection["name"])
    assert calls == [{"selection": selection, "proof": "b" * 64, "expires": 9999999999, "confirm": True}]
    playwright.expect(page.locator("#updatesDownloadBtn")).to_be_disabled()


def test_update_checker_network_failure_and_about_author_offline(preview_page):
    page, requests = preview_page
    page.route(f"{ORIGIN}/updates/check", lambda route: route.fulfill(status=502, json={"error": "GitHub недоступен"}))
    open_updates(page)
    page.locator("#updatesCheckBtn").click()
    playwright.expect(page.locator("#updatesResult")).to_have_text("GitHub недоступен")
    playwright.expect(page.locator("#updatesCheckBtn")).to_be_enabled()
    page.locator("#updatesModal [data-close]").first.click()
    playwright.expect(page.locator("#openLibraryBtn")).to_be_enabled()
    opened = []
    def open_profile(route):
        opened.append(route.request.post_data_json)
        route.fulfill(json={"ok": True})
    page.route(f"{ORIGIN}/author/open", open_profile)
    page.locator("#appSettingsBtn").click()
    playwright.expect(page.locator("#aboutAuthorSection")).to_contain_text("qwexhausted")
    playwright.expect(page.locator("#authorProfileUrl")).to_have_text("https://github.com/qwexhausted21")
    playwright.expect(page.locator(".author-avatar")).to_be_visible()
    assert not opened
    page.locator("#authorOpenBtn").click()
    playwright.expect(page.locator("#authorResult")).to_contain_text("системному браузеру")
    assert opened == [{}]
    assert not any(url.startswith("https://github.com") for url in requests)


def test_update_checker_cancel_download_and_retry_after_error(preview_page):
    page, _ = preview_page
    calls = []
    mock_update_checker(page, calls)
    open_updates(page)
    page.locator("#updatesCheckBtn").click()
    playwright.expect(page.locator("#updatesDownloadBtn")).to_be_enabled()
    page.route(f"{ORIGIN}/updates/download", lambda route: route.fulfill(json={"cancelled": True}))
    page.once("dialog", lambda dialog: dialog.accept())
    page.locator("#updatesDownloadBtn").click()
    playwright.expect(page.locator("#updatesResult")).to_have_text("Загрузка отменена.")
    playwright.expect(page.locator("#updatesDownloadBtn")).to_be_enabled()
    page.route(f"{ORIGIN}/updates/download", lambda route: route.fulfill(status=502, json={"error": "SHA-256 не совпадает"}))
    page.once("dialog", lambda dialog: dialog.accept())
    page.locator("#updatesDownloadBtn").click()
    playwright.expect(page.locator("#updatesResult")).to_have_text("SHA-256 не совпадает")
    playwright.expect(page.locator("#updatesDownloadBtn")).to_be_disabled()
    playwright.expect(page.locator("#updatesCheckBtn")).to_be_enabled()


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_update_checker_no_update_unsupported_asset_and_author_theme(preview_page, theme):
    page, _ = preview_page
    if page.locator("html").get_attribute("data-theme") != theme:
        page.locator("#appSettingsBtn").click()
        page.locator("#toggleThemeBtn").click()
        page.locator("[data-nav=dashboard]").click()
    playwright.expect(page.locator("html")).to_have_attribute("data-theme", theme)
    mock_update_checker(page, [], available=False)
    open_updates(page)
    page.locator("#updatesCheckBtn").click()
    playwright.expect(page.locator("#updatesResult")).to_have_text("Более новая версия не найдена.")
    page.route(f"{ORIGIN}/updates/check", lambda route: route.fulfill(json={
        "current": "v0.7.0-beta", "available": True, "version": "v9.0.0-beta", "notes": "# Release",
        "notes_truncated": False, "selection": None, "warning": "Нет совместимого установщика."}))
    page.locator("#updatesCheckBtn").click()
    playwright.expect(page.locator("#updatesAsset")).to_have_text("Нет совместимого установщика.")
    playwright.expect(page.locator("#updatesDownloadBtn")).to_be_disabled()
    playwright.expect(page.frame_locator("#updatesNotes").locator("html")).to_have_attribute("data-theme", theme)
    page.locator("#updatesModal [data-close]").first.click()
    page.locator("#appSettingsBtn").click()
    playwright.expect(page.locator(".author-avatar")).to_be_visible()
    playwright.expect(page.locator("#authorOpenBtn")).to_be_enabled()


def test_merge_local_wizard_requires_history_and_confirmation(preview_page):
    page, _ = preview_page
    prepare_project(page)
    paths = iter(["/synthetic/a", "/synthetic/b", "/synthetic/output"])
    page.route(f"{ORIGIN}/merge/select-folder", lambda route: route.fulfill(json={
        "path": next(paths), "proof": "a"*64, "expires": 9999999999}))
    page.route(f"{ORIGIN}/changelog/refs", lambda route: route.fulfill(json={"refs":[]}))
    plans = []
    def preview(route):
        plans.append(route.request.post_data_json)
        route.fulfill(json={"blocked":False, "conflicts":[], "changes":[{"path":"a.txt","status":"added"}],
            "base":None, "left_head":None, "right_head":None, "tree":"c"*40,
            "stamp":"d"*64,"proof":"e"*64,"expires":9999999999,"file_count":2})
    page.route(f"{ORIGIN}/merge/preview", preview)
    applies = []
    def apply(route):
        applies.append(route.request.post_data_json)
        route.fulfill(json={"ok":True,"path":"/synthetic/output/merged-project","commit":"f"*40,"tree":"c"*40})
    page.route(f"{ORIGIN}/merge/apply", apply)
    page.locator("#mergeBtn").click()
    for key, path in zip(("Left","Right","Destination"), ("/synthetic/a","/synthetic/b","/synthetic/output")):
        page.locator(f"#merge{key}Btn").click()
        playwright.expect(page.locator(f"#merge{key}Path")).to_have_text(path)
    page.locator("#mergeUnrelated").check()
    page.locator("#mergePreviewBtn").click()
    playwright.expect(page.locator("#mergePlan")).to_be_visible()
    playwright.expect(page.locator("#mergeApplyBtn")).to_be_disabled()
    page.locator("#mergeConfirmHistory").check()
    playwright.expect(page.locator("#mergeApplyBtn")).to_be_enabled()
    page.once("dialog", lambda dialog: dialog.accept())
    page.locator("#mergeApplyBtn").click()
    playwright.expect(page.locator("#mergeSaved")).to_contain_text("/synthetic/output/merged-project")
    assert applies[0]["data"] == plans[0]["data"]
    assert applies[0]["confirm_history"] is True


def test_merge_remote_wizard_reviews_before_any_publication(preview_page):
    page, requests = preview_page
    prepare_project(page)
    fixture = publication_review_fixture(False, True)
    fixture.update(target="f"*40, merge_base="e"*40, merge_conflicts=[
        {"path":"keep.txt","kind":"text","resolution":"local"}])
    previews = []
    def review(route):
        previews.append(route.request.post_data_json)
        route.fulfill(json=fixture)
    page.route(f"{ORIGIN}/publish/preview", review)
    page.locator("#mergeBtn").click()
    page.locator("#mergeMode").select_option("remote")
    page.locator("#mergePolicy").select_option("local")
    page.once("dialog", lambda dialog: dialog.accept())
    page.locator("#mergePreviewBtn").click()
    playwright.expect(page.locator("#changesMergeInfo")).to_be_visible()
    playwright.expect(page.locator("#changesMergeConflicts")).to_contain_text("keep.txt")
    assert previews[0]["auto_merge"] == {"policy":"local","allow_unrelated":False}
    assert f"{ORIGIN}/publish" not in requests
    playwright.expect(page.locator("#changesUseBtn")).to_be_disabled()
    page.locator("#changesConfirmHistory").check()
    page.locator("#changesUseBtn").click()
    playwright.expect(page.locator("#reviewSummary")).to_contain_text("2 из 2")
    wizard_control(page, "#repoBranch").fill("changed")
    playwright.expect(page.locator("#publishBtn")).to_be_disabled()


def test_forge_dashboard_populated_overview_clears_after_failed_refresh(preview_page):
    page, _ = preview_page
    page.route(f"{ORIGIN}/repos", lambda route: route.fulfill(json=[
        {"name":"project", "full_name":"user/project","url":"https://github.com/user/project"}]))
    page.route(f"{ORIGIN}/repos/overview?full_name=user%2Fproject", lambda route: route.fulfill(json={"repo":overview_fixture()}))
    page.locator("#openLibraryBtn").click()
    page.locator(".repo-item").filter(has_text="user/project").get_by_role("button", name="Заполнить форму").click()
    page.set_viewport_size({"width":1536,"height":960})
    page.locator("#forgeNav [data-nav='dashboard']").click()
    page.locator("#repositorySettings").click()
    playwright.expect(page.locator("#overviewContent")).to_be_visible()
    page.locator("#repoOverviewModal [data-close]").click()
    playwright.expect(page.locator("#dashStars")).to_have_text("8")
    page.route(f"{ORIGIN}/repos/overview?full_name=user%2Fproject", lambda route: route.fulfill(status=404,json={"error":"Fixture access lost"}))
    page.locator("#repositorySettings").click()
    playwright.expect(page.locator("#overviewResult")).to_contain_text("Fixture access lost")
    page.locator("#repoOverviewModal [data-close]").click()
    playwright.expect(page.locator("#dashStars")).to_have_text("—")


def test_forge_dashboard_narrow_search_and_active_cancel(preview_page, ws_routes):
    page, _ = preview_page
    playwright.expect(page.locator("#forgeNav [data-nav='dashboard']")).to_have_attribute("aria-current","page")
    page.set_viewport_size({"width":1536,"height":960})
    page.locator("#forgeNav [data-nav='dashboard']").click()
    page.locator("#forgeSearch").fill("шаблоны")
    page.set_viewport_size({"width":680,"height":560})
    playwright.expect(page.locator("#forgeNav [data-nav='dashboard']")).to_be_visible()
    page.set_viewport_size({"width":1536,"height":960})
    playwright.expect(page.locator("#forgeSearch")).to_have_value("")
    ws_routes[0].send(json.dumps(publication_frame(1,"running",percent=45,message="Fixture running")))
    playwright.expect(page.locator("#progressSection")).to_contain_text("Fixture running")
    playwright.expect(page.locator("#progressBar")).to_have_attribute("value","45")
    playwright.expect(page.locator("#cancelPublishBtn")).to_be_enabled()
    ws_routes[0].send(json.dumps(publication_frame(2,"committing",percent=90)))
    playwright.expect(page.locator("#cancelPublishBtn")).to_be_disabled()


def test_forge_compact_publication_cancel_remains_scrollable(preview_page, ws_routes):
    page, _ = preview_page
    page.set_viewport_size({"width":850, "height":570})
    page.locator("#forgeNav [data-nav='dashboard']").click()
    ws_routes[0].send(json.dumps(publication_frame(1,"running",percent=45,message="Fixture running")))
    cancel = page.locator("#cancelPublishBtn")
    playwright.expect(cancel).to_be_enabled()
    cancel.scroll_into_view_if_needed()
    rect = cancel.bounding_box()
    assert rect and rect["y"] >= 0 and rect["y"] + rect["height"] <= 570


def test_profile_readme_preview_and_explicit_save(preview_page):
    page, requests = preview_page
    identity = {"account_id": 123, "login": "fixture-user", "repo_id": 456,
                "branch": "main", "head": "a" * 40, "sha": "b" * 40}
    writes = []
    def readme(route):
        if route.request.method == "GET":
            route.fulfill(json={"identity": identity, "content": "# Old profile",
                                "proof": "c" * 64, "expires": 2000000000})
        else:
            writes.append(route.request.post_data_json)
            route.fulfill(json={"ok": True, "changed": True})
    page.route(f"{ORIGIN}/profile/readme", readme)
    page.locator("#accountSwitchBtn").click()
    page.locator("#profileBtn").click()
    playwright.expect(page.locator("#profileReadmeEditor")).to_have_value("# Old profile")
    playwright.expect(page.locator("#profileSaveBtn")).to_be_disabled()
    assert page.locator("#profileLink").get_attribute("href") == "https://github.com/fixture-user"
    page.locator("#profileReadmeEditor").fill("# New profile\n![external](https://unexpected.example.invalid/image.png)")
    page.locator("#profilePreviewBtn").click()
    playwright.expect(page.frame_locator("#profilePreview").locator("h1")).to_have_text("New profile")
    assert page.frame_locator("#profilePreview").locator("img").count() == 0
    assert not any("unexpected.example.invalid" in url for url in requests)
    playwright.expect(page.locator("#profileSaveBtn")).to_be_disabled()
    page.locator("#profileConfirm").check()
    playwright.expect(page.locator("#profileSaveBtn")).to_be_enabled()
    page.on("dialog", lambda dialog: dialog.accept())
    page.locator("#profileSaveBtn").click()
    playwright.expect(page.locator("#profileResult")).to_contain_text("сохранён")
    assert len(writes) == 1 and writes[0]["identity"] == identity and writes[0]["confirm"] is True
    assert writes[0]["content"].startswith("# New profile")
    playwright.expect(page.locator("#profileSaveBtn")).to_be_disabled()


def test_profile_refresh_drops_stale_identity(preview_page):
    page, _ = preview_page
    playwright.expect(page.locator("#accountLogin")).to_have_text("@fixture-user")
    page.route(f"{ORIGIN}/profile", lambda route: route.fulfill(status=401, json={"error":"Fixture access lost"}))
    page.locator("#accountSwitchBtn").click()
    page.locator("#accountRefreshBtn").click()
    playwright.expect(page.locator("#accountLogin")).to_have_text("Не подключён")
    playwright.expect(page.locator("#accountDetails")).to_be_hidden()
    playwright.expect(page.locator("#profileBtn")).to_be_disabled()
    playwright.expect(page.locator("#accountResult")).to_contain_text("Fixture access lost")


def test_profile_failed_save_preserves_unsaved_draft(preview_page):
    page, _ = preview_page
    identity = {"account_id":123,"login":"fixture-user","repo_id":456,
                "branch":"main","head":"a"*40,"sha":"b"*40}
    reads = []
    def readme(route):
        if route.request.method == "GET":
            reads.append(1)
            route.fulfill(json={"identity":identity,"content":"# Old profile",
                                "proof":"c"*64,"expires":2000000000})
        else:
            route.fulfill(status=409,json={"error":"Fixture conflict"})
    page.route(f"{ORIGIN}/profile/readme",readme)
    page.locator("#accountSwitchBtn").click()
    page.locator("#profileBtn").click()
    playwright.expect(page.locator("#profileReadmeEditor")).to_have_value("# Old profile")
    page.locator("#profileReadmeEditor").fill("# Unsaved draft")
    page.locator("#profileConfirm").check()
    page.once("dialog",lambda dialog:dialog.accept())
    page.locator("#profileSaveBtn").click()
    playwright.expect(page.locator("#profileResult")).to_contain_text("Fixture conflict")
    playwright.expect(page.locator("#profileSaveBtn")).to_be_disabled()
    page.once("dialog",lambda dialog:dialog.dismiss())
    page.locator("#profileReloadBtn").click()
    assert len(reads) == 1
    playwright.expect(page.locator("#profileReadmeEditor")).to_have_value("# Unsaved draft")
    page.once("dialog",lambda dialog:dialog.dismiss())
    page.locator("#profileModal [data-close]").click()
    playwright.expect(page.locator("#profileModal")).to_be_visible()
    page.once("dialog",lambda dialog:dialog.accept())
    page.locator("#profileReloadBtn").click()
    playwright.expect(page.locator("#profileReadmeEditor")).to_have_value("# Old profile")
    assert len(reads) == 2


@pytest.mark.parametrize("theme",["light","dark"])
def test_review_changes_remains_discoverable_during_search_and_busy(preview_page,ws_routes,theme):
    page,_=preview_page
    page.set_viewport_size({"width":1536,"height":960})
    page.evaluate("(theme)=>document.documentElement.dataset.theme=theme",theme)
    page.locator("#forgeSearch").fill("шаблоны")
    button=page.locator("#reviewChangesBtn")
    playwright.expect(button).to_be_visible()
    ws_routes[0].send(json.dumps(publication_frame(1,"running")))
    playwright.expect(button).to_be_disabled()
    playwright.expect(button).to_be_visible()
    ws_routes[0].send(json.dumps(publication_frame(2,"failed")))
    playwright.expect(button).to_be_enabled()
    page.set_viewport_size({"width":680,"height":560})
    playwright.expect(button).to_be_visible()
    assert button.get_attribute("aria-label")=="Просмотр изменений"


def test_release_target_auto_loads_confirmed_org_repo(preview_page):
    page,_=preview_page
    prepare_project(page)
    requests=[]
    def resolve(route):
        requests.append(route.request.post_data_json)
        route.fulfill(json={"full_name":"FixtureOrg/sample"})
    page.route(f"{ORIGIN}/repos/resolve-release-target",resolve)
    page.route(f"{ORIGIN}/repos/tags?full_name=FixtureOrg%2Fsample",lambda route:route.fulfill(json={"tags":[{"name":"v1","sha":"a"*40}]}))
    wizard_control(page, "#viewTagsBtn").click()
    playwright.expect(page.locator("#releaseRepoName")).to_have_value("FixtureOrg/sample")
    playwright.expect(page.locator("#releaseTagsList")).to_contain_text("v1")
    assert requests==[{"project_name":"sample","selected_repo":"","folder":"/synthetic/project"}]


def test_release_target_manual_entry_wins_after_async_resolution(preview_page):
    page,requests=preview_page
    prepare_project(page)
    pending=[]
    page.route(f"{ORIGIN}/repos/resolve-release-target",lambda route:pending.append(route))
    page.route(f"{ORIGIN}/repos/tags?full_name=manual%2Fsample",lambda route:route.fulfill(json={"tags":[{"name":"manual-tag","sha":"a"*40}]}))
    wizard_control(page, "#viewTagsBtn").click()
    playwright.expect(page.locator("#releaseTagsResult")).to_contain_text("Определяем")
    page.locator("#releaseRepoName").fill("manual/sample")
    page.locator("#releaseRepoName").press("Tab")
    playwright.expect(page.locator("#releaseTagsList")).to_contain_text("manual-tag")
    assert len(pending)==1
    with page.expect_response(lambda response: response.url.endswith("/repos/resolve-release-target")) as late:
        pending[0].fulfill(json={"full_name":"old/sample"})
    late.value.finished()
    page.evaluate("new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))")
    assert not any(url.endswith("/repos/tags?full_name=old%2Fsample") for url in requests)
    playwright.expect(page.locator("#releaseRepoName")).to_have_value("manual/sample")
    playwright.expect(page.locator("#releaseTagsList")).to_contain_text("manual-tag")


def test_release_target_waits_for_project_readme_before_opening(preview_page):
    page,_=preview_page
    pending=[]
    page.route(f"{ORIGIN}/select-folder",lambda route:route.fulfill(json={"path":"/synthetic/project","repo_name":"sample"}))
    page.route(f"{ORIGIN}/readme/load",lambda route:pending.append(route))
    page.route(f"{ORIGIN}/repos/resolve-release-target",lambda route:route.fulfill(json={"full_name":"Org/sample"}))
    page.route(f"{ORIGIN}/repos/tags?full_name=Org%2Fsample",lambda route:route.fulfill(json={"tags":[]}))
    wizard_control(page, "#selectFolderBtn").click()
    playwright.expect(page.locator("#projectName")).to_have_value("sample")
    playwright.expect(page.locator("#viewTagsBtn")).to_be_disabled()
    assert len(pending)==1
    pending[0].fulfill(json={"content":"# Readme"})
    playwright.expect(page.locator("#viewTagsBtn")).to_be_enabled()
    wizard_control(page, "#viewTagsBtn").click()
    playwright.expect(page.locator("#releaseRepoName")).to_have_value("Org/sample")
    playwright.expect(page.locator("#releaseTagsList")).to_contain_text("Тегов пока нет")


def test_release_target_close_reopen_ignores_old_response(preview_page):
    page,_=preview_page
    prepare_project(page)
    pending=[]
    page.route(f"{ORIGIN}/repos/resolve-release-target",lambda route:pending.append(route))
    page.route(f"{ORIGIN}/repos/tags?full_name=second%2Fsample",lambda route:route.fulfill(json={"tags":[{"name":"new-tag","sha":"b"*40}]}))
    wizard_control(page, "#viewTagsBtn").click()
    playwright.expect(page.locator("#releaseTagsResult")).to_contain_text("Определяем")
    page.locator("#releaseModal header [data-close]").click()
    wizard_control(page, "#viewTagsBtn").click()
    playwright.expect(page.locator("#releaseTagsResult")).to_contain_text("Определяем")
    assert len(pending)==2
    pending[1].fulfill(json={"full_name":"second/sample"})
    playwright.expect(page.locator("#releaseTagsList")).to_contain_text("new-tag")
    with page.expect_response(lambda response:response.url.endswith("/repos/resolve-release-target")) as late:
        pending[0].fulfill(json={"full_name":"first/sample"})
    late.value.finished()
    page.evaluate("new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))")
    playwright.expect(page.locator("#releaseRepoName")).to_have_value("second/sample")


def test_release_target_current_publication_then_new_project(preview_page,ws_routes):
    page,_=preview_page
    prepare_project(page)
    def publish(route):
        route.fulfill(json=publication_frame(2,"succeeded",request_id=route.request.post_data_json["request_id"],
                                           url="https://github.com/published-org/sample"))
    intercept_publish(page,lambda route:route.fulfill(json={"ok":True,"errors":[],"warnings":[]}),publish)
    page.route(f"{ORIGIN}/repos/tags?full_name=published-org%2Fsample",lambda route:route.fulfill(json={"tags":[{"name":"published-tag","sha":"a"*40}]}))
    page.route(f"{ORIGIN}/repos/resolve-release-target",lambda route:route.fulfill(json={"full_name":"another-org/new-project"}))
    page.route(f"{ORIGIN}/repos/tags?full_name=another-org%2Fnew-project",lambda route:route.fulfill(json={"tags":[]}))
    wizard_control(page, "#publishBtn").click()
    playwright.expect(page.locator("#goToRepoBtn")).to_have_attribute("href","https://github.com/published-org/sample")
    wizard_control(page, "#viewTagsBtn").click()
    playwright.expect(page.locator("#releaseRepoName")).to_have_value("published-org/sample")
    playwright.expect(page.locator("#releaseTagsList")).to_contain_text("published-tag")
    page.locator("#releaseModal header [data-close]").click()
    wizard_control(page, "#projectName").fill("new-project")
    wizard_control(page, "#viewTagsBtn").click()
    playwright.expect(page.locator("#releaseRepoName")).to_have_value("another-org/new-project")


def test_settings_language_and_theme_persist_and_keep_project_data(preview_page):
    page,requests=preview_page
    prepare_project(page)
    preferences={}
    def prefs(route):
        if route.request.method=="POST":
            preferences.update(route.request.post_data_json)
            route.fulfill(json={"ok":True})
        else: route.fulfill(json=preferences)
    page.route(f"{ORIGIN}/app/preferences",prefs)
    wizard_control(page, "#description").fill("Главная")
    page.locator("#appSettingsBtn").click()
    playwright.expect(page.locator("#settingsPage")).to_be_visible()
    playwright.expect(page.locator("#homePage")).to_be_hidden()
    assert page.locator("#aboutAuthorBtn").count()==0
    assert page.locator("#aboutAuthorSection").count()==1
    page.locator("#languageSelect").select_option("en")
    playwright.expect(page.locator("#sectionTitle")).to_have_text("Settings")
    playwright.expect(page.locator("#settingsPageTitle")).to_have_text("Settings")
    playwright.expect(page.locator("#reviewChangesBtn")).to_have_accessible_name("Review changes")
    assert page.locator("#toggleThemeBtn").get_attribute("aria-label")=="Switch theme"
    if page.locator("html").get_attribute("data-theme")!="dark":
        page.locator("#toggleThemeBtn").click()
    playwright.expect(page.locator("#themeLabel")).to_have_text("Dark theme")
    page.locator("[data-nav=dashboard]").click()
    playwright.expect(page.locator("#sectionTitle")).to_have_text("Home")
    playwright.expect(page.locator("#description")).to_have_value("Главная")
    playwright.expect(page.locator("#publishBtn")).to_have_text("Publish to GitHub")
    playwright.expect(page.locator("#metaStatus")).to_have_text("Check not run")
    wizard_control(page, "#toggleReadmeEditorBtn").click()
    page.locator("#readmeEditor").fill("# Главная")
    playwright.expect(page.locator("#readmeEditor")).to_have_value("# Главная")
    playwright.expect(page.locator("#readmeModal")).to_have_accessible_name("README.md editor")
    page.locator("#readmeModal [data-close]").first.click()
    page.locator("#appSettingsBtn").click()
    page.locator("#languageSelect").select_option("ru")
    playwright.expect(page.locator("#sectionTitle")).to_have_text("Настройки")
    page.locator("#languageSelect").select_option("en")
    playwright.expect(page.locator("#sectionTitle")).to_have_text("Settings")
    # Wait until the serialized persistence request has completed before restarting.
    page.wait_for_function("() => document.documentElement.lang === 'en'")
    with page.expect_response(lambda response: response.url.endswith("/app/preferences") and response.request.method=="POST"):
        page.locator("#toggleThemeBtn").click()
    expected=page.locator("html").get_attribute("data-theme")
    assert preferences=={"language":"en","theme":expected}
    page.reload()
    page.evaluate("window.portfolioForgeStart('t'.repeat(43))")
    playwright.expect(page.locator("#homePage")).to_be_visible()
    playwright.expect(page.locator("#sectionTitle")).to_have_text("Home")
    playwright.expect(page.locator("html")).to_have_attribute("data-theme",expected)
    assert not any(url.endswith("/publish") for url in requests)


def test_managed_account_switch_clears_old_context_and_restores_controls(preview_page):
    page,requests=preview_page
    prepare_project(page)
    state={"managed":False,"active":None,"accounts":[],"generation":"a"*32}
    def accounts(route):route.fulfill(json=state)
    page.route(f"{ORIGIN}/accounts",accounts)
    def profile(route):
        active=state["active"] or 123
        route.fulfill(json={"account":{"id":active,"login":"fixture-user" if active==123 else "second-user","name":"First" if active==123 else "Second"}})
    page.route(f"{ORIGIN}/profile",profile)
    page.route(f"{ORIGIN}/publish/status",lambda route:route.fulfill(json={"type":"publication","version":5 if state["managed"] else 0,"job":None}))
    seen=[]
    def add(route):
        seen.append(route.request.headers["x-portfolioforge-account"])
        state.update(managed=True,active=202,accounts=[{"id":123,"login":"fixture-user"},{"id":202,"login":"second-user"}],generation="b"*32)
        route.fulfill(json={"ok":True,**state})
    def switch(route):
        seen.append(route.request.headers["x-portfolioforge-account"])
        assert route.request.post_data_json=={"id":123,"confirm":True}
        state.update(active=123,generation="c"*32)
        route.fulfill(json={"ok":True,**state})
    page.route(f"{ORIGIN}/accounts/add",add)
    page.route(f"{ORIGIN}/accounts/switch",switch)
    page.locator("#appSettingsBtn").click()
    page.locator("#openTokenModalBtn").click()
    page.locator("#tokenInput").fill("dummy_second_fixture")
    page.once("dialog",lambda dialog:dialog.accept())
    page.locator("#saveTokenBtn").click()
    playwright.expect(page.locator("#topAccount")).to_have_text("@second-user")
    playwright.expect(page.locator("#accountList")).to_contain_text("@fixture-user")
    playwright.expect(page.locator("#tokenInput")).to_have_value("")
    page.locator("[data-nav=dashboard]").click()
    playwright.expect(page.locator("#projectName")).to_have_value("")
    playwright.expect(page.locator("#folderPath")).to_have_text("Папка не выбрана")
    playwright.expect(page.locator("#selectFolderBtn")).to_be_enabled()
    page.locator("#appSettingsBtn").click()
    page.once("dialog",lambda dialog:dialog.accept())
    page.get_by_role("button",name="Переключить",exact=True).click()
    playwright.expect(page.locator("#topAccount")).to_have_text("@fixture-user")
    assert seen==["a"*32,"b"*32]
    assert not any(url.endswith("/publish") for url in requests)


def test_repository_browser_uses_text_only_and_keeps_canonical_selection(preview_page):
    page,requests=preview_page
    repo={"id":42,"full_name":"FixtureOrg/sample","name":"sample","description":"Example","visibility":"public","private":False,"language":"Python"}
    page.route(f"{ORIGIN}/repos/browse-list?page=1",lambda route:route.fulfill(json={"repos":[repo],"more":False}))
    calls=[]
    def browse(route):
        from urllib.parse import parse_qs,urlsplit
        q=parse_qs(urlsplit(route.request.url).query)
        path=q.get("path",[""])[0];view=q.get("view",["files"])[0]
        calls.append((q["full_name"][0],path,view))
        result={"repo":repo,"branch":"main","branches":["main"],"branches_limited":False,"view":view,"path":path,"head":"a"*40,"items":[],"text":None,"limited":False}
        if view=="files" and not path:result["items"]=[{"name":"README.md","kind":"file","size":20,"sha":"b"*40},{"name":"link","kind":"unsupported","size":3,"sha":"c"*40}]
        elif view=="files":result["text"]="<script>window.pwned=1</script>\nГлавная"
        elif view=="commits":result["items"]=[{"sha":"d"*40,"title":"First"}]
        else:result["items"]=[{"tag":"v1","title":"Release","draft":False,"prerelease":False}]
        route.fulfill(json=result)
    page.route(f"{ORIGIN}/repos/browse?**",browse)
    page.route(f"{ORIGIN}/repos/resolve-release-target",lambda route:route.fulfill(json={"full_name":"FixtureOrg/sample"}))
    page.route(f"{ORIGIN}/repos/tags?full_name=FixtureOrg%2Fsample",lambda route:route.fulfill(json={"tags":[{"name":"v1","sha":"a"*40}]}))
    page.locator("#openReposBtn").click()
    playwright.expect(page.locator("#reposPage")).to_be_visible()
    page.locator("#repoBrowseList").get_by_role("button",name="FixtureOrg/sample").click()
    playwright.expect(page.locator("#repoBrowseContent")).to_be_visible()
    playwright.expect(page.locator("#repoBrowseFiles").get_by_role("button",name="link")).to_be_disabled()
    page.locator("#repoBrowseFiles").get_by_role("button",name="README.md").click()
    playwright.expect(page.locator("#repoBrowseFileText")).to_have_text("<script>window.pwned=1</script>\nГлавная")
    assert page.evaluate("window.pwned === undefined")
    page.locator("#repoCommitsTab").click()
    playwright.expect(page.locator("#repoCommitsPanel")).to_contain_text("First")
    page.locator("#repoReleasesTab").click()
    playwright.expect(page.locator("#repoReleasesPanel")).to_contain_text("v1")
    page.locator("#repoBrowseUse").click()
    playwright.expect(page.locator("#homePage")).to_be_visible()
    playwright.expect(page.locator("#projectName")).to_have_value("sample")
    playwright.expect(page.locator("#metaOwner")).to_have_text("FixtureOrg")
    wizard_control(page, "#viewTagsBtn").click()
    playwright.expect(page.locator("#releaseRepoName")).to_have_value("FixtureOrg/sample")
    playwright.expect(page.locator("#releaseTagsList")).to_contain_text("v1")
    assert all(call[0]=="FixtureOrg/sample" for call in calls)
    assert not any(url.startswith("https://github.com") or url.endswith("/publish") for url in requests)


@pytest.mark.parametrize("viewport", [{"width":w,"height":h} for w,h in [(1920,1080),(1536,960),(1366,768),(1280,720),(1024,768)]])
@pytest.mark.parametrize("theme",["light","dark"])
def test_reference_layout_all_viewports_and_languages(preview_page,viewport,theme):
    page,_=preview_page
    page.set_viewport_size(viewport)
    playwright.expect(page.locator("#selectFolderBtn")).to_be_enabled()
    page.locator("#appSettingsBtn").click()
    if page.locator("html").get_attribute("data-theme")!=theme:
        page.locator("#toggleThemeBtn").click()
    for lang in ("ru","en"):
        page.locator("#languageSelect").select_option(lang)
        playwright.expect(page.locator("#settingsPage")).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1")
        page.locator("[data-nav=dashboard]").click()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1")
        for selector in ("#publishBtn","#preflightBtn","#selectFolderBtn","#toggleReadmeEditorBtn","#viewTagsBtn","#reviewChangesBtn"):
            item=wizard_control(page, selector)
            playwright.expect(item).to_be_visible()
            item.scroll_into_view_if_needed()
            rect=item.bounding_box()
            assert rect and rect["x"]>=-1 and rect["x"]+rect["width"]<=viewport["width"]+1
            assert rect["y"]>=-1 and rect["y"]+rect["height"]<=viewport["height"]+1
        page.locator("#appSettingsBtn").click()


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_publication_wizard_pages_preserve_input_and_follow_authoritative_job(preview_page, ws_routes, theme):
    page, requests = preview_page
    page.set_viewport_size({"width": 900, "height": 640})
    page.evaluate("(theme) => document.documentElement.dataset.theme = theme", theme)
    panels = page.locator("#publishForm .wizard-panel:visible")
    playwright.expect(panels).to_have_count(1)
    playwright.expect(panels).to_have_attribute("data-wizard-panel", "0")
    playwright.expect(page.locator("#publishBtn")).to_be_hidden()
    playwright.expect(page.locator("#accountCard")).to_be_hidden()
    assert page.locator("#chooseRepoBtn,#updatesBtn").count() == 0
    prepare_project(page)
    page.locator("#projectName").press("Enter")
    assert not any(url.endswith("/publish") for url in requests)

    page.locator("#wizardNextBtn").click()
    playwright.expect(panels).to_have_attribute("data-wizard-panel", "1")
    page.locator("#description").fill("Wizard description")
    page.locator("#repoBranch").fill("feature/wizard")
    page.locator("#wizardNextBtn").click()
    playwright.expect(panels).to_have_attribute("data-wizard-panel", "2")
    page.locator("#toggleReadmeEditorBtn").click()
    page.locator("#readmeEditor").fill("# Wizard README")
    page.locator("#saveReadmeBtn").click()
    page.locator("#wizardBackBtn").click()
    playwright.expect(page.locator("#description")).to_have_value("Wizard description")
    playwright.expect(page.locator("#repoBranch")).to_have_value("feature/wizard")
    page.locator("#wizardNextBtn").click()
    page.locator("#wizardNextBtn").click()
    playwright.expect(panels).to_have_attribute("data-wizard-panel", "3")
    calls = intercept_publish(page, lambda route: route.fulfill(json={"ok": True, "errors": [], "warnings": []}))
    page.locator("#preflightBtn").click()
    playwright.expect(page.locator("#preflightResult")).to_have_attribute("data-state", "ok")
    assert [path for path, _ in calls] == ["/publish/preflight"]
    page.locator("#publishBtn").click()
    playwright.expect(panels).to_have_attribute("data-wizard-panel", "4")
    playwright.expect(page.locator("#dashStepPublish")).to_have_attribute("aria-current", "step")
    playwright.expect(page.locator("#dashStepRepo")).to_be_disabled()
    playwright.expect(page.locator("#wizardNavigation")).to_be_hidden()
    assert [path for path, _ in calls] == ["/publish/preflight", "/publish/preflight", "/publish"]
    assert calls[-1][1]["description"] == "Wizard description"
    assert calls[-1][1]["branch"] == "feature/wizard"
    assert calls[-1][1]["readme_content"] == "# Wizard README"

    request_id = calls[-1][1]["request_id"]
    job_id = f"{1:032x}"
    ws_routes[0].send(json.dumps(publication_frame(11, "committing", job_id=job_id, request_id=request_id, percent=100)))
    playwright.expect(page.locator("#wizardPercent")).to_have_text("100%")
    playwright.expect(panels).to_have_attribute("data-wizard-panel", "4")
    playwright.expect(page.locator("#cancelPublishBtn")).to_be_disabled()
    playwright.expect(page.locator("#goToRepoBtn")).to_be_hidden()
    page.locator("#appSettingsBtn").click()
    page.locator("[data-nav=dashboard]").click()
    playwright.expect(panels).to_have_attribute("data-wizard-panel", "4")
    ws_routes[0].send(json.dumps(publication_frame(
        12, "succeeded", job_id=job_id, request_id=request_id, url="https://github.com/fixture-user/sample")))
    playwright.expect(panels).to_have_attribute("data-wizard-panel", "5")
    playwright.expect(page.locator("#wizardResultState")).to_have_text("Проект опубликован")
    playwright.expect(page.locator("#goToRepoBtn")).to_be_visible()
    playwright.expect(page.locator("#createReleaseBtn")).to_be_visible()
    page.locator("#wizardNextBtn").click()
    playwright.expect(panels).to_have_attribute("data-wizard-panel", "0")
    playwright.expect(page.locator("#projectName")).to_have_value("sample")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1")


@pytest.mark.parametrize("state", ["cancelled", "failed", "conflict", "uncertain"])
def test_publication_wizard_restored_terminal_result_has_no_success_controls(preview_page, ws_routes, state):
    page, requests = preview_page
    ws_routes[0].send(json.dumps(publication_frame(1, "running")))
    playwright.expect(page.locator("#dashStepPublish")).to_have_attribute("aria-current", "step")
    ws_routes[0].send(json.dumps(publication_frame(2, state)))
    playwright.expect(page.locator("#dashStepResult")).to_have_attribute("aria-current", "step")
    playwright.expect(page.locator("#wizardResultState")).to_have_attribute("data-state", state)
    playwright.expect(page.locator("#goToRepoBtn")).to_be_hidden()
    playwright.expect(page.locator("#createReleaseBtn")).to_be_hidden()
    playwright.expect(page.locator("#cancelPublishBtn")).to_be_hidden()
    page.locator("#wizardNextBtn").click()
    playwright.expect(page.locator("#dashStepRepo")).to_have_attribute("aria-current", "step")
    assert not any(url.endswith("/publish") for url in requests)


def test_dashboard_direct_navigation_and_template_selection(preview_page):
    page, requests = preview_page
    page.locator('[data-stack="python"]').click()
    playwright.expect(page.locator("#templatesStack")).to_have_value("python")
    page.keyboard.press("Escape")
    assert page.locator("[data-shortcut], [data-copy]").count() == 0
    page.locator("#dashStepScan").click()
    playwright.expect(page.locator("#wizardReviewHeading")).to_be_visible()
    assert not any(url.endswith("/publish") for url in requests)


@pytest.mark.parametrize("width", [390, 900, 1366])
def test_workspace_context_and_width(preview_page, width):
    page, _ = preview_page
    page.set_viewport_size({"width": width, "height": 844})
    playwright.expect(page.locator("#repositorySettings")).to_be_hidden()
    playwright.expect(page.locator("#repositorySummary")).to_be_hidden()
    playwright.expect(page.locator("#wizardNextBtn")).to_be_in_viewport()
    page.locator("#projectName").fill("a" * 100)
    playwright.expect(page.locator("#repositorySummary")).to_be_visible()
    playwright.expect(page.locator("#repositoryStats")).to_be_hidden()
    for step in range(4):
        page.locator(f'[data-wizard-step="{step}"]').click()
        assert page.evaluate("""[...document.querySelectorAll('main, .topbar, .wizard-panel')]
            .every(el => el.scrollWidth <= el.clientWidth + 1)""")
    page.locator("#accountSwitchBtn").click()
    playwright.expect(page.locator("#settingsPage #accountCard")).to_be_visible()
    page.locator('[data-nav="dashboard"]').click()
    playwright.expect(page.locator("#wizardReviewHeading")).to_be_visible()
    page.locator("#journal summary").click()
    playwright.expect(page.locator("#dashActivity")).to_be_visible()


def test_compact_navigation_labels_and_focus(preview_page):
    page, _ = preview_page
    page.set_viewport_size({"width": 390, "height": 844})
    toggle = page.locator("#menuLabels")
    label = page.locator("#generateChangelogBtn span")
    playwright.expect(label).to_be_hidden()
    toggle.click()
    playwright.expect(label).to_be_visible()
    page.keyboard.press("Escape")
    playwright.expect(toggle).to_be_focused()
    playwright.expect(label).to_be_hidden()
    toggle.click()
    page.locator("#appSettingsBtn").click()
    playwright.expect(page.locator("#settingsPage")).to_be_visible()
    playwright.expect(toggle).to_have_attribute("aria-expanded", "false")


def test_dashboard_language_filter_and_wizard_reload(preview_page, ws_routes):
    page, requests = preview_page
    page.locator("#appSettingsBtn").click()
    page.locator("#forgeSearch").fill("templates")
    playwright.expect(page.locator("#templatesBtn")).to_be_hidden()
    page.locator("#languageSelect").select_option("en")
    playwright.expect(page.locator("#templatesBtn")).to_be_visible()
    page.route(f"{ORIGIN}/app/preferences", lambda route: route.fulfill(json={"language": "en"}))
    page.route(f"{ORIGIN}/publish/status", lambda route: route.fulfill(json=publication_frame(5, "running")))
    page.reload()
    page.evaluate("window.portfolioForgeStart('t'.repeat(43))")
    playwright.expect(page.locator("#wizardRunState")).to_have_text("Preparing project")
    playwright.expect(page.locator("[data-stack='python']")).to_be_disabled()
    ws_routes[-1].send(json.dumps(publication_frame(6, "failed")))
    playwright.expect(page.locator("#wizardResultState")).to_have_text("Publication failed")
    assert not any(url.endswith("/publish") for url in requests)


def test_account_add_failure_clears_pending_status(preview_page):
    page, _ = preview_page
    page.route(f"{ORIGIN}/accounts/add", lambda route: route.fulfill(
        status=401, json={"error": "GitHub отклонил токен (401). Проверьте срок действия и не отозван ли токен."}))
    page.locator("#appSettingsBtn").click()
    page.locator("#openTokenModalBtn").click()
    page.locator("#tokenInput").fill("fixture-token")
    page.once("dialog", lambda dialog: dialog.accept())
    page.locator("#saveTokenBtn").click()
    playwright.expect(page.locator("#tokenResult")).to_contain_text("401")
    playwright.expect(page.locator("#saveTokenBtn")).to_be_enabled()
    page.keyboard.press("Escape")
    playwright.expect(page.locator("#accountListResult")).to_contain_text("401")
    playwright.expect(page.locator("#openTokenModalBtn")).to_be_enabled()
