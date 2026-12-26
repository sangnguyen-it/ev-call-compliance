#!/usr/bin/env python3
from html.parser import HTMLParser
from pathlib import Path
import re
import sys
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "compliance-pages"
WORKFLOW = ROOT / ".github" / "workflows" / "compliance-pages.yml"
SUPPORT_EMAIL = "support@arl.id.vn"
ALLOWED_SUFFIXES = {".html", ".css"}
BANNED_FILE_RE = re.compile(r"\.(png|jpe?g|gif|webp|ico|icns|svg|mp4|mov|mp3|wav|keystore|p12)$", re.I)
SECRET_RE = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----|xox[baprs]-|ghp_[A-Za-z0-9]{20,}")
PLACEHOLDER_RE = re.compile(r"example\.com|TODO|CHANGEME", re.I)


class PageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.hrefs: list[str] = []
        self.stylesheets: list[str] = []
        self.h1_count = 0
        self.img_count = 0
        self.script_count = 0
        self.input_count = 0
        self.html_attrs: dict[str, str] = {}
        self.title = ""
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {name.lower(): value or "" for name, value in attrs}
        if tag == "html":
            self.html_attrs = values
        if tag == "a" and "href" in values:
            self.hrefs.append(values["href"])
        if tag == "link" and values.get("rel") == "stylesheet" and "href" in values:
            self.stylesheets.append(values["href"])
        if tag == "h1":
            self.h1_count += 1
        if tag == "img":
            self.img_count += 1
        if tag == "script":
            self.script_count += 1
        if tag == "input":
            self.input_count += 1
        if tag == "title":
            self._in_title = True

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data


def fail(errors: list[str], message: str) -> None:
    errors.append(message)


def local_target_exists(errors: list[str], html_path: Path, href: str) -> None:
    parsed = urlsplit(href)
    if parsed.scheme or href.startswith("#") or href.startswith("mailto:"):
        return
    if not parsed.path:
        return
    target = (html_path.parent / unquote(parsed.path)).resolve()
    try:
        target.relative_to(SITE.resolve())
    except ValueError:
        fail(errors, f"{html_path.relative_to(ROOT)}: link escapes site root: {href}")
        return
    if target.is_dir():
        target = target / "index.html"
    elif not target.suffix:
        target = target / "index.html"
    if not target.exists():
        fail(errors, f"{html_path.relative_to(ROOT)}: missing local link target: {href}")


def check_page(errors: list[str], path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    parser = PageParser()
    parser.feed(text)
    rel = path.relative_to(ROOT)

    if parser.html_attrs.get("lang") != "en":
        fail(errors, f"{rel}: root html lang must be en")
    if not parser.title.strip():
        fail(errors, f"{rel}: missing title")
    if parser.h1_count != 1:
        fail(errors, f"{rel}: expected exactly one h1, found {parser.h1_count}")
    if parser.img_count:
        fail(errors, f"{rel}: image tags are not allowed in this code-only page set")
    if parser.script_count:
        fail(errors, f"{rel}: scripts are not expected in the static compliance pages")
    if parser.input_count:
        fail(errors, f"{rel}: static compliance pages must not collect credentials or form input")
    if not parser.stylesheets:
        fail(errors, f"{rel}: missing stylesheet")
    for href in parser.hrefs + parser.stylesheets:
        if href.startswith("http://"):
            fail(errors, f"{rel}: insecure http link: {href}")
        local_target_exists(errors, path, href)
    return text


def main() -> int:
    errors: list[str] = []
    required_pages = [
        SITE / "index.html",
        SITE / "privacy" / "index.html",
        SITE / "account-deletion" / "index.html",
    ]
    for path in required_pages:
        if not path.exists():
            fail(errors, f"missing required page: {path.relative_to(ROOT)}")

    if not SITE.exists():
        fail(errors, "missing compliance-pages directory")
    else:
        for path in sorted(SITE.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(ROOT)
            if path.suffix.lower() not in ALLOWED_SUFFIXES:
                fail(errors, f"unexpected file type in public artifact: {rel}")
            if BANNED_FILE_RE.search(path.name):
                fail(errors, f"binary/media asset must not be published in this change: {rel}")
            data = path.read_bytes()
            if b"\0" in data:
                fail(errors, f"binary content detected: {rel}")
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                fail(errors, f"non-UTF-8 content: {rel}")
                continue
            if SECRET_RE.search(text):
                fail(errors, f"secret-like content detected: {rel}")
            if PLACEHOLDER_RE.search(text):
                fail(errors, f"placeholder content detected: {rel}")
            if re.search(r"url\s*\(", text, re.I):
                fail(errors, f"CSS/HTML url() references are not allowed in this asset-free artifact: {rel}")

    texts: dict[str, str] = {}
    for path in required_pages:
        if path.exists():
            texts[path.relative_to(SITE).as_posix()] = check_page(errors, path)

    privacy = texts.get("privacy/index.html", "")
    deletion = texts.get("account-deletion/index.html", "")
    for phrase in [
        SUPPORT_EMAIL,
        "Firebase Cloud Messaging",
        "Apple Push Notification service",
        "LiveKit/WebRTC",
        "Giphy",
        "OpenStreetMap",
        "does not sell personal data",
        "Account deletion and retention",
    ]:
        if phrase not in privacy:
            fail(errors, f"privacy page missing required phrase: {phrase}")
    for phrase in [
        SUPPORT_EMAIL,
        "Settings",
        "Delete account",
        "This action cannot be undone",
        "Never send your password",
        "support-assisted",
    ]:
        if phrase not in deletion:
            fail(errors, f"account-deletion page missing required phrase: {phrase}")

    if not WORKFLOW.exists():
        fail(errors, "missing GitHub Pages workflow")
    else:
        workflow = WORKFLOW.read_text(encoding="utf-8")
        if "path: compliance-pages" not in workflow:
            fail(errors, "workflow must upload only the compliance-pages artifact directory")
        if "github.ref == 'refs/heads/main'" not in workflow:
            fail(errors, "workflow deployment must be limited to main")
        uses = re.findall(r"uses:\s*([^\s@]+)@([^\s]+)", workflow)
        if not uses:
            fail(errors, "workflow has no pinned actions")
        for action, ref in uses:
            if not re.fullmatch(r"[0-9a-f]{40}", ref):
                fail(errors, f"workflow action is not pinned to a full commit SHA: {action}@{ref}")

    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        return 1
    print("compliance pages OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
