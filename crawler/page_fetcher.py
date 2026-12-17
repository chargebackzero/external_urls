from concurrent.futures import ThreadPoolExecutor
from functools import partial

import requests

from bs4 import BeautifulSoup
from datetime import datetime, timezone
from urllib.parse import urljoin

from crawler.website_discovery import (
    get_registered_domain,
    get_robots_parser,
    validate_public_url,
)

USER_AGENT = "ExternalLinkDetectionBot/1.0"

REQUEST_TIMEOUT = 15
MAX_CONCURRENT_PAGE_FETCHES = 8
MAX_REDIRECTS = 5
MAX_HTML_SIZE = 2 * 1024 * 1024


def fetch_page(page_url, website_domain, robots_parser):
    """
    Fetch one discovered merchant page safely.

    Returns HTML and extracted metadata.
    """

    if not robots_parser.can_fetch(USER_AGENT, page_url):
        return {
            "page_url": page_url,
            "fetch_status": "blocked_by_robots",
            "error": "Crawling disallowed by robots.txt",
        }

    current_url = page_url

    for redirect_number in range(MAX_REDIRECTS + 1):
        if not validate_public_url(current_url):
            return {
                "page_url": page_url,
                "fetch_status": "blocked",
                "error": "URL is not a valid public HTTP/HTTPS destination",
            }

        if get_registered_domain(current_url) != website_domain:
            return {
                "page_url": page_url,
                "fetch_status": "blocked",
                "error": "Redirect leaves the merchant domain",
            }

        if not robots_parser.can_fetch(USER_AGENT, current_url):
            return {
                "page_url": page_url,
                "fetch_status": "blocked_by_robots",
                "error": "Redirect destination disallowed by robots.txt",
            }

        try:
            with requests.get(
                current_url,
                headers={"User-Agent": USER_AGENT},
                timeout=REQUEST_TIMEOUT,
                allow_redirects=False,
                stream=True,
            ) as response:
                if response.status_code in (301, 302, 303, 307, 308):
                    location = response.headers.get("Location")
                # 301 – Permanent redirect
                # 302 – Temporary redirect
                # 303 – Redirect to another page, normally after a form submission
                # 307 – Temporary redirect that preserves the HTTP method
                # 308 – Permanent redirect that preserves the HTTP method
                    
                    if not location:
                        return {
                            "page_url": page_url,
                            "fetch_status": "failed",
                            "error": "Redirect has no Location header",
                        }

                    if redirect_number == MAX_REDIRECTS:
                        return {
                            "page_url": page_url,
                            "fetch_status": "failed",
                            "error": "Maximum redirects exceeded",
                        }

                    current_url = urljoin(current_url, location)
                    continue

                if response.status_code >= 400:
                    return {
                        "page_url": page_url,
                        "final_url": current_url,
                        "http_status": response.status_code,
                        "fetch_status": "failed",
                        "error": f"HTTP error: {response.status_code}",
                    }

                content_type = response.headers.get("Content-Type", "").lower()

                if "text/html" not in content_type:
                    return {
                        "page_url": page_url,
                        "final_url": current_url,
                        "http_status": response.status_code,
                        "fetch_status": "skipped",
                        "error": "Response is not HTML",
                    }

                content_length = response.headers.get("Content-Length")

                if content_length:
                    try:
                        if int(content_length) > MAX_HTML_SIZE:
                            return {
                                "page_url": page_url,
                                "final_url": current_url,
                                "http_status": response.status_code,
                                "fetch_status": "skipped",
                                "error": "HTML page exceeds size limit",
                            }
                    except ValueError:
                        pass

                chunks = []
                total_size = 0

                for chunk in response.iter_content(chunk_size=8192):
                    if not chunk:
                        continue

                    total_size += len(chunk)

                    if total_size > MAX_HTML_SIZE:
                        return {
                            "page_url": page_url,
                            "final_url": current_url,
                            "http_status": response.status_code,
                            "fetch_status": "skipped",
                            "error": "HTML page exceeds size limit",
                        }

                    chunks.append(chunk)

                status_code = response.status_code

            html = b"".join(chunks)
            soup = BeautifulSoup(html, "lxml")

            title = soup.title.get_text(strip=True) if soup.title else None

            for element in soup(["script", "style", "noscript", "svg"]):
                element.decompose()

            page_text = soup.get_text(separator=" ", strip=True)

            return {
                "page_url": page_url,
                "final_url": current_url,
                "http_status": status_code,
                "fetch_status": "success",
                "title": title,
                "text": page_text,
                "html": html.decode("utf-8", errors="replace"),
                "content_type": content_type,
                "content_size": len(html),
                "fetched_at": datetime.now(timezone.utc).isoformat(),
            }

        except requests.RequestException as error:
            return {"page_url": page_url, "fetch_status": "failed", "error": str(error)}

    return {
        "page_url": page_url,
        "fetch_status": "failed",
        "error": "Unable to fetch page",
    }


def fetch_discovered_pages(discovery_result):
    """
    Fetch all pages selected during website discovery.
    """

    website_url = discovery_result["website"]
    website_domain = discovery_result["registered_domain"]
    robots_parser = get_robots_parser(website_url)

    page_urls = discovery_result["pages"]
    if page_urls:
        fetch_one_page = partial(
            fetch_page,
            website_domain=website_domain,
            robots_parser=robots_parser,
        )
        with ThreadPoolExecutor(
            max_workers=min(MAX_CONCURRENT_PAGE_FETCHES, len(page_urls))
        ) as executor:
            pages = list(executor.map(fetch_one_page, page_urls))
    else:
        pages = []

    successful_pages = sum(1 for page in pages if page["fetch_status"] == "success")

    return {
        "website": website_url,
        "total_pages": len(pages),
        "successful_pages": successful_pages,
        "failed_pages": len(pages) - successful_pages,
        "pages": pages,
    }
