#!/usr/bin/env python3
"""Build the combined eSign source from each repo's latest unsigned IPA.

eSign imports an AltStore Classic source: a JSON document with an apps array.
Each app needs name, bundleIdentifier, version, versionDate, downloadURL, size,
iconURL, and localizedDescription. The per-repo docs/esign.json files already
use that shape. This script keeps an app's name, description, and icon from
that file, and replaces the download URL, size, version, and date with the
newest GitHub Release that actually has an .ipa asset.

A repo is skipped when docs/esign.json is not on the default branch yet, or
when no release contains an .ipa. The next run picks it up on its own.
"""

from __future__ import annotations

import base64
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / "repos.json"
OUTPUT_PATH = ROOT / "esign.json"

SOURCE_NAME = "crazyp83"
SOURCE_IDENTIFIER = "com.crazyp83.esignsource"
SOURCE_URL = "https://raw.githubusercontent.com/crazyp83/esign-source/main/esign.json"
SOURCE_SUBTITLE = "Unsigned IPAs for eSign"
SOURCE_DESCRIPTION = (
    "Unsigned iOS apps and games from crazyp83. Download an IPA from this "
    "source, then sign it in eSign with your own certificate before you install it."
)

API = "https://api.github.com"
USER_AGENT = "crazyp83-esign-source"
METADATA_PATH = "docs/esign.json"
ICON_CANDIDATES = (
    "docs/icon.png",
    "docs/Icon.png",
    "Icon-1024.png",
    "icon-1024.png",
    "icon.png",
    "Icon.png",
)

VERSION_FROM_TAG = re.compile(r"^(?:ios-|v)?(\d+\.\d+(?:\.\d+)*)$", re.IGNORECASE)
BUNDLE_ID_LINE = re.compile(r"Bundle ID:\s*(\S+)", re.IGNORECASE)
REPO_NAME = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
DATE_PREFIX = re.compile(r"^(\d{4}-\d{2}-\d{2})")

# Keys eSign and AltStore Classic read from each app. Unknown keys from a
# repo's docs/esign.json are dropped so a stale nested versions list cannot
# override the release asset.
APP_KEYS = (
    "name",
    "bundleIdentifier",
    "developerName",
    "subtitle",
    "version",
    "versionDate",
    "versionDescription",
    "localizedDescription",
    "downloadURL",
    "iconURL",
    "tintColor",
    "size",
    "screenshotURLs",
    "permissions",
    "category",
)


class GitHubError(Exception):
    """A GitHub response that should stop the run instead of dropping apps."""


class GitHub:
    def __init__(self, token: str | None) -> None:
        self.token = token or None

    def get_json(self, url: str):
        body, status = self._request(url, accept="application/vnd.github+json")
        if status == 404:
            return None
        return json.loads(body)

    def get_bytes(self, url: str) -> bytes | None:
        # application/vnd.github.raw returns the file itself. The JSON envelope
        # is decoded below in case the server ignores that media type.
        body, status = self._request(url, accept="application/vnd.github.raw")
        if status == 404:
            return None
        return body

    def _request(self, url: str, accept: str) -> tuple[bytes, int]:
        headers = {
            "Accept": accept,
            "User-Agent": USER_AGENT,
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        request = urllib.request.Request(url, headers=headers)
        delay = 2
        for attempt in range(3):
            try:
                with urllib.request.urlopen(request, timeout=60) as response:
                    return response.read(), response.status
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", errors="replace")[:300]
                if exc.code == 404:
                    return b"", 404
                if exc.code in (502, 503, 504) and attempt < 2:
                    time.sleep(delay)
                    delay *= 2
                    continue
                raise GitHubError(f"GitHub API {exc.code} for {url}: {detail}") from exc
            except urllib.error.URLError as exc:
                if attempt < 2:
                    time.sleep(delay)
                    delay *= 2
                    continue
                raise GitHubError(f"GitHub API request failed for {url}: {exc}") from exc
        raise GitHubError(f"GitHub API request failed for {url}")


def log(message: str) -> None:
    print(message, file=sys.stderr)


def load_repos(path: Path) -> list[tuple[str, str, dict | None]]:
    """Return (owner, repo, fallback app).

    A string entry reads metadata from that repo's docs/esign.json. An object
    entry may include an app object used only when that file is not on the
    default branch yet. A published docs/esign.json always wins.
    """
    data = json.loads(path.read_text(encoding="utf-8"))
    names = data.get("repos")
    if not isinstance(names, list) or not names:
        raise SystemExit(f"{path} must contain a non-empty repos array")
    repos = []
    for entry in names:
        fallback = None
        if isinstance(entry, str):
            name = entry
        elif isinstance(entry, dict):
            name = entry.get("repo")
            fallback = entry.get("app")
            if fallback is not None and not isinstance(fallback, dict):
                raise SystemExit(f"Invalid app metadata in {path} for {name!r}")
        else:
            raise SystemExit(f"Invalid repo entry in {path}: {entry!r}")
        if not isinstance(name, str) or not REPO_NAME.fullmatch(name):
            raise SystemExit(f"Invalid repo entry in {path}: {name!r}")
        owner, repo = name.split("/", 1)
        repos.append((owner, repo, fallback))
    return repos


def ipa_assets(release: dict) -> list[dict]:
    assets = []
    for asset in release.get("assets") or []:
        name = str(asset.get("name") or "")
        url = str(asset.get("browser_download_url") or "")
        try:
            size = int(asset.get("size") or 0)
        except (TypeError, ValueError):
            size = 0
        if name.lower().endswith(".ipa") and size > 0 and url.startswith("https://"):
            assets.append(asset)
    return assets


def tag_version(tag: str) -> tuple[int, ...] | None:
    match = VERSION_FROM_TAG.fullmatch((tag or "").strip())
    if not match:
        return None
    return tuple(int(part) for part in match.group(1).split("."))


def stated_bundle_id(release: dict) -> str:
    """Bundle id a release notes body declares, or "" when it declares none."""
    match = BUNDLE_ID_LINE.search(str(release.get("body") or ""))
    return match.group(1).strip() if match else ""


def select_release(
    releases: list[dict], bundle_id: str = ""
) -> tuple[dict, list[dict]] | None:
    """Highest-version release that has an .ipa.

    Drafts and prereleases are ignored. ``ios-1.0.0`` sorts above ``ios-1.0``,
    so a shorter tag cannot win just because it is newer or listed first.
    A release whose notes name a different bundle id is dropped when the app's
    current bundle id is known. That keeps Stash ``ios-1.0`` (org.doylerules.stash)
    from replacing ``ios-1.0.0`` (com.crazyp83.stash4ios).
    """
    candidates = []
    for release in releases:
        if release.get("draft") or release.get("prerelease"):
            continue
        ipas = ipa_assets(release)
        if ipas:
            candidates.append((release, ipas))
    if bundle_id:
        kept = []
        for release, ipas in candidates:
            stated = stated_bundle_id(release)
            if stated and stated != bundle_id:
                continue
            kept.append((release, ipas))
        if kept:
            candidates = kept
    if not candidates:
        return None

    def sort_key(item: tuple[dict, list[dict]]) -> tuple:
        release = item[0]
        version = tag_version(str(release.get("tag_name") or "")) or ()
        published = str(release.get("published_at") or "")
        return (version, published)

    candidates.sort(key=sort_key)
    return candidates[-1]


def choose_ipa(ipas: list[dict], app: dict) -> dict:
    wanted = ""
    download = app.get("downloadURL") or ""
    if isinstance(download, str) and download:
        wanted = download.rstrip("/").rsplit("/", 1)[-1].lower()
    for asset in ipas:
        if str(asset.get("name") or "").lower() == wanted:
            return asset
    if len(ipas) == 1:
        return ipas[0]
    return max(ipas, key=lambda asset: int(asset["size"]))


def version_from_tag(tag: str, fallback: str) -> str:
    match = VERSION_FROM_TAG.fullmatch((tag or "").strip())
    if match:
        return match.group(1)
    return fallback


def date_from_release(release: dict, fallback: str) -> str:
    published = str(release.get("published_at") or "")
    match = DATE_PREFIX.match(published)
    if match:
        return match.group(1)
    return fallback


def clean_text(value) -> str:
    if not isinstance(value, str):
        return ""
    return value.strip()


def fallback_icon(github: GitHub, owner: str, repo: str, branch: str) -> str:
    for path in ICON_CANDIDATES:
        url = f"{API}/repos/{owner}/{repo}/contents/{path}?ref={branch}"
        found = github.get_json(url)
        if isinstance(found, dict) and found.get("type") == "file":
            download = found.get("download_url")
            if isinstance(download, str) and download.startswith("https://"):
                return download
    return ""


def app_from_metadata(metadata: dict, release: dict, ipas: list[dict], icon_url: str) -> dict | None:
    asset = choose_ipa(ipas, metadata)
    version = version_from_tag(str(release.get("tag_name") or ""), clean_text(metadata.get("version")))
    version_date = date_from_release(release, clean_text(metadata.get("versionDate")))
    name = clean_text(metadata.get("name"))
    bundle_id = clean_text(metadata.get("bundleIdentifier"))
    description = clean_text(metadata.get("localizedDescription"))
    if not description:
        description = f"{name}. Sign this IPA in eSign with your own certificate, then install it."
    icon = clean_text(metadata.get("iconURL"))
    if not icon.startswith("https://"):
        icon = icon_url
    if not (name and bundle_id and version and version_date and icon):
        return None

    app = {
        "name": name,
        "bundleIdentifier": bundle_id,
        "version": version,
        "versionDate": version_date,
        "localizedDescription": description,
        "downloadURL": asset["browser_download_url"],
        "iconURL": icon,
        "size": int(asset["size"]),
    }
    for key in ("developerName", "subtitle", "versionDescription", "tintColor", "category"):
        text = clean_text(metadata.get(key))
        if text:
            app[key] = text
    for key in ("screenshotURLs", "permissions"):
        value = metadata.get(key)
        if isinstance(value, list):
            app[key] = value

    # Rebuild in the field order eSign sources already use.
    ordered = {}
    for key in APP_KEYS:
        if key in app:
            ordered[key] = app[key]
    return ordered


def parse_metadata(body: bytes) -> dict:
    data = json.loads(body.decode("utf-8"))
    if (
        isinstance(data, dict)
        and data.get("encoding") == "base64"
        and "content" in data
        and "apps" not in data
    ):
        decoded = base64.b64decode(data["content"])
        data = json.loads(decoded.decode("utf-8"))
    if not isinstance(data, dict):
        raise json.JSONDecodeError("metadata is not an object", "", 0)
    return data


def fetch_releases(github: GitHub, owner: str, repo: str) -> list[dict]:
    releases = []
    for page in range(1, 6):
        url = f"{API}/repos/{owner}/{repo}/releases?per_page=100&page={page}"
        batch = github.get_json(url)
        if not isinstance(batch, list) or not batch:
            break
        releases.extend(item for item in batch if isinstance(item, dict))
        if len(batch) < 100:
            break
    return releases


def app_metadata(metadata_doc: dict | None, fallback: dict | None) -> dict | None:
    """Prefer docs/esign.json. Use repos.json only when that file is absent."""
    if isinstance(metadata_doc, dict):
        apps = metadata_doc.get("apps")
        if isinstance(apps, list) and apps and isinstance(apps[0], dict):
            return apps[0]
        return None
    if isinstance(fallback, dict):
        return fallback
    return None


def collect_repo(
    github: GitHub, owner: str, repo: str, fallback: dict | None = None
) -> tuple[dict | None, str]:
    full_name = f"{owner}/{repo}"
    info = github.get_json(f"{API}/repos/{owner}/{repo}")
    if not isinstance(info, dict):
        return None, f"skipped {full_name}: repository was not found"
    branch = info.get("default_branch") or "main"

    raw_url = f"{API}/repos/{owner}/{repo}/contents/{METADATA_PATH}?ref={branch}"
    # The raw media type returns the file bytes. A directory listing is JSON
    # and is not metadata.
    body = github.get_bytes(raw_url)
    metadata_doc = None
    metadata_problem = None
    used_fallback = False
    if body is None:
        if fallback:
            used_fallback = True
        else:
            metadata_problem = f"docs/esign.json is not on {branch}"
    else:
        try:
            metadata_doc = parse_metadata(body)
        except (UnicodeDecodeError, json.JSONDecodeError):
            metadata_problem = f"docs/esign.json on {branch} is not JSON"

    releases = fetch_releases(github, owner, repo)
    chosen = app_metadata(metadata_doc, fallback if used_fallback else None)
    bundle_id = clean_text(chosen.get("bundleIdentifier")) if isinstance(chosen, dict) else ""
    selected = select_release(releases, bundle_id)
    if metadata_problem or selected is None:
        reasons = []
        if metadata_problem:
            reasons.append(metadata_problem)
        if selected is None:
            if releases:
                reasons.append(f"none of {len(releases)} release(s) has an .ipa asset")
            else:
                reasons.append("no GitHub Releases")
        if used_fallback:
            reasons.append("name, bundle id, and icon are already in repos.json")
        return None, f"skipped {full_name}: " + "; ".join(reasons)

    release, ipas = selected
    if not isinstance(chosen, dict):
        detail = metadata_problem or "docs/esign.json has no app entry"
        return None, f"skipped {full_name}: {detail}"
    metadata = {key: chosen.get(key) for key in APP_KEYS if key in chosen}
    icon = ""
    if not clean_text(metadata.get("iconURL")).startswith("https://"):
        icon = fallback_icon(github, owner, repo, branch)
    app = app_from_metadata(metadata, release, ipas, icon)
    if app is None:
        return None, (
            f"skipped {full_name}: missing a name, bundle id, version, or icon"
        )
    tag = release.get("tag_name") or ""
    return app, (
        f"included {full_name}: {app['name']} {app['version']} "
        f"({app['size']} bytes, {tag}, {app['downloadURL'].rsplit('/', 1)[-1]})"
    )


def build_document(apps: list[dict]) -> dict:
    return {
        "name": SOURCE_NAME,
        "identifier": SOURCE_IDENTIFIER,
        "sourceURL": SOURCE_URL,
        "subtitle": SOURCE_SUBTITLE,
        "description": SOURCE_DESCRIPTION,
        "apps": apps,
        "news": [],
    }


def write_source(apps: list[dict]) -> bool:
    document = build_document(apps)
    text = json.dumps(document, indent=2, ensure_ascii=False) + "\n"
    previous = OUTPUT_PATH.read_text(encoding="utf-8") if OUTPUT_PATH.exists() else ""
    if previous == text:
        return False
    temporary = OUTPUT_PATH.with_suffix(".json.tmp")
    temporary.write_text(text, encoding="utf-8")
    temporary.replace(OUTPUT_PATH)
    return True


def write_summary(lines: list[str], wrote: bool) -> None:
    included = [line for line in lines if line.startswith("included ")]
    skipped = [line for line in lines if line.startswith("skipped ")]
    parts = ["## eSign source", ""]
    if included:
        parts.append("Included:")
        parts.extend(f"- {line.removeprefix('included ')}" for line in included)
    else:
        parts.append("Included: none")
    if skipped:
        parts.append("")
        parts.append("Skipped:")
        parts.extend(f"- {line.removeprefix('skipped ')}" for line in skipped)
    parts.append("")
    parts.append("Updated esign.json." if wrote else "esign.json is unchanged.")
    parts.append("")
    markdown = "\n".join(parts)
    log(markdown)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(markdown)


def build(allow_empty: bool) -> int:
    github = GitHub(os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN"))
    apps = []
    notes = []
    for owner, repo, fallback in load_repos(CONFIG_PATH):
        app, note = collect_repo(github, owner, repo, fallback)
        notes.append(note)
        log(note)
        if app is not None:
            apps.append(app)
    if not apps and not allow_empty and _existing_apps():
        log("Refusing to replace a source that lists apps with an empty one.")
        write_summary(notes, False)
        return 1
    wrote = write_source(apps)
    write_summary(notes, wrote)
    return 0


def _existing_apps() -> list:
    if not OUTPUT_PATH.exists():
        return []
    try:
        old = json.loads(OUTPUT_PATH.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return []
    apps = old.get("apps") if isinstance(old, dict) else None
    return apps if isinstance(apps, list) else []


def self_test() -> int:
    release = {
        "draft": False,
        "prerelease": False,
        "tag_name": "ios-1.0.9",
        "published_at": "2026-12-04T21:06:06Z",
        "assets": [
            {"name": "notes.txt", "size": 12, "browser_download_url": "https://example.com/notes.txt"},
            {
                "name": "BattleoftheBulges.ipa",
                "size": 1131867289,
                "browser_download_url": (
                    "https://github.com/crazyp83/battle_of_the_bulges/releases/download/"
                    "ios-1.0.9/BattleoftheBulges.ipa"
                ),
            },
        ],
    }
    empty = {"draft": False, "prerelease": False, "tag_name": "vunknown", "assets": []}
    draft = {
        "draft": True,
        "prerelease": False,
        "tag_name": "ios-9.9.9",
        "assets": [
            {"name": "X.ipa", "size": 10, "browser_download_url": "https://example.com/x.ipa"}
        ],
    }
    selected = select_release([draft, empty, release])
    assert selected is not None
    assert selected[0]["tag_name"] == "ios-1.0.9"
    assert select_release([draft, empty]) is None

    metadata = {
        "name": "Battle of the Bulges",
        "bundleIdentifier": "com.crazyp83.battleofthebulges",
        "developerName": "EpicLust",
        "subtitle": "Visual novel",
        "version": "0.0.1",
        "versionDate": "2020-01-01",
        "versionDescription": "Build 9.",
        "localizedDescription": "A game.",
        "downloadURL": "https://github.com/example/releases/latest/download/BattleoftheBulges.ipa",
        "iconURL": "https://raw.githubusercontent.com/crazyp83/battle_of_the_bulges/main/docs/icon.png",
        "tintColor": "0099cc",
        "size": 0,
    }
    app = app_from_metadata(metadata, release, selected[1], "")
    assert app is not None
    assert app["version"] == "1.0.9"
    assert app["versionDate"] == "2026-12-04"
    assert app["size"] == 1131867289
    assert app["downloadURL"].endswith("/BattleoftheBulges.ipa")
    assert "releases/latest/" not in app["downloadURL"]
    assert app["iconURL"].endswith("/docs/icon.png")
    assert app["developerName"] == "EpicLust"
    assert list(app).index("downloadURL") < list(app).index("size")

    unversioned = dict(release, tag_name="nightly")
    kept = app_from_metadata(metadata, unversioned, selected[1], "")
    assert kept is not None and kept["version"] == "0.0.1"

    missing_icon = dict(metadata, iconURL="")
    assert app_from_metadata(missing_icon, release, selected[1], "") is None
    filled = app_from_metadata(
        missing_icon,
        release,
        selected[1],
        "https://raw.githubusercontent.com/crazyp83/Stash4iOS/main/Icon-1024.png",
    )
    assert filled is not None
    assert filled["iconURL"].endswith("/Icon-1024.png")

    assert app_metadata(None, {"name": "Stash4iOS"})["name"] == "Stash4iOS"
    published = {"apps": [{"name": "From repo"}]}
    assert app_metadata(published, {"name": "Stash4iOS"})["name"] == "From repo"
    assert app_metadata({"apps": []}, {"name": "Stash4iOS"}) is None
    assert version_from_tag("ios-1.0.17", "1.0") == "1.0.17"

    def stash_ipa(tag: str, size: int) -> dict:
        return {
            "name": "StashApp.ipa",
            "size": size,
            "browser_download_url": (
                f"https://github.com/crazyp83/Stash4iOS/releases/download/{tag}/StashApp.ipa"
            ),
        }

    # ios-1.0 is listed first and published later. It still loses: its version
    # is lower, and its notes name the old bundle id.
    old_stash = {
        "draft": False,
        "prerelease": False,
        "tag_name": "ios-1.0",
        "published_at": "2026-12-04T22:00:00Z",
        "body": "Bundle ID: org.doylerules.stash",
        "assets": [stash_ipa("ios-1.0", 1207731)],
    }
    new_stash = {
        "draft": False,
        "prerelease": False,
        "tag_name": "ios-1.0.0",
        "published_at": "2026-12-04T21:28:09Z",
        "body": "Bundle ID: com.crazyp83.stash4ios\nBuild 122",
        "assets": [stash_ipa("ios-1.0.0", 1208295)],
    }
    picked = select_release([old_stash, new_stash], "com.crazyp83.stash4ios")
    assert picked is not None and picked[0]["tag_name"] == "ios-1.0.0"
    by_version = select_release([old_stash, new_stash])
    assert by_version is not None and by_version[0]["tag_name"] == "ios-1.0.0"
    later_wrong = dict(
        old_stash,
        tag_name="ios-1.1",
        published_at="2026-12-05T00:00:00Z",
    )
    kept_current = select_release([later_wrong, new_stash], "com.crazyp83.stash4ios")
    assert kept_current is not None and kept_current[0]["tag_name"] == "ios-1.0.0"

    document = build_document([app])
    assert document["sourceURL"] == SOURCE_URL
    assert document["identifier"] == SOURCE_IDENTIFIER
    assert document["news"] == []
    assert document["apps"][0]["bundleIdentifier"] == "com.crazyp83.battleofthebulges"
    print("self-test ok")
    return 0


def main(argv: list[str]) -> int:
    if "--self-test" in argv:
        return self_test()
    allow_empty = "--allow-empty" in argv
    try:
        return build(allow_empty)
    except GitHubError as exc:
        log(str(exc))
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
