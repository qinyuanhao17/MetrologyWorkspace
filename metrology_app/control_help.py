"""Context help for controls whose normal click runs an action."""

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QToolTip


def context_help(control, explanation: str):
    """Show the Chinese explanation without activating the control."""
    control.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
    control.setWhatsThis(explanation)
    control.setAccessibleDescription(explanation)

    def show_help(position):
        QToolTip.showText(control.mapToGlobal(position), explanation, control,
                          control.rect(), 12000)

    control.customContextMenuRequested.connect(show_help)
