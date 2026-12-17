import http.client
import io
import socket
import ssl
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from analysis import external_url_inspector
from crawler import website_discovery

PUBLIC_IP = "93.184.216.34"
START_URL = "https://public.example/start"


def response(status_code, location=None, content_type=None):
    return {
        "status_code": status_code,
        "location": location,
        "content_type": content_type,
    }


class FakeSocket:
    def __init__(self):
        self.timeout = None
        self.closed = False

    def settimeout(self, timeout):
        self.timeout = timeout

    def close(self):
        self.closed = True


class TrackingStream:
    def __init__(self, content):
        self.stream = io.BytesIO(content)
        self.requested_sizes = []

    def readline(self, size=-1):
        self.requested_sizes.append(size)
        return self.stream.readline(size)


class ExternalUrlInspectorTests(unittest.TestCase):
    def inspect_with_transport(
        self,
        responses,
        external_url=START_URL,
        resolver=None,
    ):
        requests = []
        pending_responses = iter(responses)

        def send_request(url, pinned_ip):
            requests.append((url, pinned_ip))
            result = next(pending_responses)
            if isinstance(result, BaseException):
                raise result
            return result

        if resolver is None:
            resolver = lambda _: PUBLIC_IP

        with (
            patch.object(
                external_url_inspector, "resolve_public_ip", side_effect=resolver
            ),
            patch.object(
                external_url_inspector, "_send_request", side_effect=send_request
            ),
        ):
            result = external_url_inspector.inspect_external_url(external_url)

        return result, requests

    def test_normal_http_response(self):
        result, requests = self.inspect_with_transport(
            [response(200, content_type="text/html; charset=UTF-8")]
        )

        self.assertEqual(result["inspection_status"], "completed")
        self.assertTrue(result["reachable"])
        self.assertEqual(result["http_status"], 200)
        self.assertTrue(result["http_success"])
        self.assertEqual(result["content_type"], "text/html; charset=UTF-8")
        self.assertEqual(requests, [(START_URL, PUBLIC_IP)])

    def test_scrape_extracts_page_details_and_flags_gambling_signals(self):
        body = (
            b"<html><head><title>Example Casino</title>"
            b'<meta name="description" content="Sports betting and poker">'
            b"</head><body>Play slots here</body></html>"
        )

        with (
            patch.object(
                external_url_inspector,
                "resolve_public_ip",
                return_value=PUBLIC_IP,
            ),
            patch.object(
                external_url_inspector,
                "_send_request",
                return_value={
                    "status_code": 200,
                    "location": None,
                    "content_type": "text/html; charset=UTF-8",
                    "body": body,
                    "content_truncated": False,
                },
            ) as send_request,
        ):
            result = external_url_inspector.inspect_external_urls(
                [
                    {
                        "external_url": START_URL,
                        "anchor_text": "Visit this site",
                    }
                ],
                scrape_content=True,
                skip_social_media=True,
            )

        inspection = result["inspection_results"][0]
        self.assertEqual(
            inspection["page_info"],
            {
                "title": "Example Casino",
                "description": "Sports betting and poker",
                "text_excerpt": "Example Casino Play slots here",
                "content_truncated": False,
            },
        )
        self.assertEqual(inspection["risk_categories"], ["gambling"])
        self.assertEqual(
            inspection["matched_terms"]["gambling"],
            ["casino", "sports betting", "betting", "poker", "slots"],
        )
        self.assertTrue(inspection["flagged"])
        self.assertEqual(
            inspection["purpose"],
            "Online gambling destination featuring casino, sports betting, poker.",
        )
        self.assertNotIn("use it", inspection["purpose"].lower())
        self.assertNotIn("try", inspection["purpose"].lower())
        send_request.assert_called_once_with(START_URL, PUBLIC_IP, read_body=True)

    def test_scraped_registration_form_gets_a_concise_purpose(self):
        body = (
            b"<html><head><title>ARTIFICIAL INTELLIGENCE &amp; CODING WORKSHOP "
            b": AET WEBSITE ENROLL</title></head><body>"
            b"Please fill in the form to register free. "
            b"The link will be sent to your email.</body></html>"
        )
        with (
            patch.object(
                external_url_inspector,
                "resolve_public_ip",
                return_value=PUBLIC_IP,
            ),
            patch.object(
                external_url_inspector,
                "_send_request",
                return_value={
                    "status_code": 200,
                    "location": None,
                    "content_type": "text/html",
                    "body": body,
                    "content_truncated": False,
                },
            ),
        ):
            result = external_url_inspector.inspect_external_urls(
                [{"external_url": "https://forms.example/workshop"}],
                scrape_content=True,
            )

        self.assertEqual(
            result["inspection_results"][0]["purpose"],
            "Registration form for Artificial Intelligence & Coding Workshop; "
            "collects attendee details and provides event information.",
        )

    def test_social_media_urls_are_returned_without_inspection_or_scraping(self):
        social_url = "https://www.instagram.com/brand/"
        with (
            patch.object(external_url_inspector, "resolve_public_ip") as resolve,
            patch.object(external_url_inspector, "_send_request") as send_request,
        ):
            result = external_url_inspector.inspect_external_urls(
                [{"external_url": social_url}],
                scrape_content=True,
                skip_social_media=True,
            )

        inspection = result["inspection_results"][0]
        self.assertEqual(inspection["inspection_status"], "skipped_social_media")
        self.assertEqual(inspection["scrape_status"], "skipped_social_media")
        self.assertEqual(inspection["risk_categories"], ["social_media"])
        self.assertFalse(inspection["flagged"])
        resolve.assert_not_called()
        send_request.assert_not_called()

    def test_scrape_classifies_gaming_and_potentially_unwanted_content(self):
        def send_request(url, pinned_ip, read_body=False):
            page_body = (
                b"<html><title>Gaming site</title>"
                b"<body>Video games and gameplay</body></html>"
                if "games.example" in url
                else b"<html><title>Phishing notice</title>"
                b"<body>Protect yourself from phishing</body></html>"
            )
            return {
                "status_code": 200,
                "location": None,
                "content_type": "text/html",
                "body": page_body,
                "content_truncated": False,
            }

        with (
            patch.object(
                external_url_inspector,
                "resolve_public_ip",
                return_value=PUBLIC_IP,
            ),
            patch.object(
                external_url_inspector,
                "_send_request",
                side_effect=send_request,
            ),
        ):
            result = external_url_inspector.inspect_external_urls(
                [
                    {"external_url": "https://games.example/"},
                    {"external_url": "https://warning.example/"},
                ],
                scrape_content=True,
                skip_social_media=True,
            )

        gaming, unwanted = result["inspection_results"]
        self.assertEqual(gaming["risk_categories"], ["gaming"])
        self.assertTrue(gaming["flagged"])
        self.assertEqual(
            unwanted["risk_categories"],
            ["potentially_unwanted"],
        )
        self.assertTrue(unwanted["flagged"])

    def test_scrape_body_is_capped_by_the_transport(self):
        body = b"<html><body>" + b"x" * (
            external_url_inspector.MAX_EXTERNAL_PAGE_BYTES + 50
        )
        fake_response = Mock()
        fake_response.status = 200
        fake_response.getheader.side_effect = [None, "text/html"]
        fake_response.read.return_value = body[
            : external_url_inspector.MAX_EXTERNAL_PAGE_BYTES + 1
        ]
        fake_connection = Mock()
        fake_connection.getresponse.return_value = fake_response

        with patch.object(
            external_url_inspector,
            "_PinnedHTTPConnection",
            return_value=fake_connection,
        ):
            result = external_url_inspector._send_request(
                "http://public.example/path",
                PUBLIC_IP,
                read_body=True,
            )

        self.assertEqual(
            len(result["body"]),
            external_url_inspector.MAX_EXTERNAL_PAGE_BYTES,
        )
        self.assertTrue(result["content_truncated"])
        fake_response.read.assert_called_once_with(
            external_url_inspector.MAX_EXTERNAL_PAGE_BYTES + 1
        )

    def test_http_error_response_is_recorded(self):
        result, _ = self.inspect_with_transport(
            [response(404, content_type="text/html")]
        )

        self.assertEqual(result["inspection_status"], "completed")
        self.assertTrue(result["reachable"])
        self.assertEqual(result["http_status"], 404)
        self.assertFalse(result["http_success"])

    def test_single_redirect(self):
        result, requests = self.inspect_with_transport(
            [response(301, location="/final"), response(200, content_type="text/html")]
        )

        self.assertEqual(result["inspection_status"], "completed")
        self.assertEqual(result["final_url"], "https://public.example/final")
        self.assertEqual(result["http_status"], 200)
        self.assertEqual(len(result["redirect_chain"]), 1)
        self.assertEqual(len(requests), 2)

    def test_permanent_308_redirect_is_followed(self):
        result, requests = self.inspect_with_transport(
            [response(308, location="/final"), response(200, content_type="text/html")]
        )

        self.assertEqual(result["inspection_status"], "completed")
        self.assertEqual(result["final_url"], "https://public.example/final")
        self.assertEqual(len(result["redirect_chain"]), 1)
        self.assertEqual(len(requests), 2)

    def test_http_to_https_redirect(self):
        result, requests = self.inspect_with_transport(
            [
                response(301, location="https://secure.example/final"),
                response(200, content_type="text/html"),
            ],
            external_url="http://public.example/start",
        )

        self.assertEqual(result["inspection_status"], "completed")
        self.assertEqual(result["final_url"], "https://secure.example/final")
        self.assertEqual(
            requests,
            [
                ("http://public.example/start", PUBLIC_IP),
                ("https://secure.example/final", PUBLIC_IP),
            ],
        )

    def test_multiple_redirects(self):
        result, requests = self.inspect_with_transport(
            [
                response(301, location="https://second.example/step"),
                response(302, location="/final"),
                response(200),
            ]
        )

        self.assertEqual(result["inspection_status"], "completed")
        self.assertEqual(result["final_url"], "https://second.example/final")
        self.assertEqual(len(result["redirect_chain"]), 2)
        self.assertEqual(len(requests), 3)

    def test_redirect_loop(self):
        result, requests = self.inspect_with_transport(
            [response(302, location="/next"), response(302, location="/start")]
        )

        self.assertEqual(result["inspection_status"], "redirect_loop")
        self.assertEqual(result["final_url"], START_URL)
        self.assertEqual(len(requests), 2)

    def test_redirect_to_private_ipv4_is_blocked_before_request(self):
        result, requests = self.inspect_with_transport(
            [response(302, location="http://10.0.0.8/private")],
            resolver=lambda url: (None if "10.0.0.8" in url else PUBLIC_IP),
        )

        self.assertEqual(result["inspection_status"], "blocked_url")
        self.assertEqual(result["final_url"], "http://10.0.0.8/private")
        self.assertEqual(len(requests), 1)

    def test_redirect_to_loopback_ip_is_blocked_before_request(self):
        result, requests = self.inspect_with_transport(
            [response(302, location="http://127.0.0.1/private")],
            resolver=lambda url: (None if "127.0.0.1" in url else PUBLIC_IP),
        )

        self.assertEqual(result["inspection_status"], "blocked_url")
        self.assertEqual(result["final_url"], "http://127.0.0.1/private")
        self.assertEqual(len(requests), 1)

    def test_maximum_redirect_limit(self):
        result, requests = self.inspect_with_transport(
            [
                response(302, location="/second"),
                response(302, location="/third"),
                response(302, location="/fourth"),
                response(302, location="/fifth"),
                response(302, location="/sixth"),
                response(302, location="/seventh"),
            ]
        )

        self.assertEqual(result["inspection_status"], "max_redirects_exceeded")
        self.assertEqual(len(requests), 6)
        self.assertEqual(len(result["redirect_chain"]), 5)

    def test_invalid_url_does_not_resolve_or_request(self):
        with (
            patch.object(external_url_inspector, "resolve_public_ip") as resolve,
            patch.object(external_url_inspector, "_send_request") as send,
        ):
            result = external_url_inspector.inspect_external_url(
                "ftp://public.example/file"
            )

        self.assertEqual(result["inspection_status"], "invalid_url")
        resolve.assert_not_called()
        send.assert_not_called()

    def test_credential_url_is_rejected(self):
        with (
            patch.object(external_url_inspector, "resolve_public_ip") as resolve,
            patch.object(external_url_inspector, "_send_request") as send,
        ):
            result = external_url_inspector.inspect_external_url(
                "https://user:password@public.example/"
            )

        self.assertEqual(result["inspection_status"], "invalid_url")
        self.assertIn("credentials", result["error"])
        resolve.assert_not_called()
        send.assert_not_called()

    def test_timeout_is_recorded(self):
        result, requests = self.inspect_with_transport([socket.timeout("timed out")])

        self.assertEqual(result["inspection_status"], "timeout")
        self.assertEqual(result["error"], "Request timed out")
        self.assertEqual(len(requests), 1)

    def test_connection_failure_is_recorded(self):
        result, requests = self.inspect_with_transport([OSError("connection failed")])

        self.assertEqual(result["inspection_status"], "request_failed")
        self.assertIn("connection failed", result["error"])
        self.assertEqual(len(requests), 1)

    def test_redirect_without_location(self):
        result, _ = self.inspect_with_transport([response(302)])

        self.assertEqual(result["inspection_status"], "redirect_without_location")
        self.assertEqual(result["http_status"], 302)

    def test_invalid_input_to_bulk_inspection(self):
        with self.assertRaises(ValueError):
            external_url_inspector.inspect_external_urls(
                [{"source_page_url": "https://merchant.example/"}]
            )

        with self.assertRaises(TypeError):
            external_url_inspector.inspect_external_urls([None])

    def test_bulk_inspection_runs_concurrently_and_preserves_input_order(self):
        links = [
            {"external_url": "https://first.example/"},
            {"external_url": "https://second.example/"},
        ]
        barrier = threading.Barrier(2)

        def fake_inspect(url):
            barrier.wait(timeout=2)
            return {"original_url": url}

        with patch.object(
            external_url_inspector,
            "inspect_external_url",
            side_effect=fake_inspect,
        ):
            result = external_url_inspector.inspect_external_urls(links)

        self.assertEqual(
            [
                item["original_url"]
                for item in result["inspection_results"]
            ],
            [link["external_url"] for link in links],
        )

    def test_dns_resolution_returns_the_address_to_pin(self):
        address_info = [
            (
                socket.AF_INET,
                socket.SOCK_STREAM,
                socket.IPPROTO_TCP,
                "",
                (PUBLIC_IP, 443),
            )
        ]

        with patch.object(
            website_discovery.socket, "getaddrinfo", return_value=address_info
        ) as getaddrinfo:
            pinned_ip = website_discovery.resolve_public_ip("https://public.example/")

        self.assertEqual(pinned_ip, PUBLIC_IP)
        getaddrinfo.assert_called_once()

    def test_public_ipv4_literal_is_accepted(self):
        with patch.object(website_discovery.socket, "getaddrinfo") as resolver:
            pinned_ip = website_discovery.resolve_public_ip("https://8.8.8.8/")

        self.assertEqual(pinned_ip, "8.8.8.8")
        resolver.assert_not_called()

    def test_public_ipv6_literal_is_accepted(self):
        with patch.object(website_discovery.socket, "getaddrinfo") as resolver:
            pinned_ip = website_discovery.resolve_public_ip(
                "https://[2606:4700:4700::1111]/"
            )

        self.assertEqual(pinned_ip, "2606:4700:4700::1111")
        resolver.assert_not_called()

    def test_ipv4_mapped_ipv6_is_normalized_to_ipv4(self):
        with patch.object(website_discovery.socket, "getaddrinfo") as resolver:
            pinned_ip = website_discovery.resolve_public_ip("https://[::ffff:8.8.8.8]/")

        self.assertEqual(pinned_ip, "8.8.8.8")
        resolver.assert_not_called()

    def test_private_ipv4_is_rejected(self):
        self.assertIsNone(website_discovery.resolve_public_ip("http://10.0.0.1/"))

    def test_loopback_ipv4_is_rejected(self):
        self.assertIsNone(website_discovery.resolve_public_ip("http://127.0.0.1/"))

    def test_private_ipv6_is_rejected(self):
        self.assertIsNone(website_discovery.resolve_public_ip("http://[fd00::1]/"))

    def test_dns_resolution_rejects_mixed_public_and_private_answers(self):
        address_info = [
            (
                socket.AF_INET,
                socket.SOCK_STREAM,
                socket.IPPROTO_TCP,
                "",
                (PUBLIC_IP, 443),
            ),
            (
                socket.AF_INET,
                socket.SOCK_STREAM,
                socket.IPPROTO_TCP,
                "",
                ("10.0.0.1", 443),
            ),
        ]

        with patch.object(
            website_discovery.socket, "getaddrinfo", return_value=address_info
        ):
            pinned_ip = website_discovery.resolve_public_ip("https://public.example/")

        self.assertIsNone(pinned_ip)

    def test_redirect_to_mixed_public_and_private_dns_is_blocked(self):
        result, requests = self.inspect_with_transport(
            [response(302, location="https://mixed.example/private")],
            resolver=lambda url: (None if "mixed.example" in url else PUBLIC_IP),
        )

        self.assertEqual(result["inspection_status"], "blocked_url")
        self.assertEqual(len(requests), 1)

    def test_empty_dns_results_are_rejected(self):
        with patch.object(website_discovery.socket, "getaddrinfo", return_value=[]):
            pinned_ip = website_discovery.resolve_public_ip("https://public.example/")

        self.assertIsNone(pinned_ip)

    def test_multicast_addresses_are_rejected(self):
        for url in (
            "http://224.0.0.1/",
            "http://[ff02::1]/",
            "http://[::ffff:224.0.0.1]/",
        ):
            with self.subTest(url=url):
                self.assertIsNone(website_discovery.resolve_public_ip(url))

    def test_reserved_ipv4_is_rejected(self):
        self.assertIsNone(website_discovery.resolve_public_ip("http://240.0.0.1/"))

    def test_http_connection_uses_pinned_ip_not_hostname(self):
        fake_socket = FakeSocket()
        connection = external_url_inspector._PinnedHTTPConnection(
            "public.example", 80, PUBLIC_IP, connect_timeout=5, read_timeout=10
        )

        with patch.object(
            external_url_inspector.socket, "create_connection", return_value=fake_socket
        ) as create_connection:
            connection.connect()

        create_connection.assert_called_once_with(
            (PUBLIC_IP, 80), timeout=5, source_address=None
        )
        self.assertEqual(connection.host, "public.example")
        self.assertEqual(fake_socket.timeout, 10)
        connection.close()
        self.assertTrue(fake_socket.closed)

    def test_https_connection_uses_pinned_ip_and_original_tls_hostname(self):
        raw_socket = FakeSocket()
        tls_socket = FakeSocket()
        connection = external_url_inspector._PinnedHTTPSConnection(
            "public.example", 443, PUBLIC_IP, connect_timeout=5, read_timeout=10
        )
        connection._context = Mock()
        connection._context.wrap_socket.return_value = tls_socket

        with patch.object(
            external_url_inspector.socket, "create_connection", return_value=raw_socket
        ) as create_connection:
            connection.connect()

        create_connection.assert_called_once_with(
            (PUBLIC_IP, 443), timeout=5, source_address=None
        )
        connection._context.wrap_socket.assert_called_once_with(
            raw_socket, server_hostname="public.example"
        )
        self.assertEqual(connection.host, "public.example")
        self.assertEqual(raw_socket.timeout, 5)
        self.assertEqual(tls_socket.timeout, 10)
        connection.close()
        self.assertTrue(tls_socket.closed)

    def test_https_connection_keeps_certificate_verification_enabled(self):
        connection = external_url_inspector._PinnedHTTPSConnection(
            "public.example", 443, PUBLIC_IP, connect_timeout=5, read_timeout=10
        )

        self.assertTrue(connection._context.check_hostname)
        self.assertEqual(connection._context.verify_mode, ssl.CERT_REQUIRED)
        connection.close()

    def test_send_request_closes_response_without_reading_body(self):
        fake_response = Mock()
        fake_response.status = 200
        fake_response.getheader.side_effect = [None, "text/html"]
        fake_connection = Mock()
        fake_connection.getresponse.return_value = fake_response

        with patch.object(
            external_url_inspector,
            "_PinnedHTTPConnection",
            return_value=fake_connection,
        ) as connection_factory:
            result = external_url_inspector._send_request(
                "http://public.example/path?query=value", PUBLIC_IP
            )

        self.assertEqual(result["status_code"], 200)
        self.assertEqual(result["content_type"], "text/html")
        fake_response.close.assert_called_once()
        fake_connection.close.assert_called_once()
        fake_connection.request.assert_called_once_with(
            "GET",
            "/path?query=value",
            headers={
                "Connection": "close",
                "Host": "public.example",
                "User-Agent": external_url_inspector.USER_AGENT,
            },
        )
        connection_factory.assert_called_once()

    def test_response_headers_are_bounded(self):
        oversized_headers = b"".join(
            b"X-Test: " + b"x" * 1000 + b"\r\n" for _ in range(70)
        )
        raw_response = io.BytesIO(b"HTTP/1.1 200 OK\r\n" + oversized_headers + b"\r\n")
        fake_socket = Mock()
        fake_socket.makefile.return_value = raw_response
        limited_response = external_url_inspector._LimitedHTTPResponse(
            fake_socket, method="GET"
        )

        with self.assertRaises(http.client.HTTPException):
            limited_response.begin()

    def test_header_reader_limits_read_before_exceeding_limit(self):
        stream = TrackingStream(b"x" * 100)
        reader = external_url_inspector._HeaderLimitReader(stream, max_bytes=10)

        with self.assertRaises(http.client.HTTPException):
            reader.readline()

        self.assertEqual(stream.requested_sizes, [11])
        self.assertEqual(reader.bytes_read, 11)

    def test_normalize_url_preserves_ipv6_brackets(self):
        normalized = website_discovery.normalize_url(
            "https://[2606:4700:4700::1111]:443/path"
        )

        self.assertEqual(normalized, "https://[2606:4700:4700::1111]/path")


if __name__ == "__main__":
    unittest.main()
