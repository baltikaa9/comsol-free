"""Настройки решателя MUSCL, редактируемые из дерева проекта по разделам."""

from PySide6.QtWidgets import (
    QComboBox,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QSpinBox,
    QVBoxLayout,
)
from src.dialogs.dialog import Dialog

RIEMANN_SOLVERS = ["LF", "HLL", "HLLC"]
LIMITERS = ["minmod", "van Leer", "van Albada"]

# Ключи совпадают с полями MusclCase. Значения — в единицах решателя MUSCL.
DEFAULT_MUSCL_SETTINGS: dict = {
    "nx": 2048,
    "ny": 1024,
    "t_max": 100.0,
    "dt_save": 1.0,
    "courant": 0.5,
    "riemann_solver": 2,
    "limiter": 1,
    "gpu_id": 0,
    "u0": 4.0,
    "v0": 0.0,
    "pressure0": 1.0,
    "temperature0": 0.3,
    "vibrational_temperature0": 0.3,
    "mass_fraction0": 0.0,
    "gamma": 1.4,
    "viscosity_1": 0.25e-4,
    "viscosity_2": 0.25e-4,
    "conductivity": 1.0e-4,
    "vibrational_conductivity": 0.0,
    "viscosity_exponent": 0.8,
}

# Раздел дерева -> [(ключ, подпись, вид поля, параметры)]
# вид: "int" (min, max, step), "float" (min, max), "choice" (варианты)
MUSCL_SECTIONS: dict[str, list[tuple]] = {
    "Сетка и расчёт": [
        ("nx", "Nx (кратно 16)", "int", (16, 65536, 16)),
        ("ny", "Ny (кратно 16)", "int", (16, 65536, 16)),
        ("t_max", "Максимальное время", "float", (1e-12, 1e12)),
        ("dt_save", "Интервал сохранения", "float", (1e-12, 1e12)),
        ("courant", "Число Куранта", "float", (1e-12, 1.0)),
        ("riemann_solver", "Riemann solver", "choice", RIEMANN_SOLVERS),
        ("limiter", "Ограничитель наклона", "choice", LIMITERS),
        ("gpu_id", "GPU id", "int", (0, 1024, 1)),
    ],
    "Начальное состояние и газ": [
        ("u0", "u0", "float", (-1e12, 1e12)),
        ("v0", "v0", "float", (-1e12, 1e12)),
        ("pressure0", "P0", "float", (1e-12, 1e12)),
        ("temperature0", "T0", "float", (1e-12, 1e12)),
        ("vibrational_temperature0", "Tv0", "float", (1e-12, 1e12)),
        ("mass_fraction0", "Y0", "float", (0.0, 1.0)),
        ("gamma", "gamma", "float", (1.000001, 10.0)),
    ],
    "Переносные коэффициенты": [
        ("viscosity_1", "eta0_1", "float", (0.0, 1e12)),
        ("viscosity_2", "eta0_2", "float", (0.0, 1e12)),
        ("conductivity", "kappa0", "float", (0.0, 1e12)),
        ("vibrational_conductivity", "kappa0_v", "float", (0.0, 1e12)),
        ("viscosity_exponent", "beta_eta", "float", (-10.0, 10.0)),
    ],
}


def normalize_muscl_settings(settings: dict | None) -> dict:
    """Дополняет настройки значениями по умолчанию и отбрасывает лишние ключи."""
    result = dict(DEFAULT_MUSCL_SETTINGS)
    for key, value in (settings or {}).items():
        if key in result:
            result[key] = type(DEFAULT_MUSCL_SETTINGS[key])(value)
    return result


def format_muscl_value(key: str, value) -> str:
    for fields in MUSCL_SECTIONS.values():
        for field_key, label, kind, params in fields:
            if field_key == key:
                shown = params[value] if kind == "choice" else f"{value:g}"
                return f"{label}: {shown}"
    return f"{key}: {value}"


class MusclCaseDialog(Dialog):
    """Редактирует один раздел (или все разделы) настроек MUSCL."""

    def __init__(self, settings: dict, section: str | None = None, parent=None):
        super().__init__(parent)
        self.setWindowTitle(section or "Параметры расчёта MUSCL")
        self.settings = normalize_muscl_settings(settings)
        self.widgets: dict = {}

        layout = QVBoxLayout(self)
        sections = [section] if section else list(MUSCL_SECTIONS)
        for title in sections:
            form = QFormLayout()
            for key, label, kind, params in MUSCL_SECTIONS[title]:
                widget = self._widget(kind, params, self.settings[key])
                self.widgets[key] = widget
                form.addRow(label, widget)
            box = QGroupBox(title)
            box.setLayout(form)
            layout.addWidget(box)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    @staticmethod
    def _widget(kind, params, value):
        if kind == "choice":
            widget = QComboBox()
            widget.addItems(params)
            widget.setCurrentIndex(value)
        elif kind == "int":
            widget = QSpinBox()
            widget.setRange(params[0], params[1])
            widget.setSingleStep(params[2])
            widget.setValue(value)
        else:
            widget = QDoubleSpinBox()
            widget.setDecimals(10)
            widget.setRange(params[0], params[1])
            widget.setValue(value)
            widget.setKeyboardTracking(False)
        return widget

    def get_data(self) -> dict:
        """Все настройки MUSCL с изменёнными значениями этого раздела."""
        result = dict(self.settings)
        for key, widget in self.widgets.items():
            result[key] = (
                widget.currentIndex() if isinstance(widget, QComboBox) else widget.value()
            )
        return result
