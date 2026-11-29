"""Page URL parsing — profile.php?id=, query strings, /pages/ forms.

v1.3: modern Facebook serves Pages as profile.php?id=... links, which
the old slug-only regex missed entirely, so "List my Pages" found
nothing on the owner's laptop.
"""

from uploader import extract_page_links, page_from_url, parse_pages_from_html


def test_profile_php_full_url():
    page = page_from_url(
        "https://www.facebook.com/profile.php?id=100044123456789",
        "Faruk Dreamshot",
    )
    assert page == {
        "id": "100044123456789",
        "name": "Faruk Dreamshot",
        "url": "https://www.facebook.com/profile.php?id=100044123456789/",
    }


def test_profile_php_relative_and_extra_query():
    page = page_from_url("/profile.php?id=555&ref=bookmarks", "My Page")
    assert page["id"] == "555"
    assert page["url"] == "https://www.facebook.com/profile.php?id=555/"


def test_profile_php_without_id_is_rejected():
    assert page_from_url("https://www.facebook.com/profile.php", "X") is None
    assert page_from_url("https://www.facebook.com/profile.php?ref=x", "X") is None


def test_profile_php_non_numeric_id_is_rejected():
    assert page_from_url("/profile.php?id=abc", "X") is None


def test_slug_with_query_string():
    page = page_from_url(
        "https://www.facebook.com/farukdreamshot/?ref=bookmarks", "Faruk Dreamshot"
    )
    assert page["id"] == "farukdreamshot"
    assert page["url"] == "https://www.facebook.com/farukdreamshot/"


def test_pages_name_id_form():
    page = page_from_url("https://www.facebook.com/pages/My-Page/123456789/", "My Page")
    assert page["id"] == "123456789"
    assert page["name"] == "My Page"


def test_name_falls_back_to_id_or_slug():
    assert page_from_url("/profile.php?id=777")["name"] == "777"
    assert page_from_url("/somepage/")["name"] == "somepage"


def test_non_facebook_and_chrome_urls_rejected():
    assert page_from_url("https://www.google.com/farukdreamshot/") is None
    assert page_from_url("https://www.facebook.com/home/") is None
    assert page_from_url("https://www.facebook.com/login/") is None
    assert page_from_url("") is None
    assert page_from_url("not a url") is None


def test_extract_page_links_accepts_profile_php():
    links = [
        {"href": "https://www.facebook.com/profile.php?id=1001", "text": "Page One"},
        {"href": "https://www.facebook.com/profile.php?id=1001", "text": "Page One"},
        {"href": "https://www.facebook.com/slugpage/", "text": "Slug Page"},
        {"href": "https://www.facebook.com/profile.php", "text": "No id"},
    ]
    pages = extract_page_links(links)
    assert [p["id"] for p in pages] == ["1001", "slugpage"]
    by_id = {p["id"]: p for p in pages}
    assert by_id["1001"]["name"] == "Page One"


def test_parse_pages_from_html_with_profile_php():
    html = """
    <html><body>
      <a href="/profile.php?id=4242">Dream Page</a>
      <a href="/farukdreamshot/">Faruk Dreamshot</a>
    </body></html>
    """
    pages = parse_pages_from_html(html)
    assert [p["name"] for p in pages] == ["Dream Page", "Faruk Dreamshot"]
    assert pages[0]["id"] == "4242"
