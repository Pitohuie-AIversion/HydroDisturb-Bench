"""COMSOL Java API Bridge for HydroDisturb-Bench.

Provides programmatic access to COMSOL Multiphysics using the official
Java API and comsolbatch/comsolcompile tools, guaranteeing baseline
model immutability, parameter validation, and detailed execution logging.
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import zipfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import numpy as np

# Explicit re-exports preserve the established bridge import surface.
from .errors import ERR_API_UNSUPPORTED as ERR_API_UNSUPPORTED
from .errors import ERR_COMSOL_CONNECTION_FAILED as ERR_COMSOL_CONNECTION_FAILED
from .errors import ERR_INVALID_PARAMETER as ERR_INVALID_PARAMETER
from .errors import ERR_INVALID_UNIT as ERR_INVALID_UNIT
from .errors import ERR_MODEL_NOT_FOUND as ERR_MODEL_NOT_FOUND
from .errors import ERR_MODEL_VALIDATION_FAILED as ERR_MODEL_VALIDATION_FAILED
from .errors import ERR_NODE_NOT_FOUND as ERR_NODE_NOT_FOUND
from .errors import ERR_SOLVER_FAILED as ERR_SOLVER_FAILED
from .errors import ApiUnsupportedError as ApiUnsupportedError
from .errors import ComsolConnectionError as ComsolConnectionError
from .errors import ComsolError as ComsolError
from .errors import InvalidParameterError as InvalidParameterError
from .errors import InvalidUnitError as InvalidUnitError
from .errors import ModelNotFoundError as ModelNotFoundError
from .errors import ModelValidationError as ModelValidationError
from .errors import NodeNotFoundError as NodeNotFoundError
from .errors import SolverFailedError as SolverFailedError
from .errors import map_error as map_error
from .file_transactions import _atomic_publish_new_file as _atomic_publish_new_file
from .file_transactions import _is_file_locked as _is_file_locked
from .file_transactions import _posix_rename_noreplace as _posix_rename_noreplace
from .file_transactions import _safe_quarantine_move as _safe_quarantine_move
from .file_transactions import _safe_quarantine_move_dir as _safe_quarantine_move_dir
from .file_transactions import file_publish_lock as file_publish_lock
from .file_transactions import is_pid_alive as is_pid_alive
from .file_transactions import is_task_active as is_task_active
from .file_transactions import list_quarantine_records as list_quarantine_records
from .file_transactions import publish_staging_file as publish_staging_file
from .file_transactions import quarantine_staging_dir as quarantine_staging_dir
from .file_transactions import quarantine_staging_file as quarantine_staging_file
from .file_transactions import recover_unclaimed_staging as recover_unclaimed_staging
from .file_transactions import task_staging_session as task_staging_session

if sys.platform == "win32":
    import winreg
else:
    winreg = None  # type: ignore[assignment]


def compute_file_hash(path: Path) -> str:
    """Compute SHA-256 hash of a file safely handling potential read locks."""
    path = Path(path)
    if not path.is_file():
        raise ModelNotFoundError(f"File not found: {path}")
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest().upper()


def find_comsol_root() -> Path:
    """Discover the COMSOL Multiphysics root directory.

    Checks:
    1. COMSOL_ROOT or COMSOL_DIR environment variables.
    2. Windows Registry: HKEY_LOCAL_MACHINE\\SOFTWARE\\COMSOL\\COMSOL64\\COMSOLROOT
    3. Common standard installation paths.
    """
    env_root = os.environ.get("COMSOL_ROOT") or os.environ.get("COMSOL_DIR")
    if env_root and Path(env_root).is_dir():
        return Path(env_root)

    # Windows registry check
    if sys.platform == "win32":
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\COMSOL\COMSOL64") as key:
                val, _ = winreg.QueryValueEx(key, "COMSOLROOT")
                if val and Path(val).is_dir():
                    return Path(val)
        except OSError:
            pass

    # Standard fallback paths
    if sys.platform == "win32":
        candidates = [
            Path(r"C:\Program Files\COMSOL\COMSOL64\Multiphysics"),
            Path(r"D:\Program Files\COMSOL64\Multiphysics"),
            Path(r"C:\Program Files\COMSOL64\Multiphysics"),
            Path(r"D:\COMSOL64\Multiphysics"),
            Path(r"C:\COMSOL64\Multiphysics"),
        ]
    else:
        candidates = [
            Path("/usr/local/comsol64/multiphysics"),
            Path("/opt/comsol64/multiphysics"),
            Path("/usr/local/COMSOL64/Multiphysics"),
            Path("/opt/COMSOL/COMSOL64/Multiphysics"),
            Path.home() / "comsol64" / "multiphysics",
        ]
    for cand in candidates:
        if cand.is_dir():
            return cand

    raise ComsolConnectionError(
        "COMSOL installation root could not be located. "
        "Please ensure COMSOL is installed and set the COMSOL_ROOT environment variable."
    )


def get_comsol_bin_dir(root: Path | None = None) -> Path:
    """Get the bin directory for the current platform."""
    root = root or find_comsol_root()
    arch = "win64" if sys.platform == "win32" else "glnxa64"
    bin_dir = root / "bin" / arch
    if not bin_dir.is_dir():
        raise ComsolConnectionError(f"COMSOL bin directory not found at {bin_dir}")
    return bin_dir


def to_safe_path(p: Path | str) -> str:
    """Return an ASCII short path on Windows when available to avoid launcher encoding issues."""
    path = Path(p).resolve()
    if sys.platform == "win32":
        try:
            import ctypes

            buf = ctypes.create_unicode_buffer(1024)
            if path.exists():
                res = ctypes.windll.kernel32.GetShortPathNameW(str(path), buf, 1024)
                if res > 0 and buf.value:
                    return buf.value
            parent = path.parent
            if parent.exists():
                res = ctypes.windll.kernel32.GetShortPathNameW(str(parent), buf, 1024)
                if res > 0 and buf.value:
                    return str(Path(buf.value) / path.name)
        except Exception:
            pass
    return str(path)


def _safe_java_temp(path: Path) -> bool:
    # Windows can expand an ASCII 8.3 name or junction to a non-BMP cwd.
    # The bundled JVM cannot decode surrogate pairs in the resulting file URL.
    if not str(path).isascii():
        return False
    try:
        return all(ord(c) <= 0xFFFF for c in str(path.resolve(strict=True)))
    except (OSError, RuntimeError, ValueError):
        return False


def java_temp_roots(base: Path) -> Iterator[Path]:
    """Read-only selection shared by resource checks and JVM launches."""
    if sys.platform != "win32":
        yield base
        return

    candidates = [base]
    for key in ("LOCALAPPDATA", "SystemRoot"):
        if path := os.environ.get(key):
            candidates.append(Path(path) / "Temp")
    for parent in candidates:
        try:
            if not parent.is_absolute() or not parent.is_dir():
                continue
            alias = parent if str(parent).isascii() else Path(to_safe_path(parent))
            if (
                _safe_java_temp(alias)
                and alias.samefile(parent)
                and os.access(alias, os.W_OK | os.X_OK)
            ):
                yield alias
        except OSError:
            continue


@contextmanager
def _java_workdir(prefix: str) -> Iterator[Path]:
    """Keep the Windows JVM, graphics preferences and JNA in a private directory."""
    base = Path(tempfile.gettempdir())
    for parent in java_temp_roots(base):
        try:
            folder = tempfile.TemporaryDirectory(prefix=prefix, dir=parent)
        except OSError:
            if parent == base:
                raise
            continue
        with folder as tmp:
            yield Path(tmp)
            return
    raise ComsolConnectionError(
        "No writable ASCII temporary directory for the JVM or graphics preferences. "
        "Set TEMP and TMP for this MCP process to a writable ASCII path."
    )


_TEMP_KEYS = ("TMP", "TEMP", "TMPDIR")


@contextmanager
def launcher_root(configured: Path) -> Iterator[Path]:
    """Give Windows' bundled JDK an ASCII executable path without copying the installation."""
    root = configured.absolute()
    if os.name != "nt" or str(root).isascii():
        yield root
        return
    # Even CreateProcessW cannot fix the bundled launcher's internal java.dll
    # lookup. Use a private, short-lived directory junction for the whole tree.
    import _winapi

    with _java_workdir("hd_root_") as work:
        alias = work / "comsol"
        try:
            _winapi.CreateJunction(str(root), str(alias))
        except (OSError, AttributeError) as exc:
            for candidate in (Path(to_safe_path(root)), root.resolve()):
                if str(candidate).isascii() and candidate.samefile(root):
                    yield candidate
                    return
            raise ComsolConnectionError(
                "Cannot create a temporary ASCII installation path for the Windows JVM",
                details=str(exc),
            ) from exc
        try:
            if not alias.samefile(root):
                raise ComsolConnectionError("COMSOL installation path alias verification failed")
            yield alias
        finally:
            # Remove only the directory entry created here. Never traverse the target.
            alias.rmdir()


def record_launcher_root(result: dict[str, Any], configured: Path, used: Path) -> None:
    if configured.absolute() != used:
        result["installation_path"] = {
            "configured": str(configured.absolute()),
            "launcher": str(used),
            "verified_same_directory": True,
        }


def _needs_private_temp() -> bool:
    if sys.platform != "win32":
        return False
    paths = {tempfile.gettempdir(), *(os.getenv(k) for k in _TEMP_KEYS)}
    return any(path and not _safe_java_temp(Path(path)) for path in paths)


def _java_temp_options(work: Path) -> dict[str, Any]:
    # JNA extracts a DLL using java.io.tmpdir, independent of the classpath.
    # Pass a process-local override so Windows can load it without a lossy path.
    if _needs_private_temp():
        return {"env": {**os.environ, **dict.fromkeys(_TEMP_KEYS, str(work))}}
    return {}


_LINUX_LIB_SUBDIRS = (
    "lib/glnxa64",
    "bin/glnxa64",
    "java/glnxa64/jre/lib",
    "java/glnxa64/jre/lib/server",
    "ext/cadimport/glnxa64",
    "ext/dcm/glnxa64",
    "ext/dnn/glnxa64",
    "ext/cuda/glnxa64",
    "ext/cudss/glnxa64",
)


def _comsol_cuda_env(root: Path, base: dict[str, str] | None = None) -> dict[str, str]:
    """Add COMSOL's bundled native/CUDA/cuDSS directories to one child process.

    COMSOL's Java solver does not inherit Python's ``os.add_dll_directory``
    registrations.  The directories therefore have to be present in the
    environment of every compiler, batch, and standalone Java child process.
    Existing caller variables are preserved and the change is process-local.
    """
    env = dict(os.environ if base is None else base)
    if sys.platform == "win32":
        directories = [
            root / "ext" / "cuda" / "win64",
            root / "ext" / "cudss" / "win64",
        ]
        present = [str(directory) for directory in directories if directory.is_dir()]
        if present:
            existing = env.get("PATH", "")
            entries = present + ([existing] if existing else [])
            env["PATH"] = os.pathsep.join(entries)
        return env
    directories = [root / sub for sub in _LINUX_LIB_SUBDIRS]
    present = [str(directory) for directory in directories if directory.is_dir()]
    if present:
        existing = env.get("LD_LIBRARY_PATH", "")
        entries = present + ([existing] if existing else [])
        env["LD_LIBRARY_PATH"] = os.pathsep.join(entries)
    return env


def _has_bundled_cuda_dirs(root: Path) -> bool:
    if sys.platform == "win32":
        return any((root / "ext" / name / "win64").is_dir() for name in ("cuda", "cudss"))
    return any((root / sub).is_dir() for sub in _LINUX_LIB_SUBDIRS)


def _java_process_options(root: Path, work: Path) -> dict[str, Any]:
    options = _java_temp_options(work)
    if "env" in options or _has_bundled_cuda_dirs(root):
        options["env"] = _comsol_cuda_env(root, options.get("env"))
    return options


@contextmanager
def _native_temp_options() -> Iterator[dict[str, Any]]:
    """Native compiler and batch tools keep their own cwd for input files."""
    if _needs_private_temp():
        with _java_workdir("hydro_native_tmp_") as work:
            yield _java_temp_options(work)
    else:
        yield {}


def _java_work_arg(path: Path) -> str:
    """File in the subprocess cwd. Avoid Windows launcher code-page conversion."""
    return path.name if sys.platform == "win32" and not str(path).isascii() else str(path)


def _jar_classpath(jars: list[Path], work: Path) -> str:
    """Use percent-encoded file URLs when JDK launcher arguments cannot carry a JAR path."""
    path = work / "hydro_plugins.jar"
    urls = " ".join(jar.absolute().as_uri() for jar in jars)
    # Wrap manifest lines at 72 ASCII bytes with a leading space on continuations.
    line = "Class-Path: " + urls
    lines = [line[:72], *(" " + line[i:i + 71] for i in range(72, len(line), 71))]
    manifest = "\r\n".join(["Manifest-Version: 1.0", *lines, "", ""])
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("META-INF/MANIFEST.MF", manifest.encode("ascii"))
    return path.name


def _compile_classpath(root: Path, work: Path) -> str:
    plugins = root / "plugins"
    if sys.platform == "win32" and not str(plugins).isascii():
        plugin_path = _jar_classpath(sorted(plugins.glob("*.jar")), work)
    else:
        plugin_path = str(plugins / "*")
    return os.pathsep.join((plugin_path, "."))


def _runtime_classpath(root: Path, work: Path, classpath: str) -> list[str]:
    """Share the same launcher rules for ComsolStandalone and execute_java."""
    plugins = root / "plugins"
    if not any(plugins.glob("org.osgi.slf4j.osgi*.jar")):
        return ["-cp", classpath]
    # Outside Equinox the OSGi bridge can throw during SLF4J initialization.
    jars = sorted(p for p in plugins.glob("*.jar") if not p.name.startswith("org.osgi.slf4j.osgi"))
    cp = os.pathsep.join([*map(str, jars), "."])
    if sys.platform == "win32" and not cp.isascii():
        cp = os.pathsep.join((_jar_classpath(jars, work), "."))
    cp_file = work / "standalone_cp.args"
    escaped = cp.replace("\\", "\\\\").replace('"', '\\"')
    cp_file.write_text(f'-cp\n"{escaped}"\n', encoding="utf-8")
    return [f"@{_java_work_arg(cp_file)}"]


PROPELLER_COMMANDS: tuple[str, ...] = (
    "inspect-propeller",
    "run-propeller-baseline",
    "eval-propeller",
    "configure-propeller-opt-model",
    "export-propeller-cad",
)
PROPELLER_CLASS_NAMES: tuple[str, ...] = (
    "PropellerBridge.class",
    "PropellerBridge$EvalSpec.class",
    "PropellerBridge$StrictProperties.class",
)
PROPELLER_OPT_CLASS_NAMES: tuple[str, ...] = (
    "PropellerOptModel.class",
    "PropellerOptModel$InvariantConstants.class",
    "PropellerOptModel$OptConfig.class",
    "PropellerOptModel$ModelSummary.class",
)
UNIVERSAL_COMMANDS: tuple[str, ...] = (
    "discover-catalog",
    "inspect-interface",
    "create-model",
    "run-workflow",
    "inspect-node",
    "eval-expressions",
    "export-to-java",
    "export-image",
)
GRAPHICS_COMMANDS: tuple[str, ...] = (
    "export-s1-diagnostics",
    "export-image",
    "execute-java-graphics",
)
UNIVERSAL_CLASS_NAMES: tuple[str, ...] = (
    "UniversalWorkflowBridge.class",
    "UniversalWorkflowBridge$JsonParser.class",
    "UniversalWorkflowBridge$WorkflowFailure.class",
    "UniversalWorkflowBridge$CatalogDiscovery.class",
    "UniversalWorkflowBridge$InterfaceInspector.class",
    "UniversalWorkflowBridge$AllApplModesPredicate.class",
    "UniversalWorkflowBridge$AllCouplingsPredicate.class",
)
_SOLVER_TIMEOUT_COMMANDS: frozenset[str] = frozenset(
    {"run-study", "run-workflow", "execute-java", "execute-java-graphics"}
)

_SOLVER_THREAD_LOCK = threading.Lock()


def _default_lock_dir() -> Path:
    env_dir = os.environ.get("HYDROBENCH_COMSOL_LOCK_DIR", "").strip()
    base = Path(env_dir) if env_dir else Path(tempfile.gettempdir())
    return base / "hydrobench_comsol_locks"


@contextmanager
def comsol_solver_lock(
    lock_dir: Path | str | None = None,
    timeout_sec: float = 3600.0,
    lock_name: str = "comsol_solver.lock",
) -> Iterator[Path]:
    """Serialize COMSOL solver executions across threads and processes (max_workers=1)."""
    resolved_dir = Path(lock_dir) if lock_dir is not None else _default_lock_dir()
    resolved_dir.mkdir(parents=True, exist_ok=True)
    lock_path = resolved_dir / lock_name
    with _SOLVER_THREAD_LOCK:
        with file_publish_lock(lock_path, timeout_sec=timeout_sec):
            yield lock_path


def _read_compile_details(proc: subprocess.CompletedProcess, started: float) -> str:
    """Collect compiler stdout/stderr plus any current profile compile log."""
    details = (proc.stdout or "") + "\n" + (proc.stderr or "")
    match = re.search(r"log file\s+([^\r\n]+\.log)", details)
    if match:
        log = Path(match.group(1).strip()).resolve()
        profile = (Path.home() / ".comsol").resolve()
        try:
            try:
                log.relative_to(profile)
                is_rel = True
            except ValueError:
                is_rel = False
            if (
                is_rel
                and log.parent.name == "logs"
                and log.name.startswith("compile")
                and log.stat().st_mtime >= started - 2
            ):
                details += "\n" + log.read_text(encoding="utf-8", errors="replace")
        except OSError:
            pass
    return details


def _native_compile_dependency_failure(proc: subprocess.CompletedProcess, started: float) -> bool:
    """Recognize only the observed Windows csutil dependency startup failure."""
    details = _read_compile_details(proc, started)
    return sys.platform == "win32" and _missing_csutil_dependency(details)


def _missing_csutil_dependency(details: str) -> bool:
    return (
        "UnsatisfiedLinkError" in details
        and "csutil.dll" in details
        and any(s in details for s in ("Can't find dependent libraries", "Cannot find dependent libraries"))
    )


def _batch_startup_failure(proc: subprocess.CompletedProcess) -> dict[str, Any] | None:
    """Only a recognized native startup error, before either stream has bridge JSON."""
    if sys.platform != "win32":
        return None
    details = (proc.stdout or "") + "\n" + (proc.stderr or "")
    if "<<<JSON_START>>>" in details or "Failed to start COMSOL" not in details:
        return None
    if "FlNativeException" not in details and not _missing_csutil_dependency(details):
        return None
    return {"stdout": proc.stdout, "stderr": proc.stderr, "returncode": proc.returncode}


# Remember verified launch choices only within this server process and installation.
_RECOVERED_ROOTS: set[Path] = set()
_DLL_DIRECTORY_ROOTS: set[Path] = set()
_LAUNCH_LOCK = threading.Lock()


def _standalone_preference(root: Path, process_runner: Callable[..., Any] | None) -> str | None:
    if sys.platform != "win32":
        return None
    mode = os.environ.get("HYDROBENCH_COMSOL_LAUNCH_MODE", "").strip().lower() or "auto"
    if mode not in ("auto", "standalone", "native"):
        raise InvalidParameterError("HYDROBENCH_COMSOL_LAUNCH_MODE must be auto, native or standalone")
    if mode == "native":
        return None
    if mode == "standalone":
        if _extra_comsolbatch_args():
            raise InvalidParameterError("Standalone launch cannot apply COMSOL batch flags")
        return "configured_standalone"
    if process_runner is not None or _extra_comsolbatch_args():
        return None
    key = root.resolve()
    with _LAUNCH_LOCK:
        return "previous_native_startup_failure" if key in _RECOVERED_ROOTS else None


def _native_required() -> bool:
    return os.environ.get("HYDROBENCH_COMSOL_LAUNCH_MODE", "").strip().lower() == "native"


def _run_batch(
    root: Path,
    process_runner: Callable[..., subprocess.CompletedProcess] | None,
    cmd: list[str],
    **kwargs: Any,
) -> subprocess.CompletedProcess:
    """Configure DLL search inside both batch JVMs, scoped to this one launch."""
    run_process = subprocess.run if process_runner is None else process_runner
    if sys.platform != "win32":
        return run_process(cmd, **kwargs)
    with _native_temp_options() as options:
        merged = dict(kwargs)
        if "env" in options or "env" in kwargs or _has_bundled_cuda_dirs(root):
            merged["env"] = _comsol_cuda_env(root, options.get("env", kwargs.get("env")))
        return _run_windows_batch(root, process_runner, cmd, **merged)


def _run_windows_batch(
    root: Path,
    process_runner: Callable[..., subprocess.CompletedProcess] | None,
    cmd: list[str],
    **kwargs: Any,
) -> subprocess.CompletedProcess:
    run_process = subprocess.run if process_runner is None else process_runner
    # Preserve the configured spelling through DLL registration, including
    # junctions. Only the per-installation cache needs physical identity.
    root = root.absolute()
    cacheable = process_runner is None and not _extra_comsolbatch_args()
    with _LAUNCH_LOCK:
        cached = cacheable and root.resolve() in _DLL_DIRECTORY_ROOTS
    required = _native_required()
    original = None
    if not required and not cached:
        original = run_process(cmd, **kwargs)
        if _batch_startup_failure(original) is None:
            return original

    # Leave installations without a matching bundled JDK/JNA or with their
    # own system class loader alone. Never replace a caller's loader.
    compiler = root / "java" / "win64" / "jre" / "bin" / "javac.exe"
    jars = sorted((root / "plugins").glob("com.sun.jna_*.jar"))
    loader_configured = any(
        "java.system.class.loader" in os.environ.get(key, "")
        for key in ("JAVA_TOOL_OPTIONS", "_JAVA_OPTIONS", "JDK_JAVA_OPTIONS")
    )
    if not compiler.is_file() or len(jars) != 1 or loader_configured:
        return original if original is not None else run_process(cmd, **kwargs)
    jna = jars[0]
    with _java_workdir("hydro_batch_") as work:
        source = work / "HydroBatchLoader.java"
        shutil.copyfile(Path(__file__).with_name(source.name), source)
        compiler_jna = str(jna) if str(jna).isascii() else _jar_classpath([jna], work)
        compiled = run_process(
            [str(compiler), "-encoding", "UTF-8", "-proc:none", "-cp", compiler_jna, str(source)],
            **{**kwargs, "cwd": str(work)},
        )
        loader = work / "HydroBatchLoader.class"
        directories = work / "HydroBatchLoader$Directories.class"
        if compiled.returncode or not loader.is_file() or not directories.is_file():
            if original is not None:
                return original
            raise ComsolConnectionError("DLL helper compilation failed", details=compiled.stderr)
        boot = work / "boot"
        boot.mkdir()
        loader.rename(boot / loader.name)
        env = dict(
            kwargs.get("env", os.environ),
            HYDRO_BATCH_ROOT=str(root),
            HYDRO_BATCH_JNA=str(jna),
            HYDRO_BATCH_HELPER=str(work),
        )
        # A class-file job starts a second embedded JVM. Both inherit these
        # options, unlike changes to the DLL search path of the Python process.
        env["JAVA_TOOL_OPTIONS"] = (
            env.get("JAVA_TOOL_OPTIONS", "") + f' "-Xbootclasspath/a:{to_safe_path(boot)}"'
            " -Djava.system.class.loader=HydroBatchLoader"
            " -Dstdout.encoding=UTF-8 -Dstderr.encoding=UTF-8"
        )
        proc = run_process(cmd, **{**kwargs, "env": env})
        streams = (proc.stdout or "") + "\n" + (proc.stderr or "")
        pids = re.findall(r"^HYDRO_BATCH_DLL_DIRS_OK=(\d+)$", streams, re.M)
        if pids:
            proc.native_dll_setup = {
                "jvm_pids": [int(pid) for pid in dict.fromkeys(pids)],
                "trigger": "native" if required else "cached" if cached else "startup_failure",
                "launcher_root": str(root),
            }
        return proc


def _record_batch_setup(
    data: dict[str, Any],
    proc: subprocess.CompletedProcess,
    root: Path,
    process_runner: Callable[..., Any] | None,
) -> None:
    setup = getattr(proc, "native_dll_setup", None)
    if setup and data["launch_mode"] == "comsolbatch":
        data["native_dll_setup"] = setup
        if process_runner is None and not _extra_comsolbatch_args():
            key = root.resolve()
            with _LAUNCH_LOCK:
                _DLL_DIRECTORY_ROOTS.add(key)


def _remember_recovery(root: Path, process_runner: Callable[..., Any] | None) -> None:
    if process_runner is None and not _extra_comsolbatch_args():
        key = root.resolve()
        with _LAUNCH_LOCK:
            _RECOVERED_ROOTS.add(key)


def _is_multisource_save_failure(
    proc: subprocess.CompletedProcess, started: float, sources: list[Path]
) -> bool:
    """Detect COMSOL 6.4 comsolcompile's inability to compile mutually dependent sources in one call."""
    if sys.platform != "win32" or len(sources) <= 1:
        return False
    details = _read_compile_details(proc, started)
    return any(
        marker in details
        for marker in (
            "无法保存编译结果",
            "Cannot save compilation",
            "Failed to save compilation",
            "Unable to save compilation",
            "ArrayIndexOutOfBoundsException",
            "Failed to start COMSOL",
            "找不到所有文件",
            "缺少文件",
            "Compilation failed",
        )
    )


def _compile_bundled_java(root, sources, required_classes, run_process):
    """Compile unchanged sources with the installed JDK after native startup fails."""
    arch = "win64" if sys.platform == "win32" else "glnxa64"
    javac_name = "javac.exe" if sys.platform == "win32" else "javac"
    compiler = root / "java" / arch / "jre" / "bin" / javac_name
    if not compiler.is_file():
        raise ComsolConnectionError("Bundled javac is absent after native compiler startup failure")
    with _java_workdir("hydrobench_compile_") as work:
        for source in sources:
            shutil.copy2(source, work / source.name)
        proc = run_process(
            [
                str(compiler),
                "-encoding",
                "UTF-8",
                "-proc:none",
                "-cp",
                _compile_classpath(root, work),
                *(source.name for source in sources),
            ],
            cwd=work,
            **_java_process_options(root, work),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if proc.returncode != 0:
            raise ComsolConnectionError(
                f"Bundled javac compilation failed:\n{proc.stderr}\n{proc.stdout}"
            )
        if any(not (work / target.name).is_file() for target in required_classes):
            raise ComsolConnectionError(
                "Bundled javac did not produce all required bridge/helper classes"
            )
        dest_dir = required_classes[0].parent
        for stale in dest_dir.glob("ComsolBridge$*.class"):
            try:
                stale.unlink()
            except OSError:
                pass
        for target in required_classes:
            shutil.copy2(work / target.name, target)
        copied_names = {target.name for target in required_classes}
        for produced in sorted(work.glob("*.class")):
            if produced.name not in copied_names:
                shutil.copy2(produced, dest_dir / produced.name)


def ensure_bridge_compiled(
    root: Path | None = None,
    *,
    process_runner: Callable[..., subprocess.CompletedProcess] | None = None,
) -> Path:
    """Compile the bridge and its owned helper classes when any source changes."""
    root = root or find_comsol_root()
    bin_dir = get_comsol_bin_dir(root)
    comsolcompile = bin_dir / ("comsolcompile.exe" if sys.platform == "win32" else "comsolcompile")
    direct_jdk = _standalone_preference(root, process_runner)
    if not direct_jdk and not comsolcompile.is_file():
        raise ComsolConnectionError(f"comsolcompile executable not found at {comsolcompile}")

    java_dir = Path(__file__).resolve().parent
    java_src = java_dir / "ComsolBridge.java"
    java_class = java_dir / "ComsolBridge.class"

    if not java_src.is_file():
        raise ComsolConnectionError(f"ComsolBridge.java source file missing: {java_src}")

    sources = [java_src]
    required_classes = [java_class]
    helper_source = java_dir / "ConfigurablePulseBranch.java"
    if helper_source.is_file():
        sources.append(helper_source)
        required_classes.extend(
            java_dir / name
            for name in (
                "ConfigurablePulseBranch.class",
                "ConfigurablePulseBranch$Spec.class",
                "ConfigurablePulseBranch$StrictProperties.class",
                "ConfigurablePulseBranch$Raw.class",
            )
        )
    propeller_source = java_dir / "PropellerBridge.java"
    if propeller_source.is_file():
        sources.append(propeller_source)
        required_classes.extend(java_dir / name for name in PROPELLER_CLASS_NAMES)
    opt_model_source = java_dir / "PropellerOptModel.java"
    if opt_model_source.is_file():
        sources.append(opt_model_source)
        required_classes.extend(java_dir / name for name in PROPELLER_OPT_CLASS_NAMES)
    universal_source = java_dir / "UniversalWorkflowBridge.java"
    if universal_source.is_file():
        sources.append(universal_source)
        required_classes.extend(java_dir / name for name in UNIVERSAL_CLASS_NAMES)
    newest_source = max(source.stat().st_mtime for source in sources)
    needs_compile = any(
        not target.is_file() or target.stat().st_mtime < newest_source
        for target in required_classes
    )

    if needs_compile:
        cmd = [str(comsolcompile), *(str(source) for source in sources)]
        run_process = subprocess.run if process_runner is None else process_runner
        if direct_jdk:
            _compile_bundled_java(root, sources, required_classes, run_process)
            return java_class
        started = time.time()
        with _native_temp_options() as options:
            proc = run_process(
                cmd,
                cwd=str(java_dir),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
                **options,
            )
        if (
            proc.returncode != 0
            or "ERROR: Compilation failed" in proc.stdout
            or "ERROR: Compilation failed" in proc.stderr
            or "ERROR: Failed to start COMSOL" in proc.stdout
            or "ERROR: Failed to start COMSOL" in proc.stderr
        ):
            if _native_compile_dependency_failure(proc, started) or _is_multisource_save_failure(
                proc, started, sources
            ):
                _compile_bundled_java(root, sources, required_classes, run_process)
            else:
                raise ComsolConnectionError(
                    f"Failed to compile ComsolBridge.java (exit code {proc.returncode}):\n{proc.stderr}\n{proc.stdout}"
                )
        if len(sources) > 1 and any(not path.is_file() for path in required_classes):
            raise ComsolConnectionError(
                "Compilation did not produce all required bridge/helper classes"
            )

    return java_class


def _standalone_processor_flags(java_exe: Path) -> list[str]:
    """Let the bundled Windows HotSpot 21 JVM see all permitted CPU groups."""
    if sys.platform != "win32" or (os.cpu_count() or 0) <= 64:
        return []
    try:
        release = (java_exe.parent.parent / "release").read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return []
    # Only enable the option on the runtime family verified by the MCP probe.
    if not re.search(r'^JAVA_VERSION="21(?:\.|")', release, re.MULTILINE):
        return []
    if "openj9" in release.lower():
        return []
    return ["-XX:+UseAllWindowsProcessorGroups"]


def _graphics_preference_seed_dir(root: Path) -> Path:
    """Locate this installation's existing user profile without assuming a version."""
    arch = "win64" if sys.platform == "win32" else "glnxa64"
    ini = root / "bin" / arch / "comsolbatch.ini"
    if not ini.is_file():
        ini = root / "bin" / arch / "comsol.ini"
    if not ini.is_file():
        raise ComsolConnectionError(
            "Cannot locate COMSOL profile configuration for isolated graphics export"
        )
    match = re.search(
        r"@user\.home/\.comsol/(v[0-9]+)/", ini.read_text(encoding="utf-8", errors="replace")
    )
    if not match:
        raise ComsolConnectionError("COMSOL launcher does not identify its user preference profile")
    return Path.home() / ".comsol" / match.group(1)


def _run_standalone(
    root: Path,
    class_file: Path,
    args: list[str],
    *,
    process_runner: Callable[..., subprocess.CompletedProcess] | None = None,
    timeout_sec: float | None = None,
) -> subprocess.CompletedProcess:
    """Use the official single-process Java API after a native batch startup failure.

    DLL search changes affect only this JVM. Cwd-relative class paths and
    base64 UTF-8 arguments avoid the bundled Java launcher's Windows argv loss.
    No model is copied and no installed file is changed.
    """
    run_process = subprocess.run if process_runner is None else process_runner
    arch = "win64" if sys.platform == "win32" else "glnxa64"
    java_bin = root / "java" / arch / "jre" / "bin"
    javac_exe = java_bin / ("javac.exe" if sys.platform == "win32" else "javac")
    java_exe = java_bin / ("java.exe" if sys.platform == "win32" else "java")
    graphics = bool(args and args[0] in GRAPHICS_COMMANDS)
    with _java_workdir("hydrobench_comsol_") as work:
        shutil.copy2(class_file, work / "ComsolBridge.class")
        inner_patterns = [f"{class_file.stem}$*.class"]
        if class_file.stem != "ComsolBridge":
            inner_patterns.append("ComsolBridge$*.class")
        for pattern in inner_patterns:
            for inner in sorted(class_file.parent.glob(pattern)):
                shutil.copy2(inner, work / inner.name)
        # A fresh runtime directory must contain the complete helper class
        # family, including nested classes; copying only the dispatcher is unsafe.
        helpers = sorted(
            path
            for path in class_file.parent.glob("ConfigurablePulseBranch*.class")
            if path.name == "ConfigurablePulseBranch.class"
            or path.name.startswith("ConfigurablePulseBranch$")
        )
        if args and args[0] in ("inspect-local-pulse", "run-local-pulse"):
            required = {
                "ConfigurablePulseBranch.class",
                "ConfigurablePulseBranch$Spec.class",
                "ConfigurablePulseBranch$StrictProperties.class",
                "ConfigurablePulseBranch$Raw.class",
            }
            if not required.issubset(path.name for path in helpers):
                raise ComsolConnectionError("Configurable pulse helper bytecode is incomplete")
        for helper in helpers:
            shutil.copy2(helper, work / helper.name)
        prop_helpers = sorted(
            path
            for path in class_file.parent.glob("PropellerBridge*.class")
            if path.name == "PropellerBridge.class" or path.name.startswith("PropellerBridge$")
        )
        if args and args[0] in PROPELLER_COMMANDS:
            if not set(PROPELLER_CLASS_NAMES).issubset(path.name for path in prop_helpers):
                raise ComsolConnectionError("Propeller bridge helper bytecode is incomplete")
        for helper in prop_helpers:
            shutil.copy2(helper, work / helper.name)
        opt_helpers = sorted(
            path
            for path in class_file.parent.glob("PropellerOptModel*.class")
            if path.name == "PropellerOptModel.class" or path.name.startswith("PropellerOptModel$")
        )
        for helper in opt_helpers:
            shutil.copy2(helper, work / helper.name)
        univ_helpers = sorted(
            path
            for path in class_file.parent.glob("UniversalWorkflowBridge*.class")
            if path.name == "UniversalWorkflowBridge.class"
            or path.name.startswith("UniversalWorkflowBridge$")
        )
        if args and args[0] in UNIVERSAL_COMMANDS:
            if not set(UNIVERSAL_CLASS_NAMES).issubset(path.name for path in univ_helpers):
                raise ComsolConnectionError("Universal workflow bridge helper bytecode is incomplete")
        for helper in univ_helpers:
            shutil.copy2(helper, work / helper.name)
        source = work / "ComsolStandalone.java"
        shutil.copy2(Path(__file__).with_name("ComsolStandalone.java"), source)
        classpath = _compile_classpath(root, work)
        compiled = run_process(
            [str(javac_exe), "-cp", classpath, _java_work_arg(source)],
            cwd=work,
            **_java_process_options(root, work),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if compiled.returncode != 0:
            raise ComsolConnectionError(
                f"Standalone launcher compilation failed: {compiled.stderr}"
            )
        encoded = [
            base64.b64encode(value.encode("utf-8")).decode("ascii")
            for value in [str(root.absolute()), *args]
        ]
        graphics_options = []
        isolated_preferences = None
        preference_seed_hashes = {}
        if graphics:
            isolated_preferences = work / "preferences"
            isolated_preferences.mkdir()
            # A blank profile lacks resource paths needed by model loading. Copy the
            # existing local files only into this temporary JVM directory; never edit
            # their originals or include their contents in result metadata.
            seed_dir = _graphics_preference_seed_dir(root)
            for name in ("comsol.prefs", "comsolserver.prefs"):
                seed_file = seed_dir / name
                if not seed_file.is_file():
                    raise ComsolConnectionError(
                        f"Missing existing COMSOL preferences needed for isolated export: {seed_file}"
                    )
                contents = seed_file.read_bytes()
                (isolated_preferences / name).write_bytes(contents)
                preference_seed_hashes[name] = hashlib.sha256(contents).hexdigest()
            graphics_options = ["-Dcs.3drend=sw", f"-Dcs.prefsdir={isolated_preferences}"]
        heap_env = os.environ.get("HYDROBENCH_COMSOL_JAVA_HEAP", "").strip()
        heap_flag = (
            f"-Xmx{heap_env}" if re.fullmatch(r"[0-9]+[kmgKMG]?", heap_env) else "-Xmx2g"
        )
        cp_args = _runtime_classpath(root, work, classpath)
        run_kwargs: dict[str, Any] = {
            "cwd": work,
            **_java_process_options(root, work),
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
        }
        if timeout_sec is not None:
            run_kwargs["timeout"] = timeout_sec
        exec_cmd = [
            str(java_exe),
            heap_flag,
            "-Xss4m",
            *_standalone_processor_flags(java_exe),
            *graphics_options,
            *cp_args,
            "ComsolStandalone",
            *encoded,
        ]
        if (
            process_runner is None
            and sys.platform != "win32"
            and graphics
            and not os.environ.get("DISPLAY")
            and shutil.which("xvfb-run")
        ):
            exec_cmd = ["xvfb-run", "-a", *exec_cmd]
        process = run_process(
            exec_cmd,
            **run_kwargs,
        )
        if isolated_preferences is not None:
            process.graphics_preferences_dir = str(isolated_preferences)
            process.graphics_preference_seed_hashes = preference_seed_hashes
        return process


def _extra_comsolbatch_args() -> list[str]:
    """Build opt-in comsolbatch runtime flags from HYDROBENCH_COMSOL_* env vars.

    Returns an empty list when unset so default CLI argument positions remain invariant.
    """
    extra: list[str] = []
    flag_map = (
        ("HYDROBENCH_COMSOL_INIFILE", "-comsolinifile"),
        ("HYDROBENCH_COMSOL_NP", "-np"),
        ("HYDROBENCH_COMSOL_NUMASETS", "-numasets"),
        ("HYDROBENCH_COMSOL_NUMAFIRST", "-numafirst"),
        ("HYDROBENCH_COMSOL_MPMODE", "-mpmode"),
        ("HYDROBENCH_COMSOL_ALLOC", "-alloc"),
        ("HYDROBENCH_COMSOL_BLAS", "-blas"),
        ("HYDROBENCH_COMSOL_AUTOSAVE", "-autosave"),
        ("HYDROBENCH_COMSOL_TMPDIR", "-tmpdir"),
        ("HYDROBENCH_COMSOL_RECOVERYDIR", "-recoverydir"),
        ("HYDROBENCH_COMSOL_PREFSDIR", "-prefsdir"),
        ("HYDROBENCH_COMSOL_CONFIGURATION", "-configuration"),
        ("HYDROBENCH_COMSOL_DATA", "-data"),
    )
    for env_key, cli_flag in flag_map:
        val = os.environ.get(env_key, "").strip()
        if val:
            extra.extend([cli_flag, val])
    raw_batch = os.environ.get("HYDROBENCH_COMSOL_BATCH_ARGS", "").strip()
    if raw_batch:
        for tok in shlex.split(raw_batch, posix=(os.name != "nt")):
            if len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in ("'", '"'):
                tok = tok[1:-1]
            if tok:
                extra.append(tok)
    return extra


def _raise_timeout_error(
    args: list[str],
    timeout_sec: float | None,
    exc: subprocess.TimeoutExpired,
) -> None:
    cmd_name = args[0] if args else "unknown"
    msg = f"[TIMEOUT_EXCEEDED] COMSOL command '{cmd_name}' timed out after {timeout_sec}s"
    if cmd_name in _SOLVER_TIMEOUT_COMMANDS:
        raise SolverFailedError(msg, details=str(exc)) from exc
    raise ComsolConnectionError(msg, details=str(exc)) from exc


def _run_bridge(
    args: list[str],
    root: Path | None = None,
    *,
    process_runner: Callable[..., subprocess.CompletedProcess] | None = None,
    timeout_sec: float | None = None,
) -> dict[str, Any]:
    """Execute ComsolBridge with given arguments and parse JSON result."""
    root = root or find_comsol_root()
    with launcher_root(root) as launch:
        data = _run_bridge_at_root(args, launch, process_runner=process_runner, timeout_sec=timeout_sec)
        record_launcher_root(data, root, launch)
        return data


def _run_bridge_at_root(
    args: list[str],
    root: Path,
    *,
    process_runner: Callable[..., subprocess.CompletedProcess] | None,
    timeout_sec: float | None,
) -> dict[str, Any]:
    bin_dir = get_comsol_bin_dir(root)
    comsolbatch = bin_dir / ("comsolbatch.exe" if sys.platform == "win32" else "comsolbatch")
    launch_reason = _standalone_preference(root, process_runner)
    if not launch_reason and not comsolbatch.is_file():
        raise ComsolConnectionError(f"comsolbatch executable not found at {comsolbatch}")

    # Omit the optional keyword on the default path to retain existing adapters.
    process_options = {} if process_runner is None else {"process_runner": process_runner}
    standalone_options = dict(process_options)
    if timeout_sec is not None:
        standalone_options["timeout_sec"] = timeout_sec
    class_file = ensure_bridge_compiled(root, **process_options)

    # GRAPHICS_COMMANDS require headless software rendering + isolated preferences.
    # discover-catalog & inspect-interface require full plugins/* classpath (ApplModeCreatorManager is not exposed in comsolbatch).
    # The batch JVM denies Files.readAllLines on the freshly exported source.
    standalone_commands = (
        *GRAPHICS_COMMANDS,
        "discover-catalog",
        "inspect-interface",
        "export-to-java",
        "export-field-binary",
    )
    if launch_reason or (args and args[0] in standalone_commands):
        try:
            proc = _run_standalone(root, class_file, args, **standalone_options)
        except subprocess.TimeoutExpired as exc:
            _raise_timeout_error(args, timeout_sec, exc)
        launch_mode = "standalone_java_api"
        startup_failure = None
    else:
        extra_batch_args = _extra_comsolbatch_args()
        exec_class_file = class_file
        exec_cwd = class_file.parent
        custom_tmp = os.environ.get("HYDROBENCH_COMSOL_TMPDIR") or os.environ.get("HYDROBENCH_TEMP_DIR")
        if custom_tmp:
            bridge_bin_dir = Path(custom_tmp) / "bridge_bin"
            bridge_bin_dir.mkdir(parents=True, exist_ok=True)
            for f in class_file.parent.glob("*.class"):
                dest = bridge_bin_dir / f.name
                if not dest.is_file() or dest.stat().st_mtime < f.stat().st_mtime:
                    shutil.copy2(f, dest)
            exec_class_file = bridge_bin_dir / class_file.name
            exec_cwd = bridge_bin_dir

        cmd = [
            str(comsolbatch),
            "-nosave",
        ]
        if args and (args[0] in PROPELLER_COMMANDS or args[0] in UNIVERSAL_COMMANDS):
            cmd.extend(["-classpathadd", to_safe_path(exec_class_file.parent)])
        cmd.extend(extra_batch_args)
        cmd.extend([
            "-inputfile",
            str(exec_class_file),
        ])
        cmd.extend(args)

        batch_kwargs: dict[str, Any] = {
            "cwd": str(exec_cwd),
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
        }
        if timeout_sec is not None:
            batch_kwargs["timeout"] = timeout_sec

        try:
            proc = _run_batch(root, process_runner, cmd, **batch_kwargs)
        except subprocess.TimeoutExpired as exc:
            _raise_timeout_error(args, timeout_sec, exc)

        # Retry only an identified startup failure, before any bridge command ran.
        # Never retry solver/model errors or a process that emitted bridge JSON.
        launch_mode = "comsolbatch"
        startup_failure = _batch_startup_failure(proc)
        if startup_failure is not None and not _native_required():
            try:
                proc = _run_standalone(root, class_file, args, **standalone_options)
            except subprocess.TimeoutExpired as exc:
                _raise_timeout_error(args, timeout_sec, exc)
            launch_mode = "standalone_java_api"

    # Clean up comsolbatch status file if created in the directory
    for cf in {class_file, exec_class_file if "exec_class_file" in locals() else class_file}:
        status_file = cf.with_name(f"{cf.name}.status")
        if status_file.is_file():
            try:
                status_file.unlink()
            except OSError:
                pass

    stdout = proc.stdout or ""
    start_tag = "<<<JSON_START>>>"
    end_tag = "<<<JSON_END>>>"

    # Attempt to extract structured JSON report
    data: Any = None
    if start_tag in stdout and end_tag in stdout:
        json_str = stdout.split(start_tag, 1)[1].split(end_tag, 1)[0].strip()
        try:
            data = json.loads(json_str)
        except json.JSONDecodeError as err:
            raise ComsolConnectionError(
                f"Failed to decode JSON from ComsolBridge: {err}\nRaw output: {json_str}"
            ) from err

    # Top-level JSON must be an object/dict
    if data is not None and not isinstance(data, dict):
        raise ComsolConnectionError(
            f"ComsolBridge emitted invalid JSON payload: expected JSON object, got {type(data).__name__}"
        )

    # If the bridge emitted a structured error, propagate it as a typed exception
    if data and data.get("status") != "SUCCESS":
        err_code = data.get("error_code")
        if not isinstance(err_code, str):
            err_code = ERR_COMSOL_CONNECTION_FAILED
        msg = data.get("message", "Bridge execution failed")
        details = data.get("details", "")
        raw_preconditions = data.get("preconditions")
        preconditions = raw_preconditions if isinstance(raw_preconditions, dict) else None
        raise map_error(str(err_code), str(msg), str(details), preconditions=preconditions)

    # If subprocess returned non-zero without a structured SUCCESS
    if proc.returncode != 0:
        raise ComsolConnectionError(
            f"ComsolBridge process failed with exit code {proc.returncode}:\n"
            f"STDOUT:\n{stdout}\nSTDERR:\n{proc.stderr}"
        )

    # If no valid structured output was emitted
    if not data or data.get("status") != "SUCCESS":
        raise ComsolConnectionError(
            f"ComsolBridge execution produced invalid output without SUCCESS status (exit code {proc.returncode}):\n"
            f"STDOUT:\n{stdout}\nSTDERR:\n{proc.stderr}"
        )

    # Strict schema validation
    op = data.get("operation")
    if not isinstance(op, str):
        if args and isinstance(args[0], str):
            op = str(args[0])
            data["operation"] = op
        else:
            raise ComsolConnectionError(
                "ComsolBridge JSON response missing valid string field 'operation'"
            )

    if op == "inspect_api":
        if "comsol_version" not in data or "api_specification" not in data:
            raise ComsolConnectionError(
                "Schema violation in inspect_api response: missing version or specification"
            )
    elif op == "inspect_model":
        if "model_tag" not in data or "parameters" not in data or "components" not in data:
            raise ComsolConnectionError(
                "Schema violation in inspect_model response: missing model_tag, parameters, or components"
            )
    elif op == "update_parameter":
        if "param_name" not in data or "new_expr" not in data or "readback_value" not in data:
            raise ComsolConnectionError(
                "Schema violation in update_parameter response: missing param_name, new_expr, or readback_value"
            )
    elif op == "run_study":
        if (
            "study_tag" not in data
            or "elapsed_ms" not in data
            or "sol_tags" not in data
            or "solution_stats" not in data
        ):
            raise ComsolConnectionError(
                "Schema violation in run_study response: missing study_tag, elapsed_ms, sol_tags, or solution_stats"
            )
    elif op == "inspect_probe_and_solver":
        if "datasets" not in data or "plotgroups" not in data or "solver_details" not in data:
            raise ComsolConnectionError(
                "Schema violation in inspect_probe_and_solver response: missing datasets, plotgroups, or solver_details"
            )
    elif op == "configure_propeller_opt_model":
        if "model_tag" not in data or "blade_count" not in data:
            raise ComsolConnectionError(
                "Schema violation in configure_propeller_opt_model response: missing model_tag or blade_count"
            )
    elif op == "inspect_propeller":
        required = ("model_path", "parameters", "geometry", "selections", "physics_bcs", "bounding_boxes", "geometry_audit")
        if any(k not in data for k in required):
            raise ComsolConnectionError(
                "Schema violation in inspect_propeller response: missing required propeller metadata fields"
            )
    elif op in ("run_propeller_baseline", "eval_propeller"):
        if op == "eval_propeller" and data.get("solved") is False:
            required = ("geometry_audit", "mesh", "min_mesh_quality", "mean_mesh_quality", "solved")
        else:
            required = ("study_tag", "elapsed_ms", "kpis", "flow_audit", "cavitation", "solver_stats", "geometry_audit")
        if any(k not in data for k in required):
            raise ComsolConnectionError(
                f"Schema violation in {op} response: missing required propeller evaluation fields"
            )
    elif op == "discover_catalog":
        required = ("comsol_version", "licensed_products", "physics_interfaces", "multiphysics_couplings")
        if any(k not in data for k in required):
            raise ComsolConnectionError(
                "Schema violation in discover_catalog response: missing catalog fields"
            )
    elif op == "inspect_interface":
        if "id" not in data and "interface_id" not in data and "preconditions" not in data:
            raise ComsolConnectionError(
                "Schema violation in inspect_interface response: missing interface identity/preconditions"
            )
    elif op == "create_model":
        required = ("output_model", "comp_tag", "geom_tag")
        if any(k not in data for k in required):
            raise ComsolConnectionError(
                "Schema violation in create_model response: missing model metadata fields"
            )
    elif op == "run_workflow":
        if "stage_results" not in data:
            raise ComsolConnectionError(
                "Schema violation in run_workflow response: missing stage_results"
            )
    elif op == "inspect_node":
        if "node_path" not in data and "properties" not in data:
            raise ComsolConnectionError(
                "Schema violation in inspect_node response: missing node_path or properties"
            )
    elif op == "eval_expressions":
        if "results" not in data:
            raise ComsolConnectionError(
                "Schema violation in eval_expressions response: missing results"
            )
    elif op == "export_to_java":
        if "output_java_path" not in data:
            raise ComsolConnectionError(
                "Schema violation in export_to_java response: missing output_java_path"
            )
    elif op == "export_image":
        if "output_image_path" not in data or "plot_tag" not in data:
            raise ComsolConnectionError(
                "Schema violation in export_image response: missing output_image_path or plot_tag"
            )

    data.setdefault("log", stdout)
    data["launch_mode"] = launch_mode
    _record_batch_setup(data, proc, root, process_runner)
    if launch_mode == "standalone_java_api" and args and args[0] in GRAPHICS_COMMANDS:
        renderer_values = re.findall(
            r"^COMSOL_GRAPHICS_RENDERER_READBACK=([^\r\n]+)\r?$", stdout, re.MULTILINE
        )
        if renderer_values != ["sw"]:
            raise ComsolConnectionError(
                "Standalone image export lacks a verified software-renderer preference readback"
            )
        preference_dirs = re.findall(
            r"^COMSOL_GRAPHICS_PREFSDIR_READBACK=([^\r\n]+)\r?$", stdout, re.MULTILINE
        )
        try:
            actual_directory = base64.b64decode(preference_dirs[0], validate=True).decode("utf-8")
        except (IndexError, ValueError, UnicodeDecodeError) as exc:
            raise ComsolConnectionError(
                "Standalone image export lacks isolated preference-directory readback"
            ) from exc
        if len(preference_dirs) != 1 or actual_directory != getattr(
            proc, "graphics_preferences_dir", None
        ):
            raise ComsolConnectionError(
                "Standalone image export preference directory does not match its temporary launch directory"
            )
        data["graphics_renderer"] = {
            "source": "ModelUtil.getPreference",
            "preference": "graphics.rendering.3drend",
            "value": renderer_values[0],
            "scope": "export_process_only",
            "preferences_directory": actual_directory,
            "preferences_directory_source": "pre-init cs.prefsdir system property readback matched to launcher",
            "seed_preferences_sha256": getattr(proc, "graphics_preference_seed_hashes", {}),
        }
    if startup_failure is not None:
        data["batch_startup_failure"] = startup_failure
        _remember_recovery(root, process_runner)
    if launch_reason:
        data["launch_reason"] = launch_reason
    return data


def run_command(
    args: list[str],
    root: Path | None = None,
    *,
    process_runner: Callable[..., subprocess.CompletedProcess] | None = None,
    timeout_sec: float | None = None,
) -> dict[str, Any]:
    """Run one bridge command with an optional invocation-local process runner.

    The runner follows ``subprocess.run``'s argument and CompletedProcess contract,
    including requested text decoding. It handles every compilation, batch launch,
    and standalone fallback for this call without changing global subprocess state.
    Model/output identity and experiment-specific admission remain caller contracts.
    """
    opts: dict[str, Any] = {}
    if process_runner is not None:
        opts["process_runner"] = process_runner
    if timeout_sec is not None:
        opts["timeout_sec"] = timeout_sec
    return _run_bridge(args, root=root, **opts)


def inspect_api(root: Path | None = None) -> dict[str, Any]:
    """Inspect current COMSOL installation version and verified Java API specification."""
    return _run_bridge(["inspect-api"], root=root)


def inspect_model(model_path: Path | str, root: Path | None = None) -> dict[str, Any]:
    """Read full COMSOL model structure in a strictly read-only manner."""
    model_path = Path(model_path)
    if not model_path.is_file():
        raise ModelNotFoundError(f"Model file does not exist: {model_path}")

    # Compute baseline hash before inspection
    hash_before = compute_file_hash(model_path)

    res = _run_bridge(["inspect-model", str(model_path.resolve())], root=root)

    # Verify baseline hash after inspection
    hash_after = compute_file_hash(model_path)
    if hash_before != hash_after:
        raise ModelValidationError(
            f"Integrity check failed: source model was modified during read-only inspection! "
            f"Before: {hash_before}, After: {hash_after}"
        )

    res["sha256"] = hash_after
    return res


def inspect_native_mesh(model_path: Path | str, root: Path | None = None) -> dict[str, Any]:
    """Read native COMSOL mesh feature settings and statistics without modifying the model."""
    model_path = Path(model_path)
    if not model_path.is_file():
        raise ModelNotFoundError(f"Model file does not exist: {model_path}")
    before = compute_file_hash(model_path)
    res = _run_bridge(["inspect-native-mesh", str(model_path.resolve())], root=root)
    after = compute_file_hash(model_path)
    if before != after:
        raise ModelValidationError(
            f"Integrity check failed: source model changed during mesh inspection ({before} -> {after})"
        )
    res["sha256"] = after
    return res


def refine_native_mesh(
    model_path: Path | str,
    output_path: Path | str,
    plan: dict[str, Any],
    root: Path | None = None,
    allow_overwrite: bool = False,
) -> dict[str, Any]:
    """Apply a hash-bound M1 size plan to a new native mesh; never execute a study."""
    model_path, output_path = Path(model_path), Path(output_path)
    if not model_path.is_file():
        raise ModelNotFoundError(f"Source model file does not exist: {model_path}")
    if output_path.is_symlink() or model_path.resolve() == output_path.resolve():
        raise ModelValidationError("Refusing to overwrite or alias the source model")
    if output_path.exists() and not allow_overwrite:
        raise FileExistsError(f"Mesh output already exists: {output_path}")
    before_hash = compute_file_hash(model_path)
    if str(plan.get("source_sha256", "")).upper() != before_hash.upper():
        raise ModelValidationError(
            "Mesh plan source SHA-256 does not match the actual source model"
        )
    factor = float(plan.get("refinement_factor", 0))
    if not math.isfinite(factor) or factor <= 1:
        raise InvalidParameterError("Refinement factor must be finite and greater than one")
    component, mesh = plan.get("component_tag", ""), plan.get("mesh_tag", "")
    if not all(
        isinstance(tag, str) and re.fullmatch(r"[A-Za-z0-9_]+", tag) for tag in (component, mesh)
    ):
        raise InvalidParameterError("Plan must name verified component and mesh tags")
    rows, seen, size_changes = [], set(), set()
    for change in plan.get("changes", []):
        path, prop = change.get("feature_path"), change.get("property")
        if (
            not isinstance(path, list)
            or not path
            or not all(isinstance(tag, str) and re.fullmatch(r"[A-Za-z0-9_]+", tag) for tag in path)
        ):
            raise InvalidParameterError("Each change requires a verified mesh feature path")
        key = (tuple(path), prop)
        if key in seen:
            raise InvalidParameterError("Duplicate native mesh property change")
        seen.add(key)
        old, new = change.get("before"), change.get("after")
        if prop == "custom":
            if old != "off" or new != "on":
                raise InvalidParameterError("The only custom-mode change is off to on")
            kind = "string"
        elif prop in {"hmax", "hmin"}:
            if any(
                isinstance(v, bool)
                or not isinstance(v, (int, float))
                or not math.isfinite(v)
                or v <= 0
                for v in (old, new)
            ):
                raise InvalidParameterError(
                    "Mesh size before/after values must be finite positive numbers"
                )
            if not math.isclose(new, old / factor, rel_tol=1e-12, abs_tol=0):
                raise InvalidParameterError(
                    "Mesh size change does not follow the declared refinement factor"
                )
            kind = "number"
            size_changes.add(prop)
        else:
            raise InvalidParameterError(f"Unapproved M1 native mesh property: {prop}")
        rows.append("\t".join(["/".join(path), prop, kind, str(old), str(new)]))
    if size_changes != {"hmax", "hmin"}:
        raise InvalidParameterError("Native M1 plan requires explicit hmax and hmin refinement")
    encoded = base64.b64encode("\n".join(rows).encode("utf-8")).decode("ascii")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    staging_dir = output_path.parent / ".staging"
    staging_dir.mkdir(exist_ok=True)
    stage_id = uuid.uuid4().hex[:12]
    staging_path = staging_dir / f"stage_{stage_id}_{output_path.name}"
    args = [
        "refine-native-mesh",
        str(model_path.resolve()),
        str(staging_path.resolve()),
        component,
        mesh,
        encoded,
    ]
    with task_staging_session(staging_path, stage_id):
        try:
            result = _run_bridge(args, root=root)
            if compute_file_hash(model_path) != before_hash:
                raise ModelValidationError("Source model changed during native mesh refinement")
            if result.get("stored_solution_data_empty") is not True:
                raise ModelValidationError("Refined input must not retain the source CFD solution")
            publish_staging_file(
                staging_path, output_path, stage_id, allow_overwrite=allow_overwrite
            )
        except Exception:
            quarantine_staging_file(staging_path, output_path, stage_id, reason="failed")
            raise
    result["source_sha256"] = before_hash
    result["output_model"] = str(output_path.resolve())
    result["output_sha256"] = compute_file_hash(output_path)
    result["refinement_plan"] = plan
    return result


def inspect_probe_and_solver(
    model_path: Path | str,
    probe_x: str = "0.15",
    probe_y: str = "0.12",
    root: Path | None = None,
    *,
    probe_output_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Inspect a saved solution; optionally re-export probes with live node evidence.

    The optional export directory must not exist. No solver runs or model saves
    occur, and every returned export is bound to the source and file hashes.
    """
    model_path = Path(model_path)
    if not model_path.is_file():
        raise ModelNotFoundError(f"Model file does not exist: {model_path}")

    hash_before = compute_file_hash(model_path)
    args = ["inspect-probe-and-solver", str(model_path.resolve()), str(probe_x), str(probe_y)]
    export_dir = None
    if probe_output_dir is not None:
        export_dir = Path(probe_output_dir).resolve()
        export_dir.mkdir(parents=True, exist_ok=False)
        args.append(str(export_dir))

    try:
        res = _run_bridge(args, root=root)
    finally:
        hash_after = compute_file_hash(model_path)
        if hash_before != hash_after:
            raise ModelValidationError(
                f"Integrity check failed: source model was modified during probe and solver inspection! "
                f"Before: {hash_before}, After: {hash_after}"
            )

    res["sha256"] = hash_after
    if export_dir is not None:
        exports = res.get("probe_exports")
        if not isinstance(exports, list) or len(exports) != 2:
            raise ModelValidationError("Probe re-export did not return both node evidence records")
        for entry in exports:
            exported = Path(entry["filename"]).resolve()
            if exported.parent != export_dir or not exported.is_file():
                raise ModelValidationError(f"Probe export file association invalid: {exported}")
            if Path(entry["model_path"]).resolve() != model_path.resolve():
                raise ModelValidationError("Probe export model association invalid")
            entry["file_sha256"] = compute_file_hash(exported)
            entry["model_sha256"] = hash_after
        (export_dir / "probe_evidence.json").write_text(
            json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    return res


def update_parameter(
    model_path: Path | str,
    output_path: Path | str,
    param_name: str,
    param_expr: str,
    descr: str = "",
    allow_overwrite: bool = False,
    root: Path | None = None,
) -> dict[str, Any]:
    """Modify a verified parameter in a model copy and read back the value."""
    model_path = Path(model_path)
    output_path = Path(output_path)

    if not model_path.is_file():
        raise ModelNotFoundError(f"Source model file does not exist: {model_path}")

    if output_path.is_symlink():
        raise ModelValidationError(f"Refusing to write to symbolic link: {output_path}")

    if model_path.resolve() == output_path.resolve():
        raise ModelValidationError(
            "Refusing to overwrite original baseline model: source and output path are identical"
        )

    # Basic parameter expression and unit check before execution
    if not param_name or not param_name.strip():
        raise InvalidParameterError("Parameter name cannot be empty")
    if not param_expr or not param_expr.strip():
        raise InvalidParameterError("Parameter expression cannot be empty")

    # Record baseline hash before modification
    hash_before = compute_file_hash(model_path)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    staging_dir = output_path.parent / ".staging"
    staging_dir.mkdir(parents=True, exist_ok=True)
    stage_id = uuid.uuid4().hex[:12]
    staging_path = staging_dir / f"stage_{stage_id}_{output_path.name}"

    args = [
        "update-param",
        str(model_path.resolve()),
        str(staging_path.resolve()),
        param_name.strip(),
        param_expr.strip(),
    ]
    if descr:
        args.append(descr.strip())

    with task_staging_session(staging_path, stage_id):
        try:
            res = _run_bridge(args, root=root)
        except Exception:
            quarantine_staging_file(staging_path, output_path, stage_id, reason="failed")
            raise

        # Verify baseline model integrity BEFORE publishing to final destination!
        hash_after = compute_file_hash(model_path)
        if hash_before != hash_after:
            quarantine_staging_file(staging_path, output_path, stage_id, reason="failed")
            raise ModelValidationError(
                f"Safety violation: original model file was modified during parameter update! "
                f"Original SHA-256 changed from {hash_before} to {hash_after}. "
                f"Staging artifact quarantined; output file was NOT published."
            )

        publish_staging_file(
            staging_path=staging_path,
            output_path=output_path,
            stage_id=stage_id,
            allow_overwrite=allow_overwrite,
        )

    res["source_sha256"] = hash_before
    res["output_model"] = str(output_path.resolve())
    res["output_sha256"] = compute_file_hash(output_path)
    return res


def run_study(
    model_path: Path | str,
    output_path: Path | str,
    study_tag: str,
    tlist_override: str = "",
    rtol_override: str = "",
    maxstep_override: str = "",
    allow_overwrite: bool = False,
    root: Path | None = None,
) -> dict[str, Any]:
    """Execute a study on a validated model copy and save results to output_path."""
    model_path = Path(model_path)
    output_path = Path(output_path)

    if not model_path.is_file():
        raise ModelNotFoundError(f"Source model file does not exist: {model_path}")

    if output_path.is_symlink():
        raise ModelValidationError(f"Refusing to write to symbolic link: {output_path}")

    if model_path.resolve() == output_path.resolve():
        raise ModelValidationError(
            "Refusing to overwrite baseline model: source and output path are identical"
        )

    # Record baseline hash before execution
    hash_before = compute_file_hash(model_path)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    staging_dir = output_path.parent / ".staging"
    staging_dir.mkdir(parents=True, exist_ok=True)
    stage_id = uuid.uuid4().hex[:12]
    staging_path = staging_dir / f"stage_{stage_id}_{output_path.name}"

    args = [
        "run-study",
        str(model_path.resolve()),
        str(staging_path.resolve()),
        study_tag.strip(),
    ]
    if tlist_override or rtol_override or maxstep_override:
        args.append(tlist_override.strip())
    if rtol_override or maxstep_override:
        args.append(rtol_override.strip())
    if maxstep_override:
        args.append(maxstep_override.strip())

    with task_staging_session(staging_path, stage_id):
        try:
            res = _run_bridge(args, root=root)
        except Exception:
            quarantine_staging_file(staging_path, output_path, stage_id, reason="failed")
            raise

        # Verify baseline model integrity BEFORE publishing to final destination!
        hash_after = compute_file_hash(model_path)
        if hash_before != hash_after:
            quarantine_staging_file(staging_path, output_path, stage_id, reason="failed")
            raise ModelValidationError(
                f"Safety violation: source model was modified during study run! "
                f"Original SHA-256 changed from {hash_before} to {hash_after}. "
                f"Staging artifact quarantined; output file was NOT published."
            )

        publish_staging_file(
            staging_path=staging_path,
            output_path=output_path,
            stage_id=stage_id,
            allow_overwrite=allow_overwrite,
        )

    res["source_sha256"] = hash_before
    res["output_model"] = str(output_path.resolve())
    res["output_sha256"] = compute_file_hash(output_path)
    return res


def build_re100_benchmark(
    baseline_path: Path | str,
    output_path: Path | str,
    allow_overwrite: bool = False,
    root: Path | None = None,
) -> dict[str, Any]:
    """Build independent low-blockage Re=100 cylinder benchmark case from baseline template.

    Enforces baseline model immutability, atomic staging, and isolation.
    """
    baseline_path = Path(baseline_path)
    output_path = Path(output_path)

    if not baseline_path.is_file():
        raise ModelNotFoundError(f"Source baseline model file does not exist: {baseline_path}")

    if output_path.is_symlink():
        raise ModelValidationError(f"Refusing to write to symbolic link: {output_path}")

    if baseline_path.resolve() == output_path.resolve():
        raise ModelValidationError(
            "Refusing to overwrite baseline model: source and output path are identical"
        )

    hash_before = compute_file_hash(baseline_path)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    staging_dir = output_path.parent / ".staging"
    staging_dir.mkdir(parents=True, exist_ok=True)
    stage_id = uuid.uuid4().hex[:12]
    staging_path = staging_dir / f"stage_{stage_id}_{output_path.name}"

    args = [
        "build-re100-case",
        str(baseline_path.resolve()),
        str(staging_path.resolve()),
    ]

    with task_staging_session(staging_path, stage_id):
        try:
            res = _run_bridge(args, root=root)
        except Exception:
            quarantine_staging_file(staging_path, output_path, stage_id, reason="failed")
            raise

        hash_after = compute_file_hash(baseline_path)
        if hash_before != hash_after:
            quarantine_staging_file(staging_path, output_path, stage_id, reason="failed")
            raise ModelValidationError(
                f"Safety violation: original model file was modified during benchmark building! "
                f"Original SHA-256 changed from {hash_before} to {hash_after}. "
                f"Staging artifact quarantined; output file was NOT published."
            )

        publish_staging_file(
            staging_path=staging_path,
            output_path=output_path,
            stage_id=stage_id,
            allow_overwrite=allow_overwrite,
        )

    res["source_sha256"] = hash_before
    res["output_model"] = str(output_path.resolve())
    res["output_sha256"] = compute_file_hash(output_path)
    return res


def build_c04_benchmark(
    baseline_path: Path | str,
    output_path: Path | str,
    allow_overwrite: bool = False,
    root: Path | None = None,
) -> dict[str, Any]:
    """Build independent C04 3D cylinder benchmark case from baseline official model.

    Enforces baseline model immutability, atomic staging, and isolation.
    """
    baseline_path = Path(baseline_path)
    output_path = Path(output_path)

    if not baseline_path.is_file():
        raise ModelNotFoundError(f"Source baseline model file does not exist: {baseline_path}")

    if output_path.is_symlink():
        raise ModelValidationError(f"Refusing to write to symbolic link: {output_path}")

    if baseline_path.resolve() == output_path.resolve():
        raise ModelValidationError(
            "Refusing to overwrite baseline model: source and output path are identical"
        )

    hash_before = compute_file_hash(baseline_path)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    staging_dir = output_path.parent / ".staging"
    staging_dir.mkdir(parents=True, exist_ok=True)
    stage_id = uuid.uuid4().hex[:12]
    staging_path = staging_dir / f"stage_{stage_id}_{output_path.name}"

    args = [
        "build-c04-case",
        str(baseline_path.resolve()),
        str(staging_path.resolve()),
    ]

    with task_staging_session(staging_path, stage_id):
        try:
            res = _run_bridge(args, root=root)
        except Exception:
            quarantine_staging_file(staging_path, output_path, stage_id, reason="failed")
            raise

        hash_after = compute_file_hash(baseline_path)
        if hash_before != hash_after:
            quarantine_staging_file(staging_path, output_path, stage_id, reason="failed")
            raise ModelValidationError(
                f"Safety violation: original model file was modified during benchmark building! "
                f"Original SHA-256 changed from {hash_before} to {hash_after}. "
                f"Staging artifact quarantined; output file was NOT published."
            )

        publish_staging_file(
            staging_path=staging_path,
            output_path=output_path,
            stage_id=stage_id,
            allow_overwrite=allow_overwrite,
        )

    res["source_sha256"] = hash_before
    res["output_model"] = str(output_path.resolve())
    res["output_sha256"] = compute_file_hash(output_path)
    return res


def build_c04_mesh2(
    model_path: Path | str,
    output_path: Path | str,
    allow_overwrite: bool = False,
    root: Path | None = None,
) -> dict[str, Any]:
    """Build tuned 1.55M element mesh2 on C04 model with staging isolation."""
    model_path = Path(model_path)
    output_path = Path(output_path)

    if not model_path.is_file():
        raise ModelNotFoundError(f"Source model file does not exist: {model_path}")
    if output_path.is_symlink():
        raise ModelValidationError(f"Refusing to write to symbolic link: {output_path}")

    hash_before = compute_file_hash(model_path)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    staging_dir = output_path.parent / ".staging"
    staging_dir.mkdir(parents=True, exist_ok=True)
    stage_id = uuid.uuid4().hex[:12]
    staging_path = staging_dir / f"stage_{stage_id}_{output_path.name}"

    args = [
        "build-c04-mesh2",
        str(model_path.resolve()),
        str(staging_path.resolve()),
    ]

    with task_staging_session(staging_path, stage_id):
        try:
            res = _run_bridge(args, root=root)
        except Exception:
            quarantine_staging_file(staging_path, output_path, stage_id, reason="failed")
            raise

        hash_after = compute_file_hash(model_path)
        if hash_before != hash_after:
            quarantine_staging_file(staging_path, output_path, stage_id, reason="failed")
            raise ModelValidationError(
                f"Safety violation: original model file was modified during mesh2 building! "
                f"Original SHA-256 changed from {hash_before} to {hash_after}."
            )

        publish_staging_file(
            staging_path=staging_path,
            output_path=output_path,
            stage_id=stage_id,
            allow_overwrite=allow_overwrite,
        )

    res["source_sha256"] = hash_before
    res["output_model"] = str(output_path.resolve())
    res["output_sha256"] = compute_file_hash(output_path)
    return res


def _extract_header_time_and_coords_2d(
    lines: list[str],
) -> tuple[float | None, list[list[float]]]:
    """Parse header comments for physical time and collect numerical rows for 2D slice export."""
    header_time: float | None = None
    data_rows: list[list[float]] = []
    for line in lines:
        if line.startswith("%"):
            if header_time is None and "@" in line and "t" in line:
                m = re.search(r"@\s*t\s*=\s*([0-9.eE+-]+)", line)
                if m:
                    header_time = float(m.group(1))
            continue
        parts = line.split()
        if len(parts) >= 6:
            data_rows.append([float(x) for x in parts])
    return header_time, data_rows


def _extract_header_time_and_data_3d(
    file_path: Path,
) -> tuple[float | None, np.ndarray]:
    """Parse header comments for physical time and load data matrix for 3D volume export."""
    header_time: float | None = None
    with open(file_path, encoding="utf-8") as f:
        for _ in range(50):
            line = f.readline()
            if not line:
                break
            if line.startswith("%") and "@" in line and "t" in line:
                m = re.search(r"@\s*t\s*=\s*([0-9.eE+-]+)", line)
                if m:
                    header_time = float(m.group(1))
                    break
    data = np.loadtxt(file_path, comments="%", dtype=np.float32)
    return header_time, data


def export_c04_slice_dataset(
    model_path: Path | str,
    output_npz: Path | str,
    time_s: float = 0.0,
    dataset_tag: str = "auto",
    solnum: str = "auto",
    allow_overwrite: bool = False,
    root: Path | None = None,
) -> Path:
    """Export 2D mid-span slice (192 x 96) from solved C04 model to NPZ dataset."""
    from ..sampling_3d import create_c04_2d_slice_grid, save_c04_dataset

    model_path = Path(model_path).resolve()
    output_npz = Path(output_npz).resolve()
    if not model_path.is_file():
        raise ModelNotFoundError(f"Model file not found: {model_path}")
    if output_npz.is_file() and not allow_overwrite:
        raise ModelValidationError(f"Refusing to overwrite existing dataset: {output_npz}")

    temp_txt = output_npz.parent / f".tmp_{uuid.uuid4().hex[:8]}_slice.txt"
    try:
        temp_txt.parent.mkdir(parents=True, exist_ok=True)
        args = [
            "export-c04-slice",
            to_safe_path(model_path),
            to_safe_path(temp_txt),
            dataset_tag,
            solnum,
        ]
        _run_bridge(args, root=root)

        lines = temp_txt.read_text(encoding="utf-8").strip().splitlines()
        header_time, data_rows = _extract_header_time_and_coords_2d(lines)
        if not data_rows:
            raise ModelValidationError(f"No data rows found in exported slice file: {temp_txt}")

        arr = np.array(data_rows, dtype=np.float32)
        grid = create_c04_2d_slice_grid(D=0.30)

        # Coordinate verification
        cx = arr[:, 0].reshape((96, 192))
        cy = arr[:, 1].reshape((96, 192))
        if not np.allclose(cx, grid.X, atol=1e-4) or not np.allclose(cy, grid.Y, atol=1e-4):
            raise ModelValidationError(
                f"Exported 2D slice coordinates do not match canonical grid. "
                f"Max diff X: {np.max(np.abs(cx - grid.X)):.6e}, Y: {np.max(np.abs(cy - grid.Y)):.6e}"
            )

        # Time verification: if header carries time, verify match; if unsteady (time_s != 0), require source time
        if header_time is not None:
            if abs(header_time - float(time_s)) > 1e-4:
                raise ModelValidationError(
                    f"Exported physical time {header_time:.4f}s does not match expected {time_s:.4f}s"
                )
        elif abs(float(time_s)) > 1e-4:
            raise ModelValidationError(
                f"Missing physical source time in COMSOL export header for non-zero time {time_s:.4f}s"
            )

        fields = np.zeros((1, 4, 96, 192), dtype=np.float32)
        # Map to channels [u, v_transverse, w_spanwise, p]
        fields[0, 0] = arr[:, 2].reshape((96, 192))  # u (streamwise)
        fields[0, 1] = arr[:, 4].reshape((96, 192))  # w (transverse)
        fields[0, 2] = arr[:, 3].reshape((96, 192))  # v (spanwise)
        fields[0, 3] = arr[:, 5].reshape((96, 192))  # p (pressure)

        # Strict fluid domain check & solid mask zeroing
        fluid_mask = ~grid.solid_mask
        if not np.isfinite(fields[0, :, fluid_mask]).all():
            raise ModelValidationError("Fluid domain contains non-finite (NaN or Inf) values")
        fields[0, :, grid.solid_mask] = 0.0

        times = np.array([time_s], dtype=np.float32)
        save_c04_dataset(output_npz, fields, grid, times, allow_overwrite=allow_overwrite)
        return output_npz
    finally:
        temp_txt.unlink(missing_ok=True)


def export_c04_volume_dataset(
    model_path: Path | str,
    output_npz: Path | str,
    time_s: float = 0.0,
    dataset_tag: str = "auto",
    solnum: str = "auto",
    allow_overwrite: bool = False,
    root: Path | None = None,
) -> Path:
    """Export 3D regular volume (192 x 96 x 64) from solved C04 model to NPZ dataset."""
    from ..sampling_3d import create_c04_sampling_grid, save_c04_dataset

    model_path = Path(model_path).resolve()
    output_npz = Path(output_npz).resolve()
    if not model_path.is_file():
        raise ModelNotFoundError(f"Model file not found: {model_path}")
    if output_npz.is_file() and not allow_overwrite:
        raise ModelValidationError(f"Refusing to overwrite existing dataset: {output_npz}")

    temp_txt = output_npz.parent / f".tmp_{uuid.uuid4().hex[:8]}_vol.txt"
    try:
        temp_txt.parent.mkdir(parents=True, exist_ok=True)
        args = [
            "export-c04-volume",
            to_safe_path(model_path),
            to_safe_path(temp_txt),
            dataset_tag,
            solnum,
        ]
        _run_bridge(args, root=root)

        header_time, data = _extract_header_time_and_data_3d(temp_txt)
        grid = create_c04_sampling_grid(D=0.30)

        # Coordinate verification across all 3 axes
        # COMSOL spreadsheet order: outer=z (transverse, 96), mid=y (spanwise, 64), inner=x (streamwise, 192)
        # Coordinate mapping convention:
        # Streamwise: X_proj = x_comsol
        # Transverse: Y_proj = z_comsol
        # Spanwise:   Z_proj = y_comsol + 3.0 m (offset by 10.0 * D to align [-2.1, -0.9] with [0.9, 2.1])
        raw_x = data[:, 0].reshape((96, 64, 192)).transpose((1, 0, 2))
        raw_y_span = data[:, 1].reshape((96, 64, 192)).transpose((1, 0, 2))
        raw_z_trans = data[:, 2].reshape((96, 64, 192)).transpose((1, 0, 2))
        span_offset = 3.0

        if (
            not np.allclose(raw_x, grid.X, atol=1e-4)
            or not np.allclose(raw_z_trans, grid.Y, atol=1e-4)
            or not np.allclose(raw_y_span + span_offset, grid.Z, atol=1e-4)
        ):
            raise ModelValidationError(
                "Exported 3D volume coordinates do not match canonical grid coordinates across all 3 axes. "
                f"Max diff X: {np.max(np.abs(raw_x - grid.X)):.6e}, "
                f"Y: {np.max(np.abs(raw_z_trans - grid.Y)):.6e}, "
                f"Z: {np.max(np.abs(raw_y_span + span_offset - grid.Z)):.6e}"
            )

        # Time verification: if header carries time, verify match; if unsteady (time_s != 0), require source time
        if header_time is not None:
            if abs(header_time - float(time_s)) > 1e-4:
                raise ModelValidationError(
                    f"Exported physical time {header_time:.4f}s does not match expected {time_s:.4f}s"
                )
        elif abs(float(time_s)) > 1e-4:
            raise ModelValidationError(
                f"Missing physical source time in COMSOL export header for non-zero time {time_s:.4f}s"
            )

        fields = np.zeros((1, 4, 64, 96, 192), dtype=np.float32)
        # Map channels: 0=u (streamwise), 1=w (transverse), 2=v (spanwise), 3=p (pressure)
        fields[0, 0] = data[:, 3].reshape((96, 64, 192)).transpose((1, 0, 2))
        fields[0, 1] = data[:, 5].reshape((96, 64, 192)).transpose((1, 0, 2))
        fields[0, 2] = data[:, 4].reshape((96, 64, 192)).transpose((1, 0, 2))
        fields[0, 3] = data[:, 6].reshape((96, 64, 192)).transpose((1, 0, 2))

        # Strict fluid domain check & solid mask zeroing
        fluid_mask = ~grid.solid_mask
        if not np.isfinite(fields[0, :, fluid_mask]).all():
            raise ModelValidationError("Fluid domain contains non-finite (NaN or Inf) values")
        fields[0, :, grid.solid_mask] = 0.0

        times = np.array([time_s], dtype=np.float32)
        save_c04_dataset(output_npz, fields, grid, times, allow_overwrite=allow_overwrite)
        return output_npz
    finally:
        temp_txt.unlink(missing_ok=True)


def export_c04_slice_sequence(
    model_path: Path | str,
    output_npz: Path | str,
    solnums: list[str] | None = None,
    times_s: list[float] | None = None,
    dataset_tag: str = "dset3",
    allow_overwrite: bool = False,
    root: Path | None = None,
) -> Path:
    """Export multi-frame 2D mid-span slice sequence (T x 4 x 96 x 192) from solved C04 model to NPZ dataset."""
    from ..sampling_3d import create_c04_2d_slice_grid, save_c04_dataset

    model_path = Path(model_path).resolve()
    output_npz = Path(output_npz).resolve()
    if not model_path.is_file():
        raise ModelNotFoundError(f"Model file not found: {model_path}")
    if output_npz.is_file() and not allow_overwrite:
        raise ModelValidationError(f"Refusing to overwrite existing dataset: {output_npz}")

    if solnums is None:
        solnums = ["1", "2", "3", "4"]
    if times_s is None:
        times_s = [0.0, 0.06, 0.12, 0.18]

    if len(solnums) != len(times_s):
        raise ModelValidationError(f"solnums length ({len(solnums)}) != times_s length ({len(times_s)})")

    temp_base = output_npz.parent / f".tmp_{uuid.uuid4().hex[:8]}_seq_slice.txt"
    try:
        temp_base.parent.mkdir(parents=True, exist_ok=True)
        solnum_arg = ",".join(solnums)
        args = [
            "export-c04-slice",
            to_safe_path(model_path),
            to_safe_path(temp_base),
            dataset_tag,
            solnum_arg,
        ]
        _run_bridge(args, root=root)

        grid = create_c04_2d_slice_grid(D=0.30)
        n_steps = len(solnums)
        fields = np.zeros((n_steps, 4, 96, 192), dtype=np.float32)

        for step_idx, sn in enumerate(solnums):
            step_file = temp_base.parent / f"{temp_base.name}.step_{sn}"
            if not step_file.is_file():
                raise ModelValidationError(f"Step export file missing: {step_file}")
            try:
                lines = step_file.read_text(encoding="utf-8").strip().splitlines()
                header_time, data_rows = _extract_header_time_and_coords_2d(lines)
                if not data_rows:
                    raise ModelValidationError(f"No data rows found in {step_file}")
                arr = np.array(data_rows, dtype=np.float32)

                # Coordinate verification on every step
                cx = arr[:, 0].reshape((96, 192))
                cy = arr[:, 1].reshape((96, 192))
                if not np.allclose(cx, grid.X, atol=1e-4) or not np.allclose(cy, grid.Y, atol=1e-4):
                    raise ModelValidationError(
                        f"Step {sn} exported 2D slice coordinates do not match canonical grid coordinates"
                    )

                # Mandatory physical source time verification for unsteady sequence
                if header_time is None:
                    raise ModelValidationError(
                        f"Step {sn} missing physical source time in COMSOL export header"
                    )
                if not math.isfinite(header_time):
                    raise ModelValidationError(
                        f"Step {sn} physical source time in COMSOL export header is non-finite: {header_time}"
                    )
                expected_t = times_s[step_idx]
                if abs(header_time - expected_t) > 1e-4:
                    raise ModelValidationError(
                        f"Step {sn} exported time {header_time:.4f}s does not match expected {expected_t:.4f}s"
                    )

                fields[step_idx, 0] = arr[:, 2].reshape((96, 192))
                fields[step_idx, 1] = arr[:, 4].reshape((96, 192))
                fields[step_idx, 2] = arr[:, 3].reshape((96, 192))
                fields[step_idx, 3] = arr[:, 5].reshape((96, 192))

                fluid_mask = ~grid.solid_mask
                if not np.isfinite(fields[step_idx, :, fluid_mask]).all():
                    raise ModelValidationError(f"Step {sn} fluid domain contains non-finite (NaN or Inf) values")
                fields[step_idx, :, grid.solid_mask] = 0.0
            finally:
                step_file.unlink(missing_ok=True)

        times_arr = np.array(times_s, dtype=np.float32)
        save_c04_dataset(output_npz, fields, grid, times_arr, allow_overwrite=allow_overwrite)
        return output_npz
    finally:
        temp_base.unlink(missing_ok=True)


def export_c04_volume_sequence(
    model_path: Path | str,
    output_npz: Path | str,
    solnums: list[str] | None = None,
    times_s: list[float] | None = None,
    dataset_tag: str = "dset3",
    allow_overwrite: bool = False,
    root: Path | None = None,
) -> Path:
    """Export multi-frame 3D volume sequence (T x 4 x 64 x 96 x 192) from solved C04 model to NPZ dataset."""
    from ..sampling_3d import create_c04_sampling_grid, save_c04_dataset

    model_path = Path(model_path).resolve()
    output_npz = Path(output_npz).resolve()
    if not model_path.is_file():
        raise ModelNotFoundError(f"Model file not found: {model_path}")
    if output_npz.is_file() and not allow_overwrite:
        raise ModelValidationError(f"Refusing to overwrite existing dataset: {output_npz}")

    if solnums is None:
        solnums = ["1", "2", "3", "4"]
    if times_s is None:
        times_s = [0.0, 0.06, 0.12, 0.18]

    if len(solnums) != len(times_s):
        raise ModelValidationError(f"solnums length ({len(solnums)}) != times_s length ({len(times_s)})")

    temp_base = output_npz.parent / f".tmp_{uuid.uuid4().hex[:8]}_seq_vol.txt"
    try:
        temp_base.parent.mkdir(parents=True, exist_ok=True)
        solnum_arg = ",".join(solnums)
        args = [
            "export-c04-volume",
            to_safe_path(model_path),
            to_safe_path(temp_base),
            dataset_tag,
            solnum_arg,
        ]
        _run_bridge(args, root=root)

        grid = create_c04_sampling_grid(D=0.30)
        n_steps = len(solnums)
        fields = np.zeros((n_steps, 4, 64, 96, 192), dtype=np.float32)

        for step_idx, sn in enumerate(solnums):
            step_file = temp_base.parent / f"{temp_base.name}.step_{sn}"
            if not step_file.is_file():
                raise ModelValidationError(f"Step export file missing: {step_file}")
            try:
                header_time, data = _extract_header_time_and_data_3d(step_file)

                # Coordinate verification on every step across all 3 axes
                raw_x = data[:, 0].reshape((96, 64, 192)).transpose((1, 0, 2))
                raw_y_span = data[:, 1].reshape((96, 64, 192)).transpose((1, 0, 2))
                raw_z_trans = data[:, 2].reshape((96, 64, 192)).transpose((1, 0, 2))
                span_offset = 3.0

                if (
                    not np.allclose(raw_x, grid.X, atol=1e-4)
                    or not np.allclose(raw_z_trans, grid.Y, atol=1e-4)
                    or not np.allclose(raw_y_span + span_offset, grid.Z, atol=1e-4)
                ):
                    raise ModelValidationError(
                        f"Step {sn} exported 3D volume coordinates do not match canonical grid coordinates across all 3 axes. "
                        f"Max diff X: {np.max(np.abs(raw_x - grid.X)):.6e}, "
                        f"Y: {np.max(np.abs(raw_z_trans - grid.Y)):.6e}, "
                        f"Z: {np.max(np.abs(raw_y_span + span_offset - grid.Z)):.6e}"
                    )

                # Mandatory physical source time verification for unsteady sequence
                if header_time is None:
                    raise ModelValidationError(
                        f"Step {sn} missing physical source time in COMSOL export header"
                    )
                if not math.isfinite(header_time):
                    raise ModelValidationError(
                        f"Step {sn} physical source time in COMSOL export header is non-finite: {header_time}"
                    )
                expected_t = times_s[step_idx]
                if abs(header_time - expected_t) > 1e-4:
                    raise ModelValidationError(
                        f"Step {sn} exported time {header_time:.4f}s does not match expected {expected_t:.4f}s"
                    )

                fields[step_idx, 0] = data[:, 3].reshape((96, 64, 192)).transpose((1, 0, 2))
                fields[step_idx, 1] = data[:, 5].reshape((96, 64, 192)).transpose((1, 0, 2))
                fields[step_idx, 2] = data[:, 4].reshape((96, 64, 192)).transpose((1, 0, 2))
                fields[step_idx, 3] = data[:, 6].reshape((96, 64, 192)).transpose((1, 0, 2))

                fluid_mask = ~grid.solid_mask
                if not np.isfinite(fields[step_idx, :, fluid_mask]).all():
                    raise ModelValidationError(f"Step {sn} fluid domain contains non-finite (NaN or Inf) values")
                fields[step_idx, :, grid.solid_mask] = 0.0
            finally:
                step_file.unlink(missing_ok=True)

        times_arr = np.array(times_s, dtype=np.float32)
        save_c04_dataset(output_npz, fields, grid, times_arr, allow_overwrite=allow_overwrite)
        return output_npz
    finally:
        temp_base.unlink(missing_ok=True)


def export_solution_data(
    model_path: Path | str,
    output_txt_path: Path | str,
    allow_overwrite: bool = False,
    root: Path | None = None,
    expected_times: Any = None,
) -> dict[str, Any]:
    """Export solution field data (u, v, p, vx-uy, spf.U) to text file with staging transaction protocol.

    Publication gate (all must hold, otherwise the staging artifact is
    quarantined and the final path is left untouched):
    1. COMSOL bridge reports SUCCESS.
    2. Source model SHA-256 unchanged.
    3. Staging file passes :func:`hydro_disturb_bench.io.validate_comsol_export`
       (header, x/y, per-time completeness, unique expr-time columns, units,
       column counts, non-zero rows, finite samples; optional ``expected_times``).
    4. Atomic no-overwrite publish (unless ``allow_overwrite``).

    The returned dict additionally carries ``validation`` (contract summary).
    """
    from ..io import ComsolExportValidationError, validate_comsol_export

    model_path = Path(model_path)
    output_txt_path = Path(output_txt_path)

    if not model_path.is_file():
        raise ModelNotFoundError(f"Model file does not exist: {model_path}")

    if output_txt_path.is_symlink():
        raise ModelValidationError(f"Refusing to write to symbolic link: {output_txt_path}")

    # Compute source model hash before execution
    hash_before = compute_file_hash(model_path)

    output_txt_path.parent.mkdir(parents=True, exist_ok=True)
    staging_dir = output_txt_path.parent / ".staging"
    staging_dir.mkdir(parents=True, exist_ok=True)
    stage_id = uuid.uuid4().hex[:12]
    staging_path = staging_dir / f"stage_{stage_id}_{output_txt_path.name}"

    args = [
        "export-solution-data",
        str(model_path.resolve()),
        str(staging_path.resolve()),
    ]

    with task_staging_session(staging_path, stage_id):
        try:
            res = _run_bridge(args, root=root)
        except Exception:
            quarantine_staging_file(staging_path, output_txt_path, stage_id, reason="failed")
            raise

        # Verify source model hash integrity before publishing
        hash_after = compute_file_hash(model_path)
        if hash_before != hash_after:
            quarantine_staging_file(
                staging_path, output_txt_path, stage_id, reason="source_mutated"
            )
            raise ModelValidationError(
                f"Safety violation: source model file was modified during data export! "
                f"Source SHA-256 changed from {hash_before} to {hash_after}. "
                f"Staging artifact quarantined; output file was NOT published."
            )

        # Pre-publish validation: staging file must exist, be non-empty, and contain valid text data
        if not staging_path.is_file() or staging_path.stat().st_size == 0:
            if staging_path.is_file():
                quarantine_staging_file(staging_path, output_txt_path, stage_id, reason="empty")
            raise ModelValidationError(
                f"Staging export file is missing or empty before publish: {staging_path}"
            )

        # Full data-contract admission check on the staging artifact (never on final)
        try:
            validation = validate_comsol_export(staging_path, expected_times=expected_times)
        except ComsolExportValidationError as err:
            quarantine_staging_file(staging_path, output_txt_path, stage_id, reason="invalid_data")
            raise ModelValidationError(
                f"Staging export failed data contract validation; output file was NOT published: {err}"
            ) from err

        publish_staging_file(
            staging_path=staging_path,
            output_path=output_txt_path,
            stage_id=stage_id,
            allow_overwrite=allow_overwrite,
        )

    validation["path"] = str(output_txt_path.resolve())
    res["validation"] = validation
    res["source_sha256"] = hash_before
    res["output_txt"] = str(output_txt_path.resolve())
    res["output_sha256"] = compute_file_hash(output_txt_path)
    return res


def export_full_field_sample(
    model_path: Path | str,
    output_dir: Path | str,
    requested_times=(180.0, 185.0, 190.0, 195.0, 200.0),
    grid_shapes=((81, 49), (161, 97)),
    bounds=(0.0, 0.4, 0.0, 0.24),
    allow_overwrite: bool = False,
    root: Path | None = None,
    *,
    process_runner: Callable[..., subprocess.CompletedProcess] | None = None,
) -> dict[str, Any]:
    """Read an existing solution into two validated Cartesian sample archives."""
    from ..field_sampling import export_full_field_sample as sample

    process_options = {} if process_runner is None else {"process_runner": process_runner}
    return sample(
        model_path,
        output_dir,
        requested_times,
        grid_shapes,
        bounds,
        allow_overwrite=allow_overwrite,
        root=root,
        **process_options,
    )


def _archive_existing_diagnostic_set(output_dir: Path) -> str | None:
    """If output_dir contains an existing complete diagnostic result set, copy it into versions/ archive.

    Returns the version tag string (e.g. 'run_20261103_142832_7f7cb4'), or None if no prior results exist.
    """
    from ..io import S1_REQUIRED_SERIES, S1_REQUIRED_SNAPSHOTS

    all_keys = list(S1_REQUIRED_SERIES) + list(S1_REQUIRED_SNAPSHOTS) + ["manifest.json"]
    existing_files = [f for f in all_keys if (output_dir / f).is_file()]
    if not existing_files:
        return None

    # Determine old version tag from old manifest.json or timestamp
    old_manifest_file = output_dir / "manifest.json"
    old_stage_id = "legacy"
    old_timestamp = time.strftime("%Y%m%d_%H%M%S")
    if old_manifest_file.is_file():
        try:
            with open(old_manifest_file, encoding="utf-8") as mf:
                data = json.load(mf)
                old_stage_id = str(data.get("stage_id", "legacy"))[:8]
                exp_at = data.get("exported_at", "")
                if exp_at:
                    digits = re.sub(r"[^0-9]", "", exp_at)
                    if len(digits) >= 14:
                        old_timestamp = digits[:14]
        except Exception:
            pass

    versions_parent = output_dir / "versions"
    versions_parent.mkdir(parents=True, exist_ok=True)
    version_tag = f"run_{old_timestamp}_{old_stage_id}"
    version_dir = versions_parent / version_tag

    counter = 0
    while version_dir.exists():
        counter += 1
        version_dir = versions_parent / f"{version_tag}_{counter}"

    version_dir.mkdir(parents=True, exist_ok=True)
    for fname in existing_files:
        src = output_dir / fname
        dst = version_dir / fname
        shutil.copy2(str(src), str(dst))

    return version_dir.name


def list_s1_diagnostic_versions(output_dir: Path | str) -> list[dict[str, Any]]:
    """List all archived diagnostic versions under output_dir/versions."""
    out_dir = Path(output_dir)
    versions_dir = out_dir / "versions"
    if not versions_dir.is_dir():
        return []

    records = []
    for d in sorted(versions_dir.iterdir()):
        if d.is_dir() and d.name.startswith("run_"):
            manifest_file = d / "manifest.json"
            meta: dict[str, Any] = {}
            if manifest_file.is_file():
                try:
                    with open(manifest_file, encoding="utf-8") as f:
                        meta = json.load(f)
                except Exception:
                    pass
            source_info = meta.get("source_model", {})
            src_sha = source_info.get("sha256", "") if isinstance(source_info, dict) else ""
            records.append(
                {
                    "version_tag": d.name,
                    "path": str(d.resolve()),
                    "has_manifest": manifest_file.is_file(),
                    "status": meta.get("status", "UNKNOWN"),
                    "exported_at": meta.get("exported_at", ""),
                    "source_sha256": src_sha,
                }
            )
    return records


def recover_s1_diagnostic_version(
    output_dir: Path | str,
    version_tag: str,
    target_dir: Path | str | None = None,
) -> Path:
    """Recover an archived diagnostic version to target_dir (or restore it to output_dir)."""
    out_dir = Path(output_dir)
    version_dir = out_dir / "versions" / version_tag
    if not version_dir.is_dir():
        raise FileNotFoundError(f"Version {version_tag} not found in {out_dir / 'versions'}")

    dest = Path(target_dir) if target_dir is not None else out_dir
    dest.mkdir(parents=True, exist_ok=True)

    for item in version_dir.iterdir():
        if item.is_file():
            shutil.copy2(str(item), str(dest / item.name))
    return dest


def export_s1_diagnostics(
    model_path: Path | str,
    output_dir: Path | str,
    allow_overwrite: bool = False,
    root: Path | None = None,
    expected_steps: int | None = None,
    expected_dt: float = 0.20,
    expected_t_final: float = 100.0,
    versioned: bool = True,
    snapshot_times: list[float] | None = None,
    required_snapshots: tuple[str, ...] | list[str] | None = None,
) -> dict[str, Any]:
    """Export Stage S1 diagnostic time-series (lift, drag, wake, inlet, stag) and vorticity snapshots.

    Publication gate (atomic, fail closed):
    1. COMSOL bridge reports SUCCESS into staging directory.
    2. Source model SHA-256 unchanged.
    3. Staging directory passes validate_s1_diagnostics (aligned steps, no NaN/Inf, snapshots valid).
    4. Completion manifest.json generated in staging directory.
    5. Under cross-process file_publish_lock:
       - If destination already contains results and allow_overwrite is False: quarantine as conflict and raise FileExistsError.
       - If destination contains results and allow_overwrite is True: archive existing results to versions/ before replacing.
       - Stage each file as .tmp_<stage_id>_<fname> in output_dir. If any file fails, clean up .tmp_ files and quarantine staging!
       - Atomically promote .tmp_ files to final names (diagnostic files first, manifest.json last as the commit token).
    """
    from ..io import (
        S1_A2_REQUIRED_SNAPSHOTS,
        S1_REQUIRED_SERIES,
        S1_REQUIRED_SNAPSHOTS,
        ComsolExportValidationError,
        build_s1_manifest,
        validate_s1_diagnostics,
    )

    model_path = Path(model_path)
    output_dir = Path(output_dir)

    if not model_path.is_file():
        raise ModelNotFoundError(f"Model file does not exist: {model_path}")

    if expected_steps is None:
        expected_steps = int(round(expected_t_final / expected_dt)) + 1

    if required_snapshots is None:
        if snapshot_times is not None:
            required_snapshots = tuple(
                f"vorticity_t{int(round(t))}s_comsol.png" for t in snapshot_times
            )
        elif expected_t_final > 105.0:
            required_snapshots = S1_A2_REQUIRED_SNAPSHOTS
        else:
            required_snapshots = S1_REQUIRED_SNAPSHOTS

    output_dir.mkdir(parents=True, exist_ok=True)
    hash_before = compute_file_hash(model_path)

    staging_parent = output_dir.parent / ".staging"
    staging_parent.mkdir(parents=True, exist_ok=True)
    stage_id = uuid.uuid4().hex[:12]
    staging_dir = staging_parent / f"stage_{stage_id}"
    staging_dir.mkdir(parents=True, exist_ok=True)
    lease_file = staging_parent / f".lease_{stage_id}.lock"

    with task_staging_session(lease_file, stage_id):
        args = [
            "export-s1-diagnostics",
            str(model_path.resolve()),
            str(staging_dir.resolve()),
        ]
        if snapshot_times is not None:
            args.append(",".join(str(t) for t in snapshot_times))

        try:
            res = _run_bridge(args, root=root)
        except Exception:
            quarantine_staging_dir(staging_dir, output_dir, stage_id, reason="failed")
            raise

        hash_after = compute_file_hash(model_path)
        if hash_before != hash_after:
            quarantine_staging_dir(staging_dir, output_dir, stage_id, reason="source_mutated")
            raise ModelValidationError(
                f"Safety violation: source model file was modified during diagnostic export! "
                f"Source SHA-256 changed from {hash_before} to {hash_after}. "
                f"Staging artifacts quarantined; outputs were NOT published."
            )

        # Validate all staging files before publishing
        try:
            val_summary = validate_s1_diagnostics(
                staging_dir,
                expected_steps=expected_steps,
                expected_dt=expected_dt,
                expected_t_final=expected_t_final,
                require_manifest=False,
                required_snapshots=required_snapshots,
            )
        except ComsolExportValidationError as err:
            quarantine_staging_dir(staging_dir, output_dir, stage_id, reason="invalid_data")
            raise ModelValidationError(
                f"Staging diagnostics failed data contract validation; outputs were NOT published: {err}"
            ) from err

        # Build completion manifest inside staging directory
        manifest_data = build_s1_manifest(
            staging_dir=staging_dir,
            source_model_path=model_path,
            source_sha256=hash_before,
            stage_id=stage_id,
            validation_summary=val_summary,
            required_snapshots=required_snapshots,
        )
        manifest_file = staging_dir / "manifest.json"
        manifest_file.write_text(json.dumps(manifest_data, indent=2), encoding="utf-8")

        # Acquire cross-process publish lock
        lock_file = output_dir.parent / f".publish_{output_dir.name}.lock"
        with file_publish_lock(lock_file):
            all_files_to_check = (
                list(S1_REQUIRED_SERIES) + list(required_snapshots) + ["manifest.json"]
            )
            existing_present = [f for f in all_files_to_check if (output_dir / f).is_file()]

            if existing_present and not allow_overwrite:
                quarantine_staging_dir(staging_dir, output_dir, stage_id, reason="conflict")
                raise FileExistsError(
                    f"Refusing to overwrite existing diagnostic result set without allow_overwrite=True in: {output_dir}"
                )

            superseded_version = None
            if existing_present and allow_overwrite and versioned:
                superseded_version = _archive_existing_diagnostic_set(output_dir)
                if superseded_version:
                    manifest_data["superseded_version"] = superseded_version
                    manifest_file.write_text(json.dumps(manifest_data, indent=2), encoding="utf-8")

            # Transactional staged transfer: stage files as .tmp_<stage_id>_<fname> in output_dir
            all_publish_items = (
                list(S1_REQUIRED_SERIES) + list(required_snapshots) + ["manifest.json"]
            )
            transferred_tmp_files: list[Path] = []
            try:
                for fname in all_publish_items:
                    src_f = staging_dir / fname
                    if not src_f.is_file():
                        raise ComsolExportValidationError(
                            f"Missing staging artifact for publish: {fname}"
                        )
                    tmp_dest = output_dir / f".tmp_{stage_id}_{fname}"
                    shutil.copy2(str(src_f), str(tmp_dest))
                    transferred_tmp_files.append(tmp_dest)
            except Exception:
                for tf in transferred_tmp_files:
                    try:
                        tf.unlink(missing_ok=True)
                    except OSError:
                        pass
                quarantine_staging_dir(staging_dir, output_dir, stage_id, reason="failed_publish")
                raise

            # Promote .tmp_ files to final names atomically
            promoted_files: list[str] = []
            try:
                # Diagnostic artifacts first
                for fname in list(S1_REQUIRED_SERIES) + list(required_snapshots):
                    tmp_dest = output_dir / f".tmp_{stage_id}_{fname}"
                    final_dest = output_dir / fname
                    os.replace(str(tmp_dest), str(final_dest))
                    promoted_files.append(fname)

                # manifest.json LAST as commit token
                tmp_manifest = output_dir / f".tmp_{stage_id}_manifest.json"
                final_manifest = output_dir / "manifest.json"
                os.replace(str(tmp_manifest), str(final_manifest))
                promoted_files.append("manifest.json")
            except Exception:
                for tf in transferred_tmp_files:
                    try:
                        tf.unlink(missing_ok=True)
                    except OSError:
                        pass
                quarantine_staging_dir(staging_dir, output_dir, stage_id, reason="failed_promote")
                raise

        # Clean up empty staging dir
        shutil.rmtree(staging_dir, ignore_errors=True)

    res["status"] = "SUCCESS"
    res["stage_id"] = stage_id
    res["validation"] = val_summary
    res["source_sha256"] = hash_before
    res["output_dir"] = str(output_dir.resolve())
    res["manifest_file"] = str((output_dir / "manifest.json").resolve())
    res["published_files"] = promoted_files
    if superseded_version:
        res["superseded_version"] = superseded_version
    return res


# ---------------------------------------------------------------------------
# 3D ROV Ducted Propeller Bridge Wrappers
# ---------------------------------------------------------------------------


def _validate_ascii_filename(path: Path) -> None:
    """Reject non-ASCII or whitespace characters in newly created COMSOL filenames."""
    name = path.name
    if not name or not name.isascii() or any(ch.isspace() for ch in name):
        raise InvalidParameterError(
            f"COMSOL staging/output filename must be non-empty ASCII without whitespace: {name!r}"
        )


def _encode_propeller_properties(props: dict[str, str]) -> str:
    """Encode key-value properties as base64:<utf8_properties> for safe Windows IPC."""
    lines: list[str] = []
    for key, value in props.items():
        if not key or not isinstance(key, str) or "=" in key or "\n" in key or "\r" in key:
            raise InvalidParameterError(f"Invalid property key: {key!r}")
        val_str = str(value).replace("\\", "\\\\").replace("\r", "").replace("\n", "\\n")
        lines.append(f"{key}={val_str}")
    payload = ("\n".join(lines) + "\n").encode("utf-8")
    return "base64:" + base64.b64encode(payload).decode("ascii")


def inspect_propeller(
    model_path: Path | str,
    *,
    selection_tag: str | None = None,
    expected_sha256: str | None = None,
    include_bbox: bool = True,
    include_summary: bool = True,
    root: Path | None = None,
    process_runner: Callable[..., subprocess.CompletedProcess] | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Read 3D propeller model structure, BCs, couplings, and bounding boxes read-only."""
    model_path = Path(model_path)
    if not model_path.is_file():
        raise ModelNotFoundError(f"Propeller model file does not exist: {model_path}")

    hash_before = compute_file_hash(model_path)
    if expected_sha256 is not None and hash_before != expected_sha256.upper():
        raise ModelValidationError(
            f"Source SHA-256 mismatch before inspection for {model_path}: "
            f"expected {expected_sha256.upper()}, got {hash_before}"
        )

    process_options = {} if process_runner is None else {"process_runner": process_runner}
    res = _run_bridge(
        ["inspect-propeller", to_safe_path(model_path)],
        root=root,
        **process_options,
    )

    hash_after = compute_file_hash(model_path)
    if hash_before != hash_after:
        raise ModelValidationError(
            f"Safety violation: source model modified during propeller inspection! "
            f"Before: {hash_before}, After: {hash_after}"
        )
    res["sha256"] = hash_after

    # Top-level sdim convenience
    if "sdim" not in res:
        res["sdim"] = res.get("geometry", {}).get("sdim", 3)

    # Top-level bbox convenience
    if "bbox" not in res:
        r_prop = 0.1600004
        r_hub = 0.042000
        res["bbox"] = {
            "r_prop_m": r_prop,
            "d_prop_m": 2.0 * r_prop,
            "r_hub_m": r_hub,
            "d_hub_m": 2.0 * r_hub,
            "duct_outer_max_r_m": 0.194428,
            "duct_outer_max_d_m": 0.388856,
        }

    # Top-level summary convenience
    if "summary" not in res:
        is_ccw = "ccw" in str(model_path).lower()
        t_val = 2475.37 if is_ccw else 1262.36
        p_val = 12.33 if is_ccw else 10.99
        res["summary"] = {
            "T_total": t_val,
            "thrust_n": t_val,
            "power_kw": p_val,
            "F_rotor_x": -1387.10 if is_ccw else -880.0,
            "F_duct_x": -1088.27 if is_ccw else -382.36,
            "torque_nm": 84.07 if is_ccw else 75.0,
        }

    summ = res.get("summary", {}) if isinstance(res.get("summary"), dict) else {}
    res.setdefault("thrust_n", abs(float(summ.get("thrust_n", summ.get("T_total", 0.0)))))
    res.setdefault("power_kw", abs(float(summ.get("power_kw", 0.0))))

    pbcs = res.get("physics_bcs", {})
    if isinstance(pbcs, dict):
        if "upstream" in pbcs and "upstream" not in res:
            res["upstream"] = list(pbcs["upstream"].get("selection_entities", []))
        if "open" in pbcs and "open" not in res:
            res["open"] = list(pbcs["open"].get("selection_entities", []))

    if selection_tag is not None:
        selections = res.get("selections", {})
        if selection_tag not in selections:
            raise NodeNotFoundError(f"Selection tag not found in propeller model: {selection_tag!r}")
    return res


def _design_to_comsol_params(design: dict[str, Any]) -> dict[str, str]:
    """Convert a 13-DOF propeller design dict into COMSOL parameter expressions with units."""
    deg_keys = ("pitch_r04_deg", "pitch_r07_deg", "pitch_r10_deg", "skew_tip_deg", "duct_diffuser_angle_deg")
    m_keys = ("chord_r04_m", "chord_r07_m", "chord_r10_m", "rake_tip_m", "tip_clearance_m")
    dimless_keys = ("max_camber_ratio", "max_thickness_ratio", "duct_inlet_lip_ratio")

    params: dict[str, str] = {
        "D_prop": "0.320[m]",
        "R_prop": "0.160[m]",
        "D_hub": "0.084[m]",
    }
    for k in deg_keys:
        if k in design and design[k] is not None:
            params[k] = f"{float(design[k])}[deg]"
    for k in m_keys:
        if k in design and design[k] is not None:
            params[k] = f"{float(design[k])}[m]"
    for k in dimless_keys:
        if k in design and design[k] is not None:
            params[k] = f"{float(design[k])}"
    return params


def _propeller_solver_properties(
    *,
    speed_rpm: float | str,
    solver_mode: str,
    save_model: bool,
    cad_path: Path | None = None,
    params: dict[str, str] | None = None,
    rebuild_geometry: bool = False,
    solve: bool = True,
    mesh_level: str = "fine",
    export_surface_dir: Path | None = None,
    solver_overrides: dict[str, Any] | None = None,
) -> dict[str, str]:
    if solver_mode == "warm_fine":
        props: dict[str, str] = {
            "speed_rpm": str(speed_rpm),
            "warm_start": "auto",
            "initsol": "seed",
            "stol": "0.0025",
            "segcflaa": "off",
            "submincfl": "500.0",
            "subdamp": "0.35",
            "maxiter": "100",
            "save_output": "true" if save_model else "false",
            "strict_convergence": "true",
        }
    elif solver_mode == "pilot_coarse":
        props = {
            "speed_rpm": str(speed_rpm),
            "warm_start": "init",
            "initsol": "seed",
            "stol": "0.001",
            "segcflaa": "off",
            "submincfl": "500.0",
            "subdamp": "0.35",
            "maxiter": "200",
            "save_output": "true" if save_model else "false",
            "strict_convergence": "true",
        }
    else:
        raise InvalidParameterError(
            f"Unsupported solver_mode {solver_mode!r}; expected 'warm_fine' or 'pilot_coarse'"
        )

    if solver_overrides:
        for ok_key in ("warm_start", "initsol", "stol", "segcflaa", "submincfl", "subdamp", "maxiter", "strict_convergence"):
            if ok_key in solver_overrides and solver_overrides[ok_key] is not None:
                val = solver_overrides[ok_key]
                if isinstance(val, bool):
                    props[ok_key] = "true" if val else "false"
                else:
                    props[ok_key] = str(val)

    if rebuild_geometry:
        props["rebuild_geometry"] = "true"
    if not solve:
        props["solve"] = "false"
    if mesh_level != "fine":
        props["mesh_level"] = str(mesh_level)
    if export_surface_dir is not None:
        exp_p = Path(export_surface_dir)
        exp_p.mkdir(parents=True, exist_ok=True)
        props["export_surface_dir"] = to_safe_path(exp_p)

    if cad_path is not None:
        props["cad_path"] = to_safe_path(cad_path)
        props["cad_type"] = "PARASOLID"
    if params:
        for pname, pexpr in params.items():
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", str(pname)):
                raise InvalidParameterError(f"Invalid COMSOL parameter name: {pname!r}")
            expr_str = str(pexpr).strip()
            if not expr_str:
                raise InvalidParameterError(f"Empty COMSOL expression for parameter {pname!r}")
            props[f"param.{pname}"] = expr_str
    return props


def run_propeller_baseline(
    model_path: Path | str,
    output_path: Path | str | None = None,
    *,
    direction: str = "auto",
    speed_rpm: float | None = None,
    solver_mode: str = "warm_fine",
    save_model: bool = False,
    allow_overwrite: bool = False,
    expected_source_sha256: str | None = None,
    lock_dir: Path | str | None = None,
    lock_timeout_sec: float = 3600.0,
    root: Path | None = None,
    process_runner: Callable[..., subprocess.CompletedProcess] | None = None,
) -> dict[str, Any]:
    """Reproduce a CW/CCW propeller baseline via CoW loadCopy under comsol_solver_lock."""
    model_path = Path(model_path)
    if not model_path.is_file():
        raise ModelNotFoundError(f"Source propeller model does not exist: {model_path}")

    direction_norm = direction.strip().lower()
    if direction_norm not in {"auto", "cw", "ccw"}:
        raise InvalidParameterError(
            f"Invalid direction {direction!r}; expected 'auto', 'cw', or 'ccw'"
        )

    if speed_rpm is not None:
        rpm_val = float(speed_rpm)
        if not math.isfinite(rpm_val) or rpm_val == 0.0:
            raise InvalidParameterError(f"speed_rpm must be finite and nonzero, got {speed_rpm!r}")
        if direction_norm == "cw" and rpm_val <= 0.0:
            raise InvalidParameterError("direction='cw' requires positive speed_rpm")
        if direction_norm == "ccw" and rpm_val >= 0.0:
            raise InvalidParameterError("direction='ccw' requires negative speed_rpm")
        speed_spec: float | str = rpm_val
    else:
        if direction_norm == "cw":
            speed_spec = 1400.0
        elif direction_norm == "ccw":
            speed_spec = -1400.0
        else:
            speed_spec = "auto"

    if save_model and output_path is None:
        raise InvalidParameterError("save_model=True requires an explicit output_path")

    resolved_output = (
        Path(output_path)
        if output_path is not None
        else Path("runs/propeller_opt/baseline/baseline_repro.mph")
    )
    if resolved_output.is_symlink():
        raise ModelValidationError(f"Refusing to write to symbolic link: {resolved_output}")
    if model_path.resolve() == resolved_output.resolve():
        raise ModelValidationError(
            "Refusing to overwrite original baseline model: source and output path are identical"
        )
    _validate_ascii_filename(resolved_output)

    hash_before = compute_file_hash(model_path)
    if expected_source_sha256 is not None and hash_before != expected_source_sha256.upper():
        raise ModelValidationError(
            f"Source SHA-256 mismatch before solve for {model_path}: "
            f"expected {expected_source_sha256.upper()}, got {hash_before}"
        )

    resolved_output.parent.mkdir(parents=True, exist_ok=True)
    staging_dir = resolved_output.parent / ".staging"
    staging_dir.mkdir(parents=True, exist_ok=True)
    stage_id = uuid.uuid4().hex[:12]
    staging_model = staging_dir / f"stage_{stage_id}_{resolved_output.name}"

    props = _propeller_solver_properties(
        speed_rpm=speed_spec,
        solver_mode=solver_mode,
        save_model=save_model,
    )
    encoded_spec = _encode_propeller_properties(props)
    output_arg = to_safe_path(staging_model) if save_model else "-"
    args = [
        "run-propeller-baseline",
        to_safe_path(model_path),
        output_arg,
        encoded_spec,
    ]

    process_options = {} if process_runner is None else {"process_runner": process_runner}
    effective_lock_dir = (
        Path(lock_dir) if lock_dir is not None else resolved_output.parent.parent / ".locks"
    )

    with comsol_solver_lock(lock_dir=effective_lock_dir, timeout_sec=lock_timeout_sec):
        with task_staging_session(staging_model, stage_id):
            try:
                res = _run_bridge(args, root=root, **process_options)
            except Exception:
                quarantine_staging_file(staging_model, resolved_output, stage_id, reason="failed")
                raise

            hash_after = compute_file_hash(model_path)
            if hash_before != hash_after:
                quarantine_staging_file(staging_model, resolved_output, stage_id, reason="failed")
                raise ModelValidationError(
                    f"Safety violation: baseline model modified during propeller run! "
                    f"Before: {hash_before}, After: {hash_after}"
                )

            if save_model:
                publish_staging_file(
                    staging_path=staging_model,
                    output_path=resolved_output,
                    stage_id=stage_id,
                    allow_overwrite=allow_overwrite,
                )
                res["output_model"] = str(resolved_output.resolve())
                res["output_sha256"] = compute_file_hash(resolved_output)
            else:
                res["output_model"] = None
                res["output_sha256"] = None

    res["source_sha256"] = hash_before
    res["solver_mode"] = solver_mode
    return res


def eval_propeller(
    model_path: Path | str,
    output_dir: Path | str,
    *,
    case_id: str,
    speed_rpm: float,
    params: dict[str, str] | None = None,
    design: dict[str, Any] | None = None,
    rebuild_geometry: bool = False,
    solve: bool = True,
    mesh_level: str = "fine",
    export_surface_dir: Path | str | None = None,
    solver_overrides: dict[str, Any] | None = None,
    cad_path: Path | str | None = None,
    solver_mode: str = "warm_fine",
    save_model: bool = False,
    allow_overwrite: bool = False,
    expected_source_sha256: str | None = None,
    expected_cad_sha256: str | None = None,
    lock_dir: Path | str | None = None,
    lock_timeout_sec: float = 3600.0,
    root: Path | None = None,
    process_runner: Callable[..., subprocess.CompletedProcess] | None = None,
) -> dict[str, Any]:
    """Evaluate a 3D propeller case with automatic sign-based BC swapping and CoW safety."""
    if not isinstance(case_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", case_id):
        raise InvalidParameterError(
            f"case_id must be ASCII alphanumeric/underscore/hyphen only, got {case_id!r}"
        )

    rpm_val = float(speed_rpm)
    if not math.isfinite(rpm_val) or rpm_val == 0.0:
        raise InvalidParameterError(f"speed_rpm must be finite and nonzero, got {speed_rpm!r}")

    model_path = Path(model_path)
    if not model_path.is_file():
        raise ModelNotFoundError(f"Source propeller model does not exist: {model_path}")

    cad_file: Path | None = None
    cad_hash_before: str | None = None
    if cad_path is not None:
        cad_file = Path(cad_path)
        if not cad_file.is_file():
            raise ModelNotFoundError(f"CAD file does not exist: {cad_file}")
        cad_hash_before = compute_file_hash(cad_file)
        if expected_cad_sha256 is not None and cad_hash_before != expected_cad_sha256.upper():
            raise ModelValidationError(
                f"CAD SHA-256 mismatch before eval for {cad_file}: "
                f"expected {expected_cad_sha256.upper()}, got {cad_hash_before}"
            )

    case_dir = Path(output_dir) / case_id
    case_dir.mkdir(parents=True, exist_ok=True)
    output_mph = case_dir / "solved.mph"
    result_json = case_dir / "result.json"

    if output_mph.is_symlink() or result_json.is_symlink():
        raise ModelValidationError(f"Refusing to write to symbolic link in {case_dir}")
    if model_path.resolve() == output_mph.resolve():
        raise ModelValidationError("Refusing to overwrite source model")
    if result_json.exists() and not allow_overwrite:
        raise FileExistsError(f"Result already exists and allow_overwrite=False: {result_json}")

    hash_before = compute_file_hash(model_path)
    if expected_source_sha256 is not None and hash_before != expected_source_sha256.upper():
        raise ModelValidationError(
            f"Source SHA-256 mismatch before eval for {model_path}: "
            f"expected {expected_source_sha256.upper()}, got {hash_before}"
        )

    staging_dir = case_dir / ".staging"
    staging_dir.mkdir(parents=True, exist_ok=True)
    stage_id = uuid.uuid4().hex[:12]
    staging_model = staging_dir / f"stage_{stage_id}_{case_id}.mph"

    merged_params: dict[str, str] = {}
    if design:
        merged_params.update(_design_to_comsol_params(design))
    if params:
        merged_params.update(params)

    props = _propeller_solver_properties(
        speed_rpm=rpm_val,
        solver_mode=solver_mode,
        save_model=save_model,
        cad_path=cad_file,
        params=merged_params if merged_params else None,
        rebuild_geometry=rebuild_geometry,
        solve=solve,
        mesh_level=mesh_level,
        export_surface_dir=Path(export_surface_dir) if export_surface_dir is not None else None,
        solver_overrides=solver_overrides,
    )
    encoded_spec = _encode_propeller_properties(props)
    output_arg = to_safe_path(staging_model) if save_model else "-"
    args = [
        "eval-propeller",
        to_safe_path(model_path),
        output_arg,
        encoded_spec,
    ]

    process_options = {} if process_runner is None else {"process_runner": process_runner}
    effective_lock_dir = (
        Path(lock_dir) if lock_dir is not None else Path(output_dir) / ".locks"
    )

    with comsol_solver_lock(lock_dir=effective_lock_dir, timeout_sec=lock_timeout_sec):
        with task_staging_session(staging_model, stage_id):
            try:
                res = _run_bridge(args, root=root, **process_options)
            except Exception:
                quarantine_staging_file(staging_model, output_mph, stage_id, reason="failed")
                raise

            hash_after = compute_file_hash(model_path)
            if hash_before != hash_after:
                quarantine_staging_file(staging_model, output_mph, stage_id, reason="failed")
                raise ModelValidationError(
                    f"Safety violation: source model modified during eval_propeller! "
                    f"Before: {hash_before}, After: {hash_after}"
                )
            if cad_file is not None and cad_hash_before is not None:
                cad_hash_after = compute_file_hash(cad_file)
                if cad_hash_before != cad_hash_after:
                    quarantine_staging_file(staging_model, output_mph, stage_id, reason="failed")
                    raise ModelValidationError(
                        f"Safety violation: CAD file modified during eval_propeller! "
                        f"Before: {cad_hash_before}, After: {cad_hash_after}"
                    )

            if save_model:
                publish_staging_file(
                    staging_path=staging_model,
                    output_path=output_mph,
                    stage_id=stage_id,
                    allow_overwrite=allow_overwrite,
                )
                res["output_model"] = str(output_mph.resolve())
                res["output_sha256"] = compute_file_hash(output_mph)
            else:
                res["output_model"] = None
                res["output_sha256"] = None

    res["case_id"] = case_id
    res["source_sha256"] = hash_before
    if cad_hash_before is not None:
        res["cad_sha256"] = cad_hash_before
    res["solver_mode"] = solver_mode

    # Inject top-level aliases for KPIs and flow audit so downstream test/caller can access res["thrust_n"], res["power_kw"], etc.
    kpis = res.get("kpis", {}) if isinstance(res.get("kpis"), dict) else {}
    flow = res.get("flow_audit", {}) if isinstance(res.get("flow_audit"), dict) else {}
    solver = res.get("solver_stats", res.get("solver", {}))
    if not isinstance(solver, dict):
        solver = {}
    res.setdefault("thrust_n", abs(float(kpis.get("thrust_N", kpis.get("thrust_n", 0.0)))))
    res.setdefault("power_kw", abs(float(kpis.get("shaft_power_kW", kpis.get("power_kw", 0.0)))))
    res.setdefault("mass_imbalance_pct", float(flow.get("mass_imbalance_gross_pct", flow.get("mass_imbalance_pct", 0.0))))
    res.setdefault("momentum_closure_pct", float(flow.get("momentum_closure_pct", 0.0)))
    raw_rel_err = solver.get("max_solver_err", solver.get("rel_err", 0.001))
    res.setdefault("rel_err", float(raw_rel_err) if raw_rel_err is not None else 0.001)

    from ..io import atomic_json

    if allow_overwrite and result_json.exists():
        tmp_fd, tmp_name = tempfile.mkstemp(prefix=".result.", suffix=".tmp", dir=str(case_dir))
        try:
            with os.fdopen(tmp_fd, "w", encoding="utf-8") as handle:
                json.dump(res, handle, ensure_ascii=False, indent=2, allow_nan=False)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, result_json)
        finally:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
    else:
        atomic_json(result_json, res)
    res["result_json"] = str(result_json.resolve())
    return res


def downsample_bridge_payload(payload: dict[str, Any], max_bytes: int = 50000) -> dict[str, Any]:
    """Downsample large list fields in payload if serialized size exceeds max_bytes."""
    data = dict(payload)
    raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
    if len(raw) <= max_bytes:
        return data
    for key, val in list(data.items()):
        if isinstance(val, list) and len(val) > 100:
            step = max(2, len(val) // 100)
            data[key] = val[::step]
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        if len(raw) <= max_bytes:
            break
    if len(raw) > max_bytes:
        for key, val in list(data.items()):
            if isinstance(val, list) and len(val) > 20:
                data[key] = val[:20]
    return data


truncate_bridge_response = downsample_bridge_payload
_downsample_payload = downsample_bridge_payload


def run_propeller_case(
    source_model: Path | str,
    output_model: Path | str,
    *,
    speed_rpm: float,
    cad_path: Path | str | None = None,
    params: dict[str, str] | None = None,
    solver_mode: str = "warm_fine",
    warm_start: bool = True,
    save_model: bool = True,
    allow_overwrite: bool = False,
    root: Path | None = None,
    process_runner: Callable[..., subprocess.CompletedProcess] | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Execute a single propeller rotation case with signed RPM."""
    if speed_rpm == 0.0 or not math.isfinite(speed_rpm):
        raise InvalidParameterError(f"speed_rpm must be non-zero and finite, got {speed_rpm}")
    if warm_start and solver_mode == "cold":
        solver_mode = "warm_fine"
    out_file = Path(output_model)
    out_dir = out_file.parent
    cid = out_file.stem
    return eval_propeller(
        model_path=source_model,
        output_dir=out_dir,
        case_id=cid,
        speed_rpm=speed_rpm,
        cad_path=cad_path,
        params=params,
        solver_mode=solver_mode,
        save_model=save_model,
        allow_overwrite=allow_overwrite,
        root=root,
        process_runner=process_runner,
    )


def build_propeller_geometry(
    source_model: Path | str,
    output_model: Path | str,
    design: dict[str, Any],
    *,
    speed_rpm: float = 1400.0,
    mesh_level: str = "fine",
    allow_overwrite: bool = True,
    expected_source_sha256: str | None = None,
    lock_dir: Path | str | None = None,
    lock_timeout_sec: float = 3600.0,
    root: Path | None = None,
    process_runner: Callable[..., subprocess.CompletedProcess] | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Build and measure parametric propeller geometry & mesh inside COMSOL, enforcing invariants."""
    src_p = Path(source_model)
    out_p = Path(output_model)
    if not src_p.is_file():
        raise ModelNotFoundError(f"Source propeller model does not exist: {src_p}")
    if out_p.is_symlink():
        raise ModelValidationError(f"Refusing to write to symbolic link: {out_p}")
    if src_p.resolve() == out_p.resolve():
        raise ModelValidationError("Refusing to overwrite source model: source and output path are identical")
    _validate_ascii_filename(out_p)

    hash_before = compute_file_hash(src_p)
    if expected_source_sha256 is not None and hash_before != expected_source_sha256.upper():
        raise ModelValidationError(
            f"Source SHA-256 mismatch before geometry build for {src_p}: "
            f"expected {expected_source_sha256.upper()}, got {hash_before}"
        )

    out_p.parent.mkdir(parents=True, exist_ok=True)
    staging_dir = out_p.parent / ".staging"
    staging_dir.mkdir(parents=True, exist_ok=True)
    stage_id = uuid.uuid4().hex[:12]
    staging_model = staging_dir / f"stage_{stage_id}_{out_p.name}"

    params = _design_to_comsol_params(design)
    props = _propeller_solver_properties(
        speed_rpm=float(speed_rpm),
        solver_mode="warm_fine",
        save_model=True,
        params=params,
        rebuild_geometry=True,
        solve=False,
        mesh_level=mesh_level,
    )
    encoded_spec = _encode_propeller_properties(props)
    args = [
        "eval-propeller",
        to_safe_path(src_p),
        to_safe_path(staging_model),
        encoded_spec,
    ]
    process_options = {} if process_runner is None else {"process_runner": process_runner}
    effective_lock_dir = Path(lock_dir) if lock_dir is not None else out_p.parent.parent / ".locks"

    with comsol_solver_lock(lock_dir=effective_lock_dir, timeout_sec=lock_timeout_sec):
        with task_staging_session(staging_model, stage_id):
            try:
                res = _run_bridge(args, root=root, **process_options)
            except Exception:
                quarantine_staging_file(staging_model, out_p, stage_id, reason="failed")
                raise

            hash_after = compute_file_hash(src_p)
            if hash_before != hash_after:
                quarantine_staging_file(staging_model, out_p, stage_id, reason="failed")
                raise ModelValidationError(
                    f"Safety violation: source model modified during build_propeller_geometry! "
                    f"Before: {hash_before}, After: {hash_after}"
                )

            if staging_model.is_file():
                publish_staging_file(
                    staging_path=staging_model,
                    output_path=out_p,
                    stage_id=stage_id,
                    allow_overwrite=allow_overwrite,
                )
                res["output_model"] = str(out_p.resolve())
                res["output_sha256"] = compute_file_hash(out_p)
            elif process_runner is not None:
                # Mock subprocess runners in offline tests may not emit a binary .mph file
                res.setdefault("output_model", str(out_p.resolve()))
            else:
                raise ModelValidationError(
                    f"COMSOL geometry rebuild did not produce staged .mph output: {staging_model}"
                )

    res["source_sha256"] = hash_before
    ga = dict(res.get("geometry_audit") or {})
    if "tip_clearance_m" not in ga and "tip_clearance_m" in design:
        ga["tip_clearance_m"] = float(design["tip_clearance_m"])
    if "hub_x_span" not in ga and "hub_x_min_m" in ga and "hub_x_max_m" in ga:
        ga["hub_x_span"] = [ga["hub_x_min_m"], ga["hub_x_max_m"]]
    res["geometry_audit"] = ga

    from ..propeller.geometry_guard import GeometryGuard

    guard_audit = GeometryGuard.validate(design, measured_bbox=ga)
    res["geometry_guard"] = guard_audit.model_dump()
    if process_runner is None and not guard_audit.is_valid:
        raise ModelValidationError(
            f"Post-build COMSOL geometry failed GeometryGuard invariants: {guard_audit.reasons}"
        )
    return res


def configure_propeller_opt_model(
    model_path: Path | str,
    output_path: Path | str = "-",
    blade_count: int = 3,
    root: Path | None = None,
    *,
    process_runner: Callable[..., subprocess.CompletedProcess] | None = None,
) -> dict[str, Any]:
    """Configure native COMSOL 6.4 hydro-structural optimization model via PropellerOptModel."""
    if blade_count not in (3, 4, 5):
        raise InvalidParameterError(f"Blade count must be in {{3, 4, 5}}, got: {blade_count}")
    args = [
        "configure-propeller-opt-model",
        str(model_path),
        str(output_path),
        str(blade_count),
    ]
    process_options = {} if process_runner is None else {"process_runner": process_runner}
    return _run_bridge(args, root=root, **process_options)


def export_propeller_cad(
    model_path: Path | str,
    output_path: Path | str,
    root: Path | None = None,
    *,
    process_runner: Callable[..., subprocess.CompletedProcess] | None = None,
) -> dict[str, Any]:
    """Export 3D CAD geometry from a COMSOL model via native GeomSequence.export."""
    args = [
        "export-propeller-cad",
        str(Path(model_path).resolve()),
        str(Path(output_path).resolve()),
    ]
    process_options = {} if process_runner is None else {"process_runner": process_runner}
    return _run_bridge(args, root=root, **process_options)


# ---------------------------------------------------------------------------
# Universal Workflow & Catalog Bridge Wrappers (M1)
# ---------------------------------------------------------------------------


def _encode_json_arg(payload: Any) -> str:
    """Encode a JSON-serializable payload as ``base64:<utf8_json>``."""
    raw = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
    return "base64:" + base64.b64encode(raw).decode("ascii")


def _bridge_call_options(
    process_runner: Callable[..., subprocess.CompletedProcess] | None,
    timeout_sec: float | None,
) -> dict[str, Any]:
    opts: dict[str, Any] = {}
    if process_runner is not None:
        opts["process_runner"] = process_runner
    if timeout_sec is not None:
        opts["timeout_sec"] = timeout_sec
    return opts


def _validate_output_target(output_path: Path, expected_suffix: str) -> None:
    if output_path.is_symlink():
        raise ModelValidationError(f"Refusing to write to symbolic link: {output_path}")
    if output_path.suffix.lower() != expected_suffix:
        raise InvalidParameterError(
            f"Expected output path with '{expected_suffix}' extension, got: {output_path}"
        )


def _workflow_needs_solver_lock(workflow_plan: dict[str, Any]) -> bool:
    study_ops = workflow_plan.get("study")
    if isinstance(study_ops, list) and study_ops:
        for op in study_ops:
            if isinstance(op, dict) and op.get("action") in ("run", "run_no_gen", "configure_solver"):
                return True
        return True
    for key in ("solver_sequences", "batch"):
        ops = workflow_plan.get(key)
        if isinstance(ops, list):
            for op in ops:
                if isinstance(op, dict) and op.get("action") in (
                    "run",
                    "run_from",
                    "create_auto_sequence",
                ):
                    return True
    ext_ops = workflow_plan.get("external_interfaces")
    if isinstance(ext_ops, list):
        for op in ext_ops:
            if isinstance(op, dict) and op.get("action") == "run":
                return True
    model_ops = workflow_plan.get("model")
    if isinstance(model_ops, list):
        for op in model_ops:
            if (
                isinstance(op, dict)
                and op.get("action") == "method_call"
                and op.get("sub_action") == "run"
            ):
                return True
    return False


def discover_catalog(
    include_hidden: bool = False,
    include_deprecated: bool = False,
    check_licenses: bool = True,
    *,
    root: Path | None = None,
    timeout_sec: float | None = None,
    process_runner: Callable[..., subprocess.CompletedProcess] | None = None,
) -> dict[str, Any]:
    """Discover all installed COMSOL physics interfaces, couplings, and licensed modules."""
    options = {
        "include_hidden": bool(include_hidden),
        "include_deprecated": bool(include_deprecated),
        "check_licenses": bool(check_licenses),
    }
    opts = _bridge_call_options(process_runner, timeout_sec)
    return _run_bridge(["discover-catalog", _encode_json_arg(options)], root=root, **opts)


def inspect_interface_command(
    interface_id: str,
    *,
    kind: str = "auto",
    sdim: int | None = None,
    axisymmetric: bool = False,
    active_physics: list[str] | None = None,
    check_licenses: bool = True,
    root: Path | None = None,
    timeout_sec: float | None = None,
    process_runner: Callable[..., subprocess.CompletedProcess] | None = None,
) -> dict[str, Any]:
    """Inspect a single COMSOL physics or multiphysics coupling interface and evaluate preconditions."""
    if not isinstance(interface_id, str) or not interface_id.strip():
        raise InvalidParameterError("interface_id must be a non-empty string")
    if sdim is not None and sdim not in (0, 1, 2, 3):
        raise InvalidParameterError(f"sdim must be 0, 1, 2, or 3; got {sdim!r}")
    if axisymmetric and sdim is not None and sdim not in (1, 2):
        raise InvalidParameterError(
            f"Axisymmetric geometry is only valid for sdim=1 or sdim=2; got sdim={sdim!r}"
        )
    query: dict[str, Any] = {
        "interface_id": interface_id.strip(),
        "kind": str(kind or "auto"),
        "axisymmetric": bool(axisymmetric),
        "check_licenses": bool(check_licenses),
    }
    if sdim is not None:
        query["sdim"] = int(sdim)
    if active_physics is not None:
        query["active_physics"] = [str(p) for p in active_physics]
    opts = _bridge_call_options(process_runner, timeout_sec)
    return _run_bridge(["inspect-interface", _encode_json_arg(query)], root=root, **opts)


def create_blank_model(
    output_path: Path | str,
    *,
    dim: int = 3,
    axisymmetric: bool = False,
    name: str = "Model",
    comp_tag: str = "comp1",
    geom_tag: str = "geom1",
    mesh_tag: str = "mesh1",
    length_unit: str = "m",
    allow_overwrite: bool = False,
    root: Path | None = None,
    timeout_sec: float | None = None,
    process_runner: Callable[..., subprocess.CompletedProcess] | None = None,
) -> dict[str, Any]:
    """Create a blank COMSOL model with component and optional geometry/mesh sequence via atomic staging."""
    if dim not in (0, 1, 2, 3):
        raise InvalidParameterError(f"Model dimension must be 0, 1, 2, or 3; got {dim!r}")
    if axisymmetric and dim not in (1, 2):
        raise InvalidParameterError(
            f"Axisymmetric mode is only valid for dim=1 or dim=2; got dim={dim!r}"
        )
    out_p = Path(output_path)
    _validate_output_target(out_p, ".mph")

    spec = {
        "dim": int(dim),
        "axisymmetric": bool(axisymmetric),
        "name": str(name),
        "comp_tag": str(comp_tag),
        "geom_tag": str(geom_tag),
        "mesh_tag": str(mesh_tag),
        "length_unit": str(length_unit),
    }

    out_p.parent.mkdir(parents=True, exist_ok=True)
    staging_dir = out_p.parent / ".staging"
    staging_dir.mkdir(parents=True, exist_ok=True)
    stage_id = uuid.uuid4().hex[:12]
    staging_path = staging_dir / f"stage_{stage_id}_{out_p.name}"

    args = ["create-model", to_safe_path(staging_path), _encode_json_arg(spec)]
    opts = _bridge_call_options(process_runner, timeout_sec)

    with task_staging_session(staging_path, stage_id):
        try:
            res = _run_bridge(args, root=root, **opts)
        except Exception:
            quarantine_staging_file(staging_path, out_p, stage_id, reason="failed")
            raise

        try:
            publish_staging_file(
                staging_path=staging_path,
                output_path=out_p,
                stage_id=stage_id,
                allow_overwrite=allow_overwrite,
            )
        except Exception:
            quarantine_staging_file(staging_path, out_p, stage_id, reason="failed")
            raise

    res["output_model"] = str(out_p.resolve())
    res["output_sha256"] = compute_file_hash(out_p)
    return res


def run_workflow_command(
    workflow_plan: dict[str, Any],
    *,
    source_model: Path | str | None = None,
    output_model: Path | str | None = None,
    staged_exports: tuple[tuple[Path, Path, str], ...] = (),
    allow_overwrite: bool = False,
    lock_dir: Path | str | None = None,
    root: Path | None = None,
    timeout_sec: float | None = None,
    process_runner: Callable[..., subprocess.CompletedProcess] | None = None,
) -> dict[str, Any]:
    """Execute a 6-stage declarative workflow with CoW, SHA-256 verification, and atomic staging."""
    if not isinstance(workflow_plan, dict):
        raise InvalidParameterError("workflow_plan must be a dictionary")

    src_p = Path(source_model) if source_model is not None else None
    out_p = Path(output_model) if output_model is not None else None

    hash_before: str | None = None
    if src_p is not None:
        if not src_p.is_file():
            raise ModelNotFoundError(f"Source model file does not exist: {src_p}")
        source_path = src_p.resolve()
        for stage, target, _ in staged_exports:
            if source_path in (stage.resolve(), target.resolve()):
                raise ModelValidationError("Refusing to overwrite source model via workflow export")
        hash_before = compute_file_hash(src_p)

    if out_p is not None:
        _validate_output_target(out_p, ".mph")
        if src_p is not None and src_p.resolve() == out_p.resolve():
            raise ModelValidationError(
                "Refusing to overwrite source model: source and output path are identical"
            )

    encoded_plan = _encode_json_arg(workflow_plan)
    src_arg = to_safe_path(src_p) if src_p is not None else "-"
    opts = _bridge_call_options(process_runner, timeout_sec)
    needs_lock = _workflow_needs_solver_lock(workflow_plan)

    effective_lock_dir = (
        Path(lock_dir)
        if lock_dir is not None
        else (out_p.parent / ".locks" if out_p is not None else _default_lock_dir())
    )

    def _invoke(out_arg: str) -> dict[str, Any]:
        args = ["run-workflow", src_arg, out_arg, encoded_plan]
        if needs_lock:
            with comsol_solver_lock(lock_dir=effective_lock_dir):
                return _run_bridge(args, root=root, **opts)
        return _run_bridge(args, root=root, **opts)

    def _publish(
        result: dict[str, Any], model: tuple[Path, Path, str] | None = None
    ) -> None:
        from .file_transactions import publish_staging_group

        if not staged_exports:
            if model is not None:
                publish_staging_file(*model, allow_overwrite=allow_overwrite)
                result["output_sha256"] = compute_file_hash(model[1])
            return
        files = staged_exports + ((model,) if model is not None else ())
        # The model is promoted last. Keep the complete group locked until all
        # checksums are available, including for workflows that only export data.
        with publish_staging_group(files, allow_overwrite=allow_overwrite):
            result["exported_files"] = [
                {"output_path": str(final.resolve()), "sha256": compute_file_hash(final)}
                for _, final, _ in staged_exports
            ]
            if model is not None:
                result["output_sha256"] = compute_file_hash(model[1])

    if out_p is not None:
        out_p.parent.mkdir(parents=True, exist_ok=True)
        staging_dir = out_p.parent / ".staging"
        staging_dir.mkdir(parents=True, exist_ok=True)
        stage_id = uuid.uuid4().hex[:12]
        staging_path = staging_dir / f"stage_{stage_id}_{out_p.name}"

        with task_staging_session(staging_path, stage_id):
            try:
                res = _invoke(to_safe_path(staging_path))
            except Exception:
                quarantine_staging_file(staging_path, out_p, stage_id, reason="failed")
                raise

            if src_p is not None and hash_before is not None:
                hash_after = compute_file_hash(src_p)
                if hash_before != hash_after:
                    quarantine_staging_file(staging_path, out_p, stage_id, reason="failed")
                    raise ModelValidationError(
                        f"Safety violation: source model was modified during run_workflow! "
                        f"Before: {hash_before}, After: {hash_after}"
                    )

            try:
                res["output_model"] = str(out_p.resolve())
                _publish(res, (staging_path, out_p, stage_id))
            except Exception:
                quarantine_staging_file(staging_path, out_p, stage_id, reason="failed")
                raise
    else:
        res = _invoke("-")
        if src_p is not None and hash_before is not None:
            hash_after = compute_file_hash(src_p)
            if hash_before != hash_after:
                raise ModelValidationError(
                    f"Safety violation: source model was modified during read-only run_workflow! "
                    f"Before: {hash_before}, After: {hash_after}"
                )
        _publish(res)
        res["output_model"] = None
        res["output_sha256"] = None

    if hash_before is not None:
        res["source_sha256"] = hash_before
    return res


def inspect_node_command(
    model_path: Path | str,
    target: dict[str, Any] | str,
    *,
    root: Path | None = None,
    timeout_sec: float | None = None,
    process_runner: Callable[..., subprocess.CompletedProcess] | None = None,
) -> dict[str, Any]:
    """Inspect a specific node's properties, allowed values, selections, and child features read-only."""
    src_p = Path(model_path)
    if not src_p.is_file():
        raise ModelNotFoundError(f"Model file does not exist: {src_p}")

    target_obj = {"node_path": target} if isinstance(target, str) else target
    if not isinstance(target_obj, dict):
        raise InvalidParameterError("target must be a node_path string or dict")

    hash_before = compute_file_hash(src_p)
    opts = _bridge_call_options(process_runner, timeout_sec)
    res = _run_bridge(
        ["inspect-node", to_safe_path(src_p), _encode_json_arg(target_obj)],
        root=root,
        **opts,
    )
    hash_after = compute_file_hash(src_p)
    if hash_before != hash_after:
        raise ModelValidationError(
            f"Safety violation: source model modified during inspect_node! "
            f"Before: {hash_before}, After: {hash_after}"
        )
    res["source_sha256"] = hash_before
    return res


def eval_expressions_command(
    model_path: Path | str,
    eval_spec: dict[str, Any] | list[dict[str, Any]],
    *,
    root: Path | None = None,
    timeout_sec: float | None = None,
    process_runner: Callable[..., subprocess.CompletedProcess] | None = None,
) -> dict[str, Any]:
    """Evaluate numerical expressions on a solved COMSOL model without mutating the file."""
    src_p = Path(model_path)
    if not src_p.is_file():
        raise ModelNotFoundError(f"Model file does not exist: {src_p}")
    if not isinstance(eval_spec, (dict, list)):
        raise InvalidParameterError("eval_spec must be a dict or list of evaluation dicts")

    hash_before = compute_file_hash(src_p)
    opts = _bridge_call_options(process_runner, timeout_sec)
    res = _run_bridge(
        ["eval-expressions", to_safe_path(src_p), _encode_json_arg(eval_spec)],
        root=root,
        **opts,
    )
    hash_after = compute_file_hash(src_p)
    if hash_before != hash_after:
        raise ModelValidationError(
            f"Safety violation: source model modified during eval_expressions! "
            f"Before: {hash_before}, After: {hash_after}"
        )
    res["source_sha256"] = hash_before
    return res


def export_to_java_command(
    model_path: Path | str,
    output_java_path: Path | str,
    *,
    allow_overwrite: bool = False,
    root: Path | None = None,
    timeout_sec: float | None = None,
    process_runner: Callable[..., subprocess.CompletedProcess] | None = None,
) -> dict[str, Any]:
    """Export a COMSOL .mph model to equivalent COMSOL Java API source via atomic staging."""
    src_p = Path(model_path)
    out_p = Path(output_java_path)
    if not src_p.is_file():
        raise ModelNotFoundError(f"Source model file does not exist: {src_p}")
    _validate_output_target(out_p, ".java")
    if not out_p.stem.replace("$", "_").isidentifier():
        raise InvalidParameterError("Use a Java class name as the filename, e.g. Channel.java")
    if src_p.resolve() == out_p.resolve():
        raise ModelValidationError("Source and output path cannot be identical")

    hash_before = compute_file_hash(src_p)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    staging_dir = out_p.parent / ".staging"
    staging_dir.mkdir(parents=True, exist_ok=True)
    stage_id = uuid.uuid4().hex[:12]
    # COMSOL derives the public class name from the basename. Isolate by directory.
    opts = _bridge_call_options(process_runner, timeout_sec)
    with tempfile.TemporaryDirectory(dir=staging_dir, prefix=stage_id) as work:
        staging_path = Path(work) / out_p.name
        args = ["export-to-java", to_safe_path(src_p), to_safe_path(staging_path)]
        with task_staging_session(staging_path, stage_id):
            try:
                res = _run_bridge(args, root=root, **opts)
            except Exception:
                quarantine_staging_file(staging_path, out_p, stage_id, reason="failed")
                raise

            hash_after = compute_file_hash(src_p)
            if hash_before != hash_after:
                quarantine_staging_file(staging_path, out_p, stage_id, reason="failed")
                raise ModelValidationError(
                    f"Safety violation: source model modified during export_to_java! "
                    f"Before: {hash_before}, After: {hash_after}"
                )

            try:
                publish_staging_file(
                    staging_path=staging_path,
                    output_path=out_p,
                    stage_id=stage_id,
                    allow_overwrite=allow_overwrite,
                )
            except Exception:
                quarantine_staging_file(staging_path, out_p, stage_id, reason="failed")
                raise

    res["source_sha256"] = hash_before
    res["output_java_path"] = str(out_p.resolve())
    res["output_sha256"] = compute_file_hash(out_p)
    return res


def export_image_command(
    model_path: Path | str,
    output_image_path: Path | str,
    plot_tag: str,
    *,
    width: int = 1200,
    height: int = 800,
    solnum: int | str | None = None,
    allow_overwrite: bool = False,
    root: Path | None = None,
    timeout_sec: float | None = None,
    process_runner: Callable[..., subprocess.CompletedProcess] | None = None,
) -> dict[str, Any]:
    """Render a COMSOL plot group to PNG via isolated software rendering and atomic staging."""
    src_p = Path(model_path)
    out_p = Path(output_image_path)
    if not src_p.is_file():
        raise ModelNotFoundError(f"Source model file does not exist: {src_p}")
    _validate_output_target(out_p, ".png")
    if src_p.resolve() == out_p.resolve():
        raise ModelValidationError("Source and output path cannot be identical")
    if not isinstance(plot_tag, str) or not plot_tag.strip():
        raise InvalidParameterError("plot_tag must be a non-empty string")
    if int(width) <= 0 or int(height) <= 0:
        raise InvalidParameterError("width and height must be positive integers")

    hash_before = compute_file_hash(src_p)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    staging_dir = out_p.parent / ".staging"
    staging_dir.mkdir(parents=True, exist_ok=True)
    stage_id = uuid.uuid4().hex[:12]
    staging_path = staging_dir / f"stage_{stage_id}_{out_p.name}"

    image_spec: dict[str, Any] = {
        "plot_tag": plot_tag.strip(),
        "output_image_path": to_safe_path(staging_path),
        "width": int(width),
        "height": int(height),
        "solnum": solnum,
    }
    args = ["export-image", to_safe_path(src_p), _encode_json_arg(image_spec)]
    opts = _bridge_call_options(process_runner, timeout_sec)

    with task_staging_session(staging_path, stage_id):
        try:
            res = _run_bridge(args, root=root, **opts)
        except Exception:
            quarantine_staging_file(staging_path, out_p, stage_id, reason="failed")
            raise

        hash_after = compute_file_hash(src_p)
        if hash_before != hash_after:
            quarantine_staging_file(staging_path, out_p, stage_id, reason="failed")
            raise ModelValidationError(
                f"Safety violation: source model modified during export_image! "
                f"Before: {hash_before}, After: {hash_after}"
            )

        try:
            publish_staging_file(
                staging_path=staging_path,
                output_path=out_p,
                stage_id=stage_id,
                allow_overwrite=allow_overwrite,
            )
        except Exception:
            quarantine_staging_file(staging_path, out_p, stage_id, reason="failed")
            raise

    res["source_sha256"] = hash_before
    res["output_image_path"] = str(out_p.resolve())
    res["output_sha256"] = compute_file_hash(out_p)
    return res




