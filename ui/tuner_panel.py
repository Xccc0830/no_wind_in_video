from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMessageBox,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from domain.models import CustomPreset, PresetKey, TunerOverrides, get_preset_config
from i18n.translator import tr


class ProTunerPanel(QFrame):
    """預設收合的專業調音師面板（含自訂預設檔管理、2x2 微調滑桿與 10 秒即時試聽）。"""

    overrides_changed = Signal(TunerOverrides)
    custom_presets_changed = Signal(list)
    preview_requested = Signal(str, float)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("TunerPanel")
        self._base_preset: PresetKey = "standard"
        self._custom_presets: list[CustomPreset] = []
        self._updating_ui: bool = False
        self._allow_custom_preset_save: bool = True

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        # 上方：自訂預設檔管理列
        preset_row = QHBoxLayout()
        preset_row.setSpacing(8)
        self._lbl_custom_preset = QLabel()
        preset_row.addWidget(self._lbl_custom_preset)

        self._preset_combo = QComboBox()
        self._preset_combo.setMinimumWidth(200)
        self._preset_combo.currentIndexChanged.connect(self._on_custom_preset_selected)
        preset_row.addWidget(self._preset_combo)

        self._btn_save_preset = QPushButton()
        self._btn_save_preset.clicked.connect(self._on_save_preset)
        preset_row.addWidget(self._btn_save_preset)

        self._btn_del_preset = QPushButton()
        self._btn_del_preset.clicked.connect(self._on_delete_preset)
        preset_row.addWidget(self._btn_del_preset)

        self._btn_reset = QPushButton()
        self._btn_reset.clicked.connect(self._on_reset_defaults)
        preset_row.addWidget(self._btn_reset)
        preset_row.addStretch(1)
        root.addLayout(preset_row)

        # 中央：2x2 調音滑桿
        grid = QGridLayout()
        grid.setHorizontalSpacing(20)
        grid.setVerticalSpacing(10)

        self._sl_hp, self._lbl_hp_title, self._lbl_hp = self._create_slider_cell(
            grid, 0, 0, 20, 140, 65, lambda v: f"{v} Hz"
        )
        self._sl_warmth, self._lbl_warmth_title, self._lbl_warmth = self._create_slider_cell(
            grid, 0, 1, -20, 100, 25, lambda v: f"{v / 10.0:+.1f} dB"
        )
        self._sl_clarity, self._lbl_clarity_title, self._lbl_clarity = self._create_slider_cell(
            grid, 1, 0, -20, 80, 20, lambda v: f"{v / 10.0:+.1f} dB"
        )
        self._sl_coherence, self._lbl_coherence_title, self._lbl_coherence = self._create_slider_cell(
            grid, 1, 1, 0, 100, 65, lambda v: f"{v}%"
        )
        root.addLayout(grid)

        # 底部：10 秒即時試聽列
        preview_row = QHBoxLayout()
        preview_row.setSpacing(8)
        self._lbl_preview_job = QLabel()
        preview_row.addWidget(self._lbl_preview_job)

        self._job_combo = QComboBox()
        self._job_combo.setMinimumWidth(240)
        preview_row.addWidget(self._job_combo, stretch=1)

        self._lbl_start_sec = QLabel()
        preview_row.addWidget(self._lbl_start_sec)
        self._start_spin = QDoubleSpinBox()
        self._start_spin.setRange(0.0, 36000.0)
        self._start_spin.setDecimals(1)
        self._start_spin.setSingleStep(5.0)
        preview_row.addWidget(self._start_spin)

        self._btn_preview = QPushButton()
        self._btn_preview.setObjectName("PrimaryBtn")
        self._btn_preview.clicked.connect(self._on_preview_clicked)
        preview_row.addWidget(self._btn_preview)

        self._preview_status = QLabel("")
        self._preview_status.setStyleSheet("color: #38BDF8; font-size: 12px;")
        preview_row.addWidget(self._preview_status)
        root.addLayout(preview_row)

        self.retranslate_ui()

    def _create_slider_cell(
        self,
        grid: QGridLayout,
        row: int,
        col: int,
        min_val: int,
        max_val: int,
        init_val: int,
        formatter: object,
    ) -> tuple[QSlider, QLabel, QLabel]:
        box = QWidget()
        vbox = QVBoxLayout(box)
        vbox.setContentsMargins(0, 0, 0, 0)
        vbox.setSpacing(4)

        top = QHBoxLayout()
        title_lbl = QLabel()
        top.addWidget(title_lbl)
        top.addStretch(1)
        val_lbl = QLabel()
        val_lbl.setStyleSheet("color: #34D399; font-weight: 700;")
        top.addWidget(val_lbl)
        vbox.addLayout(top)

        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setRange(min_val, max_val)
        slider.setValue(init_val)

        def _update_label(val: int) -> None:
            if callable(formatter):
                val_lbl.setText(str(formatter(val)))

        _update_label(init_val)
        slider.valueChanged.connect(_update_label)
        slider.valueChanged.connect(self._on_slider_changed)
        vbox.addWidget(slider)

        grid.addWidget(box, row, col)
        return slider, title_lbl, val_lbl

    def retranslate_ui(self) -> None:
        """依目前語系刷新面板內所有文字。"""
        self._lbl_custom_preset.setText(tr("tuner.lbl_custom_preset"))
        if self._preset_combo.count() > 0:
            self._preset_combo.setItemText(0, tr("tuner.combo_placeholder"))
        self._btn_save_preset.setText(tr("tuner.btn_save"))
        self._btn_del_preset.setText(tr("tuner.btn_delete"))
        self._btn_reset.setText(tr("tuner.btn_reset"))
        self._lbl_hp_title.setText(tr("tuner.sl_highpass"))
        self._lbl_warmth_title.setText(tr("tuner.sl_warmth"))
        self._lbl_clarity_title.setText(tr("tuner.sl_clarity"))
        self._lbl_coherence_title.setText(tr("tuner.sl_coherence"))
        self._lbl_preview_job.setText(tr("tuner.lbl_preview_job"))
        self._lbl_start_sec.setText(tr("tuner.lbl_start_sec"))
        self._start_spin.setSuffix(tr("tuner.unit_sec"))
        self._btn_preview.setText(tr("tuner.btn_preview"))
        self.set_allow_custom_preset_save(self._allow_custom_preset_save)

    def set_allow_custom_preset_save(self, allowed: bool) -> None:
        """依據 Free / Pro 授權權限控制自訂預設檔儲存與刪除。"""
        self._allow_custom_preset_save = allowed
        self._btn_save_preset.setEnabled(allowed)
        self._btn_del_preset.setEnabled(allowed)
        tip = "" if allowed else tr("app.pro_feature.tooltip")
        self._btn_save_preset.setToolTip(tip)
        self._btn_del_preset.setToolTip(tip)

    def set_base_preset(self, preset: PresetKey) -> None:
        self._base_preset = preset

    def set_custom_presets(self, presets: list[CustomPreset], active_name: str = "") -> None:
        self._custom_presets = list(presets)
        self._updating_ui = True
        try:
            self._preset_combo.clear()
            self._preset_combo.addItem(tr("tuner.combo_placeholder"), "")
            selected_idx = 0
            for idx, item in enumerate(self._custom_presets, start=1):
                self._preset_combo.addItem(item.name, item.name)
                if active_name and item.name == active_name:
                    selected_idx = idx
            self._preset_combo.setCurrentIndex(selected_idx)
        finally:
            self._updating_ui = False

    def set_overrides(self, overrides: TunerOverrides) -> None:
        ov = overrides.clamped()
        self._updating_ui = True
        try:
            self._sl_hp.setValue(int(round(ov.highpass_hz)))
            self._sl_warmth.setValue(int(round(ov.exhaust_warmth_db * 10.0)))
            self._sl_clarity.setValue(int(round(ov.engine_clarity_db * 10.0)))
            self._sl_coherence.setValue(int(round(ov.coherence_strength * 100.0)))
        finally:
            self._updating_ui = False

    def current_overrides(self) -> TunerOverrides:
        return TunerOverrides(
            highpass_hz=float(self._sl_hp.value()),
            exhaust_warmth_db=float(self._sl_warmth.value()) / 10.0,
            engine_clarity_db=float(self._sl_clarity.value()) / 10.0,
            coherence_strength=float(self._sl_coherence.value()) / 100.0,
        ).clamped()

    def set_job_choices(self, items: list[tuple[str, str]]) -> None:
        """更新可選試聽影片列表，items 為 [(job_id, display_name), ...]。"""
        prev_id = str(self._job_combo.currentData() or "")
        self._job_combo.clear()
        target_idx = 0
        for idx, (job_id, label) in enumerate(items):
            self._job_combo.addItem(label, job_id)
            if job_id == prev_id:
                target_idx = idx
        if items:
            self._job_combo.setCurrentIndex(target_idx)
        self._btn_preview.setEnabled(bool(items))

    def set_preview_busy(self, busy: bool, message: str = "") -> None:
        self._btn_preview.setEnabled(not busy and self._job_combo.count() > 0)
        self._preview_status.setText(message)

    def _on_slider_changed(self) -> None:
        if self._updating_ui:
            return
        self.overrides_changed.emit(self.current_overrides())

    def _on_custom_preset_selected(self, index: int) -> None:
        if self._updating_ui or index <= 0:
            return
        name = str(self._preset_combo.currentData() or "")
        for preset in self._custom_presets:
            if preset.name == name:
                self.set_overrides(preset.overrides)
                self.overrides_changed.emit(preset.overrides)
                break

    def _on_save_preset(self) -> None:
        if not self._allow_custom_preset_save:
            return
        name, ok = QInputDialog.getText(
            self,
            tr("tuner.save_title"),
            tr("tuner.save_prompt"),
        )
        if not ok:
            return
        clean_name = name.strip()
        if not clean_name:
            return
        new_item = CustomPreset(
            name=clean_name,
            base_preset=self._base_preset,
            overrides=self.current_overrides(),
        )
        updated = [p for p in self._custom_presets if p.name != clean_name]
        updated.append(new_item)
        self.set_custom_presets(updated, active_name=clean_name)
        self.custom_presets_changed.emit(updated)

    def _on_delete_preset(self) -> None:
        if not self._allow_custom_preset_save:
            return
        name = str(self._preset_combo.currentData() or "")
        if not name:
            return
        reply = QMessageBox.question(
            self,
            tr("tuner.delete_title"),
            tr("tuner.delete_confirm", name=name),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        updated = [p for p in self._custom_presets if p.name != name]
        self.set_custom_presets(updated, active_name="")
        self.custom_presets_changed.emit(updated)

    def _on_reset_defaults(self) -> None:
        defaults = get_preset_config(self._base_preset).default_tuner_overrides()
        self.set_overrides(defaults)
        self.overrides_changed.emit(defaults)

    def _on_preview_clicked(self) -> None:
        job_id = str(self._job_combo.currentData() or "")
        if not job_id:
            return
        self.preview_requested.emit(job_id, float(self._start_spin.value()))
