from __future__ import annotations

import hashlib
import json
import os
import re
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from domain.app_meta import APP_NAME, APP_VERSION, GITHUB_REPO_FULL


@dataclass(frozen=True, slots=True)
class ReleaseInfo:
    """GitHub 最新發行版本中繼資料。"""

    version: str
    tag_name: str
    body: str
    html_url: str
    installer_url: str
    installer_name: str
    sha256_url: str


def parse_semver(version_str: str) -> tuple[int, int, int]:
    """將版本字串（如 v2.1.0 或 2.0.0-beta）正規化為 (major, minor, patch)。"""
    cleaned = version_str.strip().lstrip("vV")
    core = re.split(r"[-+]", cleaned, maxsplit=1)[0]
    parts = core.split(".")
    nums: list[int] = []
    for p in parts[:3]:
        digits = re.match(r"^(\d+)", p.strip())
        nums.append(int(digits.group(1)) if digits else 0)
    while len(nums) < 3:
        nums.append(0)
    return nums[0], nums[1], nums[2]


def is_newer_version(remote_tag: str, current_version: str = APP_VERSION) -> bool:
    """判斷遠端版本號是否高於目前安裝版本。"""
    return parse_semver(remote_tag) > parse_semver(current_version)


def check_github_release(timeout_sec: float = 6.0) -> ReleaseInfo | None:
    """非同步／背景查詢 GitHub Releases API；斷網、逾時或限流時靜默回傳 None。"""
    url = f"https://api.github.com/repos/{GITHUB_REPO_FULL}/releases/latest"
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"{APP_NAME}/{APP_VERSION}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        data = json.loads(raw)
        if not isinstance(data, dict):
            return None
        tag_name = str(data.get("tag_name", "")).strip()
        if not tag_name or not is_newer_version(tag_name, APP_VERSION):
            return None

        installer_url = ""
        installer_name = ""
        sha256_url = ""
        assets = data.get("assets", [])
        if isinstance(assets, list):
            for item in assets:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name", ""))
                dl_url = str(item.get("browser_download_url", ""))
                if name.lower().endswith(".exe") and not installer_url:
                    installer_url = dl_url
                    installer_name = name
                elif name.upper() == "SHA256SUMS.TXT":
                    sha256_url = dl_url

        return ReleaseInfo(
            version=tag_name.lstrip("vV"),
            tag_name=tag_name,
            body=str(data.get("body", "") or ""),
            html_url=str(data.get("html_url", "") or ""),
            installer_url=installer_url,
            installer_name=installer_name,
            sha256_url=sha256_url,
        )
    except Exception:
        return None


def download_and_verify_release_asset(
    release: ReleaseInfo,
    dest_dir: Path,
    progress_cb: Callable[[int], None] | None = None,
) -> Path:
    """下載更新安裝程式並驗證 SHA256SUMS.txt 雜湊完整性。"""
    if not release.installer_url or not release.installer_name:
        raise RuntimeError("此發行版本未附帶可下載的 Windows 安裝程式檔案。")

    dest_dir.mkdir(parents=True, exist_ok=True)
    target_path = dest_dir / release.installer_name
    tmp_path = dest_dir / f".{release.installer_name}.part"

    req = urllib.request.Request(
        release.installer_url,
        headers={"User-Agent": f"{APP_NAME}/{APP_VERSION}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30.0) as resp, tmp_path.open("wb") as fp:
            total_hdr = resp.headers.get("Content-Length")
            total_bytes = int(total_hdr) if total_hdr and total_hdr.isdigit() else 0
            downloaded = 0
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                fp.write(chunk)
                downloaded += len(chunk)
                if progress_cb is not None and total_bytes > 0:
                    progress_cb(min(92, int((downloaded / total_bytes) * 92)))

        # 若 Release 附帶 SHA256SUMS.txt，強制進行完整性雜湊驗證
        if release.sha256_url:
            sha_req = urllib.request.Request(
                release.sha256_url,
                headers={"User-Agent": f"{APP_NAME}/{APP_VERSION}"},
            )
            with urllib.request.urlopen(sha_req, timeout=10.0) as s_resp:
                sums_text = s_resp.read().decode("utf-8-sig", errors="replace")

            expected_hash = ""
            for line in sums_text.splitlines():
                parts = line.strip().split()
                if len(parts) >= 2 and parts[-1].lower() == release.installer_name.lower():
                    expected_hash = parts[0].lower()
                    break

            if expected_hash:
                digest = hashlib.sha256()
                with tmp_path.open("rb") as verify_fp:
                    for blk in iter(lambda: verify_fp.read(65536), b""):
                        digest.update(blk)
                actual_hash = digest.hexdigest().lower()
                if actual_hash != expected_hash:
                    raise ValueError(
                        f"SHA-256 校驗不符（預期 {expected_hash[:12]}...，實際 {actual_hash[:12]}...），已中止安裝。"
                    )

        os.replace(tmp_path, target_path)
        if progress_cb is not None:
            progress_cb(100)
        return target_path
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
