"""Optional VTK 3-D magnetic field inspector dock in SIM_YS Scope."""
from __future__ import annotations

import numpy as np
from PySide6 import QtCore, QtGui, QtWidgets as Qt
import vtkmodules.vtkRenderingOpenGL2
import vtkmodules.vtkRenderingFreeType
from vtkmodules.util.numpy_support import vtk_to_numpy
from vtkmodules.vtkCommonCore import vtkUnsignedCharArray
from vtkmodules.vtkInteractionStyle import vtkInteractorStyleTrackballCamera
from vtkmodules.vtkInteractionWidgets import vtkOrientationMarkerWidget
from vtkmodules.vtkRenderingAnnotation import vtkAxesActor, vtkScalarBarActor
from vtkmodules.vtkRenderingCore import vtkCellPicker, vtkRenderWindow, vtkRenderer
from vtkmodules.vtkRenderingUI import vtkGenericRenderWindowInteractor
from .magnetic_mesh import (
    CadSurfaceActor,
    ContextShellActor,
    PartLabelsActor,
    SliceActor,
    SurfaceActor,
    VectorGlyphActor,
)

class _OffscreenVTKWidget(Qt.QWidget):
    """Cross-platform offscreen VTK viewport blitted via QPainter (~1 ms/frame).

    Avoids the macOS Cocoa Qt6 QVTKRenderWindowInteractor paintEvent deadlock and
    also works cleanly under QT_QPA_PLATFORM=offscreen for headless testing.
    """

    clickedPoint = QtCore.Signal(int, int)
    cameraInteracted = QtCore.Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(220, 210)
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.WheelFocus)
        self.setMouseTracking(False)
        self._rw = vtkRenderWindow()
        self._rw.SetOffScreenRendering(1)
        self._rw.SetMultiSamples(4)
        self._rw.SetSize(480, 400)
        self._iren = vtkGenericRenderWindowInteractor()
        self._iren.SetInteractorStyle(vtkInteractorStyleTrackballCamera())
        self._iren.SetRenderWindow(self._rw)
        self._rgba_buf = vtkUnsignedCharArray()
        self._pixel_bytes = None
        self._qimage = None
        self._press_pos = None
        self._finalized = False

    def GetRenderWindow(self):
        return self._rw

    def GetInteractor(self):
        return self._iren

    def Initialize(self):
        self._iren.Initialize()

    def Finalize(self):
        if not self._finalized:
            self._finalized = True
            self._rw.Finalize()

    def _pixel_size(self):
        dpr = max(1.0, float(self.devicePixelRatioF()))
        pw = max(64, int(round(self.width() * dpr)))
        ph = max(64, int(round(self.height() * dpr)))
        return pw, ph, dpr

    def render_now(self):
        if self._finalized:
            return
        pw, ph, dpr = self._pixel_size()
        if tuple(self._rw.GetSize()) != (pw, ph):
            self._rw.SetSize(pw, ph)
            self._iren.SetSize(pw, ph)
        self._rw.Render()
        self._rw.GetRGBACharPixelData(0, 0, pw - 1, ph - 1, 0, self._rgba_buf)
        arr = vtk_to_numpy(self._rgba_buf)
        if arr.size != pw * ph * 4:
            return
        # Flip vertically and force opaque alpha (OpenGL clear alpha can be 0).
        rgba = np.ascontiguousarray(arr.reshape(ph, pw, 4)[::-1])
        rgba[:, :, 3] = 255
        self._pixel_bytes = rgba.tobytes()
        img = QtGui.QImage(self._pixel_bytes, pw, ph, pw * 4, QtGui.QImage.Format.Format_RGBA8888)
        img.setDevicePixelRatio(dpr)
        self._qimage = img
        self.update()

    def paintEvent(self, _event):
        painter = QtGui.QPainter(self)
        if self._qimage is not None:
            painter.drawImage(0, 0, self._qimage)
        else:
            painter.fillRect(self.rect(), QtGui.QColor(15, 23, 33))
        painter.end()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not self._finalized:
            self.render_now()

    def _vtk_coords(self, pos):
        pw, ph, dpr = self._pixel_size()
        vx = int(round(pos.x() * dpr))
        vy = ph - 1 - int(round(pos.y() * dpr))
        return vx, vy

    def _set_event_info(self, event):
        vx, vy = self._vtk_coords(event.position())
        mods = event.modifiers()
        ctrl = 1 if (mods & QtCore.Qt.KeyboardModifier.ControlModifier) else 0
        shift = 1 if (mods & QtCore.Qt.KeyboardModifier.ShiftModifier) else 0
        self._iren.SetEventInformation(vx, vy, ctrl, shift)
        return vx, vy

    def mousePressEvent(self, event):
        if self._finalized:
            return
        vx, vy = self._set_event_info(event)
        btn = event.button()
        if btn == QtCore.Qt.MouseButton.LeftButton:
            self._press_pos = (vx, vy)
            self._iren.LeftButtonPressEvent()
        elif btn == QtCore.Qt.MouseButton.MiddleButton:
            self._iren.MiddleButtonPressEvent()
        elif btn == QtCore.Qt.MouseButton.RightButton:
            self._iren.RightButtonPressEvent()
        self.render_now()

    def mouseMoveEvent(self, event):
        if self._finalized or not event.buttons():
            return
        self._set_event_info(event)
        self._iren.MouseMoveEvent()
        self.render_now()
        self.cameraInteracted.emit()

    def mouseReleaseEvent(self, event):
        if self._finalized:
            return
        vx, vy = self._set_event_info(event)
        btn = event.button()
        if btn == QtCore.Qt.MouseButton.LeftButton:
            self._iren.LeftButtonReleaseEvent()
            if self._press_pos is not None and abs(vx - self._press_pos[0]) <= 5 and abs(vy - self._press_pos[1]) <= 5:
                self.clickedPoint.emit(vx, vy)
            self._press_pos = None
        elif btn == QtCore.Qt.MouseButton.MiddleButton:
            self._iren.MiddleButtonReleaseEvent()
        elif btn == QtCore.Qt.MouseButton.RightButton:
            self._iren.RightButtonReleaseEvent()
        self.render_now()

    def wheelEvent(self, event):
        if self._finalized:
            return
        self._set_event_info(event)
        if event.angleDelta().y() > 0:
            self._iren.MouseWheelForwardEvent()
        elif event.angleDelta().y() < 0:
            self._iren.MouseWheelBackwardEvent()
        self.render_now()
        self.cameraInteracted.emit()
_QUANTITY_ITEMS = (
    ("磁芯 |B| (幅值)", "B"),
    ("瞬时 B_z (蓝负↔白0↔红正)", "Bz"),
    ("损耗密度 Pv (kW/m³)", "Pv"),
    ("双边摆幅 ΔB (mT)", "dB"),
    ("磁芯 |H| (A/m)", "H"),
    ("绕组 |J| (激励)", "J"),
)


class _MagneticViewport(Qt.QWidget):
    """Self-contained 3-D VTK viewport pane with independent quantity selector, LUT, and picker."""

    quantityChanged = QtCore.Signal()
    cameraChanged = QtCore.Signal(object, tuple, tuple, tuple)
    cellProbed = QtCore.Signal(tuple)

    def __init__(self, replay, *, tag="视图 A", default_quantity="B", show_axes=True, parent=None):
        super().__init__(parent)
        self.replay = replay
        self.closed = False
        self._syncing_cam = False

        lay = Qt.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(3)

        bar_row = Qt.QHBoxLayout()
        bar_row.setContentsMargins(2, 0, 2, 0)
        bar_row.setSpacing(4)
        self.badge_label = Qt.QLabel(tag)
        self.badge_label.setStyleSheet("color:#4fdcc4; font-weight:700; font-size:11px;")
        bar_row.addWidget(self.badge_label)
        self.quantity = Qt.QComboBox()
        for label, key in _QUANTITY_ITEMS:
            self.quantity.addItem(label, key)
        for idx in range(self.quantity.count()):
            if self.quantity.itemData(idx) == default_quantity:
                self.quantity.setCurrentIndex(idx)
                break
        bar_row.addWidget(self.quantity, 1)
        lay.addLayout(bar_row)

        self.vtk = _OffscreenVTKWidget(self)
        lay.addWidget(self.vtk, 1)

        self.renderer = vtkRenderer()
        self.renderer.SetBackground(0.06, 0.09, 0.13)
        self.vtk.GetRenderWindow().AddRenderer(self.renderer)

        self.bar = vtkScalarBarActor()
        self.bar.SetNumberOfLabels(5)
        self.bar.SetWidth(0.13)
        self.bar.SetHeight(0.60)
        self.bar.SetPosition(0.84, 0.16)
        self.bar.SetVerticalTitleSeparation(12)
        self.bar.SetLabelFormat("%.3g")
        title_prop = self.bar.GetTitleTextProperty()
        title_prop.SetFontSize(11)
        title_prop.ItalicOff()
        title_prop.ShadowOff()
        label_prop = self.bar.GetLabelTextProperty()
        label_prop.SetFontSize(10)
        label_prop.ItalicOff()
        label_prop.ShadowOff()
        self.renderer.AddActor2D(self.bar)

        self.picker = vtkCellPicker()
        self.picker.SetTolerance(0.005)

        self.surface_cache = {}
        self.cad_cache = {}
        self.context_cache = {}
        self.slice_cache = {}
        self.vector_cache = {}
        self.labels_actor = None
        self.mesh = None
        self.context_actor = None
        self.slice_actor = None
        self.vector_actor = None
        self._show_axes = show_axes
        self._axes_widget = None
        self._initialized = False

        self.quantity.currentIndexChanged.connect(lambda: self.quantityChanged.emit())
        self.vtk.clickedPoint.connect(self._on_pick)
        self.vtk.cameraInteracted.connect(self._emit_camera)

    def init_interactor(self):
        if self._initialized:
            return
        self._initialized = True
        self.vtk.Initialize()
        if self._show_axes:
            self._axes = vtkAxesActor()
            self._axes.SetShaftTypeToCylinder()
            self._axes.SetTotalLength(1.0, 1.0, 1.0)
            self._axes_widget = vtkOrientationMarkerWidget()
            self._axes_widget.SetOrientationMarker(self._axes)
            self._axes_widget.SetInteractor(self.vtk.GetInteractor())
            self._axes_widget.SetViewport(0.0, 0.0, 0.24, 0.26)
            self._axes_widget.EnabledOn()
            self._axes_widget.InteractiveOff()

    def _clear_actors(self):
        for wrapper in (self.mesh, self.context_actor, self.slice_actor, self.vector_actor):
            if wrapper is not None:
                self.renderer.RemoveActor(wrapper.actor)
        if self.labels_actor is not None:
            self.labels_actor.remove_from(self.renderer)
            self.labels_actor = None
        self.mesh = self.context_actor = self.slice_actor = self.vector_actor = None

    def clear_all_caches(self):
        self._clear_actors()
        for cache in (self.surface_cache, self.cad_cache, self.context_cache, self.slice_cache, self.vector_cache):
            cache.clear()

    def invalidate_static_caches(self):
        for cache in (self.surface_cache, self.cad_cache, self.slice_cache):
            for k in list(cache):
                if k[0] in ("Pv", "dB"):
                    del cache[k]

    def rebuild_scene(self, plane, part_filter, loss_report, *,
                      show_context, show_slice, show_vectors, show_labels, show_edges, use_cad):
        if self.closed:
            return
        key = self.quantity.currentData()
        self._clear_actors()

        static_3d, static_unit = None, None
        if loss_report is not None:
            if key == "Pv":
                static_3d, static_unit = loss_report["Pv_kW_m3"], "kW/m³"
            elif key == "dB":
                static_3d, static_unit = loss_report["dB_mT"], "mT (ΔB)"

        surf_key = (key, part_filter)
        if surf_key not in self.surface_cache:
            vmax_override = None
            if part_filter != "all":
                full_key = (key, "all")
                if full_key not in self.surface_cache:
                    self.surface_cache[full_key] = SurfaceActor(
                        self.replay.basis, key, self.replay.peak_excitation,
                        part_filter="all", static_values_3d=static_3d, static_unit=static_unit,
                    )
                vmax_override = self.surface_cache[full_key].vmax
            self.surface_cache[surf_key] = SurfaceActor(
                self.replay.basis, key, self.replay.peak_excitation,
                part_filter=part_filter, static_values_3d=static_3d, static_unit=static_unit,
                vmax_override=vmax_override,
            )
        base_surface = self.surface_cache[surf_key]

        want_cad = (
            use_cad and key != "J" and part_filter == "all"
            and self.replay.basis.cad_vertices_mm is not None
        )
        if want_cad:
            cad_key = (key,)
            if cad_key not in self.cad_cache:
                self.cad_cache[cad_key] = CadSurfaceActor(
                    self.replay.basis, key, self.replay.peak_excitation,
                    lut=base_surface.colors, static_values_3d=static_3d, static_unit=static_unit,
                )
            self.mesh = self.cad_cache[cad_key]
        else:
            self.mesh = base_surface

        ctx_key = "J" if key == "J" else "B"
        if ctx_key not in self.context_cache:
            self.context_cache[ctx_key] = ContextShellActor(self.replay.basis, ctx_key)
        self.context_actor = self.context_cache[ctx_key]

        slice_key = (key, plane)
        if slice_key not in self.slice_cache:
            self.slice_cache[slice_key] = SliceActor(
                self.replay.basis, key, self.replay.peak_excitation, plane=plane,
                lut=base_surface.colors, static_values_3d=static_3d, static_unit=static_unit,
            )
        self.slice_actor = self.slice_cache[slice_key]

        vec_key = ("J" if key == "J" else "B", plane)
        if vec_key not in self.vector_cache:
            stride = max(1, len(self.replay.basis.axis) // 16)
            self.vector_cache[vec_key] = VectorGlyphActor(
                self.replay.basis, vec_key[0], self.replay.peak_excitation, plane=plane, stride=stride
            )
        self.vector_actor = self.vector_cache[vec_key]

        self.labels_actor = PartLabelsActor(self.replay.basis, part_filter=part_filter)
        self.labels_actor.add_to(self.renderer)

        for wrapper in (self.mesh, self.context_actor, self.slice_actor, self.vector_actor):
            self.renderer.AddActor(wrapper.actor)

        self.bar.SetLookupTable(base_surface.colors)
        self.bar.SetTitle(self.mesh.unit)
        self.mesh.actor.GetProperty().SetEdgeVisibility(show_edges)
        self.apply_visibility(
            plane, show_context=show_context, show_slice=show_slice,
            show_vectors=show_vectors, show_labels=show_labels, render=False,
        )
        self.renderer.ResetCamera()

    def apply_visibility(self, plane, *, show_context, show_slice, show_vectors, show_labels, render=True):
        if self.closed or self.mesh is None:
            return
        self.context_actor.actor.SetVisibility(1 if show_context else 0)
        self.slice_actor.actor.SetVisibility(1 if show_slice else 0)
        self.vector_actor.actor.SetVisibility(1 if show_vectors else 0)
        if self.labels_actor is not None:
            self.labels_actor.set_visible(show_labels)
        clip_plane = plane if show_slice else None
        coord_mm = self.slice_actor.coord_mm if show_slice else 0.0
        self.mesh.set_clip_plane(clip_plane, coord_mm)
        self.context_actor.set_clip_plane(clip_plane, coord_mm)
        if render:
            self.vtk.render_now()

    def set_edges(self, checked):
        if not self.closed and self.mesh is not None:
            self.mesh.actor.GetProperty().SetEdgeVisibility(checked)
            self.vtk.render_now()

    def set_camera_view(self, mode, render=True):
        if self.closed:
            return
        cam = self.renderer.GetActiveCamera()
        cam.SetFocalPoint(0.0, 0.0, 0.0)
        if mode == "xz":
            cam.SetPosition(0.0, -140.0, 0.0)
            cam.SetViewUp(0.0, 0.0, 1.0)
        elif mode == "xy":
            cam.SetPosition(0.0, 0.0, 140.0)
            cam.SetViewUp(0.0, 1.0, 0.0)
        else:
            cam.SetPosition(95.0, -110.0, 72.0)
            cam.SetViewUp(0.0, 0.0, 1.0)
        self.renderer.ResetCamera()
        if render:
            self.vtk.render_now()

    def _emit_camera(self):
        if self.closed or self._syncing_cam:
            return
        cam = self.renderer.GetActiveCamera()
        self.cameraChanged.emit(self, cam.GetPosition(), cam.GetFocalPoint(), cam.GetViewUp())

    def sync_camera_from(self, pos, focal, view_up):
        if self.closed:
            return
        self._syncing_cam = True
        try:
            cam = self.renderer.GetActiveCamera()
            cam.SetPosition(*pos)
            cam.SetFocalPoint(*focal)
            cam.SetViewUp(*view_up)
            self.renderer.ResetCameraClippingRange()
            if self.isVisible():
                self.vtk.render_now()
        finally:
            self._syncing_cam = False

    def hide_out_of_range(self):
        if self.closed or self.mesh is None:
            return
        self.mesh.actor.VisibilityOff()
        if self.slice_actor is not None:
            self.slice_actor.actor.VisibilityOff()
        if self.vector_actor is not None:
            self.vector_actor.actor.VisibilityOff()
        self.bar.VisibilityOff()
        if self.isVisible():
            self.vtk.render_now()

    def update_excitation(self, ni, *, show_slice, show_vectors):
        if self.closed or self.mesh is None:
            return
        self.mesh.actor.VisibilityOn()
        self.bar.VisibilityOn()
        self.mesh.update(ni)
        if self.slice_actor is not None:
            self.slice_actor.actor.SetVisibility(1 if show_slice else 0)
            self.slice_actor.update(ni)
        if self.vector_actor is not None:
            self.vector_actor.actor.SetVisibility(1 if show_vectors else 0)
            self.vector_actor.update(ni)
        if self.isVisible():
            self.vtk.render_now()

    def _on_pick(self, x, y):
        if self.closed or self.mesh is None:
            return
        if not self.picker.Pick(x, y, 0, self.renderer):
            return
        actor = self.picker.GetActor()
        cell_id = self.picker.GetCellId()
        owner = None
        if actor is self.mesh.actor and 0 <= cell_id < len(self.mesh.owners):
            owner = tuple(int(c) for c in self.mesh.owners[cell_id])
        elif self.slice_actor is not None and actor is self.slice_actor.actor and 0 <= cell_id < len(self.slice_actor.owners):
            owner = tuple(int(c) for c in self.slice_actor.owners[cell_id])
        if owner is not None:
            self.cellProbed.emit(owner)

    def shutdown(self):
        if not self.closed:
            self.closed = True
            if self._axes_widget is not None:
                self._axes_widget.EnabledOff()
            self.vtk.Finalize()


class MagneticDock(Qt.QDockWidget):
    cursorTimeRequested = QtCore.Signal(float)
    viewRangeRequested = QtCore.Signal(float, float)
    designRequested = QtCore.Signal()

    def __init__(self, parent, replay):
        title_suffix = f" · {replay.geometry_label}" if replay.geometry_label else ""
        super().__init__(f"磁场分析 · {replay.device_id}{title_suffix}", parent)
        self.replay = replay
        self.setMinimumWidth(620)
        self.setStyleSheet(
            "QDockWidget { color:#dce8f5; font-weight:600; }"
            "QDockWidget::title { background:#13202d; color:#dce8f5; padding:5px 8px; border-bottom:1px solid #243648; }"
            "QLabel { color:#d4e3f2; }"
            "QCheckBox { color:#d4e3f2; }"
            "QTableWidget { background:#0d1620; color:#dce8f5; gridline-color:#1e3145; font-size:10.5px; border:1px solid #24384c; }"
            "QHeaderView::section { background:#132231; color:#9eb8d2; padding:2px 3px; border:none; border-right:1px solid #1e3145; border-bottom:1px solid #2b4157; font-size:10px; }"
            "QTableWidget::item { padding:1px 3px; }"
            "QTableWidget::item:selected { background:#1f3d59; color:#ffffff; }"
        )
        body = Qt.QWidget()
        layout = Qt.QVBoxLayout(body)
        layout.setContentsMargins(7, 5, 7, 5)
        layout.setSpacing(4)

        # Row 1: slice plane + semantic region filter + dual-3D & camera sync + live Designer button
        row1 = Qt.QHBoxLayout()
        self.plane_combo = Qt.QComboBox()
        for label, key in (("XZ 剖面", "xz"), ("YZ 剖面", "yz"), ("XY 剖面", "xy")):
            self.plane_combo.addItem(label, key)
        row1.addWidget(self.plane_combo, 2)

        self.part_combo = Qt.QComboBox()
        self._rebuild_part_combo()
        self.part_combo.setToolTip("按磁芯语义分区过滤 3D 显示（或点击下方损耗表任意行锁定分区）")
        row1.addWidget(self.part_combo, 2)

        self.dual_view_check = Qt.QCheckBox("双3D对比")
        self.dual_view_check.setChecked(True)
        self.dual_view_check.setToolTip("左右并排同时显示两个 3D 物理量，或开启“冻结对比”比较两套磁芯方案")
        self.sync_cam_check = Qt.QCheckBox("视角联动")
        self.sync_cam_check.setChecked(True)
        self.sync_cam_check.setToolTip("拖动任一 3D 视图时自动同步另一视图旋转与缩放")
        self.btn_freeze = Qt.QPushButton("📌 冻结对比")
        self.btn_freeze.setCheckable(True)
        self.btn_freeze.setToolTip("将当前磁芯方案冻结到视图 B 作为基线，再用“磁芯/绕组设计”切新方案在视图 A 并排对比")
        self.btn_designer = Qt.QPushButton("⚙ 磁芯/绕组设计…")
        self.btn_designer.setToolTip("从 OpenMagnetics 2287种磁芯 / 1155种材料 / 4340种线规选型并重算 3D 场")
        self.btn_export_html = Qt.QPushButton("💾 导出HTML")
        self.btn_export_html.setToolTip("一键导出含交互 3D/2D 云图 + 4算法铁损表 + 审计脚注的独立 HTML 报告")
        row1.addWidget(self.dual_view_check)
        row1.addWidget(self.sync_cam_check)
        row1.addWidget(self.btn_freeze)
        row1.addWidget(self.btn_designer)
        row1.addWidget(self.btn_export_html)
        layout.addLayout(row1)

        # Row 2: spatial context & visualization toggles
        row2 = Qt.QHBoxLayout()
        self.show_context = Qt.QCheckBox("绕组/磁芯")
        self.show_context.setChecked(True)
        self.show_slice = Qt.QCheckBox("中心剖切")
        self.show_slice.setChecked(True)
        self.show_vectors = Qt.QCheckBox("矢量")
        self.show_vectors.setChecked(True)
        self.show_labels = Qt.QCheckBox("分区标注")
        has_parts = bool(replay.basis.part_names and len(replay.basis.part_names) > 1)
        self.show_labels.setEnabled(bool(replay.basis.part_names))
        self.show_labels.setChecked(has_parts)
        self.edges = Qt.QCheckBox("网格")
        self.edges.setChecked(False)
        self.use_cad_smooth = Qt.QCheckBox("CAD光滑")
        has_cad = replay.basis.cad_vertices_mm is not None and replay.basis.cad_triangles is not None
        self.use_cad_smooth.setEnabled(has_cad)
        self.use_cad_smooth.setChecked(has_cad)
        for cb in (self.show_context, self.show_slice, self.show_vectors, self.show_labels, self.edges, self.use_cad_smooth):
            row2.addWidget(cb)
        layout.addLayout(row2)

        # Row 3: camera presets + B_sat threshold + core temperature
        row3 = Qt.QHBoxLayout()
        self.btn_iso = Qt.QPushButton("等轴测")
        self.btn_xz = Qt.QPushButton("XZ正视")
        self.btn_xy = Qt.QPushButton("XY顶视")
        for btn in (self.btn_iso, self.btn_xz, self.btn_xy):
            row3.addWidget(btn)
        row3.addWidget(Qt.QLabel("B_sat:"))
        self.bsat_spin = Qt.QDoubleSpinBox()
        self.bsat_spin.setRange(50.0, 2500.0)
        self.bsat_spin.setSingleStep(25.0)
        self.bsat_spin.setDecimals(0)
        self.bsat_spin.setSuffix("mT")
        default_bsat_mt = replay.b_sat_T * 1000.0 if replay.b_sat_T is not None else 350.0
        self.bsat_spin.setValue(default_bsat_mt)
        row3.addWidget(self.bsat_spin)
        row3.addWidget(Qt.QLabel("T:"))
        self.temp_spin = Qt.QDoubleSpinBox()
        self.temp_spin.setRange(20.0, 160.0)
        self.temp_spin.setSingleStep(10.0)
        self.temp_spin.setDecimals(0)
        self.temp_spin.setSuffix("°C")
        self.temp_spin.setValue(100.0)
        self.temp_spin.setToolTip("工作温度（实时重算 4 种铁损 + 绕组铜损/AC 损耗）")
        row3.addWidget(self.temp_spin)
        layout.addLayout(row3)

        # Row 4: Single-switching-cycle phase control bar (0..360 deg, step, speed, loop, zoom-align)
        cycle_frame = Qt.QFrame()
        cycle_frame.setStyleSheet("QFrame { background:#0f1a25; border:1px solid #223548; border-radius:4px; }")
        cyc_lay = Qt.QVBoxLayout(cycle_frame)
        cyc_lay.setContentsMargins(6, 4, 6, 4)
        cyc_lay.setSpacing(3)

        cyc_top = Qt.QHBoxLayout()
        self.cycle_info_label = Qt.QLabel("单周期提取中…")
        self.cycle_info_label.setStyleSheet("border:none; color:#8ec5f0; font-size:11px; font-weight:600;")
        cyc_top.addWidget(self.cycle_info_label)
        self.phase_slider = Qt.QSlider(QtCore.Qt.Orientation.Horizontal)
        self.phase_slider.setRange(0, 360)
        self.phase_slider.setValue(0)
        cyc_top.addWidget(self.phase_slider, 1)
        self.phase_deg_label = Qt.QLabel("0°")
        self.phase_deg_label.setMinimumWidth(34)
        self.phase_deg_label.setStyleSheet("border:none; color:#4fdcc4; font-weight:700; font-size:11px;")
        cyc_top.addWidget(self.phase_deg_label)
        cyc_lay.addLayout(cyc_top)

        cyc_btns = Qt.QHBoxLayout()
        self.btn_play = Qt.QPushButton("▶ 播放周期")
        self.btn_play.setCheckable(True)
        self.btn_step = Qt.QPushButton("+30°")
        self.btn_reset_phase = Qt.QPushButton("0°")
        self.speed_combo = Qt.QComboBox()
        for slabel, mult in (("0.5×", 0.5), ("1×", 1.0), ("2×", 2.0)):
            self.speed_combo.addItem(slabel, mult)
        self.speed_combo.setCurrentIndex(1)
        self.loop_check = Qt.QCheckBox("循环")
        self.loop_check.setChecked(True)
        self.btn_align_cycle = Qt.QPushButton("对齐单周期")
        self.btn_align_cycle.setToolTip("将左侧示波器时间轴自动缩放到当前分析的单个开关周期")
        for w in (self.btn_play, self.btn_step, self.btn_reset_phase, self.speed_combo, self.loop_check, self.btn_align_cycle):
            cyc_btns.addWidget(w)
        cyc_lay.addLayout(cyc_btns)
        layout.addWidget(cycle_frame)

        # Engineering KPI card + click probe readout
        self.readout = Qt.QLabel()
        self.readout.setWordWrap(True)
        self.readout.setTextFormat(QtCore.Qt.TextFormat.RichText)
        self.readout.setStyleSheet(
            "background:#101b26; color:#e6f1fc; border:1px solid #2b4157; "
            "border-radius:5px; padding:5px 8px; font-size:11.5px;"
        )
        layout.addWidget(self.readout)

        self.compare_banner = Qt.QLabel("")
        self.compare_banner.setWordWrap(True)
        self.compare_banner.setTextFormat(QtCore.Qt.TextFormat.RichText)
        self.compare_banner.setVisible(False)
        self.compare_banner.setStyleSheet(
            "background:#152434; color:#e6f1fc; border:1px solid #3c6287; "
            "border-radius:4px; padding:4px 7px; font-size:11px;"
        )
        layout.addWidget(self.compare_banner)

        self.probe_label = Qt.QLabel("提示：左键点击任一 3D 模型或剖面可探测该点坐标与 (Bx, By, Bz, Pv)")
        self.probe_label.setWordWrap(True)
        self.probe_label.setStyleSheet("color:#8ea6be; font-size:11px; padding:1px 2px;")
        layout.addWidget(self.probe_label)

        # Vertical splitter: top = Dual side-by-side 3-D viewports, bottom = 4-method core loss table
        self.splitter = Qt.QSplitter(QtCore.Qt.Orientation.Vertical)
        self.view_splitter = Qt.QSplitter(QtCore.Qt.Orientation.Horizontal)
        self.view_left = _MagneticViewport(replay, tag="视图 A", default_quantity="Bz", show_axes=True)
        self.view_right = _MagneticViewport(replay, tag="视图 B", default_quantity="Pv", show_axes=False)
        self.view_splitter.addWidget(self.view_left)
        self.view_splitter.addWidget(self.view_right)
        self.view_splitter.setStretchFactor(0, 1)
        self.view_splitter.setStretchFactor(1, 1)
        self.view_splitter.setSizes([310, 310])
        self.splitter.addWidget(self.view_splitter)

        # Backwards-compatible aliases pointing to primary left viewport
        self.quantity = self.view_left.quantity
        self.quantity_secondary = self.view_right.quantity
        self.vtk = self.view_left.vtk
        self.renderer = self.view_left.renderer

        loss_panel = Qt.QWidget()
        loss_lay = Qt.QVBoxLayout(loss_panel)
        loss_lay.setContentsMargins(0, 2, 0, 0)
        loss_lay.setSpacing(3)
        self.loss_header = Qt.QLabel("分区铁损多算法对比（点击行可锁定 3D 分区）")
        self.loss_header.setStyleSheet("color:#9eb8d2; font-size:11px; font-weight:600;")
        loss_lay.addWidget(self.loss_header)

        self.loss_table = Qt.QTableWidget()
        self.loss_table.setColumnCount(10)
        self.loss_table.setHorizontalHeaderLabels([
            "分区", "V/mm³", "Bdc", "Bpk", "ΔB", "峰B",
            "L1 SE", "iGSE", "3D-SE", "★3D/W"
        ])
        self.loss_table.verticalHeader().setVisible(False)
        self.loss_table.verticalHeader().setDefaultSectionSize(20)
        self.loss_table.setEditTriggers(Qt.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.loss_table.setSelectionBehavior(Qt.QAbstractItemView.SelectionBehavior.SelectRows)
        self.loss_table.setSelectionMode(Qt.QAbstractItemView.SelectionMode.SingleSelection)
        self.loss_table.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        hdr = self.loss_table.horizontalHeader()
        hdr.setMinimumSectionSize(38)
        hdr.setSectionResizeMode(0, Qt.QHeaderView.ResizeMode.ResizeToContents)
        for c in range(1, 10):
            hdr.setSectionResizeMode(c, Qt.QHeaderView.ResizeMode.Stretch)
        loss_lay.addWidget(self.loss_table, 1)

        self.audit_label = Qt.QLabel("")
        self.audit_label.setWordWrap(True)
        self.audit_label.setStyleSheet("color:#839db8; font-size:10.5px; padding:1px 2px;")
        loss_lay.addWidget(self.audit_label)

        self.splitter.addWidget(loss_panel)
        self.splitter.setStretchFactor(0, 5)
        self.splitter.setStretchFactor(1, 4)
        self.splitter.setSizes([315, 225])
        layout.addWidget(self.splitter, 1)
        self.setWidget(body)

        self.last_probe_ijk = None
        self.loss_report = None
        self.winding_ac_loss = None
        self.baseline_snapshot = None
        self.closed = False
        self.time_s = float(replay.time[0])
        self._play_bounds = (float(replay.time[0]), float(replay.time[-1]))
        self._play_steps = 72
        self._play_index = 0

        self.timer = QtCore.QTimer(self, interval=20, singleShot=True)
        self.timer.timeout.connect(self.render_time)
        self.play_timer = QtCore.QTimer(self, interval=40)
        self.play_timer.timeout.connect(self._advance_playback)

        self._recompute_losses(render=False)
        self.change_field(render=False)
        for vp in self._viewports():
            vp.init_interactor()

        # Connect signals
        self.view_left.quantityChanged.connect(lambda: self._rebuild_viewport(self.view_left))
        self.view_right.quantityChanged.connect(lambda: self._rebuild_viewport(self.view_right))
        self.view_left.cameraChanged.connect(self._on_camera_changed)
        self.view_right.cameraChanged.connect(self._on_camera_changed)
        self.view_left.cellProbed.connect(self._on_cell_probed)
        self.view_right.cellProbed.connect(self._on_cell_probed)

        self.plane_combo.currentIndexChanged.connect(lambda: self.change_field(render=True))
        self.part_combo.currentIndexChanged.connect(lambda: self.change_field(render=True))
        self.dual_view_check.toggled.connect(self._toggle_dual_view)
        self.btn_freeze.toggled.connect(self._toggle_freeze_baseline)
        self.btn_designer.clicked.connect(lambda: self.designRequested.emit())
        self.btn_export_html.clicked.connect(self._export_html_report)
        self.bsat_spin.valueChanged.connect(lambda: self.render_time())
        self.temp_spin.valueChanged.connect(lambda: self._recompute_losses(render=True))
        self.show_context.toggled.connect(self._update_layer_visibility)
        self.show_slice.toggled.connect(self._update_layer_visibility)
        self.show_vectors.toggled.connect(self._update_layer_visibility)
        self.show_labels.toggled.connect(self._update_layer_visibility)
        self.edges.toggled.connect(self.set_edges)
        self.use_cad_smooth.toggled.connect(lambda: self.change_field(render=True))
        self.btn_iso.clicked.connect(lambda: self.set_camera_view("iso"))
        self.btn_xz.clicked.connect(lambda: self.set_camera_view("xz"))
        self.btn_xy.clicked.connect(lambda: self.set_camera_view("xy"))
        self.btn_play.toggled.connect(self._toggle_playback)
        self.btn_step.clicked.connect(lambda: self._step_phase(30.0))
        self.btn_reset_phase.clicked.connect(lambda: self._set_phase_deg(0.0))
        self.phase_slider.valueChanged.connect(self._on_phase_slider)
        self.speed_combo.currentIndexChanged.connect(self._update_play_speed)
        self.btn_align_cycle.clicked.connect(self._align_scope_to_cycle)
        self.loss_table.cellClicked.connect(self._on_loss_row_clicked)

        self.set_camera_view("iso", render=False)
        self.render_time()

    def _rebuild_part_combo(self):
        with QtCore.QSignalBlocker(self.part_combo):
            self.part_combo.clear()
            self.part_combo.addItem("全部分区", "all")
            if self.replay.basis.part_groups:
                groups_present = set(self.replay.basis.part_groups.values())
                if "column" in groups_present and "yoke" in groups_present:
                    self.part_combo.addItem("仅磁柱", "column")
                    self.part_combo.addItem("仅磁轭", "yoke")
            if self.replay.basis.part_names:
                for pid in sorted(self.replay.basis.part_names):
                    self.part_combo.addItem(self.replay.basis.part_names[pid], int(pid))

    def replace_replay(self, new_replay):
        """Hot-swap the active magnetic design/field in-place (preserving frozen baseline if active)."""
        if self.closed:
            return
        self.replay = new_replay
        title_suffix = f" · {new_replay.geometry_label}" if new_replay.geometry_label else ""
        self.setWindowTitle(f"磁场分析 · {new_replay.device_id}{title_suffix}")
        if new_replay.b_sat_T is not None:
            with QtCore.QSignalBlocker(self.bsat_spin):
                self.bsat_spin.setValue(new_replay.b_sat_T * 1000.0)
        has_cad = new_replay.basis.cad_vertices_mm is not None and new_replay.basis.cad_triangles is not None
        self.use_cad_smooth.setEnabled(has_cad)
        with QtCore.QSignalBlocker(self.use_cad_smooth):
            self.use_cad_smooth.setChecked(has_cad)
        has_parts = bool(new_replay.basis.part_names and len(new_replay.basis.part_names) > 1)
        self.show_labels.setEnabled(bool(new_replay.basis.part_names))
        with QtCore.QSignalBlocker(self.show_labels):
            self.show_labels.setChecked(has_parts)
        self._rebuild_part_combo()
        self.last_probe_ijk = None
        targets = (self.view_left,) if self.baseline_snapshot is not None else self._viewports()
        for vp in targets:
            vp.replay = new_replay
            vp.clear_all_caches()
        self._recompute_losses(render=False)
        self.change_field(render=False)
        self.set_camera_view("iso", render=False)
        self._update_compare_banner()
        self.render_time()

    @property
    def mesh(self):
        return self.view_left.mesh

    def _viewports(self):
        return (self.view_left, self.view_right)

    def _active_viewports(self):
        return (self.view_left, self.view_right) if self.dual_view_check.isChecked() else (self.view_left,)

    def _toggle_dual_view(self, enabled):
        self.view_right.setVisible(bool(enabled))
        self.setMinimumWidth(620 if enabled else 480)
        if enabled:
            cam = self.view_left.renderer.GetActiveCamera()
            self.view_right.sync_camera_from(cam.GetPosition(), cam.GetFocalPoint(), cam.GetViewUp())
            self.render_time()

    def _toggle_freeze_baseline(self, frozen):
        if self.closed:
            return
        if frozen:
            if not self.dual_view_check.isChecked():
                self.dual_view_check.setChecked(True)
            self.baseline_snapshot = {
                "replay": self.replay,
                "loss_report": self.loss_report,
                "winding_ac_loss": self.winding_ac_loss,
                "label": self.replay.geometry_label or self.replay.device_id,
            }
            self.view_left.badge_label.setText("当前 A")
            self.view_right.badge_label.setText("🔒基线 B")
            self.view_right.badge_label.setStyleSheet("color:#ffb74d; font-weight:700; font-size:11px;")
            self.view_right.quantity.setCurrentIndex(self.view_left.quantity.currentIndex())
            self.btn_freeze.setText("🔓 取消基线")
        else:
            self.baseline_snapshot = None
            self.view_left.badge_label.setText("视图 A")
            self.view_right.badge_label.setText("视图 B")
            self.view_right.badge_label.setStyleSheet("color:#4fdcc4; font-weight:700; font-size:11px;")
            self.view_right.replay = self.replay
            self.view_right.clear_all_caches()
            self.btn_freeze.setText("📌 冻结对比")
            self._rebuild_viewport(self.view_right, render=True)
        self._update_compare_banner()

    def _update_compare_banner(self):
        snap = self.baseline_snapshot
        if snap is None or self.loss_report is None:
            self.compare_banner.setVisible(False)
            return
        b_rep = snap["replay"]
        b_loss = snap["loss_report"]
        b_cu = snap["winding_ac_loss"]
        cur_bpk = self.replay.basis.summary_stats("B", self.replay.peak_excitation)["core_max_b_mT"]
        old_bpk = b_rep.basis.summary_stats("B", b_rep.peak_excitation)["core_max_b_mT"]
        cur_fe = self.loss_report["totals"]["loss_voxel_igse_W"]
        old_fe = b_loss["totals"]["loss_voxel_igse_W"] if b_loss else 0.0
        cur_l3d = self.replay.l_3d_uH or 0.0
        old_l3d = b_rep.l_3d_uH or 0.0
        cu_part = ""
        if self.winding_ac_loss is not None and b_cu is not None:
            cur_cu_w = self.winding_ac_loss["p_cu_total_W"]
            old_cu_w = b_cu["p_cu_total_W"]
            cu_part = f" · 铜损: {old_cu_w:.2f}→<b>{cur_cu_w:.2f}W</b> ({cur_cu_w - old_cu_w:+.2f}W)"
        self.compare_banner.setText(
            f"<b style='color:#ffb74d'>🔒 基线 [{snap['label']}]</b> vs "
            f"<b style='color:#4fdcc4'>当前 [{self.replay.geometry_label or self.replay.device_id}]</b><br>"
            f"峰值|B|: {old_bpk:.1f}→<b>{cur_bpk:.1f} mT</b> ({cur_bpk - old_bpk:+.1f}) · "
            f"L<sub>3D</sub>: {old_l3d:.1f}→<b>{cur_l3d:.1f} μH</b> · "
            f"★铁损: {old_fe:.3f}→<b>{cur_fe:.3f}W</b> ({cur_fe - old_fe:+.3f}W){cu_part}"
        )
        self.compare_banner.setVisible(True)

    def export_html_report(self, output_path):
        """Export standalone interactive 3D/2D Plotly HTML with 4-method core loss & design summary."""
        import json
        from pathlib import Path
        from tempfile import NamedTemporaryFile
        from .magnetic_data import CAD_FIELD_SCHEMA, CAD_MODEL, FIELD_SCHEMA
        from tools.magnetic_preview import preview

        out_path = Path(output_path).resolve()
        basis = self.replay.basis
        is_cad = basis.model_name == CAD_MODEL
        schema = CAD_FIELD_SCHEMA if is_cad else FIELD_SCHEMA
        h = float(basis.axis[1] - basis.axis[0])
        meta = dict(
            label=self.replay.geometry_label or self.replay.device_id,
            part_names={str(k): v for k, v in (basis.part_names or {}).items()},
            part_groups={str(k): v for k, v in (basis.part_groups or {}).items()},
        )
        save_kwargs = dict(
            axis_m=basis.axis, cell_size_m=h, region=basis.region,
            B_T_per_A=basis.B, H_A_m_per_A=basis.H, J_impressed_A_m2_per_A=basis.J,
            elapsed_s=0.0, schema=schema, model=basis.model_name,
            metadata_json=json.dumps(meta, ensure_ascii=False),
        )
        if basis.part_ids is not None:
            save_kwargs["part_ids"] = basis.part_ids
        if basis.cad_vertices_mm is not None and basis.cad_triangles is not None:
            save_kwargs["cad_vertices_mm"] = basis.cad_vertices_mm
            save_kwargs["cad_triangles"] = basis.cad_triangles
        if basis.al_3d_h_per_turn2 is not None:
            save_kwargs["al_3d_h_per_turn2"] = basis.al_3d_h_per_turn2
        if basis.B_sec is not None and basis.H_sec is not None and basis.J_sec is not None:
            save_kwargs["B_sec_T_per_A"] = basis.B_sec
            save_kwargs["H_sec_A_m_per_A"] = basis.H_sec
            save_kwargs["J_sec_impressed_A_m2_per_A"] = basis.J_sec
            if basis.al_s_3d_h_per_turn2 is not None:
                save_kwargs["al_s_3d_h_per_turn2"] = basis.al_s_3d_h_per_turn2
            if basis.al_m_3d_h_per_turn2 is not None:
                save_kwargs["al_m_3d_h_per_turn2"] = basis.al_m_3d_h_per_turn2
            if basis.coupling_k is not None:
                save_kwargs["coupling_k"] = basis.coupling_k
            if basis.l_lk_pri_3d_uH is not None:
                save_kwargs["L_lk_pri_3d_uH"] = basis.l_lk_pri_3d_uH
            if basis.arrangement is not None:
                save_kwargs["arrangement"] = basis.arrangement
        with NamedTemporaryFile(suffix=".npz", delete=False) as tf:
            tmp_npz = Path(tf.name)
        try:
            np.savez_compressed(tmp_npz, **save_kwargs)
            preview(
                tmp_npz, out_path,
                peak_current_a=max(self.replay.peak_excitation, 1.0),
                b_sat_mt=self.bsat_spin.value(),
                loss_report_override=self.loss_report,
                design_summary=self.replay.design_summary,
                winding_ac_loss=self.winding_ac_loss,
                l_3d_uH=self.replay.l_3d_uH,
            )
        finally:
            tmp_npz.unlink(missing_ok=True)
        return out_path

    def _export_html_report(self):
        default_name = f"magnetic_report_{self.replay.device_id}.html"
        filename, _ = Qt.QFileDialog.getSaveFileName(self, "导出交互式 3D 磁场分析 HTML 报告", default_name, "HTML (*.html)")
        if not filename:
            return
        try:
            saved = self.export_html_report(filename)
        except Exception as error:
            Qt.QMessageBox.warning(self, "导出失败", f"无法导出 HTML 报告：{error}")
            return
        parent = self.parent()
        if parent is not None and hasattr(parent, "statusBar"):
            parent.statusBar().showMessage(f"已导出 3D 磁场报告：{saved}")
    def _on_camera_changed(self, source, pos, focal, view_up):
        if self.closed or not self.sync_cam_check.isChecked() or not self.dual_view_check.isChecked():
            return
        other = self.view_right if source is self.view_left else self.view_left
        other.sync_camera_from(pos, focal, view_up)

    def _recompute_losses(self, render=True):
        from tools.magnetic_loss import compute_core_losses, compute_transformer_core_losses
        mat = self.replay.material_name or "3C95"
        temp_c = float(self.temp_spin.value())
        is_xfmr_coupled = (
            self.replay.current_sec is not None
            and self.replay.time_sec is not None
            and getattr(self.replay.basis, "B_sec", None) is not None
            and isinstance(self.replay.design_summary, dict)
            and self.replay.design_summary.get("component_mode") == "transformer"
        )
        if is_xfmr_coupled:
            ds = self.replay.design_summary
            turns_p = max(1, int(ds.get("turns", 1)))
            turns_s = max(1, int(ds.get("secondary_turns", 1) or 1))
            i_s_aligned = (
                self.replay.current_sec
                if np.array_equal(self.replay.time_sec, self.replay.time)
                else np.interp(self.replay.time, self.replay.time_sec, self.replay.current_sec)
            )
            self.loss_report = compute_transformer_core_losses(
                self.replay.basis,
                self.replay.time,
                self.replay.current,
                turns_p,
                i_s_aligned,
                turns_s,
                material_name=mat,
                temperature_c=temp_c,
                t_hint_s=None,
            )
        else:
            self.loss_report = compute_core_losses(
                self.replay.basis,
                self.replay.time,
                self.replay.current,
                self.replay.ampere_turns_per_a,
                material_name=mat,
                temperature_c=temp_c,
                t_hint_s=None,
            )
        cyc = self.loss_report["cycle"]
        self._play_bounds = (cyc["t_start_s"], cyc["t_stop_s"])
        self.cycle_info_label.setText(
            f"周期 T={cyc['period_s'] * 1e6:.2f}μs ({cyc['freq_hz'] / 1e3:.1f}kHz)"
        )
        # Couple 3-D solved winding-window H-field with harmonic AC copper loss (plus PFC / 2-winding LLC)
        self.winding_ac_loss = None
        if self.replay.design_summary is not None:
            try:
                from tools.magnetic_design import (
                    compute_3d_transformer_ac_loss,
                    compute_3d_winding_ac_loss,
                    compute_pfc_line_winding_ac_loss,
                )
                pfc_info = self.loss_report.get("pfc_line")
                xfmr_ex = self.loss_report.get("transformer_excitation")
                if xfmr_ex is not None and is_xfmr_coupled:
                    self.winding_ac_loss = compute_3d_transformer_ac_loss(
                        self.replay.basis,
                        xfmr_ex["t_cycle_s"],
                        xfmr_ex["i_pri_cycle_a"],
                        xfmr_ex["i_sec_cycle_a"],
                        self.replay.design_summary,
                        temperature_c=temp_c,
                    )
                elif pfc_info is not None:
                    self.winding_ac_loss = compute_pfc_line_winding_ac_loss(
                        self.replay.basis, pfc_info, cyc["t_cycle_s"], cyc["i_cycle_a"],
                        self.replay.design_summary, temperature_c=temp_c,
                    )
                else:
                    self.winding_ac_loss = compute_3d_winding_ac_loss(
                        self.replay.basis, cyc["t_cycle_s"], cyc["i_cycle_a"],
                        self.replay.design_summary, temperature_c=temp_c,
                    )
            except Exception:
                self.winding_ac_loss = None
        self._populate_loss_table()
        for vp in self._viewports():
            vp.invalidate_static_caches()
        if render:
            need_rebuild = any(vp.quantity.currentData() in ("Pv", "dB") for vp in self._viewports())
            if need_rebuild:
                self.change_field(render=True)
            else:
                self.render_time()

    def _populate_loss_table(self):
        rep = self.loss_report
        if rep is None:
            return
        parts = rep["parts"]
        tot = rep["totals"]
        pfc_core = rep.get("pfc_line")
        pfc_cu = self.winding_ac_loss.get("pfc_line") if isinstance(self.winding_ac_loss, dict) else None
        cu_note = ""
        if pfc_core is not None and pfc_cu is not None:
            self.loss_header.setText(
                f"PFC整工频({pfc_core['f_line_hz']:.0f}Hz)均值: ★铁损={pfc_core['loss_total_3d_W']:.3f}W + "
                f"铜损={pfc_cu['p_cu_total_W']:.2f}W (Irms={pfc_cu['i_rms_line_a']:.1f}A) | "
                f"波峰单周期: 铁损={tot['loss_voxel_igse_W']:.3f}W + 铜损={self.winding_ac_loss['p_cu_total_W']:.2f}W"
            )
        else:
            if self.winding_ac_loss is not None:
                cu = self.winding_ac_loss
                if cu.get("component_mode") == "transformer":
                    cu_note = (
                        f" · 总铜损={cu['p_cu_total_W']:.2f}W (原边 {cu['primary']['p_cu_total_W']:.2f}W"
                        f" + 次级 {cu['secondary']['p_cu_total_W']:.2f}W, Rac/Rdc={cu['ac_factor']:.2f})"
                    )
                else:
                    cu_note = (
                        f" · 铜损={cu['p_cu_total_W']:.2f}W (DC {cu['p_cu_dc_W']:.2f} + "
                        f"集肤/气隙AC {cu['p_cu_skin_W'] + cu['p_cu_prox_gap_W']:.2f}W, Rac/Rdc={cu['ac_factor']:.2f})"
                    )
            self.loss_header.setText(
                f"分区铁损({len(parts)}区) · ★3D-iGSE={tot['loss_voxel_igse_W']:.3f}W "
                f"(波形{tot['igse_vs_se_pct']:+.1f}%/拐角{tot['crowding_pct']:+.1f}%){cu_note}"
            )
        self.loss_table.setRowCount(len(parts) + 1)
        self._table_part_ids = []
        for row_idx, r in enumerate(parts):
            self._table_part_ids.append(r["part_id"])
            vals = [
                r["name"],
                f"{r['volume_mm3']:.0f}",
                f"{r['B_dc_mT']:.1f}",
                f"{r['B_ac_pk_mT']:.1f}",
                f"{r['dB_mT']:.1f}",
                f"{r['B_local_peak_mT']:.1f}",
                f"{r['loss_se_W']:.3f}",
                f"{r['loss_igse_W']:.3f}",
                f"{r['loss_voxel_se_W']:.3f}",
                f"{r['loss_voxel_igse_W']:.3f}",
            ]
            for col, text in enumerate(vals):
                item = Qt.QTableWidgetItem(text)
                item.setTextAlignment(
                    QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter
                    if col == 0 else QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter
                )
                if col == 5:
                    item.setForeground(QtGui.QColor("#ffab70"))
                elif col == 9:
                    item.setForeground(QtGui.QColor("#4fdcc4"))
                self.loss_table.setItem(row_idx, col, item)
        self._table_part_ids.append("all")
        tot_row = len(parts)
        tot_vals = [
            "合计 (全部)",
            f"{tot['volume_mm3']:.0f}",
            f"{tot['B_dc_max_mT']:.1f}",
            "—",
            "—",
            f"{tot['B_local_peak_mT']:.1f}",
            f"{tot['loss_se_W']:.3f}",
            f"{tot['loss_igse_W']:.3f}",
            f"{tot['loss_voxel_se_W']:.3f}",
            f"{tot['loss_voxel_igse_W']:.3f}",
        ]
        bold_font = self.loss_table.font()
        bold_font.setBold(True)
        for col, text in enumerate(tot_vals):
            item = Qt.QTableWidgetItem(text)
            item.setFont(bold_font)
            item.setBackground(QtGui.QColor("#152536"))
            item.setTextAlignment(
                QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter
                if col == 0 else QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter
            )
            if col == 9:
                item.setForeground(QtGui.QColor("#4fdcc4"))
            self.loss_table.setItem(tot_row, col, item)
        base_note = rep["audit_note"]
        if self.replay.design_summary is not None and self.winding_ac_loss is not None:
            ds = self.replay.design_summary
            cu = self.winding_ac_loss
            pfc_core = rep.get("pfc_line")
            pfc_cu = cu.get("pfc_line")
            base_note = base_note.replace("；不含绕组交流铜损。", "")
            if pfc_core is not None and pfc_cu is not None:
                p_line_tot = pfc_core["loss_total_3d_W"] + pfc_cu["p_cu_total_W"]
                dt_est = p_line_tot * float(ds.get("rth_k_per_w", 10.0))
                extra_cu = (
                    f"；整工频({pfc_core['f_line_hz']:.1f}Hz, Irms={pfc_cu['i_rms_line_a']:.2f}A) 绕组({ds['winding_label']}, "
                    f"{ds['layers']}层, Ku={ds['Ku_cu_pct']:.1f}%): 铜损={pfc_cu['p_cu_total_W']:.2f}W"
                    f"(LF={pfc_cu['p_cu_dc_W']:.2f}W + HF邻近={pfc_cu['p_cu_skin_W'] + pfc_cu['p_cu_prox_gap_W']:.3f}W)，"
                    f"整周期总损={p_line_tot:.2f}W，稳态预估温升ΔT≈{dt_est:.1f}°C。"
                )
            else:
                p_tot = tot["loss_voxel_igse_W"] + cu["p_cu_total_W"]
                dt_est = p_tot * float(ds.get("rth_k_per_w", 10.0))
                extra_cu = (
                    f"；绕组({ds['winding_label']}, {ds['layers']}层, Ku={ds['Ku_cu_pct']:.1f}%): "
                    f"DC={cu['p_cu_dc_W']:.2f}W + 集肤={cu['p_cu_skin_W']:.3f}W + "
                    f"3D气隙邻近={cu['p_cu_prox_gap_W']:.3f}W，总损={p_tot:.2f}W，预估温升ΔT≈{dt_est:.1f}°C。"
                )
            self.audit_label.setText(base_note + extra_cu)
        else:
            self.audit_label.setText(base_note)
    def _on_loss_row_clicked(self, row, _col):
        if row < 0 or row >= len(getattr(self, "_table_part_ids", [])):
            return
        target = self._table_part_ids[row]
        for idx in range(self.part_combo.count()):
            if self.part_combo.itemData(idx) == target:
                self.part_combo.setCurrentIndex(idx)
                break

    def _rebuild_viewport(self, vp, render=True):
        if self.closed:
            return
        cam = vp.renderer.GetActiveCamera()
        saved_cam = (cam.GetPosition(), cam.GetFocalPoint(), cam.GetViewUp()) if vp._initialized else None
        use_loss = (
            self.baseline_snapshot["loss_report"]
            if (vp is self.view_right and self.baseline_snapshot is not None)
            else self.loss_report
        )
        pfilter = "all" if (vp is self.view_right and self.baseline_snapshot is not None) else self.part_combo.currentData()
        vp.rebuild_scene(
            self.plane_combo.currentData(),
            pfilter,
            use_loss,
            show_context=self.show_context.isChecked(),
            show_slice=self.show_slice.isChecked(),
            show_vectors=self.show_vectors.isChecked(),
            show_labels=self.show_labels.isChecked(),
            show_edges=self.edges.isChecked(),
            use_cad=self.use_cad_smooth.isChecked(),
        )
        if saved_cam is not None:
            vp.sync_camera_from(*saved_cam)
        if render:
            self.render_time()

    def change_field(self, render=True):
        if self.closed:
            return
        for vp in self._viewports():
            self._rebuild_viewport(vp, render=False)
        if render:
            self.render_time()

    def _update_layer_visibility(self):
        if self.closed:
            return
        plane = self.plane_combo.currentData()
        for vp in self._viewports():
            vp.apply_visibility(
                plane,
                show_context=self.show_context.isChecked(),
                show_slice=self.show_slice.isChecked(),
                show_vectors=self.show_vectors.isChecked(),
                show_labels=self.show_labels.isChecked(),
                render=vp.isVisible(),
            )

    def set_camera_view(self, mode, render=True):
        if self.closed:
            return
        for vp in self._viewports():
            vp.set_camera_view(mode, render=(render and vp.isVisible()))

    def set_edges(self, checked):
        if self.closed:
            return
        for vp in self._viewports():
            vp.set_edges(checked)

    def set_playback_bounds(self, t_start_s, t_stop_s):
        lo = max(float(self.replay.time[0]), float(t_start_s))
        hi = min(float(self.replay.time[-1]), float(t_stop_s))
        if hi <= lo:
            lo, hi = float(self.replay.time[0]), float(self.replay.time[-1])
        self._play_bounds = (lo, hi)

    def _update_play_speed(self):
        mult = float(self.speed_combo.currentData() or 1.0)
        self.play_timer.setInterval(max(16, int(round(40.0 / mult))))

    def _set_phase_deg(self, deg):
        deg = float(deg) % 360.0
        lo, hi = self._play_bounds
        t_s = lo + (deg / 360.0) * (hi - lo)
        with QtCore.QSignalBlocker(self.phase_slider):
            self.phase_slider.setValue(int(round(deg)))
        self.phase_deg_label.setText(f"{deg:.0f}°")
        self.time_s = t_s
        self.render_time()
        self.cursorTimeRequested.emit(t_s)

    def _on_phase_slider(self, value):
        self._set_phase_deg(float(value))

    def _step_phase(self, delta_deg):
        cur = float(self.phase_slider.value())
        self._set_phase_deg((cur + delta_deg) % 360.0)

    def _align_scope_to_cycle(self):
        lo, hi = self._play_bounds
        pad = 0.35 * max(hi - lo, 1e-9)
        self.viewRangeRequested.emit(max(float(self.replay.time[0]), lo - pad),
                                     min(float(self.replay.time[-1]), hi + pad))
        self._set_phase_deg(self.phase_slider.value())

    def _toggle_playback(self, playing):
        if self.closed:
            return
        if playing:
            self._update_play_speed()
            self._play_index = int(round(self.phase_slider.value() / 360.0 * max(1, self._play_steps - 1)))
            self.btn_play.setText("⏸ 暂停")
            self.play_timer.start()
        else:
            self.play_timer.stop()
            self.btn_play.setText("▶ 播放周期")

    def _advance_playback(self):
        if self.closed:
            self.play_timer.stop()
            return
        lo, hi = self._play_bounds
        frac = self._play_index / max(1, self._play_steps - 1)
        deg = frac * 360.0
        t_s = lo + frac * (hi - lo)
        next_idx = self._play_index + 1
        if next_idx >= self._play_steps:
            if self.loop_check.isChecked():
                next_idx = 0
            else:
                self.btn_play.setChecked(False)
                return
        self._play_index = next_idx
        with QtCore.QSignalBlocker(self.phase_slider):
            self.phase_slider.setValue(int(round(deg)))
        self.phase_deg_label.setText(f"{deg:.0f}°")
        self.time_s = t_s
        self.render_time()
        self.cursorTimeRequested.emit(t_s)

    def _on_cell_probed(self, ijk):
        if self.closed:
            return
        try:
            ni = self.replay.at(self.time_s)
        except ValueError:
            return
        self.last_probe_ijk = ijk
        self._format_probe(self.replay.basis.probe_cell(ijk, ni))

    def _format_probe(self, info):
        px, py, pz = info["pos_mm"]
        bx, by, bz = info["B_vec_mT"]
        pv_txt = ""
        if self.loss_report is not None:
            i, j, k = info["ijk"]
            pv = float(self.loss_report["Pv_kW_m3"][i, j, k])
            if pv > 0.0:
                pv_txt = f" · Pv={pv:.2f} kW/m³"
        self.probe_label.setText(
            f"探针 ({px:.1f}, {py:.1f}, {pz:.1f}) mm [{info['region_name']}] · "
            f"|B|={info['B_mT']:.2f} mT (Bx={bx:+.2f}, By={by:+.2f}, Bz={bz:+.2f}) · "
            f"|H|={info['H_A_m']:.1f} A/m{pv_txt}"
        )

    def schedule_time_s(self, time_s):
        if not self.closed:
            self.time_s = time_s
            if not self.timer.isActive():
                self.timer.start()

    def render_time(self):
        if self.closed:
            return
        key = self.view_left.quantity.currentData()
        try:
            current_a = self.replay.current_at(self.time_s)
            ni = self.replay.at(self.time_s)
        except ValueError:
            for vp in self._active_viewports():
                vp.hide_out_of_range()
            self.readout.setText('<span style="color:#f0a860">游标超出当前绕组电流记录范围</span>')
        else:
            ni = self.replay.at(self.time_s) + (self.replay.at_secondary(self.time_s) if self.replay.current_sec is not None else 0.0)
            show_slice = self.show_slice.isChecked()
            show_vectors = self.show_vectors.isChecked()
            self.view_left.update_excitation(ni, show_slice=show_slice, show_vectors=show_vectors)
            if self.dual_view_check.isChecked():
                if self.baseline_snapshot is not None:
                    try:
                        b_ni = self.baseline_snapshot["replay"].at(self.time_s)
                        self.view_right.update_excitation(b_ni, show_slice=show_slice, show_vectors=show_vectors)
                    except ValueError:
                        self.view_right.hide_out_of_range()
                else:
                    self.view_right.update_excitation(ni, show_slice=show_slice, show_vectors=show_vectors)

            lo, hi = self._play_bounds
            if hi > lo and lo <= self.time_s <= hi:
                deg = (self.time_s - lo) / (hi - lo) * 360.0
                with QtCore.QSignalBlocker(self.phase_slider):
                    self.phase_slider.setValue(int(round(deg)))
                self.phase_deg_label.setText(f"{deg:.0f}°")

            stats = self.replay.basis.summary_stats(key, ni)
            peak_stats = self.replay.basis.summary_stats("B", self.replay.peak_excitation)
            bsat_mt = self.bsat_spin.value()
            util = (stats["core_max_b_mT"] / bsat_mt * 100.0) if bsat_mt > 0 else 0.0
            if util >= 95.0:
                sat_color, sat_tag = "#ff6b6b", "饱和风险!"
            elif util >= 75.0:
                sat_color, sat_tag = "#f5b851", "接近饱和"
            else:
                sat_color, sat_tag = "#4fdcc4", "安全"
            pol_arrow = "↑(+)" if ni >= 0 else "↓(−)"
            loss_chip = ""
            if self.loss_report is not None:
                pfc_core = self.loss_report.get("pfc_line")
                pfc_cu = self.winding_ac_loss.get("pfc_line") if isinstance(self.winding_ac_loss, dict) else None
                if pfc_core is not None and pfc_cu is not None:
                    loss_chip = (
                        f" · ★{pfc_core['f_line_hz']:.0f}Hz铁损 <b style='color:#4fdcc4'>{pfc_core['loss_total_3d_W']:.3f}W</b>"
                        f" + 铜损 <b style='color:#ffb74d'>{pfc_cu['p_cu_total_W']:.2f}W</b>"
                    )
                else:
                    p_core = self.loss_report["totals"]["loss_voxel_igse_W"]
                    if self.winding_ac_loss is not None:
                        p_cu = self.winding_ac_loss["p_cu_total_W"]
                        loss_chip = (
                            f" · ★铁损 <b style='color:#4fdcc4'>{p_core:.3f}W</b>"
                            f" + 铜损 <b style='color:#ffb74d'>{p_cu:.2f}W</b>"
                        )
                    else:
                        loss_chip = f" · ★铁损 <b style='color:#4fdcc4'>{p_core:.3f}W</b>"
            l3d = self.replay.l_3d_uH
            design_line = ""
            if self.replay.design_summary is not None:
                ds = self.replay.design_summary
                l3d_txt = ""
                if l3d is not None and ds["target_L_uH"] > 0:
                    err_pct = (l3d / ds["target_L_uH"] - 1.0) * 100.0
                    l3d_txt = f" / L<sub>3D</sub>=<b>{l3d:.1f}μH</b>({err_pct:+.0f}%)"
                design_line = (
                    f" · <span style='color:#9ec5e8'>L={ds['L_achieved_uH']:.1f}μH{l3d_txt} · "
                    f"{ds['gap_segments']}段({ds['seg_gap_mm']:.2f}mm) · {len(self.replay.basis.axis)}³</span>"
                )
            elif l3d is not None:
                design_line = f" · <span style='color:#9ec5e8'>L<sub>3D</sub>=<b>{l3d:.1f}μH</b> · {len(self.replay.basis.axis)}³</span>"
            self.readout.setText(
                f"<b>t = {self.time_s * 1000:.6g} ms</b> · {self.replay.signal_id} = <b>{current_a:+.3f} A</b> · "
                f"NI = <b>{ni:+.2f} A·turn</b> {pol_arrow}<br>"
                f"磁芯 |B|<sub>max</sub> = <b>{stats['core_max_b_mT']:.2f} mT</b> · "
                f"|B|<sub>avg</sub> = {stats['core_mean_b_mT']:.2f} mT · "
                f"峰值 = {peak_stats['core_max_b_mT']:.2f} mT{loss_chip}<br>"
                f"饱和裕度 (<span style='color:{sat_color}'><b>{util:.1f}% · {sat_tag}</b></span> @ {bsat_mt:.0f} mT){design_line}"
            )
            if self.last_probe_ijk is not None:
                self._format_probe(self.replay.basis.probe_cell(self.last_probe_ijk, ni))

    def shutdown(self):
        if not self.closed:
            self.closed = True
            self.timer.stop()
            self.play_timer.stop()
            for vp in self._viewports():
                vp.shutdown()

_FALLBACK_MATERIALS = (
    ("3C95 (MnZn Ferrite)", "3C95", 3000.0, 410.0),
    ("N87 (MnZn Ferrite)", "N87", 2200.0, 390.0),
    ("3C90 (MnZn Ferrite)", "3C90", 2300.0, 380.0),
    ("PC95 (MnZn Ferrite)", "PC95", 3300.0, 410.0),
    ("铁氧体通用 (线性 μr=500)", "Ferrite-500", 500.0, 350.0),
    ("磁粉芯参考 (线性 μr=60)", "Powder-60", 60.0, 1050.0),
)


def _load_material_presets():
    """Populate material presets using read-only OpenMagnetics catalog when installed."""
    presets = []
    try:
        from tools.magnetic_catalog import material_properties
    except Exception:
        material_properties = None
    for label, name, fb_mu, fb_bsat_mt in _FALLBACK_MATERIALS:
        mu_val, bsat_mt, src_tag = fb_mu, fb_bsat_mt, "内置参考"
        if material_properties is not None and name in ("3C95", "N87", "3C90", "PC95"):
            try:
                props = material_properties(name, temperature_c=100.0)
                if props.get("mu_i"):
                    mu_val = float(props["mu_i"])
                if props.get("b_sat_T"):
                    bsat_mt = float(props["b_sat_T"]) * 1000.0
                src_tag = "OpenMagnetics@100°C"
            except Exception:
                pass
        presets.append((f"{label} [{src_tag}]", name, mu_val, bsat_mt))
    presets.append(("自定义参数", "Custom", None, None))
    return presets


_CURATED_MAS_CORES = (
    "E 42/21/15", "PQ 35/35", "PQ 40/40", "PQ 50/50",
    "E 32/16/9", "E 25/13/7", "E 55/28/21", "E 65/32/27",
    "ETD 49/25/16", "ETD 59/31/22", "EC 41/19/12", "EC 52/24/14",
    "ER 28/14/11", "RM 12", "P 30/19",
)

_GRID_OPTIONS = (
    ("24³ (极速 ~0.03s)", 24),
    ("32³ (快速 ~0.05s)", 32),
    ("40³ (标准 ~0.08s)", 40),
    ("48³ (较细 ~0.16s)", 48),
    ("64³ (交互快算 ~0.9s)", 64),
    ("80³ (毫米级 ~1.8s)", 80),
    ("96³ (高清 ~3.5s)", 96),
    ("112³ (精细 ~6.5s)", 112),
    ("128³ (默认超精细 ~10s)", 128),
)


class _SolveWorker(QtCore.QThread):
    """Background 3-D magnetostatic solver thread so 80^3..128^3 solves never freeze the UI."""

    finishedReplay = QtCore.Signal(object)
    failed = QtCore.Signal(str)

    def __init__(self, solve_fn, parent=None):
        super().__init__(parent)
        self._solve_fn = solve_fn

    def run(self):
        try:
            rep = self._solve_fn()
        except Exception as exc:
            self.failed.emit(str(exc))
            return
        self.finishedReplay.emit(rep)


class MagneticWizardDialog(Qt.QDialog):
    """Interactive OpenMagnetics/MAS Core, Winding, Inductance & Distributed-Gap Designer."""

    def __init__(self, parent, capture, *, initial_design=None, initial_replay=None):
        super().__init__(parent)
        self.capture = capture
        self.replay = None
        self._last_design = None
        self._worker = None
        self.setWindowTitle("磁芯与绕组混合设计器（OpenMagnetics/MAS 国际标准库 + 3D 双视图）")
        self.setMinimumWidth(640)
        self.setStyleSheet(
            "QDialog { background:#0f1924; color:#e2eef9; }"
            "QLabel { color:#d4e3f2; font-size:12px; }"
            "QCheckBox { color:#d4e3f2; font-size:12px; }"
            "QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox { "
            "  background:#172534; color:#eef6ff; border:1px solid #304963; border-radius:4px; padding:3px 6px; min-height:22px; }"
            "QPushButton { background:#1c3147; color:#e8f3ff; border:1px solid #355474; border-radius:4px; padding:4px 10px; min-height:22px; }"
            "QPushButton:hover { background:#25415e; }"
        )

        root_lay = Qt.QVBoxLayout(self)
        root_lay.setSpacing(6)
        form = Qt.QFormLayout()
        form.setSpacing(6)
        root_lay.addLayout(form)

        # 1. WFS current channel & component type
        self.signal_combo = Qt.QComboBox()
        current_keys = [
            k for k, s in capture.signals.items()
            if not s.binary and s.describe().get("unit") == "A"
        ]
        current_keys.sort(key=lambda k: (0 if any(t in k.lower() for t in ("il", "ind", "pri", "i_l")) else 1, k))
        for key in current_keys:
            meta = capture.signals[key].describe()
            self.signal_combo.addItem(f"{meta['label']} ({key})", key)
        form.addRow("激励电流通道 (WFS):", self.signal_combo)

        dev_row = Qt.QHBoxLayout()
        self.device_edit = Qt.QLineEdit("L1")
        self.mode_combo = Qt.QComboBox()
        self.mode_combo.addItem("功率电感 (Inductor)", "inductor")
        self.mode_combo.addItem("隔离变压器 (Transformer Np:Ns)", "transformer")
        dev_row.addWidget(self.device_edit, 1)
        dev_row.addWidget(self.mode_combo, 2)
        form.addRow("磁件位号与类型:", dev_row)

        # 2. OpenMagnetics/MAS Core Family Filter + Search + Core Shape Selector (2,287 shapes!)
        core_filter_row = Qt.QHBoxLayout()
        self.core_family_combo = Qt.QComboBox()
        for flabel, fkey in (
            ("常用精选 (OpenMagnetics/MAS)", "curated"),
            ("E / EE 磁芯 (MAS)", "e"),
            ("PQ 磁芯 (MAS)", "pq"),
            ("ETD 磁芯 (MAS)", "etd"),
            ("RM 磁芯 (MAS)", "rm"),
            ("EC 磁芯 (MAS)", "ec"),
            ("ER 磁芯 (MAS)", "er"),
            ("P 罐型磁芯 (MAS)", "p"),
            ("EQ 磁芯 (MAS)", "eq"),
            ("EI 磁芯 (MAS)", "ei"),
            ("Planar 平面磁芯 (MAS)", "planar"),
            ("T 环形磁芯 (MAS 1292种)", "t"),
            ("全部 OpenMagnetics (2287种)", "all"),
            ("导入外部 STEP 磁芯…", "__step__"),
        ):
            self.core_family_combo.addItem(flabel, fkey)
        self.core_search_edit = Qt.QLineEdit()
        self.core_search_edit.setPlaceholderText("搜索型号如 PQ40 / ETD49 / E 42…")
        core_filter_row.addWidget(self.core_family_combo, 2)
        core_filter_row.addWidget(self.core_search_edit, 2)
        form.addRow("磁芯标准库筛选:", core_filter_row)

        self.core_combo = Qt.QComboBox()
        form.addRow("磁芯型号 (实尺寸):", self.core_combo)

        step_row = Qt.QHBoxLayout()
        self.step_edit = Qt.QLineEdit()
        self.step_edit.setPlaceholderText("选择 core-only .step / .stp 文件")
        self.step_browse = Qt.QPushButton("浏览…")
        step_row.addWidget(self.step_edit, 1)
        step_row.addWidget(self.step_browse)
        self.step_widget = Qt.QWidget()
        self.step_widget.setLayout(step_row)
        self.step_widget.setVisible(False)
        form.addRow("STEP 路径:", self.step_widget)

        # 3. Core Material Selector (curated + full 1,155 OpenMagnetics materials search)
        mat_filter_row = Qt.QHBoxLayout()
        self.material_combo = Qt.QComboBox()
        self._materials = _load_material_presets()
        for label, name, mu_val, bsat_mt in self._materials:
            self.material_combo.addItem(label, (name, mu_val, bsat_mt))
        self.mat_search_edit = Qt.QLineEdit()
        self.mat_search_edit.setPlaceholderText("搜 MAS 1155种材料 (如 N97 / 3F3 / PC200)")
        self.btn_mat_search = Qt.QPushButton("搜材料")
        mat_filter_row.addWidget(self.material_combo, 3)
        mat_filter_row.addWidget(self.mat_search_edit, 2)
        mat_filter_row.addWidget(self.btn_mat_search)
        form.addRow("磁芯材料 (MAS):", mat_filter_row)

        # 4. Winding Conductor Selector (Smart Litz + OpenMagnetics 4,340 commercial wires!)
        wire_filter_row = Qt.QHBoxLayout()
        self.wire_cat_combo = Qt.QComboBox()
        for wclabel, wckey in (
            ("常用/自动选线", "presets"),
            ("OpenMagnetics Litz (1628种)", "litz"),
            ("OpenMagnetics Round (1382种)", "round"),
            ("OpenMagnetics Foil (29种)", "foil"),
        ):
            self.wire_cat_combo.addItem(wclabel, wckey)
        self.wire_search_edit = Qt.QLineEdit()
        self.wire_search_edit.setPlaceholderText("搜线规如 100x0.1 / 1.2…")
        wire_filter_row.addWidget(self.wire_cat_combo, 2)
        wire_filter_row.addWidget(self.wire_search_edit, 2)
        form.addRow("绕组线规筛选:", wire_filter_row)

        self.winding_combo = Qt.QComboBox()
        form.addRow("绕组线规:", self.winding_combo)

        # 5. Target Inductance L + Turns N + Auto-recommend N
        ind_row = Qt.QHBoxLayout()
        self.inductance_spin = Qt.QDoubleSpinBox()
        self.inductance_spin.setRange(1.0, 50000.0)
        self.inductance_spin.setSingleStep(10.0)
        self.inductance_spin.setDecimals(1)
        self.inductance_spin.setSuffix(" μH")
        self.inductance_spin.setValue(180.0)
        ind_row.addWidget(self.inductance_spin, 1)
        ind_row.addWidget(Qt.QLabel("原边匝数 N:"))
        self.turns_spin = Qt.QSpinBox()
        self.turns_spin.setRange(1, 10000)
        self.turns_spin.setValue(24)
        ind_row.addWidget(self.turns_spin)
        self.btn_rec_turns = Qt.QPushButton("按B_sat推荐N")
        self.btn_rec_turns.setToolTip("根据目标电感 L、峰值电流与 B_sat 自动计算安全最小匝数")
        ind_row.addWidget(self.btn_rec_turns)
        form.addRow("目标电感 / 匝数:", ind_row)

        sec_row = Qt.QHBoxLayout()
        sec_row.setContentsMargins(0, 0, 0, 0)
        self.sec_turns_spin = Qt.QSpinBox()
        self.sec_turns_spin.setRange(0, 10000)
        self.sec_turns_spin.setValue(10)
        self.polarity_combo = Qt.QComboBox()
        self.polarity_combo.addItem("+1 (正向)", 1)
        self.polarity_combo.addItem("-1 (反向)", -1)
        self.arrangement_combo = Qt.QComboBox()
        self.arrangement_combo.addItem("同心 P-S", "concentric")
        self.arrangement_combo.addItem("交错 P-S-P", "interleaved")
        self.sec_signal_combo = Qt.QComboBox()
        self.sec_signal_combo.addItem("按匝比折算", None)
        for key in current_keys:
            meta = capture.signals[key].describe()
            self.sec_signal_combo.addItem(f"{meta['label']} ({key})", key)
        for i in range(1, self.sec_signal_combo.count()):
            if any(tok in (self.sec_signal_combo.itemData(i) or "").lower() for tok in ("isec", "i_sec", "sec")):
                self.sec_signal_combo.setCurrentIndex(i)
                break
        sec_row.addWidget(Qt.QLabel("次级Ns:"))
        sec_row.addWidget(self.sec_turns_spin, 1)
        sec_row.addWidget(Qt.QLabel("排布:"))
        sec_row.addWidget(self.arrangement_combo, 1)
        sec_row.addWidget(Qt.QLabel("次级电流:"))
        sec_row.addWidget(self.sec_signal_combo, 1)
        sec_row.addWidget(Qt.QLabel("极性:"))
        sec_row.addWidget(self.polarity_combo, 1)
        self.sec_row_widget = Qt.QWidget()
        self.sec_row_widget.setLayout(sec_row)
        form.addRow("次级 / 极性:", self.sec_row_widget)

        # 6. Distributed air-gap segments (1..4) + auto-solve gap vs manual override
        gap_row = Qt.QHBoxLayout()
        self.gap_seg_combo = Qt.QComboBox()
        self.gap_seg_combo.addItem("1 段集中气隙", 1)
        self.gap_seg_combo.addItem("2 段分布气隙 (推荐)", 2)
        self.gap_seg_combo.addItem("3 段分布气隙", 3)
        self.gap_seg_combo.addItem("4 段分布气隙", 4)
        self.gap_seg_combo.setCurrentIndex(1)
        self.auto_gap_check = Qt.QCheckBox("按L自动算气隙")
        self.auto_gap_check.setChecked(True)
        self.gap_spin = Qt.QDoubleSpinBox()
        self.gap_spin.setRange(0.0, 20.0)
        self.gap_spin.setSingleStep(0.2)
        self.gap_spin.setDecimals(2)
        self.gap_spin.setSuffix(" mm(总)")
        self.gap_spin.setValue(2.0)
        self.gap_spin.setEnabled(False)
        gap_row.addWidget(self.gap_seg_combo, 2)
        gap_row.addWidget(self.auto_gap_check)
        gap_row.addWidget(self.gap_spin, 1)
        form.addRow("气隙段数 / 总长度:", gap_row)

        # 7. Material overrides & full 24^3..128^3 3-D solver grid selector
        mat_row = Qt.QHBoxLayout()
        self.mur_spin = Qt.QDoubleSpinBox()
        self.mur_spin.setRange(1.0, 20000.0)
        self.mur_spin.setSingleStep(100.0)
        self.mur_spin.setDecimals(0)
        self.mur_spin.setValue(3000.0)
        self.bsat_spin = Qt.QDoubleSpinBox()
        self.bsat_spin.setRange(50.0, 2500.0)
        self.bsat_spin.setSingleStep(20.0)
        self.bsat_spin.setDecimals(0)
        self.bsat_spin.setSuffix(" mT")
        self.bsat_spin.setValue(410.0)
        self.grid_combo = Qt.QComboBox()
        for glabel, gval in _GRID_OPTIONS:
            self.grid_combo.addItem(glabel, gval)
        self.grid_combo.setCurrentIndex(8)  # Default 128^3 ultra-fine mesh
        mat_row.addWidget(Qt.QLabel("μr:"))
        mat_row.addWidget(self.mur_spin)
        mat_row.addWidget(Qt.QLabel("B_sat:"))
        mat_row.addWidget(self.bsat_spin)
        mat_row.addWidget(Qt.QLabel("3D网格:"))
        mat_row.addWidget(self.grid_combo, 1)
        form.addRow("物性与网格:", mat_row)

        # 8. Live Analytical Engineering Preview Card
        self.preview_card = Qt.QLabel("")
        self.preview_card.setWordWrap(True)
        self.preview_card.setMinimumHeight(94)
        self.preview_card.setTextFormat(QtCore.Qt.TextFormat.RichText)
        self.preview_card.setStyleSheet(
            "background:#101b26; color:#dce8f5; border:1px solid #2b4157; "
            "border-radius:5px; padding:7px 9px; font-size:11.5px;"
        )
        root_lay.addWidget(self.preview_card)

        self.status_label = Qt.QLabel("")
        self.status_label.setWordWrap(True)
        self.status_label.setStyleSheet("color:#9eb5cc; font-size:11px;")
        root_lay.addWidget(self.status_label)

        self.buttons = Qt.QDialogButtonBox(
            Qt.QDialogButtonBox.StandardButton.Ok | Qt.QDialogButtonBox.StandardButton.Cancel
        )
        self.ok_btn = self.buttons.button(Qt.QDialogButtonBox.StandardButton.Ok)
        self.ok_btn.setText("应用设计并求解 3D 双视图")
        self.buttons.button(Qt.QDialogButtonBox.StandardButton.Cancel).setText("取消")
        if not current_keys:
            self.ok_btn.setEnabled(False)
            self.status_label.setText("当前波形中没有单位为 A 的非二进制电流通道。")
        root_lay.addWidget(self.buttons)

        # Populate OpenMagnetics core & wire lists before applying recalled state
        self._populate_core_combo()
        self._populate_winding_combo()
        if initial_replay is not None:
            self.device_edit.setText(initial_replay.device_id)
            for i in range(self.signal_combo.count()):
                if self.signal_combo.itemData(i) == initial_replay.signal_id:
                    self.signal_combo.setCurrentIndex(i)
                    break
        if isinstance(initial_design, dict):
            self._apply_initial_design(initial_design)

        # Connect signals
        self.signal_combo.currentIndexChanged.connect(self._update_design_preview)
        self.sec_signal_combo.currentIndexChanged.connect(self._update_design_preview)
        self.arrangement_combo.currentIndexChanged.connect(self._update_design_preview)
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        self.core_family_combo.currentIndexChanged.connect(self._populate_core_combo)
        self.core_search_edit.textChanged.connect(self._populate_core_combo)
        self.core_combo.currentIndexChanged.connect(self._on_core_changed)
        self.material_combo.currentIndexChanged.connect(self._on_material_changed)
        self.btn_mat_search.clicked.connect(self._search_mas_materials)
        self.mat_search_edit.returnPressed.connect(self._search_mas_materials)
        self.wire_cat_combo.currentIndexChanged.connect(self._populate_winding_combo)
        self.wire_search_edit.textChanged.connect(self._populate_winding_combo)
        self.winding_combo.currentIndexChanged.connect(self._update_design_preview)
        self.inductance_spin.valueChanged.connect(self._update_design_preview)
        self.turns_spin.valueChanged.connect(self._update_design_preview)
        self.sec_turns_spin.valueChanged.connect(self._update_design_preview)
        self.gap_seg_combo.currentIndexChanged.connect(self._update_design_preview)
        self.auto_gap_check.toggled.connect(self._on_auto_gap_toggled)
        self.gap_spin.valueChanged.connect(self._update_design_preview)
        self.mur_spin.valueChanged.connect(self._update_design_preview)
        self.bsat_spin.valueChanged.connect(self._update_design_preview)
        self.grid_combo.currentIndexChanged.connect(self._update_design_preview)
        self.btn_rec_turns.clicked.connect(self._recommend_turns)
        self.step_browse.clicked.connect(self._browse_step)
        self.buttons.accepted.connect(self._start_async_solve)
        self.buttons.rejected.connect(self.reject)

        self._on_mode_changed()
        self._on_material_changed()
        self._on_core_changed()

    def _populate_core_combo(self):
        from tools.magnetic_design import STANDARD_CORES
        fam = self.core_family_combo.currentData()
        q = self.core_search_edit.text().strip()
        prev = self.core_combo.currentData()
        with QtCore.QSignalBlocker(self.core_combo):
            self.core_combo.clear()
            if fam == "__step__":
                self.core_combo.addItem("外部 STEP 磁芯文件…", "__step__")
            elif fam == "curated" and not q:
                for name in _CURATED_MAS_CORES:
                    self.core_combo.addItem(f"{name} [OpenMagnetics/MAS]", name)
                self.core_combo.addItem(STANDARD_CORES["ROD-REF"]["label"], "ROD-REF")
            else:
                try:
                    from tools.magnetic_catalog import list_core_shapes
                    mas_fam = None if fam in ("curated", "all") else fam
                    items = list_core_shapes(family=mas_fam, search=q or None, limit=180)
                    for it in items:
                        self.core_combo.addItem(f"{it['name']} [{it['family'].upper()} · MAS]", it["name"])
                except Exception:
                    for cname, cdata in STANDARD_CORES.items():
                        if not q or q.lower() in cname.lower():
                            self.core_combo.addItem(cdata["label"], cname)
            if self.core_combo.count() == 0:
                self.core_combo.addItem(f"未找到匹配 “{q}” 的磁芯", "__none__")
            if prev:
                for i in range(self.core_combo.count()):
                    if self.core_combo.itemData(i) == prev:
                        self.core_combo.setCurrentIndex(i)
                        break
        self._on_core_changed()
    def _search_mas_materials(self):
        q = self.mat_search_edit.text().strip()
        if not q:
            return
        try:
            from tools.magnetic_catalog import list_core_materials, material_properties
            hits = list_core_materials(search=q, limit=40)
        except Exception as exc:
            self.status_label.setText(f"OpenMagnetics 材料搜索不可用：{exc}")
            return
        if not hits:
            self.status_label.setText(f"未找到包含 {q!r} 的 OpenMagnetics 材料")
            return
        with QtCore.QSignalBlocker(self.material_combo):
            self.material_combo.clear()
            for h in hits:
                name = h["name"]
                mu_val, bsat_mt = None, None
                try:
                    p = material_properties(name, temperature_c=100.0)
                    mu_val = p.get("mu_i")
                    bsat_mt = p["b_sat_T"] * 1000.0 if p.get("b_sat_T") else None
                except Exception:
                    pass
                tag = f"{name} ({h['family']}) [MAS]" if h["family"] else f"{name} [MAS]"
                self.material_combo.addItem(tag, (name, mu_val, bsat_mt))
        self.status_label.setText(f"找到 {len(hits)} 种 OpenMagnetics 材料")
        self._on_material_changed()

    def _populate_winding_combo(self):
        from tools.magnetic_design import WINDING_PRESETS
        cat = self.wire_cat_combo.currentData()
        q = self.wire_search_edit.text().strip()
        prev = self.winding_combo.currentData()
        with QtCore.QSignalBlocker(self.winding_combo):
            self.winding_combo.clear()
            if cat == "presets" and not q:
                for wkey, wdata in WINDING_PRESETS.items():
                    self.winding_combo.addItem(wdata["label"], wkey)
            else:
                try:
                    from tools.magnetic_catalog import list_wires
                    wtype = None if cat == "presets" else cat
                    items = list_wires(wire_type=wtype, search=q or None, limit=150)
                    for it in items:
                        self.winding_combo.addItem(f"{it['name']} [MAS]", f"mas_wire:{it['name']}")
                except Exception:
                    for wkey, wdata in WINDING_PRESETS.items():
                        self.winding_combo.addItem(wdata["label"], wkey)
            if self.winding_combo.count() == 0:
                self.winding_combo.addItem(WINDING_PRESETS["auto_litz_0.1"]["label"], "auto_litz_0.1")
            if prev:
                for i in range(self.winding_combo.count()):
                    if self.winding_combo.itemData(i) == prev:
                        self.winding_combo.setCurrentIndex(i)
                        break
        self._update_design_preview()

    def _apply_initial_design(self, ds):
        for combo, key in (
            (self.mode_combo, ds.get("component_mode")),
            (self.gap_seg_combo, ds.get("gap_segments")),
            (self.grid_combo, ds.get("grid_n")),
        ):
            if key is None:
                continue
            for i in range(combo.count()):
                if combo.itemData(i) == key:
                    combo.setCurrentIndex(i)
                    break
        cname = ds.get("core_name")
        if cname:
            found = False
            for i in range(self.core_combo.count()):
                if self.core_combo.itemData(i) == cname:
                    self.core_combo.setCurrentIndex(i)
                    found = True
                    break
            if not found:
                self.core_combo.insertItem(0, f"{cname} [OpenMagnetics/MAS]", cname)
                self.core_combo.setCurrentIndex(0)
        wname = ds.get("winding_name")
        if wname:
            found = False
            for i in range(self.winding_combo.count()):
                if self.winding_combo.itemData(i) == wname:
                    self.winding_combo.setCurrentIndex(i)
                    found = True
                    break
            if not found:
                self.winding_combo.insertItem(0, ds.get("winding_label", wname), wname)
                self.winding_combo.setCurrentIndex(0)
        if ds.get("material_name"):
            mname = ds["material_name"]
            found = False
            for i in range(self.material_combo.count()):
                if self.material_combo.itemData(i)[0] == mname:
                    self.material_combo.setCurrentIndex(i)
                    found = True
                    break
            if not found:
                self.material_combo.insertItem(0, f"{mname} [MAS]", (mname, None, None))
                self.material_combo.setCurrentIndex(0)
        if ds.get("target_L_uH"):
            self.inductance_spin.setValue(float(ds["target_L_uH"]))
        if ds.get("turns"):
            self.turns_spin.setValue(int(ds["turns"]))
        if ds.get("secondary_turns"):
            self.sec_turns_spin.setValue(int(ds["secondary_turns"]))
        if ds.get("winding_arrangement"):
            for i in range(self.arrangement_combo.count()):
                if self.arrangement_combo.itemData(i) == ds["winding_arrangement"]:
                    self.arrangement_combo.setCurrentIndex(i)
                    break
        if ds.get("auto_gap") is False:
            self.auto_gap_check.setChecked(False)
            self.gap_spin.setValue(float(ds.get("total_gap_mm", 0.0)))

    def _current_stats(self):
        key = self.signal_combo.currentData()
        if not key or key not in self.capture.signals:
            return 10.0, 7.0
        vals = np.asarray(self.capture.signals[key].value, dtype=float)
        if vals.size == 0:
            return 10.0, 7.0
        half = vals[len(vals) // 2:] if len(vals) >= 20 else vals
        pk_all = float(np.max(np.abs(vals)))
        pk_ss = float(np.max(np.abs(half)))
        i_peak = pk_ss if (pk_ss > 0.0 and pk_all > 1.8 * pk_ss) else pk_all
        i_rms = float(np.sqrt(np.mean(half ** 2)))
        return max(i_peak, 1e-3), max(i_rms, 1e-3)
    def _on_mode_changed(self):
        is_xfmr = self.mode_combo.currentData() == "transformer"
        self.sec_turns_spin.setEnabled(is_xfmr)
        self.arrangement_combo.setEnabled(is_xfmr)
        self.sec_signal_combo.setEnabled(is_xfmr)
        if is_xfmr and self.device_edit.text().strip() == "L1":
            self.device_edit.setText("T1")
        elif not is_xfmr and self.device_edit.text().strip() == "T1":
            self.device_edit.setText("L1")
        self._update_design_preview()

    def _on_core_changed(self):
        is_step = self.core_combo.currentData() == "__step__"
        self.step_widget.setVisible(is_step)
        self.auto_gap_check.setEnabled(not is_step)
        self.gap_seg_combo.setEnabled(not is_step)
        self.inductance_spin.setEnabled(not is_step)
        self.btn_rec_turns.setEnabled(not is_step)
        self.gap_spin.setEnabled((not is_step) and (not self.auto_gap_check.isChecked()))
        self._update_design_preview()

    def _on_auto_gap_toggled(self, checked):
        is_step = self.core_combo.currentData() == "__step__"
        self.gap_spin.setEnabled((not is_step) and (not checked))
        self._update_design_preview()

    def _on_material_changed(self):
        data = self.material_combo.currentData()
        if data is None:
            return
        _, mu_val, bsat_mt = data
        if mu_val is not None:
            self.mur_spin.setValue(mu_val)
        if bsat_mt is not None:
            self.bsat_spin.setValue(bsat_mt)
        self._update_design_preview()

    def _recommend_turns(self):
        core_name = self.core_combo.currentData()
        if not core_name or core_name == "__step__":
            return
        from tools.magnetic_design import recommend_turns
        i_pk, _ = self._current_stats()
        rec_n = recommend_turns(
            core_name, self.inductance_spin.value(), i_pk,
            b_sat_T=self.bsat_spin.value() / 1000.0,
        )
        self.turns_spin.setValue(rec_n)

    def _update_design_preview(self):
        core_name = self.core_combo.currentData()
        if not core_name or core_name == "__none__":
            self._last_design = None
            self.ok_btn.setEnabled(False)
            self.preview_card.setText(
                "<span style='color:#f5b851'>⚠ 未找到匹配磁芯，请修改上方搜索词（支持如 PQ3535 / PQ 35/35 / ETD49 / EE42）或切换磁芯家族。</span>"
            )
            return
        self.ok_btn.setEnabled(self.signal_combo.count() > 0)
        i_pk, i_rms = self._current_stats()
        n = int(self.grid_combo.currentData() or 128)
        if core_name == "__step__":
            self._last_design = None
            self.preview_card.setText(
                f"<b>外部 STEP 模式 ({n}³ 网格)</b> · WFS I<sub>peak</sub>={i_pk:.2f} A, I<sub>rms</sub>≈{i_rms:.2f} A<br>"
                "使用 CadQuery 体素化 STEP 实体并保留光滑 CAD 表面。"
            )
            return
        from tools.magnetic_design import design_inductor, design_llc_transformer
        manual_gap = None if self.auto_gap_check.isChecked() else float(self.gap_spin.value())
        is_xfmr = self.mode_combo.currentData() == "transformer" and int(self.sec_turns_spin.value()) > 0
        try:
            if is_xfmr:
                sec_key = self.sec_signal_combo.currentData()
                sec_turns = int(self.sec_turns_spin.value())
                if sec_key and sec_key in self.capture.signals:
                    s_vals = np.asarray(self.capture.signals[sec_key].value, dtype=float)
                    s_half = s_vals[len(s_vals) // 2:] if len(s_vals) >= 20 else s_vals
                    i_sec_rms = max(float(np.sqrt(np.mean(s_half ** 2))), 1e-3)
                else:
                    i_sec_rms = i_rms * (float(self.turns_spin.value()) / max(sec_turns, 1))
                im_pk_est = i_pk * 0.45 if "im_a" not in self.capture.signals else float(
                    np.max(np.abs(np.asarray(self.capture.signals["im_a"].value, dtype=float)))
                )
                ds = design_llc_transformer(
                    core_name=core_name,
                    material_name=self.material_combo.currentData()[0],
                    target_Lm_uH=float(self.inductance_spin.value()),
                    turns_p=int(self.turns_spin.value()),
                    turns_s=sec_turns,
                    gap_segments=int(self.gap_seg_combo.currentData()),
                    manual_gap_mm=manual_gap,
                    winding_arrangement=self.arrangement_combo.currentData() or "concentric",
                    primary_winding_name=self.winding_combo.currentData(),
                    i_pri_rms_a=i_rms,
                    i_sec_rms_a=i_sec_rms,
                    i_m_peak_a=im_pk_est,
                    b_sat_T=float(self.bsat_spin.value()) / 1000.0,
                    mu_r=float(self.mur_spin.value()),
                    grid_n=n,
                    auto_gap=self.auto_gap_check.isChecked(),
                )
            else:
                ds = design_inductor(
                    core_name=core_name,
                    material_name=self.material_combo.currentData()[0],
                    component_mode=self.mode_combo.currentData(),
                    secondary_turns=int(self.sec_turns_spin.value()),
                    target_L_uH=float(self.inductance_spin.value()),
                    turns=int(self.turns_spin.value()),
                    gap_segments=int(self.gap_seg_combo.currentData()),
                    manual_gap_mm=manual_gap,
                    winding_name=self.winding_combo.currentData(),
                    i_peak_a=i_pk,
                    i_rms_a=i_rms,
                    b_sat_T=float(self.bsat_spin.value()) / 1000.0,
                    mu_r=float(self.mur_spin.value()),
                    grid_n=n,
                    auto_gap=self.auto_gap_check.isChecked(),
                )
        except Exception as exc:
            self.preview_card.setText(f"<span style='color:#ff7b7b'>设计核算失败：{exc}</span>")
            return
        self._last_design = ds
        if self.auto_gap_check.isChecked():
            with QtCore.QSignalBlocker(self.gap_spin):
                self.gap_spin.setValue(ds["total_gap_mm"])
        h_mm = (2.0 * ds["half_width_m"] / n) * 1000.0
        warns = list(ds["warnings"])
        if ds["seg_gap_mm"] > 0.0 and ds["seg_gap_mm"] < 0.75 * h_mm:
            warns.append(f"单段气隙 {ds['seg_gap_mm']:.2f}mm < 格距 h={h_mm:.2f}mm，建议选 96³ 或 128³ 网格精细解析")
        warn_html = ("<br><span style='color:#f5b851'>⚠ " + "；".join(warns) + "</span>") if warns else ""
        self.preview_card.setText(
            f"<b>{ds['core_name']} ({ds['core_source']}) · {ds['material_name']}</b> · "
            f"Ae={ds['Ae_mm2']:.0f}mm², Ve={ds['Ve_mm3']/1e3:.1f}cm³ · 格距 h=<b>{h_mm:.2f} mm</b> ({n}³)<br>"
            f"WFS I<sub>pk</sub>={i_pk:.2f} A, I<sub>rms</sub>≈{i_rms:.2f} A · "
            f"计算气隙: <b>{ds['gap_segments']}段×{ds['seg_gap_mm']:.2f}mm</b> (总 {ds['total_gap_mm']:.2f}mm, F<sub>f</sub>={ds['fringing_factor']:.2f}) · L=<b>{ds['L_achieved_uH']:.1f}μH</b><br>"
            f"绕组({ds['winding_label']}): <b>{ds['layers']}层</b> ({ds['turns_per_layer']}匝/层) · "
            f"K<sub>u</sub>=<b>{ds['Ku_cu_pct']:.1f}%</b> · J<sub>rms</sub>=<b>{ds['J_rms_A_mm2']:.2f} A/mm²</b> · "
            f"B<sub>pk</sub>=<b>{ds['B_peak_est_mT']:.0f}mT</b>({ds['sat_util_pct']:.0f}%) · DC铜损≈<b>{ds['P_cu_dc_W']:.2f}W</b>{warn_html}"
        )

    def _browse_step(self):
        path, _ = Qt.QFileDialog.getOpenFileName(
            self, "选择磁芯 STEP 文件", "", "STEP (*.step *.stp)"
        )
        if path:
            self.step_edit.setText(path)

    def _snapshot_solve_params(self):
        """Capture all UI inputs on the Qt GUI thread so background QThread never touches widgets."""
        mat_data = self.material_combo.currentData()
        return {
            "signal_id": self.signal_combo.currentData(),
            "signal_id_sec": self.sec_signal_combo.currentData(),
            "arrangement": self.arrangement_combo.currentData() or "concentric",
            "device_id": self.device_edit.text().strip() or "L1",
            "core_name": self.core_combo.currentData(),
            "step_path": self.step_edit.text().strip(),
            "n": int(self.grid_combo.currentData() or 128),
            "mu_r": float(self.mur_spin.value()),
            "turns": int(self.turns_spin.value()),
            "secondary_turns": int(self.sec_turns_spin.value()),
            "polarity": int(self.polarity_combo.currentData()),
            "b_sat_T": float(self.bsat_spin.value()) / 1000.0,
            "mat_name": mat_data[0] if mat_data else "3C95",
            "design": dict(self._last_design) if isinstance(self._last_design, dict) else None,
        }

    def _build_replay_from_params(self, p):
        from pathlib import Path
        from .magnetic_data import Basis, CAD_MODEL, MODEL, build_in_memory_replay

        core_name = p["core_name"]
        if not core_name or core_name == "__none__":
            raise ValueError("未选择有效磁芯型号")
        n = p["n"]
        mu_r = p["mu_r"]
        if core_name == "__step__":
            step_path = Path(p["step_path"])
            if not step_path.is_file():
                raise ValueError("请先选择有效的 STEP 磁芯文件")
            from tools.magnetic_cad import solve_step_core
            field, mesh = solve_step_core(step_path, n=n, mu_r=mu_r)
            basis = Basis.from_solver_result(
                field,
                cad_vertices_mm=mesh["cad_vertices_mm"],
                cad_triangles=mesh["cad_triangles"],
                model_name=CAD_MODEL,
                geometry_label=f"STEP · {step_path.name}",
                part_ids=mesh["solid_ids"],
            )
            ds = None
        else:
            ds = p["design"]
            if ds is None:
                raise ValueError("磁芯设计参数未就绪")
            from tools.magnetic_grid import build_core_template, solve_annular_core, solve_two_winding_transformer
            core_mask, wspec, meta = build_core_template(
                ds["template"], n,
                half_width_m=ds["half_width_m"],
                gap_m=ds["total_gap_mm"] / 1000.0,
                gap_segments=ds["gap_segments"],
                core_dims=ds.get("core_dims"),
            )
            if ds.get("component_mode") == "transformer" and int(p.get("secondary_turns", 0)) > 0:
                field = solve_two_winding_transformer(
                    n, half_width_m=ds["half_width_m"], mu_r=mu_r,
                    core_mask=core_mask, winding_spec=wspec,
                    gap_air_fraction=meta.get("gap_air_fraction"),
                    arrangement=p.get("arrangement", "concentric"),
                    turns_p=int(p["turns"]),
                    turns_s=int(p["secondary_turns"]),
                )
                ds = dict(ds)
                ds["L_m_3d_uH"] = field["L_m_3d_uH"]
                ds["L_lk_3d_uH"] = field["L_lk_pri_3d_uH"]
                ds["coupling_k"] = field["coupling_k"]
            else:
                field = solve_annular_core(
                    n, half_width_m=ds["half_width_m"], mu_r=mu_r,
                    core_mask=core_mask, winding_spec=wspec,
                    gap_air_fraction=meta.get("gap_air_fraction"),
                )
            basis = Basis.from_solver_result(
                field,
                model_name=MODEL,
                geometry_label=ds["geometry_label"],
                part_ids=meta["part_ids"],
                part_names=meta["part_names"],
                part_groups=meta["part_groups"],
            )
        return build_in_memory_replay(
            self.capture,
            device_id=p["device_id"],
            signal_id=p["signal_id"],
            basis=basis,
            turns=p["turns"],
            polarity=p["polarity"],
            b_sat_T=p["b_sat_T"],
            material_name=p["mat_name"],
            design_summary=ds,
            signal_id_sec=(p.get("signal_id_sec") if (ds and ds.get("component_mode") == "transformer") else None),
            turns_sec=(p.get("secondary_turns") if (ds and ds.get("component_mode") == "transformer") else None),
            polarity_sec=-1,
        )

    def _run_solve(self):
        """Synchronous solve helper (used by automated tests and scripts)."""
        self._update_design_preview()
        params = self._snapshot_solve_params()
        self.status_label.setText("正在求解 3D 静磁场与气隙边缘场…")
        Qt.QApplication.processEvents()
        try:
            self.replay = self._build_replay_from_params(params)
        except Exception as error:
            self.status_label.setStyleSheet("color:#ff7b7b; font-size:11px;")
            self.status_label.setText(f"求解失败：{error}")
            return
        self.accept()

    def _start_async_solve(self):
        """Run 3-D solver on a background QThread with GUI-thread parameter snapshot."""
        if self._worker is not None and self._worker.isRunning():
            return
        self._update_design_preview()
        params = self._snapshot_solve_params()
        self.ok_btn.setEnabled(False)
        self.status_label.setStyleSheet("color:#8ec5f0; font-size:11px;")
        self.status_label.setText(f"正在后台求解 {params['core_name']} @ {params['n']}³ 3D 静磁场（请稍候）…")
        self._worker = _SolveWorker(lambda: self._build_replay_from_params(params), self)
        self._worker.finishedReplay.connect(self._on_solve_finished)
        self._worker.failed.connect(self._on_solve_failed)
        self._worker.start()

    def _on_solve_finished(self, rep):
        self.ok_btn.setEnabled(True)
        self.replay = rep
        self.accept()

    def _on_solve_failed(self, msg):
        self.ok_btn.setEnabled(True)
        self.status_label.setStyleSheet("color:#ff7b7b; font-size:11px;")
        self.status_label.setText(f"求解失败：{msg}")
