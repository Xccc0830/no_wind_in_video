from __future__ import annotations

from ui.about_dialog import AboutDialog, UpdateDialog
from ui.license_dialog import LicenseDialog
from ui.main_window import MainWindow
from ui.onboarding_dialog import OnboardingDialog
from ui.scope_widget import StudioAudioScopeWidget
from ui.theme import DARK_WORKSTATION_QSS
from ui.tuner_panel import ProTunerPanel
from ui.video_monitor import VideoMonitorWidget

__all__ = [
    "DARK_WORKSTATION_QSS",
    "AboutDialog",
    "LicenseDialog",
    "MainWindow",
    "OnboardingDialog",
    "ProTunerPanel",
    "StudioAudioScopeWidget",
    "UpdateDialog",
    "VideoMonitorWidget",
]
