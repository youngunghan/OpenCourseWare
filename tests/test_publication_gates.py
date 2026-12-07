"""Runtime-built clean and failing controls for publication gates."""

import json
import os
from pathlib import Path
from shutil import copy2
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import check_publication as gate
import ingest_video_research as ingest
from test_video_catalog import INBOX, INBOX_B2, episode, material


def chain(*urls, terminal=200):
    hops = [{"url": url, "status": 302, "location": next_url}
            for url, next_url in zip(urls, urls[1:])]
    return {
        "canonical_url": urls[0],
        "redirect_chain": [*hops, {"url": urls[-1], "status": terminal, "location": None}],
        "terminal_status": terminal,
    }


def closed_service_url(subdomain=""):
    return "https://" + subdomain + "kocw" + ".net/" + "sample"


def temp_commit(root, message, parent=None):
    subprocess.run(["git", "add", "--all"], cwd=root, check=True)
    tree = gate.git(root, "write-tree").decode().strip()
    if parent is None:
        head = subprocess.run(["git", "rev-parse", "--verify", "HEAD"], cwd=root,
                              capture_output=True, text=True)
        parent = head.stdout.strip()
    args = ["-p", parent] if parent else []
    identity_env = {name: value for name, value in os.environ.items()
                    if not name.startswith(("GIT_AUTHOR_", "GIT_COMMITTER_"))}
    revision = subprocess.check_output(["git", "commit-tree", tree, *args, "-m", message],
                                       cwd=root, env=identity_env, text=True).strip()
    gate.git(root, "update-ref", "HEAD", revision)
    return revision


class PublicationTests(unittest.TestCase):
    def test_g1_preserves_material_keys_types_and_format(self):
        old = [{"id": "SNU-C001", "complete": False}]
        new = [old[0] | {"lecture_video": {"status": "held"}}]
        encode = lambda rows: ingest.json_text(rows).encode()
        gate.check_preservation(encode(old), encode(new))
        with self.assertRaisesRegex(ValueError, "G1"):
            gate.check_preservation(encode(old), encode([new[0] | {"complete": 0}]))
        with self.assertRaisesRegex(ValueError, "G1"):
            gate.check_preservation(encode(old), json.dumps(new).encode())

    def test_g2_conserves_urls_relative_links_and_anchors(self):
        old = "# 자료\n\n[목록](catalog/videos.md)\n\nhttps://example.org/lecture\n"
        resolves = lambda path: path == "catalog/videos.md"
        gate.check_conservation(old, old + "\n## 새 제목\n", resolves)
        for text in (old.replace("# 자료", "# 변경"), old.replace("/lecture", "/course"),
                     old + f"\n[자료]({'absent' + '.md'})\n"):
            with self.assertRaisesRegex(ValueError, "G2"):
                gate.check_conservation(old, text, resolves)

    def test_g3_watch_requires_same_anchor_and_relation(self):
        ref = "SNU-C001"
        link = episode(ref)
        link["checked_date"] = "2026-12-06"
        base = "# 영상\n"
        rendered = base + "[전체 공개 강의 영상](videos.md)\n"
        watch = {ref: {link["url"]: ("영상", "own_course")}}
        gate.check_watch([material(ref, [link])], base, rendered, watch)
        bad = link | {"relation": "other_course_reuse"}
        with self.assertRaisesRegex(ValueError, "G3"):
            gate.check_watch([material(ref, [bad])], base, rendered, watch)
        with self.assertRaisesRegex(ValueError, "G3"):
            gate.check_watch([material(ref, [link])], base, rendered + "다른 내용\n", watch)

    def test_g8_redirect_chains_and_nested_views(self):
        url = "https://example.org/view"
        second = "https://example.org/other"
        nested = {"catalog/videos/snu.md": f"[회차]({url})"}
        entries = list(gate.enumerate_published_urls([], [], nested, {}, {}))
        gate.check_g8(entries, {url: chain(url, second)})
        gate.check_g8(entries, {url: chain(url, second, terminal=404)})
        for bad in ({}, {url: chain(url, second, terminal=302)},
                    {url: chain(url, closed_service_url("video."), second)}):
            with self.assertRaisesRegex(ValueError, "G8"):
                gate.check_g8(entries, bad)
        for prefix in ("", "www."):
            bad = {"catalog/videos/snu.md": f"[회차]({closed_service_url(prefix)})"}
            with self.assertRaisesRegex(ValueError, "G8"):
                gate.check_g8(gate.enumerate_published_urls([], [], bad, {}, {}), {})

    def test_g8_notice_and_export_path_exemptions(self):
        url = closed_service_url()
        gate.check_g8(gate.enumerate_published_urls([], [], {}, {}, {"records": [{"urls": [url]}]}), {})
        gate.check_g8(gate.enumerate_published_urls([], [], {}, {ingest.SUMMARY: gate.NOTICE_URL}, {}), {})
        for prose, export in [
            ({"README.md": url}, {}),
            ({}, {"records": [{"course": url}]}),
            ({}, {"records": [{"nested": {"urls": [url]}}]}),
            ({ingest.SUMMARY: url}, {}),
            ({"CONTRIBUTING.md": gate.NOTICE_URL}, {}),
        ]:
            with self.assertRaisesRegex(ValueError, "G8"):
                gate.check_g8(gate.enumerate_published_urls([], [], {}, prose, export), {})

    def test_g9_paths_tokens_private_terms_and_self_scan(self):
        private = "test" + "-private" + "-account"
        public = "test" + "-public" + "-account"
        deny, allow = {private, public}, {public}
        gate.check_leaks([
            closed_service_url() + "ho" + "me/cview.do",
            "https://en.wikipedia.org/wi" + "ki/Video",
            f"https://github.com/{public}/example",
        ], deny, allow)
        for bad in [
            "C" + ":" + chr(92) + "local.txt",
            "/" + "ho" + "me/" + "account/local.txt",
            "gh" + "p_" + "Z" * 36,
            "s" + "k-" + "Z" * 23,
            "AK" + "IA" + "Z" * 16,
            "xo" + "xb-" + "Z" * 12,
            f"https://example.org/{private.upper()}",
            "https://" + private + ".example.org/audio",
            "https://example.org/?q=" + "".join(f"%{ord(letter):02x}" for letter in private),
        ]:
            with self.assertRaisesRegex(ValueError, "G9"):
                gate.check_leaks([bad], deny, allow)
        real_deny, real_allow = gate.private_terms(os.environ)
        # Import bytecode belongs to the test runner and is absent from the handoff.
        caches = {name for name in gate.untracked(ingest.ROOT) if "__pycache__" in Path(name).parts}
        gate.check_leaks(gate.changed_text(ingest.ROOT, ingest.BASE, caches), real_deny, real_allow)

    def test_g9_requires_both_external_lists(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            deny, allow = root / "deny", root / "allow"
            deny.write_text("test" + "-private\n")
            allow.write_text("test" + "-public\n")
            environment = {"OCW_PRIVATE_DENYLIST": str(deny), "OCW_PUBLIC_ALLOWLIST": str(allow)}
            self.assertTrue(all(gate.private_terms(environment)))
            for key in environment:
                with self.assertRaises(gate.ListUnavailable):
                    gate.private_terms({field: value for field, value in environment.items() if field != key})
                with self.assertRaises(gate.ListUnavailable):
                    gate.private_terms(environment | {key: str(root / "missing")})
            allow.write_text("\n")
            with self.assertRaises(gate.ListUnavailable):
                gate.private_terms(environment)

    def test_a8_detects_protected_edit_even_after_revert(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            gate.git(root, "init", "--quiet")
            gate.git(root, "config", "user.name", "Test Fixture")
            gate.git(root, "config", "user.email", "fixture@example.org")
            protected = root / "protected.md"
            protected.write_text("baseline\n")
            readme = root / "README.md"
            readme.write_text("baseline\n")
            base = temp_commit(root, "Base")
            baseline = gate.git_paths(root, "ls-tree", "-r", "--name-only", base)
            readme.write_text("permitted\n")
            temp_commit(root, "Allowed change")
            gate.check_paths(gate.changed_paths(root, base), baseline)
            protected.write_text("temporary\n")
            temp_commit(root, "Protected change")
            protected.write_text("baseline\n")
            temp_commit(root, "Restore protected file")
            with self.assertRaisesRegex(ValueError, "A8"):
                gate.check_paths(gate.changed_paths(root, base), baseline)

    def test_g9_history_scans_added_lines_and_new_files(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            gate.git(root, "init", "--quiet")
            gate.git(root, "config", "user.name", "Test Fixture")
            gate.git(root, "config", "user.email", "fixture@example.org")
            path = root / "README.md"
            private = "mock" + "-private"
            path.write_text(private + "\n")
            base = temp_commit(root, "Base")
            path.write_text("clean\n")
            temp_commit(root, "Remove legacy line")
            gate.check_leaks(gate.changed_text(root, base), {private}, set())
            path.write_text("clean\n++ " + private + "\n")
            temp_commit(root, "Add line with literal plus signs")
            path.write_text("clean\n")
            temp_commit(root, "Revert added line")
            with self.assertRaisesRegex(ValueError, "G9"):
                gate.check_leaks(gate.changed_text(root, base), {private}, set())
            clean_base = gate.git(root, "rev-parse", "HEAD").decode().strip()
            (root / "new.md").write_text(private + "\n")
            with self.assertRaisesRegex(ValueError, "G9"):
                gate.check_leaks(gate.changed_text(root, clean_base), {private}, set())

    def test_g9_scans_commit_metadata(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            gate.git(root, "init", "--quiet")
            gate.git(root, "config", "user.name", "Test Fixture")
            gate.git(root, "config", "user.email", "fixture@example.org")
            private = "mock" + "-meta" + "-account"
            base = temp_commit(root, "Base " + private)
            clean = temp_commit(root, "Clean metadata")
            gate.check_leaks(gate.commit_metadata(root, base), {private}, set())
            for key, value in (
                ("author.name", private), ("author.email", f"{private}@example.org"),
                ("committer.name", private), ("committer.email", f"{private}@example.org"),
            ):
                with self.subTest(field=key):
                    gate.git(root, "config", key, value)
                    bad = temp_commit(root, "Clean message")
                    gate.git(root, "config", "--unset", key)
                    with self.assertRaisesRegex(ValueError, "G9"):
                        gate.check_leaks(gate.commit_metadata(root, clean), {private}, set())
                    clean = bad
            for payload in (private, "gh" + "p_" + "Z" * 36, "/" + "ho" + "me/fixture/file"):
                temp_commit(root, "Clean subject\n\nBody\n" + payload)
                later = temp_commit(root, "Clean follow-up")
                with self.assertRaisesRegex(ValueError, "G9"):
                    gate.check_leaks(gate.commit_metadata(root, clean), {private}, set())
                clean = later

    def test_g10_reconciles_attachment_both_ways(self):
        ref, cand = "SNU-C001", "a-001"
        link = episode(cand)
        existing = material(ref, [link])
        attached = ingest.export_record(cand, "SNU", "컴퓨터과학", "attached_existing",
                                        "attached_existing", "2026-1", [link], [], ref)
        materials_status = ingest.export_record(ref, "SNU", "컴퓨터과학", "public_video",
                                                None, "2026-1", [link], [])
        export = {"manifest_sha256": ingest.MANIFEST, "records": [materials_status, attached]}
        candidates, dispositions = {cand: {"school": "SNU"}}, {ref: {"video_urls": []}}
        evidence = ingest.Evidence({}, {}, {}, {}, {}, {})
        gate.check_reconciliation([existing], [], export, candidates, dispositions, evidence)

        incorrect = export | {"records": [materials_status, attached | {"destination_id": ref + "0"}]}
        with self.assertRaisesRegex(ValueError, "G10"):
            gate.check_reconciliation([existing], [], incorrect, candidates, dispositions, evidence)
        with self.assertRaisesRegex(ValueError, "G10"):
            gate.check_reconciliation([material(ref)], [], export, candidates, dispositions, evidence)
        unlisted = export | {"records": [materials_status, attached | {"reason": "bad" + "_reason"}]}
        with self.assertRaisesRegex(ValueError, "G10"):
            gate.check_reconciliation([existing], [], unlisted, candidates, dispositions, evidence)

    def test_g11_requires_exact_evidence_for_data_and_views(self):
        ref = "SNU-C001"
        link = episode(ref)
        url = link["url"]
        playback = {url: {"id": ref}}
        evidence = ingest.Evidence({}, {}, playback, {}, {url: chain(url)}, {})
        row = material(ref, [link])
        views = {"catalog/videos.md": f"[회차]({url})"}
        urls = list(gate.enumerate_published_urls([row], [], views, {}, {}))
        gate.check_g11(urls, [row], [], evidence, {})
        unverified_url = "https://www.youtube.com/watch?v=" + "Q" * 11
        extra = gate.PublishedURL(unverified_url, "catalog/videos.md", chain_required=True)
        for extra_url in (extra, gate.PublishedURL(url + "&t=1", extra.file, chain_required=True)):
            with self.assertRaisesRegex(ValueError, "G11"):
                gate.check_g11([*urls, extra_url], [row], [], evidence, {})
        evidence.playback.clear()
        with self.assertRaisesRegex(ValueError, "G11"):
            gate.check_g11(urls, [row], [], evidence, {})

    def test_g2_release_traced_movement_and_removal_ledger(self):
        source, primary, school = ("catalog/materials-only.md", "catalog/videos.md", "catalog/videos/snu.md")
        ref = "SNU-C001"
        url = "https://example.org/lecture"
        anchor = ref.lower()
        entry = f'<a id="{anchor}"></a>[강의]({url})'
        before = {source: entry, primary: "", school: ""}
        moved = {source: "", primary: entry, school: entry}
        gate.check_removals(before, moved, set(), {ref})
        for wrong in (moved, moved | {school: ""}, moved | {primary: entry.replace(anchor, "snu-c002")}):
            with self.subTest(wrong=wrong), self.assertRaisesRegex(ValueError, "G2"):
                gate.check_removals(before, wrong, set(), {"SNU-C009"} if wrong == moved else {ref})
        removed = dict.fromkeys(before, "")
        ledger = {(source, url), (source, anchor)}
        gate.check_removals(before, removed, ledger)
        with self.assertRaisesRegex(ValueError, "without a removal entry"):
            gate.check_removals(before, removed, set(), {ref})
        with self.assertRaisesRegex(ValueError, "retained or unmatched"):
            gate.check_removals(before, before, ledger)

    def test_g8_batch2_scope_and_exact_exemptions(self):
        url = closed_service_url()
        with TemporaryDirectory() as temp:
            root = Path(temp)
            issue = ".github/ISSUE_TEMPLATE/runtime.yml"
            code = "tools/runtime.py"
            unchanged = "reference/runtime-baseline.md"
            for path in (issue, code, unchanged, ingest.SUMMARY_B2, ingest.REGISTRY):
                (root / path).parent.mkdir(exist_ok=True, parents=True)
                (root / path).write_text(url if path in (code, unchanged) else "")
            (root / ingest.SUMMARY_B2).write_text(gate.NOTICE_URL)
            clean = {"records": [{"urls": [url]}]}

            def scan(export):
                prose = dict(gate.scan_prose(root, {issue, code}))
                gate.check_g8(gate.enumerate_published_urls([], [], {}, prose, {}, export), {})

            scan(clean)
            with self.assertRaisesRegex(ValueError, "G8"):
                scan({"records": [{"course": url}]})
            for path in (issue, ingest.REGISTRY):
                (root / path).write_text(url)
                with self.assertRaisesRegex(ValueError, "G8"):
                    scan(clean)
                (root / path).write_text("")
            (root / ingest.SUMMARY_B2).write_text((gate.NOTICE_URL + "\n") * 2)
            with self.assertRaisesRegex(ValueError, "repeated KOCW notice"):
                scan(clean)

    def test_g10_effective_reconciliation_checks_retirement_overrides(self):
        ref, attached = "SNU-C001", "b2-fixture"
        original = ingest.export_record(ref, "SNU", "컴퓨터과학", "not_checked",
                                        "held_crosscheck_unknown", "unknown", [], [])
        link = episode(attached)
        current = material(ref, [link])
        current["lecture_video"]["reason"] = "admitted"
        receipt = ingest.export_record(attached, "SNU", "컴퓨터과학", "attached_existing",
                                       "attached_existing", "2026-1", [link], [], ref)
        receipt["effective_disposition"] = current["lecture_video"]
        retired = ingest.RETIREMENT
        former = ingest.export_record(retired["source_ref"], "HANYANG", "과목", "admitted_new",
                                      "admitted", "2015-summer", [], [], retired["id"])
        override = {"ref": former["ref"], "retired_id": retired["id"], "outcome": retired["reason"]}
        historical = {"manifest_sha256": ingest.MANIFEST, "records": [original, former]}
        batch2 = {"manifest_sha256": ingest.MANIFEST_B2, "records": [receipt], "overrides": [override]}

        def reconcile(document):
            return gate.effective_reconciliation(
                [current], [], historical, document, {former["ref"]: {"school": "HANYANG"}},
                {attached: {"school": "SNU"}}, {ref: {"video_urls": []}},
                ingest.Evidence({}, {}, {}, {}, {}, {}), {"retired": [retired]},
            )

        self.assertEqual(reconcile(batch2), ({ref: current["lecture_video"]}, {retired["id"]}))
        for bad in ([], [override, override], [override | {"retired_id": "HANYANG-V004"}],
                    [override | {"ref": "missing"}], [override | {"outcome": "excluded_mooc"}]):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "G10"):
                reconcile(batch2 | {"overrides": bad})

    def test_registry_rejects_modified_history_and_reuse(self):
        expected = ingest.release_registry(ingest.ROOT)
        candidate = {"ref": "b2-fixture", "school": "HANYANG", "outcome": "admitted_new"}
        export = {"records": [candidate]}
        video = {"source_ref": candidate["ref"], "id": "HANYANG-V014"}
        gate.check_registry(expected, expected, [video], export)
        changed = expected | {"highest_issued": expected["highest_issued"] | {"HANYANG": 12}}
        with self.assertRaisesRegex(ValueError, "differs from"):
            gate.check_registry(changed, expected, [video], export)
        with self.assertRaisesRegex(ValueError, "assignment mismatch"):
            gate.check_registry(expected, expected, [video | {"id": "HANYANG-V003"}], export)

    def test_g12_release_attachments_and_precise_ledger(self):
        ref = "SNU-C001"
        old_link, new_link = episode(ref), episode("b2-example", "https://www.youtube.com/watch?v=" + "Q" * 11)
        prior = material(ref, [old_link], status="not_checked")
        before = prior["lecture_video"] | {"reason": "held_crosscheck_unknown", "note": "미확인",
                                          "instructor": None, "recording_term": "unknown"}
        after = before | {"status": "public_video", "links": [old_link, new_link], "reason": "admitted",
                          "recording_term": "2026-2", "instructor": "다른 강의자", "note": "확인",
                          "offering_key": ["SNU", "컴퓨터과학", "2026-2", "다른강의자"]}
        original, current = prior | {"lecture_video": before}, prior | {"lecture_video": after}
        retired = {"id": "HANYANG-V003"}
        kept = {"id": "KOREA-V037", "department": "기존 학과"}
        renamed = kept | {"department": "수정 학과"}
        changes = [{"id": kept["id"], "field": "department", "before": kept["department"],
                    "after": renamed["department"], "reason": "독립 검토"}]
        trace = {ref: after}

        def verify(updated=current, traced=trace, remaining=(renamed,), ledger=changes, old=original):
            gate.check_release_stability([old], [retired, kept], [updated], list(remaining),
                                         traced, {retired["id"]}, ledger)

        verify()
        with self.assertRaisesRegex(ValueError, "unlisted release change"):
            verify(traced={})
        changed_links = after | {"links": [old_link | {"label": "수정"}, new_link]}
        with self.assertRaisesRegex(ValueError, "changed a released link"):
            verify(current | {"lecture_video": changed_links}, {ref: changed_links})
        with self.assertRaisesRegex(ValueError, "differs from effective disposition"):
            verify(current | {"lecture_video": after | {"instructor": "근거와 다른 강의자"}})
        with self.assertRaisesRegex(ValueError, "released video IDs"):
            verify(remaining=())
        held = original | {"lecture_video": before | {"status": "held"}}
        with self.assertRaisesRegex(ValueError, "release change.*status"):
            verify(old=held)
        verify(old=held, ledger=[*changes, {"id": ref, "field": "lecture_video.status",
                                           "before": "held", "after": "public_video", "reason": "검토"}])

    def test_g13_contact_patterns_and_current_tree(self):
        example = "editor" + "@" + "example.org"
        email = "editor" + "@" + "fixture.invalid"
        landline = "02" + "-123" + "-4567"
        mobile = "010" + ".1234" + ".5678"
        international = "+82" + " 2" + " 1234" + " 5678"
        gate.check_contacts([example, f"https://example.org/{mobile}", "12345678901234567890", "2026-12-07",
                             "100" + landline, mobile + "123"])
        for contact in (email, landline, mobile, international):
            with self.subTest(contact=contact), self.assertRaisesRegex(ValueError, "G13"):
                gate.check_contacts([contact])
        paths = gate.git_paths(ingest.ROOT, "ls-files") | gate.untracked(ingest.ROOT)
        lines = (line for file in paths if gate.content_path(file) and (ingest.ROOT / file).is_file()
                 for line in (ingest.ROOT / file).read_text().splitlines())
        gate.check_contacts(lines)


class PublicationCliTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name) / "publication"
        gate.git(Path(temp.name), "clone", "--quiet", "--local", "--no-hardlinks", "--no-tags",
                 str(ingest.ROOT), str(cls.root))
        for role in ("author", "committer"):
            gate.git(cls.root, "config", f"{role}.name", "Publication Test")
            gate.git(cls.root, "config", f"{role}.email", "publication-test@example.org")
        paths = gate.git_paths(ingest.ROOT, "diff", "--no-renames", "--name-only", "HEAD")
        paths |= gate.untracked(ingest.ROOT)
        for relative in sorted(paths):
            if "__pycache__" in Path(relative).parts:
                continue
            source, target = ingest.ROOT / relative, cls.root / relative
            if source.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                copy2(source, target, follow_symlinks=False)
            else:
                target.unlink()
        # Match the driver's single-commit handoff without using the round-one commit's metadata.
        temp_commit(cls.root, "Publication snapshot", parent=ingest.BASE)

    def setUp(self):
        self.environment = os.environ.copy()
        self.environment["OCW_INBOX"] = str(INBOX)

    def command(self, script, *options):
        return subprocess.run(["python3", f"tools/{script}.py", *options], cwd=self.root,
                              env=self.environment, capture_output=True, text=True)

    def publication(self):
        return self.command("check_publication", "--base", ingest.BASE)

    def append_line(self, relative, line):
        path = self.root / relative
        self.addCleanup(path.write_bytes, path.read_bytes())
        with path.open("a") as stream:
            stream.write(f"\n{line}\n")

    def assert_gate_failure(self, result, marker):
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(marker, result.stderr)

    def test_cli_clean_snapshot(self):
        result = self.publication()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_cli_g8_rejects_kocw_in_readme(self):
        self.append_line("README.md", closed_service_url())
        self.assert_gate_failure(self.publication(), "G8")

    def test_cli_g9_rejects_private_addition(self):
        private = "mock" + "-publication" + "-account"
        with TemporaryDirectory() as temp:
            deny = Path(temp) / "deny"
            deny.write_text(private + "\n")
            self.environment["OCW_PRIVATE_DENYLIST"] = str(deny)
            self.append_line("README.md", private)
            self.assert_gate_failure(self.publication(), "G9")

    def test_cli_a8_rejects_protected_edit(self):
        self.append_line(".gitattributes", "# 테스트")
        self.assert_gate_failure(self.publication(), "A8")

    def test_cli_g14_requires_complete_relabel(self):
        result = self.publication()
        self.assertEqual(result.returncode, 0, result.stderr)
        path = self.root / "catalog/study.md"
        clean = path.read_bytes()
        missing = clean.replace("[강의자료만 있는 항목]".encode(), "[강의만 있는 항목]".encode(), 1)
        self.assertNotEqual(missing, clean)
        self.addCleanup(path.write_bytes, clean)
        path.write_bytes(missing)
        self.assert_gate_failure(self.publication(), "G14: worktree differs")

    def test_cli_g14_rejects_uncommitted_extra_word_in_both_modes(self):
        clean_head = gate.git(self.root, "rev-parse", "HEAD").decode().strip()
        self.addCleanup(gate.git, self.root, "update-ref", "HEAD", clean_head)
        temp_commit(self.root, "Publication relabel snapshot", parent=ingest.RELEASE)
        modes = ((), ("--release", ingest.RELEASE))

        for mode in modes:
            result = self.command("check_publication", "--base", ingest.BASE, *mode)
            self.assertEqual(result.returncode, 0, result.stderr)

        path = self.root / "catalog/both.md"
        clean = path.read_bytes()
        modified = clean.replace("자료 분류입니다.".encode(), "자료 분류 기준입니다.".encode(), 1)
        self.assertNotEqual(modified, clean)
        self.addCleanup(path.write_bytes, clean)
        path.write_bytes(modified)
        for mode in modes:
            with self.subTest(mode=mode):
                result = self.command("check_publication", "--base", ingest.BASE, *mode)
                self.assert_gate_failure(result, "G14: worktree differs")

    def test_cli_a8_rejects_unlisted_catalog_edit(self):
        self.append_line("catalog/assignments.md", "검증용 문장")
        self.assert_gate_failure(self.publication(), "A8")

    def test_cli_g14_rejects_legacy_label_outside_allowlist(self):
        self.append_line("CONTRIBUTING.md", gate.LEGACY_BOTH_LABEL)
        self.assert_gate_failure(self.publication(), "G14: legacy label outside the allowlist")

    def test_cli_g11_rejects_episode_without_playback_evidence(self):
        _, _, _, evidence, _ = ingest.load_inputs(INBOX, self.root, ingest.BASE)
        # Give G8 a complete chain so this control reaches G11.
        url = next(url for url in sorted(evidence.chains) if
                   (ingest.youtube_identity(url) or ("",))[0] == "video"
                   and evidence.live(url) and not evidence.played(url))
        path = self.root / "data/videos/korea.json"
        self.addCleanup(path.write_bytes, path.read_bytes())
        rows = json.loads(path.read_bytes())
        row = rows[0]
        row["episodes"].append(episode(row["source_ref"], url))
        path.write_text(ingest.json_text(rows))
        for relative in sorted(gate.NEW_PATHS):
            if relative == "catalog/videos.md" or relative.startswith("catalog/videos/"):
                view = self.root / relative
                self.addCleanup(view.write_bytes, view.read_bytes())
        result = self.command("build_video_catalog")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_gate_failure(self.publication(), "G11")

    def test_cli_missing_denylist_exits_two(self):
        self.environment.pop("OCW_PRIVATE_DENYLIST", None)
        result = self.publication()
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("G9", result.stderr)

    def test_cli_build_check_rejects_drift(self):
        self.append_line("catalog/videos.md", "보기 변경")
        self.assert_gate_failure(self.command("build_video_catalog", "--check"), "G7")

    def test_cli_g9_rejects_commit_message_without_file_changes(self):
        self.assertEqual(self.publication().returncode, 0)
        clean = gate.git(self.root, "rev-parse", "HEAD").decode().strip()
        self.addCleanup(gate.git, self.root, "update-ref", "HEAD", clean)
        temp_commit(self.root, "Test metadata\n\n" + "gh" + "p_" + "Q" * 36)
        self.assert_gate_failure(self.publication(), "G9")

    def test_cli_release_and_contact_scope(self):
        clean = gate.git(self.root, "rev-parse", "HEAD").decode().strip()
        self.addCleanup(gate.git, self.root, "update-ref", "HEAD", clean)
        temp_commit(self.root, "Publication release snapshot", parent=ingest.RELEASE)
        options = ("--base", ingest.BASE, "--release", ingest.RELEASE, "--inbox-b2", str(INBOX_B2))
        result = self.command("check_publication", *options)
        self.assertEqual(result.returncode, 0, result.stderr)
        email = "contact" + "@" + "fixture.invalid"
        self.append_line("tools/build_video_catalog.py", f"# {email}")
        excluded = self.command("check_publication", *options)
        self.assertEqual(excluded.returncode, 0, excluded.stderr)
        self.append_line("README.md", email)
        self.assert_gate_failure(self.command("check_publication", *options), "G13")


if __name__ == "__main__":
    unittest.main()
