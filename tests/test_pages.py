"""Spec 006, R4: the article inside a page."""

from datetime import date

from disaster_tracker.pages import MIN_TEXT, article_text, page_text

PARAGRAPHS = [
    "Guwahati, Dec 4: Floods caused by the Jiadhal river have killed six people in Dhemaji district, officials said "
    "on Thursday, as the water level kept rising after three days of heavy rain in Arunachal Pradesh.",
    "The district administration said 12,000 people had moved to 41 relief camps, and that the State Disaster "
    "Response Force had rescued families stranded on rooftops in villages near the river.",
    "In neighbouring Lakhimpur district, no deaths have been reported, but around 500 houses were damaged when an "
    "embankment gave way near the town on Wednesday night, the deputy commissioner told reporters.",
]

PAGE = f"""<!DOCTYPE html><html lang="en"><head>
<title>Six dead as Jiadhal floods Dhemaji | The Example Tribune</title>
<meta property="og:title" content="Six dead as Jiadhal floods Dhemaji">
<meta property="og:site_name" content="The Example Tribune">
<meta property="article:published_time" content="2026-12-04T09:30:00+05:30">
</head><body>
<header><nav><a href="/">Home</a> <a href="/assam">Assam</a> <a href="/subscribe">Subscribe now</a></nav></header>
<main><article>
<h1>Six dead as Jiadhal floods Dhemaji</h1>
{"".join(f"<p>{p}</p>" for p in PARAGRAPHS)}
</article>
<aside class="related"><h3>Also read</h3><ul><li><a href="/x">Earthquake of magnitude 6 off Japan's coast</a></li>
<li><a href="/y">Cricket: Assam beat Odisha</a></li></ul></aside>
<section id="comments" class="comments"><div class="comment">Great reporting, keep it up! Posted by reader123</div>
</section></main>
<footer>Copyright 2026 The Example Tribune. All rights reserved. Privacy policy.</footer>
</body></html>"""


def test_the_main_text_title_date_and_site_name_come_from_the_page():
    """S006-4.1: the article's paragraphs without menus, comments or the footer; title, date, site name."""
    found = page_text(PAGE.encode("utf-8"), "https://tribune.example/assam/six-dead")
    assert all(p in found.text for p in PARAGRAPHS)
    for noise in ("Subscribe now", "Great reporting", "All rights reserved", "Privacy policy"):
        assert noise not in found.text
    assert found.title == "Six dead as Jiadhal floods Dhemaji"
    assert found.date == date(2026, 12, 4)
    assert found.site_name == "The Example Tribune"


def test_a_page_with_no_article_gives_little_or_no_text():
    """S006-4.2: a cookie or paywall page has less main text than an article needs."""
    wall = "<html><head><title>Subscribe</title></head><body><p>Subscribe to read this story.</p></body></html>"
    found = page_text(wall.encode(), "https://tribune.example/paywall")
    assert found.text is None or len(found.text) < MIN_TEXT
    assert page_text(b"", "https://tribune.example/empty").text is None


def test_the_headline_goes_first_unless_the_text_already_starts_with_it():
    """S006-4.3: title, a blank line, the main text; not twice when the text starts with it."""
    assert article_text("Six dead in Dhemaji", "Floods killed six.") == "Six dead in Dhemaji\n\nFloods killed six."
    assert article_text("Six dead in Dhemaji", "Six  dead in DHEMAJI\nFloods killed six.") == \
        "Six  dead in DHEMAJI\nFloods killed six."
    assert article_text(None, "  Floods killed six. ") == "Floods killed six."
