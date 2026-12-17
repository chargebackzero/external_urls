import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from crawler import page_fetcher
from routes.crawl_routes import CrawlRequest, crawl_website_pages


class CrawlRoutePersistenceTests(unittest.TestCase):
    def test_crawl_response_is_persisted_and_returns_record_id(self):
        request = CrawlRequest.model_validate(
            {"website_url": "https://merchant.example/"}
        )
        crawl_result = {
            "website": "https://merchant.example/",
            "total_pages": 1,
            "successful_pages": 1,
            "failed_pages": 0,
            "pages": [
                {
                    "page_url": "https://merchant.example/",
                    "final_url": "https://merchant.example/",
                    "http_status": 200,
                    "fetch_status": "success",
                    "title": "Merchant",
                    "text": "Merchant page",
                    "error": None,
                }
            ],
        }

        with (
            patch(
                "routes.crawl_routes.discover_website",
                return_value={
                    "pages": [
                        "https://merchant.example/",
                        "https://merchant.example/?campaign=summer",
                        "https://merchant.example/about",
                        "https://merchant.example/random-page",
                    ],
                    "truncated": False,
                },
            ) as discover,
            patch(
                "routes.crawl_routes.fetch_discovered_pages",
                return_value=crawl_result,
            ) as fetch_pages,
            patch(
                "routes.crawl_routes.save_api_record",
                return_value="crawl-record-id",
            ) as save_record,
        ):
            response = crawl_website_pages(request)

        discover.assert_called_once_with(
            str(request.website_url),
            max_pages=None,
            recursive=False,
        )
        self.assertEqual(
            fetch_pages.call_args.args[0]["pages"],
            [
                "https://merchant.example/",
                "https://merchant.example/about",
            ],
        )
        self.assertEqual(response["record_id"], "crawl-record-id")
        self.assertEqual(response["data"]["successful_pages"], 1)
        self.assertFalse(response["data"]["discovery_truncated"])
        save_record.assert_called_once()
        self.assertEqual(save_record.call_args.args[0], "page_crawl")


class PageFetcherConcurrencyTests(unittest.TestCase):
    def test_pages_are_fetched_concurrently_in_discovery_order(self):
        page_urls = [
            "https://merchant.example/about",
            "https://merchant.example/contact",
        ]
        barrier = threading.Barrier(2)

        def fake_fetch_page(page_url, website_domain, robots_parser):
            barrier.wait(timeout=2)
            return {"page_url": page_url, "fetch_status": "success"}

        with (
            patch.object(page_fetcher, "get_robots_parser"),
            patch.object(page_fetcher, "fetch_page", side_effect=fake_fetch_page),
        ):
            result = page_fetcher.fetch_discovered_pages(
                {
                    "website": "https://merchant.example/",
                    "registered_domain": "merchant.example",
                    "pages": page_urls,
                }
            )

        self.assertEqual(
            [page["page_url"] for page in result["pages"]],
            page_urls,
        )


if __name__ == "__main__":
    unittest.main()
