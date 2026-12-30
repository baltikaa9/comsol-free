import json
import zlib
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath
from uuid import uuid4
from typing import Callable

from src.services.muscl_results import MusclResults


@dataclass
class SSHConfig:
    """Упрощённая конфигурация для CUDA-проектов."""

    name: str = "Default"
    # Подключение
    user: str = "baltika"
    host: str = "localhost"
    port: int = 22
    key_path: str = ""
    password: str = ""  # Пароль (если нет ключа)

    # Папка проекта (CUDA-исходники)
    project_path: str = ""  # Локальная папка с исходниками (например, Project_test)

    # Папка на сервере
    remote_dir: str = "/home/baltika/projects"  # Базовая директория на сервере

    # Команда для выполнения (опционально)
    run_command: str = ""  # Если пусто - используем compile.ini или авто-компиляцию

    def __post_init__(self):
        if not self.key_path:
            self.key_path = str(Path.home() / ".ssh" / "id_ed25519")

    @property
    def effective_remote_dir(self) -> str:
        """Возвращает путь к папке проекта на сервере."""
        base = self.remote_dir.rstrip("/")
        return f"{base}/"

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "SSHConfig":
        return cls(**data)


class SSHConfigManager:
    """Класс для управления списком конфигураций в JSON файле."""

    def __init__(self, config_path: str | Path):
        self.config_path = Path(config_path)
        self.configs: list[SSHConfig] = []
        self.load()

    def load(self):
        if not self.config_path.exists():
            self.configs = [SSHConfig()]
            self.save()
            return

        try:
            with open(self.config_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    self.configs = []
                    for item in data:
                        # Заполняем дефолтные значения если их нет
                        item.setdefault("user", "baltika")
                        item.setdefault("host", "localhost")
                        item.setdefault("port", 22)
                        item.setdefault(
                            "key_path", str(Path.home() / ".ssh" / "id_ed25519")
                        )
                        item.setdefault("password", "")
                        item.setdefault("run_command", "")
                        self.configs.append(SSHConfig.from_dict(item))
                else:
                    self.configs = [SSHConfig()]
        except Exception:
            self.configs = [SSHConfig()]

    def save(self):
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.config_path, "w", encoding="utf-8") as f:
            json.dump(
                [c.to_dict() for c in self.configs], f, indent=4, ensure_ascii=False
            )

    def add_config(self, config: SSHConfig):
        self.configs.append(config)
        self.save()

    def update_config(self, name: str, updated_config: SSHConfig):
        for i, config in enumerate(self.configs):
            if config.name == name:
                self.configs[i] = updated_config
                break
        self.save()

    def remove_config(self, name: str):
        self.configs = [c for c in self.configs if c.name != name]
        self.save()

    def get_config(self, name: str) -> SSHConfig | None:
        for c in self.configs:
            if c.name == name:
                return c
        return None


class SSHClientService:
    # В неинтерактивной SSH-сессии профиль не загружается и CUDA обычно не в PATH,
    # поэтому nvcc ищем и в стандартных местах. sh -c — чтобы не зависеть от
    # оболочки пользователя (в zsh несовпавший glob — ошибка).
    # -arch=native собирает под установленную видеокарту (CUDA >= 11.6),
    # при неудаче — под sm_70.
    _BUILD = (
        "NVCC=$(command -v nvcc); "
        "for p in /usr/local/cuda/bin/nvcc /opt/cuda/bin/nvcc /usr/local/cuda-*/bin/nvcc; do "
        "[ -z \"$NVCC\" ] && [ -x \"$p\" ] && NVCC=$p; "
        "done; "
        "if [ -z \"$NVCC\" ]; then "
        "echo \"nvcc не найден: укажите полный путь в команде настроек SSH\" >&2; exit 127; "
        "fi; "
        "echo \"Компилятор: $NVCC\"; "
        "{ $NVCC *.cu -arch=native -o shock.out || $NVCC *.cu -arch=sm_70 -o shock.out; } "
    )
    DEFAULT_BUILD_AND_RUN = "sh -c " + shlex.quote(_BUILD + "&& ./shock.out")

    # В MUSCL v4.1 при запуске по SSH наблюдался SIGSEGV в malloc при cuInit.
    # Отключаем tcache только для решателя. Код 1 требует проверки последнего кадра.
    _RUN_MUSCL = r"""
marker=$(mktemp .freeflow-start.XXXXXXXX) || exit 1
trap 'rm -f "$marker"' EXIT
GLIBC_TUNABLES="${GLIBC_TUNABLES:+$GLIBC_TUNABLES:}glibc.malloc.tcache_count=0" ./shock.out
rc=$?
if [ "$rc" -eq 139 ]; then
    echo "MUSCL аварийно завершился (139). Сохраните журнал и входные файлы из $PWD." >&2
fi
[ "$rc" -eq 0 ] || [ "$rc" -eq 1 ] || exit "$rc"

frame=$(LC_ALL=C awk '
    NR == FNR { if (FNR == 4) target = $1; next }
    END {
        # MUSCL пишет время через %g с шестью значащими цифрами.
        if (target > 0 && NF == 4 && $1 ~ /^[0-9]+([.][0-9]+)?([eE][+-]?[0-9]+)?$/ && $1+0 >= sprintf("%.6g", target)+0)
            printf "%5d", FNR
    }
' __start.ini time_frame.dat)
if [ -n "$frame" ] && [ time_frame.dat -nt "$marker" ]; then
    for file in "grd/r_$frame.grd" "grd/p_$frame.grd" "dat/U(x)_$frame.dat"; do
        [ -s "$file" ] && [ "$file" -nt "$marker" ] || exit 1
    done
    echo "MUSCL вернул код $rc. Конечное время достигнуто, файлы последнего кадра обновлены."
    exit 0
fi
exit 1
"""
    MUSCL_BUILD_AND_RUN = "sh -c " + shlex.quote(_BUILD + "|| exit $?\n" + _RUN_MUSCL)

    def __init__(self, base_path: str | Path):
        self.base_path = Path(base_path)
        self.cli_path = self._resolve_cli_path()
        self.proc = None
        self.cancelled = False

    def _resolve_cli_path(self) -> Path:
        if sys.platform == "win32":
            return self.base_path / "comsol-cli.exe"
        return self.base_path / "comsol-cli"

    def _build_cli_args(
        self, config: SSHConfig, local_file: str, remote_dir: str, cmd: str
    ) -> list[str]:
        """Формирует аргументы CLI: -key или -pass."""
        args = [
            str(self.cli_path),
            "-user",
            config.user,
            "-host",
            config.host,
            "-port",
            str(config.port),
            "-local",
            local_file,
            "-remote",
            remote_dir,
            "-cmd",
            cmd,
        ]
        if config.password:
            args.extend(["-pass", config.password])
        else:
            args.extend(["-key", config.key_path])
        return args

    def stop_cli(self):
        """Останавливает запущенный CLI процесс."""
        self.cancelled = True
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()

    def _run_cli(
        self,
        args: list[str],
        on_output: Callable[[str], None] | None = None,
    ) -> tuple[bool, str]:
        """Запускает CLI с потоковым выводом."""
        if self.cancelled:
            return False, "Операция отменена"
        full_output = ""
        try:
            self.proc = subprocess.Popen(
                args,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
            )

            for line in self.proc.stdout:
                line = line.rstrip("\n")
                full_output += line + "\n"
                if on_output:
                    on_output(line)

            self.proc.stdout.close()
            self.proc.wait()
            returncode = self.proc.returncode

            return returncode == 0 and not self.cancelled, full_output
        except Exception as e:
            return False, full_output + f"\nОшибка: {str(e)}"

    def _prepare_project_archive(
        self,
        config: SSHConfig,
        mesh_file: str | None = None,
        case_dir: str | Path | None = None,
    ) -> tuple[str, str] | None:
        """
        Создаёт временный архив содержимого папки проекта + сетку внутри.
        Возвращает (путь к архиву, имя папки на сервере) или None.
        """
        if not config.project_path:
            return None

        project_dir = Path(config.project_path)
        if not project_dir.is_dir():
            return None

        folder_name = project_dir.name

        tmp_dir = Path(tempfile.mkdtemp(prefix="freeflow_"))
        archive_path = str(tmp_dir / f"{folder_name}.tar.gz")

        # Копируем СОДЕРЖИМОЕ папки во временное место (не саму папку)
        tmp_project = tmp_dir / folder_name
        tmp_project.mkdir(parents=True, exist_ok=True)

        # Копируем все файлы и папки из project_dir в tmp_project
        for item in project_dir.iterdir():
            if item.is_dir() and item.name.endswith(".results"):
                continue
            if item.is_file():
                shutil.copy2(item, tmp_project / item.name)
            elif item.is_dir():
                shutil.copytree(item, tmp_project / item.name)

        # Копируем сетку внутрь папки dat/
        if mesh_file:
            mesh_src = Path(mesh_file)
            if mesh_src.exists():
                dat_dir = tmp_project / "dat"
                dat_dir.mkdir(exist_ok=True)
                shutil.copy2(mesh_src, dat_dir / mesh_src.name)
                print(f"  Сетка скопирована: {mesh_src.name}")

        # Входные файлы кейса (например, __*.ini MUSCL) кладём в корень проекта:
        # решатель читает их из рабочей директории и пишет в dat/, grd/, bin/.
        if case_dir:
            for case_file in Path(case_dir).iterdir():
                if case_file.is_file():
                    shutil.copy2(case_file, tmp_project / case_file.name)
            for output_dir in ("dat", "grd", "bin"):
                (tmp_project / output_dir).mkdir(exist_ok=True)

        # Архивируем содержимое tmp_project - добавляем каждый элемент напрямую
        # Это важно: файлы попадут в корень архива, а не в папку folder_name
        with tarfile.open(archive_path, "w:gz") as tar:
            for item in tmp_project.iterdir():
                # arcname=item.name означает, что файл попадёт в корень архива
                tar.add(item, arcname=item.name)

        return archive_path, folder_name

    # Отбираем результаты на сервере до передачи. В каталоге могут быть старые кадры.
    _PACK_RESULTS = r"""
set -eo pipefail
marker=.freeflow-results-start
test time_frame.dat -nt "$marker" && test -s time_frame.dat || {
    echo "Нет нового time_frame.dat" >&2
    exit 1
}
{
    printf 'time_frame.dat\0'
    if test -f ind_cell.grd && test ind_cell.grd -nt "$marker"; then
        printf 'ind_cell.grd\0'
    fi
    find dat grd bin -type f -newer "$marker" -print0
} | tar --null -T - -czf -
"""

    def _download_results(
        self,
        config: SSHConfig,
        results_dir: str | Path,
        case_dir: str | Path,
        on_output: Callable[[str], None] | None,
        *,
        validate_muscl: bool = False,
    ) -> Path:
        root = Path(results_dir)
        root.mkdir(parents=True, exist_ok=True)
        run_name = datetime.now().strftime("%Y-%m-%d_%H-%M-%S_") + uuid4().hex[:8]
        with tempfile.TemporaryDirectory(dir=root, prefix=".download-") as tmp:
            archive = Path(tmp) / "results.tar.gz"
            command = (
                f"cd {shlex.quote(config.effective_remote_dir)} && "
                f"bash -c {shlex.quote(self._PACK_RESULTS)}"
            )
            args = self._build_cli_args(config, "", config.effective_remote_dir, command)
            ok, log = self._run_cli(args + ["-output", str(archive)], on_output)
            if not ok:
                raise OSError(log.strip().splitlines()[-1] if log.strip() else "Передача прервана")

            staging = Path(tmp) / "run"
            staging.mkdir()
            with tarfile.open(archive, "r:gz") as tar:
                for member in tar:
                    if self.cancelled:
                        raise OSError("Передача отменена")
                    path = PurePosixPath(member.name)
                    if not member.isfile() or "\\" in member.name or not (
                        member.name in ("time_frame.dat", "ind_cell.grd")
                        or (len(path.parts) == 2 and path.parent.name in ("dat", "grd", "bin"))
                    ):
                        raise ValueError(f"Недопустимый файл результата {member.name}")
                    tar.extract(member, staging, filter="data")
                # Конец tar может предшествовать проверке CRC и размера потока gzip.
                while tar.fileobj.read(64 * 1024):
                    if self.cancelled:
                        raise OSError("Передача отменена")
            if not (staging / "time_frame.dat").stat().st_size:
                raise ValueError("Пустой журнал времени")
            for ini in Path(case_dir).glob("__*.ini"):
                shutil.copy2(ini, staging)
            if validate_muscl:
                self._validate_muscl_results(staging)
            if self.cancelled:
                raise OSError("Передача отменена")
            destination = root / run_name
            staging.rename(destination)
            return destination

    def _validate_muscl_results(self, directory: Path) -> None:
        """Для автоматического запуска проверяем данные до публикации каталога."""
        with (directory / "__start.ini").open(encoding="utf-8") as stream:
            try:
                _, nx, ny, target = (stream.readline().split()[0] for _ in range(4))
                shape = (int(nx), int(ny))
                # Точность записи time_frame.dat в MUSCL соответствует %g.
                end_time = float(format(float(target), ".6g"))
            except (IndexError, ValueError) as error:
                raise ValueError("Проверьте размеры сетки и время в __start.ini.") from error
        results = MusclResults(directory)
        if (results.grid.nx, results.grid.ny) != shape:
            raise ValueError("Сетка результатов не совпадает с __start.ini.")
        if results.times[-1] < end_time:
            raise ValueError("В time_frame.dat не достигнуто конечное время из __start.ini.")
        for frame, field in results.paths:
            if self.cancelled:
                raise OSError("Передача отменена")
            results.field(frame, field)

    def upload_and_execute(
        self,
        config: SSHConfig,
        mesh_file: str | None = None,
        on_output: Callable[[str], None] | None = None,
        case_dir: str | Path | None = None,
        results_dir: str | Path | None = None,
    ) -> tuple[bool, str]:
        """
        Загружает проект и запускает расчёт.

        :param config: Конфигурация SSH
        :param mesh_file: Путь к файлу сетки (structured_mesh.json)
        :param on_output: Колбек для вывода
        :param case_dir: Папка с входными файлами кейса (копируются в корень проекта)
        :param results_dir: Каталог запусков внутри локального CUDA-проекта
        :return: (успех, вывод)
        """
        self.cancelled = False
        if not self.cli_path.exists():
            return False, f"CLI не найден: {self.cli_path}"

        if not config.project_path:
            return False, "Не указана папка с CUDA-исходниками"

        project_dir = Path(config.project_path)
        if not project_dir.is_dir():
            return False, f"Папка проекта не найдена: {config.project_path}"

        # Ищем compile.ini для получения команды компиляции
        compile_ini = project_dir / "compile.ini"
        compile_cmd = None
        if compile_ini.exists():
            with open(compile_ini, "r") as f:
                compile_cmd = f.read().strip()
            print(f"  Команда из compile.ini: {compile_cmd}")

        archive_info = self._prepare_project_archive(config, mesh_file, case_dir)
        if not archive_info:
            return False, "Не удалось подготовить архив проекта"

        archive_path = archive_info[0]
        remote_dir = config.effective_remote_dir

        remote = shlex.quote(remote_dir)

        # 1. Создаём папку на сервере
        mkdir_args = self._build_cli_args(
            config,
            local_file="",
            remote_dir=remote_dir,
            cmd=f"mkdir -p -- {remote}",
        )
        success, output = self._run_cli(mkdir_args, on_output)
        if not success:
            return False, f"Ошибка создания папки:\n{output}"

        # 2. Загружаем архив
        upload_args = self._build_cli_args(
            config, local_file=archive_path, remote_dir=remote_dir, cmd=""
        )
        success, output = self._run_cli(upload_args, on_output)
        if not success:
            return False, f"Ошибка загрузки архива:\n{output}"

        # 3. Распаковываем - файлы попадут прямо в remote_dir
        archive_name = shlex.quote(Path(archive_path).name)
        extract_cmd = f"cd {remote} && tar xzf {archive_name} && rm {archive_name}"

        extract_args = self._build_cli_args(
            config, local_file="", remote_dir=remote_dir, cmd=extract_cmd
        )
        success, output = self._run_cli(extract_args, on_output)
        if not success:
            return False, f"Ошибка распаковки:\n{output}"

        # 4. Компиляция и запуск
        if config.run_command.strip():
            # Используем пользовательскую команду
            cmd = config.run_command.strip()
        elif compile_cmd:
            # Используем команду из compile.ini
            cmd = compile_cmd
        else:
            # Автоматическая компиляция .cu файлов
            cmd = self.MUSCL_BUILD_AND_RUN if case_dir else self.DEFAULT_BUILD_AND_RUN

        if case_dir and results_dir:
            cmd = "touch .freeflow-results-start && " + cmd
        cmd = f"cd {remote} && {cmd}"

        run_args = self._build_cli_args(
            config, local_file="", remote_dir=remote_dir, cmd=cmd
        )
        success, output = self._run_cli(run_args, on_output)
        if not success or not case_dir or not results_dir:
            return success, output

        if on_output:
            on_output("Скачивание результатов…")
        try:
            path = self._download_results(
                config, results_dir, case_dir, on_output,
                validate_muscl=not (config.run_command.strip() or compile_cmd),
            )
        except (OSError, EOFError, ValueError, tarfile.TarError, zlib.error) as error:
            message = f"Ошибка скачивания. Результаты на сервере в {remote_dir} ({error})"
            if on_output:
                on_output(message)
            return False, output + message
        message = f"Результаты сохранены в {path}"
        if on_output:
            on_output(message)
        return True, output + message
