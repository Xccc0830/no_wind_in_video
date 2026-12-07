from __future__ import annotations

import os

# 必須在匯入 numpy / scipy / ui 之前設定 BLAS 執行緒節流，避免多核心平行處理互搶 CPU
os.environ.setdefault("OMP_NUM_THREADS", "2")
os.environ.setdefault("OPENBLAS_NUM_THREADS", "2")
os.environ.setdefault("MKL_NUM_THREADS", "2")
os.environ.setdefault("NUMEXPR_NUM_THREADS", "2")

import json
import sys
import traceback
from datetime import datetime
from pathlib import Path
from types import TracebackType

from PySide6.QtGui import QIcon
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMessageBox

from services.settings_store import get_app_data_dir
from ui.main_window import MainWindow

IPC_SERVER_NAME = "WindCutStudioV2_SingleInstance_IPC"


def _resolve_icon_path() -> Path | None:
    """尋找已產生的應用程式圖示。"""
    roots: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if isinstance(meipass, str) and meipass:
        roots.append(Path(meipass) / "assets")
    roots.append(Path(__file__).resolve().parent / "assets")

    for root in roots:
        for name in ("windcut.ico", "windcut.png"):
            cand = root / name
            if cand.is_file():
                return cand
    return None


def _install_global_excepthook() -> None:
    """掛載全域例外攔截器，將未預期錯誤寫入 windcut.log 並跳出友善視窗。"""
    log_path = get_app_data_dir() / "windcut.log"

    def _excepthook(
        exc_type: type[BaseException],
        exc_value: BaseException,
        exc_tb: TracebackType | None,
    ) -> None:
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        tb_text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        entry = f"\n[{timestamp}] 未預期錯誤\n{tb_text}\n"
        try:
            with log_path.open("a", encoding="utf-8") as fp:
                fp.write(entry)
        except OSError:
            pass

        app = QApplication.instance()
        if app is not None:
            QMessageBox.critical(
                None,
                "WindCut Studio 發生未預期錯誤",
                f"程式執行時遇到未預期錯誤，詳細資訊已記錄至：\n{log_path}\n\n錯誤摘要：{exc_value}",
            )
        else:
            sys.stderr.write(entry)

    sys.excepthook = _excepthook


def _try_send_to_existing_instance(paths: list[str]) -> bool:
    """嘗試連線至既有主實例並傳送檔案路徑，成功回傳 True。"""
    socket = QLocalSocket()
    socket.connectToServer(IPC_SERVER_NAME)
    if not socket.waitForConnected(400):
        return False
    payload = json.dumps({"files": paths}, ensure_ascii=False).encode("utf-8")
    socket.write(payload)
    socket.flush()
    socket.waitForBytesWritten(800)
    socket.disconnectFromServer()
    return True


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("WindCut Studio")
    app.setApplicationVersion("2.0.0")
    _install_global_excepthook()

    icon_path = _resolve_icon_path()
    if icon_path is not None:
        app.setWindowIcon(QIcon(str(icon_path)))

    cli_files = [arg for arg in sys.argv[1:] if arg and not arg.startswith("-")]
    if _try_send_to_existing_instance(cli_files):
        return 0

    # 清除可能殘留的異常結束 socket 節點
    QLocalServer.removeServer(IPC_SERVER_NAME)
    ipc_server = QLocalServer(app)
    ipc_server.listen(IPC_SERVER_NAME)

    window = MainWindow(initial_files=cli_files)
    if icon_path is not None:
        window.setWindowIcon(QIcon(str(icon_path)))

    def _on_new_ipc_connection() -> None:
        while ipc_server.hasPendingConnections():
            conn = ipc_server.nextPendingConnection()
            if conn is None:
                continue
            if conn.waitForReadyRead(800):
                raw = bytes(conn.readAll().data())
                try:
                    data = json.loads(raw.decode("utf-8"))
                    if isinstance(data, dict) and isinstance(data.get("files"), list):
                        incoming = [str(p) for p in data["files"] if isinstance(p, str)]
                        window.enqueue_external_files(incoming)
                except (UnicodeDecodeError, ValueError):
                    pass
            conn.disconnectFromServer()
            conn.deleteLater()

    ipc_server.newConnection.connect(_on_new_ipc_connection)
    window.show()
    window.maybe_show_onboarding()
    return int(app.exec())


if __name__ == "__main__":
    raise SystemExit(main())
