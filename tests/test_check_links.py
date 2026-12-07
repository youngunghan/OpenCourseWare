"""Offline controls for the catalog link checker and its GitHub workflow."""

from functools import partial
from hashlib import sha256
import http.client
import json
from pathlib import Path
import re
import socket
import ssl
import sys
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import MagicMock, Mock, call, patch
from urllib.parse import parse_qs, urlsplit

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import check_links as links


WORKFLOW = ROOT / ".github" / "workflows" / "link-check.yml"
PAGE = "https://courses.example.org/"
SECOND = "https://courses.example.org/second"
THIRD = "https://courses.example.org/third"
LIVE_VIDEO = "https://www.youtube.com/watch?v=ae-VzB4kCbI"
EMBED_DISABLED = "https://www.youtube.com/watch?v=HTWSPoDLmHI"
BOT = "github-actions[bot]"


def workflow_yaml(source):
    """Parse the workflow's block mappings, sequences and scalars without PyYAML."""
    lines = source.splitlines()
    tokens = []
    index = 0
    while index < len(lines):
        line = lines[index]
        index += 1
        indent = len(line) - len(line.lstrip(" "))
        content = line[indent:]
        if not content or content.startswith("#"):
            continue
        if content.startswith("- "):
            tokens.append((indent, "-", None))
            indent += 2
            content = content[2:]
        key, separator, value = content.partition(":")
        if not separator or not re.fullmatch(r"[A-Za-z_][\w-]*", key):
            raise ValueError(f"Unsupported workflow entry {content!r}")
        value = value.strip()
        if value in {"|", "|-", ">", ">-"}:
            block = []
            while index < len(lines):
                child = lines[index]
                if child.strip() and len(child) - len(child.lstrip(" ")) <= indent:
                    break
                block.append(child)
                index += 1
            width = min(len(child) - len(child.lstrip(" ")) for child in block if child.strip())
            body = [child[width:] for child in block]
            value = ("\n".join(body) if value.startswith("|") else " ".join(s.strip() for s in body)).rstrip()
        elif value.startswith("'") and value.endswith("'"):
            value = value[1:-1].replace("''", "'")
        else:
            value = re.split(r"\s+#", value, maxsplit=1)[0]
            value = {"": None, "{}": {}, "false": False, "true": True, "30": 30}.get(value, value)
        tokens.append((indent, key, value))

    def node(position, indent):
        sequence = tokens[position][1] == "-"
        entries = [] if sequence else {}
        while position < len(tokens) and tokens[position][0] == indent:
            _, key, value = tokens[position]
            position += 1
            if value is None:
                if position == len(tokens) or tokens[position][0] <= indent:
                    raise ValueError(f"Missing workflow value for {key!r}")
                value, position = node(position, tokens[position][0])
            if sequence:
                if key != "-":
                    raise ValueError("Mixed workflow sequence and mapping")
                entries.append(value)
            else:
                if key == "-" or key in entries:
                    raise ValueError(f"Invalid workflow key {key!r}")
                entries[key] = value
        return entries, position

    if not tokens or tokens[0][0]:
        raise ValueError("Missing workflow mapping")
    parsed, consumed = node(0, 0)
    if consumed != len(tokens):
        raise ValueError("Unexpected workflow indentation")
    return parsed


def publisher():
    run = workflow_yaml(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["publish"]["steps"][1]["run"]
    launcher, _, script = run.partition("\n")
    source, delimiter, tail = script.rpartition("\nPY")
    if launcher != 'python3 - "$RUNNER_TEMP/link-check/result.json" <<\'PY\'' or not delimiter or tail:
        raise ValueError("Invalid publishing step")
    namespace = {"__name__": "test_publisher"}
    exec(compile(source, str(WORKFLOW), "exec"), namespace)
    return namespace


def issue(body, **overrides):
    return {
        "number": 7, "body": body, "state": "open",
        "user": {"login": BOT}, "labels": [{"name": "link-check"}],
    } | overrides


def previous(body):
    return {"number": 7, "digest": sha256(body.encode()).hexdigest(), "findings": links.parse_issue(body)}


def write_json(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rows), encoding="utf-8")


def address(ip, port=80):
    return socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip, port)


class LinkCheckerTests(unittest.TestCase):
    def test_calibrated_oembed_denial_is_inconclusive(self):
        # The calibration's playing, embed-disabled video returned 401 to oEmbed.
        for status in (401, 403):
            with self.subTest(status=status):
                transport = Mock(return_value=links.Response(status))
                self.assertEqual(links.check_url(EMBED_DISABLED, transport), "inconclusive")
                self.assertEqual(urlsplit(transport.call_args.args[0]).path, "/oembed")

    def test_calibrated_statuses_and_request_targets(self):
        # Statuses mirror the calibration responses, including the purported
        # private video whose observed oEmbed response was 200.
        fixtures = [
            (LIVE_VIDEO, True, 200, "ok"),
            ("https://www.youtube.com/watch?v=zzzzzzzzzz0", True, 404, "broken"),
            ("https://www.youtube.com/watch?v=HLLFQnP8JkI", True, 200, "ok"),
            ("https://www.youtube.com/playlist?list=PLSN_PltQeOyjO-O-ykAvc8Inw0vjyO-N9", True, 200, "ok"),
            ("https://www.youtube.com/playlist?list=PLzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzz0", True, 404, "broken"),
            ("https://k-class.korea.ac.kr/local/ubonline/open_view.php?id=170", False, 200, "ok"),
            ("https://k-class.korea.ac.kr/local/ubonline/no_such_page_calib.php", False, 404, "broken"),
            ("http://ocw.sogang.ac.kr/", False, 200, "ok"),
            ("http://ocw.sogang.ac.kr/no_such_page_calib", False, 404, "broken"),
            ("https://www.kocw.net/" + "home/notice/noticeView.do?nt=1&noticeId=15032", False, 200, "ok"),
            (PAGE, False, 410, "broken"),
            (LIVE_VIDEO, True, 410, "inconclusive"),
        ]
        for url, youtube, status, expected in fixtures:
            with self.subTest(url=url, status=status):
                transport = Mock(return_value=links.Response(status))
                self.assertEqual(links.check_url(url, transport), expected)
                transport.assert_called_once()
                target, timeout = transport.call_args.args
                self.assertGreater(timeout, 0)
                self.assertLessEqual(timeout, links.REQUEST_SECONDS)
                if youtube:
                    split = urlsplit(target)
                    self.assertEqual((split.scheme, split.netloc, split.path),
                                     ("https", "www.youtube.com", "/oembed"))
                    self.assertEqual(parse_qs(split.query), {"format": ["json"], "url": [url]})
                else:
                    self.assertEqual(target, url)

    def test_access_errors_and_login_redirects(self):
        for status in (400, 401, 403, 429, 500, 503):
            with self.subTest(status=status):
                self.assertEqual(links.check_url(PAGE, Mock(return_value=links.Response(status))),
                                 "inconclusive")
        for failure in (TimeoutError, ssl.SSLError, socket.gaierror, ConnectionError):
            with self.subTest(failure=failure):
                url = "https://no-such-host-calib.invalid/" if failure is socket.gaierror else PAGE
                self.assertEqual(links.check_url(url, Mock(side_effect=failure)), "inconclusive")
        for path, expected in (
            ("/portal/%6Cogin.php", "needs_check"),
            ("/gateway?action=sign-in", "needs_check"),
            ("/gateway?sso=1", "needs_check"),
            ("/auth/authorize", "needs_check"),
            ("/courses/authentication?next=/login", "ok"),
            ("/courses/assignment?title=login", "ok"),
        ):
            with self.subTest(path=path):
                fake = Mock(side_effect=[links.Response(302, path), links.Response(200)])
                self.assertEqual(links.check_url(PAGE, fake), expected)
                self.assertEqual(fake.call_args.args[0], PAGE.rstrip("/") + path)
        for status, expected in ((401, "inconclusive"), (403, "inconclusive"), (404, "broken")):
            fake = Mock(side_effect=[links.Response(302, "/login"), links.Response(status)])
            self.assertEqual(links.check_url(PAGE, fake), expected)
        self.assertEqual(links.check_url(PAGE + "login", Mock(return_value=links.Response(200))), "ok")

    def test_redirect_limit(self):
        for redirects, expected in ((5, "ok"), (6, "inconclusive")):
            with self.subTest(redirects=redirects):
                transport = Mock(side_effect=[
                    *(links.Response(302, f"/{hop}") for hop in range(redirects)), links.Response(200),
                ])
                self.assertEqual(links.check_url(PAGE, transport), expected)
                self.assertEqual(transport.call_count, 6)
        transport = Mock(return_value=links.Response(302, "file:///example"))
        self.assertEqual(links.check_url(PAGE, transport), "inconclusive")
        transport.assert_called_once()

    def test_default_transport_blocks_initial_and_redirect_private_addresses(self):
        for private in ("127.0.0.1", "10.0.0.1", "169.254.0.1", "::ffff:127.0.0.1",
                        "224.0.0.1", "192.0.2.1"):
            with self.subTest(private=private):
                target = f"[{private}]" if ":" in private else private
                with patch.object(links.socket, "getaddrinfo", return_value=[address(private)]):
                    with patch.object(links.http.client, "HTTPConnection") as connection:
                        connection.return_value.getresponse.return_value.__enter__.return_value.status = 200
                        self.assertEqual(links.check_url(f"http://{target}/course"), "inconclusive")
                        connection.assert_not_called()
        with patch.object(links.socket, "getaddrinfo", side_effect=[
            [address("93.184.216.34")], [address("93.184.216.34"), address("10.0.0.1")],
        ]) as resolve:
            with patch.object(links.http.client, "HTTPConnection") as connection:
                getresponse = connection.return_value.getresponse
                redirect_context = getresponse.return_value
                redirect = redirect_context.__enter__.return_value
                redirect.status = 302
                redirect.getheader.return_value = "http://mixed.example.org/next"
                terminal_context = MagicMock()
                terminal_context.__enter__.return_value.status = 200
                getresponse.side_effect = [redirect_context, terminal_context]
                self.assertEqual(links.check_url("http://courses.example.org/", links.PublicTransport()),
                                 "inconclusive")
                connection.assert_called_once()
                self.assertEqual([step.args[0] for step in resolve.call_args_list],
                                 ["courses.example.org", "mixed.example.org"])

    def test_transport_caps_body_reads_and_pins_dns(self):
        pinned = address("93.184.216.34", 443)
        parts, host = links.split_http_url(PAGE)
        with patch.object(links.socket, "getaddrinfo", return_value=[pinned]) as resolve, \
                patch.object(links.socket, "socket") as socket_factory, \
                patch.object(links.http.client, "HTTPSConnection") as http:
            connection = http.return_value
            connection.request.side_effect = lambda *args, **kwargs: connection._create_connection()
            reply = connection.getresponse.return_value.__enter__.return_value
            reply.status = 200
            reply.getheader.return_value = None
            self.assertEqual(links.request_public(parts, host, 1), links.Response(200))
            resolve.assert_called_once_with("courses.example.org", 443, type=socket.SOCK_STREAM)
            http.assert_called_once_with("courses.example.org", 443, timeout=1)
            socket_factory.return_value.connect.assert_called_once_with(pinned[4])
            self.assertEqual(connection.request.call_args.kwargs["headers"]["Range"], "bytes=0-65535")
            reply.read1.assert_called_once_with(65536)
            reply.read.assert_not_called()
            connection.close.assert_called_once()

    def test_stalled_request_times_out_without_overlapping_same_host(self):
        release = Event()
        started = Event()

        def stalled(*args):
            started.set()
            release.wait(2)
            return links.Response(200)

        with patch.object(links, "request_public", side_effect=stalled) as request:
            transport = links.PublicTransport()
            try:
                with self.assertRaises(TimeoutError):
                    transport(PAGE, 0.05)
                self.assertTrue(started.wait(1))
                with self.assertRaises(TimeoutError):
                    transport(SECOND, 0.4)
                request.assert_called_once()
            finally:
                release.set()

    def test_transport_applies_host_delay(self):
        transport = links.PublicTransport()
        with patch.object(links, "request_public", return_value=links.Response(200)), \
                patch.object(links.time, "monotonic", return_value=10), \
                patch.object(links.time, "sleep") as sleep:
            transport(PAGE, 1)
            transport(SECOND, 1)
            transport("https://other.example.org/", 1)
        sleep.assert_called_once()
        self.assertGreater(sleep.call_args.args[0], 0)
        self.assertAlmostEqual(sleep.call_args.args[0], links.HOST_DELAY)

    def test_collection_uses_primary_fields_and_canonicalizes(self):
        playlist = "https://www.youtube.com/playlist?list=PL_example"
        with TemporaryDirectory() as directory:
            root = Path(directory)
            write_json(root / "data" / "videos" / "school.json", [{
                "course_url": PAGE + "?id=7&si=8&utm_source=test#episode",
                "playlist_url": playlist + "&si=test",
                "episodes": [{"url": LIVE_VIDEO + "&list=PL_example"}, {"url": SECOND}],
                "unused_url": THIRD,
            }])
            write_json(root / "data" / "school.json", [
                {"lecture_video": {"status": "public_video", "links": [
                    {"url": "https://youtu.be/ae-VzB4kCbI?si=test"},
                    {"url": "https://COURSES.example.org:443/?id=7&si=8&fbclid=test"},
                ]}},
                {"lecture_video": {"status": "held", "links": [{"url": THIRD}]}},
                {"lecture_video": {"status": "not_checked", "links": [{"url": THIRD}]}},
                {"url": THIRD},
            ])
            self.assertEqual(links.collect_urls(root), {PAGE + "?id=7&si=8", playlist, LIVE_VIDEO, SECOND})

    def test_weekly_order_is_stable_and_prioritizes_listed_urls(self):
        urls = [f"{PAGE}{index}" for index in range(12)]
        listed = [THIRD, urls[3]]
        order = links.ordered_urls(urls, listed, "2026-W50")
        self.assertEqual(order[:2], listed)
        self.assertEqual(set(order), {*listed, *urls})
        self.assertEqual(len(order), 13)
        self.assertEqual(order, links.ordered_urls(reversed(urls), listed, "2026-W50"))
        self.assertNotEqual(order[2:], links.ordered_urls(urls, listed, "2026-W51")[2:])

    def test_scan_outcomes_and_counts(self):
        for statuses, outcome, counts in (
            ([200, 204], "clean", (2, 0, 0)),
            ([401, 200], "inconclusive_only", (1, 0, 1)),
            ([404, 403], "findings", (0, 1, 1)),
        ):
            with self.subTest(outcome=outcome):
                transport = Mock(side_effect=[links.Response(status) for status in statuses])
                result = links.scan([PAGE, SECOND], transport=transport)
                self.assertEqual(result["outcome"], outcome)
                self.assertEqual(result["counts"], {
                    "total": 2, "checked": 2, "unattempted": 0, "ok": counts[0], "broken": counts[1],
                    "needs_check": 0, "inconclusive": counts[2],
                })
        result = links.scan([PAGE], seconds=0, transport=Mock(side_effect=AssertionError))
        self.assertEqual(result["outcome"], "incomplete")
        self.assertEqual(result["counts"]["unattempted"], 1)
        result = links.scan([PAGE], transport=Mock(side_effect=[links.Response(302, "/login"),
                                                               links.Response(200)]))
        self.assertEqual(result["outcome"], "findings")
        self.assertEqual(result["counts"]["needs_check"], 1)

    def test_deadline_writes_partial_report_and_keeps_findings(self):
        now = 0
        inventory = [PAGE, SECOND]
        state = {"number": 7, "digest": "example", "findings": {THIRD: "broken"}}

        def transport(url, timeout):
            nonlocal now
            self.assertEqual(url, THIRD)
            self.assertEqual(timeout, 1)
            now += timeout
            return links.Response(404)

        scan = partial(links.scan, clock=lambda: now, transport=transport)
        with TemporaryDirectory() as directory:
            report = Path(directory) / "report.md"
            result = Path(directory) / "result.json"
            with patch.object(sys, "argv", ["check_links", "--deadline-seconds", "1",
                              "--repository", "owner/catalog", "--report", str(report), "--result", str(result)]), \
                    patch.object(links, "public_issue", return_value=state), \
                    patch.object(links, "collect_urls", return_value=inventory), patch.object(links, "scan", scan):
                links.main()
            saved = json.loads(result.read_text(encoding="utf-8"))
            self.assertEqual(saved["outcome"], "findings")
            self.assertEqual(saved["counts"]["unattempted"], 2)
            self.assertEqual(saved["results"], {THIRD: "broken"})
            self.assertEqual(saved["previous"], state)
            self.assertIn("- 미점검: 2", report.read_text(encoding="utf-8"))

    def test_markdown_escapes_untrusted_url_text(self):
        unsafe = PAGE + "`\r\n\u2028\x00<script>[click](x)"
        result = {
            "outcome": "findings", "results": {unsafe: "broken"},
            "counts": {"total": 1, "checked": 1, "ok": 0, "broken": 1,
                       "needs_check": 0, "inconclusive": 0, "unattempted": 0},
        }
        report = links.render_report(result)
        self.assertIn(f"- `{PAGE}<script>[click](x)`\n", report)
        self.assertEqual(report.count("`"), 2)
        self.assertNotIn("\x00", report)


class IssueTests(unittest.TestCase):
    def test_issue_marker_round_trip_rejects_malformed_markers(self):
        format_body = publisher()["format_body"]
        state = {PAGE: "broken", SECOND: "needs_check"}
        body = format_body(state)
        self.assertEqual(links.parse_issue(body), state)
        self.assertEqual(links.parse_issue(format_body({})), {})
        first_line = next(line for line in body.splitlines(keepends=True) if line.startswith("- "))
        for invalid in (
            body.replace("link-check:v1", "link-check:v2"),
            body + body,
            body.replace(first_line, first_line * 2),
            body.replace("연결 끊김", "판정 보류"),
            body.replace(PAGE, PAGE + "?utm_source=test", 1),
            body.replace(PAGE, "file:///example", 1),
            body.replace(PAGE, PAGE + "`\n- 새 항목", 1),
        ):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    links.parse_issue(invalid)

    def test_public_issue_ignores_humans_closed_issues_prs_and_other_labels(self):
        body = publisher()["format_body"]({PAGE: "broken"})
        rows = [
            issue(body, user={"login": "maintainer"}),
            issue(body, state="closed"),
            issue(body, pull_request={}),
            issue(body, labels=[{"name": "another-label"}]),
            issue(body),
        ]
        with patch.object(http.client, "HTTPSConnection") as connection_type:
            connection = connection_type.return_value
            response = connection.getresponse.return_value.__enter__.return_value
            response.status = 200
            response.read.return_value = json.dumps(rows).encode()
            self.assertEqual(links.public_issue("owner/catalog"), previous(body))
            self.assertIn("state=open&labels=link-check", connection.request.call_args.args[1])
            connection.close.assert_called_once()
        with self.assertRaisesRegex(ValueError, "Multiple"):
            links.bot_issue([issue(body), issue(body, number=8)])

    def test_publisher_closes_after_all_listed_recover_even_when_incomplete(self):
        module = publisher()
        body = module["format_body"]({PAGE: "broken", SECOND: "needs_check"})
        module["api"] = api = Mock(side_effect=[[issue(body)], [], {}, {}])
        module["publish"]({"previous": previous(body), "results": {PAGE: "ok", SECOND: "ok"},
                           "outcome": "incomplete"}, "owner/catalog")
        self.assertEqual(api.call_args.args, ("repos/owner/catalog/issues/7", "PATCH"))
        update = api.call_args.kwargs["data"]
        self.assertEqual(update.get("state"), "closed")
        self.assertEqual(links.parse_issue(update["body"]), {})
        comment = api.call_args_list[-2].kwargs["data"]["body"]
        self.assertIn("정상 응답을 확인한 주소", comment)
        self.assertIn(f"- `{PAGE}`", comment)
        self.assertIn(f"- `{SECOND}`", comment)

    def test_publisher_retains_pending_urls_and_comments_on_added_and_recovered(self):
        module = publisher()
        body = module["format_body"]({PAGE: "broken", SECOND: "broken", THIRD: "needs_check"})
        new = PAGE + "new"
        module["api"] = api = Mock(side_effect=[[issue(body)], [], {}, {}])
        module["publish"]({"previous": previous(body), "results": {
            PAGE: "inconclusive", SECOND: "ok", new: "broken",
        }}, "owner/catalog")
        update = api.call_args.kwargs["data"]
        self.assertNotIn("state", update)
        self.assertEqual(links.parse_issue(update["body"]), {
            PAGE: "broken", THIRD: "needs_check", new: "broken",
        })
        comment = api.call_args_list[-2].kwargs["data"]["body"]
        self.assertIn(f"새로 확인이 필요한 주소\n\n- `{new}`", comment)
        self.assertIn(f"정상 응답을 확인한 주소\n\n- `{SECOND}`", comment)
        api.reset_mock()
        module["publish"]({"previous": previous(body), "results": {PAGE: "inconclusive"}}, "owner/catalog")
        api.assert_not_called()

    def test_publisher_only_creates_for_findings_and_skips_human_issue(self):
        module = publisher()
        human = issue("human text", user={"login": "maintainer"})
        module["api"] = api = Mock(side_effect=[[human], [], {}, {}])
        module["publish"]({"previous": None, "results": {PAGE: "inconclusive"}}, "owner/catalog")
        api.assert_not_called()
        module["publish"]({"previous": None, "results": {PAGE: "needs_check"}}, "owner/catalog")
        self.assertEqual(api.call_args_list, [
            call("repos/owner/catalog/issues?state=open&labels=link-check&per_page=100", paginate=True),
            call("repos/owner/catalog/labels?per_page=100", paginate=True),
            call("repos/owner/catalog/labels", "POST", data={
                "name": "link-check", "color": "d4c5f9",
                "description": "주간 링크 점검에서 확인이 필요한 주소를 관리합니다.",
            }),
            call("repos/owner/catalog/issues", "POST", data={
                "title": "주간 링크 점검: 확인이 필요한 주소",
                "body": module["format_body"]({PAGE: "needs_check"}), "labels": ["link-check"],
            }),
        ])

    def test_publisher_rejects_changed_or_ineligible_issue(self):
        module = publisher()
        body = module["format_body"]({PAGE: "broken"})
        result = {"previous": previous(body), "results": {PAGE: "ok"}}
        for rows in (
            [], [issue(body + "edited")], [issue(body, number=8)], [issue(body), issue(body, number=8)],
            [issue(body, labels=[])], [issue(body, state="closed")], [issue(body, pull_request={})],
            [issue(body, user={"login": "maintainer"})],
        ):
            with self.subTest(rows=rows):
                module["api"] = api = Mock(return_value=rows)
                with self.assertRaisesRegex(ValueError, "Issue changed"):
                    module["publish"](result, "owner/catalog")
                api.assert_called_once_with("repos/owner/catalog/issues?state=open&labels=link-check&per_page=100",
                                            paginate=True)

    def test_publisher_retry_does_not_repeat_successful_comment(self):
        module = publisher()
        body = module["format_body"]({PAGE: "broken"})
        result = {"previous": previous(body), "results": {PAGE: "ok"}}
        module["api"] = original = Mock(side_effect=[[issue(body)], [], {}, OSError])
        with self.assertRaises(OSError):
            module["publish"](result, "owner/catalog")
        comment = original.call_args_list[2].kwargs["data"]["body"]
        module["api"] = retry = Mock(side_effect=[
            [issue(body)], [{"user": {"login": BOT}, "body": comment}], {}, {},
        ])
        module["publish"](result, "owner/catalog")
        self.assertEqual(retry.call_count, 3)
        self.assertEqual(retry.call_args.args, ("repos/owner/catalog/issues/7", "PATCH"))


class WorkflowTests(unittest.TestCase):
    def test_workflow_has_release_guards_and_least_privilege(self):
        source = WORKFLOW.read_text(encoding="utf-8")
        workflow = workflow_yaml(source)
        self.assertEqual(workflow["on"], {
            "schedule": [{"cron": "23 19 * * 0"}],
            "workflow_dispatch": {"inputs": {"publish_issue": {
                "description": "점검 결과를 이슈에 반영합니다.", "type": "boolean", "default": False,
            }}},
        })
        self.assertIn("Monday 04:23 KST", source)
        self.assertEqual(workflow["permissions"], {})
        self.assertEqual(workflow["concurrency"], {"group": "link-check", "cancel-in-progress": False})
        self.assertEqual(set(workflow["jobs"]), {"check", "publish"})
        check, publish = (workflow["jobs"][job] for job in ("check", "publish"))
        self.assertEqual(check["permissions"], {"contents": "read"})
        self.assertEqual(publish["permissions"], {"issues": "write"})
        for job in (check, publish):
            self.assertEqual(job["runs-on"], "ubuntu-24.04")
            self.assertEqual(job["timeout-minutes"], 30)
            self.assertNotIn("env", job)
        self.assertEqual(check["if"], "github.ref == 'refs/heads/main'")
        self.assertEqual(publish["needs"], "check")
        self.assertEqual(publish["if"],
                         "github.ref == 'refs/heads/main' && needs.check.result == 'success' && "
                         "((github.event_name == 'workflow_dispatch' && inputs.publish_issue) || "
                         "(github.event_name == 'schedule' && vars.LINK_CHECK_PUBLISH == 'true'))")

        checkout, run, upload = check["steps"]
        download, issue_step = publish["steps"]
        actions = (
            (checkout, "checkout", "3d3c42e5aac5ba805825da76410c181273ba90b1", "v7.0.1"),
            (upload, "upload-artifact", "cf430e030ddbb5b0abf93d22962f4752f3646cd9", "v7.0.2"),
            (download, "download-artifact", "9000827ccba6bdab643e8b6fd33ac0654aef8333", "v8.0.2"),
        )
        for step, name, pin, version in actions:
            self.assertEqual(step["uses"], f"actions/{name}@{pin}")
            self.assertIn(f"actions/{name}@{pin} # {version}", source)
        self.assertEqual(checkout["with"], {"persist-credentials": False})
        self.assertEqual(check["outputs"], {"outcome": "${{ steps.check.outputs.outcome }}"})
        self.assertEqual(run["id"], "check")
        self.assertEqual(upload["with"]["name"], download["with"]["name"])
        self.assertEqual(upload["with"]["path"], download["with"]["path"])
        self.assertIn('cat "$report_dir/report.md" >> "$GITHUB_STEP_SUMMARY"', run["run"])
        self.assertIn('>> "$GITHUB_OUTPUT"', run["run"])
        self.assertEqual(re.findall(r"(?m)^.*python3 tools/check_links\.py[^\n]*$", run["run"].replace("\\\n", "")),
                         ['python3 tools/check_links.py --repository "$GITHUB_REPOSITORY" '
                          '  --report "$report_dir/report.md" --result "$report_dir/result.json"'])
        for step in (checkout, run, upload, download, issue_step):
            self.assertNotIn("${{", step.get("run", ""))
            self.assertEqual(step.get("env"), {"GH_TOKEN": "${{ github.token }}"} if step is issue_step else None)
        self.assertNotIn("env", workflow)
        self.assertNotIn("uses", issue_step)
        self.assertNotRegex(source, r"(?i)\btest[_-]transport\b|--transport\b")


if __name__ == "__main__":
    unittest.main()
