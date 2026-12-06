"""Acceptance, evidence replay, and generated catalog controls."""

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
        self.assertIn("여름 계절학기", by_source["b-007"]["notes"])
        self.assertIn("21-1", by_source["b-167"]["notes"])
        self.assertIn("2021-2", by_source["b-167"]["notes"])
        self.assertIn("채널 이름이 바뀌었습니다", by_source["a-118"]["notes"])
        self.assertEqual(by_source["a-118"]["school"], "KOREA")
        self.assertEqual({link["label"] for link in by_id["SEJONG-SJ016"]["links"]
                          if link["evidence_level"] == "chain_ok"},
                         {"창의SW융합노마드 (2021)", "난생처음 인공지능 (2021)"})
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


if __name__ == "__main__":
    unittest.main()
