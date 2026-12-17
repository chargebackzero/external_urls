from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from crawler.website_discovery import (
    get_registered_domain,
    is_internal_url,
    normalize_url,
)


def extract_external_links(html, source_page_url, merchant_domain):
    """
    Extract external HTTP/HTTPS links from one crawled merchant page.
    """

    if not html:
        return []

    soup = BeautifulSoup(html, "lxml")
    extracted_links = []
    seen_urls = set()

    for tag in soup.find_all(["a", "area"]):
        href = tag.get("href")

        if not isinstance(href, str) or not href.strip():
            continue

        try:
            absolute_url = urljoin(source_page_url, href.strip())
            normalized_url = normalize_url(absolute_url)
        except (TypeError, ValueError):
            continue

        if not normalized_url:
            continue

        parsed_url = urlparse(normalized_url)

        if parsed_url.scheme not in ("http", "https"):
            continue

        if not parsed_url.netloc:
            continue

        if is_internal_url(normalized_url, merchant_domain):
            continue

        if normalized_url in seen_urls:
            continue

        seen_urls.add(normalized_url)

        rel_value = tag.get("rel", [])
        if isinstance(rel_value, str):
            rel_value = rel_value.split()

        extracted_links.append(
            {
                "source_page_url": source_page_url,
                "external_url": normalized_url,
                "anchor_text": tag.get_text(" ", strip=True) or None,
                "link_tag": tag.name,
                "rel": rel_value,
                "target": tag.get("target"),
                "title": tag.get("title"),
            }
        )

    return extracted_links


def extract_external_links_from_pages(crawled_pages, merchant_website_url):
    """
    Extract external links from all successfully crawled pages.
    """

    merchant_domain = get_registered_domain(merchant_website_url)

    links_by_url = {}
    details_by_url = {}
    sources_by_detail = {}
    failed_pages = []

    for page in crawled_pages:
        if page.get("fetch_status") != "success":
            failed_pages.append(
                {
                    "page_url": page.get("page_url"),
                    "error": page.get("error", "Page was not fetched successfully"),
                }
            )
            continue

        page_html = page.get("html")
        source_page_url = page.get("final_url") or page.get("page_url")

        if not page_html or not source_page_url:
            continue

        page_links = extract_external_links(
            html=page_html,
            source_page_url=source_page_url,
            merchant_domain=merchant_domain,
        )

        for link in page_links:
            external_url = link["external_url"]
            grouped_link = links_by_url.setdefault(
                external_url,
                {
                    "link_details": [],
                    "external_url": external_url,
                },
            )
            details_key = (
                link["anchor_text"],
                link["link_tag"],
                tuple(link["rel"]),
                link["target"],
                link["title"],
            )
            details_for_url = details_by_url.setdefault(external_url, {})
            detail_group = details_for_url.get(details_key)

            if detail_group is None:
                detail_group = {
                    "source_page_urls": [],
                    "anchor_text": link["anchor_text"],
                    "link_tag": link["link_tag"],
                    "rel": link["rel"],
                    "target": link["target"],
                    "title": link["title"],
                }
                details_for_url[details_key] = detail_group
                grouped_link["link_details"].append(detail_group)
                sources_by_detail[(external_url, details_key)] = set()

            source_page_url = link["source_page_url"]
            source_pages_seen = sources_by_detail[(external_url, details_key)]
            if source_page_url not in source_pages_seen:
                source_pages_seen.add(source_page_url)
                detail_group["source_page_urls"].append(source_page_url)

    external_links = list(links_by_url.values())

    return {
        "merchant_website": merchant_website_url,
        "total_external_links": len(external_links),
        "external_links": external_links,
        "failed_pages": failed_pages,
    }
