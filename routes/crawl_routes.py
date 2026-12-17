from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, HttpUrl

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

router = APIRouter(prefix="/crawl", tags=["Website Crawling"])


class CrawlRequest(BaseModel):
    website_url: HttpUrl
    max_pages: int | None = Field(
        default=MAX_PAGES,
        ge=1,
        le=MAX_DISCOVERY_PAGES,
        description=(
            "Maximum number of important pages to crawl. Defaults to 20; "
            "use null to crawl all important pages found."
        ),
    )


@router.post("/pages")
def crawl_website_pages(request: CrawlRequest):
    try:
        discovery_result = discover_website(
            str(request.website_url),
            max_pages=None,
            recursive=False,
        )
        discovery_result = select_important_pages(
            discovery_result,
            request.max_pages,
        )
        crawl_result = fetch_discovered_pages(discovery_result)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error

    page_summaries = [
        {
            "page_url": page["page_url"],
            "final_url": page.get("final_url"),
            "http_status": page.get("http_status"),
            "fetch_status": page["fetch_status"],
            "title": page.get("title"),
            "text_preview": page.get("text", "")[:500],
            "error": page.get("error"),
        }
        for page in crawl_result["pages"]
    ]

    response = {
        "status": "success",
        "message": "Website crawling completed",
        "data": {
            "website": crawl_result["website"],
            "total_pages": crawl_result["total_pages"],
            "successful_pages": crawl_result["successful_pages"],
            "failed_pages": crawl_result["failed_pages"],
            "discovery_truncated": discovery_result["truncated"],
            "pages": page_summaries,
        },
    }

    try:
        response["record_id"] = save_api_record(
            "page_crawl",
            {
                "website_url": str(request.website_url),
                "max_pages": request.max_pages,
            },
            response,
        )
    except DatabasePersistenceError as error:
        raise HTTPException(
            status_code=503,
            detail=str(error),
        ) from error

    return response
