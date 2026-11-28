"""Facebook helpers — Page extraction + login detection (pure, no Qt)."""

from uploader import (
    composer_url,
    detect_login_state,
    extract_page_links,
    parse_pages_from_html,
)


def test_extract_page_links_dedupes():
    links = [
        {"href": "https://www.facebook.com/farukdreamshot/", "text": "Faruk Dreamshot"},
        {"href": "https://www.facebook.com/farukdreamshot/", "text": "Faruk Dreamshot"},
        {"href": "https://www.facebook.com/pages/My-Page/123456789/", "text": "My Page"},
        {"href": "https://www.facebook.com/home/", "text": "Home"},
        {"href": "https://www.google.com/", "text": "Google"},
        {"href": "https://www.facebook.com/settings/", "text": ""},
    ]
    pages = extract_page_links(links)
    assert len(pages) == 2
    names = [p["name"] for p in pages]
    assert "Faruk Dreamshot" in names
    assert "My Page" in names
    by_name = {p["name"]: p for p in pages}
    assert by_name["My Page"]["id"] == "123456789"


def test_parse_pages_from_html():
    html = """
    <html><body>
      <a href="/farukdreamshot/">Faruk Dreamshot</a>
      <a href="/pages/Second-Page/98765/">Second Page</a>
      <a href="/login/">Log in</a>
    </body></html>
    """
    pages = parse_pages_from_html(html)
    assert [p["name"] for p in pages] == ["Faruk Dreamshot", "Second Page"]


def test_detect_login_state():
    assert detect_login_state('<form id="login_form">') is False
    assert detect_login_state('{"USER_ID": "123"}') is True
    assert detect_login_state("<html><body>hello</body></html>") is None


def test_composer_url():
    assert composer_url("farukdreamshot") == "https://www.facebook.com/farukdreamshot/videos/"
