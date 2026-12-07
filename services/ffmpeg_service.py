from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from domain.app_meta import APP_NAME, FFMPEG_LGPL_WIN64_URL
from domain.models import ExportMode

_OUTPUT_PATH_LOCK = threading.Lock()
_RESERVED_OUTPUT_PATHS: set[Path] = set()
_CUSTOM_FFMPEG_DIR: str = ""


class FFmpegNotFoundError(FileNotFoundError):
    """找不到可用的 ffmpeg 或 ffprobe 執行檔。"""


class FFmpegCancelledError(Exception):
    """FFmpeg 執行過程遭使用者中斷。"""


@dataclass(frozen=True, slots=True)
class VideoProbeInfo:
    """透過 ffprobe 取得的影片結構資訊。"""

    duration_sec: float
    has_data_stream: bool
    audio_sample_rate: int
    audio_channels: int


def get_user_ffmpeg_dir() -> Path:
    """取得使用者本地 FFmpeg LGPL 安裝目錄（%LOCALAPPDATA%/WindCutStudio/bin）。"""
    local_app = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app:
        return Path(local_app) / "WindCutStudio" / "bin"
    return Path.home() / ".local" / "share" / "WindCutStudio" / "bin"


def set_custom_ffmpeg_dir(folder: str) -> None:
    """設定全域自訂 FFmpeg 搜尋資料夾。"""
    global _CUSTOM_FFMPEG_DIR
    _CUSTOM_FFMPEG_DIR = folder.strip()


def _creation_flags() -> int:
    """在 Windows 環境隱藏 FFmpeg 命令列閃現視窗。"""
    if sys.platform == "win32":
        return int(getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
    return 0


def _resolve_single_binary(name: str, custom_dir: str = "") -> str:
    """依序從自訂資料夾、_MEIPASS、專案 bin/、%LOCALAPPDATA%/WindCutStudio/bin 與 PATH 搜尋執行檔。"""
    exe_names = [f"{name}.exe", name] if sys.platform == "win32" else [name, f"{name}.exe"]
    search_roots: list[Path] = []

    effective_custom = custom_dir.strip() or _CUSTOM_FFMPEG_DIR
    if effective_custom:
        cpath = Path(effective_custom)
        search_roots.append(cpath)
        search_roots.append(cpath / "bin")

    meipass = getattr(sys, "_MEIPASS", None)
    if isinstance(meipass, str) and meipass:
        search_roots.append(Path(meipass) / "bin")
        search_roots.append(Path(meipass))

    project_root = Path(__file__).resolve().parent.parent
    search_roots.append(project_root / "bin")
    search_roots.append(get_user_ffmpeg_dir())

    for root in search_roots:
        for exe in exe_names:
            candidate = root / exe
            if candidate.is_file():
                return str(candidate)

    found = shutil.which(name)
    if found:
        return found

    raise FFmpegNotFoundError(
        f"找不到 {name} 執行檔。請透過啟動精靈下載 LGPL 版 FFmpeg、放入專案 bin/，或加入系統 PATH。"
    )


def resolve_ffmpeg_binaries(custom_dir: str = "") -> tuple[str, str]:
    """回傳 (ffmpeg_path, ffprobe_path)。"""
    return (
        _resolve_single_binary("ffmpeg", custom_dir=custom_dir),
        _resolve_single_binary("ffprobe", custom_dir=custom_dir),
    )


def check_ffmpeg_status(custom_dir: str = "") -> tuple[bool, str, str]:
    """檢測 FFmpeg 可用性，回傳 (是否可用, 執行檔路徑, 版本摘要或錯誤訊息)。"""
    try:
        ffmpeg_path, _ = resolve_ffmpeg_binaries(custom_dir=custom_dir)
    except FFmpegNotFoundError as exc:
        return False, "", str(exc)

    try:
        res = subprocess.run(
            [ffmpeg_path, "-version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=_creation_flags(),
            timeout=5.0,
            check=False,
        )
        first_line = (res.stdout or "").splitlines()[0] if res.stdout else "FFmpeg 已就緒"
        return True, ffmpeg_path, first_line.strip()
    except Exception as exc:
        return False, ffmpeg_path, str(exc)


def download_lgpl_ffmpeg(
    progress_cb: Callable[[int], None] | None = None,
    target_dir: Path | None = None,
) -> Path:
    """從官方 LGPL 共享建置下載 FFmpeg / FFprobe 至本地目錄（無 GPL 捆綁風險）。"""
    dest_dir = target_dir or get_user_ffmpeg_dir()
    dest_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="windcut_ffmpeg_dl_") as tmp_dir:
        tmp_path = Path(tmp_dir)
        zip_path = tmp_path / "ffmpeg_lgpl.zip"

        req = urllib.request.Request(
            FFMPEG_LGPL_WIN64_URL,
            headers={"User-Agent": f"{APP_NAME}/2.0"},
        )
        with urllib.request.urlopen(req, timeout=30.0) as resp, zip_path.open("wb") as out_fp:
            total_hdr = resp.headers.get("Content-Length")
            total_bytes = int(total_hdr) if total_hdr and total_hdr.isdigit() else 0
            downloaded = 0
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                out_fp.write(chunk)
                downloaded += len(chunk)
                if progress_cb is not None and total_bytes > 0:
                    pct = min(90, int((downloaded / total_bytes) * 90))
                    progress_cb(pct)

        if progress_cb is not None:
            progress_cb(92)

        with zipfile.ZipFile(zip_path, "r") as zf:
            for member in zf.infolist():
                if member.is_dir():
                    continue
                basename = Path(member.filename).name
                low = basename.lower()
                # 僅擷取 bin 目錄內的 ffmpeg/ffprobe 與其 LGPL 共享 .dll
                if low in ("ffmpeg.exe", "ffprobe.exe", "ffmpeg", "ffprobe") or low.endswith(".dll"):
                    out_file = dest_dir / basename
                    tmp_file = dest_dir / f".{basename}.dl.tmp"
                    with zf.open(member) as src, tmp_file.open("wb") as dst:
                        shutil.copyfileobj(src, dst)
                    os.replace(tmp_file, out_file)

        if progress_cb is not None:
            progress_cb(100)

    return dest_dir


def open_in_file_manager(target: Path) -> None:
    """在系統檔案總管中顯示檔案位置（跨平台支援 Windows / Linux / macOS）。"""
    if sys.platform == "win32":
        if target.is_file():
            subprocess.Popen(["explorer", "/select,", str(target)])
        else:
            os.startfile(str(target.parent))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", str(target)])
    else:
        folder = target.parent if target.is_file() else target
        subprocess.Popen(["xdg-open", str(folder)])


def find_gopro_raw_sidecar(video_path: Path) -> Path | None:
    """自動偵測同目錄 GoPro RAW .WAV 側錄無損音檔並優先接管。"""
    stem = video_path.stem
    parent = video_path.parent
    candidates = [
        parent / f"{stem}.WAV",
        parent / f"{stem}.wav",
    ]
    for cand in candidates:
        if cand.is_file() and cand.stat().st_size > 44:
            return cand
    return None


def check_disk_space(target_dir: Path, required_bytes: int) -> None:
    """執行輸出磁碟剩餘空間預檢。"""
    target_dir.mkdir(parents=True, exist_ok=True)
    usage = shutil.disk_usage(str(target_dir))
    if usage.free < required_bytes:
        need_mb = required_bytes / (1024 * 1024)
        free_mb = usage.free / (1024 * 1024)
        raise OSError(
            f"目標磁碟空間不足：預估需要 {need_mb:.0f} MB，目前僅剩 {free_mb:.0f} MB。"
        )


def reserve_unique_output_path(input_path: Path, export_mode: ExportMode) -> Path:
    """使用執行緒鎖預約不重複的輸出檔名（_WindCut.mp4 / _WindCut_2.mp4），避免平行撞檔。"""
    suffix = ".wav" if export_mode == "audio_wav_only" else ".mp4"
    parent = input_path.parent
    stem = input_path.stem

    with _OUTPUT_PATH_LOCK:
        index = 1
        while True:
            tag = "_WindCut" if index == 1 else f"_WindCut_{index}"
            candidate = parent / f"{stem}{tag}{suffix}"
            resolved = candidate.resolve()
            if not candidate.exists() and resolved not in _RESERVED_OUTPUT_PATHS:
                _RESERVED_OUTPUT_PATHS.add(resolved)
                return candidate
            index += 1


def release_reserved_output_path(output_path: Path) -> None:
    """釋放不再使用的預約輸出路徑。"""
    with _OUTPUT_PATH_LOCK:
        _RESERVED_OUTPUT_PATHS.discard(output_path.resolve())


def _run_interruptible(
    cmd: list[str],
    cancel_event: threading.Event | None = None,
) -> subprocess.CompletedProcess[str]:
    """執行外部指令並支援透過 threading.Event 即時安全終止。"""
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=_creation_flags(),
    )
    try:
        while proc.poll() is None:
            if cancel_event is not None and cancel_event.is_set():
                proc.terminate()
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=2.0)
                raise FFmpegCancelledError("FFmpeg 作業已依使用者要求取消")
            time.sleep(0.08)

        stdout_text, stderr_text = proc.communicate()
        return subprocess.CompletedProcess(
            args=cmd,
            returncode=proc.returncode,
            stdout=stdout_text,
            stderr=stderr_text,
        )
    except Exception:
        if proc.poll() is None:
            proc.kill()
        raise


def probe_video_info(video_path: Path) -> VideoProbeInfo:
    """透過 ffprobe 讀取影片時長、GPMF 遙測資料軌與音訊格式。"""
    _, ffprobe = resolve_ffmpeg_binaries()
    cmd = [
        ffprobe,
        "-v",
        "quiet",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(video_path),
    ]
    res = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=_creation_flags(),
        check=False,
    )
    if res.returncode != 0:
        raise RuntimeError(f"無法解析媒體資訊：{video_path.name}\n{res.stderr.strip()}")

    data = json.loads(res.stdout or "{}")
    fmt = data.get("format", {})
    duration = float(fmt.get("duration", 0.0) or 0.0)
    streams = data.get("streams", [])
    has_data = False
    sr = 48000
    channels = 2

    if isinstance(streams, list):
        for st in streams:
            if not isinstance(st, dict):
                continue
            ctype = str(st.get("codec_type", ""))
            if ctype == "data":
                has_data = True
            elif ctype == "audio":
                sr = int(st.get("sample_rate", 48000) or 48000)
                channels = int(st.get("channels", 2) or 2)
                if duration <= 0.0:
                    duration = float(st.get("duration", 0.0) or 0.0)

    return VideoProbeInfo(
        duration_sec=max(0.0, duration),
        has_data_stream=has_data,
        audio_sample_rate=sr,
        audio_channels=max(1, channels),
    )


def extract_audio_to_wav(
    source_path: Path,
    dest_wav_path: Path,
    start_sec: float | None = None,
    duration_sec: float | None = None,
    sample_rate: int = 48000,
    cancel_event: threading.Event | None = None,
) -> None:
    """從影片或 GoPro RAW .WAV 抽取標準化 48kHz 24-bit PCM WAV 至暫存檔（支援區段截取與原子替換）。"""
    ffmpeg, _ = resolve_ffmpeg_binaries()
    dest_wav_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_wav_path.with_name(f".{dest_wav_path.stem}.extract.tmp.wav")

    cmd: list[str] = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error"]
    if start_sec is not None and start_sec > 0.0:
        cmd.extend(["-ss", f"{start_sec:.3f}"])
    cmd.extend(["-i", str(source_path)])
    if duration_sec is not None and duration_sec > 0.0:
        cmd.extend(["-t", f"{duration_sec:.3f}"])
    cmd.extend(
        [
            "-vn",
            "-acodec",
            "pcm_s24le",
            "-ar",
            str(sample_rate),
            "-ac",
            "2",
            str(tmp_path),
        ]
    )

    try:
        res = _run_interruptible(cmd, cancel_event=cancel_event)
        if res.returncode != 0:
            raise RuntimeError(f"音訊抽取失敗：{res.stderr.strip()}")
        os.replace(tmp_path, dest_wav_path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def mux_video_with_audio(
    input_video_path: Path,
    enhanced_wav_path: Path,
    output_mp4_path: Path,
    keep_original_track: bool = False,
    preserve_telemetry: bool = True,
    max_duration_sec: float | None = None,
    cancel_event: threading.Event | None = None,
) -> bool:
    """無損封裝影像 (-c:v copy) 與強化音軌 (AAC 320k)，嘗試保留 GoPro GPMF 遙測軌並以原子寫入輸出。

    回傳實際是否成功保留遙測軌。
    """
    ffmpeg, _ = resolve_ffmpeg_binaries()
    output_mp4_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_mp4_path = output_mp4_path.with_name(f".{output_mp4_path.stem}.mux.tmp.mp4")

    def _build_cmd(with_telemetry: bool) -> list[str]:
        cmd: list[str] = [
            ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(input_video_path),
            "-i",
            str(enhanced_wav_path),
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
        ]
        if keep_original_track:
            cmd.extend(["-map", "0:a:0?"])
        if with_telemetry:
            cmd.extend(["-map", "0:d?", "-copy_unknown", "-c:d", "copy"])

        cmd.extend(["-c:v", "copy", "-c:a:0", "aac", "-b:a:0", "320k"])
        if keep_original_track:
            cmd.extend(["-c:a:1", "aac", "-b:a:1", "192k"])
        if max_duration_sec is not None and max_duration_sec > 0.0:
            cmd.extend(["-t", f"{max_duration_sec:.3f}", "-shortest"])
        cmd.extend(["-movflags", "+faststart", str(tmp_mp4_path)])
        return cmd

    telemetry_ok = False
    try:
        if preserve_telemetry:
            res = _run_interruptible(_build_cmd(with_telemetry=True), cancel_event=cancel_event)
            if res.returncode == 0:
                telemetry_ok = True
            else:
                if tmp_mp4_path.exists():
                    tmp_mp4_path.unlink()
                res_fb = _run_interruptible(_build_cmd(with_telemetry=False), cancel_event=cancel_event)
                if res_fb.returncode != 0:
                    raise RuntimeError(f"影片封裝失敗：{res_fb.stderr.strip()}")
                telemetry_ok = False
        else:
            res = _run_interruptible(_build_cmd(with_telemetry=False), cancel_event=cancel_event)
            if res.returncode != 0:
                raise RuntimeError(f"影片封裝失敗：{res.stderr.strip()}")
            telemetry_ok = False

        os.replace(tmp_mp4_path, output_mp4_path)
        return telemetry_ok
    finally:
        if tmp_mp4_path.exists():
            try:
                tmp_mp4_path.unlink()
            except OSError:
                pass
