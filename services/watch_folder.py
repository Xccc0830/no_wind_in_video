from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Signal

VIDEO_EXTENSIONS: frozenset[str] = frozenset({".mp4", ".mov", ".mkv", ".avi", ".m4v"})


class WatchFolderService(QObject):
    """雙重靜止檢測監控資料夾服務（每 2.5 秒掃描，檔案大小與修改時間連續兩次一致才觸發）。"""

    file_ready = Signal(Path)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._watch_dir: Path | None = None
        self._timer = QTimer(self)
        self._timer.setInterval(2500)
        self._timer.timeout.connect(self._scan)
        # 記錄每個候選檔案上一次掃描的 (size, mtime_ns)
        self._snapshots: dict[Path, tuple[int, int]] = {}
        self._dispatched: set[Path] = set()

    @property
    def is_running(self) -> bool:
        return self._timer.isActive()

    @property
    def watch_dir(self) -> Path | None:
        return self._watch_dir

    def start(self, folder: Path) -> None:
        """啟動監控指定資料夾。"""
        self._watch_dir = folder
        self._snapshots.clear()
        self._dispatched.clear()
        if folder.is_dir():
            # 先將現有已完成檔案標記為已存在，避免啟動當下把舊檔全部當成新拖入
            for entry in folder.iterdir():
                if self._is_candidate_video(entry):
                    try:
                        st = entry.stat()
                        self._snapshots[entry.resolve()] = (st.st_size, st.st_mtime_ns)
                        self._dispatched.add(entry.resolve())
                    except OSError:
                        pass
            self._timer.start()

    def stop(self) -> None:
        """停止監控資料夾。"""
        self._timer.stop()
        self._snapshots.clear()

    @staticmethod
    def _is_candidate_video(path: Path) -> bool:
        if not path.is_file():
            return False
        name = path.name
        if name.startswith(".") or ".tmp" in name.lower():
            return False
        if "_windcut" in path.stem.lower():
            return False
        return path.suffix.lower() in VIDEO_EXTENSIONS

    def _scan(self) -> None:
        if self._watch_dir is None or not self._watch_dir.is_dir():
            return

        seen_now: set[Path] = set()
        for entry in self._watch_dir.iterdir():
            if not self._is_candidate_video(entry):
                continue
            resolved = entry.resolve()
            seen_now.add(resolved)
            if resolved in self._dispatched:
                continue

            try:
                st = entry.stat()
            except OSError:
                continue

            sig = (st.st_size, st.st_mtime_ns)
            if st.st_size <= 0:
                continue

            prev = self._snapshots.get(resolved)
            if prev is None:
                # 第一次看到，先記錄狀態等待下一次 2.5 秒確認靜止
                self._snapshots[resolved] = sig
            elif prev == sig:
                # 連續兩次掃描大小與修改時間完全一致，確認寫入完畢
                self._dispatched.add(resolved)
                self.file_ready.emit(entry)
            else:
                # 檔案仍在拷貝寫入中，更新快照
                self._snapshots[resolved] = sig

        # 清理已移除的檔案快照
        stale = [p for p in self._snapshots if p not in seen_now]
        for p in stale:
            self._snapshots.pop(p, None)
            self._dispatched.discard(p)
