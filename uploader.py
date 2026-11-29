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
report tab. The composer hunt (v1.4.3) is two-phase: first the direct
media button on the Page videos tab (language-independent selectors
first, English fallbacks last); if that finds nothing, the Page home
is loaded, the post composer is opened, and the media button is
looked for inside the opened composer. A failure logs the page URL it
was on, so the next failure is diagnosable from app.log. If a step
fails after retries, the part is marked failed, its file is KEPT for
retry, and the engine retries failed parts once — at 1-hour-apart
slots after the last part, and again on the next app start. Only a
real run on his laptop, logged into his own account, can prove the
flow end-to-end — this code cannot be fully verified from this VM.
"""

from __future__ import annotations

import json
import re
import time
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from config import FACEBOOK_HOME_URL, FACEBOOK_PAGES_BOOKMARK_URL

# ------------------------------------------------------------------ pure helpers

_PAGE_URL_RE = re.compile(r"^/(?:pages/[^/]+/)?([A-Za-z0-9_.\-]+)/?$")

# Slugs that look like Page URLs but are Facebook chrome, never Pages.
_PAGE_SLUG_BLOCKLIST = ("home", "pages", "bookmarks", "settings", "login")


def page_from_url(href: str, name: str | None = None) -> dict | None:
    """Parse one Facebook Page URL into ``{id, name, url}``, or None.

    Accepted forms (full URL or relative path; query strings are
    ignored except for profile.php):
    * ``/<slug>/`` — e.g. /FarukDreamShot/
    * ``/pages/<name>/<numeric-id>/``
    * ``/profile.php?id=<numeric-id>`` — modern Facebook serves Pages
      this way; the numeric id is the Page id and the link text (or
      the id itself, when no name is given) is the name.
    """
    href = (href or "").strip()
    if not href:
        return None
    parsed = urlparse(href)
    if parsed.netloc and "facebook.com" not in parsed.netloc:
        return None
    path = parsed.path or ""
    if path.rstrip("/").endswith("profile.php"):
        ids = parse_qs(parsed.query or "").get("id") or []
        if ids and ids[0].isdigit():
            pid = ids[0]
            label = (name or "").strip()
            return {
                "id": pid,
                "name": label or pid,
                "url": f"https://www.facebook.com/profile.php?id={pid}/",
            }
        return None
    m = _PAGE_URL_RE.match(path)
    if not m:
        return None
    slug = m.group(1)
    if slug.lower() in _PAGE_SLUG_BLOCKLIST:
        return None
    label = (name or "").strip()
    return {"id": slug, "name": label or slug, "url": f"https://www.facebook.com/{slug}/"}


def composer_url(page_id_or_slug: str) -> str:
    """Desktop video-composer entry point for a Page."""
    return f"https://www.facebook.com/{page_id_or_slug}/videos/"


def page_home_url(page: dict) -> str:
    """The Page's home URL — the fallback page for the composer hunt.

    Prefers the stored Page URL (it already points at the Page, in
    slug or profile.php form); otherwise builds it from the Page id.
    """
    url = ((page or {}).get("url") or "").strip()
    if url.startswith("https://www.facebook.com/"):
        return url
    page_id = (page or {}).get("id") or ""
    if page_id:
        return f"https://www.facebook.com/{page_id}/"
    return FACEBOOK_HOME_URL


def composer_attempt_plan(page: dict) -> list[str]:
    """URLs the composer hunt tries, in order: videos tab, then Page home."""
    return [composer_url(page["id"]), page_home_url(page)]


def composer_failure_detail(url: str) -> str:
    """Diagnostic failure message: names the page it died on.

    The page URL is what makes the next failure diagnosable from
    app.log — a login redirect, a checkpoint, or a Business Suite
    page all show up here instead of a bare "not found".
    """
    where = (url or "").strip() or "unknown page"
    return (
        "Composer button not found — tried the Page videos tab and "
        f"the Page home (last page: {where})"
    )


def extract_page_links(links: list[dict]) -> list[dict]:
    """Deduplicate raw ``{href, text}`` anchors into Pages.

    A Page link is an anchor whose href is ``/<slug>/``,
    ``/pages/<name>/<id>/`` or ``/profile.php?id=<id>/`` with a
    non-empty label. Returns ``[{id, name, url}]`` sorted by name.
    """
    seen: dict[str, dict] = {}
    for link in links:
        href = (link.get("href") or "").strip()
        name = (link.get("text") or "").strip()
        if not href or not name:
            continue
        page = page_from_url(href, name)
        if page is None:
            continue
        key = page["id"].lower()
        if key not in seen:
            seen[key] = page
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

# Composer hunt (v1.4.3) — two phases, each with its strategies in
# order. Language-independent selectors FIRST (data-testid / role /
# structural), English-text fallbacks LAST: the owner's Facebook UI
# may not be English, and English aria-labels never match a
# Bengali/Hindi UI. The JS for each phase clicks the first match and
# returns the strategy name ("" when nothing matched), so the log
# shows WHICH strategy worked — or that none did.
MEDIA_BUTTON_STRATEGIES = (
    "testid-composer",  # [data-testid*="composer"] — language-independent
    "aria-label-media",  # the _COMPOSER_BUTTON_SELECTORS above
    "text-media",  # visible text: Photo/video, Add video, ...
)
COMPOSER_OPEN_STRATEGIES = (
    "testid-create-post",  # [data-testid*="create-post"]
    "text-create-post",  # visible text: Create a post, What's on your mind?
    "contenteditable-textbox",  # the composer textbox itself
)

_FIND_MEDIA_BUTTON_JS = """
(() => {
  const clickFirst = (name, sel) => {
    try {
      const el = document.querySelector(sel);
      if (el) { el.click(); return name; }
    } catch (e) {}
    return '';
  };
  const clickByText = (name, re) => {
    try {
      const els = document.querySelectorAll('[role="button"], a, button');
      for (const el of els) {
        const label = ((el.getAttribute('aria-label') || '') + ' ' + (el.textContent || '')).trim();
        if (label && re.test(label)) { el.click(); return name; }
      }
    } catch (e) {}
    return '';
  };
  let m = clickFirst('testid-composer', '[data-testid*="composer" i]');
  if (m) return m;
  m = clickFirst('aria-label-media', %s);
  if (m) return m;
  m = clickByText('text-media', /photo\\/video|add photos?\\/videos?|add video|create a video/i);
  if (m) return m;
  return '';
})()
""" % json.dumps(", ".join(_COMPOSER_BUTTON_SELECTORS))

_FIND_COMPOSER_OPEN_JS = """
(() => {
  const clickFirst = (name, sel) => {
    try {
      const el = document.querySelector(sel);
      if (el) { el.click(); return name; }
    } catch (e) {}
    return '';
  };
  const clickByText = (name, re) => {
    try {
      const els = document.querySelectorAll('[role="button"], a, button');
      for (const el of els) {
        const label = ((el.getAttribute('aria-label') || '') + ' ' + (el.textContent || '')).trim();
        if (label && re.test(label)) { el.click(); return name; }
      }
    } catch (e) {}
    return '';
  };
  let m = clickFirst('testid-create-post', '[data-testid*="create-post" i]');
  if (m) return m;
  m = clickByText('text-create-post', /create a post|what'?s on your mind/i);
  if (m) return m;
  m = clickFirst('contenteditable-textbox', 'div[contenteditable="true"][role="textbox"]');
  if (m) return m;
  return '';
})()
"""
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

        # Pages scrape polling: Facebook renders the list with React,
        # often later than the first loadFinished. Poll every 1.5 s
        # for up to ~10 s. Class attributes so tests can shrink them.
        scrape_interval_ms = 1500
        scrape_max_attempts = 7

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
            self._scrape_gen = 0
            self._scrape_attempt = 0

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
            """Load the Pages bookmark page, then poll its anchors.

            Facebook renders the list with React, often later than the
            first loadFinished — so instead of one scrape 1.5 s after
            load, poll every 1.5 s for up to ~10 s until at least one
            Page appears, then emit once. The generation counter
            cancels an older poll chain if list_pages() runs again.
            """
            def on_loaded(_ok):
                try:
                    self.view.loadFinished.disconnect(on_loaded)
                except Exception:
                    pass
                self._scrape_gen += 1
                self._scrape_attempt = 0
                self._scrape_pages_poll(self._scrape_gen)

            self.view.loadFinished.connect(on_loaded)
            self.open_pages_bookmark()

        def _scrape_pages_poll(self, gen: int) -> None:
            """One scrape attempt; repeat until Pages appear or time out."""
            if self._shutdown or gen != self._scrape_gen:
                return

            def done(result):
                if self._shutdown or gen != self._scrape_gen:
                    return
                try:
                    links = json.loads(result or "[]")
                except Exception:
                    links = []
                pages = extract_page_links(links)
                if pages:
                    self.upload_step.emit("list_pages", f"Found {len(pages)} Page(s)")
                    self.pages_found.emit(pages)
                    return
                self._scrape_attempt += 1
                if self._scrape_attempt >= self.scrape_max_attempts:
                    self.upload_step.emit(
                        "list_pages",
                        "No Pages found after ~10 s — paste the Page link manually",
                    )
                    self.pages_found.emit([])
                    return
                QTimer.singleShot(
                    self.scrape_interval_ms,
                    lambda: self._scrape_pages_poll(gen),
                )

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

            Composer hunt (v1.4.3), two phases: first the direct media
            button on the Page videos tab; if nothing matches there in
            ~30 s, the Page home is loaded, the post composer is
            opened, and the media button is looked for inside the
            opened composer. Each phase polls (no busy loop) and logs
            which strategy matched — or, on failure, the page URL it
            died on. Only the composer-open / media controls are ever
            clicked; nothing else on the page is touched.
            """
            self._upload = {"page": page, "part": part}
            self._composer_page_tried = 0  # 0 = videos tab, 1 = Page home
            self.page.pending_file = part["file"]
            self.upload_step.emit("open_composer", f"Opening composer for Part {part['no']}")
            self.view.load(QUrl(composer_url(page["id"])))
            self._poll_composer_media()

        def _poll_composer_media(self) -> None:
            """Poll for a control that opens the file chooser directly."""
            self._poll_js(
                _FIND_MEDIA_BUTTON_JS,
                lambda r: bool(r),
                lambda r: self._on_composer_media_found(r),
                lambda: self._composer_media_not_found(),
                timeout_s=30,
            )

        def _on_composer_media_found(self, strategy) -> None:
            self.upload_step.emit(
                "open_composer", f"Composer media button found via {strategy}"
            )
            self._on_composer_open()

        def _composer_media_not_found(self) -> None:
            if self._composer_page_tried == 0:
                # Phase 2: Page home — open the post composer, then
                # look for the media button inside the opened composer.
                self._composer_page_tried = 1
                page = self._upload["page"]
                self.upload_step.emit(
                    "open_composer",
                    "Media button not found on videos page — trying Page home",
                )
                self.view.load(QUrl(page_home_url(page)))
                self._poll_js(
                    _FIND_COMPOSER_OPEN_JS,
                    lambda r: bool(r),
                    lambda r: self._on_composer_open_found(r),
                    lambda: self._fail_composer_not_found(),
                    timeout_s=30,
                )
            else:
                self._fail_composer_not_found()

        def _on_composer_open_found(self, strategy) -> None:
            self.upload_step.emit(
                "open_composer",
                f"Post composer opened via {strategy} — looking for media button",
            )
            self._poll_composer_media()

        def _fail_composer_not_found(self) -> None:
            try:
                url = self.view.url().toString()
            except Exception:
                url = ""
            self._fail(composer_failure_detail(url))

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
