import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from extraction.external_link_extractor import (
    extract_external_links,
    extract_external_links_from_pages,
)


def test_external_link_extraction():
    sample_html = """
    <html>
        <body>
            <a href="/about">About Us</a>

            <a href="https://google.com"
               target="_blank"
               rel="nofollow">
               Visit Google
            </a>

            <a href="https://example.com/products">
               Products
            </a>

            <a href="mailto:info@example.com">
               Email Us
            </a>
        </body>
    </html>
    """

    result = extract_external_links(
        html=sample_html,
        source_page_url="https://adventurett.co.in/",
        merchant_domain="adventurett.co.in",
    )

    assert len(result) == 2
    assert result[0]["external_url"] == "https://google.com/"
    assert result[0]["anchor_text"] == "Visit Google"
    assert result[0]["rel"] == ["nofollow"]
    assert result[0]["target"] == "_blank"
    assert result[1]["external_url"] == "https://example.com/products"
    assert result[1]["anchor_text"] == "Products"


def test_duplicate_links_and_area_tags():
    sample_html = """
    <a href="https://partner.example/path#first" rel="noopener">First</a>
    <a href="https://partner.example/path#second">Duplicate</a>
    <area href="https://map.example/region" title="Map region">
    """

    result = extract_external_links(
        html=sample_html,
        source_page_url="https://adventurett.co.in/",
        merchant_domain="adventurett.co.in",
    )

    assert len(result) == 2
    assert result[0]["external_url"] == "https://partner.example/path"
    assert result[1]["link_tag"] == "area"
    assert result[1]["title"] == "Map region"


def test_image_only_external_link_has_no_empty_anchor_text():
    result = extract_external_links(
        html='<a href="https://partner.example/"><img src="/logo.png"></a>',
        source_page_url="https://adventurett.co.in/",
        merchant_domain="adventurett.co.in",
    )

    assert result[0]["anchor_text"] is None


def test_extract_external_links_from_pages_reports_failed_pages():
    result = extract_external_links_from_pages(
        crawled_pages=[
            {
                "page_url": "https://adventurett.co.in/",
                "final_url": "https://adventurett.co.in/home",
                "fetch_status": "success",
                "html": '<a href="https://partner.example/">Partner</a>',
            },
            {
                "page_url": "https://adventurett.co.in/contact",
                "fetch_status": "failed",
                "error": "HTTP error: 503",
            },
        ],
        merchant_website_url="https://adventurett.co.in/",
    )

    assert result["total_external_links"] == 1
    assert result["external_links"][0]["link_details"] == [
        {
            "source_page_urls": ["https://adventurett.co.in/home"],
            "anchor_text": "Partner",
            "link_tag": "a",
            "rel": [],
            "target": None,
            "title": None,
        }
    ]
    assert result["failed_pages"] == [
        {
            "page_url": "https://adventurett.co.in/contact",
            "error": "HTTP error: 503",
        }
    ]


def test_extract_external_links_groups_urls_and_unique_source_pages():
    result = extract_external_links_from_pages(
        crawled_pages=[
            {
                "page_url": "https://adventurett.co.in/",
                "fetch_status": "success",
                "html": (
                    '<a href="https://instagram.com/brand">Instagram</a>'
                    '<a href="https://forms.example/">Form</a>'
                ),
            },
            {
                "page_url": "https://adventurett.co.in/about",
                "fetch_status": "success",
                "html": (
                    '<a href="https://instagram.com/brand">Instagram</a>'
                    '<a href="https://instagram.com/brand">Duplicate</a>'
                ),
            },
        ],
        merchant_website_url="https://adventurett.co.in/",
    )

    assert result["total_external_links"] == 2
    instagram_link = next(
        link
        for link in result["external_links"]
        if link["external_url"] == "https://instagram.com/brand"
    )
    assert instagram_link["link_details"] == [
        {
            "source_page_urls": [
                "https://adventurett.co.in/",
                "https://adventurett.co.in/about",
            ],
            "anchor_text": "Instagram",
            "link_tag": "a",
            "rel": [],
            "target": None,
            "title": None,
        }
    ]
    assert result["external_links"][1]["link_details"][0]["source_page_urls"] == [
        "https://adventurett.co.in/",
    ]
    assert result["external_links"][1]["external_url"] == "https://forms.example/"


def test_same_external_url_with_different_attributes_has_separate_groups():
    result = extract_external_links_from_pages(
        crawled_pages=[
            {
                "page_url": "https://adventurett.co.in/",
                "fetch_status": "success",
                "html": '<a href="https://partner.example/">Partner</a>',
            },
            {
                "page_url": "https://adventurett.co.in/about",
                "fetch_status": "success",
                "html": (
                    '<a href="https://partner.example/" '
                    'rel="nofollow" title="Official partner">Visit</a>'
                ),
            },
        ],
        merchant_website_url="https://adventurett.co.in/",
    )

    link = result["external_links"][0]
    assert len(link["link_details"]) == 2
    assert link["link_details"][0]["source_page_urls"] == [
        "https://adventurett.co.in/"
    ]
    assert link["link_details"][1]["source_page_urls"] == [
        "https://adventurett.co.in/about"
    ]
    assert link["link_details"][1]["rel"] == ["nofollow"]


if __name__ == "__main__":
    test_external_link_extraction()
    test_duplicate_links_and_area_tags()
    test_extract_external_links_from_pages_reports_failed_pages()
    test_extract_external_links_groups_urls_and_unique_source_pages()
    test_same_external_url_with_different_attributes_has_separate_groups()
    print("External link extraction tests passed.")
