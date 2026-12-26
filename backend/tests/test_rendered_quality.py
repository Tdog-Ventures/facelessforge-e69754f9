"""Offline regressions: no model, provider, MongoDB, or render required."""
import copy
import unittest
from app.rendered_quality import rendered_quality, TECHNICAL_WEIGHTS

PROJECT = {"id": "p", "quality_score": 70, "target_duration": 90}


def job(visual=90):
    return {
        "id": "j", "project_id": "p", "status": "completed",
        "output_url": "/renders/j.mp4", "release_eligible": True,
        "deterministic_qa_blocked": [],
        "verification": {"overall_passed": True, "checks": [
            {"name": n, "passed": True, **({"expect_captions": True} if n == "captions_present" else {})}
            for n in TECHNICAL_WEIGHTS]},
        "video_qa": {"video_id": "j", "status": "PASS", "release_eligible": True,
                     "attempts": [{"reason": "visual_qa", "status": "PASS", "frames_analyzed": 12, "score": visual}]},
    }


class RenderedQualityTests(unittest.TestCase):
    def test_distinct_actual_grades(self):
        self.assertEqual(rendered_quality(PROJECT, job(90))["score"], 95)
        self.assertEqual(rendered_quality(PROJECT, job(52))["score"], 76)
        self.assertEqual(rendered_quality(PROJECT, job(100))["score"], 100)

    def test_draft_legacy_score_is_not_evidence(self):
        self.assertIsNone(rendered_quality(PROJECT, None)["score"])

    def test_missing_visual_is_not_assessed(self):
        j = job()
        j["video_qa"] = {"status": "PASS", "qa_passes": 1}
        r = rendered_quality(PROJECT, j)
        self.assertEqual(r["technical_score"], 100)
        self.assertIsNone(r["score"])

    def test_missing_technical_is_not_assessed(self):
        j = job()
        j.pop("verification")
        r = rendered_quality(PROJECT, j)
        self.assertIsNone(r["score"])
        self.assertEqual(r["visual_score"], 90)

    def test_skipped_timing_is_not_a_pass(self):
        j = job()
        j["verification"]["checks"][0]["skipped"] = True
        self.assertIsNone(rendered_quality(PROJECT, j)["score"])

    def test_captions_off_is_not_caption_quality(self):
        j = job()
        next(c for c in j["verification"]["checks"] if c["name"] == "captions_present")["expect_captions"] = False
        self.assertIsNone(rendered_quality(PROJECT, j)["score"])

    def test_failed_gate_cannot_get_high_score(self):
        j = job(99)
        j["release_eligible"] = False
        r = rendered_quality(PROJECT, j)
        self.assertEqual(r["score"], 69)
        self.assertTrue(r["capped"])
        self.assertFalse(r["release_eligible"])

    def test_measured_failure_is_counted(self):
        j = job(90)
        j["verification"]["checks"][0]["passed"] = False
        j["verification"]["overall_passed"] = False
        r = rendered_quality(PROJECT, j)
        self.assertEqual(r["technical_score"], 86)
        self.assertEqual(r["score"], 69)

    def test_invalid_visual_score_rejected(self):
        for score in (True, "95", 101, -1, None):
            self.assertIsNone(rendered_quality(PROJECT, job(score))["score"])

    def test_unrelated_project_or_video_rejected(self):
        j = job()
        j["project_id"] = "other"
        self.assertIsNone(rendered_quality(PROJECT, j)["score"])
        j = job()
        j["video_qa"]["video_id"] = "old"
        self.assertIsNone(rendered_quality(PROJECT, j)["score"])

    def test_new_pending_job_never_uses_stale_score(self):
        j = job()
        j["status"] = "rendering"
        self.assertIsNone(rendered_quality(PROJECT, j)["score"])

    def test_missing_output_or_failed_job_not_measured(self):
        j = job()
        j["output_url"] = None
        self.assertIsNone(rendered_quality(PROJECT, j)["score"])
        j = job()
        j["status"] = "FAILED"
        self.assertIsNone(rendered_quality(PROJECT, j)["score"])

    def test_legacy_attempts_list_supported(self):
        j = job()
        j["video_qa"]["qa_passes"] = j["video_qa"].pop("attempts")
        self.assertEqual(rendered_quality(PROJECT, j)["score"], 95)

    def test_duplicate_check_rejected(self):
        j = job()
        j["verification"]["checks"].append(copy.copy(j["verification"]["checks"][0]))
        self.assertIsNone(rendered_quality(PROJECT, j)["score"])

    def test_commercial_not_mixed_with_explainers(self):
        self.assertIsNone(rendered_quality({**PROJECT, "production_mode": "commercial_ad"}, job())["score"])

    def test_missing_release_evidence_caps_score(self):
        j = job()
        del j["deterministic_qa_blocked"]
        self.assertEqual(rendered_quality(PROJECT, j)["score"], 69)

    def test_deterministic_blocker_caps_score(self):
        j = job()
        j["deterministic_qa_blocked"] = ["black_frame"]
        self.assertEqual(rendered_quality(PROJECT, j)["score"], 69)


if __name__ == "__main__":
    unittest.main()
