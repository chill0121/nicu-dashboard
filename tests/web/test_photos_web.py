# ruff: noqa: F811
"""The Photos page and the overview's photo of the day (generated placeholder images only)."""
import re
from dataclasses import replace
from datetime import timedelta

import pytest

from tests.test_photos import make
from tests.web.test_overview_page import PARENT, make_client
from tests.web.test_task7b import NOW, empty, text_of  # noqa: F401


@pytest.fixture
def site(empty, tmp_path):
    conn, cfg = empty
    cfg = replace(cfg, photos_dir=tmp_path / "photos", data_dir=tmp_path / "data")
    client = make_client(conn, cfg)
    born = cfg.patients[0].birth_date

    def add(day, name="a"):
        d = born + timedelta(days=day)
        make(cfg.photos_dir, f"{d} {name}.jpg")
        return d
    return client, cfg, add


def get(client, path, **kw):
    return client.get(path, headers=PARENT, **kw)


def test_opens_on_the_newest_photo_with_its_date_and_ages(site):
    client, cfg, add = site
    add(1)
    d = add(12)
    html = get(client, "/photos").text
    p = cfg.patients[0]
    w, r = divmod(p.ga_weeks * 7 + p.ga_days + 12, 7)
    shown = text_of(re.search(r'<figure id="photo".*?</figure>', html, re.DOTALL).group(0))
    assert f"{d:%b} {d.day}" in shown and "12 days old" in shown
    assert f"corrected age {w}w {r}d" in shown
    assert 'type="range"' in html and 'max="1"' in html and 'value="1"' in html
    assert "style=" not in html and "/static/photos.js" in html


def test_a_slider_stop_is_a_day_not_a_photo(site):
    client, _, add = site
    add(1)
    for n in "abcd":
        add(2, n)
    html = get(client, "/photos").text
    assert 'max="1"' in html and html.count("data-day=") == 5


def test_photo_files_are_private_and_need_a_sign_in(site):
    client, _, add = site
    add(1)
    src = re.search(r'src="(/photos/file/[0-9a-f]+)"', get(client, "/photos").text).group(1)
    r = get(client, src)
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    assert "private" in r.headers["cache-control"] and "public" not in r.headers["cache-control"]
    assert client.get(src).status_code == 403
    assert get(client, "/photos/file/" + "0" * 32).status_code == 404
    assert get(client, "/photos").headers["cache-control"] == "no-store"


def test_overview_shows_the_photo_after_the_medical_cards_and_shuffles(site):
    client, _, add = site
    add(1)
    add(2)
    html = get(client, "/").text
    assert html.index('class="cards"') < html.index('id="moment"')
    fid = re.search(r"/photos/file/([0-9a-f]+)", html).group(1)
    other = get(client, f"/photos/another?after={fid}").text
    assert 'id="moment"' in other and fid not in re.search(r'src="([^"]*)"', other).group(1)
    assert "days old" in text_of(other) or "day old" in text_of(other)


def test_no_photos_leaves_the_overview_alone_and_the_page_says_where(site):
    client, _, _ = site
    assert 'id="moment"' not in get(client, "/").text
    assert "No photos yet" in get(client, "/photos").text


def test_left_out_photos_are_named(site):
    client, cfg, add = site
    add(1)
    make(cfg.photos_dir, "undated.jpg")
    t = text_of(get(client, "/photos").text)
    assert "1 photo left out" in t and "undated.jpg" in t


def test_a_photo_problem_never_breaks_the_overview(site, monkeypatch):
    from nicu.photos import PhotoLibrary

    client, _, add = site
    add(1)
    monkeypatch.setattr(PhotoLibrary, "scan", lambda *a: 1 / 0)
    r = get(client, "/")
    assert r.status_code == 200 and 'id="moment"' not in r.text


def test_the_menu_links_photos_only_when_a_folder_is_set(site, empty):
    client, _, _ = site
    assert 'href="/photos"' in get(client, "/").text
    conn, cfg = empty
    plain = make_client(conn, cfg)
    assert 'href="/photos"' not in get(plain, "/").text and get(plain, "/photos").status_code == 404
