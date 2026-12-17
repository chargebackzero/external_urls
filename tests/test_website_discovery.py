import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from crawler import website_discovery

WEBSITE_URL = "https://merchant.example/"


class WebsiteDiscoveryPageLimitTests(unittest.TestCase):
    def setUp(self):
        self.sitemap_pages = [
            f"https://merchant.example/page-{index}" for index in range(24)
        ]

    def discover_with_limit(self, max_pages):
        robots_parser = Mock()
        robots_parser.can_fetch.return_value = True

        with (
            patch.object(
                website_discovery,
                "normalize_url",
                side_effect=lambda url: url,
            ),
            patch.object(
                website_discovery,
                "validate_public_url",
                return_value=True,
            ),
            patch.object(
                website_discovery,
                "get_registered_domain",
                return_value="merchant.example",
            ),
            patch.object(
                website_discovery,
                "safe_get",
                return_value={"url": WEBSITE_URL},
            ),
            patch.object(
                website_discovery,
                "get_robots_parser",
                return_value=robots_parser,
            ),
            patch.object(
                website_discovery,
                "get_sitemap_locations",
                return_value=["https://merchant.example/sitemap.xml"],
            ),
            patch.object(
                website_discovery,
                "parse_sitemap",
                return_value=self.sitemap_pages,
            ),
            patch.object(
                website_discovery,
                "extract_homepage_links",
                return_value=[],
            ),
            patch.object(
                website_discovery,
                "is_relevant_page",
                return_value=True,
            ),
            patch.object(
                website_discovery,
                "calculate_priority",
                return_value=0,
            ),
        ):
            return website_discovery.discover_website(
                WEBSITE_URL,
                max_pages=max_pages,
            )

    def test_default_limit_remains_twenty_pages(self):
        result = self.discover_with_limit(max_pages=20)

        self.assertEqual(result["total_allowed"], 25)
        self.assertEqual(result["selected_count"], 20)
        self.assertEqual(len(result["pages"]), 20)

    def test_none_returns_all_eligible_discovered_pages(self):
        result = self.discover_with_limit(max_pages=None)

        self.assertEqual(result["total_allowed"], 25)
        self.assertEqual(result["selected_count"], 25)
        self.assertEqual(len(result["pages"]), 25)

    def test_invalid_page_limit_is_rejected(self):
        with self.assertRaises(ValueError):
            website_discovery.discover_website(WEBSITE_URL, max_pages=0)

    def test_recursive_discovery_follows_nested_internal_links(self):
        page_content = {
            WEBSITE_URL: ('<a href="/page-1">First</a>').encode(),
            "https://merchant.example/page-1": (
                '<a href="/nested/page-2">Nested</a>'
            ).encode(),
            "https://merchant.example/nested/page-2": b"<html></html>",
        }

        def fake_safe_get(url, allowed_domain=None):
            content = page_content.get(url)
            if content is None:
                return None
            return {"url": url, "content": content}

        robots_parser = Mock()
        robots_parser.can_fetch.return_value = True

        with (
            patch.object(
                website_discovery,
                "validate_public_url",
                return_value=True,
            ),
            patch.object(
                website_discovery,
                "get_registered_domain",
                return_value="merchant.example",
            ),
            patch.object(
                website_discovery,
                "safe_get",
                side_effect=fake_safe_get,
            ),
            patch.object(
                website_discovery,
                "get_robots_parser",
                return_value=robots_parser,
            ),
            patch.object(
                website_discovery,
                "get_sitemap_locations",
                return_value=[],
            ),
        ):
            result = website_discovery.discover_website(
                WEBSITE_URL,
                max_pages=2000,
                recursive=True,
            )

        self.assertEqual(result["selected_count"], 3)
        self.assertEqual(result["total_discovered"], 3)
        self.assertFalse(result["truncated"])

    def test_recursive_discovery_reports_when_page_limit_is_reached(self):
        page_content = {
            WEBSITE_URL: '<a href="/page-1">First</a>'.encode(),
            "https://merchant.example/page-1": (
                '<a href="/page-2">Second</a>'
            ).encode(),
            "https://merchant.example/page-2": b"<html></html>",
        }

        def fake_safe_get(url, allowed_domain=None):
            content = page_content.get(url)
            if content is None:
                return None
            return {"url": url, "content": content}

        robots_parser = Mock()
        robots_parser.can_fetch.return_value = True

        with (
            patch.object(
                website_discovery,
                "validate_public_url",
                return_value=True,
            ),
            patch.object(
                website_discovery,
                "get_registered_domain",
                return_value="merchant.example",
            ),
            patch.object(
                website_discovery,
                "safe_get",
                side_effect=fake_safe_get,
            ),
            patch.object(
                website_discovery,
                "get_robots_parser",
                return_value=robots_parser,
            ),
            patch.object(
                website_discovery,
                "get_sitemap_locations",
                return_value=[],
            ),
        ):
            result = website_discovery.discover_website(
                WEBSITE_URL,
                max_pages=2,
                recursive=True,
            )

        self.assertEqual(result["selected_count"], 2)
        self.assertEqual(result["total_discovered"], 3)
        self.assertTrue(result["truncated"])

    def test_sitemap_index_discovers_more_than_ten_sitemap_files(self):
        sitemap_files = [
            f"https://merchant.example/sitemap-{index}.xml" for index in range(12)
        ]
        sitemap_index = (
            '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            + "".join(f"<sitemap><loc>{url}</loc></sitemap>" for url in sitemap_files)
            + "</sitemapindex>"
        ).encode()

        def fake_safe_get(url, allowed_domain=None):
            if url == "https://merchant.example/sitemap.xml":
                return {"content": sitemap_index}

            page_number = url.rsplit("-", 1)[1].split(".", 1)[0]
            sitemap = (
                '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                f"<url><loc>https://merchant.example/page-{page_number}</loc></url>"
                "</urlset>"
            ).encode()
            return {"content": sitemap}

        with patch.object(
            website_discovery,
            "safe_get",
            side_effect=fake_safe_get,
        ):
            pages = website_discovery.parse_sitemap(
                "https://merchant.example/sitemap.xml",
                "merchant.example",
            )

        self.assertEqual(len(pages), 12)

    def test_sitemap_children_are_fetched_concurrently(self):
        child_urls = [
            "https://merchant.example/sitemap-one.xml",
            "https://merchant.example/sitemap-two.xml",
        ]
        sitemap_index = (
            '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            + "".join(f"<sitemap><loc>{url}</loc></sitemap>" for url in child_urls)
            + "</sitemapindex>"
        ).encode()
        child_barrier = threading.Barrier(2)

        def fake_safe_get(url, allowed_domain=None):
            if url == "https://merchant.example/sitemap.xml":
                return {"content": sitemap_index}

            child_barrier.wait(timeout=2)
            return {
                "content": (
                    '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                    f"<url><loc>{url}/page</loc></url>"
                    "</urlset>"
                ).encode()
            }

        with patch.object(
            website_discovery,
            "safe_get",
            side_effect=fake_safe_get,
        ):
            pages = website_discovery.parse_sitemap(
                "https://merchant.example/sitemap.xml",
                "merchant.example",
            )

        self.assertEqual(
            pages,
            [
                "https://merchant.example/sitemap-one.xml/page",
                "https://merchant.example/sitemap-two.xml/page",
            ],
        )

    def test_sitemap_file_limit_reports_truncation(self):
        sitemap_files = [
            f"https://merchant.example/sitemap-{index}.xml"
            for index in range(website_discovery.MAX_SITEMAP_FILES)
        ]
        sitemap_index = (
            '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            + "".join(f"<sitemap><loc>{url}</loc></sitemap>" for url in sitemap_files)
            + "</sitemapindex>"
        ).encode()

        def fake_safe_get(url, allowed_domain=None):
            if url == "https://merchant.example/sitemap.xml":
                return {"content": sitemap_index}

            return {
                "content": (
                    '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                    f"<url><loc>{url}/page</loc></url>"
                    "</urlset>"
                ).encode()
            }

        visited = set()
        state = {"truncated": False}
        with patch.object(
            website_discovery,
            "safe_get",
            side_effect=fake_safe_get,
        ):
            pages = website_discovery.parse_sitemap(
                "https://merchant.example/sitemap.xml",
                "merchant.example",
                visited=visited,
                _state=state,
            )

        self.assertEqual(len(pages), website_discovery.MAX_SITEMAP_FILES - 1)
        self.assertTrue(state["truncated"])


if __name__ == "__main__":
    unittest.main()
