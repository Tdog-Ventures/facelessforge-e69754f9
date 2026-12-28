"""Regression coverage for the false READY Origin render.

These tests exercise the authority boundary. Model judgments are fixtures here;
provider query text alone must never turn a rejected or stale asset into evidence.
"""
import asyncio
from io import BytesIO
import subprocess

from PIL import Image
import pytest
from fastapi import HTTPException
from app.publishing_access import (
    evaluate_release_eligibility,
    require_publishable_render,
    verified_local_render_path,
)
from app.qa import video_hash

from app import render
from app.asset_relevance import (
    candidate_is_relevant,
    fallback_is_usable,
    inspect_render_range,
    relevance_fingerprint,
    validate_selected_assets,
)
from app.scene_terms import stock_query_tiers
from backend.tests.fake_db import FakeCollection, FakeDatabase


ORIGIN_SCENE = {
    "id": "origin-dynasty",
    "narration_text": "Then came the dynasty — eight straight series, 2006 to 2013.",
    "visual_direction": "Australian rugby league State of Origin, Maroons versus Blues.",
    "search_terms": ["Queensland Maroons State of Origin dynasty 2006 2013"],
    "_target_aspect": "9:16",
}


def candidate(external_id: str, slug: str, *, accepted: bool, score: int = 90) -> dict:
    item = {
        "source": "pexels",
        "external_id": external_id,
        "download_url": f"https://videos.example/{external_id}.mp4",
        "source_url": f"https://www.pexels.com/video/{slug}-{external_id}/",
        "duration": 14,
        "width": 2160,
        "height": 3840,
        "inspection_aspect": "9:16",
        "visual_relevance": {
            "accepted": accepted,
            "score": score,
            "reason": "fixture verdict",
            "inspection_aspect": "9:16",
        },
    }
    item["visual_relevance"]["evidence_fingerprint"] = relevance_fingerprint(
        item, ORIGIN_SCENE, "rugby stadium crowd",
    )
    return item


def test_original_michigan_gridiron_clip_is_rejected():
    # External id 34561859 is the clip rendered over the dynasty beat.
    michigan = candidate("34561859", "exciting-football-game-at-packed-stadium", accepted=False)
    assert not candidate_is_relevant(michigan, ORIGIN_SCENE, "rugby stadium crowd")


def test_original_soccer_clip_is_rejected_and_not_rescued_by_stadium_word():
    soccer = candidate("31326302", "exciting-soccer-celebration-near-corner-flag", accepted=False)
    assert not candidate_is_relevant(soccer, ORIGIN_SCENE, "rugby stadium crowd")
    assert not fallback_is_usable(soccer, "rugby stadium crowd")


def test_rugby_union_near_miss_is_rejected():
    union = candidate("union-1", "international-rugby-union-scrum", accepted=False)
    assert not candidate_is_relevant(union, ORIGIN_SCENE, "rugby league state of origin")


def test_ambiguous_crowd_without_team_or_event_evidence_is_rejected():
    crowd = candidate("crowd-1", "stadium-crowd-cheering", accepted=False)
    assert not candidate_is_relevant(crowd, ORIGIN_SCENE, "Queensland Maroons 2013")


def test_correct_league_example_with_bound_evidence_passes():
    league = candidate("league-1", "queensland-maroons-rugby-league", accepted=True)
    # Rebind because this is the query the positive decision is being used for.
    league["visual_relevance"]["evidence_fingerprint"] = relevance_fingerprint(
        league, ORIGIN_SCENE, "rugby stadium crowd",
    )
    assert candidate_is_relevant(league, ORIGIN_SCENE, "rugby stadium crowd")


def test_correct_sport_wrong_era_or_event_is_rejected():
    wrong_event = candidate("league-1980", "modern-rugby-league-club-match", accepted=False)
    assert not candidate_is_relevant(wrong_event, ORIGIN_SCENE, "Origin dynasty 2006 2013")


def test_stale_cached_approval_is_invalid_for_a_different_scene():
    cached = candidate("league-1", "queensland-maroons-rugby-league", accepted=True)
    cached["_from_cache"] = True
    other_scene = {**ORIGIN_SCENE, "id": "origin-1980", "narration_text": "One game only at Lang Park in 1980."}
    assert not candidate_is_relevant(cached, other_scene, "rugby stadium crowd")


def test_changed_crop_invalidates_the_visual_approval():
    league = candidate("league-1", "queensland-maroons-rugby-league", accepted=True)
    landscape = {**ORIGIN_SCENE, "_target_aspect": "16:9"}
    assert not candidate_is_relevant(league, landscape, "rugby stadium crowd")


def test_changed_trim_invalidates_the_visual_approval():
    league = candidate("league-1", "queensland-maroons-rugby-league", accepted=True)
    league["source_trim_start"] = 4.0
    assert not candidate_is_relevant(league, ORIGIN_SCENE, "rugby stadium crowd")


def test_unavailable_vision_has_no_release_evidence():
    uninspected = candidate("league-1", "queensland-maroons-rugby-league", accepted=True)
    uninspected["visual_relevance"] = {"accepted": False, "score": None, "reason": "vision_unconfigured"}
    assert not candidate_is_relevant(uninspected, ORIGIN_SCENE, "rugby stadium crowd")


def test_final_ready_transition_requires_a_real_visual_pass():
    assert not render.release_eligible_after_qa(
        commercial=False,
        deterministic_blocked=[],
        video_qa={"status": "BLOCKED", "release_eligible": False, "qa_passes": 0},
        verification_passed=True,
    )
    assert render.release_eligible_after_qa(
        commercial=False,
        deterministic_blocked=[],
        video_qa={"status": "PASS", "release_eligible": True, "qa_passes": 1},
        verification_passed=True,
    )
    assert not render.has_visual_release_evidence({
        "release_eligible": True, "video_qa": {"status": "PASS", "qa_passes": 0},
    })
    assert not render.release_eligible_after_qa(
        commercial=False, deterministic_blocked=[], verification_passed=True,
        video_qa={"status": "PASS", "release_eligible": True, "qa_passes": 0},
    )
    assert not render.local_range_qa([])["release_eligible"]
    assert not render.local_range_qa([{"accepted": True, "timestamps": [0.5]}])["release_eligible"]
    proof = render.local_range_qa([{"accepted": True, "timestamps": [0.1, 0.5, 0.9]}])
    assert render.has_visual_release_evidence({"release_eligible": True, "video_qa": proof})


@pytest.mark.parametrize("flag,value", [("VIDEO_QA_ENABLED", "false"), ("FFORGE_SKIP_QA", "1")])
def test_explicit_skip_disables_visual_qa(flag, value, monkeypatch):
    monkeypatch.setenv(flag, value)
    assert render.visual_qa_disabled()


def test_evaluate_release_eligibility_fails_closed():
    disabled = evaluate_release_eligibility({"status": "PASS", "qa_passes": 2}, qa_enabled=False)
    assert disabled["status"] == "QA_UNVERIFIED"
    assert disabled["release_eligible"] is False
    assert disabled["qa_passes"] == 0

    missing = evaluate_release_eligibility(None, qa_enabled=True)
    assert missing["status"] == "QA_UNVERIFIED"
    assert missing["release_eligible"] is False

    zero_pass = evaluate_release_eligibility({"status": "PASS", "qa_passes": 0}, qa_enabled=True)
    assert zero_pass["status"] == "QA_BLOCKED"
    assert zero_pass["release_eligible"] is False

    bool_pass = evaluate_release_eligibility({"status": "PASS", "qa_passes": True}, qa_enabled=True)
    assert bool_pass["status"] == "QA_BLOCKED"
    assert bool_pass["release_eligible"] is False

    valid = evaluate_release_eligibility({"status": "PASS", "qa_passes": 1}, qa_enabled=True)
    assert valid["status"] == "PASS"
    assert valid["release_eligible"] is True
    assert valid["qa_passes"] == 1


@pytest.mark.asyncio
async def test_publish_requires_visual_pass_and_matching_master(tmp_path):
    path = tmp_path / "master.mp4"
    path.write_bytes(b"master fixture")
    job = {"id": "job", "project_id": "project", "status": "completed", "release_eligible": True,
           "video_qa": {"status": "PASS", "release_eligible": True, "qa_passes": 1},
           "output_path": str(path)}
    db = FakeDatabase(release_manifests=FakeCollection("release_manifests", [
        {"project_id": "project", "job_id": "job", "video_hash": video_hash(path)}
    ]))
    for count in (0, True, "1"):
        with pytest.raises(HTTPException) as exc:
            require_publishable_render({**job, "video_qa": {**job["video_qa"], "qa_passes": count}})
        assert exc.value.status_code == 409
    assert await verified_local_render_path(db, job) == path
    path.write_bytes(b"changed fixture")
    with pytest.raises(HTTPException) as exc:
        await verified_local_render_path(db, job)
    assert exc.value.status_code == 409


def test_dated_query_does_not_fall_back_to_generic_stadium():
    assert stock_query_tiers(ORIGIN_SCENE, {"topic": "rugby"}, "stadium") == [
        ORIGIN_SCENE["search_terms"],
    ]


def test_worker_terminates_without_ready_for_original_michigan_record(monkeypatch):
    pid, jid = "origin-fixture-replay", "origin-fixture-job"
    collections = {
        "projects": [{"id": pid, "aspect_ratio": "9:16"}],
        "scripts": [{"project_id": pid, "full_script": ORIGIN_SCENE["narration_text"]}],
        "scenes": [{**ORIGIN_SCENE, "project_id": pid, "scene_number": 3}],
        "render_jobs": [{"id": jid, "project_id": pid, "status": "queued"}],
        "assets": [{"id": "59ac4c26-186d-4197-8d2f-30b7b003d8d5",
                    "project_id": pid, "scene_id": ORIGIN_SCENE["id"],
                    "external_id": "34561859", "asset_type": "stock_video"}],
    }
    db = FakeDatabase(**{name: FakeCollection(name, docs) for name, docs in collections.items()})
    monkeypatch.setattr(render, "get_db", lambda: db)

    async def no_external_effects(*args, **kwargs):
        return None

    from app import alerts
    monkeypatch.setattr(alerts, "notify", no_external_effects)
    monkeypatch.setattr(render, "reverse_render_credits", no_external_effects)

    async def run():
        await render._run_render_safe(jid, pid)
        job = await db.render_jobs.find_one({"id": jid})
        assert job["status"] == "failed"
        assert job["release_eligible"] is False
        assert job["visual_relevance"]["issues"][0]["external_id"] == "34561859"
        assert not job.get("output_url")
    asyncio.run(run())


def test_range_inspection_sends_three_actual_cropped_frames(tmp_path, monkeypatch):
    monkeypatch.setenv("FF_JUDGE_PROVIDER", "ollama")
    monkeypatch.setenv("FF_LOCAL_VISION_MODEL", "fixture")
    clip = tmp_path / "source.mp4"
    subprocess.run([render.FFMPEG_BIN, "-v", "error", "-f", "lavfi", "-i",
                    "testsrc2=size=320x180:rate=30:duration=3",
                    "-pix_fmt", "yuv420p", str(clip)], check=True)

    async def inspect(image, narration, query):
        with Image.open(BytesIO(image)) as contact:
            assert contact.size == (960, 568)
        return {"accepted": True, "reason": "fixture frame decision"}

    monkeypatch.setattr("app.asset_relevance.judge_local_frame", inspect)
    command = render._ffmpeg_normalise_video(clip, 2.0, tmp_path / "out.mp4",
                                             start_offset=0.5, w=180, h=320)
    result = asyncio.run(inspect_render_range(command, 2.0, ORIGIN_SCENE, {}, tmp_path))
    assert result == {"accepted": True, "reason": "fixture frame decision", "timestamps": [0.2, 1.0, 1.8]}


def test_render_preflight_blocks_the_original_unverified_asset_shape():
    original = {
        "id": "59ac4c26-186d-4197-8d2f-30b7b003d8d5",
        "scene_id": ORIGIN_SCENE["id"],
        "asset_type": "stock_video",
        "source": "pexels",
        "external_id": "34561859",
        "download_url": "https://videos.pexels.com/video-files/34561859/clip.mp4",
        "source_url": "https://www.pexels.com/video/exciting-football-game-at-packed-stadium-34561859/",
        "query": "rugby stadium crowd",
        # The original record had no visual_relevance evidence.
    }
    issues = validate_selected_assets(
        {"aspect_ratio": "9:16", "topic": "State of Origin"}, [ORIGIN_SCENE], [original],
    )
    assert issues == [{
        "asset_id": original["id"],
        "scene_id": ORIGIN_SCENE["id"],
        "external_id": "34561859",
        "reason": "missing_or_stale_visual_relevance",
    }]


def test_unrelated_supported_topic_still_uses_the_general_positive_path():
    scene = {
        "id": "coffee-harvest",
        "narration_text": "Workers pick ripe coffee cherries by hand.",
        "visual_direction": "Close view of hands picking red coffee cherries from a plant.",
        "search_terms": ["coffee cherry harvest"],
        "_target_aspect": "9:16",
    }
    item = candidate("coffee-1", "workers-picking-coffee-cherries", accepted=True)
    item["visual_relevance"]["evidence_fingerprint"] = relevance_fingerprint(
        item, scene, "coffee cherry harvest",
    )
    assert candidate_is_relevant(item, scene, "coffee cherry harvest")
