from __future__ import annotations

from services.audio_player import SeamlessABPlayer
from services.diagnostics_service import export_diagnostics_zip, sanitize_diagnostic_text, sanitize_settings
from services.ffmpeg_service import (
    FFmpegNotFoundError,
    VideoProbeInfo,
    check_disk_space,
    check_ffmpeg_status,
    download_lgpl_ffmpeg,
    extract_audio_to_wav,
    find_gopro_raw_sidecar,
    get_user_ffmpeg_dir,
    mux_video_with_audio,
    open_in_file_manager,
    probe_video_info,
    reserve_unique_output_path,
    resolve_ffmpeg_binaries,
    set_custom_ffmpeg_dir,
)
from services.license_service import (
    LicenseOperationResult,
    LicenseService,
    compute_machine_id,
    decrypt_license_blob,
    encrypt_license_blob,
)
from services.settings_store import SettingsStore, get_app_data_dir
from services.updater_service import (
    ReleaseInfo,
    check_github_release,
    download_and_verify_release_asset,
    is_newer_version,
    parse_semver,
)
from services.watch_folder import WatchFolderService

__all__ = [
    "FFmpegNotFoundError",
    "LicenseOperationResult",
    "LicenseService",
    "ReleaseInfo",
    "SeamlessABPlayer",
    "SettingsStore",
    "VideoProbeInfo",
    "WatchFolderService",
    "check_disk_space",
    "check_ffmpeg_status",
    "check_github_release",
    "compute_machine_id",
    "decrypt_license_blob",
    "download_and_verify_release_asset",
    "download_lgpl_ffmpeg",
    "encrypt_license_blob",
    "export_diagnostics_zip",
    "extract_audio_to_wav",
    "find_gopro_raw_sidecar",
    "get_app_data_dir",
    "get_user_ffmpeg_dir",
    "is_newer_version",
    "mux_video_with_audio",
    "open_in_file_manager",
    "parse_semver",
    "probe_video_info",
    "reserve_unique_output_path",
    "resolve_ffmpeg_binaries",
    "sanitize_diagnostic_text",
    "sanitize_settings",
    "set_custom_ffmpeg_dir",
]
