import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QRectF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from src.commands.add_command import AddCommand
from src.main_window import MainWindow
from src.shapes.rectangle_item import RectangleItem


class ProjectHistoryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.window = MainWindow()
        self.addCleanup(self.window.deleteLater)
        self.scene = self.window.scene
        self.commands = self.window.command_service

    def add_rectangle(self):
        item = RectangleItem(QRectF(0, 0, 100, 50))
        self.commands.execute(AddCommand(self.scene, item))
        return item

    def shortcut(self, key):
        QTest.keyClick(self.window, key, Qt.KeyboardModifier.ControlModifier)

    def test_load_resets_both_stacks_and_keeps_loaded_geometry(self):
        original = self.add_rectangle()
        with TemporaryDirectory() as directory, patch("src.main_window.QMessageBox") as dialogs:
            path = str(Path(directory) / "project.json")
            self.assertTrue(self.window._save_to_file(path))
            self.add_rectangle()
            self.shortcut(Qt.Key.Key_Z)
            self.assertTrue(self.commands.undo_stack and self.commands.redo_stack)
            self.window.selection_service.add_edge(original.edges[0])
            self.window._load_from_file(path)
            dialogs.critical.assert_not_called()

        self.assertFalse(self.commands.undo_stack)
        self.assertFalse(self.commands.redo_stack)
        self.assertFalse(self.window.selection_service.selected_edges)
        loaded, = [item for item in self.scene.items() if isinstance(item, RectangleItem)]
        self.assertIsNot(loaded, original)
        for key in (Qt.Key.Key_Z, Qt.Key.Key_Y):
            self.shortcut(key)
            self.assertIs(loaded.scene(), self.scene)

        new = self.add_rectangle()
        self.shortcut(Qt.Key.Key_Z)
        self.assertIsNone(new.scene())
        self.shortcut(Qt.Key.Key_Y)
        self.assertIs(new.scene(), self.scene)
        self.assertIs(loaded.scene(), self.scene)

    def test_new_edit_discards_redo(self):
        old = self.add_rectangle()
        self.shortcut(Qt.Key.Key_Z)
        self.add_rectangle()
        self.shortcut(Qt.Key.Key_Y)
        self.assertIsNone(old.scene())
