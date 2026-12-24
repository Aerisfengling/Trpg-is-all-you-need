"""=============================================================================
[Replay 剧场工坊 · 独立多轨音频混音与视频插播标准化模块] (`backend/replay_studio/audio_mixer.py`)
=============================================================================
职责：
  - 独立承担 BGM 背景音乐轨（循环 + 音量压低 + 淡入淡出）、音效轨（SFX）、
    角色配音轨（TTS）的精准时间戳对轴混音；
  - 采用分批归并策略（每批 <= 24 轨），彻底规避 Windows 命令行长度上限与滤镜图爆内存；
  - 提供自定义插播视频片段标准化（统一分辨率 / 帧率 / yuv420p / 44.1kHz 立体声 AAC）；
  - 全程零硬编码路径，异常自动经 `sanitize_log_text` 脱敏。
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
from typing import Any

from backend.replay_studio.logger_mod import log_event, sanitize_log_text
from backend.replay_studio.tts_proxy import synthesize_preview


def _creationflags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def _resolve_ffprobe_bin(ffprobe_bin: str | None = None) -> str | None:
    if ffprobe_bin:
        return ffprobe_bin
    from backend.replay_studio.ffmpeg_installer import find_ffmpeg_binary

    return find_ffmpeg_binary("ffprobe")


def probe_media_duration(filepath: Path, ffprobe_bin: str | None = None) -> float:
    """Return media duration in seconds via ffprobe, or 0.0 on failure."""
    probe = _resolve_ffprobe_bin(ffprobe_bin)
    if not probe or not filepath.is_file():
        return 0.0
    try:
        out = subprocess.check_output(
            [probe, "-v", "error", "-show_entries", "format=duration", "-of", "json", str(filepath)],
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=_creationflags(),
            timeout=15,
        )
        data = json.loads(out)
        dur = float((data.get("format") or {}).get("duration") or 0.0)
        return max(0.0, dur)
    except Exception:
        return 0.0


def probe_has_audio_stream(filepath: Path, ffprobe_bin: str | None = None) -> bool:
    probe = _resolve_ffprobe_bin(ffprobe_bin)
    if not probe or not filepath.is_file():
        return False
    try:
        out = subprocess.check_output(
            [probe, "-v", "error", "-select_streams", "a", "-show_entries", "stream=index", "-of", "json", str(filepath)],
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=_creationflags(),
            timeout=15,
        )
        data = json.loads(out)
        return bool(data.get("streams"))
    except Exception:
        return False


def probe_video_dimensions(filepath: Path, ffprobe_bin: str | None = None) -> tuple[int, int]:
    """Return `(width, height)` of the first video stream via ffprobe, or `(0, 0)` on failure."""
    probe = _resolve_ffprobe_bin(ffprobe_bin)
    if not probe or not filepath.is_file():
        return (0, 0)
    try:
        out = subprocess.check_output(
            [probe, "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "json", str(filepath)],
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=_creationflags(),
            timeout=15,
        )
        data = json.loads(out)
        streams = data.get("streams") or []
        if streams and isinstance(streams[0], dict):
            w = int(streams[0].get("width") or 0)
            h = int(streams[0].get("height") or 0)
            if w > 0 and h > 0:
                return (w, h)
        return (0, 0)
    except Exception:
        return (0, 0)


def synthesize_line_tts_to_file(
    text: str,
    voice: str,
    rate: int,
    out_path: Path,
) -> Path | None:
    """Best-effort TTS synthesis for a single dialogue line during MP4 export (with offline Windows SAPI5 fallback)."""
    clean = str(text or "").strip()
    if not clean:
        return None
    try:
        res = asyncio.run(synthesize_preview(text=clean, voice=voice, rate=rate))
        if res and res.get("ok") and res.get("audio_data_url"):
            data_url = str(res["audio_data_url"])
            if "," in data_url:
                header, b64 = data_url.split(",", 1)
                ext = ".wav" if "wav" in header else ".mp3"
                final_path = out_path.with_suffix(ext)
                final_path.write_bytes(base64.b64decode(b64))
                return final_path
    except Exception as exc:
        log_event("WARNING", f"导出单句主引擎配音失败，尝试离线兜底: {sanitize_log_text(str(exc))}")

    # Offline fallback: Windows native SAPI5 so exported MP4 still carries real voice audio without network/packages
    try:
        from backend.replay_studio.tts_proxy import synthesize_windows_sapi_wav

        sapi_path = synthesize_windows_sapi_wav(clean, out_path.with_suffix(".wav"), rate=rate)
        if sapi_path is not None:
            log_event("INFO", "导出单句配音已由 Windows 系统离线语音 (SAPI5) 兜底合成")
            return sapi_path
    except Exception as exc:
        log_event("WARNING", f"导出单句配音兜底失败: {sanitize_log_text(str(exc))}")
    return None


def _run_ffmpeg(cmd: list[str], cwd: Path, timeout: int = 300) -> None:
    proc = subprocess.run(
        cmd,
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=_creationflags(),
        timeout=timeout,
    )
    if proc.returncode != 0:
        safe_err = sanitize_log_text((proc.stderr or "").strip()[-240:])
        log_event("ERROR", f"音频混音 FFmpeg 失败 (code={proc.returncode}): {safe_err or '未知错误'}")
        raise RuntimeError("多轨音频混音失败，请点击「脱敏日志」查看详情。")


def build_mixed_audio_track(
    events: list[dict[str, Any]],
    bgm_segments: list[dict[str, Any]],
    total_duration: float,
    out_wav: Path,
    ffmpeg_bin: str,
    tmp_dir: Path,
) -> Path | None:
    """Mix arbitrary SFX/TTS events + looping BGM segments with fades into a single 44.1kHz stereo WAV.
    Returns None if there are no valid audio inputs at all.
    """
    valid_events = [e for e in events if e.get("path") and Path(e["path"]).is_file()]
    valid_bgms = [b for b in bgm_segments if b.get("path") and Path(b["path"]).is_file() and float(b.get("end_sec", 0)) > float(b.get("start_sec", 0))]
    if not valid_events and not valid_bgms:
        return None

    dur_sec = max(0.5, float(total_duration))

    # Step 1: Create clean stereo silence base track covering total_duration
    base_wav = tmp_dir / "mix_base.wav"
    _run_ffmpeg(
        [
            ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
            "-t", f"{dur_sec:.3f}", "-c:a", "pcm_s16le", str(base_wav),
        ],
        cwd=tmp_dir,
    )
    cur_mix = base_wav
    step_idx = 0

    # Step 2: Pre-render each BGM segment (optional slice/non-loop + volume + fade in/out) and mix onto cur_mix
    for b_idx, seg in enumerate(valid_bgms):
        s0 = max(0.0, float(seg.get("start_sec", 0.0)))
        s1 = min(dur_sec, float(seg.get("end_sec", dur_sec)))
        seg_len = s1 - s0
        if seg_len <= 0.15:
            continue
        clip_start = max(0.0, float(seg.get("clip_start_sec") or 0.0))
        clip_dur_raw = seg.get("clip_duration_sec")
        clip_dur = float(clip_dur_raw) if clip_dur_raw not in (None, "", 0, 0.0) else 0.0
        if clip_dur > 0.0:
            seg_len = min(seg_len, clip_dur)
        should_loop = seg.get("loop", True) is not False
        vol = max(0.02, min(1.5, float(seg.get("volume", 0.25))))
        fade = max(0.0, min(seg_len / 2.5, float(seg.get("fade_sec", 1.2))))
        delay_ms = int(round(s0 * 1000))
        bgm_filters = [f"atrim=0:{seg_len:.3f}", f"volume={vol:.3f}"]
        if fade > 0.05:
            bgm_filters.append(f"afade=t=in:st=0:d={fade:.3f}")
            bgm_filters.append(f"afade=t=out:st={max(0.0, seg_len - fade):.3f}:d={fade:.3f}")
        if delay_ms > 0:
            bgm_filters.append(f"adelay={delay_ms}|{delay_ms}")
        bgm_filters.append("aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo")

        step_idx += 1
        next_mix = tmp_dir / f"mix_step_{step_idx}.wav"
        fc = f"[1:a]{','.join(bgm_filters)}[b{b_idx}];[0:a][b{b_idx}]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[out]"
        bgm_input_args: list[str] = []
        if should_loop and clip_start <= 0.0:
            bgm_input_args.extend(["-stream_loop", "-1"])
        elif should_loop and clip_start > 0.0:
            bgm_input_args.extend(["-stream_loop", "-1", "-ss", f"{clip_start:.3f}"])
        elif clip_start > 0.0:
            bgm_input_args.extend(["-ss", f"{clip_start:.3f}"])
        _run_ffmpeg(
            [
                ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
                "-i", str(cur_mix),
                *bgm_input_args, "-i", str(seg["path"]),
                "-filter_complex", fc,
                "-map", "[out]", "-c:a", "pcm_s16le", str(next_mix),
            ],
            cwd=tmp_dir,
        )
        cur_mix = next_mix

    # Step 3: Batch-merge SFX & TTS events (<= 24 per FFmpeg invocation to keep filter graph compact)
    batch_size = 24
    for offset in range(0, len(valid_events), batch_size):
        batch = valid_events[offset : offset + batch_size]
        cmd = [ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error", "-i", str(cur_mix)]
        filter_parts: list[str] = []
        mix_labels = ["[0:a]"]
        for i, ev in enumerate(batch, start=1):
            cmd.extend(["-i", str(ev["path"])])
            delay_ms = max(0, int(round(float(ev.get("start_sec", 0.0)) * 1000)))
            vol = max(0.05, min(2.0, float(ev.get("volume", 1.0))))
            chain = f"[{i}:a]aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo,volume={vol:.3f}"
            if delay_ms > 0:
                chain += f",adelay={delay_ms}|{delay_ms}"
            chain += f"[e{i}]"
            filter_parts.append(chain)
            mix_labels.append(f"[e{i}]")

        filter_parts.append(
            f"{''.join(mix_labels)}amix=inputs={len(mix_labels)}:duration=first:dropout_transition=0:normalize=0,alimiter=limit=0.95[out]"
        )
        step_idx += 1
        next_mix = tmp_dir / f"mix_step_{step_idx}.wav"
        cmd.extend(["-filter_complex", ";".join(filter_parts), "-map", "[out]", "-c:a", "pcm_s16le", str(next_mix)])
        _run_ffmpeg(cmd, cwd=tmp_dir)
        cur_mix = next_mix

    shutil.copyfile(cur_mix, out_wav)
    return out_wav


def normalize_insert_video_clip(
    src_path: Path,
    out_mp4: Path,
    width: int,
    height: int,
    fps: int,
    with_audio: bool,
    ffmpeg_bin: str,
    tmp_dir: Path,
) -> Path:
    """Re-encode an inserted user video clip to match main theater stream params for lossless concat."""
    vf = f"scale={width}:{height}:force_original_aspect_ratio=decrease,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:black,setsar=1"
    cmd = [ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error", "-i", str(src_path)]
    has_a = with_audio and probe_has_audio_stream(src_path)
    if with_audio and not has_a:
        cmd.extend(["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100"])
        cmd.extend(["-map", "0:v:0", "-map", "1:a:0", "-shortest"])
    elif with_audio and has_a:
        cmd.extend(["-map", "0:v:0", "-map", "0:a:0", "-shortest"])
    else:
        cmd.extend(["-map", "0:v:0", "-an"])

    cmd.extend([
        "-vf", vf,
        "-r", str(fps),
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
    ])
    if with_audio:
        cmd.extend(["-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "2"])
    cmd.append(str(out_mp4))
    _run_ffmpeg(cmd, cwd=tmp_dir, timeout=300)
    return out_mp4
