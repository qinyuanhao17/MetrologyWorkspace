"""Tick double-clicks edit the appropriate view without selecting data."""

import unittest
from unittest.mock import patch

from PyQt6.QtCore import QPointF, Qt, QTimer
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QDialogButtonBox, QFormLayout, QLineEdit

from metrology_app.plotting.axis_range import edit_axis_range
from metrology_app.plotting.interactive import InteractivePlotWidget
from metrology_app.spectra_plots import SpectrumPlotPanel


APP = QApplication.instance() or QApplication([])


class PlotAxisRangeTests(unittest.TestCase):
    def test_dialog_stays_open_for_reversed_limits_and_accepts_scientific_notation(self):
        rejected = []
        label_order = []

        def fill_dialog():
            dialog = APP.activeModalWidget()
            layout = dialog.layout()
            label_order.extend(layout.itemAt(row, QFormLayout.ItemRole.LabelRole).widget().text()
                               for row in range(2))
            edits = {layout.labelForField(field).text(): field for field in dialog.findChildren(QLineEdit)}
            low, high = edits["Lower limit"], edits["Upper limit"]
            ok = dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Ok)
            low.setText("1")
            high.setText("-1")
            ok.click()
            rejected.append(dialog.isVisible())
            low.setText("-2.5e-4")
            high.setText("1")
            ok.click()

        QTimer.singleShot(0, fill_dialog)
        self.assertEqual(edit_axis_range(None, "Y", (-2, 2)), (-2.5e-4, 1.0))
        self.assertEqual(rejected, [True])
        self.assertEqual(label_order, ["Upper limit", "Lower limit"])

    def show_plot(self, widget):
        self.addCleanup(widget.deleteLater)
        self.addCleanup(widget.close)
        widget.resize(680, 360)
        widget.show()
        APP.processEvents()

    def double_click(self, plot, side):
        box = plot.getViewBox().sceneBoundingRect()
        point = {
            "bottom": QPointF(box.center().x(), box.bottom() + 12),
            "left": QPointF(box.left() - 12, box.center().y()),
            "right": QPointF(box.right() + 12, box.center().y()),
        }[side]
        QTest.mouseDClick(plot.viewport(), Qt.MouseButton.LeftButton, pos=plot.mapFromScene(point))

    @patch("metrology_app.plotting.axis_range.edit_axis_range")
    def test_tick_edits_apply_to_primary_x_and_each_y_axis(self, dialog):
        plot = InteractivePlotWidget(auto_x_range=(0, 3))
        plot.plot([0, 1, 2], [11, 12, 13])
        right = plot.add_secondary_axis("Reference", "#ed7d31")
        self.show_plot(plot)
        left_limits = [-4.0, 9.0]
        dialog.return_value = tuple(left_limits)
        self.double_click(plot, "left")
        dialog.assert_called_once()
        self.assertEqual(plot.view_box.viewRange()[1], left_limits)
        dialog.return_value = (50.0, 70.0)
        self.double_click(plot, "right")
        self.assertEqual(right.viewRange()[1], [50.0, 70.0])
        self.assertEqual(plot.view_box.viewRange()[1], left_limits)
        dialog.return_value = (-1.0, 4.0)
        self.double_click(plot, "bottom")
        self.assertEqual(plot.view_box.viewRange()[0], [-1.0, 4.0])
        self.assertEqual(right.viewRange()[0], [-1.0, 4.0])
        plot.autoRange()
        self.assertEqual(plot.view_box.viewRange()[0], [0.0, 3.0])

    def test_view_all_from_either_menu_restores_x_and_both_y_axes(self):
        plot = InteractivePlotWidget(auto_x_range=(0, 4))
        plot.plot([1, 2, 3], [10, 20, 30])
        right = plot.add_secondary_axis("Reference", "#ed7d31", above_primary=True)
        reference = plot.plot([1, 2, 3], [100, 200, 300])
        plot.view_box.removeItem(reference)
        right.addItem(reference)
        self.show_plot(plot)

        for view, side in ((right, "right"), (plot.view_box, "left")):
            with self.subTest(menu=side):
                plot.setRange(xRange=(1.5, 2.5), yRange=(15, 25), padding=0)
                right.setYRange(150, 250, padding=0)
                action = next(action for action in view.getMenu(None).actions()
                              if action.text() == "View All")
                action.trigger()
                self.assertEqual(plot.view_box.viewRange()[0], [0.0, 4.0])
                self.assertEqual(right.viewRange()[0], [0.0, 4.0])
                left_low, left_high = plot.view_box.viewRange()[1]
                right_low, right_high = right.viewRange()[1]
                self.assertTrue(left_low <= 10 <= 30 <= left_high < 100)
                self.assertTrue(30 < right_low <= 100 <= 300 <= right_high)

    @patch("metrology_app.plotting.axis_range.edit_axis_range")
    def test_manual_y_bounds_draw_purple_ticks_on_the_edited_axis_until_view_all(self, dialog):
        plot = InteractivePlotWidget(background="white")
        plot.plot([0, 1, 2], [12, 20, 28])
        right = plot.add_secondary_axis("Reference", "#ed7d31")
        comparison = plot.plot([0, 1, 2], [120, 200, 280])
        plot.view_box.removeItem(comparison)
        right.addItem(comparison)
        self.show_plot(plot)

        def highlighted_ends(side):
            APP.processEvents()
            grab = plot.viewport().grab()
            image = grab.toImage()
            scale = grab.devicePixelRatio()
            axis = plot.getAxis(side)
            box = axis.mapRectToScene(axis.mapRectFromParent(axis.geometry()))
            top = plot.mapFromScene(box.topLeft())
            bottom = plot.mapFromScene(box.bottomRight())
            left, right = max(0, int(top.x() * scale)), min(image.width(), int(bottom.x() * scale))
            # Sample the labels, beyond the short tick lines at the frame edge.
            if side == "left":
                right -= int(6 * scale)
            else:
                left += int(6 * scale)

            def has_accent(y):
                return any(image.pixelColor(x, row).name() == "#7c3aed"
                           for x in range(left, right)
                           for row in range(max(0, int((y - 16) * scale)),
                                            min(image.height(), int((y + 16) * scale))))

            return has_accent(top.y()), has_accent(bottom.y())

        dialog.return_value = (10.125, 30.875)
        self.double_click(plot, "left")
        self.assertEqual(highlighted_ends("left"), (True, True))
        self.assertEqual(highlighted_ends("right"), (False, False))
        dialog.return_value = (100.25, 300.75)
        self.double_click(plot, "right")
        self.assertEqual(highlighted_ends("right"), (True, True))
        plot.view_box.getMenu(None).viewAll.trigger()
        self.assertEqual(highlighted_ends("left"), (False, False))
        self.assertEqual(highlighted_ends("right"), (False, False))

    @patch("metrology_app.plotting.axis_range.edit_axis_range")
    def test_spectra_axis_takes_priority_over_floating_plot_shortcut(self, dialog):
        panel = SpectrumPlotPanel("Spectra")
        self.show_plot(panel)
        floated = []
        panel.sigDoubleClicked.connect(floated.append)
        dialog.return_value = (300.0, 750.0)
        self.double_click(panel.plot, "bottom")
        dialog.assert_called_once()
        self.assertEqual(panel.plot.getViewBox().viewRange()[0], [300.0, 750.0])
        self.assertEqual(floated, [])
