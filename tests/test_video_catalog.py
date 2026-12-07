"""Acceptance, evidence replay, and generated catalog controls."""

from collections import defaultdict
from copy import deepcopy
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import build_video_catalog as build
import check_publication as gate
import ingest_video_research as ingest


ROOT = ingest.ROOT
INBOX = ingest.inbox_from_env().resolve()
INBOX_B2 = ingest.inbox_b2_from_env().resolve()


def episode(ref, url=None):
    return ingest.record_link(
        url or "https://www.youtube.com/watch?v=" + "A" * 11,
        "확인 회차", "2026-1", "playback_verified", ref,
    )


def material(ref, links=(), status="public_video"):
    return {
        "id": ref, "school": "SNU", "term": "2026 봄", "course": "컴퓨터과학",
        "department": "컴퓨터공학", "classification_label": "강의자료만",
        "lecture_video": {"status": status, "links": list(links), "reason": None, "note": "",
                          "recording_term": "2026-1", "instructor": "강의자",
                          "offering_key": ["SNU", "컴퓨터과학", "2026-1", "강의자"]},
    }


class VideoCatalogTests(unittest.TestCase):
    def test_affirmative_acceptance(self):
        check = dict(verdict="accept", school_ok=True, regular_course_ok=True, access_ok=True)
        self.assertIsNone(ingest.eligibility_reason("youtube", False, "no_login", check, False, False))
        self.assertIsNone(ingest.eligibility_reason("university_host", False, "no_login", {}, True, False))
        cases = [
            (("kocw_only", False, "no_login", check, True, False), "excluded_kocw_only"),
            (("youtube", True, "no_login", check, True, False), "excluded_mooc"),
            (("youtube", False, "free_signup", check, True, False), "excluded_login_or_hidden"),
            (("youtube", False, "no_login", {}, False, False), "held_crosscheck_unknown"),
            (("unknown", False, "no_login", check, True, False), "held_host_unverified"),
            (("youtube", False, "no_login", check | {"regular_course_ok": "unknown"}, True, False),
             "excluded_crosscheck_reject"),
        ]
        for args, reason in cases:
            with self.subTest(reason=reason):
                self.assertEqual(ingest.eligibility_reason(*args), reason)

    def test_canonical_exact_urls(self):
        episode_id = "m" * 11
        playlist_id = "PL" + "n" * 20
        url = f"https://youtu.be/{episode_id}?list={playlist_id}&t=10#fragment"
        self.assertEqual(ingest.canonical_urls(url), [
            f"https://www.youtube.com/watch?v={episode_id}",
            f"https://www.youtube.com/playlist?list={playlist_id}",
        ])
        university = "https://k-class.korea.ac.kr/local/ubonline/open_view.php"
        self.assertEqual(ingest.canonical_urls(university + "?utm=1&id=3#video"),
                         [university + "?id=3"])
        self.assertEqual(ingest.canonical_urls(university + "?id=3&" + "sig" + "nature=example"), [])
        raw = {"university_course_evidence": ""}
        self.assertTrue(ingest.university_listing(raw, [university + "?id=3"]))
        self.assertFalse(ingest.university_listing(raw, [university + "?id="]))
        self.assertFalse(ingest.university_listing(raw, [
            "https://k-class.korea.ac.kr/mod/vod/embeded.php?uuid=3",
            "https://ocw.sogang.ac.kr/gmedia-video-sogang?cid=3",
        ]))
        self.assertTrue(ingest.university_listing(raw, [
            "https://ocw.sogang.ac.kr/courses/home?pageType=LECTURE&cate_03=3",
        ]))

    def test_mooc_ownership_from_frozen_fields(self):
        ref = "a-001"
        url = episode(ref)["url"]
        raw = {
            "school": "KOREA", "course": "과목 표본", "term": "2026-1",
            "course_url": url, "playlist_url": None, "sample_episode_urls": [],
            "platform": "YouTube", "access": "no_login", "university_course_evidence": "", "notes": "",
            "instructor": "강의자", "department": "물리학", "match": {"ids": [], "state": "new"},
        }
        check = dict(verdict="accept", school_ok=True, regular_course_ok=True, access_ok=True)
        resolution = {"class": "youtube", "host": "youtube.com", "channel": "대학 과목 영상"}
        chain = {"canonical_url": url, "redirect_chain": [{"url": url, "status": 200}],
                 "terminal_status": 200}
        proof = {"id": ref, "last": {"title": "과목 표본"}}
        evidence = ingest.Evidence({ref: check}, {ref: resolution}, {url: proof}, {ref: []},
                                   {url: chain}, {})
        record, outcome = ingest.candidate_record(ref, raw, evidence, set(), {})
        self.assertIsNotNone(record)
        self.assertEqual(outcome["outcome"], "admitted_new")
        for source, field, value in (
            (resolution, "channel", "고려대학교K-MOOC 과목 영상"),
            (resolution, "host", "youtube.com (channel: KMOOC)"),
            (resolution, "evidence", "YouTube channel owned by KOOC"),
            (check, "note", "K-MOOC channel produced the course"),
            (raw, "platform", "KMOOC"),
            (raw, "course_url", "https://kooc.kaist.ac.kr/course/example"),
        ):
            with self.subTest(field=field):
                original = source.get(field)
                source[field] = value
                record, outcome = ingest.candidate_record(ref, raw, evidence, set(), {})
                self.assertIsNone(record)
                self.assertEqual((outcome["outcome"], outcome["reason"]), ("excluded", "excluded_mooc"))
                if original is None:
                    del source[field]
                else:
                    source[field] = original
        self.assertFalse(ingest.mooc(raw, resolution, check | {"note": "SNUON, not K-MOOC"}))
        self.assertEqual(ingest.platform_for("https://kooc.kaist.ac.kr"), "kooc")

    def test_sample_error_boundary(self):
        refs = [f"a-{number:03d}" for number in range(20)]
        draw = {"seed": 20261207, "draws": {"snu": refs}}
        schools = dict.fromkeys(refs, "SNU")
        checks = {ref: {"verdict": "accept_with_fix"} for ref in refs}
        for ref, verdict in zip(refs, ("reject", "unknown", "reject")):
            checks[ref]["verdict"] = verdict
        self.assertEqual(ingest.sample_failures(draw, checks, schools), set())
        checks[refs[3]]["verdict"] = "unknown"
        self.assertEqual(ingest.sample_failures(draw, checks, schools), {"SNU"})
        draw["draws"]["snu"].append(refs[0])
        with self.assertRaisesRegex(ValueError, "Invalid sample"):
            ingest.sample_failures(draw, checks, schools)

    def test_tier_and_readme_accounting(self):
        for title, field in (
            ("화학과 강화학습", "컴퓨터·인공지능"),
            ("JAVA기초", "컴퓨터·인공지능"),
            ("자바 입문", "컴퓨터·인공지능"),
            ("java", "컴퓨터·인공지능"),
            ("공학교육", "인문·사회·교육"),
        ):
            with self.subTest(title=title):
                self.assertEqual(build.field_for({"course": title}), field)
        one, two = "SNU-C001", "SNU-C002"
        public = material(one, [episode(one)])
        held = material(two, [episode(two, "https://www.youtube.com/watch?v=" + "B" * 11)],
                        status="held")
        catalog = [public, held]
        views = build.generate(catalog, [])
        readme = build.README_MARKER + build.readme_counts(catalog, []) + build.README_MARKER
        gate.check_counts(readme, catalog, [], views)
        self.assertNotIn("▶", views["catalog/materials-only.md"])
        self.assertNotIn("🔗", views["catalog/materials-only.md"])
        self.assertIn("강의자료만", views["catalog/materials-only.md"])
        self.assertIn("▶", views["catalog/videos.md"])
        missing = views | {"catalog/materials-only.md": ""}
        with self.assertRaisesRegex(ValueError, "G4"):
            gate.check_counts(readme, catalog, [], missing)
        with self.assertRaisesRegex(ValueError, "G4"):
            gate.check_counts(readme.replace("| 1 | 1 |", "| 0 | 2 |"), catalog, [], views)
        public["lecture_video"]["links"][0]["relation"] = "other_course_reuse"
        with self.assertRaisesRegex(ValueError, "G4"):
            build.generate(catalog, [])

    def test_identity_duplicates_and_reuse(self):
        one, two = "SNU-C001", "SNU-C002"
        public = material(one, [episode(one)])
        held = material(two, [episode(two)], status="held")
        both = [public, held]
        with self.assertRaisesRegex(ValueError, "G5"):
            build.generate(both, [])
        held["lecture_video"]["links"][0]["relation"] = "other_course_reuse"
        for item in both:
            item["lecture_video"]["links"][0]["shared_reason"] = "다른 수업에서 재사용"
        build.generate(both, [])
        duplicate = deepcopy(public)
        duplicate["id"] = two
        duplicate["lecture_video"]["links"][0]["url"] += "a"
        with self.assertRaisesRegex(ValueError, "G5"):
            build.generate([public, duplicate], [])

    def test_generated_drift(self):
        outputs = build.generate([], [])
        with TemporaryDirectory() as temp:
            root = Path(temp)
            for filename, contents in outputs.items():
                path = root / filename
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(contents)
            build.check_views(root, outputs)
            (root / "catalog/videos.md").write_text("다른 목록\n")
            with self.assertRaisesRegex(ValueError, "G7"):
                build.check_views(root, outputs)

    def test_frozen_replay(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            outputs = ingest.ingest(INBOX, output=root)
            summary = (ROOT / ingest.SUMMARY).read_text()
            gate.check_replay(root, outputs, ingest.MANIFEST, summary)
            gate.check_replay(ROOT, outputs, ingest.MANIFEST, summary)
            with self.assertRaisesRegex(ValueError, "G6"):
                gate.check_replay(root, outputs, ingest.MANIFEST, "")
            path = root / ingest.EXPORT
            path.write_bytes(path.read_bytes() + b" ")
            with self.assertRaisesRegex(ValueError, "G6"):
                gate.check_replay(root, outputs, ingest.MANIFEST, summary)

    def test_manifest_rejects_changed_input(self):
        self.assertEqual(ingest.verified_manifest(INBOX), ingest.MANIFEST)
        with TemporaryDirectory() as temp:
            directory = Path(temp)
            for path in INBOX.iterdir():
                if path.name in ingest.INPUTS or path.name == "inputs.sha256":
                    (directory / path.name).write_bytes(path.read_bytes())
            changed = directory / "redraw.json"
            changed.write_bytes(changed.read_bytes() + b" ")
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                ingest.verified_manifest(directory)

    def test_frozen_recording_facts(self):
        materials, videos = build.load_catalog(ROOT)
        primary, secondary = build.partition(materials, videos)
        build.check_identity(primary, secondary)
        by_id = {row["id"]: row["lecture_video"] for row in materials}
        by_source = {row["source_ref"]: row for row in videos}
        export = json.loads((ROOT / ingest.EXPORT).read_text())["records"]
        outcomes = {row["ref"]: row for row in export}
        for ref, reason in (("b-064", "excluded_not_regular_course"),
                            ("b-065", "held_identity_ambiguous"), ("a-093", "excluded_mooc")):
            self.assertNotIn(ref, by_source)
            self.assertEqual(outcomes[ref]["reason"], reason)
        self.assertEqual(outcomes["b-065"]["recording_term"], "unknown")
        self.assertNotIn("EE847", outcomes["b-065"]["course"])
        self.assertNotIn("b-007", by_source)
        self.assertNotIn("HANYANG-V003", {row["id"] for row in videos})
        self.assertEqual(outcomes["b-007"]["destination_id"], "HANYANG-V003")
        batch2 = json.loads((ROOT / ingest.EXPORT_B2).read_bytes())
        self.assertIn({"ref": "b-007", "retired_id": "HANYANG-V003",
                       "outcome": "excluded_owner_decision"}, batch2["overrides"])
        self.assertIn("21-1", by_source["b-167"]["notes"])
        self.assertIn("2021-2", by_source["b-167"]["notes"])
        self.assertIn("채널 이름이 바뀌었습니다", by_source["a-118"]["notes"])
        self.assertEqual(by_source["a-118"]["school"], "KOREA")
        released_sejong = json.loads(ingest.git_show(ROOT, ingest.RELEASE, "data/sejong.json"))
        historical_sj016 = next(row["lecture_video"] for row in released_sejong if row["id"] == "SEJONG-SJ016")
        self.assertEqual({link["label"] for link in historical_sj016["links"]
                          if link["evidence_level"] == "chain_ok"},
                         {"창의SW융합노마드 (2021)", "난생처음 인공지능 (2021)"})
        self.assertEqual({link["label"] for link in by_id["SEJONG-SJ016"]["links"]
                          if link["evidence_level"] == "chain_ok"},
                         {"창의융합노마드 (2021-2) — 과목소개 + 모듈A 난생처음 인공지능 입문"})
        self.assertEqual(by_id["SEJONG-SJ016"]["recording_term"], "2021-2")
        self.assertEqual(by_source["a-118"]["department"], "산업경영공학과 (일반대학원)")
        for row in materials:
            if row["provider"] in {"학생 공개 보관본", "학생 구현", "SNU Intelligent Motion Lab"}:
                self.assertIsNone(row["lecture_video"]["instructor"])
        self.assertIn("POSTECH-P015", by_source["b-164"]["related_ids"])
        self.assertEqual(by_source["b-165"]["term"], "2022-2")
        self.assertEqual(by_id["POSTECH-P015"]["recording_term"], "2020-2")
        self.assertEqual(by_id["SNU-C094"]["recording_term"], "2021-2")
        self.assertEqual(by_id["KAIST-K029"]["recording_term"], "mixed")
        self.assertTrue(by_id["YONSEI-Y002"]["links"][0]["format_note"])
        self.assertEqual(by_id["SEJONG-SJ009"]["links"][0]["relation"], "other_course_reuse")
        self.assertEqual(outcomes["a-121"]["recording_term"], "2020-1")
        self.assertEqual(by_source["a-121"]["school"], "KOREA")
        self.assertIsNone(by_source["a-121"]["playlist_url"])
        self.assertEqual(outcomes["c-131"]["reason"], "held_school_sample_gate")
        self.assertEqual(outcomes["b-174"]["reason"], "excluded_mooc")
        for number in (8, 9, 10, 11):
            self.assertEqual(by_id[f"POSTECH-P{number:03d}"]["reason"], "held_host_unverified")

    def test_batch2_independent_replays_and_manifest(self):
        with TemporaryDirectory() as temp:
            directory = Path(temp)
            left, right = directory / "left", directory / "right"
            outputs = ingest.ingest(INBOX, output=left, inbox_b2=INBOX_B2)
            ingest.ingest(INBOX, output=right, inbox_b2=INBOX_B2)
            for relative in outputs:
                self.assertEqual((left / relative).read_bytes(), (right / relative).read_bytes())
            self.assertEqual((left / ingest.EXPORT).read_bytes(),
                             ingest.git_show(ROOT, ingest.RELEASE, ingest.EXPORT))
            with self.assertRaisesRegex(ValueError, "OCW_INBOX_B2"):
                ingest.ingest(INBOX, inbox_b2=directory / "missing")
            for path in INBOX_B2.iterdir():
                if path.name in ingest.INPUTS_B2 or path.name == "inputs.sha256":
                    (directory / path.name).write_bytes(path.read_bytes())
            sample = directory / "sample.json"
            sample.write_bytes(sample.read_bytes() + b" ")
            with self.assertRaisesRegex(ValueError, "checksum mismatch: sample.json"):
                ingest.ingest(INBOX, inbox_b2=directory)

    def test_batch2_acceptance_and_fixed_episode_scope(self):
        outputs = ingest.ingest(INBOX, inbox_b2=INBOX_B2)
        rows = {row["ref"]: row for row in json.loads(outputs[ingest.EXPORT_B2])["records"]}
        _, candidates, evidence, _ = ingest.load_batch2(INBOX_B2)
        first_kocw = min(ref for ref, row in evidence.resolutions.items() if row["class"] == "kocw_only")
        for ref, reason in {
            first_kocw: "excluded_kocw_only",
            "b2b-010": "held_playback_unconfirmed",
            "b2b-169": "held_host_unverified",
            "b2b-304": "held_school_sample_gate",
            "b2b-315": "excluded_crosscheck_reject",
            "b2c-003": "held_crosscheck_unknown",
            "b2c-014": "held_identity_ambiguous",
            "b2c-016": "held_identity_ambiguous",
            "b2c-027": "excluded_not_regular_course",
        }.items():
            with self.subTest(ref=ref):
                self.assertEqual(rows[ref]["reason"], reason)
        published = {row["source_ref"]: row for path, payload in outputs.items()
                     if path.startswith("data/videos/") for row in json.loads(payload)}
        for ref in published.keys() & candidates.keys():
            for link in published[ref]["episodes"]:
                if link["host"] == "youtube":
                    self.assertEqual(evidence.scoped_playback[ref, link["url"]]["result"], "played")
        self.assertNotIn("TTVuUIhdn_g", str(published["b2b-305"]["episodes"]))
        self.assertIsNone(published["b2b-334"]["playlist_url"])
        self.assertEqual(published["b2a-005"]["course_url"], ingest.SOCIAL_PSYCHOLOGY_PAGE)
        self.assertEqual(published["b2a-032"]["term"], "2013-2")
        self.assertEqual(published["b2b-198"]["term"], "2010-winter")
        self.assertEqual(published["b2c-023"]["term"], "2017-summer")
        for ref in ("b2b-262", "b2b-291", "b2c-025", "b2c-043"):
            self.assertEqual(published[ref]["host"], "university_host")
            self.assertTrue(all(link["evidence_level"] == "media_reachable" for link in published[ref]["episodes"]))

    def test_e8_admits_null_instructor_and_renders_both_views(self):
        ref, no_playlist = "b2b-039", "b2c-025"
        _, candidates, evidence, failures = ingest.load_batch2(INBOX_B2)
        cards = {ref: candidates[ref], no_playlist: candidates[no_playlist] | {"instructor": None}}
        videos = defaultdict(list)
        rows = ingest.admit_batch2({}, videos, cards, evidence, failures, ingest.release_registry(ROOT))
        self.assertEqual([row["outcome"] for row in rows], ["admitted_new", "admitted_new"])
        [playlist_record], [page_record] = videos["HANYANG"], videos["SOGANG"]
        self.assertIsNone(page_record["playlist_url"])
        playlist_id = ingest.youtube_identity(playlist_record["playlist_url"])[1]
        for record, locator in ((playlist_record, playlist_id), (page_record, page_record["course_url"])):
            with self.subTest(ref=record["source_ref"]):
                self.assertIsNone(record["instructor"])
                self.assertEqual(record["offering_key"], [record["school"], ingest.title_key(record["course"]),
                                                         record["term"], locator])
        views = build.generate([], [playlist_record, page_record])
        self.assertEqual(views["catalog/videos.md"].count("강의자 미상"), 2)
        for school in ("hanyang", "sogang"):
            self.assertEqual(views[f"catalog/videos/{school}.md"].count("강의자 미상"), 1)

    def test_e8_holds_same_school_course_and_term(self):
        ref, other = "b2b-039", "b2b-183"
        _, candidates, evidence, failures = ingest.load_batch2(INBOX_B2)
        raw = candidates[ref]
        another = candidates[other] | {"course": raw["course"] + "!", "instructor": "강의자"}
        another["term"] = raw["term"]
        evidence.checks[other] = evidence.checks.get(other, {}) | {
            "verdict": "accept", "school_ok": True, "regular_course_ok": True, "access_ok": True,
            "term": raw["term"], "evidence_urls": [],
        }
        current, _ = ingest.candidate_record(other, another, evidence, failures, {})
        item = material("HANYANG-H001", status="held") | {
            "school": "HANYANG", "course": another["course"], "year": current["year"],
            "semester": current["semester"], "provider": "강의자",
        }
        item["lecture_video"]["recording_term"] = "unknown"
        registry = ingest.release_registry(ROOT)
        for source, items, released, batch2 in (
            ("existing item", {item["id"]: item}, [], {}),
            ("released video", {}, [{"id": "HANYANG-V001", **current}], {}),
            ("later named candidate", {}, [], {other: another}),
        ):
            with self.subTest(source=source):
                videos = defaultdict(list, HANYANG=released)
                rows = ingest.admit_batch2(items, videos, {ref: raw, **batch2}, evidence, failures, registry)
                self.assertEqual(rows[0]["reason"], "held_identity_ambiguous")
                self.assertIsNone(rows[0]["destination_id"])
                if batch2:
                    self.assertEqual(rows[1]["outcome"], "admitted_new")

        evidence.checks[other]["term"] = candidates[other]["term"]
        videos = defaultdict(list)
        rows = ingest.admit_batch2({}, videos, {ref: raw, other: another}, evidence, failures, registry)
        self.assertEqual([row["outcome"] for row in rows], ["admitted_new", "admitted_new"])

    def test_e8_holds_shared_video_or_playlist(self):
        ref, other = "b2b-039", "b2b-183"
        _, candidates, evidence, failures = ingest.load_batch2(INBOX_B2)
        record, _ = ingest.candidate_record(ref, candidates[ref], evidence, failures, {})
        released, _ = ingest.candidate_record(other, candidates[other] | {"instructor": "강의자"},
                                              evidence, failures, {})
        registry = ingest.release_registry(ROOT)
        for overlap in ({"episodes": record["episodes"][:1]}, {"playlist_url": record["playlist_url"]}):
            with self.subTest(overlap=tuple(overlap)):
                existing = released | overlap | {"id": "HANYANG-V001"}
                videos = defaultdict(list, HANYANG=[existing])
                [row] = ingest.admit_batch2({}, videos, {ref: candidates[ref]}, evidence, failures, registry)
                self.assertEqual(row["reason"], "held_identity_ambiguous")
                self.assertIsNone(row["destination_id"])

        page_ref = "b2c-025"
        raw = candidates[page_ref] | {"instructor": None}
        page_record, _ = ingest.candidate_record(page_ref, raw, evidence, failures, {})
        self.assertNotIn(page_record["course_url"], {link["url"] for link in page_record["episodes"]})
        existing = released | {"id": "HANYANG-V001", "course_url": page_record["course_url"]}
        videos = defaultdict(list, HANYANG=[existing])
        [row] = ingest.admit_batch2({}, videos, {page_ref: raw}, evidence, failures, registry)
        self.assertEqual(row["outcome"], "admitted_new")

    def test_e8_leaves_batch1_missing_instructor_held(self):
        ref = "a-118"
        _, candidates, _, evidence, failures = ingest.load_inputs(INBOX, ROOT, ingest.BASE)
        named, _ = ingest.candidate_record(ref, candidates[ref], evidence, failures, {})
        self.assertIsNotNone(named)
        missing, row = ingest.candidate_record(ref, candidates[ref] | {"instructor": None},
                                               evidence, failures, {})
        self.assertIsNone(missing)
        self.assertEqual((row["outcome"], row["reason"]), ("held", "held_identity_ambiguous"))

    def test_r2i_applies_found_instructors_departments_and_notes(self):
        outputs = ingest.ingest(INBOX, inbox_b2=INBOX_B2)
        published = {row["source_ref"]: row for path, payload in outputs.items()
                     if path.startswith("data/videos/") for row in json.loads(payload)}
        _, candidates, _, _ = ingest.load_batch2(INBOX_B2)
        research = json.loads((INBOX_B2 / "instructor-fill.json").read_bytes())["records"]
        found = [row for row in research if row["status"] == "found"]
        self.assertEqual(len(found), 11)
        for fill in found:
            ref = fill["ref"]
            with self.subTest(ref=ref):
                self.assertEqual(published[ref]["instructor"], fill["instructor"])
                self.assertEqual(published[ref]["department"], fill["department"] or candidates[ref]["department"])
        for ref, note in {"b2b-039": "(삭제예정)",
                          "b2b-183": "비지니스 커뮤니케이션", "b2b-199": "‘고급 일반물리학’"}.items():
            with self.subTest(ref=ref):
                self.assertIn(note, published[ref]["notes"])
                self.assertIn(note, build.primary_entry(published[ref]))
        self.assertEqual(published["b2b-199"]["course"], candidates["b2b-199"]["course"])

    def test_playback_observations_are_scoped_and_conflicts_fail(self):
        video = "P" * 11
        watch = "https://www.youtube.com/watch?v=" + video
        short = "https://youtu.be/" + video
        played = {"id": "test-one", "url": watch, "result": "played"}
        unconfirmed = {"id": "test-two", "url": short, "result": "unconfirmed"}
        index = ingest.playback_index([played, unconfirmed])
        self.assertEqual(index["test-one", watch]["result"], "played")
        self.assertEqual(index["test-two", watch]["result"], "unconfirmed")
        with self.assertRaisesRegex(ValueError, "Conflicting frozen observations"):
            ingest.playback_index([played, unconfirmed | {"id": "test-one"}])

    def test_batch2_registry_assigns_after_released_high_water_mark(self):
        registry = ingest.release_registry(ROOT)
        ids = ingest.allocate_batch2_ids({"0-before-batch-1": "HANYANG", "z-last": "HANYANG"}, registry)
        self.assertEqual(ids, {"0-before-batch-1": "HANYANG-V014", "z-last": "HANYANG-V015"})
        source = next(ref for ref, identifier in registry["source_ref_to_id"].items()
                      if identifier == "HANYANG-V013")
        self.assertEqual(ingest.allocate_batch2_ids({source: "HANYANG"}, registry)[source], "HANYANG-V013")
        with self.assertRaisesRegex(ValueError, "retired"):
            ingest.allocate_batch2_ids({"b-007": "HANYANG"}, registry)

    def test_generated_notes_are_shortened_without_mutating_data(self):
        original = "강" * (build.VIEW_NOTE_LENGTH + 20)
        common = material("SNU-C001", [episode("SNU-C001")])
        primary = common | {"notes": original, "episodes": common["lecture_video"]["links"]}
        secondary = deepcopy(common)
        secondary["lecture_video"]["note"] = original
        for entry in (build.primary_entry(primary), build.secondary_entry(secondary)):
            self.assertIn(" · …", entry)
            self.assertNotIn(original, entry)
        self.assertEqual(primary["notes"], original)
        self.assertEqual(secondary["lecture_video"]["note"], original)

    def test_v9_rights_request_excludes_without_public_links(self):
        outputs = ingest.ingest(INBOX, inbox_b2=INBOX_B2)
        rows = {row["ref"]: row for row in json.loads(outputs[ingest.EXPORT_B2])["records"]}
        excluded = [row for row in rows.values() if row["reason"] == "excluded_rights_request"]
        self.assertEqual([row["ref"] for row in excluded], ["b2b-168"])
        self.assertEqual((excluded[0]["outcome"], excluded[0]["destination_id"], excluded[0]["urls"]),
                         ("excluded", None, []))
        self.assertIn("excluded_rights_request", ingest.REASONS)

        ref = "b2b-039"
        _, candidates, evidence, failures = ingest.load_batch2(INBOX_B2)
        evidence.instructor_fills[ref]["evidence_quote"] = "The copyright holder requires that the videos stay private."
        record, row = ingest.candidate_record(ref, candidates[ref], evidence, failures, {})
        self.assertIsNone(record)
        self.assertEqual(row["reason"], "excluded_rights_request")

    def test_v9_shared_episode_media_is_held_symmetrically(self):
        _, candidates, evidence, failures = ingest.load_batch2(INBOX_B2)
        refs = ("b2c-014", "b2c-016")
        cards = {ref: candidates[ref] for ref in reversed(refs)}
        videos = defaultdict(list)
        rows = ingest.admit_batch2({}, videos, cards, evidence, failures, ingest.release_registry(ROOT))
        self.assertEqual([(row["ref"], row["reason"], row["destination_id"]) for row in rows],
                         [(ref, "held_identity_ambiguous", None) for ref in refs])
        self.assertFalse(videos)

        empty_samples = {ref: card | {"sample_episode_urls": []} for ref, card in cards.items()}
        self.assertEqual(ingest.batch2_shared_media(empty_samples, evidence), set(refs))
        for ref in refs:
            evidence.hosts[ref] = [{"final_url": row["final_url"]} for row in evidence.hosts[ref]]
        self.assertEqual(ingest.batch2_shared_media(empty_samples, evidence), set(refs))
        for ref in refs:
            del evidence.hosts[ref]
        self.assertEqual(ingest.batch2_shared_media(cards, evidence), set(refs))
        watch = next(url for ref, url in evidence.scoped_playback if ref == "b2b-039")
        evidence.scoped_playback.update({(ref, watch): {"result": "unconfirmed"} for ref in refs})
        self.assertEqual(ingest.batch2_shared_media(empty_samples, evidence), set(refs))
        corrected = {ref: candidates[ref] for ref in ("b2b-304", "b2b-305")}
        self.assertFalse(ingest.batch2_shared_media(corrected, evidence))

    def test_v9_recording_dates_override_card_terms(self):
        outputs = ingest.ingest(INBOX, inbox_b2=INBOX_B2)
        published = {row["source_ref"]: row for path, payload in outputs.items()
                     if path.startswith("data/videos/") for row in json.loads(payload)}
        for ref, term in {"b2b-079": "2015-summer", "b2b-086": "2015-summer", "b2b-288": "2016-1",
                          "b2b-296": "2012-2", "b2b-297": "2016-1", "b2b-071": "2015-1",
                          "b2a-032": "2013-2"}.items():
            with self.subTest(ref=ref):
                self.assertEqual(published[ref]["term"], term)
                self.assertEqual("녹화 날짜 기준" in published[ref]["notes"],
                                 ref in {"b2b-288", "b2b-296", "b2b-297"})
                self.assertTrue(all(link["recording_term"] == term for link in published[ref]["episodes"]))
        dates = ingest.episode_dates([
            "20140312 첫 회차", "수업(130904)", "2026.09.30.", "20140704 특강", "20150102 계절학기",
            "20150230 날짜 오류",
        ])
        self.assertEqual({ingest.episode_date_term(date) for date in dates},
                         {"2014-1", "2013-2", "2026-2", "2014-summer", "2014-winter"})

    def test_v9_mixed_dates_require_confirmation_of_card_term(self):
        ref = "b2b-314"
        _, candidates, evidence, failures = ingest.load_batch2(INBOX_B2)
        record, _ = ingest.candidate_record(ref, candidates[ref], evidence, failures, {})
        self.assertEqual(record["term"], "2026-2")
        self.assertNotIn("녹화 날짜 기준", record["notes"])
        for unconfirmed in (None, "2026-summer"):
            with self.subTest(check_term=unconfirmed):
                evidence.checks[ref]["term"] = unconfirmed
                record, row = ingest.candidate_record(ref, candidates[ref], evidence, failures, {})
                self.assertIsNone(record)
                self.assertEqual((row["outcome"], row["reason"], row["recording_term"]),
                                 ("held", "held_identity_ambiguous", "unknown"))

    def test_v9_hanyang_channel_and_hcms_count_as_university_listings(self):
        _, cards, evidence, _ = ingest.load_batch2(INBOX_B2)
        card = cards["b2b-039"]
        playlist = [card["playlist_url"]]
        official = card | {"university_course_evidence": "OCW-HYU"}
        unnamed = card | {"university_course_evidence": "Public playlist"}
        hcms = ["http://hcms.hanyang.ac.kr/em/synthetic"]
        self.assertTrue(ingest.batch2_university_listing(official, playlist, {}, {}))
        self.assertTrue(ingest.batch2_university_listing(unnamed, hcms, {}, {}))
        self.assertFalse(ingest.batch2_university_listing(unnamed, playlist, {}, {}))
        self.assertFalse(ingest.batch2_university_listing(official | {"school": "KOREA"}, playlist, {}, {}))
        ref = "b2b-288"
        resolution = evidence.resolutions[ref]
        urls = ingest.canonical_set(ingest.batch2_urls(ref, cards[ref], resolution, {}))
        self.assertTrue(ingest.batch2_university_listing(cards[ref], urls, resolution, {}))

    def test_v9_placeholders_are_null_before_identity(self):
        outputs = ingest.ingest(INBOX, inbox_b2=INBOX_B2)
        published = {row["source_ref"]: row for row in json.loads(outputs["data/videos/korea.json"])}
        for ref in ("b2a-033", "b2a-034"):
            with self.subTest(ref=ref):
                self.assertIn(ref, published)
                row = published[ref]
                self.assertIsNone(row["instructor"])
                self.assertIsNone(row["department"])
                self.assertIn("강의자 미상", build.primary_entry(row))
        for value in ("(not stated)", "미상", "unknown"):
            for field in ("instructor", "department"):
                with self.subTest(value=value, field=field):
                    self.assertIsNone(ingest.clean_batch2_field(value, field))

    def test_v9_kocw_instructors_require_the_exact_offering(self):
        outputs = ingest.ingest(INBOX, inbox_b2=INBOX_B2)
        matches = {row["source_ref"]: row["instructor"] for row in json.loads(outputs["data/videos/hanyang.json"])
                   if "같은 학기 KOCW 강의 정보에서 가져옴" in row["notes"]}
        self.assertEqual(matches, {"b2b-144": "송시몬", "b2b-149": "송시몬"})
        _, cards, evidence, failures = ingest.load_batch2(INBOX_B2)
        ref, donor = "b2b-144", "b2b-249"
        source = cards[donor]
        for mismatch in ({"school": "KAIST"}, {"course": "유체역학1"}, {"term": "2013-1"}):
            with self.subTest(mismatch=mismatch):
                videos = defaultdict(list)
                candidates = {ref: cards[ref], donor: source | mismatch}
                ingest.admit_batch2({}, videos, candidates, evidence, failures, ingest.release_registry(ROOT))
                self.assertIsNone(videos["HANYANG"][0]["instructor"])

    def test_v9_public_fields_use_names_and_korean_categories(self):
        outputs = ingest.ingest(INBOX, inbox_b2=INBOX_B2)
        published = {row["source_ref"]: row for path, payload in outputs.items()
                     if path.startswith("data/videos/") for row in json.loads(payload)}
        self.assertEqual(published["b2a-035"]["instructor"], "최준곤")
        self.assertIn("k-class 표기: 최춘곤", published["b2a-035"]["notes"])
        self.assertIsNone(published["b2b-334"]["instructor"])
        self.assertEqual(published["b2b-335"]["instructor"], "Joungho Kim (김정호)")
        self.assertEqual(published["b2b-336"]["department"], "화학과 (Department of Chemistry)")
        self.assertEqual(published["b2b-036"]["instructor"], "크리스다챔사이통(Krisda Chaemsaithong)")
        self.assertEqual(published["b2c-001"]["department"], "서강대 OCW 인문")
        self.assertEqual(published["b2c-049"]["department"], "서강대 OCW 교양")

    def test_v9_publication_rejects_research_annotations(self):
        common = material("SNU-C001", [episode("SNU-C001")])
        for field in ("instructor", "department", "course"):
            for annotation in ("inferred", "not stated", "as written", "category:", "(research note: check)"):
                with self.subTest(field=field, annotation=annotation):
                    row = deepcopy(common)
                    target = row["lecture_video"] if field == "instructor" else row
                    target[field] = "표기 " + annotation
                    with self.assertRaisesRegex(ValueError, "Research annotation"):
                        build.generate([row], [])
        build.generate([common | {"course": "자료구조 (CS201)"}], [])

    def test_v9_media_4xx_requires_one_of_two_hcms_refs(self):
        _, _, evidence, _ = ingest.load_batch2(INBOX_B2)
        for ref in ("b2b-262", "b2b-291"):
            with self.subTest(ref=ref):
                result = evidence.hosts[ref][0]
                media, = ingest.canonical_urls(result["final_url"])
                chain = evidence.chains[media]
                self.assertEqual(chain["terminal_status"], 403)
                self.assertTrue(list(evidence.media([result])))
                self.assertFalse(list(evidence.media([result | {"ref": "b2b-169"}])))
                bad_chain = deepcopy(chain)
                bad_chain["terminal_status"] = bad_chain["redirect_chain"][-1]["status"] = 503
                evidence.chains[media] = bad_chain
                self.assertFalse(list(evidence.media([result])))
                evidence.chains[media] = chain

    def test_v9_summary_uses_plain_korean_and_discloses_listing(self):
        summary = ingest.ingest(INBOX, inbox_b2=INBOX_B2)[ingest.SUMMARY_B2]
        self.assertNotRegex(summary, r"(?<![A-Za-z0-9_])(?:E\d+|R2i|G-?\d+|b2[abc]-\d+)"
                            r"(?![A-Za-z0-9_])|같은 기준")
        self.assertIn("권리자가 비공개 유지를 요청한 영상", summary)
        self.assertIn("OCW-HYU", summary)
        self.assertIn("대학 자체 강의 목록으로 인정", summary)

    def test_v9_views_limit_notes_to_eighty_characters_at_word_boundaries(self):
        self.assertEqual(build.display_note("가" * 76 + " 다음 단어가 더 이어집니다."), "가" * 76 + " 다음…")
        self.assertEqual(build.display_note("가" * 75 + " 가나다라 다음 단어"), "가" * 75 + "…")
        self.assertEqual(build.display_note("가" * 80), "가" * 80)

    def test_v11_manifest_includes_all_three_addenda(self):
        digest, _, _, _ = ingest.load_batch2(INBOX_B2)
        self.assertEqual(digest, "c33c27b9e875d316f7104e0fc1d581b02022e5eda794468c89f5d1801ad8954f")
        self.assertLessEqual({"B2-L0-plan-v9.md", "B2-L0-plan-v10.md", "B2-L0-plan-v11.md"},
                             ingest.INPUTS_B2)

    def test_v10_explicit_season_label_uses_recording_window(self):
        evidence = ingest.Evidence({}, {}, {}, {}, {}, {}, batch=2)
        cases = [
            ("2015 하계", 'episode titles "20150615 첫 회차", "20150831 마지막 회차"', "2015-summer"),
            ("2015 여름", 'episode title "20150614 첫 회차"', "2015-1"),
            ("2015-2", 'playlist title "동계 강의"; episode titles "20151201 첫 회차", '
                       '"20160229 마지막 회차"', "2015-winter"),
            ("2015-2", '재생목록 제목: ‘겨울 강의’; episode title "20151130 첫 회차"', "2015-2"),
            ("2015-1", 'playlist "여름 강의"; episode title "20150615 첫 회차"', "2015-summer"),
        ]
        for card_term, term_evidence, expected in cases:
            with self.subTest(card_term=card_term, term_evidence=term_evidence):
                raw = {"term": card_term, "term_evidence": term_evidence}
                term, _, unclear = ingest.batch2_recording_term("test", raw, evidence, [])
                self.assertEqual((term, unclear), (expected, False))

    def test_v11_unlabeled_boundary_dates_support_regular_terms(self):
        ref = "test"
        accepted = {"verdict": "accept", "school_ok": True, "regular_course_ok": True, "access_ok": True}
        evidence = ingest.Evidence({}, {}, {}, {}, {}, {}, batch=2)
        for card_term, boundary, supporting, conflicting, other_term in (
            ("2015-1", "20150625", "20150520", "20150701", "2015-2"),
            ("2015-2", "20151210", "20151120", "20160115", "2015-1"),
        ):
            for term, other, check_term, expected in (
                (card_term, None, None, card_term),
                (card_term, None, card_term, card_term),
                (card_term, supporting, None, card_term),
                (card_term, conflicting, None, "unknown"),
                (card_term, conflicting, card_term, card_term),
                (other_term, None, None, "unknown"),
                (other_term, None, other_term, other_term),
            ):
                with self.subTest(term=term, boundary=boundary, other=other, check_term=check_term):
                    quoted = f'"{boundary} 회차"' + (f', "{other} 회차"' if other else "")
                    raw = {"term": term, "term_evidence": f"episode titles {quoted}"}
                    evidence.checks[ref] = accepted | {"term": check_term} if check_term else {}
                    self.assertEqual(ingest.batch2_recording_term(ref, raw, evidence, []),
                                     (expected, "", expected == "unknown"))

    def test_v11_frozen_boundary_recordings_publish_and_cross_term_dates_hold(self):
        terms = {
            "b2b-042": "2015-2", "b2b-066": "2015-1", "b2b-070": "2015-1", "b2b-072": "2015-1",
            "b2b-074": "2015-1", "b2b-090": "2015-1", "b2b-091": "2015-1", "b2b-092": "2015-1",
        }
        outputs = ingest.ingest(INBOX, inbox_b2=INBOX_B2)
        research = json.loads(outputs[ingest.EXPORT_B2])["records"]
        public = json.loads(outputs["data/videos/hanyang.json"])
        self.assertEqual({row["ref"]: (row["outcome"], row["recording_term"])
                          for row in research if row["ref"] in terms},
                         {ref: ("admitted_new", term) for ref, term in terms.items()})
        self.assertEqual({row["source_ref"]: (row["term"], row["notes"])
                          for row in public if row["source_ref"] in terms},
                         {ref: (term, "") for ref, term in terms.items()})

        ref = "b2b-066"
        _, candidates, evidence, failures = ingest.load_batch2(INBOX_B2)
        card = candidates[ref] | {"term_evidence": 'episode titles "20150609 첫 회차", "20151210 마지막 회차"'}
        record, row = ingest.candidate_record(ref, card, evidence, failures, {})
        self.assertEqual((row["outcome"], row["reason"], row["recording_term"]),
                         ("held", "held_identity_ambiguous", "unknown"))
        self.assertIsNone(record)

    def test_v10_recording_date_note_requires_term_replacement(self):
        _, candidates, evidence, failures = ingest.load_batch2(INBOX_B2)
        for ref, term, notes in (
            ("b2b-071", "2015-1", ""),
            ("b2b-079", "2015-summer", ""),
            ("b2b-288", "2016-1", "녹화 날짜 기준"),
            ("b2a-032", "2013-2", "KOCW에 표시된 학기는 게시 시점입니다. 녹화 학기는 회차 제목을 따릅니다."),
        ):
            with self.subTest(ref=ref):
                record, _ = ingest.candidate_record(ref, candidates[ref], evidence, failures, {})
                self.assertEqual((record["term"], record["notes"]), (term, notes))

    def test_v10_kocw_instructor_attribution_in_records_and_summary(self):
        outputs = ingest.ingest(INBOX, inbox_b2=INBOX_B2)
        note = "같은 학기 KOCW 강의 정보에서 가져옴"
        refs = {"b2b-144", "b2b-149"}
        rows = json.loads(outputs["data/videos/hanyang.json"])
        self.assertEqual({row["source_ref"]: row["notes"] for row in rows if row["source_ref"] in refs},
                         dict.fromkeys(refs, note))
        summary = outputs[ingest.SUMMARY_B2]
        self.assertIn("강의자 2건은 대학·과목·녹화 학기가 모두 일치하는 KOCW 강의 정보에서 가져왔습니다.", summary)
        self.assertIn(note, summary)
        self.assertNotRegex(summary, r"KOCW 강의 정보[^\n]*확인했습니다")

    def test_v10_korea_kocw_departments_publish_the_last_subject(self):
        _, candidates, evidence, failures = ingest.load_batch2(INBOX_B2)
        for ref, department in (("b2a-005", "사회학"), ("b2a-026", "국제법학"), ("b2a-033", None)):
            with self.subTest(ref=ref):
                record, _ = ingest.candidate_record(ref, candidates[ref], evidence, failures, {})
                self.assertEqual(record["department"], department)


if __name__ == "__main__":
    unittest.main()
