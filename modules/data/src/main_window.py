import json
import os
import sys
import tempfile
from pathlib import Path

from PySide6.QtCore import QEvent, QLineF, QRectF, Qt
from PySide6.QtGui import QAction, QIcon, QKeyEvent, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QGraphicsView,
    QInputDialog,
    QMainWindow,
    QMenu,
    QMessageBox,
    QTreeWidgetItem,
)
from src.dialogs.boundary_conditions_dialog import BoundaryConditionsDialog
from src.dialogs.initial_conditions_dialog import InitialConditionsDialog
from src.dialogs.material_dialog import MaterialDialog
from src.dialogs.mesh_dialog import MeshDialog
from src.dialogs.muscl_case_dialog import (
    MUSCL_SECTIONS,
    MusclCaseDialog,
    format_muscl_value,
    normalize_muscl_settings,
)
from src.dialogs.ssh_result_dialog import SSHResultDialog, SSHWorker
from src.dialogs.ssh_settings_dialog import SSHSettingsDialog
from src.dialogs.turbulence_dialog import TurbulenceDialog
from src.event_handler import EventHandler
from src.operations.boolean_operations import BooleanOperations
from src.operations.transformation_operations import TransformationOperations
from src.physics.turbulence_models import (
    BoundaryConditions,
    BoundaryConditionType,
    InitialConditions,
    InletBoundaryConditions,
    Material,
    OpenBoundaryConditions,
    TurbulenceModel,
    TurbulenceParams,
    WallBoundaryConditions,
)
from src.services.command_service import CommandService
from src.services.drawing_service import DrawingService
from src.services.gmsh_mesh_builder import GmshMeshBuilder
from src.services.muscl_case_exporter import MusclCase, MusclCaseExporter
from src.services.muscl_geometry_adapter import MusclGeometryAdapter
from src.services.project_service import ProjectSerializer
from src.services.selection_service import SelectionService
from src.services.ssh_client import SSHClientService, SSHConfig, SSHConfigManager
from src.services.structured_mesh_builder import StructuredMeshBuilder
from src.shapes.ellipse_item import EllipseItem
from src.shapes.line_item import LineItem
from src.shapes.parametric_curve_item import ParametricCurveItem
from src.shapes.rectangle_item import RectangleItem
from src.ui.template import Ui_MainWindow
from src.widgets.edge_item import EdgeItem
from src.widgets.grid_scene import GridScene


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.ui = Ui_MainWindow()
        self.ui.setupUi(self)

        # Set window icon
        script_dir = os.path.dirname(os.path.abspath(__file__))
        icon_path = os.path.join(script_dir, "assets", "icon.svg")
        if os.path.exists(icon_path):
            self.setWindowIcon(QIcon(icon_path))

        self.grid_spacing = 50
        self.scene = GridScene(spacing=self.grid_spacing)
        # PySide6 требует сохранять ссылки на восстановленные фигуры независимо от истории.
        self._loaded_items = []
        self.scene.setSceneRect(-5000, -5000, 10000, 10000)

        self.ui.graphicsView.setScene(self.scene)
        self.ui.graphicsView.setRenderHints(QPainter.RenderHint.Antialiasing)
        self.ui.graphicsView.scale(1, -1)
        self.ui.graphicsView.setViewportUpdateMode(
            QGraphicsView.ViewportUpdateMode.FullViewportUpdate
        )

        self.selection_service = SelectionService(self.scene)
        self.command_service = CommandService()
        self.event_handler = EventHandler(
            self,
            self.scene,
            self.ui.graphicsView,
            self.ui.propertiesLayout,
            self.selection_service,
            self.command_service,
        )
        self.drawing_service = DrawingService(
            self, self.scene, self.command_service, self.selection_service
        )
        self.boolean_operations = BooleanOperations(
            self,
            self.scene,
            self.command_service,
            self.drawing_service,
            self.selection_service,
        )
        self.transformation_operations = TransformationOperations(
            self, self.scene, self.command_service, self.selection_service
        )

        self.ui.actionDrawLineByParams.triggered.connect(
            self.drawing_service.draw_line_by_params
        )
        self.ui.actionDrawRectByParams.triggered.connect(
            self.drawing_service.draw_rect_by_params
        )
        self.ui.actionDrawCircleByParams.triggered.connect(
            self.drawing_service.draw_ellipse_by_params
        )
        self.ui.actionDrawCurveByParams.triggered.connect(
            self.drawing_service.draw_curve_by_params
        )
        self.ui.actionDrawParametric.triggered.connect(
            self.drawing_service.draw_parametric
        )
        self.ui.actionUnion.triggered.connect(self.boolean_operations.perform_union)
        self.ui.actionDifference.triggered.connect(
            self.boolean_operations.perform_difference
        )
        self.ui.actionIntersection.triggered.connect(
            self.boolean_operations.perform_intersection
        )
        self.ui.actionMirror.triggered.connect(
            self.transformation_operations.perform_mirror
        )
        self.ui.actionRotate.triggered.connect(
            self.transformation_operations.perform_rotate
        )
        self.ui.actionBuildMesh.triggered.connect(self.build_gmsh_mesh)
        self.actionExportMuscl = QAction("Экспорт кейса MUSCL...", self)
        self.actionExportMuscl.triggered.connect(self.export_muscl_case)
        self.ui.toolBarMisc.addAction(self.actionExportMuscl)
        self.actionRunMuscl = QAction("Запуск MUSCL по SSH...", self)
        self.actionRunMuscl.triggered.connect(self.run_muscl_ssh)
        self.ui.toolBarMisc.addAction(self.actionRunMuscl)
        self.actionMusclResults = QAction("Открыть результаты MUSCL...", self)
        self.actionMusclResults.triggered.connect(self.open_muscl_results)
        self.ui.toolBarMisc.addAction(self.actionMusclResults)
        self.ui.actionUploadSSH.triggered.connect(self.upload_to_ssh)
        self.ui.actionSSHSettings.triggered.connect(self.show_ssh_settings)

        # Подключение действий для работы с проектами
        self.ui.actionSaveProject.triggered.connect(self.save_project)
        self.ui.actionOpenProject.triggered.connect(self.open_project)
        self.ui.actionSaveProjectAs.triggered.connect(self.save_project_as)

        # Блокируем сворачивание тулбаров
        for tb in [self.ui.toolBarShapes, self.ui.toolBarOps, self.ui.toolBarMisc]:
            tb.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)

        # SSH сервис (путь к директории comsol-ssh)
        cli_dir = self._get_comsol_ssh_dir()
        self.ssh_client = SSHClientService(cli_dir)

        # Файл сетки по умолчанию
        mesh_file = os.path.join(os.getcwd(), "structured_mesh.json")
        self.ssh_manager = SSHConfigManager("configs/ssh_configs.json")
        # Подставляем дефолтный файл сетки если не задан
        if not self.ssh_manager.configs:
            # Создаем дефолтную конфигурацию
            from src.services.ssh_client import SSHConfig

            default_config = SSHConfig(
                name="Default", project_path="", remote_dir="/home/baltika/projects"
            )
            self.ssh_manager.configs.append(default_config)
            self.ssh_manager.save()

        self.ui.graphicsView.viewport().installEventFilter(self)
        self.ui.projectTree.viewport().installEventFilter(self)

        # Инициализация параметров
        self.turbulence_params = TurbulenceParams()
        self.boundary_conditions: list[BoundaryConditions] = []
        self.boundary_edges: list[EdgeItem] = []
        self.initial_conditions = InitialConditions()
        self.material = Material()
        # Последние настройки решателя MUSCL (сохраняются в проекте)
        self.muscl_settings: dict = normalize_muscl_settings(None)

        # Переменные для работы с проектами
        self.current_project_path = None  # Путь к текущему проекту
        self.project_serializer = ProjectSerializer()  # Сериализатор проектов

        # Инициализация UI
        self.init_turbulence_ui()
        self.command_service.on_change = self.update_project_tree

    @staticmethod
    def _get_comsol_ssh_dir() -> Path:
        """Возвращает путь к bin/ с comsol-клиентами."""
        if getattr(sys, "frozen", False):
            base = Path(sys.executable).parent / "_internal"
        else:
            base = Path(__file__).parent.parent.parent.parent
        return base / "bin"

    def eventFilter(self, obj, event: QEvent):
        if obj is self.ui.graphicsView.viewport():
            return self.event_handler.event_filter(event)
        if obj is self.ui.projectTree.viewport() and event.type() == QEvent.Type.Resize:
            # Перенос подсказок зависит от ширины панели; мелкие изменения
            # (появление полосы прокрутки) игнорируем, чтобы не зациклиться.
            width = obj.width()
            if abs(width - getattr(self, "_tree_wrap_width", 0)) > 30:
                self._tree_wrap_width = width
                self.update_project_tree()

        return super().eventFilter(obj, event)

    def keyPressEvent(self, event: QKeyEvent):
        self.event_handler.key_press_event(event)

    def build_gmsh_mesh(self):
        dialog = MeshDialog(self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        dx = dialog.get_data()
        mesh_type = dialog.get_mesh_type()
        # visualize = dialog.get_visualize()

        # Фильтруем только рёбра которые ещё существуют на сцене
        valid_edges = [edge for edge in self.boundary_edges if edge.scene() is not None]

        if not valid_edges:
            QMessageBox.warning(
                self, "Ошибка", "Нет рёбер с граничными условиями на сцене!"
            )
            return

        if mesh_type == "structured":
            # Прямоугольная структурированная сетка
            builder = StructuredMeshBuilder(
                self.grid_spacing, filename="structured_mesh.json"
            )
            try:
                mesh_data = builder.build_mesh(valid_edges, dx, dx)

                # Группируем граничные условия
                unique_bc = []
                seen_bc_ids = set()
                for edge in valid_edges:
                    bc = edge.boundary_conditions
                    bc_id = id(bc)
                    if bc_id not in seen_bc_ids:
                        unique_bc.append(bc)
                        seen_bc_ids.add(bc_id)

                output_file = builder.save_to_json(
                    mesh_data, self.initial_conditions, unique_bc, self.material
                )

                # Визуализация сетки
                # if visualize:
                builder.visualize_mesh(mesh_data, valid_edges)

                QMessageBox.information(
                    self,
                    "Готово",
                    f"Структурированная сетка сохранена в {output_file}\n"
                    f"Размер сетки: {mesh_data['grid']['shape']}\n"
                    f"Узлов домена: {sum(sum(row) for row in mesh_data['mask'])}",
                )
            except Exception as e:
                QMessageBox.critical(
                    self, "Ошибка", f"Не удалось построить сетку:\n{str(e)}"
                )
        else:
            # Треугольная сетка через GMSH
            builder = GmshMeshBuilder(self.grid_spacing)
            builder.build_mesh(valid_edges, dx)
            self.export_json()

    def _convert_muscl_geometry(self):
        """(domain, solids, boundary_codes) для MUSCL; ValueError, если не переводится."""
        valid_edges = [edge for edge in self.boundary_edges if edge.scene() is not None]
        return MusclGeometryAdapter(
            self.scene, self.grid_spacing, valid_edges
        ).convert()

    def _prepare_muscl_case(self) -> MusclCase | None:
        """Собирает кейс MUSCL из геометрии и настроек дерева проекта."""
        try:
            domain, solids, codes = self._convert_muscl_geometry()
        except ValueError as error:
            QMessageBox.critical(self, "Ошибка геометрии MUSCL", str(error))
            return None

        return MusclCase(
            **self.muscl_settings,
            **domain,
            boundary_x_left=codes[0],
            boundary_x_right=codes[1],
            boundary_y_bottom=codes[2],
            boundary_y_top=codes[3],
            solids=solids,
        )

    def export_muscl_case(self):
        case = self._prepare_muscl_case()
        if case is None:
            return

        output_dir = QFileDialog.getExistingDirectory(
            self, "Папка входного кейса MUSCL", str(Path.cwd())
        )
        if not output_dir:
            return

        try:
            MusclCaseExporter.export(case, output_dir)
        except (OSError, ValueError) as error:
            QMessageBox.critical(self, "Ошибка экспорта MUSCL", str(error))
            return

        QMessageBox.information(
            self,
            "Кейс MUSCL создан",
            f"Кейс MUSCL записан в:\n{output_dir}\n"
            f"Область: [{case.xmin:g}, {case.xmax:g}] × "
            f"[{case.ymin:g}, {case.ymax:g}]\n"
            f"Число препятствий: {len(case.solids)}",
        )

    def open_muscl_results(self):
        from src.dialogs.muscl_results_dialog import MusclResultsDialog
        from src.services.muscl_results import MusclResults

        directory = QFileDialog.getExistingDirectory(self, "Папка запуска MUSCL")
        if not directory:
            return
        try:
            results = MusclResults(Path(directory))
        except (OSError, ValueError) as error:
            QMessageBox.warning(
                self, "Ошибка чтения результатов MUSCL",
                f"{error}\nВыберите папку одного запуска с ind_cell.grd, "
                "time_frame.dat и подпапкой grd. Проверьте полноту скачивания.",
            )
            return
        dialog = MusclResultsDialog(results, self)
        dialog.exec()
        dialog.deleteLater()

    def run_muscl_ssh(self):
        """Строит кейс MUSCL из текущей геометрии и запускает его на сервере."""
        cfg = self._choose_ssh_config()
        if cfg is None:
            return

        case = self._prepare_muscl_case()
        if case is None:
            return

        model_name = Path(self.current_project_path).stem if self.current_project_path else "unsaved"
        results_dir = Path(cfg.project_path).absolute() / f"{model_name}.results"
        case_dir = tempfile.mkdtemp(prefix="muscl_case_")
        try:
            MusclCaseExporter.export(case, case_dir)
        except (OSError, ValueError) as error:
            QMessageBox.critical(self, "Ошибка экспорта MUSCL", str(error))
            return

        self._start_ssh_worker(SSHWorker(
            SSHClientService(self.ssh_client.base_path), cfg,
            case_dir=case_dir, results_dir=results_dir,
        ))

    def init_turbulence_ui(self):
        self.ui.projectTree.itemClicked.connect(self.on_tree_item_clicked)
        self.ui.projectTree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.ui.projectTree.customContextMenuRequested.connect(
            self.show_tree_context_menu
        )
        self.update_project_tree()

    TREE_DOMAIN = "Расчётная область"
    TREE_BC = "Граничные условия"

    def update_project_tree(self):
        tree = self.ui.projectTree
        expanded = {
            tree.topLevelItem(i).text(0)
            for i in range(tree.topLevelItemCount())
            if tree.topLevelItem(i).isExpanded()
        }
        tree.clear()

        items = [self._tree_domain_item(), self._tree_bc_item()]
        for section, fields in MUSCL_SECTIONS.items():
            section_item = QTreeWidgetItem([section])
            section_item.setToolTip(0, "Клик — изменить параметры")
            for key, *_ in fields:
                section_item.addChild(
                    QTreeWidgetItem([format_muscl_value(key, self.muscl_settings[key])])
                )
            items.append(section_item)

        tree.addTopLevelItems(items)
        for item in items:
            item.setExpanded(item.text(0) in expanded or not expanded)

    def _tree_domain_item(self) -> QTreeWidgetItem:
        item = QTreeWidgetItem([self.TREE_DOMAIN])
        try:
            domain, solids, codes = self._convert_muscl_geometry()
        except ValueError as error:
            # Длинное сообщение разбиваем на строки по ширине панели дерева
            tree = self.ui.projectTree
            indent = tree.indentation() * 2 + 8
            width = max(tree.viewport().width() - indent, 160)
            metrics = tree.fontMetrics()
            lines, line = [], ""
            for word in f"⚠ {error}".split():
                candidate = f"{line} {word}".strip()
                if line and metrics.horizontalAdvance(candidate) > width:
                    lines.append(line)
                    line = word
                else:
                    line = candidate
            lines.append(line)
            for text in lines:
                row = QTreeWidgetItem([text])
                row.setForeground(0, Qt.GlobalColor.red)
                row.setToolTip(0, str(error))
                row.setData(0, Qt.ItemDataRole.UserRole, str(error))
                item.addChild(row)
            return item

        item.addChild(
            QTreeWidgetItem(
                [f"x: [{domain['xmin']:g}, {domain['xmax']:g}]  "
                 f"y: [{domain['ymin']:g}, {domain['ymax']:g}]"]
            )
        )
        nx, ny = self.muscl_settings["nx"], self.muscl_settings["ny"]
        dx = (domain["xmax"] - domain["xmin"]) / nx
        dy = (domain["ymax"] - domain["ymin"]) / ny
        item.addChild(QTreeWidgetItem([f"шаг сетки: dx={dx:.3g}, dy={dy:.3g}"]))

        code_names = {0: "open", 1: "wall slip", 2: "wall no-slip"}
        sides = ("слева", "справа", "снизу", "сверху")
        item.addChild(
            QTreeWidgetItem(
                ["границы: " + ", ".join(
                    f"{side} {code_names[code]}" for side, code in zip(sides, codes)
                )]
            )
        )

        names = {"ellipse": "эллипс", "rectangle": "прямоугольник",
                 "right_triangle": "треугольник"}
        for solid in solids:
            (x1, y1), (x2, y2) = solid.points
            if solid.kind == "ellipse":
                text = f"эллипс: центр ({x1:g}, {y1:g}), полуоси {x2:g}×{y2:g}"
            else:
                text = f"{names[solid.kind]}: ({x1:g}, {y1:g}) – ({x2:g}, {y2:g})"
            item.addChild(QTreeWidgetItem([text]))
        if not solids:
            item.addChild(QTreeWidgetItem(["тел нет"]))
        return item

    def _tree_bc_item(self) -> QTreeWidgetItem:
        item = QTreeWidgetItem([self.TREE_BC])
        item.setToolTip(0, "Клик — назначить условие выделенным рёбрам (Alt + клик)")
        for bc in self.boundary_conditions:
            count = sum(
                1
                for edge in self.boundary_edges
                if edge.boundary_conditions is bc and edge.scene() is not None
            )
            text = bc.type.value
            if isinstance(bc, WallBoundaryConditions):
                text += f": {bc.wall.value}"
            elif isinstance(bc, InletBoundaryConditions):
                text += f": u={bc.u:g}, v={bc.v:g}"
            child = QTreeWidgetItem([f"{text} (рёбер: {count})"])
            child.setData(0, Qt.ItemDataRole.UserRole, bc)
            child.setToolTip(0, "Клик — изменить, ПКМ — удалить")
            item.addChild(child)
        return item

    def on_tree_item_clicked(self, item, column):
        parent = item.parent()
        top = parent or item

        if top.text(0) == self.TREE_DOMAIN:
            message = item.data(0, Qt.ItemDataRole.UserRole)
            if message:
                QMessageBox.information(self, "Что нужно для MUSCL", message)
        elif top.text(0) == self.TREE_BC:
            if parent:
                self.edit_boundary_condition(item)
            else:
                self.add_boundary_condition()
        elif top.text(0) in MUSCL_SECTIONS:
            self.edit_muscl_section(top.text(0))

    def edit_muscl_section(self, section: str):
        dialog = MusclCaseDialog(self.muscl_settings, section, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.muscl_settings = dialog.get_data()
            self.update_project_tree()

    def add_boundary_condition(self):
        selected_edges = self.selection_service.selected_edges
        if not selected_edges:
            QMessageBox.warning(self, "Ошибка", "Выберите ребра (Alt + клик)!")
            return

        dialog = BoundaryConditionsDialog(selected_edges, self.turbulence_params.model)
        if dialog.exec():
            bc = dialog.get_data()
            self.boundary_conditions.append(bc)

            for edge in selected_edges:
                edge.boundary_conditions = bc
                if edge not in self.boundary_edges:
                    self.boundary_edges.append(edge)
            # Условия, у которых переназначили все рёбра, больше не нужны
            used = {id(edge.boundary_conditions) for edge in self.boundary_edges}
            self.boundary_conditions[:] = [
                b for b in self.boundary_conditions if id(b) in used
            ]

        self.update_project_tree()
        self.highlight_edges()

    def highlight_edges(self):
        for edge in self.boundary_edges:
            color = (
                Qt.GlobalColor.red
                if edge.boundary_conditions.type == BoundaryConditionType.INLET
                else Qt.GlobalColor.blue
            )
            edge.setPen(QPen(color, 0))

    def edit_material(self):
        dialog = MaterialDialog(self)
        if dialog.exec():
            self.material = dialog.get_data()
            self.update_project_tree()

    def edit_turbulence_model(self):
        dialog = TurbulenceDialog(self.turbulence_params, self)
        if dialog.exec():
            self.turbulence_params = dialog.get_data()
            self.update_project_tree()

    def edit_initial_conditions(self):
        dialog = InitialConditionsDialog(self.turbulence_params.model)
        if dialog.exec():
            self.initial_conditions = dialog.get_data()
            self.update_project_tree()

    def edit_boundary_condition(self, item):
        bc = item.data(0, Qt.ItemDataRole.UserRole)
        dialog = BoundaryConditionsDialog(
            [edge for edge in self.boundary_edges if edge.boundary_conditions is bc],
            self.turbulence_params.model,
        )
        if dialog.exec():
            new_bc = dialog.get_data()
            index = self.boundary_conditions.index(bc)
            self.boundary_conditions[index] = new_bc
            for edge in self.boundary_edges:
                if edge.boundary_conditions is bc:
                    edge.boundary_conditions = new_bc
            self.update_project_tree()
            self.highlight_edges()

    def show_tree_context_menu(self, position):
        item = self.ui.projectTree.itemAt(position)
        menu = QMenu()

        if item and item.text(0) == self.TREE_BC:
            menu.addAction("Добавить условие", self.add_boundary_condition)
        elif item and item.parent() and item.parent().text(0) == self.TREE_BC:
            menu.addAction(
                "Удалить условие", lambda: self.delete_boundary_condition(item)
            )

        menu.exec(self.ui.projectTree.viewport().mapToGlobal(position))

    def delete_boundary_condition(self, item):
        bc = item.data(0, Qt.ItemDataRole.UserRole)
        self.boundary_conditions.remove(bc)
        for edge in [e for e in self.boundary_edges if e.boundary_conditions is bc]:
            self.boundary_edges.remove(edge)
            del edge.boundary_conditions
            edge.setPen(QPen())
        self.update_project_tree()

    def export_json(self):
        data = {
            "material": {"rho": self.material.rho, "mu": self.material.mu},
            "physics": self.turbulence_params.model.value,
            "init": {
                "u": self.initial_conditions.u,
                "v": self.initial_conditions.v,
                "p": self.initial_conditions.p,
            },
            "boundary": {},
        }

        if self.turbulence_params.model != TurbulenceModel.LAMINAR:
            data["init"].update(
                {"k": self.initial_conditions.k, "om": self.initial_conditions.omega}
            )

        for bc in self.boundary_conditions:
            bounds = [
                edge.id
                for edge in self.boundary_edges
                if edge.boundary_conditions == bc
            ]

            entry: dict = {"bounds": bounds}

            if isinstance(bc, InletBoundaryConditions):
                entry["u"] = bc.u
                entry["v"] = bc.v

            if (
                isinstance(bc, (InletBoundaryConditions, OpenBoundaryConditions))
                and self.turbulence_params.model != TurbulenceModel.LAMINAR
            ):
                entry["k"] = bc.k
                entry["om"] = bc.omega

            if isinstance(bc, WallBoundaryConditions):
                entry["wall"] = bc.wall.value

            key = bc.type.name.lower()
            data["boundary"][key] = entry

        out_path = os.path.join(os.getcwd(), "result_test.json")
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=4)

        QMessageBox.information(
            self, "Готово", f"Сетка и настройки сохранены в {out_path}"
        )

    def _choose_ssh_config(self) -> SSHConfig | None:
        configs = self.ssh_manager.configs
        if not configs:
            QMessageBox.warning(
                self, "SSH", "Нет конфигураций. Добавьте через Настройки SSH."
            )
            return None

        names = [c.name for c in configs]
        name, ok = QInputDialog.getItem(
            self, "Выбор конфигурации", "Подключиться как:", names, 0, False
        )
        if not ok:
            return None

        cfg = next(c for c in configs if c.name == name)
        if not cfg.project_path:
            QMessageBox.warning(
                self, "Ошибка", "Не указана папка с CUDA-проектом в настройках SSH."
            )
            return None
        return cfg

    def _start_ssh_worker(self, worker: SSHWorker):
        dialog = SSHResultDialog(worker, self)
        dialog.show()
        worker.new_line.connect(dialog.append_line)
        worker.finished.connect(dialog.set_final)
        worker.start()

    def upload_to_ssh(self):
        # Проверяем наличие сетки
        mesh_file = "structured_mesh.json"
        if not Path(mesh_file).exists():
            QMessageBox.warning(
                self, "Ошибка", "Файл сетки не найден. Постройте сетку перед загрузкой."
            )
            return

        cfg = self._choose_ssh_config()
        if cfg is None:
            return

        self._start_ssh_worker(SSHWorker(self.ssh_client, cfg, mesh_file))

    def show_ssh_settings(self):
        """Диалог настроек SSH подключения."""
        dialog = SSHSettingsDialog(self.ssh_manager, self)
        dialog.exec()

    def open_project(self):
        """Открывает проект из файла."""
        from PySide6.QtWidgets import QFileDialog

        filepath, _ = QFileDialog.getOpenFileName(
            self,
            "Открыть проект",
            "",
            "Проекты (*.json);;Все файлы (*.*)",
        )

        if filepath:
            self._load_from_file(filepath)

    def _restore_geometry(self, geometry_data: dict):
        for item_data in geometry_data.get("items", []):
            item_type = item_data.get("type")

            if item_type == "line":
                item = self.drawing_service.restore_line(
                    QLineF(
                        item_data["x1"],
                        item_data["y1"],
                        item_data["x2"],
                        item_data["y2"],
                    )
                )
            elif item_type == "rectangle":
                item = self.drawing_service.restore_rect(
                    QRectF(
                        item_data["x"],
                        item_data["y"],
                        item_data["width"],
                        item_data["height"],
                    )
                )
            elif item_type == "ellipse":
                item = self.drawing_service.restore_ellipse(
                    QRectF(
                        item_data["x"],
                        item_data["y"],
                        item_data["width"],
                        item_data["height"],
                    )
                )
            elif item_type == "parametric_curve":
                points = item_data.get("points", [])
                if not points:
                    continue
                path = QPainterPath()
                path.moveTo(points[0]["x"], points[0]["y"])
                for p in points[1:]:
                    path.lineTo(p["x"], p["y"])
                item = self.drawing_service.restore_curve(path)

            elif item_type == "boolean":
                elements = item_data.get("elements")
                if not elements:
                    continue

                path = QPainterPath()
                for e in elements:
                    if e["t"] == 0:
                        path.moveTo(e["x"], e["y"])
                    elif e["t"] == 1:
                        path.lineTo(e["x"], e["y"])
                    elif e["t"] == 2:
                        path.cubicTo(
                            e["c1x"],
                            e["c1y"],
                            e["c2x"],
                            e["c2y"],
                            e["x"],
                            e["y"],
                        )

                edges_data = item_data.get("edges", [])
                item = self.drawing_service.restore_boolean(path, edges_data)
            else:
                continue

            self._loaded_items.append(item)
            self.project_serializer.apply_shape_state(
                item, item_data, self.boundary_edges, self.boundary_conditions
            )

    def _save_to_file(self, filepath: str) -> bool:
        """Сохраняет проект в указанный файл."""
        try:
            # Передаём актуальные параметры в сериализатор
            self.project_serializer.material = self.material
            self.project_serializer.initial_conditions = self.initial_conditions
            self.project_serializer.turbulence_model = self.turbulence_params.model
            self.project_serializer.muscl_settings = self.muscl_settings
            # BC не передаём — они живут на рёбрах сцены и сохраняются через serialize_scene

            return self.project_serializer.save_project(filepath, self.scene)

        except Exception as e:
            QMessageBox.critical(self, "Ошибка", f"Ошибка при сохранении: {str(e)}")
            return False

    def save_project(self):
        """Сохраняет текущий проект."""
        if self.current_project_path:
            if self._save_to_file(self.current_project_path):
                QMessageBox.information(self, "Сохранение", "Проект успешно сохранён!")
        else:
            self.save_project_as()

    def save_project_as(self):
        """Сохраняет проект с выбором имени файла."""
        from PySide6.QtWidgets import QFileDialog

        filepath, _ = QFileDialog.getSaveFileName(
            self,
            "Сохранить проект",
            "",
            "Проекты (*.json);;Все файлы (*.*)",
        )
        if not filepath:
            return

        if not filepath.endswith(".json"):
            filepath += ".json"

        if self._save_to_file(filepath):
            self.current_project_path = filepath
            self.setWindowTitle(f"Comsol-FreeFDD - {Path(filepath).name}")
            QMessageBox.information(self, "Сохранение", "Проект успешно сохранён!")

    def _load_from_file(self, filepath: str):
        """Загружает проект из указанного файла."""
        try:
            project_data = self.project_serializer.load_project(filepath)
            if not project_data:
                QMessageBox.warning(self, "Ошибка", "Не удалось загрузить проект.")
                return

            # 1. Очищаем текущее состояние
            self.command_service.clear_history()
            self.selection_service.clear_selection()
            self.selection_service.clear_edges()
            self.scene.clear()
            self._loaded_items.clear()
            self.boundary_conditions.clear()
            self.boundary_edges.clear()

            # 2. Восстанавливаем физику (материал, IC, модель турбулентности)
            if "physics" in project_data:
                self.project_serializer.deserialize_physics(project_data["physics"])
                self.material = self.project_serializer.material
                self.initial_conditions = self.project_serializer.initial_conditions
                self.turbulence_params.model = self.project_serializer.turbulence_model
            self.muscl_settings = normalize_muscl_settings(project_data.get("muscl"))

            # 3. Восстанавливаем геометрию (фигуры добавляются на сцену)
            geometry = project_data.get("geometry", {})
            if geometry.get("items"):
                self._restore_geometry(geometry)

            # 4. Восстанавливаем BC на рёбрах сцены.
            #    Метод сам заполняет self.boundary_edges и self.boundary_conditions.
            if geometry.get("edges"):
                self.project_serializer.apply_edge_boundary_conditions(
                    edges_data=geometry["edges"],
                    scene=self.scene,
                    boundary_edges_out=self.boundary_edges,
                    boundary_conditions_out=self.boundary_conditions,
                )

            # 5. Перекрашиваем рёбра в соответствии с типом BC
            self.highlight_edges()

            # 6. Предупреждаем о булевых формах
            boolean_count = sum(
                1
                for i in geometry.get("items", [])
                if i.get("type") == "boolean" and not i.get("elements")
            )
            if boolean_count > 0:
                QMessageBox.warning(
                    self,
                    "Внимание",
                    f"В проекте найдено {boolean_count} булевой(ых) форм(ы).\n"
                    "Они не могут быть восстановлены автоматически.\n"
                    "Пожалуйста, пересоздайте их вручную.",
                )

            # 7. Обновляем дерево проекта
            self.update_project_tree()

            self.current_project_path = filepath
            self.setWindowTitle(f"Comsol-FreeFDD - {Path(filepath).name}")
            QMessageBox.information(self, "Загрузка", "Проект успешно загружен!")

        except Exception as e:
            QMessageBox.critical(self, "Ошибка", f"Ошибка при загрузке: {str(e)}")


if __name__ == "__main__":
    app = QApplication([])
    window = MainWindow()
    window.show()
    app.exec()
