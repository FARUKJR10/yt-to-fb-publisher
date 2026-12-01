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
was on, so the next failure is diagnosable from app.log. The file
attach (v1.4.4) is equally defensive: the pending file is answered to
EVERY chooser call until the attach is verified (Facebook can trigger
the chooser twice), a second file trigger is tried when the chooser
never opened, and the attach is verified by a diagnostic (file input
with files, or a video preview once the chooser was answered — the
input alone is not trusted, because Facebook's React can unmount it
after reading the file). If a step fails after retries, the part is
marked failed, its file is KEPT for retry, and the engine retries
failed parts once — at 1-hour-apart slots after the last part, and
again on the next app start. Only a real run on his laptop, logged
into his own account, can prove the flow end-to-end — this code cannot
be fully verified from this VM.
"""

from __future__ import annotations

import json
import re
import time
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from config import (
    CACHE_DIR,
    FACEBOOK_HOME_URL,
    FACEBOOK_PAGES_BOOKMARK_URL,
    UPLOAD_ENCODE_WAIT_S,
)
from loopback_server import LoopbackFileServer
from playlist import (
    ADD_CONFIRM_PATTERNS,
    ADD_VIDEOS_PATTERNS,
    BUSINESS_SUITE_HOME_URL,
    CONTENT_NAV_PATTERNS,
    CREATE_PLAYLIST_PATTERNS,
    PLAYLISTS_NAV_PATTERNS,
    PLAYLIST_STEP_TIMEOUT_S,
    PL_ADD_STATE_JS,
    PL_CLICK_BY_TEXT_JS,
    PL_CREATE_STATE_JS,
    PL_DIALOG_INPUT_COUNT_JS,
    PL_DIALOG_OPEN_JS,
    PL_ENSURE_PAGE_JS,
    PL_FILL_SEARCH_JS,
    PL_FILL_TITLE_AND_CREATE_JS,
    PL_PICK_VIDEO_JS,
    extract_playlist_id,
)
from crashlog import log_event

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


# ------------------------------------------------------------------ attach check
# v1.4.4 — the file attach is verified from a small diagnostic the
# page reports (JSON), not from a single input check: Facebook's
# React can unmount the file input after reading the file, so "no
# input with files" does NOT prove the file was not attached. The
# diagnostic counts file inputs, whether any still holds files, and
# whether a video preview element appeared (scoped to the composer
# dialog when one is open). The video preview only counts once the
# chooser was actually answered — a <video> already sitting on the
# Page videos tab must never fake a success.
#
# v1.4.11 — the whole chooser path is DEAD: Chromium in Qt WebEngine
# refuses the file chooser from programmatic JS clicks ("File chooser
# dialog can only be shown with a user activation" — proven on this
# VM: every JS-click variant scored 0 chooseFiles calls, and the
# owner's Parts 1-13 all failed with "file chooser never opened").
# The attach now goes DIRECT: the app serves the part file over a
# loopback HTTP server (loopback_server.py) and the page fetches it and
# assigns it to the file input with a DataTransfer — no dialog, no
# user activation, proven against a real https page.
#
# v1.4.16 — the chooser fallback is DEAD TOO, and so are its retry
# rounds: a fetch failure used to burn 3 rounds x ~25 s of trigger
# clicks that can never open a chooser, ~2 min per part for nothing
# (owner's log 2026-12-01 21:41-21:45). A failed attach now fails
# FAST — restart the loopback server once and retry the fetch once
# if the server was down, otherwise fail the part at once with the
# fetch error named. The attach is still verified by the same
# diagnostic, and a timeout still gets one final verification check
# so a file that DID attach is never reported as failed.

def attach_diag_from_js(result) -> dict:
    """Parse the ``_ATTACH_DIAG_JS`` result into a diagnostic dict.

    Defensive: a missing/empty/malformed result becomes all-zeros
    instead of raising — a failed poll must still produce a failure
    message, never a crash.
    """
    diag = {"inputs": 0, "inputs_with_files": False, "video_count": 0, "in_dialog": False}
    if not isinstance(result, str) or not result.strip():
        return diag
    try:
        parsed = json.loads(result)
    except Exception:
        return diag
    if not isinstance(parsed, dict):
        return diag
    try:
        diag["inputs"] = int(parsed.get("inputs") or 0)
    except (TypeError, ValueError):
        pass
    diag["inputs_with_files"] = bool(parsed.get("inputs_with_files"))
    try:
        diag["video_count"] = int(parsed.get("video_count") or 0)
    except (TypeError, ValueError):
        pass
    diag["in_dialog"] = bool(parsed.get("in_dialog"))
    return diag


def fetch_attach_result_from_js(result) -> dict | None:
    """Parse the ``fetch_result`` field of a ``_FETCH_ATTACH_DIAG_JS`` result.

    v1.4.11 — the direct attach runs async (fetch), so its outcome
    is a separate fact from the attach diagnostic. None when the
    result is missing/malformed or carries no fetch result yet (the
    fetch is still in flight) — callers treat None as "not decided
    yet", never as a failure.
    """
    if not isinstance(result, str) or not result.strip():
        return None
    try:
        parsed = json.loads(result)
    except Exception:
        return None
    if not isinstance(parsed, dict):
        return None
    fr = parsed.get("fetch_result")
    return fr if isinstance(fr, dict) else None


def composer_title(part: dict) -> str:
    """Title string filled into the composer's first field.

    v1.4.10: parts created by v1.4.10 already carry the hashtags in
    their title; older parts (already in state.json — e.g. the
    owner's 13-part drama) do not, so append them once, never twice.
    """
    title = (part.get("title") or "").strip()
    tags = " ".join((part.get("hashtags") or "").split())
    if tags and tags not in title:
        title = f"{title} {tags}".strip()
    return title


def attach_verified(diag: dict, chooser_calls: int) -> bool:
    """Is the video file really attached, from the diagnostic?

    True when a file input still holds the file, OR when the chooser
    was answered AND a video preview appeared (the input may have
    been unmounted after the file was read). A preview with zero
    chooser calls proves nothing — it may be an old video on the
    Page — so it never counts on its own.
    """
    if (diag or {}).get("inputs_with_files"):
        return True
    return chooser_calls > 0 and int((diag or {}).get("video_count") or 0) > 0


def attach_failure_detail(
    diag: dict, chooser_calls: int, url: str, fetch_error: str | None = None
) -> str:
    """Diagnostic failure message for a failed attach.

    Names whether the file chooser ever opened, how many file inputs
    the page has, whether any holds a file, whether a video preview
    appeared, and the page URL — the five facts that decide the next
    fix, straight from app.log. ``fetch_error`` (v1.4.16) names the
    direct-attach failure when the fetch itself is the cause, so the
    log says WHY the file never attached instead of only that the
    chooser never opened.
    """
    diag = diag or {}
    if chooser_calls > 0:
        chooser = f"file chooser answered {chooser_calls} time(s)"
    else:
        chooser = "file chooser never opened"
    where = (url or "").strip() or "unknown page"
    detail = "Video file was not attached — "
    if fetch_error:
        detail += f"direct attach failed ({fetch_error}); "
    return (
        detail
        + f"{chooser}; {int(diag.get('inputs') or 0)} file input(s) on page, "
        f"{'one holds a file' if diag.get('inputs_with_files') else 'none holds a file'}, "
        f"{int(diag.get('video_count') or 0)} video preview(s)"
        + (" in the composer dialog" if diag.get("in_dialog") else "")
        + f" (page: {where})"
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
  const isButtonLike = (el) => {
    if (!el) return false;
    const tag = (el.tagName || '').toUpperCase();
    if (tag === 'BUTTON' || tag === 'A' || tag === 'INPUT' || tag === 'LABEL') return true;
    if ((el.getAttribute('role') || '') === 'button') return true;
    return false;
  };
  const clickFirst = (name, sel) => {
    try {
      const el = document.querySelector(sel);
      if (el) { el.click(); return name; }
    } catch (e) {}
    return '';
  };
  const clickFirstButtonLike = (name, sel) => {
    try {
      const els = document.querySelectorAll(sel);
      for (const el of els) {
        if (isButtonLike(el)) { el.click(); return name; }
      }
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
  // v1.4.9 — media-specific selectors FIRST. The generic composer
  // testid used to be tried first and matched a container div: the
  // click "succeeded" (a strategy name came back) without opening
  // any file chooser, so Parts 1 & 2 of the owner's drama failed
  // with "file chooser never opened" while the composer sat open.
  // The generic testid is now LAST and only a button-like element
  // counts — a div never does.
  let m = clickFirst('aria-label-media', %s);
  if (m) return m;
  m = clickByText('text-media', /photo\\/video|add photos?\\/videos?|add video|create a video/i);
  if (m) return m;
  m = clickFirstButtonLike('testid-composer', '[data-testid*="composer" i]');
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

_ATTACH_DIAG_JS = """
(() => {
  const inputs = [...document.querySelectorAll('input[type=file]')];
  const withFiles = inputs.some(i => i.files && i.files.length > 0);
  const dialog = document.querySelector('[role="dialog"], [aria-modal="true"]');
  const scope = dialog || document;
  return JSON.stringify({
    inputs: inputs.length,
    inputs_with_files: withFiles,
    video_count: scope.querySelectorAll('video').length,
    in_dialog: !!dialog
  });
})()
"""

# Direct attach (v1.4.11): fetch the part file from the app's loopback
# server and assign it to the file input with a DataTransfer — no file
# dialog, no user activation (Chromium refuses the chooser from
# programmatic clicks, so the chooser path can never work). The result
# is written to window.__attach_result as a JSON string: runJavaScript
# does NOT await promises (an async IIFE returns ''), and a plain JS
# object return converts to '' — so the poller reads the result back
# with a separate sync snippet (_FETCH_ATTACH_DIAG_JS below).
# Takes (url, filename) via %-formatting.
_SET_FILE_VIA_FETCH_JS = """
((url, filename) => {
  window.__attach_result = '';
  const done = (obj) => {
    try { window.__attach_result = JSON.stringify(obj); } catch (e) {}
  };
  // Prefer the input inside the composer dialog; fall back to the
  // first enabled file input on the page.
  const dialog = document.querySelector('[role="dialog"], [aria-modal="true"]');
  const scope = dialog || document;
  let inp = scope.querySelector('input[type=file]:not([disabled])');
  if (!inp) {
    const all = [...document.querySelectorAll('input[type=file]')].filter(i => !i.disabled);
    inp = all.length ? all[0] : null;
  }
  if (!inp) { done({ok: false, error: 'no-file-input'}); return; }
  fetch(url).then((resp) => {
    if (!resp.ok) { done({ok: false, error: 'fetch-' + resp.status}); return null; }
    return resp.blob();
  }).then((blob) => {
    if (!blob) return;
    const file = new File([blob], filename, {type: 'video/mp4'});
    const dt = new DataTransfer();
    dt.items.add(file);
    inp.files = dt.files;
    inp.dispatchEvent(new Event('change', {bubbles: true}));
    inp.dispatchEvent(new Event('input', {bubbles: true}));
    done({ok: true, files: inp.files.length, name: filename, size: file.size});
  }).catch((e) => done({ok: false, error: String((e && e.message) || e)}));
})(%s, %s)
"""

# Same diagnostic as _ATTACH_DIAG_JS, plus the direct-attach result
# (window.__attach_result, parsed here so Python gets a plain object).
_FETCH_ATTACH_DIAG_JS = """
(() => {
  const inputs = [...document.querySelectorAll('input[type=file]')];
  const withFiles = inputs.some(i => i.files && i.files.length > 0);
  const dialog = document.querySelector('[role="dialog"], [aria-modal="true"]');
  const scope = dialog || document;
  let fetchResult = null;
  try { fetchResult = window.__attach_result ? JSON.parse(window.__attach_result) : null; }
  catch (e) { fetchResult = {ok: false, error: 'bad-result'}; }
  return JSON.stringify({
    inputs: inputs.length,
    inputs_with_files: withFiles,
    video_count: scope.querySelectorAll('video').length,
    in_dialog: !!dialog,
    fetch_result: fetchResult
  });
})()
"""

_ENCODE_READY_JS = """
(() => {
  // English "ready" text (fast path when the UI is English).
  const txt = document.body.innerText || '';
  if (/video is ready|ready to publish|processing complete|upload complete/i.test(txt)) return true;
  // Language-independent path: a video preview is present in the
  // composer AND no upload progress is visible any more (no % text
  // and no progress bar). The English text above never matches a
  // Bengali/Hindi UI, so this is what detects "ready" there.
  const scope = document.querySelector('[role="dialog"], [aria-modal="true"]') || document;
  const video = scope.querySelector('video');
  if (!video) return false;
  if (/\\d+\\s*%/.test(scope.innerText || '')) return false;
  if (scope.querySelector('[role="progressbar"]')) return false;
  return true;
})()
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

        v1.4.4: the pending file is deliberately NOT consumed on the
        first chooser call. Facebook's composer can trigger the
        chooser twice (picker UI, then the real input), and the first
        trigger can land on a page that is about to be replaced — a
        one-shot answer loses the file and the upload dies with
        "Video file was not attached". So every chooser call while an
        upload is armed returns the file, and the browser clears it
        only once the attach is verified (or the attempt fails).
        ``chooser_calls`` counts how many times the chooser opened
        (zero means the media-button click never reached a file
        input at all), and ``chooser_hook`` — set by the browser —
        is called with the chosen path so the report log shows the
        chooser really ran.
        """

        def __init__(self, profile, parent=None):
            super().__init__(profile, parent)
            self.pending_file: str | None = None
            self.chooser_calls: int = 0
            self.last_chosen: str | None = None
            self.chooser_hook = None

        def clear_pending_file(self) -> None:
            """Disarm the auto-answer (attach verified or attempt over)."""
            self.pending_file = None

        def chooseFiles(self, mode, oldFiles, acceptedMimeTypes):  # noqa: N802
            self.chooser_calls += 1
            if self.pending_file:
                chosen = self.pending_file
                self.last_chosen = chosen
                if self.chooser_hook is not None:
                    try:
                        self.chooser_hook(chosen)
                    except Exception:
                        pass
                return [chosen]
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
        # v1.4.15 — one playlist per video (Business Suite, browser-driven).
        # Fail-soft: the engine treats every playlist outcome as advisory.
        playlist_step = Signal(str, str)
        playlist_create_finished = Signal(object, object, object)  # job_id, playlist_id|None, playlist_url|None
        playlist_add_finished = Signal(object, object, bool)  # job_id, part_no, ok

        # Pages scrape polling: Facebook renders the list with React,
        # often later than the first loadFinished. Poll every 1.5 s
        # for up to ~10 s. Class attributes so tests can shrink them.
        scrape_interval_ms = 1500
        scrape_max_attempts = 7

        # Direct attach wait (v1.4.11): the fetch of a several-hundred-MB
        # part over loopback usually takes seconds, but a slow disk can
        # stretch it — bounded, and a definitive fetch failure ends the
        # wait early instead of sitting out the whole timeout.
        # v1.4.16: the old chooser rounds (attach_first_wait_s /
        # attach_round_wait_s / attach_max_rounds, ~90 s of trigger
        # clicks) are GONE — programmatic clicks can never open the
        # chooser, so a failed attach fails fast instead of burning
        # ~2 min per part.
        attach_fetch_wait_s = 120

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
            self.page.chooser_hook = self._on_chooser_called
            self.view.setPage(self.page)
            # v1.4.11 — direct attach: the loopback file server the
            # page fetches part files from (no file dialog at all).
            # v1.4.16: the start is LOGGED (port, or the exact bind
            # error) — the owner's 2026-12-01 log had zero loopback
            # lines, so a dead server was indistinguishable from a
            # working one. A failed start is still NOT fatal here:
            # the attach fails fast later with the cause named.
            self._file_server = None
            self._fetch_tried = False
            self._fetch_retried = False
            self._restart_file_server()
            layout = QVBoxLayout(self)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.addWidget(self.view)
            self._upload: dict | None = None
            self._shutdown = False
            self._scrape_gen = 0
            self._scrape_attempt = 0
            # v1.4.15 — playlist ops run strictly one at a time (the
            # engine can emit several adds at once when a creation
            # flushes its pending queue). The queue keeps them in
            # part order; _playlist_busy marks the op now running.
            self._playlist_queue: list[dict] = []
            self._playlist_busy = False
            self._playlist_op: dict | None = None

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
            server = getattr(self, "_file_server", None)
            if server is not None:
                try:
                    server.stop()
                except Exception:
                    pass
                self._file_server = None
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

        def _restart_file_server(self) -> bool:
            """(Re)start the loopback file server. True when serving.

            v1.4.16: the server binds the FIXED port 3103 as
            ``http://localhost:3103`` — the one loopback origin
            Facebook's CSP allows. A bind failure (port already in
            use) is logged with the exact error instead of being
            swallowed: there is no other port the page could fetch
            from, so the attach must fail fast with that cause.
            Safe to call more than once; stops a running server first.
            """
            old = getattr(self, "_file_server", None)
            if old is not None:
                try:
                    old.stop()
                except Exception:
                    pass
                self._file_server = None
            try:
                server = LoopbackFileServer(CACHE_DIR)
                server.start()
            except Exception as e:  # noqa: BLE001 - log + report, never crash
                log_event(
                    "loopback server FAILED to start "
                    f"(http://localhost:3103): {e!r} — direct attach unavailable"
                )
                self._file_server = None
                return False
            self._file_server = server
            log_event(
                f"loopback server started on {server.base_url} "
                f"(serving {CACHE_DIR})"
            )
            return True

        # ------------------------------------------------------------ navigation
        def open_facebook(self) -> None:
            # v1.4.13: no-op on a shut-down browser instead of crashing
            # on self.view == None (same dead-window crash as upload_part).
            if self.view is None:
                return
            self.view.load(QUrl(FACEBOOK_HOME_URL))

        def open_pages_bookmark(self) -> None:
            if self.view is None:
                return
            self.view.load(QUrl(FACEBOOK_PAGES_BOOKMARK_URL))

        def _run_js(self, code: str, callback) -> None:
            # v1.4.13: on a shut-down browser, answer with None so the
            # pollers treat it as "not found" and fail gracefully via
            # their timeout path, instead of raising AttributeError.
            view = self.view
            page = view.page() if view is not None else None
            if page is None:
                try:
                    callback(None)
                except Exception:
                    pass
                return
            page.runJavaScript(code, callback)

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

            v1.4.7 — watchdog: if a JS callback is ever lost (page
            reload, renderer stall while a big file uploads), the tick
            chain stops silently and nothing ever calls on_ok/on_fail
            — the worker then waited out its whole timeout with no
            error at all. The watchdog guarantees on_fail runs at the
            deadline even when no tick ever completes.
            """
            deadline = time.monotonic() + timeout_s
            finished = {"done": False}

            def watchdog():
                if not finished["done"] and not self._shutdown:
                    finished["done"] = True
                    on_fail()

            QTimer.singleShot(int(timeout_s * 1000) + 1000, watchdog)

            def tick():
                if self._shutdown:
                    return

                def done(result):
                    if self._shutdown or finished["done"]:
                        return
                    try:
                        if expect(result):
                            finished["done"] = True
                            on_ok(result)
                            return
                    except Exception:
                        pass
                    if time.monotonic() >= deadline:
                        finished["done"] = True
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
            self._fetch_tried = False  # v1.4.11: direct attach tried yet
            # v1.4.16: the one server-restart + fetch retry allowed
            # after a definitive fetch failure (see _on_fetch_failed).
            self._fetch_retried = False
            # v1.4.13: the browser window may have been closed (shutdown
            # tore the view/page down). Fail fast with a clear message
            # instead of crashing on self.page — the caller recreates
            # the browser on the next attempt.
            if self.page is None or self.view is None:
                self.upload_finished.emit(
                    False, "Facebook browser was closed — reopening it and retrying"
                )
                self._upload = None
                return
            self.page.chooser_calls = 0
            self.page.last_chosen = None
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

        def _on_chooser_called(self, path: str) -> None:
            """Log proof the file chooser really ran (v1.4.4).

            The old code logged "file attached via chooser" before
            anything was verified — the owner then saw that line
            followed by "Video file was not attached". This line is
            emitted only when Chromium actually asks for the file.
            """
            self.upload_step.emit(
                "choose_file", f"File chooser answered: {Path(path).name}"
            )

        def _on_composer_open(self) -> None:
            # Honest log: the composer is open and we are WAITING for
            # the file to attach — nothing is attached yet. (The old
            # line claimed "file attached via chooser" here, before
            # any verification, which contradicted the failure that
            # followed it.)
            self.upload_step.emit(
                "choose_file", "Composer open — waiting for file to attach"
            )
            # v1.4.11 — direct attach FIRST (no file dialog): the
            # chooser path is only the fallback when this fails.
            self._try_fetch_attach()

        def _fetch_url_for(self, path: str) -> str | None:
            """Loopback URL for a part file, or None when unavailable."""
            server = getattr(self, "_file_server", None)
            if server is None:
                return None
            try:
                return server.url_for(path)
            except Exception:
                return None

        def _try_fetch_attach(self) -> None:
            """Attach the part file by fetching it from the loopback server.

            v1.4.11 — Chromium refuses the file chooser from
            programmatic clicks, so the file is fetched by the page
            itself and assigned to the composer dialog's file input
            with a DataTransfer. v1.4.16: when the server cannot serve
            the file (not started, or the file is outside the cache
            dir), fail FAST with the cause named — the file chooser
            can never open without a real user click, so waiting on
            it only burns ~2 min per part.
            """
            self._fetch_tried = True
            part = self._upload["part"]
            url = self._fetch_url_for(part["file"])
            if not url:
                self.upload_step.emit(
                    "choose_file",
                    "Direct attach unavailable — loopback server is down"
                    " — failing fast (no file chooser will open)",
                )
                self._fail_attach(fetch_error="loopback server unavailable")
                return
            js = _SET_FILE_VIA_FETCH_JS % (
                json.dumps(url),
                json.dumps(Path(part["file"]).name),
            )
            self.upload_step.emit(
                "choose_file", "Attaching video directly (no file dialog)…"
            )
            self._run_js(js, lambda _r: None)
            self._poll_attach(timeout_s=self.attach_fetch_wait_s, fetch_mode=True)

        def _poll_attach(self, timeout_s: float, fetch_mode: bool = False) -> None:
            """Poll the attach diagnostic until verified or timeout.

            Verified = a file input still holds the file, OR the
            chooser was answered and a video preview appeared (the
            input may have been unmounted after the file was read).

            fetch_mode (v1.4.11): the poll also watches the direct
            attach's own result — a definitive fetch failure ends
            the wait early instead of sitting out the whole timeout.
            v1.4.16: that failure goes to _on_fetch_failed (one
            server restart + one fetch retry, then fail fast) — never
            to chooser rounds. A timeout gets one final verification
            check (_on_attach_timeout) so a file that DID attach is
            never reported as failed.
            """
            code = _FETCH_ATTACH_DIAG_JS if fetch_mode else _ATTACH_DIAG_JS

            def expect(result):
                diag = attach_diag_from_js(result)
                if attach_verified(diag, self.page.chooser_calls):
                    return True
                if fetch_mode:
                    fr = fetch_attach_result_from_js(result)
                    return isinstance(fr, dict) and fr.get("ok") is False
                return False

            def on_ok(result):
                diag = attach_diag_from_js(result)
                if attach_verified(diag, self.page.chooser_calls):
                    self._on_file_attached()
                    return
                # Fetch mode, definitive fetch failure — restart the
                # server once and retry the fetch once, else fail
                # fast (see _on_fetch_failed).
                fr = fetch_attach_result_from_js(result) or {}
                self._on_fetch_failed(fr.get("error") or "unknown error")

            self._poll_js(
                code,
                expect,
                on_ok,
                lambda: self._on_attach_timeout(),
                timeout_s=timeout_s,
            )

        def _on_fetch_failed(self, error: str) -> None:
            """A definitive fetch failure: one recovery attempt, then
            fail the part fast — never the old chooser rounds.

            v1.4.16: if the loopback server is down, restart it and
            retry the fetch exactly once. If the server is up (the
            fetch failed for another reason — e.g. the page blocked
            it), or the restart itself failed, or a retry already
            happened, fail at once with the fetch error named: a
            failed attach costs seconds, not ~2 min of futile
            trigger clicks per part.
            """
            server = getattr(self, "_file_server", None)
            if server is None and not self._fetch_retried:
                self._fetch_retried = True
                if self._restart_file_server():
                    self.upload_step.emit(
                        "choose_file",
                        "Direct attach failed — loopback server was down,"
                        " restarted it, retrying the fetch once…",
                    )
                    self._try_fetch_attach()
                    return
            self.upload_step.emit(
                "choose_file",
                f"Direct attach failed ({error}) — failing fast,"
                " no file chooser will open",
            )
            self._fail_attach(fetch_error=error)

        def _on_attach_timeout(self) -> None:
            """Attach poll timed out with no definitive result.

            One final diagnostic check so a file that DID attach is
            never reported as failed — then fail fast with whatever
            the diagnostic says. No chooser rounds (v1.4.16).
            """

            def done(result):
                diag = attach_diag_from_js(result)
                if attach_verified(diag, self.page.chooser_calls):
                    self._on_file_attached()
                    return
                fr = fetch_attach_result_from_js(result) or {}
                self._fail_attach(fetch_error=fr.get("error"))

            self._run_js(_FETCH_ATTACH_DIAG_JS, done)

        def _fail_attach(self, fetch_error: str | None = None) -> None:
            """Fail with a diagnostic, not a bare 'not attached'.

            ``fetch_error`` (v1.4.16) is the direct-attach failure
            when the fetch itself is the cause — it is named in the
            message so the next log says WHY, not just THAT, the
            file never attached.
            """

            def done(result):
                diag = attach_diag_from_js(result)
                try:
                    url = self.view.url().toString()
                except Exception:
                    url = ""
                self._fail(
                    attach_failure_detail(
                        diag, self.page.chooser_calls, url, fetch_error
                    )
                )

            self._run_js(_ATTACH_DIAG_JS, done)

        def _on_file_attached(self) -> None:
            # Verified now: disarm the auto-answer so no later chooser
            # in this session silently gets this part's file.
            self.page.clear_pending_file()
            self.upload_step.emit("choose_file", "Video file attached")
            # v1.4.7 — heartbeat while Facebook uploads/processes the
            # video: the worker's stall timer treats every step as
            # proof the browser is alive, so a slow upload is never
            # mistaken for a stuck composer.
            self._encode_waiting = True
            self._encode_wait_started = time.monotonic()
            self._encode_heartbeat()
            self._poll_js(
                _ENCODE_READY_JS,
                lambda r: bool(r),
                lambda _r: self._fill_details(),
                lambda: self._fill_details(),  # proceed anyway; text may not appear
                timeout_s=UPLOAD_ENCODE_WAIT_S,
            )

        def _encode_heartbeat(self) -> None:
            """One heartbeat per minute while waiting for encode-ready."""
            if not getattr(self, "_encode_waiting", False):
                return
            if self._upload is None or self._shutdown:
                return
            elapsed = int(time.monotonic() - self._encode_wait_started)
            self.upload_step.emit(
                "wait_encode",
                f"Facebook still uploading/processing the video… {elapsed}s elapsed",
            )
            QTimer.singleShot(60_000, self._encode_heartbeat)

        def _fill_details(self) -> None:
            self._encode_waiting = False
            part = self._upload["part"]
            title = composer_title(part)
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
            self.page.clear_pending_file()
            self.upload_step.emit("publish", f"Part {part['no']} published/scheduled")
            self.upload_finished.emit(True, None)
            self._upload = None

        def _fail(self, error: str) -> None:
            # Disarm the auto-answer: a later, unrelated chooser must
            # never silently receive this part's file.
            self._encode_waiting = False
            try:
                self.page.clear_pending_file()
            except Exception:
                pass
            if self._upload:
                self.upload_step.emit("failed", error)
            self.upload_finished.emit(False, error)
            self._upload = None

        # ------------------------------------------------------------ playlists (v1.4.15)
        # One playlist per video, via Meta Business Suite in this same
        # browser (no Graph API). Flow: business.facebook.com →
        # select Page → Content → Playlists → Create playlist (title =
        # the video title), then each published part is added to it.
        # Every step is a text-based poll like the composer hunt, and
        # EVERY failure ends the op with a finished signal (False /
        # None) — never an exception, never a stuck queue.
        def create_playlist(self, page: dict, job_id: str, title: str) -> None:
            """Queue a playlist creation for a job (fail-soft)."""
            op = {"kind": "create", "page": page or {}, "job_id": job_id, "title": title}
            if self.view is None or self._shutdown:
                self.playlist_create_finished.emit(job_id, None, None)
                return
            self._playlist_queue.append(op)
            self._playlist_next()

        def add_video_to_playlist(
            self, page: dict, job_id: str, playlist_id: str, part_no: int,
            video_title: str, video_url: str | None = None,
            playlist_url: str | None = None, playlist_title: str | None = None,
        ) -> None:
            """Queue adding one published part to the job's playlist."""
            op = {
                "kind": "add", "page": page or {}, "job_id": job_id,
                "playlist_id": playlist_id, "part_no": part_no,
                "video_title": video_title, "video_url": video_url,
                "playlist_url": playlist_url, "playlist_title": playlist_title,
            }
            if self.view is None or self._shutdown:
                self.playlist_add_finished.emit(job_id, part_no, False)
                return
            self._playlist_queue.append(op)
            self._playlist_next()

        def _playlist_next(self) -> None:
            """Start the next queued playlist op (one at a time, in order)."""
            if self._playlist_busy or self._shutdown:
                return
            if not self._playlist_queue:
                self._playlist_op = None
                return
            self._playlist_busy = True
            self._playlist_op = self._playlist_queue.pop(0)
            try:
                if self._playlist_op["kind"] == "create":
                    self._pl_create_start()
                else:
                    self._pl_add_start()
            except Exception as exc:
                self._playlist_fail(f"playlist step failed: {exc}")

        def _playlist_fail(self, reason: str) -> None:
            """End the current op as failed and advance the queue."""
            op = self._playlist_op
            self._playlist_op = None
            self._playlist_busy = False
            if op is None:
                return
            self.playlist_step.emit("playlist_failed", reason)
            if op["kind"] == "create":
                self.playlist_create_finished.emit(op["job_id"], None, None)
            else:
                self.playlist_add_finished.emit(op["job_id"], op["part_no"], False)
            self._playlist_next()

        def _playlist_done_create(self, playlist_id, playlist_url) -> None:
            op = self._playlist_op
            self._playlist_op = None
            self._playlist_busy = False
            if op is None:
                return
            self.playlist_step.emit("playlist_created", f"Playlist created: {op['title']}")
            self.playlist_create_finished.emit(op["job_id"], playlist_id, playlist_url)
            self._playlist_next()

        def _playlist_done_add(self) -> None:
            op = self._playlist_op
            self._playlist_op = None
            self._playlist_busy = False
            if op is None:
                return
            self.playlist_step.emit(
                "playlist_add", f"Part {op['part_no']} added to playlist"
            )
            self.playlist_add_finished.emit(op["job_id"], op["part_no"], True)
            self._playlist_next()

        # -- create chain --
        def _pl_create_start(self) -> None:
            op = self._playlist_op
            self.playlist_step.emit("create_playlist", f"Creating playlist: {op['title']}")
            self.view.load(QUrl(BUSINESS_SUITE_HOME_URL))
            self._poll_js(
                PL_ENSURE_PAGE_JS % json.dumps((op["page"] or {}).get("name") or ""),
                lambda r: r in ("ok", "switched"),
                lambda _r: self._pl_create_after_page(),
                lambda: self._pl_create_after_page(warned=True),
                timeout_s=PLAYLIST_STEP_TIMEOUT_S,
            )

        def _pl_create_after_page(self, warned: bool = False) -> None:
            if warned:
                self.playlist_step.emit(
                    "create_playlist",
                    "Could not confirm the Page in Business Suite — continuing anyway",
                )
            self._poll_js(
                PL_CLICK_BY_TEXT_JS % json.dumps(list(CONTENT_NAV_PATTERNS)),
                lambda r: bool(r),
                lambda _r: self._pl_create_playlists_tab(),
                lambda: self._playlist_fail("Business Suite Content section not found"),
                timeout_s=PLAYLIST_STEP_TIMEOUT_S,
            )

        def _pl_create_playlists_tab(self) -> None:
            self._poll_js(
                PL_CLICK_BY_TEXT_JS % json.dumps(list(PLAYLISTS_NAV_PATTERNS)),
                lambda r: bool(r),
                lambda _r: self._pl_create_button(),
                lambda: self._playlist_fail("Business Suite Playlists section not found"),
                timeout_s=PLAYLIST_STEP_TIMEOUT_S,
            )

        def _pl_create_button(self) -> None:
            self._poll_js(
                PL_CLICK_BY_TEXT_JS % json.dumps(list(CREATE_PLAYLIST_PATTERNS)),
                lambda r: bool(r),
                lambda _r: self._pl_create_dialog(),
                lambda: self._playlist_fail("Create playlist button not found"),
                timeout_s=PLAYLIST_STEP_TIMEOUT_S,
            )

        def _pl_create_dialog(self) -> None:
            self._poll_js(
                PL_DIALOG_INPUT_COUNT_JS,
                lambda r: isinstance(r, int) and r > 0,
                lambda _r: self._pl_create_fill(),
                lambda: self._playlist_fail("Create playlist dialog never opened"),
                timeout_s=PLAYLIST_STEP_TIMEOUT_S,
            )

        def _pl_create_fill(self) -> None:
            op = self._playlist_op
            js = PL_FILL_TITLE_AND_CREATE_JS % json.dumps(op["title"])

            def done(n):
                if not n:
                    self._playlist_fail("Could not fill the playlist title")
                    return
                self._poll_js(
                    PL_CREATE_STATE_JS,
                    lambda r: self._pl_create_ready(r),
                    lambda _r: self._pl_create_success(),
                    lambda: self._playlist_fail("Playlist creation did not confirm"),
                    timeout_s=PLAYLIST_STEP_TIMEOUT_S,
                )

            self._run_js(js, done)

        def _pl_create_ready(self, result) -> bool:
            try:
                state = json.loads(result or "{}")
            except Exception:
                return False
            if state.get("created"):
                return True
            url = state.get("url") or ""
            return bool(extract_playlist_id(url)) and "playlist" in url.lower()

        def _pl_create_success(self) -> None:
            op = self._playlist_op
            try:
                url = self.view.url().toString()
            except Exception:
                url = ""
            pid = extract_playlist_id(url)
            if pid and "playlist" in url.lower():
                self._playlist_done_create(pid, url)
            elif pid:
                self._playlist_done_create(pid, None)
            else:
                # Created, but the id is not readable from the URL —
                # the playlist is still findable by title in the
                # Playlists list, so store a title key instead.
                self._playlist_done_create(f"title:{op['title']}", None)

        # -- add chain --
        def _pl_add_start(self) -> None:
            op = self._playlist_op
            self.playlist_step.emit(
                "add_to_playlist", f"Adding Part {op['part_no']} to playlist"
            )
            if op.get("playlist_url"):
                self.view.load(QUrl(op["playlist_url"]))
                self._pl_add_button()
                return
            # No direct URL (id came from a title key, or the URL was
            # never readable): go through the Playlists list and open
            # the playlist by its title.
            self.view.load(QUrl(BUSINESS_SUITE_HOME_URL))
            self._poll_js(
                PL_ENSURE_PAGE_JS % json.dumps((op["page"] or {}).get("name") or ""),
                lambda r: r in ("ok", "switched"),
                lambda _r: self._pl_add_nav(),
                lambda: self._pl_add_nav(),
                timeout_s=PLAYLIST_STEP_TIMEOUT_S,
            )

        def _pl_add_nav(self) -> None:
            self._poll_js(
                PL_CLICK_BY_TEXT_JS % json.dumps(list(CONTENT_NAV_PATTERNS)),
                lambda r: bool(r),
                lambda _r: self._pl_add_playlists_tab(),
                lambda: self._playlist_fail("Business Suite Content section not found"),
                timeout_s=PLAYLIST_STEP_TIMEOUT_S,
            )

        def _pl_add_playlists_tab(self) -> None:
            self._poll_js(
                PL_CLICK_BY_TEXT_JS % json.dumps(list(PLAYLISTS_NAV_PATTERNS)),
                lambda r: bool(r),
                lambda _r: self._pl_add_open_by_title(),
                lambda: self._playlist_fail("Business Suite Playlists section not found"),
                timeout_s=PLAYLIST_STEP_TIMEOUT_S,
            )

        def _pl_add_open_by_title(self) -> None:
            op = self._playlist_op
            title = (op.get("playlist_title") or "").strip()
            if not title:
                self._playlist_fail("No playlist title to find it by")
                return
            self._poll_js(
                PL_CLICK_BY_TEXT_JS % json.dumps([re.escape(title)]),
                lambda r: bool(r),
                lambda _r: self._pl_add_button(),
                lambda: self._playlist_fail("Playlist not found in the Playlists list"),
                timeout_s=PLAYLIST_STEP_TIMEOUT_S,
            )

        def _pl_add_button(self) -> None:
            self._poll_js(
                PL_CLICK_BY_TEXT_JS % json.dumps(list(ADD_VIDEOS_PATTERNS)),
                lambda r: bool(r),
                lambda _r: self._pl_add_dialog(),
                lambda: self._playlist_fail("Add videos button not found"),
                timeout_s=PLAYLIST_STEP_TIMEOUT_S,
            )

        def _pl_add_dialog(self) -> None:
            self._poll_js(
                PL_DIALOG_OPEN_JS,
                lambda r: bool(r),
                lambda _r: self._pl_add_search(),
                lambda: self._playlist_fail("Add videos dialog never opened"),
                timeout_s=PLAYLIST_STEP_TIMEOUT_S,
            )

        def _pl_add_search(self) -> None:
            op = self._playlist_op
            # Prefer the published URL (exact), fall back to the part title.
            query = (op.get("video_url") or "").strip() or (op.get("video_title") or "")[:40]
            if not query:
                self._playlist_fail("Nothing to search for — no video URL or title")
                return
            js = PL_FILL_SEARCH_JS % json.dumps(query)

            def done(n):
                if not n:
                    # No search box: the dialog may already list the
                    # videos — try picking by title straight away.
                    self._pl_add_pick()
                    return
                self._pl_add_pick()

            self._run_js(js, done)

        def _pl_add_pick(self) -> None:
            op = self._playlist_op
            title = (op.get("video_title") or "")[:40]
            if not title:
                self._playlist_fail("No video title to pick from the list")
                return
            self._poll_js(
                PL_PICK_VIDEO_JS % json.dumps(title),
                lambda r: r == 1,
                lambda _r: self._pl_add_confirm(),
                lambda: self._playlist_fail("Video not found in the add-videos list"),
                timeout_s=PLAYLIST_STEP_TIMEOUT_S,
            )

        def _pl_add_confirm(self) -> None:
            self._poll_js(
                PL_CLICK_BY_TEXT_JS % json.dumps(list(ADD_CONFIRM_PATTERNS)),
                lambda r: bool(r),
                lambda _r: self._pl_add_wait_done(),
                lambda: self._playlist_fail("Add confirmation button not found"),
                timeout_s=PLAYLIST_STEP_TIMEOUT_S,
            )

        def _pl_add_wait_done(self) -> None:
            self._poll_js(
                PL_ADD_STATE_JS,
                lambda r: self._pl_add_is_done(r),
                lambda _r: self._playlist_done_add(),
                lambda: self._playlist_fail("Adding the video did not confirm"),
                timeout_s=PLAYLIST_STEP_TIMEOUT_S,
            )

        def _pl_add_is_done(self, result) -> bool:
            try:
                state = json.loads(result or "{}")
            except Exception:
                return False
            return bool(state.get("added")) or not state.get("dialog_open", True)
