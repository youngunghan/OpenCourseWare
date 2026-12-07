"""Check the primary video catalog and record the public issue state for publication."""

import argparse
from collections import Counter
from concurrent.futures import Future
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import http.client
import ipaddress
import json
import math
from pathlib import Path
import re
import socket
from threading import Lock, Thread
import time
import unicodedata
from urllib.parse import parse_qsl, quote, unquote, urlencode, urljoin, urlsplit, urlunsplit


ROOT = Path(__file__).resolve().parents[1]
REQUEST_SECONDS = 8
DEADLINE_SECONDS = 20 * 60
HOST_DELAY = 0.2
MAX_BYTES = 64 * 1024
MAX_REDIRECTS = 5
REDIRECTS = {301, 302, 303, 307, 308}
REDIRECT_PORTS = {80, 443, 8080, 8443}
AZURE_PLATFORM_IP = ipaddress.ip_address("168.63.129.16")
TRACKING_KEYS = {"fbclid", "gclid", "mc_cid", "mc_eid"}
YOUTUBE_HOSTS = {
    "youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com",
    "youtu.be", "www.youtu.be", "youtube-nocookie.com", "www.youtube-nocookie.com",
}
YOUTUBE_ID = re.compile(r"[A-Za-z0-9_-]+")
LOGIN_ROUTE = re.compile(
    r"(?:login|log-in|signin|sign-in|sso|auth|authenticate|oauth2?|authorize)"
    r"(?:\.(?:php|aspx?|jsp|html?|do|action))?", re.I
)
ISSUE_HEADING = "## 확인이 필요한 주소"
MARKER_BEGIN = "<!-- link-check:v1 -->"
MARKER_END = "<!-- /link-check:v1 -->"
COMMENT_MARKER = re.compile(r"<!-- link-check-update:[0-9a-f]{64} -->\Z")
STATUS_LABELS = {
    "ok": "정상",
    "broken": "연결 끊김",
    "needs_check": "접근 확인 필요",
    "inconclusive": "판정 보류",
}
FINDINGS = {status: STATUS_LABELS[status] for status in ("broken", "needs_check")}
OUTCOME_LABELS = {
    "clean": "모든 주소 정상",
    "findings": "확인이 필요한 주소 발견",
    "inconclusive_only": "응답을 확인하지 못한 주소 있음",
    "incomplete": "시간 제한으로 일부 주소 미점검",
}
STATE_ERRORS = {
    "issue_lookup": "기존 점검 이슈 조회 실패",
    "multiple_issues": "열려 있는 점검 봇 이슈가 여러 개입니다",
    "comments_lookup": "기존 점검 이슈의 댓글 조회 실패",
    "snapshot_read": "기존 점검 이슈 조회 파일 읽기 실패",
    "snapshot_parse": "기존 점검 이슈 조회 파일 또는 이슈 본문 형식 오류",
}


def is_control(char):
    return unicodedata.category(char).startswith("C")


def split_http_url(url):
    if any(char.isspace() or is_control(char) for char in url):
        raise ValueError("Invalid URL characters")
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username is not None:
        raise ValueError("Expected an HTTP(S) URL without credentials")
    if parts.port == 0:
        raise ValueError("Invalid port")
    host = parts.hostname.rstrip(".").encode("idna").decode("ascii").lower()
    if ":" in host:
        host = str(ipaddress.IPv6Address(host))
        if "%" in host:
            raise ValueError("Scoped IPv6 address")
    elif not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)*", host):
        raise ValueError("Invalid hostname")
    return parts, host


def youtube_url(parts, host):
    query = dict(parse_qsl(parts.query))
    path = parts.path.rstrip("/")
    if host in {"youtu.be", "www.youtu.be"}:
        video_id = path.removeprefix("/")
    elif path.startswith(("/embed/", "/shorts/", "/live/", "/v/")):
        video_id = path.split("/")[-1]
    else:
        video_id = query.get("v", "") if path == "/watch" else ""
    if len(video_id) == 11 and YOUTUBE_ID.fullmatch(video_id):
        return "https://www.youtube.com/watch?v=" + video_id
    playlist_id = query.get("list", "")
    if path in {"/playlist", "/watch", "/embed/videoseries"} and YOUTUBE_ID.fullmatch(playlist_id):
        return "https://www.youtube.com/playlist?list=" + playlist_id
    return None


def canonical_url(url):
    parts, host = split_http_url(url)
    if host in YOUTUBE_HOSTS and (youtube := youtube_url(parts, host)):
        return youtube
    port = parts.port
    netloc = f"[{host}]" if ":" in host else host
    if port is not None and port != {"http": 80, "https": 443}[parts.scheme]:
        netloc += f":{port}"
    fields = []
    for field in parts.query.split("&"):
        key = unquote(field.partition("=")[0]).lower()
        if key not in TRACKING_KEYS and not key.startswith("utm_"):
            fields.append(field)
    path = quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~")
    query = quote("&".join(fields), safe="/%?:@!$&'()*+,;=-._~[]")
    return urlunsplit((parts.scheme, netloc, path, query, ""))


def collect_urls(root):
    """Read the URL fields emitted by the primary catalog renderer."""
    data = root / "data"
    paths = list(data.iterdir())
    videos = data / "videos"
    video_paths = videos.iterdir() if videos in paths else ()
    urls = set()
    for path in sorted(path for path in video_paths if path.suffix == ".json"):
        for row in json.loads(path.read_bytes()):
            fields = [row.get("course_url"), row.get("playlist_url")]
            fields.extend(episode["url"] for episode in row["episodes"])
            urls.update(canonical_url(url) for url in fields if url)
    for path in sorted(path for path in paths if path.suffix == ".json"):
        for row in json.loads(path.read_bytes()):
            video = row.get("lecture_video", {})
            if video.get("status") == "public_video":
                urls.update(canonical_url(link["url"]) for link in video["links"])
    return urls


def ordered_urls(urls, listed, week):
    def weekly_key(url):
        return sha256(f"{week}:{url}".encode()).digest(), url

    urls = set(urls)
    prioritized = [url for url in listed if url in urls]
    return [*prioritized, *sorted(urls - set(prioritized), key=weekly_key)]


@dataclass(frozen=True)
class Response:
    status: int
    location: str | None = None


def is_public_ip(address):
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return (ip != AZURE_PLATFORM_IP and ip.is_global and not ip.is_multicast and not ip.is_reserved
            and not ip.is_loopback and not ip.is_link_local and not ip.is_private
            and not ip.is_unspecified and not getattr(ip, "is_site_local", False))


def connect_public(addresses, deadline):
    # Dial the vetted socket addresses directly so DNS cannot change after validation.
    error = OSError("Host has no usable address")
    for family, kind, protocol, _, address in addresses:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        sock = socket.socket(family, kind, protocol)
        try:
            sock.settimeout(remaining)
            sock.connect(address)
        except OSError as failure:
            sock.close()
            error = failure
        else:
            return sock
    raise error


def request_public(parts, host, timeout):
    deadline = time.monotonic() + timeout
    tls = parts.scheme == "https"
    port = parts.port or (443 if tls else 80)
    addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    if not addresses or any(not is_public_ip(row[4][0]) for row in addresses):
        raise OSError("Non-public address")
    connection_type = http.client.HTTPSConnection if tls else http.client.HTTPConnection
    connection = connection_type(host, port, timeout=timeout)
    # HTTP Host and TLS verification use the original hostname.
    connection._create_connection = lambda *_: connect_public(addresses, deadline)
    path = quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~")
    query = quote(parts.query, safe="/%?:@!$&'()*+,;=-._~[]")
    target = urlunsplit(("", "", path, query, ""))
    try:
        connection.request("GET", target, headers={
            "User-Agent": "OpenCourseWare-Link-Check", "Range": f"bytes=0-{MAX_BYTES - 1}",
        })
        with connection.getresponse() as response:
            result = Response(response.status, response.getheader("Location"))
            if 200 <= result.status < 300:
                response.read1(MAX_BYTES)
            return result
    finally:
        connection.close()


class PublicTransport:
    """Send requests serially with a per-host delay and a wall-clock timeout."""

    def __init__(self):
        self.host_locks = {}
        self.ready_at = {}

    def __call__(self, url, timeout):
        parts, host = split_http_url(url)
        deadline = time.monotonic() + timeout
        gate = self.host_locks.setdefault(host, Lock())
        if not gate.acquire(timeout=timeout):
            raise TimeoutError
        future = Future()

        def request():
            try:
                future.set_result(request_public(parts, host, remaining))
            except Exception as error:
                future.set_exception(error)
            finally:
                self.ready_at[host] = time.monotonic() + HOST_DELAY
                gate.release()

        # DNS and trickling peers can outlast socket timeouts. A stalled request
        # cannot hold up the report or start another request to the same host.
        try:
            now = time.monotonic()
            delay = self.ready_at.get(host, now) - now
            if delay >= deadline - now:
                raise TimeoutError
            if delay > 0:
                time.sleep(delay)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            Thread(target=request, daemon=True).start()
        except Exception:
            gate.release()
            raise
        return future.result(timeout=max(0, deadline - time.monotonic()))


def login_url(url):
    parts = urlsplit(url)
    if any(LOGIN_ROUTE.fullmatch(segment) for segment in unquote(parts.path).split("/")):
        return True
    return any(
        LOGIN_ROUTE.fullmatch(key)
        or (key.lower() in {"action", "mode", "page", "route", "view"} and LOGIN_ROUTE.fullmatch(value))
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
    )


def check_url(url, transport=None, *, deadline=math.inf, clock=time.monotonic):
    if transport is None:
        transport = PublicTransport()
    target = url
    oembed = False
    try:
        for hop in range(MAX_REDIRECTS + 1):
            parts, host = split_http_url(target)
            if host == "api.github.com":
                return "inconclusive"
            if hop and parts.port is not None and parts.port not in REDIRECT_PORTS:
                return "inconclusive"
            if not oembed and host in YOUTUBE_HOSTS:
                video = youtube_url(parts, host)
                if video is None:
                    return "inconclusive"
                target = "https://www.youtube.com/oembed?" + urlencode({"format": "json", "url": video})
                oembed = True
            elif oembed and (host not in YOUTUBE_HOSTS or parts.path != "/oembed"):
                # Consent, watch and other YouTube pages are not oEmbed evidence.
                return "inconclusive"
            timeout = min(REQUEST_SECONDS, deadline - clock())
            if timeout <= 0:
                return "inconclusive"
            response = transport(target, timeout)
            if response.status in REDIRECTS and response.location:
                target = urljoin(target, response.location)
                continue
            if response.status == 404 or (response.status == 410 and not oembed):
                return "broken"
            if 200 <= response.status < 300:
                return "needs_check" if hop and login_url(target) else "ok"
            return "inconclusive"
    except (OSError, ValueError, http.client.HTTPException):
        return "inconclusive"
    return "inconclusive"


def scan(urls, *, listed=(), seconds=DEADLINE_SECONDS, week=None,
         clock=time.monotonic, transport=None):
    deadline = clock() + seconds
    if week is None:
        week = datetime.now(timezone.utc).strftime("%G-W%V")
    if transport is None:
        transport = PublicTransport()
    urls = set(urls)
    listed = tuple(listed)
    order = ordered_urls(urls, listed, week)
    results = {}
    by_host = {}
    for url in order:
        if clock() >= deadline:
            break
        results[url] = check_url(url, transport, deadline=deadline, clock=clock)
        _, host = split_http_url(url)
        by_host.setdefault(host, []).append(url)

    anomalies = {}
    for host, checked in sorted(by_host.items()):
        attempted = len(checked)
        statuses = Counter(results[url] for url in checked)
        broken, needs_check = statuses["broken"], statuses["needs_check"]
        if attempted >= 10 and 2 * (broken + needs_check) > attempted:
            anomalies[host] = {"attempted": attempted, "broken": broken, "needs_check": needs_check}
            for url in checked:
                if results[url] in FINDINGS:
                    results[url] = "inconclusive"
    tally = Counter(results.values())
    counts = {status: tally[status] for status in STATUS_LABELS}
    counts.update(total=len(order), checked=len(results), unattempted=len(order) - len(results))
    if any(counts[status] for status in FINDINGS):
        outcome = "findings"
    elif counts["unattempted"]:
        outcome = "incomplete"
    elif counts["inconclusive"]:
        outcome = "inconclusive_only"
    else:
        outcome = "clean"
    return {
        "outcome": outcome, "counts": counts, "results": results,
        "removed": sorted(set(listed) - urls), "host_anomalies": anomalies,
    }


def code_span(text):
    clean = "".join(char for char in text if char not in "`\u2028\u2029" and not is_control(char))
    return f"`{clean}`" if clean else "표시할 수 없음"


def render_report(result):
    counts = result["counts"]
    headings = {
        "total": "전체", "checked": "점검", **STATUS_LABELS, "unattempted": "미점검",
    }
    lines = ["# 주간 링크 점검", "", f"결과 · {OUTCOME_LABELS[result['outcome']]}", ""]
    if result.get("previous_state") == "unavailable":
        cause = STATE_ERRORS.get(result.get("previous_state_cause"), "기존 점검 이슈 상태 확인 실패")
        lines.extend([f"이전 이슈 상태를 읽지 못했습니다({cause}). 이번 실행은 이슈를 갱신하지 않습니다.", ""])
    lines.extend(f"- {label}: {counts[key]}" for key, label in headings.items())
    if counts["unattempted"]:
        lines.extend(["", "시간 제한으로 점검하지 못한 주소는 이후 실행에서 다시 확인합니다."])
    for host, anomaly in result.get("host_anomalies", {}).items():
        lines.extend([
            "", f"경고 · {code_span(host)} 호스트의 점검 {anomaly['attempted']}건 중 "
            f"연결 끊김 {anomaly['broken']}건, 접근 확인 필요 {anomaly['needs_check']}건을 판정 보류로 변경했습니다.",
        ])
    for status in (*FINDINGS, "inconclusive"):
        if counts[status]:
            lines.extend(["", f"## {STATUS_LABELS[status]}"])
            lines.extend(f"- {code_span(url)}" for url, value in result["results"].items() if value == status)
    return "\n".join(lines) + "\n"


def parse_issue(body):
    """Accept the versioned list format with CRLF or trailing whitespace."""
    body = "\n".join(line.rstrip() for line in body.replace("\r\n", "\n").split("\n")).rstrip() + "\n"
    prefix = f"{ISSUE_HEADING}\n\n{MARKER_BEGIN}\n"
    suffix = f"{MARKER_END}\n"
    if not body.startswith(prefix) or not body.endswith(suffix):
        raise ValueError("Invalid issue marker")
    entries = body[len(prefix):-len(suffix)]
    labels = {label: status for status, label in FINDINGS.items()}
    findings = {}
    for line in entries.splitlines(keepends=True):
        entry = re.fullmatch(r"- ([^·]+) · `([^`]+)`\n", line)
        if not entry:
            raise ValueError("Invalid issue entry")
        label, url = entry.groups()
        if label not in labels or url in findings or canonical_url(url) != url:
            raise ValueError("Invalid issue finding")
        findings[url] = labels[label]
    return findings


class MultipleBotIssues(ValueError):
    pass


def bot_issue(issues):
    matches = [
        issue for issue in issues
        if issue.get("state") == "open" and "pull_request" not in issue
        and (issue.get("user") or {}).get("login") == "github-actions[bot]"
        and any(label["name"].casefold() == "link-check" for label in issue["labels"])
    ]
    if len(matches) > 1:
        raise MultipleBotIssues("Multiple open bot issues")
    return matches[0] if matches else None


def read_previous(path):
    try:
        raw = path.read_bytes()
    except OSError:
        return None, "snapshot_read"
    try:
        snapshot = json.loads(raw)
        if "error" in snapshot:
            cause = snapshot["error"]
            if cause in ("issue_lookup", "multiple_issues", "comments_lookup"):
                return None, cause
            raise ValueError("Invalid lookup failure")
        issue, comments = snapshot["issue"], snapshot["comments"]
        if not isinstance(comments, list):
            raise ValueError("Invalid issue comments")
        if issue is None and not comments:
            return None, None
        if bot_issue([issue]) is None or type(issue["number"]) is not int or issue["number"] < 1:
            raise ValueError("Invalid issue")
        body = issue["body"]
        markers = {
            match[0] for comment in comments
            if (comment.get("user") or {}).get("login") == "github-actions[bot]"
            and (match := COMMENT_MARKER.search(comment["body"]))
        }
        return {
            "number": issue["number"], "digest": sha256(body.encode()).hexdigest(),
            "findings": parse_issue(body), "comment_markers": sorted(markers),
        }, None
    except (AttributeError, ValueError, KeyError, TypeError):
        return None, "snapshot_parse"


def main():
    parser = argparse.ArgumentParser(description="공개 강의 영상 주소를 점검합니다.")
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--result", type=Path, required=True)
    parser.add_argument("--previous-state", type=Path, help="기존 점검 이슈 조회 결과 파일")
    parser.add_argument("--deadline-seconds", type=float, default=DEADLINE_SECONDS)
    args = parser.parse_args()
    if not math.isfinite(args.deadline_seconds) or args.deadline_seconds < 0:
        parser.exit(2, "점검 시간 제한은 0 이상의 유한한 수여야 합니다.\n")
    try:
        previous, cause = read_previous(args.previous_state) if args.previous_state else (None, None)
        result = scan(collect_urls(ROOT), listed=previous["findings"] if previous else (),
                      seconds=args.deadline_seconds)
        result["previous"] = previous
        result["previous_state"] = "unavailable" if cause else "available"
        if cause:
            result["previous_state_cause"] = cause
        args.report.write_text(render_report(result), encoding="utf-8")
        args.result.write_text(json.dumps(result, ensure_ascii=False) + "\n", encoding="utf-8")
    except (OSError, ValueError, TypeError, KeyError, http.client.HTTPException):
        parser.exit(1, "점검 입력을 읽거나 결과를 기록하지 못했습니다.\n")


if __name__ == "__main__":
    main()
