#!/usr/bin/env python3
"""Replay the frozen video research against the original materials catalog."""

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import random
import re
import subprocess
import sys
from urllib.parse import parse_qsl, quote, unquote, urlencode, urljoin, urlsplit, urlunsplit


BASE = "209c996"
RELEASE = "2392b5d"
ROOT = Path(__file__).resolve().parents[1]
SCHOOLS = {
    "SNU": "서울대", "KAIST": "KAIST", "POSTECH": "POSTECH", "YONSEI": "연세대",
    "KOREA": "고려대", "SOGANG": "서강대", "SKKU": "성균관대", "HANYANG": "한양대",
    "SEJONG": "세종대",
}
DATE = "2026-12-07"
EXPORT = f"reference/video-research-{DATE}.json"
SUMMARY = f"reference/video-research-{DATE}.md"
EXPORT_B2 = "reference/video-research-batch-2.json"
SUMMARY_B2 = "reference/video-research-batch-2.md"
REGISTRY = "reference/video-id-registry.json"
REMOVALS = "reference/video-removals.json"
RELEASE_CHANGES = "reference/video-release-changes.json"
NOTICE_URL = "https://www.kocw.net/home/notice/noticeView.do?nt=1&noticeId=15032"
MANIFEST = "67741d2aa03791adbdd248a00d42e5674b5cd1699bc39aabb4333e48b0e539d3"
MANIFEST_B2 = "0ddd93a71b6488159a4f674e28b92fc485d6ade317b18fac4319765d2ee7bf31"
INPUTS = {
    *(f"L0-plan-v{revision}.md" for revision in range(2, 10)),
    *(f"videos-{group}.json" for group in "abc"),
    "canon-rules.md", "chains.json", "crosscheck-topup.json", "crosscheck.json",
    "host-check.json", "kocw-notice.txt", "kocw-resolve.json", "playback-merged.json",
    "redraw.json", "ref-survey.md",
}
INPUTS_B2 = {
    *(f"B2-L0-plan-v{revision}.md" for revision in range(1, 11)),
    *(f"videos-{group}.{extension}" for group in "abc" for extension in ("json", "md")),
    "BRIEF-common.md", "BRIEF-r2r.md", "BRIEF-r2x.md", "canon-rules-b2.md",
    "chains.json", "crosscheck-1.json", "crosscheck-2.json", "host-check.json",
    "instructor-fill.json", "instructor-todo.json",
    "kocw-resolve-1.json", "kocw-resolve-2.json", "linkcheck-calibration.json",
    "playback.json", "sample.json",
}
RETIREMENT = {"id": "HANYANG-V003", "source_ref": "b-007",
              "reason": "excluded_owner_decision", "date": DATE}
REASONS = {
    "admitted", "attached_existing", "excluded_mooc", "excluded_kocw_only",
    "excluded_not_regular_course", "excluded_wrong_school", "excluded_crosscheck_reject",
    "excluded_login_or_hidden", "excluded_owner_decision", "excluded_rights_request",
    "held_playback_unconfirmed", "held_host_unverified",
    "held_identity_ambiguous", "held_crosscheck_unknown", "held_school_sample_gate",
    "held_signed_url",
}
EXPORT_KEYS = {
    "ref", "school", "course", "outcome", "reason", "evidence_level",
    "recording_term", "urls", "checked_date", "destination_id",
}
VERIFIED = {"playback_verified", "media_reachable"}
YOUTUBE = {"youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be"}
UNIVERSITY_SUFFIXES = (
    "snu.ac.kr", "kaist.ac.kr", "postech.ac.kr", "yonsei.ac.kr", "korea.ac.kr",
    "sogang.ac.kr", "skku.edu", "hanyang.ac.kr", "sejong.ac.kr",
)
SIGNED_PARAMS = {
    "token", "sig", "signature", "expires", "policy", "key-pair-id", "hdnts",
    "md5", "st", "e", "auth", "key",
}
SOGANG_FIELDS = {
    "Business": "경영학", "Communication": "커뮤니케이션학", "Social Sciences": "사회과학",
    "Natural Sciences": "자연과학", "Engineering": "공학",
    "Humanities": "서강대 OCW 인문", "General Education": "서강대 OCW 교양",
}
B2_RECORDING_DATE = re.compile(
    r"(?<![\d.])(?:(?P<dotted>(?:19|20)\d{2}\.\d{2}\.\d{2})"
    r"|(?P<compact>(?:19|20)?\d{6}))(?!\d)"
)
B2_TITLE_QUOTES = re.compile(
    r"""(?:\bepisode titles?|\btitles|\bog:title|회차 제목)\s*:?\s*"""
    r"""((?:(?:"[^"]+"|'[^']+')\s*(?:\.{2,}|…|~|,)?\s*)+)""", re.I,
)
B2_PLAYLIST_TITLE = re.compile(
    r"""(?:\bplaylist(?: title)?|재생목록(?: 제목)?)\s*:?\s*"""
    r"""(?:"([^"]+)"|'([^']+)'|“([^”]+)”|‘([^’]+)’)""", re.I,
)
B2_SEASON_LABELS = {"summer": re.compile(r"하계|여름|\bsummer\b", re.I),
                    "winter": re.compile(r"동계|겨울|\bwinter\b", re.I)}
B2_KOCW_SUBJECT = re.compile(r"(?:\(not stated;\s*)?KOCW (?:주제분류|subject):\s*([^()]+)\)?", re.I)
B2_PLACEHOLDER = re.compile(r"\(?(?:not stated|unknown|미상)(?=[\s;:)]|$)", re.I)
RESEARCH_ANNOTATION = re.compile(
    r"\binferred\b|\bnot stated\b|\bas written\b|\bcategory:|"
    r"\([^()]*\b(?:research note|source note|uncertain|unconfirmed|appears to be|probably|"
    r"as shown|from (?:the |a )?(?:channel|playlist|website|course page|listing))\b[^()]*\)",
    re.I,
)
B2_CHANNEL_INFERENCE = re.compile(r"[—(]\s*inferred\s+from\s+[^)]*\bchannel\b", re.I)
B2_RIGHTS_HOLDER = re.compile(r"저작권자|권리자|copyright (?:holder|owner)|rights?[- ]holder", re.I)
B2_KEEP_PRIVATE = re.compile(
    r"비공개\s*(?:모드|상태)?\s*(?:를|로)?\s*유지(?:해야|할 것| 바랍| 요청)|"
    r"(?:keep|kept|remain|stay)\s+(?:(?:the|these)\s+videos?\s+)?(?:in\s+)?private", re.I,
)
B2_HYU_CHANNEL = re.compile(r"\bOCW-HYU\b|\bUC2Q6zqUFHf-m5UJOpvxFkVw\b")
B2_HCMS = "hcms.hanyang.ac.kr"
B2_REFERER_MEDIA = {"b2b-262", "b2b-291"}
B2_RECORDING_NOTE = "녹화 날짜 기준"
B2_KOCW_INSTRUCTOR_NOTE = "같은 학기 KOCW 강의 정보에서 가져옴"
VIEW_PARAMS = {
    ("ocw.sogang.ac.kr", "/courses/home"):
        "pageType cate_02 cate_03 cate_04 cid cate_type classYear semester profSeq FL_ID_main",
    ("ocw.sogang.ac.kr", "/gmedia-video-sogang"): "cid",
    ("ocw.sogang.ac.kr", "/courses/courses_LNote.jsp"): "cate_02 cate_03 cate_04 cid FL_ID_main",
    ("k-class.korea.ac.kr", "/local/ubonline/open_view.php"): "id",
    ("k-class.korea.ac.kr", "/mod/vod/embeded.php"): "uuid",
}
COURSE_LISTING_IDS = {
    ("ocw.sogang.ac.kr", "/courses/home"): "cate_03",
    ("ocw.sogang.ac.kr", "/courses/courses_LNote.jsp"): "cid",
    ("k-class.korea.ac.kr", "/local/ubonline/open_view.php"): "id",
}
MOOC_MARKER = r"(?<![A-Za-z0-9_])(?:k[-\s]?mooc|kooc)(?![A-Za-z0-9_])"
MOOC_PLATFORM = re.compile(MOOC_MARKER, re.I)
MOOC_OWNERSHIP = re.compile(r"(?<!not )(?<!not a )(?<!non-)" + MOOC_MARKER, re.I)
MD_LINK = re.compile(r"\[([^\]\n]+)\]\(([^\s)]+)\)")
TEXT_LIMITS = {
    "course": 200, "department": 120, "instructor": 100, "publisher": 100, "label": 160,
    "note": 300, "notes": 300, "format_note": 160, "recording_term_evidence": 300,
    "shared_reason": 160,
}
# Cross-check prose fixes are interpreted here. Each normalization is scoped to its source ref.
MIXED = {"b-062", "b-063", "KAIST-K029"}
SUPPRESS_PLAYLIST = {"a-117", "a-121", "KAIST-K029", "SEJONG-SJ005",
                     "SEJONG-SJ008"}
PLAYLIST_LABELS = {
    "SEJONG-SJ016": {
        "PL1xKqHsVFgvn9926Agmoi8qE86gZxBzEL": "창의SW융합노마드 (2021)",
        "PL1xKqHsVFgvlvky5GoI6hWHFJYgNotPfN": "난생처음 인공지능 (2021)",
    },
}
NON_COURSE_EPISODES = {
    "a-121": {"O3_bn2NIbbo", "VRWE5Ss5j7M"},
    "b-164": {"r6sGWTCMz2k", "yl2M3NLStlo"},
    "POSTECH-P015": {"r6sGWTCMz2k"},
}
EXPLICIT_FORMAT_NOTES = {
    "YONSEI-Y002": "정규 과목 녹화로 확인되지 않은 초청 강연",
    "YONSEI-Y001": "개별 실습·참고 영상",
    "SNU-C042": "다른 시기의 보충 영상",
    "SNU-C101": "최적화 소프트웨어 사용법 영상",
    "SEJONG-SJ003": "수업 외부의 도구 사용법·참고 영상",
    "SEJONG-SJ006": "딥러닝시스템 수업 영상 재사용",
    "SEJONG-SJ007": "2023년 인공지능 수업 영상 재사용",
    "SEJONG-SJ009": "2023년 딥러닝시스템 수업 영상 재사용",
    "SEJONG-SJ011": "2021년 인공지능 수업 영상 재사용",
}
REUSE = {"SNU-C042", "SEJONG-SJ003", "SEJONG-SJ006", "SEJONG-SJ007",
         "SEJONG-SJ009", "SEJONG-SJ011"}
PUBLIC_HOSTS = {"youtube", "university_host"}

# Batch-2 cross-checks use the normalized term field, plus these ref-scoped corrections.
SOCIAL_PSYCHOLOGY_PAGE = "https://k-class.korea.ac.kr/local/ubonline/open_view.php?id=197"
B2_CARD_FIXES = {
    "b2a-002": {"episode_count": 8},
    "b2a-005": {"platform": "Korea University k-class 열린강좌 (embedded YouTube)",
                "course_url": SOCIAL_PSYCHOLOGY_PAGE,
                "playlist_url": "https://www.youtube.com/playlist?list=PLL3t9Nt4HrfueYZ_EaZR1Y6ANTZCI5fXa"},
    "b2a-030": {"episode_count": 21},
    "b2a-032": {"term": "2013-2"},
    "b2a-036": {"term": "2024-2"},
    "b2b-010": {
        "playlist_url": "https://www.youtube.com/playlist?list=PLSN_PltQeOygElOprpbhzOu1W_bHO9M7X",
        "sample_episode_urls": ["https://www.youtube.com/watch?v=" + video
                                for video in ("vwyBc4JqpoY", "vZM9hNxNxGs", "cT9xwXzHvrE")],
        "episode_count": 13, "term": "2016-1",
        "term_evidence": "2016-1 행정학이론1 재생목록과 20160309~20160608 회차 제목",
    },
    "b2b-181": {"instructor": "윤태현"},
    "b2b-182": {"instructor": "신상진"},
    "b2b-186": {"instructor": "김종"},
    "b2b-198": {"instructor": "김경자", "term_evidence": "2010년 동계 계절학기 · 2011년 1월 녹화"},
    "b2b-305": {"episode_count": 26, "instructor": "Jeehoon Kang (강지훈)"},
    "b2b-314": {"episode_count": 18},
    "b2b-325": {"episode_count": 15, "term": "2020-1",
                "term_evidence": "강의자 과목 페이지의 2020년 봄 학기"},
    "b2b-334": {"episode_count": 22},
    "b2b-335": {"course": "EE847 생성형 인공지능 및 엔지니어링 응용 "
                          "(Generative AI and Engineering Applications; "
                          "Chat GPT-X and Generative Models for EM Systems Design)",
                "term": "2023-2", "term_evidence": "2023년 가을 강의계획서"},
}
B2_EPISODE_FIXES = {"b2b-305": {"TTVuUIhdn_g": "P_N2XRygDAk"}}
B2_REPLACED_EPISODE_SCOPES = {"b2b-010"}
B2_SUPPRESS_PLAYLIST = {"b2b-334"}
B2_OTHER_MOOC_COMPARISONS = {"b2b-336"}
B2_NOTES = {
    "b2a-002": "고려대 열린강좌에서 중복을 제외한 8개 녹화를 확인했습니다. "
               "회차 표시는 실제 영상 제목을 따릅니다.",
    "b2a-030": "중복을 제외한 21개 녹화입니다. 공개 목록은 3주차부터 시작합니다.",
    "b2a-032": "KOCW에 표시된 학기는 게시 시점입니다. 녹화 학기는 회차 제목을 따릅니다.",
    "b2b-039": "재생목록 제목에 ‘(삭제예정)’ 표시가 있습니다.",
    "b2a-035": "k-class 표기: 최춘곤",
    "b2b-183": "옴니버스 과목의 비지니스 커뮤니케이션 분담 강의자입니다.",
    "b2b-199": "강의 소개에는 ‘고급 일반물리학’으로 표기됩니다.",
    "b2b-305": "2020년 가을 당시 과목 코드는 CS492C입니다. 다른 과목의 설정 안내 영상은 제외했습니다.",
    "b2b-314": "공개 회차는 18개입니다. 재생목록에서 숨겨진 4개는 제외했습니다.",
    "b2b-325": "재생목록에서 반복된 회차를 제외하면 서로 다른 영상은 15개입니다.",
    "b2b-334": "강의 22회 중 확인한 회차를 연결합니다. 학생 프로젝트 발표는 제외했습니다.",
    "b2b-335": "2023년 가을 강의계획서에서 정규 학점 과목임을 확인했습니다.",
}
B2_RESIDUAL_VIDEO_FIELDS = {
    "KOREA-V037": {"department": "산업경영공학과 (일반대학원)"},
}
B2_RESIDUAL_PLAYLISTS = {
    "SEJONG-SJ016": {
        "remove": "PL1xKqHsVFgvlvky5GoI6hWHFJYgNotPfN",
        "keep": "PL1xKqHsVFgvn9926Agmoi8qE86gZxBzEL",
        "label": "창의융합노마드 (2021-2) — 과목소개 + 모듈A 난생처음 인공지능 입문",
    },
}


def git_show(root, revision, path):
    return subprocess.check_output(["git", "show", f"{revision}:{path}"], cwd=root)


def json_text(value):
    return json.dumps(value, ensure_ascii=False, indent=2) + "\n"


def inbox_from_env():
    return Path(os.environ.get("OCW_INBOX", ROOT.parent / "ocw-inbox-2026-12-07"))


def inbox_b2_from_env():
    return Path(os.environ.get("OCW_INBOX_B2", ROOT.parent / "ocw-inbox-batch2"))


def verified_manifest(inbox, expected=MANIFEST, members=INPUTS):
    variable = "OCW_INBOX" if expected == MANIFEST else "OCW_INBOX_B2"
    try:
        manifest = (inbox / "inputs.sha256").read_bytes()
    except FileNotFoundError:
        raise ValueError(f"Frozen inputs.sha256 is missing. Check {variable}.") from None
    digest = hashlib.sha256(manifest).hexdigest()
    if digest != expected:
        raise ValueError(f"Frozen inputs.sha256 digest mismatch for {variable}")
    entries = {}
    for line in manifest.decode().splitlines():
        checksum, filename = line.split(maxsplit=1)
        filename = filename.removeprefix("*")
        if filename not in members or filename in entries:
            raise ValueError("Unexpected manifest member")
        entries[filename] = checksum
    if entries.keys() != members:
        raise ValueError("Missing manifest member")
    for filename, checksum in entries.items():
        source = inbox / filename
        if source.is_symlink() or hashlib.sha256(source.read_bytes()).hexdigest() != checksum:
            raise ValueError(f"Frozen input checksum mismatch: {filename}")
    return digest


def domain(host, suffix):
    return host == suffix or host.endswith("." + suffix)


def signed_url(url):
    return any(key.casefold() in SIGNED_PARAMS for key, _ in parse_qsl(urlsplit(url).query,
                                                                       keep_blank_values=True))


def canonical_urls(url):
    """Return canonical viewing, episode, or playlist URLs in chain-key order."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.scheme not in {"http", "https"} or not host or parts.username or signed_url(url):
        return []
    params = dict(parse_qsl(parts.query))
    if host in YOUTUBE:
        video = params.get("v") if parts.path == "/watch" else None
        segments = parts.path.strip("/").split("/")
        if host == "youtu.be" and len(segments) == 1:
            video = segments[0]
        elif len(segments) == 2 and segments[0] in {"embed", "shorts", "live", "v"}:
            video = segments[1]
        urls = []
        if video and re.fullmatch(r"[\w-]{11}", video, flags=re.ASCII):
            urls.append("https://www.youtube.com/watch?v=" + video)
        playlist = params.get("list")
        if playlist and re.fullmatch(r"[\w-]+", playlist, flags=re.ASCII):
            urls.append("https://www.youtube.com/playlist?list=" + playlist)
        return urls
    path = unquote(parts.path)
    kept = VIEW_PARAMS.get((host, path), "").split()
    query = urlencode(([(key, params[key]) for key in kept if key in params]))
    safe = "/:()',&" if host == "ocw.sogang.ac.kr" and parts.port == 1935 else "/"
    return [urlunsplit((parts.scheme, parts.netloc, quote(path, safe=safe), query, ""))]


def canonical_set(urls):
    return list(dict.fromkeys(canonical for url in urls if url for canonical in canonical_urls(url)))


def youtube_identity(url):
    parts = urlsplit(url)
    if parts.hostname in YOUTUBE:
        params = dict(parse_qsl(parts.query))
        if parts.path == "/watch" and "v" in params:
            return "video", params["v"]
        if parts.path == "/playlist" and "list" in params:
            return "playlist", params["list"]
    return None


def platform_for(url):
    host = (urlsplit(url).hostname or "").rstrip(".")
    if host in YOUTUBE:
        return "youtube"
    if domain(host, "kocw.net") or domain(host, "kocw.or.kr"):
        return "kocw"
    if domain(host, "kmooc.kr"):
        return "kmooc"
    if domain(host, "kooc.kaist.ac.kr"):
        return "kooc"
    if host == "etl.snu.ac.kr":
        return "snuon"
    if host in {"ocw.sogang.ac.kr", "k-class.korea.ac.kr"}:
        return "university_ocw"
    if any(domain(host, suffix) for suffix in UNIVERSITY_SUFFIXES):
        return "university_server"
    return "other"


def complete_chain(url, chain, live=False):
    if not chain or chain.get("canonical_url") != url:
        return False
    hops = chain.get("redirect_chain") or []
    if not hops or hops[0].get("url") != url:
        return False
    terminal = chain.get("terminal_status")
    if not isinstance(terminal, int) or hops[-1].get("status") != terminal:
        return False
    if not (200 <= terminal < 300 or (not live and 400 <= terminal < 600)):
        return False
    return all(
        isinstance(hop.get("status"), int)
        and 300 <= hop["status"] < 400
        and hop.get("location")
        and urljoin(hop["url"], hop["location"]) == following.get("url")
        for hop, following in zip(hops, hops[1:])
    )


def chain_is_surviving(chain):
    return all(urlsplit(value).hostname and platform_for(value) != "kocw"
               for hop in chain["redirect_chain"]
               for value in [hop["url"]]) and not chain.get("any_kocw_hop", False)


def public_text(value, field):
    return " ".join((value or "").split())[:TEXT_LIMITS[field]]


def normalize_school(school):
    return school.upper().removesuffix(" UNIVERSITY")


def normalize_term(raw):
    value = str(raw or "").strip().lower()
    if value.startswith(("unknown", "mixed", "미상")):
        return "mixed" if value.startswith("mixed") else "unknown"
    match = re.match(r"((?:19|20)\d{2})(?:년)?\s*(.*)", value)
    if not match:
        return "unknown"
    year, rest = match.groups()
    if re.match(r"[- ]?1(?:학기|\b)|봄|spring", rest):
        return year + "-1"
    if re.match(r"[- ]?2(?:학기|\b)|가을|fall", rest):
        return year + "-2"
    if re.match(r"summer|여름|하계", rest):
        return year + "-summer"
    if re.match(r"winter|겨울|동계", rest):
        return year + "-winter"
    return year


def base_term(item):
    if item["year"] and item["semester"] in (1, 2):
        return f"{item['year']}-{item['semester']}"
    return "unknown"


def title_key(value):
    return "".join(character for character in value.casefold() if character.isalnum())


def course_term_key(school, course, term):
    return school, title_key(course), term


def offering_key(school, course, term, instructor):
    code = re.search(r"\b([A-Z]{2,6})\s*(\d{3,4}[A-Z]?)\b(?:\(([A-Z])\))?", course)
    name = "".join(part for part in code.groups() if part).casefold() if code else title_key(course)
    person = title_key(re.split(r"\s*[(/·]", instructor or "")[0])
    return [school, name, term, person]


def print_term(term):
    marks = {"1": "봄", "2": "가을", "summer": "하계 계절학기", "winter": "동계 계절학기"}
    year, _, semester = term.partition("-")
    if year == "unknown":
        return "미확인"
    if year == "mixed":
        return "여러 학기"
    return f"{year} {marks[semester]}" if semester in marks else f"{year}년 (학기 미확인)"


def corrected_term(ref, source_term, check):
    if ref in MIXED:
        return "mixed"
    return normalize_term(check.get("term") or source_term)


def fact_true(value):
    # The top-level check uses booleans, with two annotated affirmative values in U2x.
    return value is True or isinstance(value, str) and value.casefold().startswith("true (")


def check_accepted(check):
    return (check.get("verdict") in {"accept", "accept_with_fix"}
            and all(fact_true(check.get(field))
                    for field in ("school_ok", "regular_course_ok", "access_ok")))


def sample_failures(draw, checks, schools, seed=20261207):
    if draw["seed"] != seed:
        raise ValueError("Unexpected sample seed")
    failed = set()
    seen = set()
    for school, refs in draw["draws"].items():
        school = normalize_school(school)
        if not refs or len(set(refs)) != len(refs) or seen.intersection(refs):
            raise ValueError("Invalid sample draw")
        seen.update(refs)
        if any(schools[ref] != school for ref in refs):
            raise ValueError("Sample school mismatch")
        errors = sum(checks[ref]["verdict"] in {"reject", "unknown"} for ref in refs)
        if errors * 100 > 15 * len(refs):
            failed.add(school)
    return failed


def mooc(raw, resolution, check):
    if platform_for(raw["course_url"] or "") in {"kmooc", "kooc"}:
        return True
    if MOOC_PLATFORM.search(raw["platform"] or ""):
        return True
    return any(MOOC_OWNERSHIP.search(source or "") for source in (
        # Crosschecks can explicitly rule out MOOC ownership, e.g. "not K-MOOC".
        *(resolution.get(field) for field in ("host", "channel", "evidence")),
        *(check.get(field) for field in ("identity", "term_evidence", "fix", "note")),
        *check.get("evidence_urls", []),
    ))


def branch_campus(raw, check):
    description = f"{raw['notes']} {check.get('fix', '')}".casefold()
    for aliases, campus in [
        (("erica", "에리카"), "ERICA"),
        (("korea_sejong", "koreasejong", "세종캠퍼스"), "세종"),
        (("mirae", "wonju", "미래캠퍼스"), "미래"),
    ]:
        if any(alias in description for alias in aliases):
            return campus
    return None


def course_listing_url(url):
    parts = urlsplit(url)
    identifier = COURSE_LISTING_IDS.get((parts.hostname, parts.path))
    return identifier is not None and identifier in dict(parse_qsl(parts.query))


def university_listing(raw, urls, *, allow_hyu=True):
    source = raw["university_course_evidence"]
    return (
        (allow_hyu and "OCW-HYU" in source)
        or any(course_listing_url(url) for url in urls)
        or source.startswith("Instructor-run course homepage")
        or source.startswith('Channel is linked as "YouTube Videos (20-2)"')
        or "is linked as the lecture-recording channel from" in source
    )


def batch2_university_listing(raw, urls, resolution, check):
    generic = university_listing(raw, urls, allow_hyu=False)
    if raw["school"] != "HANYANG":
        return generic
    channel_evidence = (raw["university_course_evidence"], resolution.get("evidence", ""),
                        check.get("term_evidence", ""), check.get("note", ""))
    return generic or (
        any((youtube_identity(url) or ("",))[0] == "playlist" for url in urls)
        and any(B2_HYU_CHANNEL.search(text) for text in channel_evidence)
    ) or (
        resolution.get("class") == "youtube" and B2_HYU_CHANNEL.search(resolution.get("evidence", ""))
        and any((youtube_identity(url) or ("",))[0] == "video" for url in urls)
    ) or any(urlsplit(url).hostname == B2_HCMS for url in urls)


def batch2_rights_request(check, fill):
    texts = (check.get("note"), check.get("term_evidence"), check.get("fix"),
             fill.get("evidence_quote"), fill.get("note"))
    return any(text and B2_RIGHTS_HOLDER.search(text) and B2_KEEP_PRIVATE.search(text)
               for text in texts)


def eligibility_reason(host, is_mooc, access, check, listing, school_failed):
    if is_mooc:
        return "excluded_mooc"
    if host == "kocw_only":
        return "excluded_kocw_only"
    if check:
        if check["verdict"] == "unknown":
            return "held_crosscheck_unknown"
        if not check_accepted(check):
            if check["school_ok"] is False:
                return "excluded_wrong_school"
            if check["regular_course_ok"] is False:
                return "excluded_not_regular_course"
            if check["access_ok"] is False:
                return "excluded_login_or_hidden"
            return "excluded_crosscheck_reject"
    elif school_failed:
        return "held_school_sample_gate"
    elif not listing:
        return "held_crosscheck_unknown"
    if access != "no_login":
        return "excluded_login_or_hidden"
    if host not in PUBLIC_HOSTS:
        return "held_host_unverified"
    return None


def normalize_finders(bundle, batch=1):
    candidates, dispositions = {}, {}
    for group in "abc":
        document = bundle[f"videos-{group}.json"]
        for raw in document["candidates"]:
            # A spells school names as acronyms/title case, B adds University, C uses slugs.
            item = raw | {"school": normalize_school(raw["school"])}
            if batch == 1:
                item["instructor"] = public_text(raw["instructor"], "instructor") or None
            if group == "a" and batch == 1:
                item["department"] = re.sub(r"^\(not stated; KOCW 주제분류: (.*)\)$", r"\1",
                                            raw["department"] or "")
            elif group == "b":
                item["department"] = (raw["department"] or "").removeprefix("KOCW subject: ")
                if batch == 1:
                    item["instructor"] = (item["instructor"] or "").split(" — inferred from channel")[0] or None
            elif group == "c":
                description = raw["department"] or ""
                category = description.removeprefix("Sogang OCW category: ")
                item["department"] = SOGANG_FIELDS.get(category, description)
            if item["school"] not in SCHOOLS or item["cand_id"] in candidates:
                raise ValueError("Unexpected candidate identity")
            candidates[item["cand_id"]] = item
        for record in document.get("existing_dispositions", []):
            if record["id"] in dispositions:
                raise ValueError("Duplicate materials ID in finder data")
            dispositions[record["id"]] = record
    return candidates, dispositions


def watch_index(watch, evidence):
    episode_ids = {
        (ref.upper(), url) for ref, url in re.findall(
            r"\| \[([\w-]+)\]\(watch\.md#[\w-]+\) \| \[[^\]]+\]\((https?://[^)]+)\)", evidence
        )
    }
    records = defaultdict(dict)
    blocks = re.split(r'<a id="([\w-]+)"></a>', watch)
    for ref, block in zip(blocks[1::2], blocks[2::2]):
        for label, original in MD_LINK.findall(block):
            for url in canonical_urls(original):
                identity = youtube_identity(url)
                if not identity:
                    continue
                ref = ref.upper()
                if identity[0] == "video" and (ref, url) not in episode_ids:
                    raise ValueError(f"Baseline watch episode has no playback record: {ref}")
                records[ref][url] = (label, "other_course_reuse" if "다른 수업" in label or ref in REUSE
                                     else "own_course")
    return records


def group_index(rows, key):
    groups = defaultdict(list)
    for row in rows:
        groups[row[key]].append(row)
    return groups


def unique_observations(rows, key, verdict=None):
    index = {}
    for row in rows:
        identity = key(row)
        if identity in index and (row if verdict is None else verdict(row)) != (
            index[identity] if verdict is None else verdict(index[identity])
        ):
            raise ValueError("Conflicting frozen observations within one batch")
        index.setdefault(identity, row)
    return index


@dataclass
class Evidence:
    checks: dict
    resolutions: dict
    playback: dict
    hosts: dict
    chains: dict
    watch: dict
    batch: int = 1
    scoped_playback: dict | None = None
    instructor_fills: dict | None = None

    def live(self, url):
        chain = self.chains.get(url)
        return complete_chain(url, chain, live=True) and chain_is_surviving(chain)

    def played(self, url):
        return self.live(url) and (
            url in self.playback or any(
                url in links and youtube_identity(url)[0] == "video" for links in self.watch.values()
            )
        )

    def proof(self, ref, url):
        if self.scoped_playback is not None:
            return self.scoped_playback.get((ref, url), {})
        proof = self.playback.get(url, {})
        return proof if proof.get("id") == ref else {}

    def played_for(self, ref, url):
        proof = self.proof(ref, url)
        return bool(proof and proof.get("result", "played") == "played" and self.live(url))

    def youtube_listing(self, ref, url):
        if self.batch == 2:
            resolution = self.resolutions.get(ref, {})
            check = self.checks.get(ref, {})
            return (course_listing_url(url) and self.live(url) and (
                (resolution.get("kclass_page_loaded_without_login") is True
                 and url in canonical_set(resolution["urls"]))
                or (check_accepted(check) and url in canonical_set(check["evidence_urls"]))
            ))
        return (course_listing_url(url)
                and url in canonical_set(self.resolutions.get(ref, {}).get("urls", []))
                and self.live(url)
                and any(url in canonical_urls(check["viewing_url"])
                        and check.get("out_of_scope") and not check["viewing_login_wall"]
                        and check["viewing_status"] == 200 for check in self.hosts[ref]))

    def media(self, results):
        for result in results:
            if (result["result"] != "media_reachable" or not result["media_ok"]
                    or result["signed_url"] or result["viewing_login_wall"]
                    or not 200 <= result["viewing_status"] < 300
                    or platform_for(result["viewing_url"]) not in {"university_ocw", "university_server"}
                    or (result["encrypted"] and result["key_status"] != 200)):
                continue
            urls = [canonical_urls(result[field]) for field in ("viewing_url", "episode_url", "final_url")]
            if not all(len(options) == 1 for options in urls):
                continue
            viewing, player, media = (options[0] for options in urls)
            media_chain = self.chains.get(media)
            media_ok = self.live(media)
            if (self.batch == 2 and result["ref"] in B2_REFERER_MEDIA
                    and urlsplit(player).hostname == B2_HCMS):
                # These frozen player probes sent Referer when the direct chain returned 4xx.
                media_ok |= (complete_chain(media, media_chain) and chain_is_surviving(media_chain)
                             and 400 <= media_chain["terminal_status"] < 500)
            if self.live(viewing) and self.live(player) and media_ok:
                yield viewing, player


def playback_index(rows):
    def key(row):
        urls = canonical_urls(row["url"])
        if len(urls) != 1 or (youtube_identity(urls[0]) or ("",))[0] != "video":
            raise ValueError("Playback record does not identify one canonical watch URL")
        return row["id"], urls[0]

    return unique_observations(
        rows, key, lambda row: row["result"],
    )


def evidence_indexes(bundle, batch):
    chains = bundle["chains.json"]
    hosts = bundle["host-check.json"]
    if any(row.get("batch", 1) != batch for row in chains + hosts):
        raise ValueError("Unexpected batch on redirect or host evidence")
    chains = unique_observations(
        chains, lambda row: row["canonical_url"],
        lambda row: (row["terminal_status"], row["redirect_chain"], row["any_kocw_hop"]),
    )
    hosts = unique_observations(
        hosts, lambda row: (row["ref"], tuple(canonical_urls(row["episode_url"])) or row["episode_url"]),
        lambda row: tuple(row.get(key) for key in (
            "result", "viewing_url", "final_url", "viewing_status", "viewing_login_wall",
            "signed_url", "media_ok", "encrypted", "key_status", "out_of_scope",
        )),
    )
    return chains, group_index(hosts.values(), "ref")


def load_inputs(inbox, root, base):
    digest = verified_manifest(inbox)
    bundle = {name: json.loads((inbox / name).read_bytes()) for name in INPUTS if name.endswith(".json")}
    candidates, dispositions = normalize_finders(bundle)
    checks = unique_observations(
        (row for name in ("crosscheck.json", "crosscheck-topup.json") for row in bundle[name]["records"]),
        lambda row: row["ref"],
    )
    watch = watch_index(*(git_show(root, base, f"catalog/{filename}.md").decode()
                          for filename in ("watch", "watch-evidence")))
    playback = playback_index(bundle["playback-merged.json"])
    chains, hosts = evidence_indexes(bundle, 1)
    evidence = Evidence(checks, unique_observations(bundle["kocw-resolve.json"], lambda row: row["cand_id"]),
                        {url: row for (_, url), row in playback.items() if row["result"] == "played"},
                        hosts, chains, watch, scoped_playback=playback)
    failures = sample_failures(bundle["redraw.json"], checks,
                               {ref: row["school"] for ref, row in candidates.items()})
    return digest, candidates, dispositions, evidence, failures


def verify_batch2_sample(sample, candidates, checks, resolutions):
    schools = {ref: item["school"] for ref, item in candidates.items()}
    frame = defaultdict(list)
    for ref, raw in sorted(candidates.items()):
        resolution = resolutions.get(ref, {})
        if resolution.get("class", "youtube") in PUBLIC_HOSTS and not mooc(raw, resolution, {}):
            frame[schools[ref]].append(ref)
    frames = {normalize_school(school): refs for school, refs in sample["frames"].items()}
    draws = {normalize_school(school): refs for school, refs in sample["draws"].items()}
    if frame != frames or frames.keys() != draws.keys():
        raise ValueError("Batch 2 sample frame does not match the candidate inventory")
    for school, refs in frames.items():
        size = max((len(refs) + 3) // 4, min(5, len(refs)))
        if set(draws[school]) != set(random.Random(20261208).sample(refs, size)):
            raise ValueError("Batch 2 sample draw does not match the frozen seed")
    required = {ref for refs in draws.values() for ref in refs}
    required.update(ref for ref, raw in candidates.items() if raw["match"]["state"] == "unresolved")
    if required - checks.keys():
        raise ValueError("Batch 2 sample or unresolved candidate is missing a cross-check")
    return sample_failures(sample, checks, schools, seed=20261208)


def load_batch2(inbox):
    digest = verified_manifest(inbox, MANIFEST_B2, INPUTS_B2)
    bundle = {name: json.loads((inbox / name).read_bytes())
              for name in INPUTS_B2 if name.endswith(".json")}
    candidates, dispositions = normalize_finders(bundle, batch=2)
    if dispositions:
        raise ValueError("Batch 2 unexpectedly includes baseline dispositions")
    checks = unique_observations(
        (row for part in (1, 2) for row in bundle[f"crosscheck-{part}.json"]["records"]),
        lambda row: row["ref"],
    )
    resolutions = unique_observations(
        (row for part in (1, 2) for row in bundle[f"kocw-resolve-{part}.json"]),
        lambda row: row["cand_id"],
    )
    if (resolutions.keys() - candidates.keys() or any(row["batch"] != 2 for row in resolutions.values())
            or checks.keys() - (candidates.keys() | B2_RESIDUAL_VIDEO_FIELDS.keys()
                                | B2_RESIDUAL_PLAYLISTS.keys())):
        raise ValueError("Batch 2 evidence references the wrong inventory")
    if {ref for ref, row in checks.items() if row["verdict"] == "accept_with_fix"} != (
        B2_CARD_FIXES.keys() | B2_RESIDUAL_VIDEO_FIELDS.keys() | B2_RESIDUAL_PLAYLISTS.keys()
    ):
        raise ValueError("Batch 2 cross-check fixes do not match the ref-scoped corrections")
    playback = playback_index(bundle["playback.json"])
    chains, hosts = evidence_indexes(bundle, 2)
    if ({ref for ref, _ in playback} - (candidates.keys() | B2_RESIDUAL_PLAYLISTS.keys()
                                       | B2_RESIDUAL_VIDEO_FIELDS.keys())
            or hosts.keys() - candidates.keys()):
        raise ValueError("Batch 2 media evidence references the wrong inventory")
    failures = verify_batch2_sample(bundle["sample.json"], candidates, checks, resolutions)
    fills = unique_observations(bundle["instructor-fill.json"]["records"], lambda row: row["ref"])
    if fills.keys() != set(bundle["instructor-todo.json"]) or fills.keys() - candidates.keys():
        raise ValueError("Batch 2 instructor evidence references the wrong inventory")
    return digest, candidates, Evidence(checks, resolutions, {}, hosts, chains, {}, 2, playback, fills), failures


def record_link(url, label, term, level, ref, relation="own_course", date=DATE, format_note=None):
    platform = platform_for(url)
    link = {
        "label": public_text(label, "label"), "url": url, "platform": platform,
        "host": "youtube" if platform == "youtube" else "university_host",
        "access": "no_login", "recording_term": term, "evidence_level": level,
        "checked_date": date, "relation": relation, "source_ref": ref,
    }
    if format_note:
        link["format_note"] = format_note
    return link


def episode_allowed(ref, url):
    return youtube_identity(url)[1] not in NON_COURSE_EPISODES.get(ref, set())


def export_urls(urls):
    """Keep public course evidence and stable video URLs from explicit input fields."""
    result = []
    for raw in urls:
        if not raw:
            continue
        parts = urlsplit(raw)
        if parts.username or signed_url(raw):
            continue
        if platform_for(raw) == "kocw" and parts.path == "/home/cview.do":
            course_id = dict(parse_qsl(parts.query)).get("cid", "")
            if re.fullmatch(r"[a-zA-Z0-9]+", course_id):
                result.append(urlunsplit((parts.scheme, parts.netloc, parts.path,
                                          urlencode({"cid": course_id}), "")))
        elif platform_for(raw) in {"kmooc", "kooc"}:
            result.extend(canonical_urls(raw))
        elif platform_for(raw) in {"youtube", "university_ocw", "university_server", "snuon"}:
            if not re.search(r"\.(?:m3u8|mpd|mp4|m4s|ts)$", parts.path, re.I):
                result.extend(canonical_urls(raw))
    return list(dict.fromkeys(result))


def export_record(ref, school, course, outcome, reason, term, links, urls, destination=None):
    return {
        "ref": ref, "school": school, "course": public_text(course, "course"),
        "outcome": outcome, "reason": reason,
        "evidence_level": next((link["evidence_level"] for link in links
                                if link["evidence_level"] in VERIFIED), None),
        "recording_term": term, "urls": export_urls([*urls, *(link["url"] for link in links)]),
        "checked_date": DATE, "destination_id": destination,
    }


def choose_candidate_links(ref, urls, evidence, term, host):
    links = []
    if host == "youtube":
        for url in urls:
            proof = evidence.proof(ref, url)
            if proof and episode_allowed(ref, url) and evidence.played_for(ref, url):
                links.append(record_link(url, proof["last"]["title"], term, "playback_verified", ref))
    elif host == "university_host":
        for index, (_, player) in enumerate(dict.fromkeys(evidence.media(evidence.hosts[ref])), 1):
            links.append(record_link(player, f"확인 회차 {index}", term, "media_reachable", ref,
                                     date=DATE if evidence.batch == 2 else "2026-12-06"))
    return links


def batch2_card(ref, raw):
    raw = raw | B2_CARD_FIXES.get(ref, {})
    if ref == "b2a-035":
        raw["instructor"] = "최준곤"
    for field in ("course", "instructor", "department"):
        raw[field] = clean_batch2_field(raw[field], field)
    if replacements := B2_EPISODE_FIXES.get(ref):
        episodes = []
        for url in raw["sample_episode_urls"]:
            identity = youtube_identity(url)
            if identity and identity[1] in replacements:
                url = "https://www.youtube.com/watch?v=" + replacements[identity[1]]
            episodes.append(url)
        raw["sample_episode_urls"] = list(dict.fromkeys(episodes))
    return raw


def clean_batch2_field(value, field):
    if value is None:
        return None
    value = value.strip()
    if field == "department" and (subject := B2_KOCW_SUBJECT.fullmatch(value)):
        value = subject[1].rsplit(">", 1)[-1].strip()
    if field != "course" and B2_PLACEHOLDER.match(value):
        return None
    if field == "instructor" and B2_CHANNEL_INFERENCE.search(value):
        return None
    value = re.sub(r"\([^()]*\)", lambda group: "" if RESEARCH_ANNOTATION.search(group[0]) else group[0],
                   value)
    value = public_text(value, field)
    if field == "instructor":
        return value.rstrip(" .,:;!?。…") or None
    return value


def batch2_urls(ref, raw, resolution, check):
    original = [raw["course_url"], raw["playlist_url"], *raw["sample_episode_urls"]]
    if ref in B2_REPLACED_EPISODE_SCOPES:
        # The resolver's old playlist and episodes do not establish the corrected offering.
        return original
    resolved_ids = resolution.get("youtube_ids", []) + resolution.get("youtube_ids_on_kocw", [])
    urls = [*original, *resolution.get("urls", []), *check.get("evidence_urls", []),
            *("https://www.youtube.com/watch?v=" + video for video in resolved_ids)]
    removed = B2_EPISODE_FIXES.get(ref, {})
    return [url for url in urls if not url or (youtube_identity(url) or (None, None))[1] not in removed]


def batch2_term(value):
    return normalize_term(re.sub(r"^(\d{4})-(?=여름|겨울|하계|동계|summer|winter)",
                                 r"\1 ", value or "", flags=re.I))


def episode_dates(titles):
    for title in titles:
        for match in B2_RECORDING_DATE.finditer(title):
            digits = (match["dotted"] or match["compact"]).replace(".", "")
            try:
                yield datetime.strptime(digits, "%y%m%d" if len(digits) == 6 else "%Y%m%d").date()
            except ValueError:
                continue


def episode_date_term(recording):
    month = recording.month
    if month < 3:
        return f"{recording.year - 1}-winter"
    semester = "1" if month <= 6 else "summer" if month <= 8 else "2"
    return f"{recording.year}-{semester}"


def episode_season_term(recording):
    month = recording.month
    if (6, 15) <= (month, recording.day) <= (8, 31):
        return f"{recording.year}-summer"
    if month == 12:
        return f"{recording.year}-winter"
    if month < 3:
        return f"{recording.year - 1}-winter"


def batch2_recording_term(ref, raw, evidence, urls):
    check = evidence.checks.get(ref, {})
    resolution = evidence.resolutions.get(ref, {})
    term = batch2_term(raw["term"])
    checked_term = batch2_term(check.get("term"))
    confirmed = check_accepted(check) and "-" in term and checked_term == term
    titles = [(evidence.proof(ref, url).get("last") or {}).get("title") for url in urls
              if (youtube_identity(url) or ("",))[0] == "video" and episode_allowed(ref, url)]
    titles.extend(host.get("episode_title") or host.get("title") for host in evidence.hosts.get(ref, ()))
    term_evidence = (raw["term_evidence"], check.get("term_evidence"), resolution.get("evidence"))
    for prose in filter(None, term_evidence):
        for quoted in B2_TITLE_QUOTES.finditer(prose):
            titles.extend(match[1] or match[2] for match in
                          re.finditer(r""""([^"]+)"|'([^']+)'""", quoted[1]))
    dates = set(episode_dates(filter(None, titles)))
    if not dates:
        return (checked_term if check.get("term") else term), "", False

    playlist_evidence = (*term_evidence, raw.get("university_course_evidence"), check.get("note"))
    labels = [raw["term"] or ""]
    for prose in filter(None, playlist_evidence):
        labels.extend(next(filter(None, match.groups())) for match in B2_PLAYLIST_TITLE.finditer(prose))
    seasons = {season for season, pattern in B2_SEASON_LABELS.items()
               if any(pattern.search(label) for label in labels)}
    if seasons:
        season_terms = {episode_season_term(recording) for recording in dates}
        if len(season_terms) == 1:
            season_term = season_terms.pop()
            if season_term and season_term.split("-")[1] in seasons:
                return season_term, B2_RECORDING_NOTE if season_term != term else "", False

    remaining_dates = {recording for recording in dates if recording.month not in {6, 12}}
    if not seasons and remaining_dates != dates:
        remaining_terms = {episode_date_term(recording) for recording in remaining_dates}
        return (term, "", False) if confirmed or remaining_terms == {term} else ("unknown", "", True)

    terms = {episode_date_term(recording) for recording in dates}
    if len(terms) == 1:
        dated_term = terms.pop()
        return dated_term, B2_RECORDING_NOTE if dated_term != term else "", False
    return (term, "", False) if confirmed else ("unknown", "", True)


def batch2_kocw_instructors(candidates, evidence):
    names = defaultdict(set)
    for ref, card in candidates.items():
        course_page = card["course_url"]
        if (not course_page or platform_for(course_page) != "kocw"
                or urlsplit(course_page).path != "/home/cview.do"):
            continue
        raw = batch2_card(ref, card)
        if not raw["instructor"]:
            continue
        urls = canonical_set(batch2_urls(ref, raw, evidence.resolutions.get(ref, {}),
                                        evidence.checks.get(ref, {})))
        term, _, unclear = batch2_recording_term(ref, raw, evidence, urls)
        if not unclear and "-" in term:
            names[course_term_key(raw["school"], raw["course"], term)].add(raw["instructor"])
    return {key: next(iter(values)) for key, values in names.items() if len(values) == 1}


def candidate_record(ref, raw, evidence, failures, items):
    dated_note = ""
    unclear_term = False
    if evidence.batch == 2:
        raw = batch2_card(ref, raw)
        fill = (evidence.instructor_fills or {}).get(ref, {})
        if fill.get("status") == "found":
            raw["instructor"] = clean_batch2_field(fill["instructor"], "instructor")
            raw["department"] = clean_batch2_field(fill["department"] or raw["department"], "department")
    school, course = raw["school"], raw["course"]
    check = evidence.checks.get(ref, {})
    resolution = evidence.resolutions.get(ref, {})
    if ref == "a-063":
        course = "기술창업과 R&D CEO"
    raw_urls = (batch2_urls(ref, raw, resolution, check) if evidence.batch == 2 else
                [raw["course_url"], raw["playlist_url"], *raw["sample_episode_urls"],
                 *resolution.get("urls", []), *check.get("evidence_urls", [])])
    urls = canonical_set(raw_urls)
    if evidence.batch == 2:
        term, dated_note, unclear_term = batch2_recording_term(ref, raw, evidence, urls)
    else:
        term = corrected_term(ref, raw["term"], check)
    host = resolution.get("class")
    if not host:
        if any(platform_for(url) == "youtube" for url in urls):
            host = "youtube"
        elif any(platform_for(url) in {"university_ocw", "university_server"} for url in urls):
            host = "university_host"
        else:
            host = "unknown"
    listing = (batch2_university_listing(raw, urls, resolution, check) if evidence.batch == 2
               else university_listing(raw, urls))
    # This cross-check mentions a different, previously excluded MOOC in its identity comparison.
    ownership_check = check | {"identity": ""} if ref in B2_OTHER_MOOC_COMPARISONS else check
    reason = eligibility_reason(host, mooc(raw, resolution, ownership_check), raw["access"], check,
                                listing, school in failures)
    if evidence.batch == 2 and batch2_rights_request(check, fill):
        reason = "excluded_rights_request"
        raw_urls = []
    elif unclear_term and (reason is None or reason.startswith("held_")):
        reason = "held_identity_ambiguous"
    elif ref == "b-064":  # 대부분 학생 발표 회차인 세미나
        reason = "excluded_not_regular_course"
    elif ref == "b-065":  # 영상에서 개설 학기와 과목 코드를 확인할 수 없음
        reason, term = "held_identity_ambiguous", "unknown"
        course = "Machine Learning and Reinforcement Learning"
        raw_urls = [raw["playlist_url"], *raw["sample_episode_urls"]]

    links = choose_candidate_links(ref, urls, evidence, term, host) if reason is None else []
    if reason is None and not links:
        if any(signed_url(url) for url in raw_urls if url):
            reason = "held_signed_url"
        else:
            reason = "held_playback_unconfirmed" if host == "youtube" else "held_host_unverified"

    instructor = raw["instructor"]
    unknown_instructor = evidence.batch == 2 and instructor is None
    key = offering_key(school, course, term, instructor)
    identity = check.get("identity", "")
    matched = [item for item in items.values() if item["school"] == school
               and offering_key(school, item["course"], base_term(item),
                                existing_instructor(item))[1] == key[1]]
    related = sorted({*raw["match"]["ids"], *(item["id"] for item in matched)})
    exact = [item["id"] for item in matched if not unknown_instructor and offering_key(
        school, item["course"], base_term(item), existing_instructor(item)
    ) == key and (term != "unknown" or identity == item["id"])]
    if reason is None:
        uncertain_match = (not unknown_instructor and key[3] and raw["match"]["state"] != "new"
                           and not exact and not re.match(r"^new(?: |$)", identity))
        if (not key[1] or len(exact) > 1
                or (not unknown_instructor and not key[3]) or uncertain_match
                or (not exact and "-" not in term)):
            reason = "held_identity_ambiguous"
    if reason:
        return None, export_record(
            ref, school, course, "held" if reason.startswith("held_") else "excluded",
            reason, term, links, raw_urls
        )

    playlist = next((url for url in canonical_set([raw["playlist_url"], raw["course_url"]])
                     if youtube_identity(url) and youtube_identity(url)[0] == "playlist"
                     and evidence.live(url) and ref not in SUPPRESS_PLAYLIST
                     and ref not in B2_SUPPRESS_PLAYLIST), None)
    viewing = next((url for url, _ in evidence.media(evidence.hosts[ref])), None)
    course_url = viewing if host == "university_host" else playlist
    if host == "youtube":
        course_url = next((url for url in urls if evidence.youtube_listing(ref, url)), course_url)
    course_url = course_url or links[0]["url"]
    if unknown_instructor:
        key = [*course_term_key(school, public_text(course, "course"), term),
               youtube_identity(playlist)[1] if playlist else course_url]
    year, semester = term.split("-", 1) if "-" in term else (None, None)
    notes = {
        "a-117": "2020년 고려대 녹화 표본. 이후 실습 영상은 제외했습니다.",
        "a-118": "채널 이름이 바뀌었습니다. 대학 표기는 과목 홈페이지와 강의계획서를 따릅니다.",
        "a-121": "2020~2021년 고려대 영상 가운데 확인한 회차입니다.",
        "b-007": "2015년 여름 계절학기 수업 녹화입니다. KOCW에는 2015년 1학기로 표시됩니다.",
        "b-164": "다른 제작자의 보충 영상은 제외했습니다.",
        "b-167": "재생목록 제목은 21-1, 회차 제목은 2021-2로 표시됩니다. 녹화 학기는 회차 제목을 따릅니다.",
        "c-038": "파일 날짜에 따라 봄 녹화로 추정했습니다. 과목 안내에는 가을로 적혀 있습니다.",
    }
    record = {
        "school": school, "department": raw["department"] if evidence.batch == 2
        else public_text(raw["department"], "department"),
        "course": public_text(course, "course"), "instructor": instructor,
        "year": int(year) if year else None,
        "semester": int(semester) if semester in {"1", "2"} else semester, "term": term,
        "recording_term_evidence": (dated_note or B2_CARD_FIXES.get(ref, {}).get("term_evidence")
                                    or ("독립 검토의 녹화 학기 근거" if check
                                        else "대학 과목 목록 또는 수업 영상 제목의 학기")),
        "kind": "course_recording", "host": host, "access": "no_login",
        "course_url": course_url, "playlist_url": playlist, "episodes": links, "related_ids": related,
        "evidence": list(dict.fromkeys([course_url, *([playlist] if playlist else []),
                                       *(link["url"] for link in links)])),
        "notes": " · ".join(filter(None, (B2_NOTES.get(ref, notes.get(ref, "")), dated_note))),
        "reason": "attached_existing" if exact else "admitted",
        "source_ref": ref, "offering_key": key,
    }
    campus = branch_campus(raw, check)
    if campus:
        record["campus"] = campus
    destination = exact[0] if exact else None
    outcome = "attached_existing" if exact else "admitted_new"
    return record, export_record(ref, school, course, outcome, record["reason"], term, links,
                                 [*raw_urls, *record["evidence"]], destination)


def existing_instructor(item):
    provider = re.split(r"\s*(?: / | · )", item["provider"] or "")[0]
    if item["id"].startswith("SEJONG-SJ") and "연구소·" in provider:
        provider = provider.split("연구소·", 1)[1]
    if (provider.startswith(("학생", "개인 공개", "조교 코드베이스"))
            or any(marker in provider for marker in ("연구소", "강좌 소개", "채널", "수업팀"))
            or re.search(r"\bLab\b", provider, re.I)
            or re.fullmatch(r"[\w@-]+", provider, re.ASCII)):
        return None
    provider = re.sub(r"^README 표기:\s*|(?: 표기| 홈페이지| 개인 페이지| 수업| 등)$", "", provider)
    return public_text(provider, "instructor") or None


def existing_record(item, disposition, evidence):
    ref = item["id"]
    check = evidence.checks.get(ref, {})
    watch = evidence.watch.get(ref, {})
    originals = disposition["video_urls"]
    urls = list(dict.fromkeys([*watch, *canonical_set(originals + check.get("evidence_urls", []))]))
    term = corrected_term(ref, None, check)
    links = []
    for url in urls:
        identity = youtube_identity(url)
        if not identity:
            continue
        watch_label, relation = watch.get(url, ("", "other_course_reuse" if ref in REUSE else "own_course"))
        if identity[0] == "playlist":
            continue
        if not evidence.played(url) or not episode_allowed(ref, url):
            continue
        proof = evidence.playback.get(url, {})
        label = watch_label or proof.get("last", {}).get("title", "영상 회차")
        recording = "2022-2" if ref == "KAIST-K029" else term
        links.append(record_link(url, label, recording, "playback_verified", ref, relation,
                                 date="2026-12-06" if url in watch else DATE,
                                 format_note=EXPLICIT_FORMAT_NOTES.get(ref)))
    named = check.get("identity", "").split(" (")[0] == ref
    qualifying_term = term not in {"unknown", "mixed"} or (
        term == "unknown" and base_term(item) == "unknown" and named
    )
    qualifies = any(link["relation"] == "own_course" for link in links)
    note = EXPLICIT_FORMAT_NOTES.get(ref, "")
    state = disposition["disposition"]
    status, reason = "no_public_video_found", None
    if state == "not_checked":
        status, reason = "not_checked", "held_crosscheck_unknown"
    elif state in {"video_in_catalog", "video_found"}:
        if any(domain(urlsplit(url).hostname or "", "dropbox.com") for url in originals):
            status, reason = "held", "held_host_unverified"
            note = "Dropbox 영상은 이번 범위에서 보류했습니다. 녹화 학기 " + print_term(term)
        elif check.get("verdict") == "reject":
            reason = ("excluded_not_regular_course" if check["regular_course_ok"] is False
                      else "excluded_crosscheck_reject")
        elif not check_accepted(check):
            status, reason = "held", "held_crosscheck_unknown"
        elif not named or not qualifying_term:
            status, reason = "held", "held_identity_ambiguous"
        elif not qualifies:
            status, reason = "held", "held_playback_unconfirmed"
        else:
            status, reason = "public_video", "admitted"

    if status == "public_video" and ref not in SUPPRESS_PLAYLIST:
        for url in urls:
            identity = youtube_identity(url)
            if identity and identity[0] == "playlist" and evidence.live(url):
                label = PLAYLIST_LABELS.get(ref, {}).get(identity[1], "재생목록")
                links.append(record_link(url, label, term, "chain_ok", ref))

    instructor = existing_instructor(item)
    data = {"status": status, "links": links, "note": note, "reason": reason,
            "recording_term": term, "instructor": instructor}
    if status == "public_video":
        data["offering_key"] = offering_key(item["school"], item["course"], term, instructor)
    return data, export_record(ref, item["school"], item["course"], status, reason, term, links,
                               [*originals, *check.get("evidence_urls", []), *watch])


def mark_reuse(materials, videos):
    owners = defaultdict(list)
    for item in [*materials.values(), *videos]:
        links = item["lecture_video"]["links"] if "lecture_video" in item else item["episodes"]
        for link in links:
            owners[link["url"]].append(link)
    for links in owners.values():
        if len(links) > 1 and sum(link["relation"] == "own_course" for link in links) <= 1:
            for link in links:
                link["shared_reason"] = "다른 수업의 녹화를 참고 자료로 재사용"


def release_registry(root):
    known = {}
    highest = dict.fromkeys(SCHOOLS, 0)
    for school in SCHOOLS:
        path = f"data/videos/{school.lower()}.json"
        if not subprocess.check_output(["git", "ls-tree", RELEASE, "--", path], cwd=root):
            continue
        for row in json.loads(git_show(root, RELEASE, path)):
            ref, identifier = row["source_ref"], row["id"]
            if ref in known or identifier in known.values() or not re.fullmatch(school + r"-V\d{3}", identifier):
                raise ValueError("Invalid video identity at the batch-1 release")
            known[ref] = identifier
            highest[school] = max(highest[school], int(identifier.rsplit("V", 1)[1]))
    if known.get(RETIREMENT["source_ref"]) != RETIREMENT["id"]:
        raise ValueError("Retired ID does not match the batch-1 release")
    return {"source_ref_to_id": dict(sorted(known.items())), "highest_issued": highest,
            "retired": [RETIREMENT.copy()]}


def allocate_batch2_ids(rows, registry):
    issued = registry["highest_issued"].copy()
    known = registry["source_ref_to_id"]
    retired = {row["id"] for row in registry["retired"]}
    assigned = {}
    for ref, school in sorted(rows.items()):
        if ref in known:
            identifier = known[ref]
        else:
            issued[school] += 1
            identifier = f"{school}-V{issued[school]:03d}"
        if identifier in retired or not identifier.startswith(school + "-V"):
            raise ValueError("Video ID is retired or has the wrong school")
        assigned[ref] = identifier
    return assigned


def replay_batch1(inputs, root, base, registry):
    digest, candidates, dispositions, evidence, failures = inputs
    baseline = {slug.lower(): json.loads(git_show(root, base, f"data/{slug.lower()}.json"))
                for slug in SCHOOLS}
    items = {item["id"]: item for records in baseline.values() for item in records}
    if len(items) != 279 or dispositions.keys() != items.keys() or len(candidates) != 477:
        raise ValueError("Frozen scope does not match the baseline catalog")
    export, videos = {}, defaultdict(list)
    for ref, item in items.items():
        item["lecture_video"], export[ref] = existing_record(item, dispositions[ref], evidence)
    keys = {tuple(item["lecture_video"]["offering_key"]) for item in items.values()
            if item["lecture_video"]["status"] == "public_video"}
    for ref, raw in sorted(candidates.items()):
        record, row = candidate_record(ref, raw, evidence, failures, items)
        export[ref] = row
        if not record:
            continue
        key = tuple(record["offering_key"])
        destination = row["destination_id"]
        if destination:
            video = items[destination]["lecture_video"]
            destination_check = evidence.checks.get(destination, {})
            if not check_accepted(destination_check):
                reason = ("held_identity_ambiguous" if destination_check.get("verdict") == "reject"
                          else "held_crosscheck_unknown")
                row.update(outcome="held", reason=reason, destination_id=None)
                continue
            if set(link["url"] for link in video["links"]).intersection(
                link["url"] for link in record["episodes"]
            ):
                row.update(outcome="held", reason="held_identity_ambiguous", destination_id=None)
                continue
            video["links"].extend(record["episodes"])
            if record["playlist_url"] and all(link["url"] != record["playlist_url"]
                                               for link in video["links"]):
                video["links"].append(record_link(record["playlist_url"], "재생목록", record["term"],
                                                  "chain_ok", ref))
            video.update(status="public_video", reason="admitted", recording_term=record["term"],
                         instructor=record["instructor"], offering_key=record["offering_key"])
            export[destination].update(outcome="public_video", reason="admitted",
                                       recording_term=record["term"], evidence_level=row["evidence_level"],
                                       urls=list(dict.fromkeys(export[destination]["urls"] + row["urls"])))
        elif key in keys:
            row.update(outcome="held", reason="held_identity_ambiguous", destination_id=None)
            continue
        else:
            destination = registry["source_ref_to_id"][ref]
            videos[record["school"]].append({"id": destination, **record})
            row["destination_id"] = destination
        keys.add(key)

    mark_reuse(items, [record for group in videos.values() for record in group])
    historical = {"manifest_sha256": digest, "records": [export[ref] for ref in sorted(export)]}
    if json_text(historical).encode() != git_show(root, RELEASE, EXPORT):
        raise ValueError("G6: Batch-1 research export no longer matches the released bytes")
    return baseline, items, videos, historical


def apply_residual_fixes(items, videos, checks):
    changes = []
    for row in (row for group in videos.values() for row in group):
        ref = row["id"]
        if ref in B2_RESIDUAL_VIDEO_FIELDS and check_accepted(checks[ref]):
            for field, after in B2_RESIDUAL_VIDEO_FIELDS[ref].items():
                changes.append({"id": ref, "field": field, "before": row[field], "after": after,
                                "reason": "독립 검토에서 대학원 학과 표기를 확인했습니다."})
                row[field] = after
    for ref, fix in B2_RESIDUAL_PLAYLISTS.items():
        if not check_accepted(checks[ref]):
            continue
        video = items[ref]["lecture_video"]
        previous = video["links"]
        urls = {key: "https://www.youtube.com/playlist?list=" + fix[key] for key in ("keep", "remove")}
        links = [link | {"label": fix["label"]} if link["url"] == urls["keep"] else link
                 for link in previous if link["url"] != urls["remove"]]
        changes.append({"id": ref, "field": "lecture_video.links", "before": previous, "after": links,
                        "reason": "과목 안내의 재생목록 이름을 적용하고 일부 회차가 겹치는 재생목록을 정리했습니다."})
        video["links"] = links
    return changes


def attachment_disposition(before, record, ref):
    links = [*before["links"], *record["episodes"]]
    playlist = record["playlist_url"]
    if playlist and all(link["url"] != playlist for link in links):
        links.append(record_link(playlist, "재생목록", record["term"], "chain_ok", ref))
    return before | {
        "status": "public_video", "reason": "admitted", "recording_term": record["term"],
        "instructor": record["instructor"], "offering_key": record["offering_key"], "links": links,
        "note": record["notes"] or before["note"],
    }


def published_media_urls(record):
    return {link["url"] for link in record["episodes"]} | {
        url for url in (record["course_url"], record["playlist_url"]) if url and youtube_identity(url)
    }


def batch2_shared_media(candidates, evidence):
    uses = defaultdict(set)
    urls_by_ref = defaultdict(list)
    # Apply cross-check corrections to scoped playback before comparing offerings.
    for ref, url in evidence.scoped_playback:
        if ref not in B2_REPLACED_EPISODE_SCOPES:
            video = youtube_identity(url)[1]
            if video not in B2_EPISODE_FIXES.get(ref, {}):
                urls_by_ref[ref].append(url)
    for ref, card in candidates.items():
        raw = batch2_card(ref, card)
        urls = [*raw["sample_episode_urls"], *urls_by_ref[ref]]
        urls.extend(row.get(field) for row in evidence.hosts.get(ref, ())
                    for field in ("episode_url", "final_url"))
        for url in filter(None, urls):
            parts = urlsplit(url)
            # Preserve query-based identities on pages without a known publication URL format.
            if parts.query and parts.hostname not in YOUTUBE and (parts.hostname, parts.path) not in VIEW_PARAMS:
                keys = [url]
            else:
                keys = canonical_urls(url) or [url]
            for key in keys:
                if (youtube_identity(key) or ("",))[0] != "playlist":
                    uses[key].add(ref)
    return {ref for refs in uses.values() if len(refs) > 1 for ref in refs}


def admit_batch2(items, videos, candidates, evidence, failures, registry):
    export, eligible, pending = [], [], {}
    current = [row for group in videos.values() for row in group]
    keys = {tuple(row["offering_key"]) for row in current}
    course_terms = {course_term_key(row["school"], row["course"], row["term"]) for row in current}
    occupied_media = {url for row in current for url in published_media_urls(row)}
    for item in items.values():
        video = item["lecture_video"]
        term = video["recording_term"]
        if term in {"unknown", "mixed"}:
            term = base_term(item)
        course_terms.add(course_term_key(item["school"], item["course"], term))
        if video["status"] == "public_video":
            keys.add(tuple(video["offering_key"]))
        occupied_media.update(link["url"] for link in video["links"])
    occupied = occupied_media | {row["course_url"] for row in current if row["course_url"]}

    shared = batch2_shared_media(candidates, evidence)
    instructors = batch2_kocw_instructors(candidates, evidence)
    for ref, raw in sorted(candidates.items()):
        record, row = candidate_record(ref, raw, evidence, failures, items)
        if ref in shared and row["outcome"] != "excluded":
            record = None
            row.update(outcome="held", reason="held_identity_ambiguous", destination_id=None)
        export.append(row)
        if record is not None:
            eligible.append((record, row))

    # Independently named offerings take precedence. Fill unnamed records after their identity check.
    for record, row in sorted(eligible, key=lambda pair: pair[0]["instructor"] is None):
        ref = row["ref"]
        key = tuple(record["offering_key"])
        course_term = course_term_key(record["school"], record["course"], record["term"])
        target = row["destination_id"]
        urls = set(record["evidence"])
        media_urls = published_media_urls(record)
        if record["instructor"] is None:
            collision = course_term in course_terms or bool(occupied_media & media_urls)
        else:
            collision = bool(occupied & urls)
        if key in keys or collision:
            row.update(outcome="held", reason="held_identity_ambiguous", destination_id=None)
            continue
        if record["instructor"] is None and (instructor := instructors.get(course_term)):
            record["instructor"] = instructor
            record["offering_key"] = offering_key(record["school"], record["course"],
                                                  record["term"], instructor)
            record["notes"] = " · ".join(filter(None, (record["notes"], B2_KOCW_INSTRUCTOR_NOTE)))
            key = tuple(record["offering_key"])
        if target:
            video = items[target]["lecture_video"]
            row["effective_disposition"] = attachment_disposition(video, record, ref)
            items[target]["lecture_video"] = row["effective_disposition"]
        else:
            pending[ref] = (record, row)
        keys.add(key)
        course_terms.add(course_term)
        occupied_media.update(media_urls)
        occupied.update(urls)

    ids = allocate_batch2_ids({ref: record["school"] for ref, (record, _) in pending.items()}, registry)
    for ref, (record, row) in sorted(pending.items()):
        identifier = ids[ref]
        row["destination_id"] = identifier
        videos[record["school"]].append({"id": identifier, **record})
    return export


B2_REASON_LABELS = {
    "admitted": "신규 공개 강의 영상 과목",
    "attached_existing": "기존 자료 항목에 영상 연결",
    "excluded_mooc": "공개 온라인 강좌용 영상",
    "excluded_kocw_only": "KOCW 전용 영상",
    "excluded_not_regular_course": "정규 과목 녹화 근거 부족",
    "excluded_wrong_school": "대상 대학 소속 미확인",
    "excluded_crosscheck_reject": "독립 검토에서 제외",
    "excluded_login_or_hidden": "공개 접근 불가",
    "excluded_rights_request": "권리자가 비공개 유지를 요청한 영상",
    "held_playback_unconfirmed": "로그인 없이 재생 미확인",
    "held_host_unverified": "게시 가능한 영상 호스트 미확인",
    "held_identity_ambiguous": "녹화 학기·개설 건 근거 부족 또는 중복 가능성",
    "held_crosscheck_unknown": "독립 검토 근거 부족",
    "held_school_sample_gate": "학교별 표본에서 오류 기준 초과",
    "held_signed_url": "만료되지 않는 시청 링크 미확인",
}


def batch2_summary(digest, rows, videos, fills):
    outcomes = Counter(row["outcome"] for row in rows)
    reasons = Counter(row["reason"] for row in rows)
    admitted = {row["ref"] for row in rows if row["outcome"] in {"admitted_new", "attached_existing"}}
    published = [row for group in videos.values() for row in group if row["source_ref"] in admitted]
    unnamed = Counter(row["school"] for row in published if row["instructor"] is None)
    unnamed_schools = " · ".join(f"{SCHOOLS[school]} {unnamed[school]}건"
                                for school in SCHOOLS if unnamed[school])
    kocw_filled = sum(B2_KOCW_INSTRUCTOR_NOTE in row["notes"] for row in published)
    found = {ref: row for ref, row in fills.items() if row["status"] == "found"}
    totals = {"admitted_new": "신규 공개 강의 영상 과목", "attached_existing": "기존 자료 항목에 영상 연결",
              "held": "보류", "excluded": "제외"}
    return "\n".join([
        "# 공개 강의 영상 조사 · 2차", "",
        "[공개 강의 영상](../catalog/videos.md) · [자료 중심 목록](../catalog/materials-only.md) · "
        "[후보별 조사 결과](video-research-batch-2.json) · [1차 조사](video-research-2026-12-07.md)", "",
        "1차 조사에서 남은 후보 목록을 바탕으로 KOCW 대학강의, 고려대 열린강좌, 한양대·서강대 "
        "OCW, 대학·연구실의 과목 페이지, YouTube 채널과 세종대 공개 수업 자료를 추가로 조사했습니다. "
        "9개 대학의 정규 학점 과목을 학교별 수집 상한 없이 조사했습니다. 공개 온라인 강좌용 영상과 "
        "KOCW 전용 영상은 제외했습니다.", "",
        "한양대 공식 YouTube 채널 OCW-HYU의 재생목록과 KOCW에서 그 채널로 연결한 회차, "
        "한양대 영상 서버(hcms.hanyang.ac.kr)의 회차 페이지는 대학 자체 강의 목록으로 인정했습니다.", "",
        "사용자 결정으로 한양대 2015년 하계 계절학기 과목 한 건을 목록에서 내렸습니다. "
        "폐기한 ID는 다시 발급하지 않습니다. 나머지 계절학기 녹화에는 일반 수용 기준을 적용합니다.", "",
        "회차 설명에 권리자의 비공개 유지 요청이 적힌 영상은 시청할 수 있어도 목록에서 제외했습니다.", "",
        f"KOCW는 2026년 12월 30일 24시에 서비스를 종료합니다. [서비스 종료 공지]({NOTICE_URL})", "",
        "## 후보 집계", "",
        "| 결과 | 수 |", "| --- | ---: |",
        *(f"| {label} | {outcomes[outcome]} |" for outcome, label in totals.items()),
        f"| 합계 | {len(rows)} |", "",
        "| 사유 | 수 |", "| --- | ---: |",
        *(f"| {label} | {reasons[reason]} |" for reason, label in B2_REASON_LABELS.items() if reasons[reason]),
        "", "## 표본 검토와 보류", "",
        "학교별로 후보를 무작위로 뽑고, 어느 개설 건의 영상인지 불분명한 후보도 독립 검토했습니다. "
        "KAIST 표본 8건 중 2건이 불수용으로 판정되어 오류율 25%가 기준 15%를 넘었습니다. "
        "KAIST의 미검토 후보 24건은 보류했습니다. KOCW와 다른 호스트가 섞인 후보도 보류했습니다. "
        "1차 보류 후보 24건은 이번에 재검토하지 않아 보류 상태를 유지합니다.", "",
        "두 후보가 같은 영상이나 재생 페이지를 가리키고 어떤 개설 건의 영상인지 확인할 수 없으면 "
        "두 후보를 모두 보류했습니다. 회차 제목의 녹화 날짜가 한 학기에 모이면 그 학기를 적용했습니다. "
        "후보 카드나 재생목록에 계절학기가 표시되고 녹화 날짜가 해당 기간에 들면 계절학기를 적용했습니다. "
        "계절학기 표기가 없는 6월·12월 녹화는 독립 검토에서 확인했거나 나머지 날짜와 일치하는 기존 학기를 "
        "유지했고, 그 밖의 경우 보류했습니다. 날짜가 서로 다른 학기에 걸친 경우에는 독립 검토에서 확인한 "
        "기존 학기를 적용하거나 후보를 보류했습니다.", "",
        "## 강의자 확인", "",
        f"강의자 이름을 확인하지 못했지만 나머지 수용 기준을 충족한 {unnamed.total()}건"
        f"({unnamed_schools})을 ‘강의자 미상’으로 공개했습니다. 같은 대학·과목·녹화 학기의 기록 "
        "또는 같은 영상·재생목록이 있으면 보류했습니다.", "",
        f"강의자 {kocw_filled}건은 대학·과목·녹화 학기가 모두 일치하는 KOCW 강의 정보에서 가져왔습니다. "
        f"해당 항목에는 ‘{B2_KOCW_INSTRUCTOR_NOTE}’이라고 표시했습니다.", "",
        f"별도 추가 조사에서 {len(fills)}건 중 {len(found)}건의 강의자를 확인했고 "
        f"{len(fills) - len(found)}건은 확인하지 못했습니다. 강의자를 확인한 후보 가운데 "
        f"{len(admitted & found.keys())}건을 공개했으며, "
        f"학과 근거가 있는 {sum(bool(row['department']) for row in found.values())}건은 학과도 반영했습니다.", "",
        "## 확인 범위", "",
        "- YouTube는 로그인 없이 짧게 재생한 회차만 게시했습니다. 검사 중 YouTube의 요청 제한으로 "
        "일부 회차는 재생을 확인하지 못했습니다. 영상 전체의 재생과 다른 지역에서의 재생은 확인 범위 밖입니다.",
        "- 대학 서버에서 영상 응답을 확인한 표본은 재생을 실행하지 않았습니다. 한양대의 "
        "‘경영과학과 운영연구2’와 ‘모바일 컴퓨팅’은 CDN에 회차 페이지 주소를 함께 보냈을 때만 영상 응답이 왔습니다. "
        "목록에는 공개 회차 페이지를 연결했습니다.",
        "- 이번 조사에서 찾지 못한 공개 강의 영상이 더 있을 수 있습니다.", "",
        "## 동결 입력 매니페스트 SHA-256", "",
        f"- 1차 `{MANIFEST}`",
        f"- 2차 `{digest}`", "",
    ])


def replay_batches(root, base, first, second):
    registry = release_registry(root)
    baseline, items, videos, historical = replay_batch1(first, root, base, registry)
    digest, candidates, evidence, failures = second
    if first[1].keys() & candidates.keys():
        raise ValueError("Candidate reference appears in both batches")
    videos["HANYANG"] = [row for row in videos["HANYANG"] if row["id"] != RETIREMENT["id"]]
    changes = apply_residual_fixes(items, videos, evidence.checks)
    rows = admit_batch2(items, videos, candidates, evidence, failures, registry)
    current = {"manifest_sha256": digest, "records": rows,
               "overrides": [{"ref": RETIREMENT["source_ref"], "retired_id": RETIREMENT["id"],
                              "outcome": RETIREMENT["reason"]}]}
    outputs = {f"data/{slug}.json": json_text(records) for slug, records in baseline.items()}
    outputs.update({f"data/videos/{school.lower()}.json": json_text(records)
                    for school, records in videos.items() if records})
    outputs.update({EXPORT: json_text(historical), EXPORT_B2: json_text(current),
                    SUMMARY_B2: batch2_summary(digest, rows, videos, evidence.instructor_fills),
                    REGISTRY: json_text(registry),
                    RELEASE_CHANGES: json_text(changes)})
    return outputs


def ingest(inbox, root=ROOT, output=None, base=BASE, inbox_b2=None):
    first = load_inputs(inbox, root, base)
    second = load_batch2(inbox_b2 if inbox_b2 is not None else inbox_b2_from_env())
    outputs = replay_batches(root, base, first, second)
    if output is not None:
        for stale in (output / "data/videos").glob("*.json"):
            if stale.relative_to(output).as_posix() not in outputs and stale.stem.upper() in SCHOOLS:
                stale.unlink()
        for path, content in outputs.items():
            destination = output / path
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(content.encode())
    return outputs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inbox", nargs="?", type=Path, default=inbox_from_env())
    parser.add_argument("--inbox-b2", type=Path, default=inbox_b2_from_env())
    parser.add_argument("--output-dir", type=Path, default=ROOT)
    args = parser.parse_args()
    try:
        ingest(args.inbox, output=args.output_dir, inbox_b2=args.inbox_b2)
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
