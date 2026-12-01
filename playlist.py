"""Facebook Page video playlists, driven through the built-in browser.

Owner's request (v1.4.15): when the app posts a video's parts, all
parts of one video go into ONE playlist — one playlist per video.

Facts (established by web search, 2026-12-01):
* Facebook Pages DO have video playlists, managed in Meta Business
  Suite → Content → Playlists → Create playlist (title + description
  + cover, then select already-published videos to add). Playlists
  are Page-only and need Admin/Editor access.
* The Reels composer has a playlist picker while uploading, but that
  does NOT apply here: the app's parts are 10-minute feed videos
  uploaded via the desktop composer, so the playlist is managed
  through the Business Suite playlist flow, AFTER parts publish.

Rules for this module:
* NO Graph API, no tokens, no permissions — everything goes through
  the same built-in Qt WebEngine browser the uploads use (the
  Facebook login session already lives there).
* Navigation follows the documented Business Suite flow:
  business.facebook.com → select Page → Content → Playlists →
  Create playlist. Selectors are text-based and tolerant (Facebook
  renames labels): no exact URL is assumed that was not verified
  from the documented flow — the playlist URL/id are READ from the
  live page after creation, never constructed from a guessed pattern.
* FAIL-SOFT is the whole point: every playlist step can fail (wrong
  Page in Business Suite, renamed button, slow React render) and the
  failure must NEVER fail a part or a job. The browser methods in
  uploader.py report playlist outcomes via signals; the engine treats
  them as advisory only.
"""

from __future__ import annotations

import re
from urllib.parse import parse_qs, urlparse

# Business Suite home — the documented entry point. Every later step
# is a text-based click from here (select Page → Content → Playlists),
# never a guessed deep link.
BUSINESS_SUITE_HOME_URL = "https://business.facebook.com/"

# Per-step poll budget, same as the composer steps (uploader.py):
# Business Suite renders with React, often later than loadFinished.
PLAYLIST_STEP_TIMEOUT_S = 30

# Playlist titles are the video title, trimmed; the cap is defensive
# (Business Suite rejects absurdly long titles) — not a documented
# limit, just a guard against a hand-edited state file.
PLAYLIST_TITLE_MAX_LEN = 200


def playlist_title_for_job(video_title: str) -> str:
    """The playlist title for a job: the video's own title.

    Empty/blank titles fall back to "Video Parts" so the create
    dialog always has something to fill in.
    """
    title = " ".join((video_title or "").split())
    if not title:
        return "Video Parts"
    return title[:PLAYLIST_TITLE_MAX_LEN]


def extract_playlist_id(url: str) -> str | None:
    """Pull a playlist id out of a live Business Suite playlist URL.

    Only patterns actually seen on the page are recognised: a numeric
    id as the last path segment (``.../playlists/123456``), or a
    ``playlist_id`` / ``playlistId`` query parameter. Anything else
    returns None — callers fall back to finding the playlist by its
    title in the Playlists list instead of guessing an id.
    """
    url = (url or "").strip()
    if not url:
        return None
    try:
        parsed = urlparse(url)
    except Exception:
        return None
    for key in ("playlist_id", "playlistId"):
        vals = parse_qs(parsed.query or "").get(key) or []
        if vals and vals[0]:
            return vals[0]
    segments = [s for s in (parsed.path or "").split("/") if s]
    if segments and segments[-1].isdigit():
        return segments[-1]
    return None


# ------------------------------------------------------------------ JS
# Same style as uploader.py: sync IIFEs returning JSON strings (the
# page's runJavaScript does not await promises), text-based matching
# first, language-independent selectors where they exist. Every
# snippet returns "" / 0 / falsy when nothing matched — never throws.

# Click the first clickable element whose aria-label + text matches
# one of the given regexes (tried in order). Returns the matched
# pattern, or "" when nothing matched.
PL_CLICK_BY_TEXT_JS = """
((patterns) => {
  const isClickable = (el) => {
    if (!el) return false;
    const tag = (el.tagName || '').toUpperCase();
    if (tag === 'BUTTON' || tag === 'A' || tag === 'INPUT') return true;
    const role = (el.getAttribute('role') || '');
    return ['button', 'link', 'tab', 'menuitem'].includes(role);
  };
  const els = document.querySelectorAll(
    'button, a, [role="button"], [role="link"], [role="tab"], [role="menuitem"]');
  for (const pat of patterns) {
    let re;
    try { re = new RegExp(pat, 'i'); } catch (e) { continue; }
    for (const el of els) {
      if (!isClickable(el)) continue;
      // Test the pattern against the element's own text AND against
      // aria-label + text: an exact pattern like ^Add$ must still
      // match a button whose aria-label says something else.
      const text = (el.textContent || '').trim();
      const label = ((el.getAttribute('aria-label') || '') + ' ' + text).trim();
      if ((label && re.test(label)) || (text && re.test(text))) {
        el.click();
        return pat;
      }
    }
  }
  return '';
})(%s)
"""

# Business Suite Page check/switch: "ok" when the selected Page's
# name is visible on the page (header / switcher), "switched" when
# the switcher menu was opened and the Page name clicked, "" when
# neither worked. Best-effort only — the caller warns and proceeds
# when this never returns "ok" (failing the whole playlist over an
# unreadable switcher would be worse than trying).
PL_ENSURE_PAGE_JS = """
((pageName) => {
  const esc = (s) => s.replace(/[.*+?^${}()|[\\]\\\\]/g, '\\\\$&');
  const nameRe = new RegExp(esc(pageName), 'i');
  const bodyTxt = document.body.innerText || '';
  if (nameRe.test(bodyTxt)) return 'ok';
  // Open the Page switcher (top-left button showing the current
  // business/Page name) and pick our Page from its menu.
  const clickByText = (re) => {
    const els = document.querySelectorAll('button, a, [role="button"], [role="menuitem"]');
    for (const el of els) {
      const label = ((el.getAttribute('aria-label') || '') + ' ' + (el.textContent || '')).trim();
      if (label && re.test(label)) { el.click(); return true; }
    }
    return false;
  };
  if (!window.__pl_switcher_open) {
    if (clickByText(/switch|change business|select a page/i)) {
      window.__pl_switcher_open = true;
      return '';
    }
    return '';
  }
  if (clickByText(nameRe)) return 'switched';
  return '';
})(%s)
"""

# How many text inputs does the open dialog hold (0 = no dialog yet).
PL_DIALOG_INPUT_COUNT_JS = """
(() => {
  const dialog = document.querySelector('[role="dialog"], [aria-modal="true"]');
  if (!dialog) return 0;
  return dialog.querySelectorAll('input[type="text"], input:not([type]), textarea').length;
})()
"""

# Fill the create-playlist dialog's title field, then click its
# Create/Save button. Returns 2 when title + button were done,
# 1 when only the title was set, 0 when no input was found.
PL_FILL_TITLE_AND_CREATE_JS = """
((title) => {
  const dialog = document.querySelector('[role="dialog"], [aria-modal="true"]');
  const scope = dialog || document;
  const inp = scope.querySelector('input[type="text"], input:not([type])');
  if (!inp) return 0;
  inp.focus();
  document.execCommand('selectAll', false, null);
  document.execCommand('insertText', false, title);
  const btns = [...scope.querySelectorAll('[role="button"], button')];
  for (const b of btns) {
    const label = ((b.getAttribute('aria-label') || '') + ' ' + (b.textContent || '')).trim();
    if (/create playlist/i.test(label) || /^(create|save|done)$/i.test(label)) {
      b.click();
      return 2;
    }
  }
  return 1;
})(%s)
"""

# State of the page after asking Business Suite to create the
# playlist: whether a "created" confirmation is visible, and the
# current URL (the playlist detail URL carries the id).
PL_CREATE_STATE_JS = """
(() => {
  const txt = document.body.innerText || '';
  return JSON.stringify({
    created: /playlist created|playlist saved/i.test(txt),
    url: location.href
  });
})()
"""

# Is any dialog open on the page (the add-videos picker, etc.)?
PL_DIALOG_OPEN_JS = """
(() => {
  return document.querySelector('[role="dialog"], [aria-modal="true"]') ? '1' : '';
})()
"""

# Fill the add-videos dialog's search box with the query (video
# title or URL fragment). Returns 1 when a search input was found.
PL_FILL_SEARCH_JS = """
((query) => {
  const dialog = document.querySelector('[role="dialog"], [aria-modal="true"]');
  const scope = dialog || document;
  const inp = scope.querySelector(
    'input[placeholder*="earch" i], input[aria-label*="earch" i], input[type="search"], input[type="text"]');
  if (!inp) return 0;
  inp.focus();
  document.execCommand('selectAll', false, null);
  document.execCommand('insertText', false, query);
  inp.dispatchEvent(new Event('input', {bubbles: true}));
  return 1;
})(%s)
"""

# Click the video row whose text contains the query (first 40 chars
# of the part title — enough to identify it, short enough to survive
# Facebook truncating long titles in the list). Returns 1 on click.
PL_PICK_VIDEO_JS = """
((query) => {
  const esc = (s) => s.replace(/[.*+?^${}()|[\\]\\\\]/g, '\\\\$&');
  let re;
  try { re = new RegExp(esc(query), 'i'); } catch (e) { return 0; }
  const dialog = document.querySelector('[role="dialog"], [aria-modal="true"]');
  const scope = dialog || document;
  const rows = scope.querySelectorAll(
    '[role="checkbox"], [role="row"], [role="option"], label, [role="button"]');
  for (const row of rows) {
    const label = ((row.getAttribute('aria-label') || '') + ' ' + (row.textContent || '')).trim();
    if (label && re.test(label)) { row.click(); return 1; }
  }
  return 0;
})(%s)
"""

# State of the page after adding: dialog gone, or an "added"
# confirmation visible.
PL_ADD_STATE_JS = """
(() => {
  const dialog = document.querySelector('[role="dialog"], [aria-modal="true"]');
  const txt = document.body.innerText || '';
  return JSON.stringify({
    dialog_open: !!dialog,
    added: /added to playlist|video added/i.test(txt)
  });
})()
"""

# Text patterns for the navigation clicks, in order of preference.
# Word-boundary patterns first so "Content" does not match a random
# "Contents" label somewhere else on the page.
CONTENT_NAV_PATTERNS = (r"\bContent\b", r"All content")
PLAYLISTS_NAV_PATTERNS = (r"\bPlaylists\b", r"Video playlists")
CREATE_PLAYLIST_PATTERNS = (r"Create playlist", r"New playlist")
ADD_VIDEOS_PATTERNS = (r"Add videos?", r"^Add$")
ADD_CONFIRM_PATTERNS = (r"^Add$", r"^Save$", r"^Done$")
