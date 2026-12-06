#!/usr/bin/env python3
"""Replay the frozen video research against the original materials catalog."""

import argparse
from collections import defaultdict
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import parse_qsl, quote, unquote, urlencode, urljoin, urlsplit, urlunsplit


BASE = "209c996"
ROOT = Path(__file__).resolve().parents[1]
SCHOOLS = {
    "SNU": "서울대", "KAIST": "KAIST", "POSTECH": "POSTECH", "YONSEI": "연세대",
    "KOREA": "고려대", "SOGANG": "서강대", "SKKU": "성균관대", "HANYANG": "한양대",
    "SEJONG": "세종대",
}
DATE = "2026-12-07"
EXPORT = f"reference/video-research-{DATE}.json"
SUMMARY = f"reference/video-research-{DATE}.md"
MANIFEST = "67741d2aa03791adbdd248a00d42e5674b5cd1699bc39aabb4333e48b0e539d3"
INPUTS = {
    *(f"L0-plan-v{revision}.md" for revision in range(2, 10)),
    *(f"videos-{group}.json" for group in "abc"),
    "canon-rules.md", "chains.json", "crosscheck-topup.json", "crosscheck.json",
    "host-check.json", "kocw-notice.txt", "kocw-resolve.json", "playback-merged.json",
    "redraw.json", "ref-survey.md",
}
REASONS = {
    "admitted", "attached_existing", "excluded_mooc", "excluded_kocw_only",
    "excluded_not_regular_course", "excluded_wrong_school", "excluded_crosscheck_reject",
    "excluded_login_or_hidden", "held_playback_unconfirmed", "held_host_unverified",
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
}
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


def git_show(root, revision, path):
    return subprocess.check_output(["git", "show", f"{revision}:{path}"], cwd=root)


def json_text(value):
    return json.dumps(value, ensure_ascii=False, indent=2) + "\n"


def inbox_from_env():
    return Path(os.environ.get("OCW_INBOX", ROOT.parent / "ocw-inbox-2026-12-07"))


def verified_manifest(inbox):
    try:
        manifest = (inbox / "inputs.sha256").read_bytes()
    except FileNotFoundError:
        raise ValueError("동결 인박스의 inputs.sha256을 찾을 수 없습니다. OCW_INBOX를 확인하세요.") from None
    digest = hashlib.sha256(manifest).hexdigest()
    if digest != MANIFEST:
        raise ValueError("Frozen inputs.sha256 digest mismatch")
    entries = {}
    for line in manifest.decode().splitlines():
        checksum, filename = line.split(maxsplit=1)
        filename = filename.removeprefix("*")
        if filename not in INPUTS or filename in entries:
            raise ValueError("Unexpected manifest member")
        entries[filename] = checksum
    if entries.keys() != INPUTS:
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
    safe = "/:()'" if host == "ocw.sogang.ac.kr" and parts.port == 1935 else "/"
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


def sample_failures(draw, checks, schools):
    if draw["seed"] != 20261207:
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


def university_listing(raw, urls):
    source = raw["university_course_evidence"]
    return (
        "OCW-HYU" in source
        or any(course_listing_url(url) for url in urls)
        or source.startswith("Instructor-run course homepage")
        or source.startswith('Channel is linked as "YouTube Videos (20-2)"')
        or "is linked as the lecture-recording channel from" in source
    )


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


def normalize_finders(bundle):
    candidates, dispositions = {}, {}
    for group in "abc":
        document = bundle[f"videos-{group}.json"]
        for raw in document["candidates"]:
            # A spells school names as acronyms/title case, B adds University, C uses slugs.
            item = raw | {"school": normalize_school(raw["school"]),
                          "instructor": public_text(raw["instructor"], "instructor") or None}
            if group == "a":
                item["department"] = re.sub(r"^\(not stated; KOCW 주제분류: (.*)\)$", r"\1",
                                            raw["department"] or "")
            elif group == "b":
                item["department"] = (raw["department"] or "").removeprefix("KOCW subject: ")
                item["instructor"] = (item["instructor"] or "").split(" — inferred from channel")[0] or None
            else:
                description = raw["department"] or ""
                category = description.removeprefix("Sogang OCW category: ")
                item["department"] = SOGANG_FIELDS.get(category, description)
            if item["school"] not in SCHOOLS or item["cand_id"] in candidates:
                raise ValueError("Unexpected candidate identity")
            candidates[item["cand_id"]] = item
        for record in document["existing_dispositions"]:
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


@dataclass
class Evidence:
    checks: dict
    resolutions: dict
    playback: dict
    hosts: dict
    chains: dict
    watch: dict

    def live(self, url):
        chain = self.chains.get(url)
        return complete_chain(url, chain, live=True) and chain_is_surviving(chain)

    def played(self, url):
        return self.live(url) and (
            url in self.playback or any(
                url in links and youtube_identity(url)[0] == "video" for links in self.watch.values()
            )
        )

    def youtube_listing(self, ref, url):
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
            if all(len(options) == 1 and self.live(options[0]) for options in urls):
                viewing, player, _ = (options[0] for options in urls)
                yield viewing, player


def load_inputs(inbox, root, base):
    digest = verified_manifest(inbox)
    bundle = {name: json.loads((inbox / name).read_bytes()) for name in INPUTS if name.endswith(".json")}
    candidates, dispositions = normalize_finders(bundle)
    checks = {row["ref"]: row for name in ("crosscheck.json", "crosscheck-topup.json")
              for row in bundle[name]["records"]}
    watch = watch_index(*(git_show(root, base, f"catalog/{filename}.md").decode()
                          for filename in ("watch", "watch-evidence")))
    evidence = Evidence(
        checks, {row["cand_id"]: row for row in bundle["kocw-resolve.json"]},
        {row["url"]: row for row in bundle["playback-merged.json"] if row["result"] == "played"},
        group_index(bundle["host-check.json"], "ref"),
        {row["canonical_url"]: row for row in bundle["chains.json"]},
        watch,
    )
    failures = sample_failures(bundle["redraw.json"], checks,
                               {ref: row["school"] for ref, row in candidates.items()})
    return digest, candidates, dispositions, evidence, failures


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
            proof = evidence.playback.get(url)
            if proof and proof["id"] == ref and episode_allowed(ref, url) and evidence.played(url):
                links.append(record_link(url, proof["last"]["title"], term, "playback_verified", ref))
    elif host == "university_host":
        for index, (_, player) in enumerate(dict.fromkeys(evidence.media(evidence.hosts[ref])), 1):
            links.append(record_link(player, f"확인 회차 {index}", term, "media_reachable", ref,
                                     date="2026-12-06"))
    return links


def candidate_record(ref, raw, evidence, failures, items):
    school, course = raw["school"], raw["course"]
    check = evidence.checks.get(ref, {})
    resolution = evidence.resolutions.get(ref, {})
    term = corrected_term(ref, raw["term"], check)
    if ref == "a-063":
        course = "기술창업과 R&D CEO"
    raw_urls = [raw["course_url"], raw["playlist_url"], *raw["sample_episode_urls"],
                *resolution.get("urls", []), *check.get("evidence_urls", [])]
    urls = canonical_set(raw_urls)
    host = resolution.get("class")
    if not host:
        if any(platform_for(url) == "youtube" for url in urls):
            host = "youtube"
        elif any(platform_for(url) in {"university_ocw", "university_server"} for url in urls):
            host = "university_host"
        else:
            host = "unknown"
    reason = eligibility_reason(host, mooc(raw, resolution, check), raw["access"], check,
                                university_listing(raw, urls), school in failures)
    if ref == "b-064":  # 대부분 학생 발표 회차인 세미나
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
    key = offering_key(school, course, term, instructor)
    identity = check.get("identity", "")
    matched = [item for item in items.values() if item["school"] == school
               and offering_key(school, item["course"], base_term(item),
                                existing_instructor(item))[1] == key[1]]
    related = sorted({*raw["match"]["ids"], *(item["id"] for item in matched)})
    exact = [item["id"] for item in matched if offering_key(
        school, item["course"], base_term(item), existing_instructor(item)
    ) == key and (term != "unknown" or identity == item["id"])]
    if reason is None:
        if (not key[1] or not key[3] or len(exact) > 1
                or (raw["match"]["state"] != "new" and not exact
                    and not re.match(r"^new(?: |$)", identity))
                or (not exact and "-" not in term)):
            reason = "held_identity_ambiguous"
    if reason:
        return None, export_record(
            ref, school, course, "held" if reason.startswith("held_") else "excluded",
            reason, term, links, raw_urls
        )

    playlist = next((url for url in canonical_set([raw["playlist_url"], raw["course_url"]])
                     if youtube_identity(url) and youtube_identity(url)[0] == "playlist"
                     and evidence.live(url) and ref not in SUPPRESS_PLAYLIST), None)
    viewing = next((url for url, _ in evidence.media(evidence.hosts[ref])), None)
    course_url = viewing if host == "university_host" else playlist
    if host == "youtube":
        course_url = next((url for url in urls if evidence.youtube_listing(ref, url)), course_url)
    course_url = course_url or links[0]["url"]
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
        "school": school, "department": public_text(raw["department"], "department"),
        "course": public_text(course, "course"), "instructor": instructor,
        "year": int(year) if year else None,
        "semester": int(semester) if semester in {"1", "2"} else semester, "term": term,
        "recording_term_evidence": "독립 검토의 녹화 학기 근거" if check else "대학 과목 목록 또는 수업 영상 제목의 학기",
        "kind": "course_recording", "host": host, "access": "no_login",
        "course_url": course_url, "playlist_url": playlist, "episodes": links, "related_ids": related,
        "evidence": list(dict.fromkeys([course_url, *([playlist] if playlist else []),
                                       *(link["url"] for link in links)])),
        "notes": notes.get(ref, ""), "reason": "attached_existing" if exact else "admitted",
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


def ingest(inbox, root=ROOT, output=None, base=BASE):
    digest, candidates, dispositions, evidence, failures = load_inputs(inbox, root, base)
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
            group = videos[record["school"]]
            destination = f"{record['school']}-V{len(group) + 1:03d}"
            group.append({"id": destination, **record})
            row["destination_id"] = destination
        keys.add(key)

    mark_reuse(items, [record for group in videos.values() for record in group])
    outputs = {f"data/{slug}.json": json_text(records) for slug, records in baseline.items()}
    outputs.update({f"data/videos/{school.lower()}.json": json_text(records)
                    for school, records in videos.items() if records})
    outputs[EXPORT] = json_text({"manifest_sha256": digest,
                                 "records": [export[ref] for ref in sorted(export)]})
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
    parser.add_argument("--output-dir", type=Path, default=ROOT)
    args = parser.parse_args()
    try:
        ingest(args.inbox, output=args.output_dir)
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
