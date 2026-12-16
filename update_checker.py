"""Anonymous release checks and checksum-gated downloads from the official repo."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import http.client
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import tempfile
import time
import unicodedata
from urllib.parse import urlsplit

CURRENT_VERSION = "v0.9.0-beta"
REPOSITORY = "qwexhausted21/PortfolioForge"
AUTHOR_URL = "https://github.com/qwexhausted21"
API = "https://api.github.com/repos/" + REPOSITORY + "/releases"
DOWNLOAD = "https://github.com/" + REPOSITORY + "/releases/download/"
CDN_HOSTS = {"release-assets.githubusercontent.com", "objects.githubusercontent.com",
             "github-releases.githubusercontent.com"}
MAX_INSTALLER = 100 * 1024 * 1024
MAX_CHECKSUMS = 64 * 1024
MAX_RELEASE_PAGE = 4 * 1024 * 1024
_VERSION = re.compile(r"v(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})(?:-(alpha|beta|rc)(?:\.(0|[1-9][0-9]{0,8}))?)?")
_SHA = re.compile(r"[a-fA-F0-9]{64}")


class UpdateError(ValueError):
    """Fixed user-facing diagnostics, never remote response content or URLs."""


def version_key(value):
    match = _VERSION.fullmatch(value) if isinstance(value, str) else None
    if not match:
        return None
    major, minor, patch, stage, number = match.groups()
    return (int(major), int(minor), int(patch),
            {"alpha": 0, "beta": 1, "rc": 2, None: 3}[stage], int(number or 0))


def installer_name(version, system=None, machine=None):
    if version_key(version) is None:
        raise UpdateError("Неподдерживаемая версия выпуска.")
    system = sys.platform if system is None else system
    machine = platform.machine() if machine is None else machine
    if machine.casefold() not in {"amd64", "x86_64", "x64"}:
        return None
    suffix = {"linux": "linux-x86_64.run", "win32": "windows-x64-setup.exe"}.get(system)
    return f"PortfolioForge-{version}-{suffix}" if suffix else None


def _deadline_seconds(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise UpdateError("Превышено время ожидания GitHub.")
    return remaining


def _remaining(deadline):
    return min(_deadline_seconds(deadline), 15)


def _url(url):
    if not isinstance(url, str) or len(url) > 16384 or any(ord(c) <= 32 or ord(c) == 127 for c in url):
        raise UpdateError("Небезопасный адрес загрузки.")
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.netloc != parsed.hostname or
            parsed.fragment or not parsed.path.startswith("/") or "\\" in url):
        raise UpdateError("Небезопасный адрес загрузки.")
    return parsed


@contextmanager
def _response(url, *, asset, deadline):
    # No proxy environment, credential helper, token, cookie or arbitrary
    # user-controlled URL. Redirects are allowed only from GitHub to its asset CDN.
    initial = _url(url)
    if asset:
        if initial.hostname != "github.com" or not url.startswith(DOWNLOAD):
            raise UpdateError("Небезопасный адрес файла выпуска.")
    elif initial.hostname != "api.github.com" or not url.startswith(API + "?"):
        raise UpdateError("Небезопасный адрес API.")
    for hop in range(3):
        parsed = _url(url)
        if hop and parsed.hostname not in CDN_HOSTS:
            raise UpdateError("GitHub перенаправил загрузку на неподдерживаемый адрес.")
        connection = http.client.HTTPSConnection(parsed.hostname, timeout=_remaining(deadline))
        response = None
        try:
            path = parsed.path + ("?" + parsed.query if parsed.query else "")
            connection.request("GET", path, headers={
                "User-Agent": "PortfolioForge-Update",
                "Accept": "application/octet-stream" if asset else "application/vnd.github+json",
                "Accept-Encoding": "identity",
            })
            response = connection.getresponse()
            if response.status in {301, 302, 303, 307, 308}:
                if not asset or hop == 2:
                    raise UpdateError("Неподдерживаемое перенаправление GitHub.")
                url = response.getheader("Location")
                if _url(url).hostname not in CDN_HOSTS:
                    raise UpdateError("GitHub перенаправил загрузку на неподдерживаемый адрес.")
                continue
            if response.status != 200:
                raise UpdateError("GitHub не вернул данные выпуска. Попробуйте позже.")
            if response.getheader("Content-Encoding") not in {None, "", "identity"}:
                raise UpdateError("Неожиданное кодирование ответа GitHub.")
            yield response
            return
        except (OSError, http.client.HTTPException, UnicodeError) as exc:
            raise UpdateError("Не удалось получить данные GitHub.") from None
        finally:
            if response is not None:
                response.close()
            connection.close()
    raise UpdateError("Слишком много перенаправлений.")


def _consume(response, limit, deadline, sink):
    declared = response.getheader("Content-Length")
    if declared is not None and (not declared.isascii() or not declared.isdigit() or
                                 len(declared) > 12 or int(declared) > limit):
        raise UpdateError("Ответ GitHub превышает допустимый размер.")
    total = 0
    while True:
        _remaining(deadline)
        chunk = response.read1(min(65536, limit - total + 1))
        _remaining(deadline)
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            raise UpdateError("Ответ GitHub превышает допустимый размер.")
        sink(chunk)
    if declared is not None and total != int(declared):
        raise UpdateError("Неполный ответ GitHub.")
    return total


def _read_inline(url, limit, *, asset, deadline):
    """Direct transport helper for isolated worker and synthetic tests."""
    result = bytearray()
    with _response(url, asset=asset, deadline=deadline) as response:
        _consume(response, limit, deadline, result.extend)
    return bytes(result)


def _worker_command():
    if getattr(sys, "frozen", False):
        raise UpdateError("Для проверки обновлений требуется установленная Python-версия PortfolioForge.")
    return [sys.executable, "-I", "-S", str(Path(__file__).resolve()), "--fetch"]


@contextmanager
def _network_file(url, limit, *, asset, deadline):
    # DNS, TLS, headers and body framing all run in a killable child. The
    # parent enforces an absolute transport timeout, not just socket inactivity.
    # Only an anonymous, size-bounded byte stream crosses this boundary.
    safe_keys = {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR", "LANG", "LANGUAGE"}
    env = {key: value for key, value in os.environ.items()
           if key.upper() in safe_keys or key.upper().startswith("LC_")}
    command = _worker_command()
    with tempfile.TemporaryFile() as output:
        seconds = _deadline_seconds(deadline)
        payload = json.dumps({"url": url, "limit": limit, "asset": asset,
                              "seconds": seconds}, ensure_ascii=True).encode("ascii")
        try:
            result = subprocess.run(command, input=payload, stdout=output, stderr=subprocess.DEVNULL,
                                    env=env, timeout=seconds, check=False,
                                    creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
        except subprocess.TimeoutExpired:
            raise UpdateError("Превышено время ожидания GitHub.") from None
        except OSError:
            raise UpdateError("Не удалось запустить безопасную загрузку.") from None
        _deadline_seconds(deadline)
        size = output.tell()
        if result.returncode != 0 or size > limit:
            raise UpdateError("Не удалось безопасно получить данные GitHub.")
        output.seek(0)
        yield output


def _read(url, limit, *, asset, deadline):
    with _network_file(url, limit, asset=asset, deadline=deadline) as stream:
        return stream.read(limit + 1)


def _releases(deadline):
    for page in range(1, 6):
        try:
            data = json.loads(_read(API + f"?per_page=100&page={page}", MAX_RELEASE_PAGE,
                                    asset=False, deadline=deadline))
        except (ValueError, UnicodeError) as exc:
            if isinstance(exc, UpdateError):
                raise
            raise UpdateError("Некорректный ответ GitHub Releases.") from None
        if not isinstance(data, list) or len(data) > 100 or any(not isinstance(item, dict) for item in data):
            raise UpdateError("Некорректный ответ GitHub Releases.")
        yield from data
        if len(data) < 100:
            return
    raise UpdateError("Слишком много выпусков для безопасной проверки.")


def _asset(release, name, limit):
    assets = release.get("assets")
    if not isinstance(assets, list) or len(assets) > 100:
        raise UpdateError("Не удалось подтвердить список файлов выпуска.")
    candidates = [item for item in assets if isinstance(item, dict) and item.get("name") == name]
    if len(candidates) != 1:
        raise UpdateError("Нет единственного совместимого файла выпуска.")
    item = candidates[0]
    expected = DOWNLOAD + release["tag_name"] + "/" + name
    if (type(item.get("id")) is not int or item["id"] <= 0 or type(item.get("size")) is not int or
            not 0 < item["size"] <= limit or item.get("state") != "uploaded" or
            item.get("browser_download_url") != expected):
        raise UpdateError("Не удалось подтвердить файл выпуска.")
    return {"id": item["id"], "name": name, "size": item["size"], "url": expected}


def _checksum(raw, name):
    try:
        lines = raw.decode("ascii").splitlines()
    except UnicodeError:
        raise UpdateError("Некорректный файл SHA256SUMS.txt.") from None
    hashes = {}
    for line in lines:
        match = re.fullmatch(r"([a-fA-F0-9]{64}) [ *]([A-Za-z0-9_.-]{1,200})", line)
        if not match or match[2] in hashes:
            raise UpdateError("Некорректный или неоднозначный SHA256SUMS.txt.")
        hashes[match[2]] = match[1].lower()
    if name not in hashes:
        raise UpdateError("Для установщика отсутствует SHA-256.")
    return hashes[name]


def check_update(current=CURRENT_VERSION):
    key = version_key(current)
    if key is None:
        raise UpdateError("Неизвестная версия приложения.")
    deadline = time.monotonic() + 60
    candidates = []
    for release in _releases(deadline):
        version = version_key(release.get("tag_name"))
        if (version is None or release.get("draft") is not False or
                type(release.get("prerelease")) is not bool or
                release["prerelease"] != (version[3] < 3) or
                (key[3] == 3 and release["prerelease"]) or version <= key):
            continue
        candidates.append((version, release))
    result = {"current": current, "available": bool(candidates), "version": None,
              "notes": "", "notes_truncated": False, "selection": None, "warning": ""}
    if not candidates:
        return result
    best = max(item[0] for item in candidates)
    matches = [item[1] for item in candidates if item[0] == best]
    if len(matches) != 1:
        raise UpdateError("Неоднозначная версия выпуска GitHub.")
    release = matches[0]
    tag = release["tag_name"]
    notes = release.get("body") or ""
    if not isinstance(notes, str):
        notes = ""
    # Invalid Unicode or control characters in remote notes are never needed.
    notes = notes.encode("utf-8", errors="replace").decode("utf-8")
    notes = "".join(c for c in notes if c in "\n\t" or not unicodedata.category(c).startswith("C"))
    result.update(version=tag, notes=notes[:32768], notes_truncated=len(notes) > 32768)
    name = installer_name(tag)
    if name is None:
        result["warning"] = "Для этой ОС или архитектуры нет поддерживаемого установщика."
        return result
    try:
        installer = _asset(release, name, MAX_INSTALLER)
        manifest = _asset(release, "SHA256SUMS.txt", MAX_CHECKSUMS)
        raw = _read(manifest["url"], manifest["size"], asset=True, deadline=deadline)
        if len(raw) != manifest["size"]:
            raise UpdateError("Размер SHA256SUMS.txt не совпадает.")
        result["selection"] = {"version": tag, "name": name, "size": installer["size"],
                               "sha256": _checksum(raw, name), "id": installer["id"]}
    except UpdateError as exc:
        result["warning"] = str(exc)
    return result


def validate_selection(selection, current=CURRENT_VERSION):
    if not isinstance(selection, dict) or set(selection) != {"version", "name", "size", "sha256", "id"}:
        raise UpdateError("Повторите проверку обновлений.")
    tag = selection["version"]
    version = version_key(tag)
    base = version_key(current)
    if (version is None or base is None or version <= base or (base[3] == 3 and version[3] != 3) or
            not isinstance(selection["name"], str) or selection["name"] != installer_name(tag) or
            type(selection["size"]) is not int or not 0 < selection["size"] <= MAX_INSTALLER or
            type(selection["id"]) is not int or selection["id"] <= 0 or
            not isinstance(selection["sha256"], str) or not re.fullmatch(r"[a-f0-9]{64}", selection["sha256"])):
        raise UpdateError("Файл не соответствует поддерживаемой версии или платформе.")


def download_update(selection, directory):
    validate_selection(selection)
    deadline = time.monotonic() + 180
    url = DOWNLOAD + selection["version"] + "/" + selection["name"]
    def writer(stream):
        digest = hashlib.sha256()
        def append(chunk):
            stream.write(chunk)
            digest.update(chunk)
        size = 0
        with _network_file(url, selection["size"], asset=True, deadline=deadline) as response:
            while True:
                _deadline_seconds(deadline)
                chunk = response.read(65536)
                if not chunk:
                    break
                size += len(chunk)
                if size > selection["size"]:
                    raise UpdateError("Размер установщика превышает заявленный.")
                append(chunk)
        _deadline_seconds(deadline)
        if size != selection["size"] or digest.hexdigest() != selection["sha256"]:
            raise UpdateError("Размер или SHA-256 не совпадает. Установщик не сохранён.")
    directory.write(selection["name"], writer)
    return selection["sha256"]


def _worker_main():
    # No imports from the application, credentials, or execution of downloaded
    # code. Run only the fixed public HTTPS transport with capped stdout.
    try:
        raw = sys.stdin.buffer.read(32769)
        if len(raw) > 32768:
            return 1
        data = json.loads(raw)
        if (not isinstance(data, dict) or set(data) != {"url", "limit", "asset", "seconds"} or
                type(data["limit"]) is not int or not 0 < data["limit"] <= MAX_INSTALLER or
                type(data["asset"]) is not bool or type(data["seconds"]) not in {int, float} or
                not 0 < data["seconds"] <= 180):
            return 1
        deadline = time.monotonic() + data["seconds"]
        with _response(data["url"], asset=data["asset"], deadline=deadline) as response:
            _consume(response, data["limit"], deadline, sys.stdout.buffer.write)
        sys.stdout.buffer.flush()
        return 0
    except Exception:
        return 1


if __name__ == "__main__":
    raise SystemExit(_worker_main() if sys.argv[1:] == ["--fetch"] else 1)
