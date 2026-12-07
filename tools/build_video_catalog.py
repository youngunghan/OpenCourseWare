#!/usr/bin/env python3
"""Build the Korean primary and secondary catalog views."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import re
import sys

sys.dont_write_bytecode = True

from ingest_video_research import (RESEARCH_ANNOTATION, ROOT, SCHOOLS, VERIFIED, print_term,
                                   youtube_identity)


STATUSES = {
    "public_video": "공개 강의 영상",
    "no_public_video_found": "공개 영상 미확인",
    "not_checked": "조사 미완료",
    "held": "보류",
}
REASON_LABELS = {
    "excluded_not_regular_course": "정규 과목 녹화 근거 부족",
    "excluded_crosscheck_reject": "독립 검토에서 제외",
    "held_host_unverified": "게시 가능한 영상 호스트 미확인",
    "held_identity_ambiguous": "녹화 학기·과목 동일성 미확인",
    "held_crosscheck_unknown": "독립 검토 근거 부족",
    "held_playback_unconfirmed": "로그인 없이 재생 미확인",
    "held_school_sample_gate": "학교별 표본에서 오류 기준 초과",
    "held_signed_url": "만료되지 않는 시청 링크 미확인",
}
ICONS = {"playback_verified": "▶", "media_reachable": "🔗"}
HOSTS = {"youtube": "YouTube", "university_host": "대학 서버·OCW"}
ACCESS = {"no_login": "로그인 없이 무료", "free_signup": "무료 가입"}
README_MARKER = "<!-- video-tier-counts -->"
VIEW_NOTE_LENGTH = 80
# Keep the legacy value out of source-text scans for published occurrences.
LEGACY_BOTH_LABEL = "강의·과제 " "함께"
BOTH_DISPLAY_LABEL = "강의자료·과제 함께"

# Order matters for overlapping subjects, such as programming in a business course.
FIELDS = (
    ("컴퓨터·인공지능", r"컴퓨터|인공지능|소프트웨어|프로그래밍|자료구조|데이터구조|알고리즘|그래픽스|"
     r"컴퓨팅|딥러닝|기계학습|강화학습|생성모델|IT개론|디지털회로|데이터베이스|오토마타|"
     r"computer|programming|computing|algorithm|database|learning|diffusion|CS\d|정보이론|자바|"
     r"(?<![A-Za-z])java(?![A-Za-z])"),
    ("수학·통계", r"수학|통계|시계열|수치해석|확률|선형대수|최적화|math|statistics|probability|optimization"),
    ("자연과학·생명", r"물리|화학|생명|양자|우주|원자|생물|physics|chemistry|biology"),
    ("경영·경제", r"경영|경제|재무|창업|조직행동|의사결정|business|management|finance|게임이론"),
    ("인문·사회·교육", r"문학|역사|언어|외교|정치|심리|사회|문화|여성학|교육|종교|형법|고전시|미디어|"
     r"영화|현대한국|전쟁|비평|커뮤니케이션|법학|인문|sociology|literature|education"),
    ("공학·기술", r"공학|전자|통신|신호|열역학|동역학|회로|모빌리티|engineering|signal|communication"),
)


def field_for(record):
    for text in (record["course"], record.get("department") or ""):
        for field, pattern in FIELDS:
            if re.search(pattern, text, re.I):
                return field
    return "기타"


def load_catalog(root):
    materials, videos = [], []
    for school in SCHOOLS:
        slug = school.lower()
        materials.extend(json.loads((root / f"data/{slug}.json").read_bytes()))
        path = root / f"data/videos/{slug}.json"
        if path.exists():
            videos.extend(json.loads(path.read_bytes()))
    return materials, videos


def qualifying(link):
    return (link["relation"] == "own_course" and link["evidence_level"] in VERIFIED
            and link["access"] == "no_login" and link["host"] in HOSTS)


def partition(materials, videos):
    ids = [row["id"] for row in materials + videos]
    if len(set(ids)) != len(ids):
        raise ValueError("G4: Catalog ID occurs more than once")
    primary, secondary = [], []
    for item in materials:
        video = item["lecture_video"]
        if video["status"] not in STATUSES:
            raise ValueError("G4: Invalid materials video status")
        if video["status"] == "public_video":
            if not any(qualifying(link) for link in video["links"]):
                raise ValueError("G4: Public materials ID needs an own-course episode")
            primary.append({**item, **video, "episodes": video["links"]})
        else:
            secondary.append(item)
    for video in videos:
        if (video["kind"] != "course_recording" or video["access"] != "no_login"
                or not video["episodes"] or not all(map(qualifying, video["episodes"]))):
            raise ValueError("G4: New video ID needs qualifying course recordings")
        primary.append(video)
    return primary, secondary


def check_identity(primary, secondary):
    offerings, identities = set(), defaultdict(dict)
    for row in primary:
        key = tuple(row.get("offering_key", []))
        if len(key) != 4 or not all(key) or key in offerings:
            raise ValueError("G5: Missing or repeated admitted offering key")
        offerings.add(key)
    for row in primary + secondary:
        links = list(row.get("episodes", row.get("lecture_video", {}).get("links", [])))
        for url in (row.get("playlist_url"), row.get("course_url")):
            if url and all(url != link["url"] for link in links):
                links.append({"url": url})
        for link in links:
            identity = youtube_identity(link["url"])
            if identity:
                identities[identity][row["id"]] = link
    for uses in identities.values():
        if len(uses) > 1 and not all(link.get("shared_reason") for link in uses.values()):
            raise ValueError("G5: Shared video or playlist lacks a documented reason")


def escape(label):
    return re.sub(r"([\\\[\]*_`<>|])", r"\\\1", str(label))


def display_note(note):
    if len(note) > VIEW_NOTE_LENGTH:
        boundary = re.match(rf"(?s)^.{{1,{VIEW_NOTE_LENGTH - 1}}}(?=\s)", note)
        note = (boundary[0].rstrip() if boundary else "") + "…"
    return escape(note)


def anchor(ref):
    return f'<a id="{ref.lower()}"></a>'


def link_markdown(link):
    label = escape(link["label"])
    if link["relation"] == "other_course_reuse" and "다른 수업" not in label:
        label += " (다른 수업 영상)"
    return f'[{label}]({link["url"]})'


def primary_entry(row):
    episodes = row["episodes"]
    verified = [link for link in episodes if qualifying(link)]
    term = row.get("recording_term", row["term"])
    school = SCHOOLS[row["school"]]
    if row.get("campus"):
        school += f'({row["campus"]})'
    heads = [
        school, escape(row["course"]), escape(row.get("instructor") or "강의자 미상"),
        print_term(term), " / ".join(dict.fromkeys(HOSTS[link["host"]] for link in verified)),
        " / ".join(dict.fromkeys(ICONS[link["evidence_level"]] for link in verified)),
        " / ".join(dict.fromkeys(ACCESS[link["access"]] for link in verified)),
    ]
    links = [link_markdown(link) for link in episodes]
    if row.get("playlist_url"):
        links.append(f'[재생목록]({row["playlist_url"]})')
    course_url = row.get("course_url")
    if course_url and course_url not in {row.get("playlist_url"), *(link["url"] for link in episodes)}:
        links.append(f'[수업 영상 목록]({course_url})')
    parts = [*heads, " / ".join(links)]
    if note := (row.get("notes") or row.get("note")):
        parts.append(display_note(note))
    return f'- {anchor(row["id"])}' + " · ".join(parts)


def secondary_entry(row):
    video = row["lecture_video"]
    label = row["classification_label"]
    if label == LEGACY_BOTH_LABEL:
        label = BOTH_DISPLAY_LABEL
    parts = [SCHOOLS[row["school"]], escape(row["course"]), STATUSES[video["status"]],
             escape(label)]
    if reason := video["reason"]:
        parts.append(REASON_LABELS[reason])
    if note := video["note"]:
        parts.append(display_note(note))
    if video["links"]:
        parts.append(" / ".join(link_markdown(link) for link in video["links"]))
    parts.append(f'[과목 자료](study/{row["school"].lower()}.md#{row["id"].lower()})')
    return f'- {anchor(row["id"])}' + " · ".join(parts)


def group_primary(records):
    fields = defaultdict(lambda: defaultdict(list))
    for row in records:
        fields[field_for(row)][row["school"]].append(row)
    for field in [*(field for field, _ in FIELDS), "기타"]:
        if field not in fields:
            continue
        yield f"## {field}"
        yield ""
        for school, label in SCHOOLS.items():
            rows = fields[field].get(school)
            if rows:
                yield f"### {label}"
                yield ""
                yield from map(primary_entry, sorted(rows, key=lambda row: (row["course"], row["id"])))
                yield ""


def primary_view(records, school=None):
    relative = "../" if school is None else "../../"
    title = "공개 강의 영상" if school is None else f"{SCHOOLS[school]} 공개 강의 영상"
    lines = [
        f"# {title}", "",
        f"[첫 화면]({relative}README.md) · [자료 중심 목록]({relative}catalog/materials-only.md)",
        "", f"공개 강의 영상 {len(records)}개", "",
        "- ▶ 표본 회차를 로그인 없이 짧게(수 초 이상) 재생했습니다.",
        "- 🔗 로그인 없이 영상 파일·목록 응답을 확인했습니다. 재생은 하지 않았습니다.", "",
    ]
    if school is None:
        lines.extend([" · ".join(f"[{label}](videos/{ref.lower()}.md)"
                                 for ref, label in SCHOOLS.items()), ""])
    else:
        lines.extend(["[전체 공개 강의 영상](../videos.md)", ""])
    lines.extend(group_primary(records))
    return "\n".join(lines).rstrip() + "\n"


def secondary_view(records):
    lines = [
        "# 자료 중심 목록", "",
        "[첫 화면](../README.md) · [공개 강의 영상](videos.md)", "",
        f"자료 중심 항목 {len(records)}개", "",
        "분류는 강의자료·과제의 종류를 나타냅니다. 함께 표시한 영상 상태는 이번 조사 결과입니다.", "",
    ]
    for school, label in SCHOOLS.items():
        rows = [row for row in records if row["school"] == school]
        if rows:
            lines.extend([f"## {label}", "", *map(secondary_entry, rows), ""])
    return "\n".join(lines).rstrip() + "\n"


def generate(materials, videos):
    primary, secondary = partition(materials, videos)
    check_identity(primary, secondary)
    for row in primary + secondary:
        for field in ("instructor", "department", "course"):
            if RESEARCH_ANNOTATION.search(row.get(field) or ""):
                raise ValueError(f"Research annotation in {field} on {row['id']}")
    outputs = {"catalog/videos.md": primary_view(primary),
               "catalog/materials-only.md": secondary_view(secondary)}
    for school in SCHOOLS:
        subset = [row for row in primary if row["school"] == school]
        outputs[f"catalog/videos/{school.lower()}.md"] = primary_view(subset, school)
    return outputs


def readme_counts(materials, videos):
    primary, secondary = partition(materials, videos)
    main = Counter(row["school"] for row in primary)
    rest = Counter(row["school"] for row in secondary)
    table = ["| 학교 | 공개 강의 영상 | 자료 중심 항목 |", "| --- | ---: | ---: |"]
    table.extend(f"| {label} | {main[school]} | {rest[school]} |" for school, label in SCHOOLS.items())
    table.append(f"| 합계 | {len(primary)} | {len(secondary)} |")
    return "\n".join(table)


def check_views(root, outputs):
    actual_paths = {path.relative_to(root).as_posix()
                    for path in (root / "catalog/videos").glob("*.md")}
    if actual_paths - outputs.keys():
        raise ValueError("G7: Unexpected per-school generated view")
    for relative, expected in outputs.items():
        path = root / relative
        if not path.is_file() or path.read_bytes() != expected.encode():
            raise ValueError(f"G7: Generated catalog drift in {relative}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    try:
        outputs = generate(*load_catalog(ROOT))
        if args.check:
            check_views(ROOT, outputs)
        else:
            for relative, contents in outputs.items():
                path = ROOT / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(contents.encode())
            for path in (ROOT / "catalog/videos").glob("*.md"):
                if path.stem.upper() in SCHOOLS and path.relative_to(ROOT).as_posix() not in outputs:
                    path.unlink()
    except (OSError, ValueError, KeyError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
