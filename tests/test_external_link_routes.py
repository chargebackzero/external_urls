import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import app
from routes.external_link_routes import (
    ExternalLinkRequest,
    extract_merchant_external_links,
)
from database.persistence import DatabasePersistenceError


class ExternalLinkExtractionRouteTests(unittest.TestCase):
    def run_extraction(
        self,
        extracted_links,
        failed_pages=None,
        discovery_truncated=False,
    ):
        failed_pages = failed_pages or []
        request = ExternalLinkRequest.model_validate(
            {"website_url": "https://merchant.example/"}
        )
        crawl_result = {
            "total_pages": 1 + len(failed_pages),
            "successful_pages": 1,
            "failed_pages": len(failed_pages),
            "pages": [],
        }
        discovery_result = {
            "website": "https://merchant.example/",
            "pages": [
                "https://merchant.example/",
                "https://merchant.example/?campaign=summer",
                "https://merchant.example/about",
                "https://merchant.example/random-page",
            ],
            "truncated": discovery_truncated,
        }
        extraction_result = {
            "total_external_links": len(extracted_links),
            "external_links": extracted_links,
            "failed_pages": failed_pages,
        }
        inspection_results = []
        for link in extracted_links:
            is_social_media = "instagram.com" in link["external_url"]
            inspection_results.append(
                {
                    "original_url": link["external_url"],
                    "inspection_status": (
                        "skipped_social_media" if is_social_media else "completed"
                    ),
                    "scrape_status": (
                        "skipped_social_media" if is_social_media else "completed"
                    ),
                    "reachable": not is_social_media,
                    "http_status": None if is_social_media else 200,
                    "content_type": None if is_social_media else "text/html",
                    "redirect_chain": (
                        []
                        if is_social_media
                        else [
                            {
                                "status_code": 301,
                                "from_url": link["external_url"],
                                "to_url": "https://redirect.example/first",
                            },
                            {
                                "status_code": 302,
                                "from_url": "https://redirect.example/first",
                                "to_url": "https://redirect.example/second",
                            },
                            {
                                "status_code": 303,
                                "from_url": "https://redirect.example/second",
                                "to_url": "https://redirect.example/third",
                            },
                            {
                                "status_code": 307,
                                "from_url": "https://redirect.example/third",
                                "to_url": "https://redirect.example/fourth",
                            },
                            {
                                "status_code": 308,
                                "from_url": "https://redirect.example/fourth",
                                "to_url": "https://destination.example/",
                            },
                        ]
                    ),
                    "final_url": link["external_url"],
                    "page_info": (
                        {
                            "title": "Destination",
                            "description": None,
                            "text_excerpt": "Destination page",
                            "content_truncated": False,
                        }
                        if not is_social_media
                        else {
                            "title": None,
                            "description": None,
                            "text_excerpt": None,
                            "content_truncated": False,
                        }
                    ),
                    "risk_categories": (
                        ["social_media"] if is_social_media else ["other"]
                    ),
                    "purpose": (
                        None
                        if is_social_media
                        else "Page description: Destination"
                    ),
                    "flagged": False,
                    "matched_terms": {},
                    "error": None,
                }
            )
        analysis_result = {
            "total_urls_inspected": len(extracted_links),
            "inspection_results": inspection_results,
        }

        with (
            patch(
                "routes.external_link_routes.discover_website",
                return_value=discovery_result,
            ) as discover,
            patch(
                "routes.external_link_routes.fetch_discovered_pages",
                return_value=crawl_result,
            ) as fetch_pages,
            patch(
                "routes.external_link_routes.extract_external_links_from_pages",
                return_value=extraction_result,
            ),
            patch(
                "routes.external_link_routes.inspect_external_urls",
                return_value=analysis_result,
            ) as inspect_urls,
            patch(
                "routes.external_link_routes.save_api_record",
                return_value="record-123",
            ) as save_record,
        ):
            response = extract_merchant_external_links(request)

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
        self.assertEqual(
            save_record.call_args.args[0],
            "external_link_extraction",
        )
        expected_analysis_links = []
        for link in extracted_links:
            details = link.get("link_details", [])
            source_page_urls = list(
                dict.fromkeys(
                    source_url
                    for detail in details
                    for source_url in detail.get("source_page_urls", [])
                )
            )
            anchor_texts = list(
                dict.fromkeys(
                    detail["anchor_text"]
                    for detail in details
                    if detail.get("anchor_text")
                )
            )
            expected_analysis_links.append(
                {
                    "external_url": link["external_url"],
                    "source_page_url": source_page_urls[0] if source_page_urls else None,
                    "source_page_urls": source_page_urls,
                    "anchor_text": anchor_texts[0] if anchor_texts else None,
                    "anchor_texts": anchor_texts,
                }
            )
        inspect_urls.assert_called_once_with(
            expected_analysis_links,
            scrape_content=True,
            skip_social_media=True,
        )
        self.saved_diagnostics = save_record.call_args.kwargs["diagnostics"]
        return response

    def test_extraction_response_contains_external_link_fields(self):
        link = {
            "external_url": "https://destination.example/",
            "link_details": [
                {
                    "source_page_urls": ["https://merchant.example/about"],
                    "anchor_text": "Partner",
                    "link_tag": "a",
                    "rel": [],
                    "target": None,
                    "title": None,
                }
            ],
        }

        response = self.run_extraction([link])
        data = response["data"]

        self.assertEqual(response["status"], "success")
        self.assertEqual(response["record_id"], "record-123")
        self.assertEqual(data["total_external_links"], 1)
        self.assertEqual(
            data["crawl_summary"],
            {
                "total_pages": 1,
                "successful_pages": 1,
                "failed_pages": 0,
                "discovery_truncated": False,
            },
        )
        self.assertIsInstance(data["external_links"], list)
        self.assertEqual(
            data["external_links"][0]["external_url"],
            link["external_url"],
        )
        self.assertEqual(
            data["external_links"][0]["link_details"],
            link["link_details"],
        )
        self.assertEqual(
            data["analysis_summary"],
            {
                "total_urls": 1,
                "scraped_urls": 1,
                "social_media_skipped": 0,
                "flagged_urls": 0,
                "unreachable_urls": 0,
            },
        )
        self.assertEqual(
            data["external_links"][0]["analysis"]["classification"],
            {
                "categories": ["other"],
                "flagged": False,
                "matched_terms": {},
            },
        )
        self.assertEqual(
            data["external_links"][0]["analysis"]["purpose"],
            "Page description: Destination",
        )
        self.assertEqual(
            data["external_links"][0]["analysis"]["destination"],
            {
                "url": "https://destination.example/",
                "http_status": 200,
                "content_type": "text/html",
                "redirect_chain": [
                    {
                        "status_code": 302,
                        "from_url": "https://redirect.example/first",
                        "to_url": "https://redirect.example/second",
                    },
                    {
                        "status_code": 303,
                        "from_url": "https://redirect.example/second",
                        "to_url": "https://redirect.example/third",
                    },
                    {
                        "status_code": 307,
                        "from_url": "https://redirect.example/third",
                        "to_url": "https://redirect.example/fourth",
                    },
                    {
                        "status_code": 308,
                        "from_url": "https://redirect.example/fourth",
                        "to_url": "https://destination.example/",
                    },
                ],
            },
        )
        self.assertNotIn("redirect_chain", data["external_links"][0]["analysis"])
        self.assertNotIn("http_status", data["external_links"][0]["analysis"])
        self.assertNotIn("external_url_analysis", data)
        self.assertNotIn("crawl_errors", data)
        self.assertEqual(
            self.saved_diagnostics,
            {"crawl_errors": []},
        )

    def test_partial_extraction_returns_links_and_failure_summary(self):
        link = {
            "external_url": "https://destination.example/",
            "link_details": [
                {
                    "source_page_urls": ["https://merchant.example/"],
                    "anchor_text": "Partner",
                    "link_tag": "a",
                    "rel": [],
                    "target": None,
                    "title": None,
                }
            ],
        }
        failed_pages = [
            {
                "page_url": "https://merchant.example/slow-page/",
                "error": "Request timed out",
            }
        ]

        response = self.run_extraction(
            [link],
            failed_pages=failed_pages,
            discovery_truncated=True,
        )

        self.assertEqual(response["status"], "success")
        returned_link = response["data"]["external_links"][0]
        self.assertEqual(returned_link["external_url"], link["external_url"])
        self.assertEqual(returned_link["link_details"], link["link_details"])
        self.assertIn("analysis", returned_link)
        self.assertEqual(
            response["data"]["crawl_summary"],
            {
                "total_pages": 2,
                "successful_pages": 1,
                "failed_pages": 1,
                "discovery_truncated": True,
            },
        )
        self.assertEqual(
            self.saved_diagnostics,
            {"crawl_errors": failed_pages},
        )

    def test_extraction_response_keeps_empty_links_as_an_empty_list(self):
        response = self.run_extraction([])

        self.assertEqual(response["status"], "success")
        self.assertEqual(response["data"]["total_external_links"], 0)
        self.assertEqual(response["data"]["external_links"], [])

    def test_social_media_link_is_retained_but_not_scraped(self):
        response = self.run_extraction(
            [
                {
                    "external_url": "https://www.instagram.com/brand/",
                    "link_details": [
                        {
                            "source_page_urls": ["https://merchant.example/"],
                            "anchor_text": None,
                            "link_tag": "a",
                            "rel": [],
                            "target": None,
                            "title": "Instagram",
                        }
                    ],
                }
            ]
        )

        link = response["data"]["external_links"][0]
        self.assertEqual(
            link["external_url"],
            "https://www.instagram.com/brand/",
        )
        self.assertNotIn("analysis", link)
        self.assertIn("link_details", link)
        self.assertEqual(
            response["data"]["analysis_summary"]["social_media_skipped"],
            1,
        )

    def test_removed_routes_are_not_in_openapi(self):
        paths = app.openapi()["paths"]

        self.assertNotIn("/discovery/discover", paths)
        self.assertNotIn("/external-links/inspect", paths)
        self.assertIn("/crawl/pages", paths)
        self.assertIn("/external-links/extract", paths)

    def test_database_write_failure_is_returned_as_service_unavailable(self):
        request = ExternalLinkRequest.model_validate(
            {"website_url": "https://merchant.example/"}
        )

        with (
            patch(
                "routes.external_link_routes.discover_website",
                return_value={
                    "website": "https://merchant.example/",
                    "pages": ["https://merchant.example/"],
                    "truncated": False,
                },
            ),
            patch(
                "routes.external_link_routes.fetch_discovered_pages",
                return_value={
                    "total_pages": 0,
                    "successful_pages": 0,
                    "failed_pages": 0,
                    "pages": [],
                },
            ),
            patch(
                "routes.external_link_routes.extract_external_links_from_pages",
                return_value={
                    "total_external_links": 0,
                    "external_links": [],
                    "failed_pages": [],
                },
            ),
            patch(
                "routes.external_link_routes.save_api_record",
                side_effect=DatabasePersistenceError("database unavailable"),
            ),
        ):
            with self.assertRaises(HTTPException) as raised:
                extract_merchant_external_links(request)

        self.assertEqual(raised.exception.status_code, 503)


if __name__ == "__main__":
    unittest.main()
