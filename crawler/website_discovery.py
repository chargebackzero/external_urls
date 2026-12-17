import ipaddress
import socket
import xml.etree.ElementTree as ET

from collections import deque
from concurrent.futures import ThreadPoolExecutor
from threading import Lock, local
from urllib.parse import urljoin, urlparse, urlunparse
from urllib.robotparser import RobotFileParser

import requests
import tldextract

from bs4 import BeautifulSoup

# Configuration
MAX_PAGES = 20
MAX_DISCOVERY_PAGES = 2000
MAX_SITEMAP_URLS = 2000
MAX_SITEMAP_FILES = 20
MAX_CONCURRENT_SITEMAP_FETCHES = 5
MAX_REDIRECTS = 5
REQUEST_TIMEOUT = 12

USER_AGENT = "ExternalLinkDetectionBot/1.0"

PRIORITY_KEYWORDS = [
    "about",
    "contact",
    "service",
    "product",
    "tour",
    "package",
    "booking",
    "payment",
    "hiking",
    "trekking",
    "adventure",
    "shop",
    "checkout",
    "login",
    "register",
    "privacy",
    "terms",
]


_thread_local = local()


def _get_session():
    if not hasattr(_thread_local, "session"):
        _thread_local.session = requests.Session()
        _thread_local.session.headers.update({"User-Agent": USER_AGENT})

    return _thread_local.session


def resolve_public_ip(url):
    """Resolve an HTTP/HTTPS URL to one public IP for a pinned connection."""
    try:
        parsed = urlparse(url)
        hostname = parsed.hostname
        port = parsed.port
    except (TypeError, ValueError):
        return None

    if (
        parsed.scheme not in ("http", "https")
        or not hostname
        or parsed.username is not None
        or parsed.password is not None
    ):
        return None

    port = port or (443 if parsed.scheme == "https" else 80)

    try:
        resolved_ip = ipaddress.ip_address(hostname)
        addresses = [resolved_ip]
    except ValueError:
        try:
            address_info = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
            addresses = [
                ipaddress.ip_address(address[4][0]) for address in address_info
            ]
        except (IndexError, OSError, TypeError, ValueError):
            return None

    normalized_addresses = []

    for address in addresses:
        if isinstance(address, ipaddress.IPv6Address):
            mapped_address = address.ipv4_mapped
            if mapped_address is not None:
                address = mapped_address

        if not address.is_global or address.is_reserved or address.is_multicast:
            return None

        normalized_addresses.append(address)

    if not normalized_addresses:
        return None

    return str(normalized_addresses[0])


def validate_public_url(url):
    """
    Allow only HTTP/HTTPS URLs that resolve to public IP addresses.
    This is an initial SSRF protection for the development crawler.
    """

    return resolve_public_ip(url) is not None


def normalize_url(url):
    """
    Normalize URL format and remove fragments.
    """

    parsed = urlparse(url.strip())

    scheme = parsed.scheme.lower()
    hostname = (parsed.hostname or "").lower()

    if (
        scheme not in ("http", "https")
        or not hostname
        or parsed.username is not None
        or parsed.password is not None
    ):
        return None

    try:
        port = parsed.port
    except ValueError:
        return None

    netloc_hostname = f"[{hostname}]" if ":" in hostname else hostname

    if port and not (
        (scheme == "http" and port == 80) or (scheme == "https" and port == 443)
    ):
        netloc = f"{netloc_hostname}:{port}"
    else:
        netloc = netloc_hostname

    path = parsed.path or "/"

    normalized = urlunparse((scheme, netloc, path, "", parsed.query, ""))

    return normalized


def get_registered_domain(url):
    """
    Return the registered domain.
    Example: shop.example.com -> example.com
    """

    hostname = urlparse(url).hostname

    if not hostname:
        return None

    extracted = tldextract.extract(hostname)

    if not extracted.domain or not extracted.suffix:
        return hostname.lower()

    return (extracted.domain + "." + extracted.suffix).lower()


def is_internal_url(url, website_domain):
    """
    Check whether a URL belongs to the merchant's registered domain.
    """

    candidate_domain = get_registered_domain(url)

    return candidate_domain == website_domain


def safe_get(url, allowed_domain=None):
    """
    Fetch a URL without automatically following redirects.
    Every redirect destination is validated before requesting it.
    """

    current_url = url

    for _ in range(MAX_REDIRECTS + 1):

        if allowed_domain and not is_internal_url(current_url, allowed_domain):
            return None

        if not validate_public_url(current_url):
            return None

        try:
            response = _get_session().get(
                current_url, timeout=REQUEST_TIMEOUT, allow_redirects=False, stream=True
            )

            if response.status_code in (301, 302, 303, 307, 308):
                location = response.headers.get("Location")
                response.close()

                if not location:
                    return None

                current_url = urljoin(current_url, location)

                if allowed_domain and not is_internal_url(current_url, allowed_domain):
                    return None

                continue

            if response.status_code >= 400:
                response.close()
                return None

            content_type = response.headers.get("Content-Type", "").lower()

            if not any(
                content_type.startswith(content_type_prefix)
                for content_type_prefix in (
                    "text/html",
                    "text/plain",
                    "application/xml",
                    "text/xml",
                )
            ):
                response.close()
                return None

            content = response.content
            final_url = response.url
            response.close()

            return {
                "url": final_url,
                "content": content,
                "status_code": response.status_code,
            }

        except requests.RequestException:
            return None

    return None


def get_robots_parser(base_url):
    """
    Read robots.txt and prepare a parser.
    """

    robots_url = urljoin(base_url, "/robots.txt")

    result = safe_get(robots_url)

    parser = RobotFileParser()
    parser.set_url(robots_url)

    if result:
        parser.parse(result["content"].decode("utf-8", errors="ignore").splitlines())
    else:
        parser.parse([])

    return parser


def get_sitemap_locations(base_url, robots_parser):
    """
    Read sitemap locations declared in robots.txt.
    Fall back to the standard sitemap.xml location.
    """

    sitemap_urls = []

    try:
        for line in robots_parser.site_maps() or []:
            sitemap_urls.append(line)
    except Exception:
        pass

    if not sitemap_urls:
        sitemap_urls.append(urljoin(base_url, "/sitemap.xml"))

    return sitemap_urls


def parse_sitemap(
    sitemap_url,
    website_domain,
    visited=None,
    depth=0,
    _visited_lock=None,
    _state=None,
):
    """
    Parse sitemap XML and support sitemap indexes.
    """

    if visited is None:
        visited = set()
    if _visited_lock is None:
        _visited_lock = Lock()
    if _state is None:
        _state = {"truncated": False}

    if depth > 2:
        return []

    sitemap_url = normalize_url(sitemap_url)

    if not sitemap_url:
        return []

    if not is_internal_url(sitemap_url, website_domain):
        return []

    with _visited_lock:
        if sitemap_url in visited:
            return []

        if len(visited) >= MAX_SITEMAP_FILES:
            _state["truncated"] = True
            return []

        visited.add(sitemap_url)

    result = safe_get(sitemap_url)

    if not result:
        return []

    try:
        root = ET.fromstring(result["content"])
    except ET.ParseError:
        return []

    namespace = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}

    discovered = []

    # Sitemap index
    if root.tag.endswith("sitemapindex"):
        child_urls = []
        for sitemap in root.findall("sm:sitemap/sm:loc", namespace):
            child_url = normalize_url(sitemap.text or "")
            if child_url and is_internal_url(child_url, website_domain):
                child_urls.append(child_url)

        child_urls = list(dict.fromkeys(child_urls))
        with _visited_lock:
            child_urls = [url for url in child_urls if url not in visited]
            remaining_files = max(0, MAX_SITEMAP_FILES - len(visited))

        if len(child_urls) > remaining_files:
            _state["truncated"] = True
        child_urls = child_urls[:remaining_files]

        if depth == 0 and child_urls:
            with ThreadPoolExecutor(
                max_workers=min(
                    MAX_CONCURRENT_SITEMAP_FETCHES,
                    len(child_urls),
                )
            ) as executor:
                child_results = executor.map(
                    lambda child_url: parse_sitemap(
                        child_url,
                        website_domain,
                        visited,
                        depth + 1,
                        _visited_lock,
                        _state,
                    ),
                    child_urls,
                )
                for child_pages in child_results:
                    discovered.extend(child_pages)
                    if len(discovered) >= MAX_SITEMAP_URLS:
                        break
        else:
            for child_url in child_urls:
                discovered.extend(
                    parse_sitemap(
                        child_url,
                        website_domain,
                        visited,
                        depth + 1,
                        _visited_lock,
                        _state,
                    )
                )
                if len(discovered) >= MAX_SITEMAP_URLS:
                    break

    # Normal URL sitemap
    elif root.tag.endswith("urlset"):

        for item in root.findall("sm:url/sm:loc", namespace):

            page_url = item.text

            if not page_url:
                continue

            normalized = normalize_url(page_url)

            if not normalized:
                continue

            if is_internal_url(normalized, website_domain):
                discovered.append(normalized)

            if len(discovered) >= MAX_SITEMAP_URLS:
                break

    return discovered


def extract_internal_links(html, page_url, website_domain):
    """Extract unique, relevant internal links from HTML."""
    soup = BeautifulSoup(html, "lxml")

    links = []
    seen_links = set()

    for anchor in soup.find_all("a", href=True):

        absolute_url = urljoin(page_url, anchor["href"])

        normalized = normalize_url(absolute_url)

        if not normalized:
            continue

        parsed = urlparse(normalized)
        path = parsed.path.lower()

        if "/cdn-cgi/" in path:
            continue

        if path.endswith(
            (".jpg", ".jpeg", ".png", ".gif", ".svg", ".pdf", ".zip", ".css", ".js")
        ):
            continue

        if normalized.lower().startswith(("mailto:", "tel:", "javascript:")):
            continue

        if not is_internal_url(normalized, website_domain):
            continue

        if normalized not in seen_links:
            seen_links.add(normalized)
            links.append(normalized)

    return links


def extract_homepage_links(homepage_url, website_domain):
    """Extract internal links from the homepage."""
    result = safe_get(homepage_url)

    if not result:
        return []

    return extract_internal_links(
        result["content"],
        result["url"],
        website_domain,
    )


def is_relevant_page(url):
    path = urlparse(url).path.lower()

    if "/cdn-cgi/" in path:
        return False

    return not path.endswith(
        (".jpg", ".jpeg", ".png", ".gif", ".svg", ".pdf", ".zip", ".css", ".js")
    )


def calculate_priority(url):
    """
    Prioritize useful merchant pages.
    """

    path = urlparse(url).path.lower()

    score = 0

    for keyword in PRIORITY_KEYWORDS:

        if keyword in path:
            score += 10

    if path in ("", "/"):
        score += 100

    if path.endswith((".pdf", ".jpg", ".png", ".zip")):
        score -= 100

    if any(item in path for item in ["logout", "cart", "session"]):
        score -= 20

    return score


def select_important_pages(discovery_result, max_pages=None):
    important_urls = []
    seen_urls = set()

    for page_url in discovery_result["pages"]:
        parsed_url = urlparse(page_url)
        canonical_url = urlunparse(
            (parsed_url.scheme, parsed_url.netloc, parsed_url.path or "/", "", "", "")
        )

        if calculate_priority(canonical_url) <= 0 or canonical_url in seen_urls:
            continue

        seen_urls.add(canonical_url)
        important_urls.append(canonical_url)

    selected_urls = (
        important_urls if max_pages is None else important_urls[:max_pages]
    )
    result = dict(discovery_result)
    result["pages"] = selected_urls
    result["selected_count"] = len(selected_urls)
    result["total_important"] = len(important_urls)
    result["truncated"] = result["truncated"] or (
        len(selected_urls) < len(important_urls)
    )

    return result


def discover_website(website_url, max_pages=MAX_PAGES, recursive=False):
    """
    Main website discovery function.

    Returns up to max_pages unique internal pages. When recursive is true,
    internal links are followed up to MAX_DISCOVERY_PAGES.
    """

    if max_pages is not None and (
        not isinstance(max_pages, int) or isinstance(max_pages, bool) or max_pages < 1
    ):
        raise ValueError("max_pages must be a positive integer or None")

    website_url = normalize_url(website_url)

    if not website_url:
        raise ValueError("Invalid website URL")

    if not validate_public_url(website_url):
        raise ValueError("Website URL is invalid or does not resolve to a public IP")

    website_domain = get_registered_domain(website_url)

    # Fetch homepage
    homepage = safe_get(
        website_url,
        allowed_domain=website_domain,
    )

    if not homepage:
        raise ValueError("Unable to access the merchant website")

    homepage_url = normalize_url(homepage["url"])

    # Read robots.txt
    robots_parser = get_robots_parser(homepage_url)

    if not robots_parser.can_fetch(USER_AGENT, homepage_url):
        raise ValueError("Crawling the homepage is disallowed by robots.txt")

    # Sitemap discovery
    sitemap_urls = get_sitemap_locations(homepage_url, robots_parser)

    sitemap_pages = []
    visited_sitemaps = set()
    sitemap_state = {"truncated": False}
    sitemap_lock = Lock()

    for sitemap_url in sitemap_urls:

        sitemap_pages.extend(
            parse_sitemap(
                sitemap_url,
                website_domain,
                visited=visited_sitemaps,
                _visited_lock=sitemap_lock,
                _state=sitemap_state,
            )
        )

        if len(sitemap_pages) >= MAX_SITEMAP_URLS:
            break

    if recursive:
        page_limit = min(
            max_pages if max_pages is not None else MAX_DISCOVERY_PAGES,
            MAX_DISCOVERY_PAGES,
        )
        initial_pages = list(
            dict.fromkeys(
                page_url
                for page_url in [homepage_url] + sitemap_pages
                if is_relevant_page(page_url)
            )
        )
        pending_pages = deque(initial_pages)
        discovered_urls = set(initial_pages)
        allowed_pages = []
        visited_pages = set()

        while pending_pages and len(allowed_pages) < page_limit:
            page_url = pending_pages.popleft()

            if page_url in visited_pages:
                continue

            visited_pages.add(page_url)

            if not is_relevant_page(page_url):
                continue

            if not robots_parser.can_fetch(USER_AGENT, page_url):
                continue

            allowed_pages.append(page_url)

            if page_url == homepage_url:
                page_result = homepage
            else:
                page_result = safe_get(
                    page_url,
                    allowed_domain=website_domain,
                )

            if not page_result:
                continue

            final_page_url = normalize_url(page_result["url"])
            if (
                not final_page_url
                or not is_internal_url(final_page_url, website_domain)
                or not robots_parser.can_fetch(USER_AGENT, final_page_url)
            ):
                continue

            for linked_url in extract_internal_links(
                page_result["content"],
                final_page_url,
                website_domain,
            ):
                if linked_url not in discovered_urls:
                    discovered_urls.add(linked_url)
                    pending_pages.append(linked_url)

        allowed_pages.sort(key=calculate_priority, reverse=True)
        selected_pages = allowed_pages
        total_discovered = len(discovered_urls)
        total_allowed = len(allowed_pages)
        truncated = bool(pending_pages) or sitemap_state["truncated"]
    else:
        navigation_links = extract_homepage_links(homepage_url, website_domain)

        all_pages = list(
            dict.fromkeys([homepage_url] + sitemap_pages + navigation_links)
        )
        all_pages = [page_url for page_url in all_pages if is_relevant_page(page_url)]

        allowed_pages = [
            page_url
            for page_url in all_pages
            if robots_parser.can_fetch(USER_AGENT, page_url)
        ]
        allowed_pages.sort(key=calculate_priority, reverse=True)
        selected_pages = (
            allowed_pages if max_pages is None else allowed_pages[:max_pages]
        )
        total_discovered = len(all_pages)
        total_allowed = len(allowed_pages)
        truncated = (
            len(selected_pages) < len(allowed_pages) or sitemap_state["truncated"]
        )

    return {
        "website": homepage_url,
        "registered_domain": website_domain,
        "total_discovered": total_discovered,
        "total_allowed": total_allowed,
        "selected_count": len(selected_pages),
        "pages": selected_pages,
        "truncated": truncated,
    }
