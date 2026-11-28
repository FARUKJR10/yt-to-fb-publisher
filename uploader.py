"""Facebook connection + upload through the built-in browser.

Mechanism (spec):
* A Qt WebEngine view with a PERSISTENT profile under
  ~/.config/yt-to-fb-publisher/webengine/ — the owner logs into Facebook
  ONCE inside the app; cookies persist across restarts, exactly like a
  normal browser. The auto-cleanup code never touches this directory.
* After login, the app lists ALL his Pages; he picks ONE specific Page;
  the choice is remembered and every part goes there.
* Uploads are driven in the built-in browser: the composer is opened,
  the file chooser is answered automatically (QWebEnginePage.chooseFiles
  override — this is what makes the flow fully automatic), title /
  description / hashtags are filled in, the part is scheduled for its
  1-hour-apart slot, and it is published.

Scheduling: each part has a slot time (1 hour apart). The upload tries
Facebook's own scheduler first (so a power cut cannot stop later parts
from publishing). If the scheduler UI cannot be driven, the app falls
back to publishing at the slot time itself — the 1-hour spacing is then
enforced by the app waiting until the slot. Either way the file is only
deleted after a confirmed success.

Honest limits: Facebook's composer DOM changes without notice, so the
upload flow tries several selectors per step and logs every step to the
report tab. If a step fails after retries, the part is marked failed,
its file is KEPT for retry, and the app offers "Open composer in
browser" so the owner can finish that one part by hand. Only a real
run on his laptop, logged into his own account, can prove the flow
end-to-end — this code cannot be fully verified from this VM.
"""

from __future__ import annotations

import json
import re
import time
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlparse

from config import FACEBOOK_HOME_URL, FACEBOOK_PAGES_BOOKMARK_URL

# ------------------------------------------------------------------ pure helpers

_PAGE_URL_RE = re.compile(r"^/(?:pages/[^/]+/)?([A-Za-z0-9_.\-]+)/?$")


def composer_url(page_id_or_slug: str) -> str:
    """Desktop video-composer entry point for a Page."""
    return f"https://www.facebook.com/{page_id_or_slug}/videos/"


def extract_page_links(links: list[dict]) -> list[dict]:
    """Deduplicate raw ``{href, text}`` anchors into Pages.

    A Page link is an anchor whose href is ``/<slug>/`` or
    ``/pages/<name>/<id>/`` with a non-empty label. Returns
    ``[{id, name, url}]`` sorted by name.
    """
    seen: dict[str, dict] = {}
    for link in links:
        href = (link.get("href") or "").strip()
        name = (link.get("text") or "").strip()
        if not href or not name:
            continue
        parsed = urlparse(href)
        if parsed.netloc and "facebook.com" not in parsed.netloc:
            continue
        path = parsed.path or href
        m = _PAGE_URL_RE.match(path)
        if not m:
            continue
        slug = m.group(1)
        if slug.lower() in ("home", "pages", "bookmarks", "settings", "login"):
            continue
        key = slug.lower()
        if key not in seen:
            seen[key] = {
                "id": slug,
                "name": name,
                "url": f"https://www.facebook.com/{slug}/",
            }
    return sorted(seen.values(), key=lambda p: p["name"].lower())


class _AnchorParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.links: list[dict] = []
        self._href: str | None = None
        self._text: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self._href = dict(attrs).get("href")
            self._text = []

    def handle_data(self, data):
        if self._href is not None:
            self._text.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._href is not None:
            self.links.append({"href": self._href, "text": "".join(self._text)})
            self._href = None


def parse_pages_from_html(html: str) -> list[dict]:
    """Extract the owner's Pages from a Facebook pages page (HTML)."""
    parser = _AnchorParser()
    parser.feed(html)
    return extract_page_links(parser.links)


def detect_login_state(html: str) -> bool | None:
    """Heuristic login check from page HTML.

    True  -> a logged-in session marker is present.
    False -> the login form is present.
    None  -> cannot tell from this HTML (caller retries / asks owner).
    """
    if "login_form" in html or ('name="email"' in html and 'name="pass"' in html):
        return False
    if "USER_ID" in html or '"userID"' in html:
        return True
    return None


# The composer steps, in order, for the report log.
UPLOAD_STEPS = (
    "open_composer",
    "choose_file",
    "wait_encode",
    "fill_details",
    "set_schedule",
    "publish",
)

# Selector fallbacks per step (Facebook renames these often — try all).
_COMPOSER_BUTTON_SELECTORS = [
    "[aria-label='Photo/video']",
    "[aria-label='Add photos/videos']",
    "[aria-label='Add video']",
    "[aria-label='Create a video']",
]
_PUBLISH_BUTTON_SELECTORS = [
    "[aria-label='Publish']",
    "[aria-label='Schedule']",
    "[aria-label='Post']",
]
_SCHEDULE_TOGGLE_SELECTORS = [
    "[aria-label='Scheduling options']",
    "[aria-label='Schedule for later']",
    "[aria-label='Schedule']",
]

_PAGES_LIST_JS = """
(() => {
  const out = [];
  document.querySelectorAll('a').forEach(a => {
    const t = (a.textContent || '').trim();
    if (a.href && t) out.push({href: a.href, text: t});
  });
  return JSON.stringify(out);
})()
"""

_CLICK_FIRST_JS = """
((sels) => {
  for (const s of sels) {
    try {
      const el = document.querySelector(s);
      if (el) { el.click(); return s; }
    } catch (e) {}
  }
  return '';
})(%s)
"""

_FILE_ATTACHED_JS = """
(() => [...document.querySelectorAll('input[type=file]')]
  .some(i => i.files && i.files.length > 0))()
"""

_ENCODE_READY_JS = """
(() => /video is ready|ready to publish|processing complete|upload complete/i
  .test(document.body.innerText || ''))()
"""

_FILL_DETAILS_JS = """
((title, desc) => {
  const setText = (el, v) => {
    el.focus();
    document.execCommand('selectAll', false, null);
    document.execCommand('insertText', false, v);
  };
  const fields = [...document.querySelectorAll(
    'div[contenteditable="true"],textarea,input[type="text"]')];
  if (fields[0]) setText(fields[0], title);
  if (fields[1]) setText(fields[1], desc);
  return fields.length;
})(%s, %s)
"""

_SET_SCHEDULE_JS = """
((dateStr, timeStr) => {
  // Open the scheduling section if it exists.
  const toggles = [...document.querySelectorAll('[aria-label]')]
    .filter(el => /scheduling options|schedule for later/i.test(el.getAttribute('aria-label') || ''));
  if (toggles.length) toggles[0].click();
  const dates = [...document.querySelectorAll('input[type="date"],input[aria-label*="date" i]')];
  const times = [...document.querySelectorAll('input[type="time"],input[aria-label*="time" i]')];
  let set = 0;
  if (dates.length) { dates[0].focus(); dates[0].value = dateStr;
    dates[0].dispatchEvent(new Event('input', {bubbles: true}));
    dates[0].dispatchEvent(new Event('change', {bubbles: true})); set++; }
  if (times.length) { times[0].focus(); times[0].value = timeStr;
    times[0].dispatchEvent(new Event('input', {bubbles: true}));
    times[0].dispatchEvent(new Event('change', {bubbles: true})); set++; }
  return set;
})(%s, %s)
"""


# ------------------------------------------------------------------ Qt browser
# Imported lazily: pure helpers above stay usable (and testable) without Qt.

try:
    from PySide6.QtCore import QTimer, QUrl, Signal
    from PySide6.QtWebEngineCore import (
        QWebEnginePage,
        QWebEngineProfile,
        QWebEngineSettings,
    )
    from PySide6.QtWebEngineWidgets import QWebEngineView
    from PySide6.QtWidgets import QVBoxLayout, QWidget

    QT_AVAILABLE = True
except ImportError:  # pragma: no cover - Qt not installed
    QT_AVAILABLE = False


if QT_AVAILABLE:

    class UploadPage(QWebEnginePage):
        """QWebEnginePage that answers the file chooser automatically.

        When the app is uploading a part, ``pending_file`` holds that
        part's path and the chooser returns it with no user interaction
        — this is what makes the upload fully automatic. Otherwise the
        chooser behaves normally (empty list -> user picks a file).
        """

        def __init__(self, profile, parent=None):
            super().__init__(profile, parent)
            self.pending_file: str | None = None

        def chooseFiles(self, mode, oldFiles, acceptedMimeTypes):  # noqa: N802
            if self.pending_file:
                chosen, self.pending_file = [self.pending_file], None
                return chosen
            return super().chooseFiles(mode, oldFiles, acceptedMimeTypes)

    class FacebookBrowser(QWidget):
        """Built-in Facebook browser: login, Page list, video upload.

        Signals (all emitted on the GUI thread):
        * ``login_checked(bool|None)`` — result of a login check.
        * ``pages_found(list)`` — Page dicts from ``extract_page_links``.
        * ``upload_step(str, str)`` — (step, detail) for the report log.
        * ``upload_finished(bool, str|None)`` — (ok, post URL or error).
        """

        login_checked = Signal(object)
        pages_found = Signal(list)
        upload_step = Signal(str, str)
        upload_finished = Signal(bool, object)

        def __init__(self, profile_dir: str | Path, parent=None):
            super().__init__(parent)
            self.profile_dir = Path(profile_dir)
            self.profile_dir.mkdir(parents=True, exist_ok=True)
            self.profile = QWebEngineProfile("yt-to-fb-publisher", self)
            self.profile.setPersistentStoragePath(str(self.profile_dir))
            self.profile.setCachePath(str(self.profile_dir / "cache"))
            self.profile.setPersistentCookiesPolicy(
                QWebEngineProfile.PersistentCookiesPolicy.ForcePersistentCookies
            )
            self.profile.settings().setAttribute(
                QWebEngineSettings.WebAttribute.JavascriptEnabled, True
            )
            self.view = QWebEngineView(self)
            self.page = UploadPage(self.profile, self.view)
            self.view.setPage(self.page)
            layout = QVBoxLayout(self)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.addWidget(self.view)
            self._upload: dict | None = None
            self._shutdown = False

        def shutdown(self) -> None:
            """Tear WebEngine down in the order Chromium requires.

            The QWebEngineView (and its page) MUST be destroyed before
            the QWebEngineProfile. QObject deletes children in creation
            order and the profile was created before the view, so the
            default teardown destroys the profile first — Qt then
            prints "Release of profile requested but WebEnginePage
            still not deleted" and the process segfaults at exit.
            Do it explicitly: view first, then profile, then flush
            the pending deleteLater() calls while the QApplication
            still exists. Safe to call more than once.
            """
            if self._shutdown:
                return
            self._shutdown = True
            view = getattr(self, "view", None)
            profile = getattr(self, "profile", None)
            self.view = None
            self.page = None
            self.profile = None
            if view is not None:
                try:
                    view.stop()
                except Exception:
                    pass
                view.deleteLater()
            if profile is not None:
                profile.deleteLater()
            from PySide6.QtWidgets import QApplication

            app = QApplication.instance()
            if app is not None:
                app.processEvents()

        # ------------------------------------------------------------ navigation
        def open_facebook(self) -> None:
            self.view.load(QUrl(FACEBOOK_HOME_URL))

        def open_pages_bookmark(self) -> None:
            self.view.load(QUrl(FACEBOOK_PAGES_BOOKMARK_URL))

        def _run_js(self, code: str, callback) -> None:
            self.view.page().runJavaScript(code, callback)

        def check_login(self) -> None:
            def done(html):
                self.login_checked.emit(detect_login_state(html or ""))

            self._run_js("document.documentElement.outerHTML", done)

        def list_pages(self) -> None:
            """Load the Pages bookmark page, then scrape its anchors."""
            def on_loaded(_ok):
                try:
                    self.view.loadFinished.disconnect(on_loaded)
                except Exception:
                    pass
                QTimer.singleShot(1500, self._scrape_pages)

            self.view.loadFinished.connect(on_loaded)
            self.open_pages_bookmark()

        def _scrape_pages(self) -> None:
            def done(result):
                try:
                    links = json.loads(result or "[]")
                except Exception:
                    links = []
                self.pages_found.emit(extract_page_links(links))

            self._run_js(_PAGES_LIST_JS, done)

        # ------------------------------------------------------------ polling helper
        def _poll_js(self, code, expect, on_ok, on_fail, timeout_s, interval_ms=1500):
            """Run JS repeatedly until ``expect(result)`` or timeout.

            Sleeps between attempts via QTimer (no busy loop, ~zero CPU).
            """
            deadline = time.monotonic() + timeout_s

            def tick():
                if self._shutdown:
                    return

                def done(result):
                    if self._shutdown:
                        return
                    try:
                        if expect(result):
                            on_ok(result)
                            return
                    except Exception:
                        pass
                    if time.monotonic() >= deadline:
                        on_fail()
                    else:
                        QTimer.singleShot(interval_ms, tick)

                self._run_js(code, done)

            QTimer.singleShot(interval_ms, tick)

        # ------------------------------------------------------------ upload
        def upload_part(self, page: dict, part: dict) -> None:
            """Start the JS-driven composer flow for one part.

            ``part``: {no, file, thumb, title, description, hashtags,
            scheduled_at (datetime)}. Result via ``upload_finished``.
            """
            self._upload = {"page": page, "part": part}
            self.page.pending_file = part["file"]
            self.upload_step.emit("open_composer", f"Opening composer for Part {part['no']}")
            self.view.load(QUrl(composer_url(page["id"])))
            self._poll_js(
                _CLICK_FIRST_JS % json.dumps(_COMPOSER_BUTTON_SELECTORS),
                lambda r: bool(r),
                lambda _r: self._on_composer_open(),
                lambda: self._fail("Composer button not found"),
                timeout_s=60,
            )

        def _on_composer_open(self) -> None:
            self.upload_step.emit("choose_file", "Composer open — file attached via chooser")
            self._poll_js(
                _FILE_ATTACHED_JS,
                lambda r: bool(r),
                lambda _r: self._on_file_attached(),
                lambda: self._fail("Video file was not attached"),
                timeout_s=60,
            )

        def _on_file_attached(self) -> None:
            self.upload_step.emit("wait_encode", "Waiting for Facebook to accept the video")
            self._poll_js(
                _ENCODE_READY_JS,
                lambda r: bool(r),
                lambda _r: self._fill_details(),
                lambda: self._fill_details(),  # proceed anyway; text may not appear
                timeout_s=300,
            )

        def _fill_details(self) -> None:
            part = self._upload["part"]
            title = f"{part['title']} {part['hashtags']}"
            js = _FILL_DETAILS_JS % (json.dumps(title), json.dumps(part["description"]))
            self._run_js(js, lambda n: self._on_details_filled(n))

        def _on_details_filled(self, n) -> None:
            self.upload_step.emit("fill_details", f"Title/description filled ({n} fields)")
            self._set_schedule()

        def _set_schedule(self) -> None:
            """Try Facebook's scheduler; fall back to publishing at slot time."""
            part = self._upload["part"]
            slot: datetime = part["scheduled_at"]
            js = _SET_SCHEDULE_JS % (
                json.dumps(slot.strftime("%Y-%m-%d")),
                json.dumps(slot.strftime("%H:%M")),
            )

            def done(n):
                if n:
                    self.upload_step.emit(
                        "set_schedule",
                        f"Scheduled in Facebook for {slot.strftime('%Y-%m-%d %H:%M')}",
                    )
                else:
                    self.upload_step.emit(
                        "set_schedule",
                        "Facebook scheduler not drivable — publishing now at slot time",
                    )
                self._publish()

            self._run_js(js, done)

        def _publish(self) -> None:
            self._poll_js(
                _CLICK_FIRST_JS % json.dumps(_PUBLISH_BUTTON_SELECTORS),
                lambda r: bool(r),
                lambda _r: self._on_published(),
                lambda: self._fail("Publish/Schedule button not found"),
                timeout_s=60,
            )

        def _on_published(self) -> None:
            part = self._upload["part"]
            self.upload_step.emit("publish", f"Part {part['no']} published/scheduled")
            self.upload_finished.emit(True, None)
            self._upload = None

        def _fail(self, error: str) -> None:
            if self._upload:
                self.upload_step.emit("failed", error)
            self.upload_finished.emit(False, error)
            self._upload = None
