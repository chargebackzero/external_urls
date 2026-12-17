from concurrent.futures import ThreadPoolExecutor
import http.client
import re
import socket

from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from crawler.website_discovery import (
    normalize_url,
    resolve_public_ip,
)

MAX_REDIRECTS = 5
MAX_CONCURRENT_URL_INSPECTIONS = 8
REQUEST_TIMEOUT = (5, 10)
MAX_RESPONSE_HEADER_BYTES = 64 * 1024
MAX_EXTERNAL_PAGE_BYTES = 512 * 1024
MAX_PAGE_TEXT_CHARS = 1000
REDIRECT_STATUS_CODES = {301, 302, 303, 307, 308}
SOCIAL_MEDIA_DOMAINS = {
    "facebook.com",
    "fb.com",
    "fb.me",
    "messenger.com",
    "instagram.com",
    "linkedin.com",
    "lnkd.in",
    "whatsapp.com",
    "wa.me",
    "x.com",
    "twitter.com",
    "tiktok.com",
    "youtube.com",
    "youtu.be",
    "pinterest.com",
    "snapchat.com",
    "threads.net",
    "reddit.com",
    "telegram.org",
    "t.me",
    "discord.com",
    "discord.gg",
    "twitch.tv",
    "tumblr.com",
    "vk.com",
    "bsky.app",
    "bluesky.com",
    "wechat.com",
    "weixin.qq.com",
    "line.me",
}
CONTENT_SIGNALS = {
    "gambling": (
        "gambling",
        "casino",
        "sportsbook",
        "sports betting",
        "betting",
        "wager",
        "poker",
        "slot machine",
        "slots",
        "lottery",
        "bingo",
        "jackpot",
    ),
    "gaming": (
        "video game",
        "video games",
        "gaming",
        "game download",
        "gameplay",
        "online game",
        "online games",
        "playstation",
        "xbox",
        "steam games",
        "game store",
    ),
    "potentially_unwanted": (
        "adult content",
        "pornography",
        "porn",
        "malware",
        "phishing",
        "cracked software",
        "illegal download",
        "pirated",
    ),
}

USER_AGENT = "ExternalLinkDetectionBot/1.0"


class _HeaderLimitReader:
    def __init__(self, stream, max_bytes):
        self.stream = stream
        self.max_bytes = max_bytes
        self.bytes_read = 0

    def readline(self, size=-1):
        remaining = self.max_bytes - self.bytes_read

        if remaining < 0:
            raise http.client.HTTPException("Response headers exceed the size limit")

        read_limit = remaining + 1
        if size >= 0:
            read_limit = min(size, read_limit)

        line = self.stream.readline(read_limit)
        self.bytes_read += len(line)

        if self.bytes_read > self.max_bytes:
            raise http.client.HTTPException("Response headers exceed the size limit")

        return line


class _LimitedHTTPResponse(http.client.HTTPResponse):
    def begin(self):
        original_stream = self.fp
        self.fp = _HeaderLimitReader(original_stream, MAX_RESPONSE_HEADER_BYTES)

        try:
            super().begin()
        finally:
            self.fp = original_stream


class _PinnedHTTPConnection(http.client.HTTPConnection):
    response_class = _LimitedHTTPResponse

    def __init__(self, host, port, pinned_ip, connect_timeout, read_timeout):
        self.pinned_ip = pinned_ip
        self.connect_timeout = connect_timeout
        super().__init__(host, port, timeout=read_timeout)

    def connect(self):
        self.sock = socket.create_connection(
            (self.pinned_ip, self.port),
            timeout=self.connect_timeout,
            source_address=self.source_address,
        )
        self.sock.settimeout(self.timeout)


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    response_class = _LimitedHTTPResponse

    def __init__(self, host, port, pinned_ip, connect_timeout, read_timeout):
        self.pinned_ip = pinned_ip
        self.connect_timeout = connect_timeout
        super().__init__(host, port, timeout=read_timeout)

    def connect(self):
        raw_socket = socket.create_connection(
            (self.pinned_ip, self.port),
            timeout=self.connect_timeout,
            source_address=self.source_address,
        )
        wrapped = False

        try:
            raw_socket.settimeout(self.connect_timeout)
            self.sock = self._context.wrap_socket(raw_socket, server_hostname=self.host)
            wrapped = True
            self.sock.settimeout(self.timeout)
        finally:
            if not wrapped:
                raw_socket.close()


def _send_request(url, pinned_ip, read_body=False):
    parsed = urlparse(url)
    hostname = parsed.hostname.encode("idna").decode("ascii")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)

    if parsed.scheme == "https":
        connection = _PinnedHTTPSConnection(
            hostname, port, pinned_ip, REQUEST_TIMEOUT[0], REQUEST_TIMEOUT[1]
        )
    else:
        connection = _PinnedHTTPConnection(
            hostname, port, pinned_ip, REQUEST_TIMEOUT[0], REQUEST_TIMEOUT[1]
        )

    host_header = f"[{hostname}]" if ":" in hostname else hostname
    default_port = 443 if parsed.scheme == "https" else 80
    if port != default_port:
        host_header = f"{host_header}:{port}"

    request_target = parsed.path or "/"
    if parsed.query:
        request_target = f"{request_target}?{parsed.query}"

    response = None

    try:
        connection.request(
            "GET",
            request_target,
            headers={
                "Connection": "close",
                "Host": host_header,
                "User-Agent": USER_AGENT,
            },
        )
        response = connection.getresponse()

        response_data = {
            "status_code": response.status,
            "location": response.getheader("Location"),
            "content_type": response.getheader("Content-Type"),
        }
        if (
            read_body
            and response.status not in REDIRECT_STATUS_CODES
            and response_data["content_type"]
            and response_data["content_type"].split(";", 1)[0].strip().lower()
            in ("text/html", "application/xhtml+xml", "text/plain")
        ):
            content = response.read(MAX_EXTERNAL_PAGE_BYTES + 1)
            response_data["body"] = content[:MAX_EXTERNAL_PAGE_BYTES]
            response_data["content_truncated"] = (
                len(content) > MAX_EXTERNAL_PAGE_BYTES
            )

        return response_data
    finally:
        if response is not None:
            response.close()
        connection.close()


def is_social_media_url(url):
    try:
        hostname = (urlparse(url).hostname or "").lower().rstrip(".")
    except (TypeError, ValueError):
        return False

    return any(
        hostname == domain or hostname.endswith("." + domain)
        for domain in SOCIAL_MEDIA_DOMAINS
    )


def _extract_page_info(content, content_type, content_truncated=False):
    page_info = {
        "title": None,
        "description": None,
        "text_excerpt": None,
        "content_truncated": content_truncated,
    }

    if content is None:
        return page_info

    decoded_content = content.decode("utf-8", errors="replace")
    soup = BeautifulSoup(decoded_content, "lxml")
    content_type = (content_type or "").split(";", 1)[0].strip().lower()

    if content_type != "text/plain":
        title = soup.title.get_text(" ", strip=True) if soup.title else None
        description = soup.find("meta", attrs={"name": re.compile("^description$", re.I)})
        if description is None:
            description = soup.find(
                "meta", attrs={"property": re.compile("^og:description$", re.I)}
            )
        page_info["title"] = title or None
        page_info["description"] = (
            description.get("content", "").strip() if description else None
        ) or None

    for element in soup(["script", "style", "noscript", "svg"]):
        element.decompose()

    page_text = soup.get_text(" ", strip=True)
    page_info["text_excerpt"] = page_text[:MAX_PAGE_TEXT_CHARS] or None
    return page_info


def _classify_external_url(url, page_info, anchor_text=None, original_url=None):
    if is_social_media_url(url) or is_social_media_url(original_url or ""):
        return {
            "risk_categories": ["social_media"],
            "flagged": False,
            "matched_terms": {},
        }

    text_to_check = " ".join(
        value
        for value in (
            url,
            original_url or "",
            anchor_text or "",
            page_info.get("title") or "",
            page_info.get("description") or "",
            page_info.get("text_excerpt") or "",
        )
        if value
    ).lower()

    matched_terms = {}
    for category, terms in CONTENT_SIGNALS.items():
        matches = [
            term
            for term in terms
            if re.search(
                r"(?<!\w)" + re.escape(term) + r"(?!\w)",
                text_to_check,
            )
        ]
        if matches:
            matched_terms[category] = matches

    return {
        "risk_categories": list(matched_terms) or ["other"],
        "flagged": bool(matched_terms),
        "matched_terms": matched_terms,
    }


def _describe_page_purpose(page_info, risk_categories, matched_terms, scrape_status):
    if scrape_status != "completed":
        return "The page purpose could not be determined from available content."

    if "potentially_unwanted" in risk_categories:
        terms = ", ".join(matched_terms.get("potentially_unwanted", []))
        return f"The page contains potentially unwanted signals: {terms}."

    if "gambling" in risk_categories:
        gambling_terms = matched_terms.get("gambling", [])
        gambling_terms = [
            term
            for term in gambling_terms
            if not any(
                term != phrase and term in phrase
                for phrase in gambling_terms
            )
        ][:3]
        terms = ", ".join(gambling_terms)
        return f"Online gambling destination featuring {terms}."

    if "gaming" in risk_categories:
        gaming_terms = ", ".join(matched_terms.get("gaming", [])[:3])
        return f"Gaming-related page featuring {gaming_terms}."

    title = page_info.get("title") or ""
    description = page_info.get("description") or ""
    text = " ".join((title, description, page_info.get("text_excerpt") or "")).lower()
    registration_terms = ("register", "registration", "enroll", "enrol", "sign up")

    if (
        "form" in text
        and any(term in text for term in registration_terms)
        and ("workshop" in text or "event" in text)
    ):
        event_name = title.split(":", 1)[0].strip(" :-")
        if event_name.isupper():
            event_name = event_name.title()
        if event_name:
            return (
                f"Registration form for {event_name}; "
                "collects attendee details and provides event information."
            )
        return (
            "Event registration form that collects attendee details "
            "and provides event information."
        )

    summary = description or title
    if summary:
        summary = re.split(r"(?<=[.!?])\s+", summary.strip(), maxsplit=1)[0]
        if len(summary) > 160:
            summary = summary[:157].rsplit(" ", 1)[0] + "..."
        return f"Page description: {summary}"

    return "The page content does not clearly state its purpose."


def inspect_external_url(external_url, include_content=False):
    """
    Inspect an external URL and manually track its redirect chain.

    Page content is read only when requested, and is bounded by the configured
    response-size limit. Reachability is not a safety verdict.
    """

    result = {
        "original_url": external_url,
        "reachable": False,
        "http_status": None,
        "http_success": None,
        "redirect_chain": [],
        "final_url": None,
        "content_type": None,
        "inspection_status": "pending",
        "error": None,
    }
    if include_content:
        result["page_info"] = _extract_page_info(None, None)
        result["scrape_status"] = "not_available"

    try:
        if not isinstance(external_url, str):
            result["inspection_status"] = "invalid_url"
            result["error"] = "URL is not a valid HTTP/HTTPS URL"
            return result

        try:
            parsed = urlparse(external_url.strip())

            if parsed.username is not None or parsed.password is not None:
                result["inspection_status"] = "invalid_url"
                result["error"] = "URLs containing credentials are not allowed"
                return result

            current_url = normalize_url(external_url)
        except (TypeError, ValueError):
            current_url = None

        if not current_url:
            result["inspection_status"] = "invalid_url"
            result["error"] = "URL is not a valid HTTP/HTTPS URL"
            return result

        visited_urls = set()

        for redirect_count in range(MAX_REDIRECTS + 1):
            if current_url in visited_urls:
                result["inspection_status"] = "redirect_loop"
                result["error"] = "Redirect loop detected"
                result["final_url"] = current_url
                return result

            visited_urls.add(current_url)
            result["final_url"] = current_url

            pinned_ip = resolve_public_ip(current_url)

            if not pinned_ip:
                result["inspection_status"] = "blocked_url"
                result["error"] = (
                    "URL did not resolve exclusively to public IP addresses"
                )
                return result

            should_read_body = include_content and not is_social_media_url(current_url)
            if should_read_body:
                response = _send_request(current_url, pinned_ip, read_body=True)
            else:
                response = _send_request(current_url, pinned_ip)
            result["reachable"] = True
            result["http_status"] = response["status_code"]
            result["http_success"] = 200 <= response["status_code"] < 400
            result["content_type"] = response["content_type"]

            if response["status_code"] not in REDIRECT_STATUS_CODES:
                if include_content:
                    body = response.get("body")
                    if is_social_media_url(current_url):
                        result["scrape_status"] = "skipped_social_media"
                    elif body is not None:
                        result["page_info"] = _extract_page_info(
                            body,
                            response["content_type"],
                            response.get("content_truncated", False),
                        )
                        result["scrape_status"] = "completed"
                    else:
                        result["scrape_status"] = "unsupported_content_type"
                result["inspection_status"] = "completed"
                return result

            location = response["location"]

            if not location:
                result["inspection_status"] = "redirect_without_location"
                result["error"] = "Redirect response did not contain Location"
                return result

            try:
                redirect_url = urljoin(current_url, location)
                parsed_redirect = urlparse(redirect_url)
                if (
                    parsed_redirect.username is not None
                    or parsed_redirect.password is not None
                ):
                    next_url = None
                else:
                    next_url = normalize_url(redirect_url)
            except (TypeError, ValueError):
                next_url = None

            if not next_url:
                result["inspection_status"] = "invalid_redirect"
                result["error"] = "Redirect destination is not a valid HTTP/HTTPS URL"
                return result

            if redirect_count >= MAX_REDIRECTS:
                result["inspection_status"] = "max_redirects_exceeded"
                result["error"] = "Maximum redirect limit reached"
                return result

            result["redirect_chain"].append(
                {
                    "status_code": response["status_code"],
                    "from_url": current_url,
                    "to_url": next_url,
                }
            )

            current_url = next_url

    except (socket.timeout, TimeoutError):
        result["inspection_status"] = "timeout"
        result["error"] = "Request timed out"

    except (http.client.HTTPException, OSError) as error:
        result["inspection_status"] = "request_failed"
        result["error"] = str(error)

    except (ValueError, TypeError) as error:
        result["inspection_status"] = "invalid_url"
        result["error"] = str(error)

    return result


def inspect_external_urls(
    external_links,
    *,
    scrape_content=False,
    skip_social_media=False,
):
    """
    Inspect all extracted external links.

    Each item should contain an external_url field.
    """

    validated_links = []

    for index, link in enumerate(external_links):
        if not isinstance(link, dict):
            raise TypeError(f"External link at index {index} must be a mapping")

        external_url = link.get("external_url")

        if not isinstance(external_url, str) or not external_url.strip():
            raise ValueError(f"External link at index {index} is missing external_url")

        validated_links.append(link)

    def inspect_link(link):
        if skip_social_media and is_social_media_url(link["external_url"]):
            inspection = {
                "original_url": link["external_url"],
                "reachable": False,
                "http_status": None,
                "http_success": None,
                "redirect_chain": [],
                "final_url": link["external_url"],
                "content_type": None,
                "inspection_status": "skipped_social_media",
                "error": None,
                "page_info": _extract_page_info(None, None),
                "scrape_status": "skipped_social_media",
            }
        else:
            if scrape_content:
                inspection = inspect_external_url(
                    link["external_url"],
                    include_content=True,
                )
            else:
                inspection = inspect_external_url(link["external_url"])

        if scrape_content:
            page_info = inspection["page_info"]
            anchor_texts = link.get("anchor_texts")
            if not isinstance(anchor_texts, (list, tuple)):
                anchor_texts = [link.get("anchor_text")]
            classification = _classify_external_url(
                inspection.get("final_url") or link["external_url"],
                page_info,
                " ".join(text for text in anchor_texts if isinstance(text, str)),
                original_url=link["external_url"],
            )
            inspection.update(classification)
            inspection["purpose"] = _describe_page_purpose(
                page_info,
                classification["risk_categories"],
                classification["matched_terms"],
                inspection["scrape_status"],
            )

        inspection["source_page_url"] = link.get("source_page_url")
        inspection["anchor_text"] = link.get("anchor_text")
        if "source_page_urls" in link:
            inspection["source_page_urls"] = link["source_page_urls"]
        if "anchor_texts" in link:
            inspection["anchor_texts"] = link["anchor_texts"]
        return inspection

    if validated_links:
        with ThreadPoolExecutor(
            max_workers=min(
                MAX_CONCURRENT_URL_INSPECTIONS,
                len(validated_links),
            )
        ) as executor:
            inspection_results = list(executor.map(inspect_link, validated_links))
    else:
        inspection_results = []

    return {
        "total_urls_inspected": len(inspection_results),
        "inspection_results": inspection_results,
    }
