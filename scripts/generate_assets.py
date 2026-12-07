from __future__ import annotations

import os
import sys
from pathlib import Path

from PIL import Image
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)
from PySide6.QtWidgets import QApplication


def _render_logo_image(size: int) -> Image.Image:
    """使用 PySide6 QPainter 向量繪製深海藍＋破風弧線＋翡翠綠聲浪標誌，並轉為 Pillow RGBA Image。"""
    qimg = QImage(size, size, QImage.Format.Format_RGBA8888)
    qimg.fill(Qt.GlobalColor.transparent)

    painter = QPainter(qimg)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    margin = size * 0.04
    card_rect = QRectF(margin, margin, size - 2 * margin, size - 2 * margin)
    radius = size * 0.22

    # 深海藍漸層圓角底板
    bg_grad = QLinearGradient(0.0, 0.0, float(size), float(size))
    bg_grad.setColorAt(0.0, QColor("#0B1628"))
    bg_grad.setColorAt(0.55, QColor("#0F233F"))
    bg_grad.setColorAt(1.0, QColor("#091422"))
    painter.setPen(QPen(QColor("#23486E"), max(1.5, size * 0.02)))
    painter.setBrush(bg_grad)
    painter.drawRoundedRect(card_rect, radius, radius)

    # 微弱環境光暈
    glow = QRadialGradient(size * 0.62, size * 0.45, size * 0.48)
    glow.setColorAt(0.0, QColor(16, 185, 129, 55))
    glow.setColorAt(1.0, QColor(16, 185, 129, 0))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(glow)
    painter.drawRoundedRect(card_rect, radius, radius)

    # 破風弧線（青藍色流線）
    wind_pen = QPen(QColor("#38BDF8"), max(2.0, size * 0.055), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
    painter.setPen(wind_pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)

    arc1 = QPainterPath()
    arc1.moveTo(size * 0.16, size * 0.34)
    arc1.cubicTo(size * 0.36, size * 0.18, size * 0.56, size * 0.20, size * 0.80, size * 0.28)
    painter.drawPath(arc1)

    wind_pen2 = QPen(QColor(56, 189, 248, 175), max(1.5, size * 0.036), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
    painter.setPen(wind_pen2)
    arc2 = QPainterPath()
    arc2.moveTo(size * 0.14, size * 0.48)
    arc2.cubicTo(size * 0.34, size * 0.36, size * 0.52, size * 0.38, size * 0.72, size * 0.42)
    painter.drawPath(arc2)

    # 翡翠綠車輛聲浪波形柱
    bar_grad = QLinearGradient(0.0, size * 0.45, 0.0, size * 0.86)
    bar_grad.setColorAt(0.0, QColor("#34D399"))
    bar_grad.setColorAt(1.0, QColor("#059669"))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(bar_grad)

    heights = [0.16, 0.28, 0.40, 0.32, 0.44, 0.26, 0.18]
    n_bars = len(heights)
    bar_w = size * 0.058
    gap = size * 0.032
    total_w = n_bars * bar_w + (n_bars - 1) * gap
    start_x = (size - total_w) * 0.52
    base_y = size * 0.82

    for idx, h_frac in enumerate(heights):
        bh = size * h_frac
        bx = start_x + idx * (bar_w + gap)
        by = base_y - bh
        painter.drawRoundedRect(QRectF(bx, by, bar_w, bh), bar_w * 0.45, bar_w * 0.45)

    # 破風高光點
    painter.setBrush(QColor("#F0FDF4"))
    painter.drawEllipse(QPointF(size * 0.80, size * 0.28), size * 0.025, size * 0.025)

    painter.end()

    raw_bytes = bytes(qimg.constBits())
    return Image.frombytes("RGBA", (size, size), raw_bytes)


def _create_wizard_banner(logo_png: Image.Image) -> Image.Image:
    """建立 Inno Setup 左側直式橫幅 (164x314 BMP)。"""
    banner = Image.new("RGB", (164, 314), (11, 20, 34))
    from PIL import ImageDraw

    draw = ImageDraw.Draw(banner)
    for y in range(314):
        t = y / 313.0
        r = int(10 + 6 * t)
        g = int(20 + 22 * (1.0 - abs(t - 0.45)))
        b = int(38 + 26 * (1.0 - t))
        draw.line([(0, y), (164, y)], fill=(r, g, b))

    icon_resized = logo_png.resize((104, 104), Image.Resampling.LANCZOS)
    banner.paste(icon_resized, (30, 56), icon_resized)
    return banner


def _create_wizard_small(logo_png: Image.Image) -> Image.Image:
    """建立 Inno Setup 右上角小圖示 (55x58 BMP)。"""
    small = Image.new("RGB", (55, 58), (13, 17, 23))
    icon_resized = logo_png.resize((48, 48), Image.Resampling.LANCZOS)
    small.paste(icon_resized, (4, 5), icon_resized)
    return small


def main() -> int:
    if not os.environ.get("QT_QPA_PLATFORM") and sys.platform.startswith("linux"):
        os.environ["QT_QPA_PLATFORM"] = "offscreen"

    app = QApplication.instance() or QApplication(sys.argv)
    _ = app

    project_root = Path(__file__).resolve().parent.parent
    assets_dir = project_root / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)

    master_512 = _render_logo_image(512)
    png_path = assets_dir / "windcut.png"
    master_512.save(png_path, format="PNG")

    ico_path = assets_dir / "windcut.ico"
    ico_sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    master_512.save(ico_path, format="ICO", sizes=ico_sizes)

    banner_bmp = _create_wizard_banner(master_512)
    banner_bmp.save(assets_dir / "wizard_banner.bmp", format="BMP")

    small_bmp = _create_wizard_small(master_512)
    small_bmp.save(assets_dir / "wizard_small.bmp", format="BMP")

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print(f"已產生圖示與安裝精靈素材至：{assets_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
