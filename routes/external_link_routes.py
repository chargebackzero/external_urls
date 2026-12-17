from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, HttpUrl

from analysis.external_url_inspector import inspect_external_urls
from database.persistence import (
    DatabasePersistenceError,
    save_api_record,
)
from crawler.page_fetcher import fetch_discovered_pages
from crawler.website_discovery import (
    MAX_DISCOVERY_PAGES,
    MAX_PAGES,
    discover_website,
    select_important_pages,
)
from extraction.external_link_extractor import extract_external_links_from_pages

router = APIRouter(prefix="/external-links", tags=["External Link Detection"])


class ExternalLinkRequest(BaseModel):
    website_url: HttpUrl
    max_pages: int | None = Field(
        default=MAX_PAGES,
        ge=1,
        le=MAX_DISCOVERY_PAGES,
        description=(
            "Maximum number of important pages to crawl and extract links from. "
            "Defaults to 20; use null to process all important pages found."
        ),
    )


@router.post("/extract")
def extract_merchant_external_links(request: ExternalLinkRequest):
    website_url = str(request.website_url)

    try:
        discovery_result = discover_website(
            website_url,
            max_pages=None,
            recursive=False,
        )
        discovery_result = select_important_pages(
            discovery_result,
            request.max_pages,
        )
        crawl_result = fetch_discovered_pages(discovery_result)
        extraction_result = extract_external_links_from_pages(
            crawled_pages=crawl_result["pages"], merchant_website_url=website_url
        )
        analysis_links = []
        for link in extraction_result["external_links"]:
            link_details = link.get("link_details", [])
            source_page_urls = list(
                dict.fromkeys(
                    source_url
                    for detail in link_details
                    for source_url in detail.get("source_page_urls", [])
                )
            )
            anchor_texts = list(
                dict.fromkeys(
                    detail["anchor_text"]
                    for detail in link_details
                    if detail.get("anchor_text")
                )
            )
            analysis_links.append(
                {
                    "external_url": link["external_url"],
                    "source_page_url": (
                        source_page_urls[0] if source_page_urls else None
                    ),
                    "source_page_urls": source_page_urls,
                    "anchor_text": anchor_texts[0] if anchor_texts else None,
                    "anchor_texts": anchor_texts,
                }
            )
        external_url_analysis = inspect_external_urls(
            analysis_links,
            scrape_content=True,
            skip_social_media=True,
        )
        inspection_results = external_url_analysis["inspection_results"]
        if len(inspection_results) != len(extraction_result["external_links"]):
            raise RuntimeError(
                "External URL analysis did not return a result for every extracted link"
            )

        inspections_by_url = {
            inspection["original_url"]: inspection
            for inspection in inspection_results
        }
        external_links = []
        for link in extraction_result["external_links"]:
            inspection = inspections_by_url.pop(link["external_url"], None)
            if inspection is None:
                raise RuntimeError(
                    f"External URL analysis is missing {link['external_url']}"
                )

            scrape_status = inspection["scrape_status"]
            formatted_link = dict(link)
            if scrape_status != "skipped_social_media":
                formatted_link["analysis"] = {
                    "inspection_status": inspection["inspection_status"],
                    "scrape_status": scrape_status,
                    "reachable": inspection["reachable"],
                    "purpose": inspection["purpose"],
                    "destination": {
                        "url": inspection["final_url"],
                        "http_status": inspection["http_status"],
                        "content_type": inspection["content_type"],
                        "redirect_chain": [
                            redirect
                            for redirect in inspection["redirect_chain"]
                            if redirect["status_code"] in (302, 303, 307, 308)
                        ],
                    },
                    "page_info": (
                        inspection["page_info"]
                        if scrape_status == "completed"
                        else None
                    ),
                    "classification": {
                        "categories": inspection["risk_categories"],
                        "flagged": inspection["flagged"],
                        "matched_terms": inspection["matched_terms"],
                    },
                    "error": inspection["error"],
                }
            external_links.append(formatted_link)

        analysis_summary = {
            "total_urls": len(inspection_results),
            "scraped_urls": sum(
                1
                for inspection in inspection_results
                if inspection["scrape_status"] == "completed"
            ),
            "social_media_skipped": sum(
                1
                for inspection in inspection_results
                if inspection["scrape_status"] == "skipped_social_media"
            ),
            "flagged_urls": sum(
                1 for inspection in inspection_results if inspection["flagged"]
            ),
            "unreachable_urls": sum(
                1
                for inspection in inspection_results
                if not inspection["reachable"]
                and inspection["scrape_status"] != "skipped_social_media"
            ),
        }
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error

    response = {
        "status": "success",
        "message": "External link extraction completed",
        "data": {
            "merchant_website": website_url,
            "total_external_links": extraction_result["total_external_links"],
            "analysis_summary": analysis_summary,
            "external_links": external_links,
            "crawl_summary": {
                "total_pages": crawl_result["total_pages"],
                "successful_pages": crawl_result["successful_pages"],
                "failed_pages": crawl_result["failed_pages"],
                "discovery_truncated": discovery_result["truncated"],
            },
        },
    }

    try:
        response["record_id"] = save_api_record(
            "external_link_extraction",
            {
                "website_url": website_url,
                "max_pages": request.max_pages,
            },
            response,
            diagnostics={
                "crawl_errors": extraction_result["failed_pages"],
            },
        )
    except DatabasePersistenceError as error:
        raise HTTPException(
            status_code=503,
            detail=str(error),
        ) from error

    return response
