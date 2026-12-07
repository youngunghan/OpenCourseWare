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

from build_video_catalog import (README_MARKER, STATUSES, check_views, generate, load_catalog,
                                 readme_counts)
from ingest_video_research import (BASE, EXPORT, EXPORT_KEYS, MANIFEST, MD_LINK, REASONS, ROOT,
                                   SCHOOLS, SUMMARY, TEXT_LIMITS, canonical_set, canonical_urls,
                                   complete_chain, domain, git_show, inbox_from_env, ingest, json_text,
                                   load_inputs, signed_url, youtube_identity)

NOTICE_URL = "https://www.kocw.net/home/notice/noticeView.do?nt=1&noticeId=15032"
MATERIAL_PATHS = {f"data/{school.lower()}.json" for school in SCHOOLS}
PROSE_PATHS = {"README.md", "CONTRIBUTING.md", "reference/methodology.md", "catalog/watch.md", SUMMARY}
EDITABLE = MATERIAL_PATHS | (PROSE_PATHS - {SUMMARY})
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


def check_doc_links(root, base, baseline_paths, generated):
    files = {"README.md", *PROSE_PATHS, *generated}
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

    for relative in sorted(files):
        path = root / relative
        after = path.read_text()
        before = (git_show(root, base, relative).decode()
                  if relative in baseline_paths and (relative == "README.md" or
                                                     relative.startswith("catalog/")) else "")
        check_conservation(before, after, lambda link: resolves(path, link))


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


def enumerate_published_urls(materials, videos, views, added_prose, export):
    """Enumerate the reader views, data objects and added prose from E1/F1/G1."""
    for rows, tree, kind in ((materials, "data", "lecture_video"), (videos, "data/videos", None)):
        for index, item in enumerate(rows):
            file = f'{tree}/{item["school"].lower()}.json'
            data = item[kind] if kind else item
            prefix = (index, kind) if kind else (index,)
            for path, value in walk_strings(data, prefix):
                for url in sorted(document_urls(value)):
                    yield PublishedURL(url, file, path, chain_required=True)
    for file, content in views.items():
        for url in sorted(document_urls(content)):
            yield PublishedURL(url, file, chain_required=True)
    for file, content in added_prose.items():
        for url in sorted(document_urls(content)):
            yield PublishedURL(url, file)
    for path, value in walk_strings(export):
        for url in sorted(document_urls(value)):
            yield PublishedURL(url, EXPORT, path)


def export_url_path(path):
    return (len(path) == 4 and path[0] == "records" and isinstance(path[1], int)
            and path[2] == "urls" and isinstance(path[3], int))


def kocw_url(url):
    return domain(unquote(urlsplit(url).hostname or "").casefold().rstrip("."), "kocw.net")


def check_g8(publications, chains):
    for entry in publications:
        url = entry.url
        exemption = ((entry.file == EXPORT and export_url_path(entry.path))
                     or (entry.file == SUMMARY and url == NOTICE_URL))
        if kocw_url(url) and not exemption:
            raise ValueError(f"G8: KOCW URL in {entry.file}")
        if entry.chain_required:
            chain = chains.get(url)
            if not complete_chain(url, chain):
                raise ValueError(f"G8: Missing or incomplete redirect chain in {entry.file}")
            if any(kocw_url(hop["url"]) for hop in chain["redirect_chain"]):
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


def check_g11(publications, materials, videos, evidence, candidates):
    allowed = set()
    for row in [*(item["lecture_video"] for item in materials), *videos]:
        links = row.get("episodes", row.get("links", []))
        verified = set()
        for link in links:
            url, source = link["url"], link["source_ref"]
            if link["evidence_level"] == "playback_verified":
                passed = evidence.played(url) and (
                    source not in candidates or evidence.playback.get(url, {}).get("id") == source
                )
            elif link["evidence_level"] == "media_reachable":
                passed = url in {player for _, player in evidence.media(evidence.hosts[source])}
            elif link["evidence_level"] == "chain_ok":
                passed = (youtube_identity(url) is not None and youtube_identity(url)[0] == "playlist"
                          and evidence.live(url)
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
            if (not identity or identity[0] != "playlist" or not evidence.live(playlist)
                    or not any(link["evidence_level"] == "playback_verified" for link in links)):
                raise ValueError("G11: Playlist lacks exact chain and episode evidence")
            verified.add(playlist)

        course_url = row.get("course_url")
        if course_url and course_url not in verified:
            source = row["source_ref"]
            if row["host"] == "university_host":
                passed = course_url in {view for view, _ in evidence.media(evidence.hosts[source])}
            else:
                passed = evidence.youtube_listing(source, course_url) and bool(links)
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


def run(root, base, inbox, environment):
    deny, allow = private_terms(environment)
    baseline = git_paths(root, "ls-tree", "-r", "--name-only", base)
    paths = changed_paths(root, base)
    check_paths(paths, baseline)
    if any((root / path).is_symlink() for path in paths):
        raise ValueError("A8: Publication paths must be regular files")
    check_leaks(chain(commit_metadata(root, base), changed_text(root, base)), deny, allow)

    digest, candidates, dispositions, evidence, _ = load_inputs(inbox, root, base)
    materials, videos = load_catalog(root)
    views = generate(materials, videos)
    check_views(root, views)
    for path in MATERIAL_PATHS:
        check_preservation(git_show(root, base, path), (root / path).read_bytes())
    check_doc_links(root, base, baseline, views)
    watch_path = "catalog/watch.md"
    check_watch(materials, git_show(root, base, watch_path).decode(),
                (root / watch_path).read_text(), evidence.watch)
    check_counts((root / "README.md").read_text(), materials, videos, views)
    export = json.loads((root / EXPORT).read_bytes())
    check_reconciliation(materials, videos, export, candidates, dispositions, evidence)
    prose = {
        path: "\n".join(added_lines(git(root, "diff", "--unified=0", base, "--", path).decode()))
        if path in baseline else (root / path).read_text()
        for path in sorted(PROSE_PATHS)
    }
    publications = list(enumerate_published_urls(materials, videos, views, prose, export))
    check_g8(publications, evidence.chains)
    check_g11(publications, materials, videos, evidence, candidates)
    check_replay(root, ingest(inbox, root, base=base), digest, (root / SUMMARY).read_text())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default=BASE)
    parser.add_argument("--inbox", type=Path, default=inbox_from_env())
    args = parser.parse_args()
    try:
        run(ROOT, args.base, args.inbox, os.environ)
    except ListUnavailable as error:
        print(error, file=sys.stderr)
        return 2
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        print(error, file=sys.stderr)
        return 1
    print("A8 and G1–G11 passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
