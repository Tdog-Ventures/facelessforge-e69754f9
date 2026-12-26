"""First-class, frame-exact editorial motion graphics and footage planning.

No model calls, stock searches, network requests, or money from this module.
Labels are excerpted from spoken narration. No invented maps/stats/claims.
"""
from __future__ import annotations
import hashlib
import math
import re
from typing import Any

VERSION = 1
FPS = 30
MAX_HOLD_FRAMES = 120
TEMPLATES = {"title", "text", "steps", "comparison", "diagram", "timeline", "statistic", "checklist"}
_CUES = [
    ("comparison", r"\b(?:versus|vs\.?|whereas|compared|instead|difference|on the other hand|rather than|rising tide|falling tide)\b"),
    ("timeline", r"\b(?:timeline|chronology|years? later|century|decades?|before and after|in [12][0-9]{3})\b"),
    ("checklist", r"\b(?:checklist|rules?|regulations?|limits?|must|avoid|warning|be careful|don't forget|safety|measure|check)\b"),
    ("steps", r"\b(?:first|second|third|fourth|next|then|step|process|how to|technique|tip|tips|prepare|procedure)\b"),
    ("diagram", r"\b(?:diagram|map|anatomy|structure|system|cycle|mechanism|rising|falling|tide|flow|moult|moulting|habitat|parts|cross-section|how it works)\b"),
    ("statistic", r"\b\d+(?:\.\d+)?\s*(?:%|percent|km|cm|mm|metres?|minutes?|hours?|dollars?)\b"),
]
_ACTUAL = re.compile(r"\b(?:actual footage|real footage|this footage|this photograph|this photo|watch this clip|recorded footage|authentic recording)\b", re.I)
_GRAPHIC_CUE = re.compile(r"\b(?:graphic|diagram|chart|map overlay|timeline|text overlay|infographic|split.screen|animated)\b", re.I)

def _clean(value: Any) -> str:
    return " ".join(str(value or "").split())

def _template(narration: str, direction: str) -> str | None:
    for kind, pattern in _CUES:
        if re.search(pattern, narration, re.I):
            return kind
    if _GRAPHIC_CUE.search(direction):
        return "diagram" if re.search(r"map|chart|diagram", direction, re.I) else "text"
    return None

def _labels(text: str, kind: str) -> list[str]:
    # Full phrase excerpts rather than generated facts. Punctuation is kept.
    words = text.split()
    if not words:
        raise ValueError("A graphic requires spoken narration")
    segments = [s.strip() for s in re.split(r"(?<=[.!?;:,])\s+", text) if s.strip()]
    candidates = [s for s in segments if len(s.split()) >= 2] or [text]
    maximum = 1 if kind in {"text", "title", "statistic"} else min(3, len(candidates))
    out = []
    for phrase in candidates[:maximum]:
        label = " ".join(phrase.split()[:10])
        # Enforce maximum without creating a partial word.
        while len(label) > 105 and " " in label:
            label = label.rsplit(" ", 1)[0]
        if len(label)>105:
            raise ValueError("Narration contains an unrenderable token")
        if label and label not in out:
            out.append(label)
    return out

def plan_scene(scene: dict, *, fps: int = FPS) -> dict:
    """One semantic scene may contain many cuts. Every hold is <=4 seconds.

    Re-run at fitted narration alignment: classification derives from exact
    words, never stale model timestamps. Source labels and frame total recorded.
    """
    if fps != FPS:
        raise ValueError("Mixed visuals use 30 fps")
    frames = int(scene.get("duration_frames") or round(float(scene.get("duration") or 0)*fps))
    text = _clean(scene.get("narration_text"))
    words = text.split()
    if frames <= 0 or not words:
        raise ValueError("Positive frame budget and narration required")
    direction = _clean(scene.get("visual_direction"))
    count = min(frames, max(1, math.ceil(frames/(3*fps))))
    if count > len(words):
        # Preserve scene duration even for deliberately sparse narration.
        # Repeated words would fabricate narration, so require a valid scene.
        count = max(1, math.ceil(frames/MAX_HOLD_FRAMES))
        if count > len(words):
            raise ValueError("Sparse narration cannot support the required visual cadence")
    q,r = divmod(frames,count)
    cursor = 0
    shots = []
    for i in range(count):
        start = i * len(words) // count
        stop = (i+1)*len(words)//count
        snippet = " ".join(words[start:stop])
        if not snippet:
            raise ValueError("Empty visual beat")
        template = _template(snippet, direction if i == 0 else "")
        actual_required = bool(_ACTUAL.search(snippet))
        for m in _ACTUAL.finditer(text):
            first = len(text[:m.start()].split())
            last = len(text[:m.end()].split())
            actual_required |= first < stop and last > start
        # Opening hook and informational content receive motion graphics at
        # generation, irrespective of stock availability. Concrete beats
        # can retain authentic, relevance-approved footage.
        if i == 0 and int(scene.get("scene_number") or 0)==1 and not actual_required:
            template = "title"
        kind = "remotion" if template and not actual_required else "footage"
        if kind == "footage":
            # Choose footage for filmable beats; non-filmable missing assets
            # can later become a clearly labelled illustration, not fake stock.
            template = _template(snippet, "") or "text"
        labels = _labels(snippet, template)
        if template=="comparison" and len(labels)<2:
            template="diagram"
        if template in {"steps","timeline"} and len(labels)<2:
            template="text"
        hold=q+(i<r)
        shots.append({"index":i,"start_frame":cursor,"frames":hold,"kind":kind,
                      "template":template,"labels":labels,"narration":snippet,
                      "requires_actual_footage":actual_required})
        cursor+=hold
    if cursor!=frames or max(s["frames"] for s in shots)>MAX_HOLD_FRAMES:
        raise ValueError("Visual cadence violates exact frame budget")
    if " ".join(s["narration"] for s in shots)!=text:
        raise ValueError("Shot plan lost narration")
    return {"version":VERSION,"fps":fps,"frames":frames,"narration_hash":hashlib.sha256(text.encode()).hexdigest(),"shots":shots}

def with_mixed_plans(project: dict, scenes: list[dict]) -> list[dict]:
    if project.get("production_mode")=="commercial_ad":
        return scenes
    return [{**s,"visual_plan":plan_scene(s)} for s in scenes]

def footage_slots(scene: dict) -> int:
    return sum(x["kind"]=="footage" for x in plan_scene(scene)["shots"])

def choose_sources(plan: dict, owned: list[tuple], *, scene_number: int) -> list[dict]:
    """Resolve planned graphics alongside valid attached footage, never borrowing.

    A missing authentic-evidence shot is not silently illustrated. An ordinary
    stock miss is disclosed in the output and in the project receipt.
    """
    queue=list(owned)
    results=[]
    for shot in plan["shots"]:
        if shot["requires_actual_footage"]:
            raise ValueError(f"Scene {scene_number}, shot {shot['index']+1}: required actual footage has no verified shot-level evidence binding")
        use=shot["kind"]=="footage" and bool(queue)
        item={**shot,"source":"footage" if use else "remotion",
              "illustrative":shot["kind"]=="footage" and not use}
        if use:
            item["asset"]=queue.pop(0)
        results.append(item)
    return results

def graphic_job(shot: dict, *, id: str, width: int, height: int) -> dict:
    return {"id":id,"template":shot["template"],"labels":shot["labels"],"frames":shot["frames"],
            "fps":FPS,"width":width,"height":height,"illustrative":bool(shot.get("illustrative"))}
