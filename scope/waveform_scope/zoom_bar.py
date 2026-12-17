"""High-contrast horizontal zoom progress bar for fine window scrubbing."""

from __future__ import annotations

from PySide6 import QtCore, QtGui, QtWidgets as Qt


def _format_span(span_ms: float) -> str:
    val = abs(span_ms)
    if val >= 1000.0:
        return f"{val / 1000.0:.4g} s"
    if val >= 1.0:
        return f"{val:.4g} ms"
    if val >= 1e-3:
        return f"{val * 1e3:.4g} µs"
    return f"{val * 1e6:.4g} ns"


class ZoomProgressBar(Qt.QWidget):
    """High-contrast highlighted scrubber bar synchronized with the overview window.

    When deeply zoomed in (e.g. 10 us inside a 250 ms capture), a proportional
    LinearRegionItem collapses below 1 px and becomes ungrabbable. This widget
    enforces a minimum visible amber/orange thumb width and supports smooth
    fine dragging, track-click page stepping, and wheel panning.
    """

    range_changed = QtCore.Signal(float, float)

    MIN_THUMB_PX = 28

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(22)
        self.setMouseTracking(True)
        self.setCursor(QtCore.Qt.CursorShape.OpenHandCursor)
        self.setToolTip(
            "Zoom Scrubber / 高亮缩放进度条: 拖动亮橙色滑块精细平移视窗；"
            "点击轨道左右翻页；滚轮微调平移 (Drag thumb to pan, click track to step, wheel to nudge)"
        )
        self._full_lo = 0.0
        self._full_hi = 1.0
        self._win_lo = 0.0
        self._win_hi = 1.0
        self._dragging = False
        self._drag_start_x = 0.0
        self._drag_start_lo = 0.0
        self._hovered = False

    def set_bounds(self, full_lo: float, full_hi: float, win_lo: float, win_hi: float) -> None:
        full_hi = max(full_lo + 1e-12, float(full_hi))
        win_lo = max(float(full_lo), min(float(win_lo), full_hi))
        win_hi = max(win_lo, min(float(win_hi), full_hi))
        self._full_lo = float(full_lo)
        self._full_hi = full_hi
        self._win_lo = win_lo
        self._win_hi = win_hi
        self.update()

    def window_bounds(self) -> tuple[float, float]:
        return (self._win_lo, self._win_hi)

    def _track_rect(self) -> QtCore.QRectF:
        return QtCore.QRectF(2.0, 2.0, max(1.0, self.width() - 4.0), max(1.0, self.height() - 4.0))

    def _thumb_rect(self) -> QtCore.QRectF:
        track = self._track_rect()
        full_span = max(1e-12, self._full_hi - self._full_lo)
        win_span = max(0.0, self._win_hi - self._win_lo)
        frac_span = min(1.0, win_span / full_span)
        thumb_w = max(float(self.MIN_THUMB_PX), track.width() * frac_span)
        thumb_w = min(track.width(), thumb_w)
        avail_w = max(0.0, track.width() - thumb_w)
        scrollable = max(0.0, full_span - win_span)
        pos_frac = 0.0 if scrollable <= 1e-15 else (self._win_lo - self._full_lo) / scrollable
        pos_frac = max(0.0, min(1.0, pos_frac))
        x = track.left() + avail_w * pos_frac
        return QtCore.QRectF(x, track.top() + 1.0, thumb_w, max(2.0, track.height() - 2.0))

    def paintEvent(self, _event) -> None:
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        track = self._track_rect()

        # Track background
        painter.setPen(QtGui.QPen(QtGui.QColor("#314154"), 1.0))
        painter.setBrush(QtGui.QColor("#141e2a"))
        painter.drawRoundedRect(track, 4.0, 4.0)

        # Highlighted amber/orange thumb
        thumb = self._thumb_rect()
        if self._dragging:
            fill = QtGui.QColor("#ff8800")
            border = QtGui.QColor("#fff3b0")
        elif self._hovered:
            fill = QtGui.QColor("#ffb703")
            border = QtGui.QColor("#ffe699")
        else:
            fill = QtGui.QColor("#ff9f1c")
            border = QtGui.QColor("#ffd166")
        painter.setPen(QtGui.QPen(border, 1.2))
        painter.setBrush(fill)
        painter.drawRoundedRect(thumb, 3.5, 3.5)

        # Grip lines inside thumb for tactile feedback
        cx = thumb.center().x()
        cy = thumb.center().y()
        grip_pen = QtGui.QPen(QtGui.QColor("#1a1f29"), 1.2)
        painter.setPen(grip_pen)
        for dx in (-4.0, 0.0, 4.0):
            if thumb.left() + 5.0 < cx + dx < thumb.right() - 5.0:
                painter.drawLine(QtCore.QPointF(cx + dx, cy - 4.0), QtCore.QPointF(cx + dx, cy + 4.0))

        # Crisp status overlay on track (positioned away from thumb if narrow)
        full_span = max(1e-12, self._full_hi - self._full_lo)
        win_span = max(0.0, self._win_hi - self._win_lo)
        pct = 100.0 * win_span / full_span
        center_pct = 100.0 * ((0.5 * (self._win_lo + self._win_hi)) - self._full_lo) / full_span
        label = f"Zoom {pct:.3g}%  ·  Span {_format_span(win_span)}  ·  Pos {center_pct:.1f}%"
        font = painter.font()
        font.setPointSize(9)
        font.setBold(True)
        painter.setFont(font)
        # Draw subtle shadow + bright text
        text_rect = track.adjusted(8.0, 0.0, -8.0, 0.0)
        align = QtCore.Qt.AlignmentFlag.AlignVCenter | (
            QtCore.Qt.AlignmentFlag.AlignRight
            if thumb.center().x() < track.center().x()
            else QtCore.Qt.AlignmentFlag.AlignLeft
        )
        painter.setPen(QtGui.QColor(12, 18, 26, 210))
        painter.drawText(text_rect.translated(1.0, 1.0), align, label)
        painter.setPen(QtGui.QColor("#f1f5f9"))
        painter.drawText(text_rect, align, label)
        painter.end()

    def _emit_pan_to(self, new_lo: float) -> None:
        win_span = max(1e-12, self._win_hi - self._win_lo)
        max_lo = max(self._full_lo, self._full_hi - win_span)
        clamped_lo = max(self._full_lo, min(new_lo, max_lo))
        clamped_hi = min(self._full_hi, clamped_lo + win_span)
        if abs(clamped_lo - self._win_lo) > 1e-15 or abs(clamped_hi - self._win_hi) > 1e-15:
            self._win_lo = clamped_lo
            self._win_hi = clamped_hi
            self.update()
            self.range_changed.emit(clamped_lo, clamped_hi)

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() != QtCore.Qt.MouseButton.LeftButton:
            return
        pos = event.position()
        thumb = self._thumb_rect()
        if thumb.contains(pos):
            self._dragging = True
            self._drag_start_x = pos.x()
            self._drag_start_lo = self._win_lo
            self.setCursor(QtCore.Qt.CursorShape.ClosedHandCursor)
            self.update()
            event.accept()
            return
        # Click on track: jump by 1 window span toward click
        win_span = max(1e-12, self._win_hi - self._win_lo)
        step = win_span * (1.0 if pos.x() > thumb.center().x() else -1.0)
        self._emit_pan_to(self._win_lo + step)
        event.accept()

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        pos = event.position()
        if self._dragging:
            track = self._track_rect()
            thumb = self._thumb_rect()
            avail_w = max(1.0, track.width() - thumb.width())
            full_span = max(1e-12, self._full_hi - self._full_lo)
            win_span = max(0.0, self._win_hi - self._win_lo)
            scrollable = max(0.0, full_span - win_span)
            dx = pos.x() - self._drag_start_x
            # Hold Shift for 10x ultra-fine scrubbing
            sensitivity = 0.1 if (event.modifiers() & QtCore.Qt.KeyboardModifier.ShiftModifier) else 1.0
            delta_t = (dx / avail_w) * scrollable * sensitivity
            self._emit_pan_to(self._drag_start_lo + delta_t)
            event.accept()
            return
        hovered = self._thumb_rect().contains(pos)
        if hovered != self._hovered:
            self._hovered = hovered
            self.update()

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        if self._dragging and event.button() == QtCore.Qt.MouseButton.LeftButton:
            self._dragging = False
            self.setCursor(QtCore.Qt.CursorShape.OpenHandCursor)
            self.update()
            event.accept()

    def leaveEvent(self, _event) -> None:
        if self._hovered:
            self._hovered = False
            self.update()

    def wheelEvent(self, event: QtGui.QWheelEvent) -> None:
        delta = event.angleDelta().y() or event.angleDelta().x()
        if not delta:
            return
        win_span = max(1e-12, self._win_hi - self._win_lo)
        frac = 0.05 if (event.modifiers() & QtCore.Qt.KeyboardModifier.ShiftModifier) else 0.2
        direction = -1.0 if delta > 0 else 1.0
        self._emit_pan_to(self._win_lo + direction * win_span * frac)
        event.accept()
