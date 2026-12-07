#!/usr/bin/env python3
"""Check the committed range and the current worktree against the publication plan."""

import argparse
from collections import Counter, defaultdict
from itertools import chain
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import unicodedata
from urllib.parse import unquote, urlsplit

sys.dont_write_bytecode = True

from build_video_catalog import (BOTH_DISPLAY_LABEL, LEGACY_BOTH_LABEL, README_MARKER, STATUSES,
                                 check_views, generate, load_catalog, readme_counts)
from ingest_video_research import (BASE, EXPORT, EXPORT_B2, EXPORT_KEYS, MANIFEST, MANIFEST_B2,
                                   MD_LINK, NOTICE_URL, REASONS, REGISTRY, RELEASE, RELEASE_CHANGES,
                                   REMOVALS, ROOT, SCHOOLS, SUMMARY, SUMMARY_B2, TEXT_LIMITS,
                                   allocate_batch2_ids, batch2_card, batch2_urls, canonical_set,
                                   canonical_urls, complete_chain, domain, git_show, inbox_b2_from_env,
                                   inbox_from_env, json_text, load_batch2, load_inputs, release_registry,
                                   replay_batches, signed_url, youtube_identity)

@dataclass(frozen=True)
class Relabel:
    substitutions: tuple[tuple[str, str, int], ...] = ()
    before_heading: str = ""
    after_heading: str = ""


G14_INTRO = ("여기서 '강의자료'는 슬라이드·노트 같은 수업 자료를 뜻하는 자료 분류입니다. "
             "공개 강의 영상이 확인된 정규 수업은 [영상 강의 목록](videos.md)에 따로 모았습니다.")
G14_RELABEL = {
    "catalog/both.md": Relabel(
        ((LEGACY_BOTH_LABEL, BOTH_DISPLAY_LABEL, 77),),
        before_heading='<a id="강의과제-함께"></a>\n',
        after_heading=G14_INTRO,
    ),
    **{
        f"catalog/{name}.md": Relabel(((LEGACY_BOTH_LABEL, BOTH_DISPLAY_LABEL, count),))
        for name, count in {
            "departments": 76, "formats": 227, "latest": 76,
            "kaist": 24, "snu": 25, "sejong": 18, "korea": 7, "postech": 4,
            "hanyang": 2, "skku": 2, "yonsei": 2,
        }.items()
    },
    "catalog/study.md": Relabel((
        ("[강의와 과제가 함께 있는 항목]", "[강의자료와 과제가 함께 있는 항목]", 1),
        ("[강의만 있는 항목]", "[강의자료만 있는 항목]", 1),
    )),
    "catalog/lectures.md": Relabel(after_heading=G14_INTRO),
}
G14_MAPPING_DOCS = {"README.md", "reference/methodology.md"}
G14_MAPPING = (f"데이터의 `classification_label`에는 기존 값 `{LEGACY_BOTH_LABEL}`를 유지하며, "
               f"목록에는 “{BOTH_DISPLAY_LABEL}”로 표시합니다.")
G14_HISTORICAL_NOTES = {
    "reference/expansion-2026-12-06.md",
    "reference/postech-research.md",
    "reference/sejong-research-2026-12-06.md",
}

MATERIAL_PATHS = {f"data/{school.lower()}.json" for school in SCHOOLS}
PROSE_PATHS = {"README.md", "CONTRIBUTING.md", "reference/methodology.md", "catalog/watch.md", SUMMARY}
EDITABLE = MATERIAL_PATHS | (PROSE_PATHS - {SUMMARY}) | G14_RELABEL.keys()
VIDEO_PATHS = {f"data/videos/{school.lower()}.json" for school in SCHOOLS}
NEW_PATHS = VIDEO_PATHS | {f"catalog/videos/{school.lower()}.md" for school in SCHOOLS} | {
    "catalog/videos.md", "catalog/materials-only.md", SUMMARY, EXPORT,
    "tools/ingest_video_research.py", "tools/build_video_catalog.py", "tools/check_publication.py",
    "tests/test_video_catalog.py", "tests/test_publication_gates.py",
    ".github/ISSUE_TEMPLATE/suggest-video-course.yml",
    ".github/ISSUE_TEMPLATE/broken-or-login-link.yml",
    ".github/workflows/link-check.yml",
    "tools/check_links.py",
    "tests/test_check_links.py",
    SUMMARY_B2, EXPORT_B2, REGISTRY, REMOVALS, RELEASE_CHANGES,
}
URL = re.compile(r"https?://[^\s<>\"'\x60\[\]{}]+", re.I)
EXPLICIT_ANCHOR = re.compile(r'<a\s+(?:id|name)="([^"]+)">', re.I)
TOKEN = re.compile(
    r"(?<![A-Za-z0-9_])(?:gh[pousr]_[A-Za-z0-9]{30,}|sk-[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}"
    r"|xox[baprs]-[A-Za-z0-9-]{10,})(?![A-Za-z0-9_])"
)
FILESYSTEM = re.compile(
    r'(?<!\w)[A-Za-z]:[\\/]|/mnt/[a-z]/|/(?:home|Users)/[^/\s"\x27]+/', re.I
)
EMAIL = re.compile(r"(?<![\w.+-])[A-Z0-9.!#$%&*+/=?^_`{|}~-]+@"
                   r"((?:[A-Z0-9-]+\.)+[A-Z]{2,})\b", re.I)
PHONE = re.compile(r"(?<![\w+])(?:0\d{1,2}[-. )]\d{3,4}[-. ]\d{4}"
                   r"|\+82[- ]?\d{1,2}[- ]\d{3,4}[- ]\d{4})(?!\w)")
EXAMPLE_DOMAINS = {"example.org", "example.com", "example.net"}


def content_path(path):
    return (path in {"README.md", "CONTRIBUTING.md"}
            or path.startswith(("data/", "catalog/", "reference/")))


def g8_path(path):
    return content_path(path) or path.startswith(".github/ISSUE_TEMPLATE/")


def git(root, *args):
    return subprocess.check_output(["git", *args], cwd=root)


def git_paths(root, *args):
    return set(git(root, *args, "-z").decode().rstrip("\0").split("\0")) - {""}


def commit_pairs(root, base):
    git(root, "merge-base", "--is-ancestor", base, "HEAD")
    for line in git(root, "rev-list", "--parents", f"{base}..HEAD").decode().splitlines():
        revision, *parents = line.split()
        for parent in parents:
            yield parent, revision


def untracked(root):
    return git_paths(root, "ls-files", "--others", "--exclude-standard")


def changed_paths(root, base):
    paths = git_paths(root, "diff", "--no-renames", "--name-only", "HEAD") | untracked(root)
    for parent, revision in commit_pairs(root, base):
        paths |= git_paths(root, "diff", "--no-renames", "--name-only", parent, revision)
    return paths


def check_paths(paths, baseline_paths):
    if paths - ((baseline_paths & EDITABLE) | (NEW_PATHS - baseline_paths)):
        raise ValueError("A8: a protected or undeclared path was changed")


def check_g14(root):
    for relative, rule in G14_RELABEL.items():
        expected = git_show(root, RELEASE, relative)
        for old, new, count in rule.substitutions:
            if expected.count(old.encode()) != count:
                raise ValueError(f"G14: unexpected release substitution count in {relative}")
            expected = expected.replace(old.encode(), new.encode())
        if rule.after_heading:
            heading, newline, body = expected.partition(b"\n")
            expected = heading + newline + f"\n{rule.after_heading}\n".encode() + body
        expected = rule.before_heading.encode() + expected
        source = root / relative
        if not source.is_file() or source.read_bytes() != expected:
            raise ValueError(f"G14: worktree differs from the approved relabel in {relative}")

    for relative in sorted(G14_MAPPING_DOCS):
        content = (root / relative).read_text()
        if content.splitlines().count(G14_MAPPING) != 1 or content.count(LEGACY_BOTH_LABEL) != 1:
            raise ValueError(f"G14: expected exactly the stored-label mapping in {relative}")
    matches = git_paths(root, "grep", "--untracked", "-l", "-F", "-e", LEGACY_BOTH_LABEL)
    for relative in sorted(matches - G14_MAPPING_DOCS - G14_HISTORICAL_NOTES):
        path = Path(relative)
        if path.parent != Path("data") or path.suffix != ".json":
            raise ValueError(f"G14: legacy label outside the allowlist in {relative}")


def added_lines(diff):
    """Read added hunk content, including lines beginning with literal plus signs."""
    in_hunk = False
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            in_hunk = False
        elif line.startswith("@@ "):
            in_hunk = True
        elif in_hunk and line.startswith("+"):
            yield line[1:]


def changed_text(root, base, skip_untracked=()):
    for parent, revision in commit_pairs(root, base):
        yield from added_lines(git(root, "diff", "--no-renames", "--text", "--unified=0",
                                   parent, revision).decode(errors="replace"))
    yield from added_lines(git(root, "diff", "--no-renames", "--text", "--unified=0",
                               "HEAD").decode(errors="replace"))
    for path in sorted(untracked(root) - set(skip_untracked)):
        yield path
        yield from (root / path).read_text().splitlines()


def added_content(root, base, paths):
    files = sorted(path for path in paths if content_path(path))
    if not files:
        return
    for parent, revision in commit_pairs(root, base):
        yield from added_lines(git(root, "diff", "--no-renames", "--text", "--unified=0",
                                   parent, revision, "--", *files).decode(errors="replace"))
    yield from added_lines(git(root, "diff", "--no-renames", "--text", "--unified=0",
                               "HEAD", "--", *files).decode(errors="replace"))
    for file in sorted(untracked(root) & set(files)):
        yield from (root / file).read_text().splitlines()


def commit_metadata(root, base):
    raw = git(root, "log", "--no-show-signature", "--no-notes", "-z",
              "--format=%an%x00%ae%x00%cn%x00%ce%x00%B", f"{base}..HEAD")
    for field in raw.decode(errors="replace").split("\0"):
        yield from field.splitlines()


class ListUnavailable(ValueError):
    pass


def private_terms(environment):
    lists = []
    for variable in ("OCW_PRIVATE_DENYLIST", "OCW_PUBLIC_ALLOWLIST"):
        try:
            filename = environment[variable]
            terms = {line.strip().casefold() for line in Path(filename).read_text().splitlines()
                     if line.strip()}
            if not terms:
                raise ValueError
            lists.append(terms)
        except (KeyError, OSError, ValueError):
            raise ListUnavailable(f"G9: {variable} must name a readable, nonempty file") from None
    return lists


def leaks(line, deny, allow):
    if FILESYSTEM.search(URL.sub("", line)):
        return True
    # Treat URL delimiters and percent-encoding like their decoded counterparts.
    decoded = URL.sub(lambda match: unquote(match[0]), line).casefold()
    if TOKEN.search(line) or TOKEN.search(URL.sub(lambda match: unquote(match[0]), line)):
        return True
    for term in deny - allow:
        if re.search(r"(?<!\w)" + re.escape(term) + r"(?!\w)", decoded):
            return True
    return False


def check_leaks(lines, deny, allow):
    for line_number, line in enumerate(lines, 1):
        if leaks(line, deny, allow):
            raise ValueError(f"G9: private content in publication changes (scan line {line_number})")


def contact_info(line):
    return (any(match[1].casefold() not in EXAMPLE_DOMAINS for match in EMAIL.finditer(line))
            or bool(PHONE.search(URL.sub("", line))))


def check_contacts(lines):
    count = sum(map(contact_info, lines))
    if count:
        raise ValueError(f"G13: contact information on {count} published line(s)")


def document_urls(content):
    return {match[0].rstrip(").,;") for match in URL.finditer(content)}


def markdown_links(content):
    return {match.group(2).strip("<>") for match in MD_LINK.finditer(content)}


def anchors(content):
    slugs = set(EXPLICIT_ANCHOR.findall(content))
    headings = Counter()
    for title in re.findall(r"^#{1,6} (.+)$", content, flags=re.M):
        title = MD_LINK.sub(r"\1", title).strip().lower()
        slug = "".join(char for char in title if char in "-_ "
                       or unicodedata.category(char)[0] in "LMN").replace(" ", "-")
        occurrence = headings[slug]
        headings[slug] += 1
        slugs.add(f"{slug}-{occurrence}" if occurrence else slug)
    return slugs


def check_conservation(before, after, resolutions):
    if (document_urls(before) - document_urls(after) or markdown_links(before) - markdown_links(after)
            or anchors(before) - anchors(after)):
        raise ValueError("G2: baseline links or anchors were lost")
    for target in markdown_links(after):
        if not resolutions(target):
            raise ValueError(f"G2: unresolved relative link: {target}")


def document_targets(content):
    return document_urls(content) | markdown_links(content) | anchors(content)


def view_rows(content):
    return {ref.upper(): document_targets(line) for line in content.splitlines()
            for ref in EXPLICIT_ANCHOR.findall(line)}


def check_removals(before, after, ledger, attachments=()):
    """Compare each view, allowing a materials row to appear in both primary views."""
    secondary = "catalog/materials-only.md"
    primary = "catalog/videos.md"
    old_rows = view_rows(before.get(secondary, ""))
    new_rows = view_rows(after.get(primary, ""))
    moved = set()
    for ref in attachments:
        school = ref.split("-", 1)[0].lower()
        school_rows = view_rows(after.get(f"catalog/videos/{school}.md", ""))
        moved.update(old_rows.get(ref, set()) & new_rows.get(ref, set()) & school_rows.get(ref, set()))
    losses = {(file, target) for file, content in before.items()
              for target in document_targets(content) - document_targets(after.get(file, ""))
              if file != secondary or target not in moved}
    if losses != ledger:
        if losses - ledger:
            file, _ = min(losses - ledger)
            raise ValueError(f"G2: baseline links or anchors were lost in {file} without a removal entry")
        raise ValueError("G2: removal ledger includes a retained or unmatched target")


def removal_entries(rows, revision):
    if not isinstance(rows, list):
        raise ValueError("G2: invalid removal ledger")
    entries = set()
    for row in rows:
        if (set(row) != {"baseline", "file", "target_or_anchor", "reason"}
                or not all(isinstance(value, str) and value.strip() for value in row.values())
                or row["baseline"] not in {BASE, RELEASE}):
            raise ValueError("G2: invalid removal ledger entry")
        key = row["baseline"], row["file"], row["target_or_anchor"]
        if key in entries:
            raise ValueError("G2: duplicate removal ledger entry")
        entries.add(key)
    return {(file, target) for baseline, file, target in entries if baseline == revision}


def check_doc_links(root, base, baseline_paths, generated, removals):
    files = {"README.md", *PROSE_PATHS, SUMMARY_B2, *generated}
    files.update(path for path in baseline_paths if path.startswith("catalog/") and path.endswith(".md"))
    anchor_cache = {}

    def resolves(path, target):
        split = urlsplit(target)
        if split.scheme or split.netloc:
            return True
        destination = (path.parent / unquote(split.path)).resolve() if split.path else path
        if not (destination.is_relative_to(root) and destination.exists()):
            return False
        if not split.fragment or destination.suffix.lower() != ".md":
            return True
        if destination not in anchor_cache:
            anchor_cache[destination] = anchors(destination.read_text())
        return unquote(split.fragment) in anchor_cache[destination]

    before, after = {}, {}
    for relative in sorted(files):
        path = root / relative
        after[relative] = path.read_text()
        if relative in baseline_paths and (relative == "README.md" or relative.startswith("catalog/")):
            before[relative] = git_show(root, base, relative).decode()
        check_conservation("", after[relative], lambda link: resolves(path, link))
    check_removals(before, after, removal_entries(removals, BASE))


def check_release_removals(root, release, views, ledger, attachments):
    files = {"README.md", *views}
    before = {path: git_show(root, release, path).decode() for path in sorted(files)}
    after = views | {"README.md": (root / "README.md").read_text()}
    check_removals(before, after, removal_entries(ledger, RELEASE), attachments)


def walk_strings(value, path=()):
    if isinstance(value, dict):
        for key, element in value.items():
            yield (*path, None), key
            yield from walk_strings(element, (*path, key))
    elif isinstance(value, list):
        for index, element in enumerate(value):
            yield from walk_strings(element, (*path, index))
    elif isinstance(value, str):
        yield path, value


@dataclass(frozen=True)
class PublishedURL:
    url: str
    file: str
    path: tuple = ()
    chain_required: bool = False
    batch: int | None = None


def enumerate_published_urls(materials, videos, views, added_prose, export, batch2=None, batch2_refs=()):
    """Enumerate the reader views, data objects and added prose from E1/F1/G1."""
    for rows, tree, kind in ((materials, "data", "lecture_video"), (videos, "data/videos", None)):
        for index, item in enumerate(rows):
            file = f'{tree}/{item["school"].lower()}.json'
            data = item[kind] if kind else item
            prefix = (index, kind) if kind else (index,)
            for path, value in walk_strings(data, prefix):
                for url in sorted(document_urls(value)):
                    source = item.get("source_ref")
                    if kind and path[2:3] == ("links",) and isinstance(path[3], int):
                        source = data["links"][path[3]]["source_ref"]
                    batch = 2 if source in batch2_refs else 1 if source else None
                    yield PublishedURL(url, file, path, chain_required=True, batch=batch)
    for file, content in views.items():
        for url in sorted(document_urls(content)):
            yield PublishedURL(url, file, chain_required=True)
    for file, content in added_prose.items():
        for url in sorted(document_urls(content)):
            yield PublishedURL(url, file)
    for filename, document in ((EXPORT, export), (EXPORT_B2, batch2)):
        for path, value in walk_strings(document):
            for url in sorted(document_urls(value)):
                yield PublishedURL(url, filename, path)


def export_url_path(path):
    return (len(path) == 4 and path[0] == "records" and isinstance(path[1], int)
            and path[2] == "urls" and isinstance(path[3], int))


def kocw_url(url):
    return domain(unquote(urlsplit(url).hostname or "").casefold().rstrip("."), "kocw.net")


def check_g8(publications, chains, chains_b2=None):
    by_batch = {1: chains, 2: chains_b2 or {}}
    for entry in publications:
        url = entry.url
        exemption = ((entry.file in {EXPORT, EXPORT_B2} and export_url_path(entry.path))
                     or (entry.file in {SUMMARY, SUMMARY_B2} and url == NOTICE_URL))
        if kocw_url(url) and not exemption:
            raise ValueError(f"G8: KOCW URL in {entry.file}")
        if entry.chain_required:
            batches = (entry.batch,) if entry.batch is not None else by_batch
            observed = [by_batch[batch].get(url) for batch in batches]
            complete = [record for record in observed if complete_chain(url, record)]
            if not complete:
                raise ValueError(f"G8: Missing or incomplete redirect chain in {entry.file}")
            if not any(all(not kocw_url(hop["url"]) for hop in record["redirect_chain"])
                       and not record.get("any_kocw_hop", False) for record in complete):
                raise ValueError(f"G8: KOCW redirect hop in {entry.file}")


def check_preservation(base_bytes, updated_bytes):
    old, updated = json.loads(base_bytes), json.loads(updated_bytes)
    if len(old) != len(updated) or updated_bytes != json_text(updated).encode():
        raise ValueError("G1: Materials count or JSON formatting changed")
    for before, after in zip(old, updated):
        if list(after) != [*before, "lecture_video"]:
            raise ValueError("G1: Materials keys or order changed")
        if json_text(before) != json_text({key: after[key] for key in before}):
            raise ValueError("G1: Baseline materials values or types changed")


def check_watch(materials, before, after, watch):
    added = "[전체 공개 강의 영상](videos.md)"
    if after.count(added + "\n") != 1 or after.replace(added + "\n", "", 1) != before:
        raise ValueError("G3: watch.md must have exactly one added link line")
    by_id = {row["id"]: row["lecture_video"]["links"] for row in materials}
    for ref, links in watch.items():
        emitted = {(link["url"], link["relation"], link["evidence_level"], link["checked_date"])
                   for link in by_id[ref]}
        for url, (_, relation) in links.items():
            if youtube_identity(url)[0] == "video" and (
                url, relation, "playback_verified", "2026-12-06"
            ) not in emitted:
                raise ValueError(f"G3: Missing or changed watch episode on {ref}")


def check_counts(readme, materials, videos, views):
    segments = readme.split(README_MARKER)
    if len(segments) != 3 or segments[1].strip() != readme_counts(materials, videos):
        raise ValueError("G4: README tier counts differ from generated counts")
    material_ids = {item["id"] for item in materials}
    new_ids = {item["id"] for item in videos}
    for file, expected in (
        ("catalog/videos.md", {i["id"] for i in materials if i["lecture_video"]["status"] == "public_video"}
         | new_ids),
        ("catalog/materials-only.md", {i["id"] for i in materials if i["lecture_video"]["status"] != "public_video"}),
    ):
        ids = Counter(ref.upper() for ref in EXPLICIT_ANCHOR.findall(views[file]))
        if ids != Counter(expected):
            raise ValueError(f"G4: Missing or duplicate tier entry in {file}")
    if material_ids & new_ids:
        raise ValueError("G4: A video ID already exists in the materials tier")


def validate_fields(value):
    if isinstance(value, dict):
        reason = value.get("reason")
        if reason is not None and (not isinstance(reason, str) or reason not in REASONS):
            raise ValueError("G10: Unknown publication reason")
        for key, element in value.items():
            if key in TEXT_LIMITS and element is not None:
                if not isinstance(element, str) or len(element) > TEXT_LIMITS[key]:
                    raise ValueError("G10: Invalid length or type of publication text")
            validate_fields(element)
    elif isinstance(value, list):
        for element in value:
            validate_fields(element)


def check_reconciliation(materials, videos, export, candidates, dispositions, evidence):
    if set(export) != {"manifest_sha256", "records"} or export["manifest_sha256"] != MANIFEST:
        raise ValueError("G10: Invalid normalized export header")
    records = export["records"]
    outcomes = {row["ref"]: row for row in records}
    by_id = {row["id"]: row["lecture_video"] for row in materials}
    by_source = {row["source_ref"]: row["id"] for row in videos}
    if (len(outcomes) != len(records) or outcomes.keys() != candidates.keys() | dispositions.keys()
            or by_id.keys() != dispositions.keys() or len(by_source) != len(videos)):
        raise ValueError("G10: Missing, extra, or duplicate research reference")

    seen_sources = defaultdict(set)
    for ref, video in by_id.items():
        outcome = outcomes[ref]
        if (video["status"] not in STATUSES or outcome["outcome"] != video["status"]
                or outcome["reason"] != video["reason"] or outcome["destination_id"] is not None):
            raise ValueError("G10: Existing status does not reconcile")
        urls_by_source = defaultdict(list)
        for link in video["links"]:
            urls_by_source[link["source_ref"]].append(link["url"])
        own = urls_by_source.pop(ref, [])
        scope = {
            *evidence.watch.get(ref, {}),
            *canonical_set(dispositions[ref]["video_urls"] + evidence.checks.get(ref, {}).get("evidence_urls", [])),
        }
        watch_urls = evidence.watch.get(ref, {})
        if set(own) - scope or (set(own) - watch_urls.keys()) and ref not in evidence.checks:
            raise ValueError("G10: Existing link lacks its own source record")
        for source, urls in urls_by_source.items():
            row = outcomes.get(source, {})
            if (source not in candidates or row.get("outcome") != "attached_existing"
                    or row.get("destination_id") != ref or set(urls) - set(row["urls"])):
                raise ValueError("G10: Existing link attached to the wrong ID or source")
            seen_sources[source].add(ref)

    for ref, row in outcomes.items():
        if set(row) != EXPORT_KEYS or not isinstance(row["urls"], list):
            raise ValueError("G10: Invalid normalized record schema")
        if ref in dispositions:
            continue
        if row["school"] != candidates[ref]["school"]:
            raise ValueError("G10: Candidate school mismatch")
        outcome, destination = row["outcome"], row["destination_id"]
        if outcome == "admitted_new":
            valid = (destination is not None and by_source.pop(ref, None) == destination
                     and row["reason"] == "admitted")
        elif outcome == "attached_existing":
            valid = (destination in by_id and seen_sources[ref] == {destination}
                     and row["reason"] == "attached_existing")
        else:
            valid = (outcome in {"held", "excluded"} and destination is None
                     and (row["reason"] or "").startswith(outcome + "_"))
        if not valid:
            raise ValueError("G10: Candidate outcome and destination do not reconcile")
    if by_source:
        raise ValueError("G10: New video record lacks a candidate outcome")

    for row in videos:
        if (not re.fullmatch(row["school"] + r"-V\d{3}", row["id"])
                or any(link["source_ref"] != row["source_ref"] for link in row["episodes"])
                or set(row["evidence"]) - set(outcomes[row["source_ref"]]["urls"])):
            raise ValueError("G10: New video record has foreign evidence")
    validate_fields([export, videos, list(by_id.values())])


def effective_reconciliation(materials, videos, historical, current, candidates, candidates_b2,
                             dispositions, evidence, registry):
    if (set(historical) != {"manifest_sha256", "records"} or historical["manifest_sha256"] != MANIFEST
            or set(current) != {"manifest_sha256", "records", "overrides"}
            or current["manifest_sha256"] != MANIFEST_B2):
        raise ValueError("G10: Invalid research export headers")
    old = {row["ref"]: row for row in historical["records"]}
    new = {row["ref"]: row for row in current["records"]}
    if (len(old) != len(historical["records"]) or len(new) != len(current["records"])
            or old.keys() & new.keys() or new.keys() != candidates_b2.keys()
            or old.keys() != candidates.keys() | dispositions.keys()):
        raise ValueError("G10: Duplicate or unmatched research reference across exports")

    expected = {row["source_ref"]: row for row in registry["retired"]}
    retired = set()
    seen = set()
    for row in current["overrides"]:
        if set(row) != {"ref", "retired_id", "outcome"}:
            raise ValueError("G10: Invalid override schema")
        ref, identifier = row["ref"], row["retired_id"]
        previous, entry = old.get(ref, {}), expected.get(ref, {})
        if (ref in seen or identifier in retired or previous.get("outcome") != "admitted_new"
                or previous.get("destination_id") != identifier or entry.get("id") != identifier
                or row["outcome"] != entry.get("reason")):
            raise ValueError("G10: Duplicate, conflicting or unmatched retirement override")
        seen.add(ref)
        retired.add(identifier)
        old[ref] = previous | {"outcome": "excluded", "reason": row["outcome"], "destination_id": None}
    if seen != expected.keys():
        raise ValueError("G10: Missing retirement override")

    attachments = {}
    for ref, row in new.items():
        if row["outcome"] != "attached_existing":
            if set(row) != EXPORT_KEYS:
                raise ValueError("G10: Invalid batch-2 research row")
            continue
        target = row["destination_id"]
        if set(row) != EXPORT_KEYS | {"effective_disposition"} or target not in dispositions or target in attachments:
            raise ValueError("G10: Invalid or conflicting effective attachment")
        video = row["effective_disposition"]
        if (set(video) != {"status", "reason", "recording_term", "links", "instructor", "offering_key", "note"}
                or video["reason"] != "admitted" or video["status"] != "public_video"
                or video["recording_term"] != row["recording_term"]
                or not any(link["source_ref"] == ref and link["evidence_level"] == row["evidence_level"]
                           for link in video["links"])
                or any(link["url"] not in row["urls"] for link in video["links"] if link["source_ref"] == ref)):
            raise ValueError("G10: Attachment lacks an effective disposition")
        attachments[target] = video
        old[target] = old[target] | {
            "outcome": video["status"], "reason": video["reason"],
            "recording_term": video["recording_term"], "evidence_level": row["evidence_level"],
        }
    effective = historical | {"records": [*old.values(), *(
        {key: value for key, value in row.items() if key != "effective_disposition"} for row in new.values()
    )]}
    check_reconciliation(materials, videos, effective, candidates | candidates_b2, dispositions, evidence)
    validate_fields(current)
    return attachments, retired


def check_registry(recorded, expected, videos, current):
    if json.dumps(recorded, sort_keys=True) != json.dumps(expected, sort_keys=True):
        raise ValueError("ID registry differs from the batch-1 release")
    candidates = {row["ref"]: row["school"] for row in current["records"] if row["outcome"] == "admitted_new"}
    expected_ids = allocate_batch2_ids(candidates, expected)
    known = expected["source_ref_to_id"] | expected_ids
    retired = {row["id"] for row in expected["retired"]}
    if any(known.get(row["source_ref"]) != row["id"] or row["id"] in retired for row in videos):
        raise ValueError("ID registry assignment mismatch or retired ID reuse")


ATTACHMENT_FIELDS = {"status", "reason", "links", "recording_term", "instructor", "offering_key", "note"}


def check_release_stability(old_materials, old_videos, materials, videos, attachments, retired, ledger):
    if not isinstance(ledger, list):
        raise ValueError("G12: invalid release change ledger")
    entries = {}
    for row in ledger:
        if (set(row) != {"id", "field", "before", "after", "reason"}
                or not all(isinstance(row[key], str) and row[key].strip() for key in ("id", "field", "reason"))):
            raise ValueError("G12: invalid release change entry")
        key = row["id"], row["field"]
        if key in entries:
            raise ValueError("G12: duplicate release change entry")
        entries[key] = (row["before"], row["after"])

    def compare(ref, prefix, before, after, attachment=None):
        missing = object()
        for field in sorted(before.keys() | after.keys()):
            old, new = before.get(field, missing), after.get(field, missing)
            if old is not missing and new is not missing and json_text(old) == json_text(new):
                continue
            if attachment is not None and field in ATTACHMENT_FIELDS:
                if field not in after or field not in attachment or json_text(new) != json_text(attachment[field]):
                    raise ValueError(f"G12: attachment differs from effective disposition for {ref}")
                if field == "links" and json_text(new[:len(old)]) != json_text(old):
                    raise ValueError(f"G12: attachment changed a released link for {ref}")
                if field != "status" or (old in {"no_public_video_found", "not_checked"} and new == "public_video"):
                    continue
            values = [None if value is missing else value for value in (old, new)]
            entry = entries.pop((ref, prefix + field), None)
            if entry is None or json_text(list(entry)) != json_text(values):
                raise ValueError(f"G12: unlisted release change for {ref} in {prefix}{field}")

    by_id = {row["id"]: row["lecture_video"] for row in materials}
    for row in old_materials:
        ref = row["id"]
        if ref not in by_id:
            raise ValueError(f"G12: released materials ID disappeared: {ref}")
        compare(ref, "lecture_video.", row["lecture_video"], by_id[ref], attachments.get(ref))

    by_id = {row["id"]: row for row in videos}
    old_ids = {row["id"] for row in old_videos}
    if retired - old_ids or retired & by_id.keys() or old_ids - by_id.keys() != retired:
        raise ValueError("G12: released video IDs were removed or retired without a matching override")
    for row in old_videos:
        ref = row["id"]
        if ref not in retired:
            compare(ref, "", row, by_id[ref])
    if entries:
        raise ValueError("G12: release change ledger includes an unchanged or unmatched field")


def check_g11(publications, materials, videos, evidence, candidates, evidence_b2=None, candidates_b2=None):
    candidates_b2 = candidates_b2 or {}
    scopes = {
        ref: set(canonical_set(batch2_urls(ref, batch2_card(ref, raw), evidence_b2.resolutions.get(ref, {}),
                                           evidence_b2.checks.get(ref, {}))))
        for ref, raw in candidates_b2.items()
    }

    def source_evidence(source):
        return evidence_b2 if source in candidates_b2 else evidence

    allowed = set()
    for row in [*(item["lecture_video"] for item in materials), *videos]:
        links = row.get("episodes", row.get("links", []))
        verified = set()
        for link in links:
            url, source = link["url"], link["source_ref"]
            proof = source_evidence(source)
            if link["evidence_level"] == "playback_verified":
                if source in candidates_b2:
                    passed = url in scopes[source] and proof.played_for(source, url)
                elif source in candidates:
                    passed = proof.played_for(source, url)
                else:
                    passed = proof.played(url)
            elif link["evidence_level"] == "media_reachable":
                passed = url in {player for _, player in proof.media(proof.hosts.get(source, []))}
            elif link["evidence_level"] == "chain_ok":
                passed = (youtube_identity(url) is not None and youtube_identity(url)[0] == "playlist"
                          and proof.live(url) and (source not in scopes or url in scopes[source])
                          and any(other["evidence_level"] == "playback_verified"
                                  and other["relation"] == "own_course"
                                  and other["source_ref"] == source for other in links))
            else:
                passed = False
            if not passed:
                raise ValueError("G11: Episode or playlist lacks exact evidence")
            verified.add(url)

        playlist = row.get("playlist_url")
        if playlist:
            identity = youtube_identity(playlist)
            source = row["source_ref"]
            if (not identity or identity[0] != "playlist" or not source_evidence(source).live(playlist)
                    or (source in scopes and playlist not in scopes[source])
                    or not any(link["evidence_level"] == "playback_verified" for link in links)):
                raise ValueError("G11: Playlist lacks exact chain and episode evidence")
            verified.add(playlist)

        course_url = row.get("course_url")
        if course_url and course_url not in verified:
            source = row["source_ref"]
            proof = source_evidence(source)
            if row["host"] == "university_host":
                passed = course_url in {view for view, _ in proof.media(proof.hosts.get(source, []))}
            else:
                passed = proof.youtube_listing(source, course_url) and bool(links)
            if not passed:
                raise ValueError("G11: Course viewing page lacks exact evidence")
            verified.add(course_url)
        allowed.update(verified)

    for entry in publications:
        if entry.chain_required and (entry.url not in allowed or signed_url(entry.url)
                                     or entry.url not in canonical_urls(entry.url)):
            raise ValueError(f"G11: Unverified or noncanonical publication URL in {entry.file}")


def check_replay(root, outputs, digest, summary):
    if digest not in summary:
        raise ValueError("G6: Research summary is missing the frozen digest")
    for path, content in outputs.items():
        if (root / path).read_bytes() != content.encode():
            raise ValueError(f"G6: Frozen replay differs in {path}")
    if {path.relative_to(root).as_posix() for path in (root / "data/videos").glob("*.json")} - outputs.keys():
        raise ValueError("G6: Additional video data outside the frozen replay")


def scan_prose(root, paths):
    paths = {path for path in paths if g8_path(path)} | PROSE_PATHS | {SUMMARY_B2, REGISTRY, REMOVALS, RELEASE_CHANGES}
    for path in sorted(paths - {EXPORT, EXPORT_B2}):
        source = root / path
        if source.is_file():
            content = source.read_text()
            if path in {SUMMARY, SUMMARY_B2} and content.count(NOTICE_URL) > 1:
                raise ValueError(f"G8: repeated KOCW notice in {path}")
            yield path, content


def release_rows(root, release, paths):
    return [row for path in sorted(paths) for row in json.loads(git_show(root, release, path))]


def run(root, base, inbox, environment, inbox_b2=None, release=None):
    deny, allow = private_terms(environment)
    baseline = git_paths(root, "ls-tree", "-r", "--name-only", base)
    paths = changed_paths(root, base)
    check_paths(paths, baseline)
    if any((root / path).is_symlink() for path in paths):
        raise ValueError("A8: Publication paths must be regular files")
    check_g14(root)
    check_leaks(chain(commit_metadata(root, base), changed_text(root, base)), deny, allow)
    check_contacts(added_content(root, base, paths))

    first = load_inputs(inbox, root, base)
    second = load_batch2(inbox_b2 if inbox_b2 is not None else inbox_b2_from_env())
    digest, candidates, dispositions, evidence, _ = first
    _, candidates_b2, evidence_b2, _ = second
    materials, videos = load_catalog(root)
    views = generate(materials, videos)
    check_views(root, views)
    for path in MATERIAL_PATHS:
        check_preservation(git_show(root, base, path), (root / path).read_bytes())
    removals = json.loads((root / REMOVALS).read_bytes())
    check_doc_links(root, base, baseline, views, removals)
    watch_path = "catalog/watch.md"
    check_watch(materials, git_show(root, base, watch_path).decode(),
                (root / watch_path).read_text(), evidence.watch)
    check_counts((root / "README.md").read_text(), materials, videos, views)
    registry = release_registry(root)
    export = json.loads((root / EXPORT).read_bytes())
    export_b2 = json.loads((root / EXPORT_B2).read_bytes())
    attachments, retired = effective_reconciliation(
        materials, videos, export, export_b2, candidates, candidates_b2, dispositions, evidence, registry,
    )
    check_registry(json.loads((root / REGISTRY).read_bytes()), registry, videos, export_b2)
    prose = dict(scan_prose(root, paths))
    publications = list(enumerate_published_urls(materials, videos, views, prose, export, export_b2, candidates_b2))
    check_g8(publications, evidence.chains, evidence_b2.chains)
    check_g11(publications, materials, videos, evidence, candidates, evidence_b2, candidates_b2)
    if release is not None:
        if git(root, "rev-parse", release) != git(root, "rev-parse", RELEASE):
            raise ValueError("G12: --release must identify the batch-1 release")
        git(root, "merge-base", "--is-ancestor", release, "HEAD")
        released = git_paths(root, "ls-tree", "-r", "--name-only", release)
        check_release_stability(
            release_rows(root, release, MATERIAL_PATHS), release_rows(root, release, VIDEO_PATHS & released),
            materials, videos, attachments, retired, json.loads((root / RELEASE_CHANGES).read_bytes()),
        )
        check_release_removals(root, release, views, removals, attachments)
    check_replay(root, replay_batches(root, base, first, second), digest, (root / SUMMARY).read_text())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default=BASE)
    parser.add_argument("--release")
    parser.add_argument("--inbox", type=Path, default=inbox_from_env())
    parser.add_argument("--inbox-b2", type=Path, default=inbox_b2_from_env())
    args = parser.parse_args()
    try:
        run(ROOT, args.base, args.inbox, os.environ, args.inbox_b2, args.release)
    except ListUnavailable as error:
        print(error, file=sys.stderr)
        return 2
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        print(error, file=sys.stderr)
        return 1
    print("Cumulative and release publication checks passed." if args.release
          else "Cumulative publication checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
