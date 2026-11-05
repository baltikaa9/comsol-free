# comsol-free (FreeFlow)

GUI-редактор 2D-геометрии (PySide6) для подготовки и запуска расчётов на решателе
**MUSCL-2D-CUDA** по SSH. Общение и тексты UI — на русском.

## Запуск и сборка
- Зависимости: `uv sync` (Python 3.13).
- GUI: `cd modules/data && uv run main.py` (импорты вида `from src...`, cwd = `modules/data`).
- Offscreen-проверки без окна: `QT_QPA_PLATFORM=offscreen uv run python script.py` из `modules/data`.
- Сборка дистрибутива: `uv run build.py` (comsol-cli на Go + PyInstaller); CI — `.github/workflows/build.yml`.
- Автотестов нет.

## Цель и ограничения
Геометрия и настройки из редактора передаются в MUSCL-2D-CUDA. **Произвольную геометрию не делаем** —
MUSCL принимает только:
- прямоугольную равномерную область (самый большой прямоугольник на сцене);
- тела: эллипс / прямоугольник / прямоугольный треугольник, без поворота;
- ГУ сторон области: `0` open, `1` wall slip, `2` wall no-slip — одно условие на сторону; у тел только wall;
- inlet не поддерживается: скорость потока задаётся `u0, v0` в начальном состоянии.
Nx, Ny кратны 16. Величины P, T и т.д. — в единицах решателя, не в СИ.

## Устройство (modules/data/src)
- `main_window.py` — окно, дерево проекта, запуск MUSCL.
- **Дерево проекта — панель MUSCL**: «Расчётная область» (пересчитывается из геометрии после каждой
  команды через `CommandService.on_change`; при проблеме — подсказка «что сделать»), «Граничные условия»,
  и разделы параметров из `MUSCL_SECTIONS` (`dialogs/muscl_case_dialog.py`). Клик по разделу — редактор раздела.
- `services/muscl_geometry_adapter.py` — сцена → домен, тела, коды ГУ. Тексты ошибок пишутся как инструкции пользователю.
- `services/muscl_case_exporter.py` — `MusclCase` → позиционные `__*.ini` (формат MUSCL).
- `services/ssh_client.py` — архивирует `project_path` (исходники MUSCL) + `.ini` в корень, загружает через
  `comsol-ssh` (Go, сабмодуль), компилирует и запускает. `DEFAULT_BUILD_AND_RUN` сам ищет `nvcc`
  (PATH, `/usr/local/cuda/bin`, `/opt/cuda/bin`), собирает `-arch=native` с откатом на `sm_70`.
- «Запуск MUSCL по SSH» берёт всё из дерева; «Экспорт кейса MUSCL» — то же, но в локальную папку.
- «Загрузить на сервер» — старый путь со `structured_mesh.json`, MUSCL его не читает.
- Материал / турбулентность / НУ в единицах COMSOL остались в коде для сеток Gmsh/structured, в дереве не показываются.

## Формат проекта (JSON)
- `geometry.items[*]`: геометрия фигуры + `pos`, `rotation`, `origin` + `edge_bcs` (ГУ по индексу ребра в фигуре).
  ID рёбер (`EdgeItem.id`) берутся из глобального счётчика и между сессиями нестабильны — не привязываться к ним.
- `geometry.edges` (по id) читается только для совместимости со старыми файлами.
- `physics` — материал/турбулентность/НУ; `muscl` — параметры решателя (ключи = поля `MusclCase`).
- Тип ГУ сохраняется как `BoundaryConditionType.value` (`"open boundary"`), стенка — `WallType.value` (`"no slip"`).

## Решатель MUSCL
- Исходники `muscl/`, `muscl_test/` в `.gitignore` (локальные копии). Читает `__*.ini` из рабочей директории,
  пишет в `dat/`, `grd/`, `bin/` (каталоги создаёт наш архиватор).
- В локальных копиях исправлено переполнение буфера имени файла (`new char[14]` → `new char[64]`).
- **Не решено:** через SSH `shock.out` падает (exit 139) в `cuDevicePrimaryCtxRetain`; из терминала и под gdb работает,
  минимальная CUDA-программа через SSH работает, ASan чист, стек ни при чём. Следующий шаг — gdb через ssh
  с `set disable-randomization off`.
