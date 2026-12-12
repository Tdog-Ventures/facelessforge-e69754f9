import os
import shutil
import subprocess
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.routes import longform


def test_longform_labels_accept_company_punctuation_and_reject_injection():
    request = longform.LongformRequest(companyName="O'Connor & Sons Pty. Ltd.", industry="Home-building")
    assert request.companyName == "O'Connor & Sons Pty. Ltd."
    for bad in (
        "A" * 81,
        " ",
        "Two\nlines",
        "Company, Inc",
        "Test',movie=/etc/passwd[x];",
        "%{pts:hms}",
    ):
        with pytest.raises(ValidationError):
            longform.LongformRequest(companyName=bad)


def test_longform_refuses_missing_out_of_root_quote_and_symlinked_clips(tmp_path, monkeypatch):
    media = tmp_path / "media"
    media.mkdir()
    output = tmp_path / "output"
    output.mkdir()
    outside = tmp_path / "unrelated.mp4"
    outside.touch()
    inside = media / "valid.mp4"
    inside.touch()
    assert longform._safe_clip_path(inside.name, media.resolve()) == inside.resolve()
    monkeypatch.setattr(longform, "STORAGE_DIR", output)
    monkeypatch.setenv("BROLL_DIR", str(media))
    monkeypatch.setattr(longform.subprocess, "run", lambda *a, **kw: pytest.fail("FFmpeg ran for invalid B-roll"))
    for candidate in (
        str(outside),
        "../unrelated.mp4",
        "missing.mp4",
        "valid.mp4\n",
        "bad'quote.mp4",
        'bad"quote.mp4',
    ):
        with pytest.raises(longform.UnsafeClipPath):
            longform._render_longform("job", "Acme", "Building", "", [candidate], 1)

    link = media / "linked.mp4"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("Host cannot create symlinks")
    with pytest.raises(longform.UnsafeClipPath):
        longform._render_longform("job", "Acme", "Building", "", [str(link)], 1)


@pytest.mark.parametrize("with_clips", [False, True])
def test_ffmpeg_renders_literal_labels_and_safe_concat(tmp_path, monkeypatch, with_clips):
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    font = longform._OVERLAY_FONT
    if os.name == "nt":
        font = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / "arialbd.ttf"
    if not (ffmpeg and ffprobe and font.is_file()):
        pytest.skip("FFmpeg, ffprobe and a test font are required")
    monkeypatch.setattr(longform, "_OVERLAY_FONT", font)
    monkeypatch.setattr(longform, "STORAGE_DIR", tmp_path)
    # Merged-series adaptation: AUD-10 disables the no-clip navy/noise
    # placeholder unless ALLOW_STATIC_TEMPLATE_FALLBACK is set. The [False]
    # case exercises that placeholder's filtergraph safety, so it opts in
    # explicitly; the gate itself is covered by
    # test_longform_render_rejects_empty_broll_noise_fallback_by_default.
    if not with_clips:
        monkeypatch.setenv("ALLOW_STATIC_TEMPLATE_FALLBACK", "true")
    media = tmp_path / "media"
    media.mkdir()
    monkeypatch.setenv("BROLL_DIR", str(media))
    source = media / "clip_wide.mp4"
    real_run = subprocess.run
    if with_clips:
        real_run(
            [ffmpeg, "-v", "error", "-f", "lavfi", "-i", "color=c=blue:s=160x90:r=30:d=1", "-c:v", "libx264", str(source)],
            check=True,
        )
    title = "Test',movie=/etc/passwd[x];"
    observed = []

    def check_command(cmd, *, cwd, **kwargs):
        graph = cmd[cmd.index("-vf") + 1]
        assert graph.count("expansion=none") == 3
        assert title.upper() not in graph
        assert "-safe" not in cmd or cmd[cmd.index("-safe") + 1] == "1"
        assert (cwd / "company.txt").read_text(encoding="utf-8") == title.upper()[:40]
        assert (cwd / "industry.txt").read_text(encoding="utf-8") == "Design & Build - Adelaide"
        if with_clips:
            assert (cwd / "clips.ffconcat").read_text(encoding="ascii").splitlines() == [
                "ffconcat version 1.0",
                "file clip_000.media",
                "inpoint 0",
                "outpoint 5.0",
            ]
        observed.append(cwd)
        return real_run(cmd, cwd=cwd, **kwargs)

    monkeypatch.setattr(longform.subprocess, "run", check_command)
    output = longform._render_longform(
        "test-job", title, "Design & Build", "", [str(source)] if with_clips else [], 1,
    )
    assert output.is_file() and not observed[0].exists()
    result = real_run(
        [ffprobe, "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(output)],
        capture_output=True, text=True, check=True,
    )
    assert set(result.stdout.split()) == {"video", "audio"}
