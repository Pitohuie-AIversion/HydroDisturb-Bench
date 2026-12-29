"""COMSOL 5.5 Java API Bridge for comsol55_mcp.

Adapts bridge compilation and execution to COMSOL 5.5 (OpenJDK 1.8 / JRE 8
without javac.exe, Eclipse JDT 3.8.2 -1.7 -proc:none compiler, explicit JAR
classpaths without wildcards, PATH/java.library.path DLL setup without JNA,
and fallback graphics preference seeding).
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import uuid
import zipfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .errors import (
    ERR_API_UNSUPPORTED,
    ERR_COMSOL_CONNECTION_FAILED,
    ERR_INVALID_PARAMETER,
    ERR_INVALID_UNIT,
    ERR_MODEL_NOT_FOUND,
    ERR_MODEL_VALIDATION_FAILED,
    ERR_NODE_NOT_FOUND,
    ERR_SOLVER_FAILED,
    ApiUnsupportedError,
    ComsolConnectionError,
    ComsolError,
    InvalidParameterError,
    InvalidUnitError,
    ModelNotFoundError,
    ModelValidationError,
    NodeNotFoundError,
    SolverFailedError,
    map_error,
)
from .file_transactions import (
    _atomic_publish_new_file,
    _is_file_locked,
    _posix_rename_noreplace,
    _safe_quarantine_move,
    _safe_quarantine_move_dir,
    compute_file_hash,
    file_publish_lock,
    is_pid_alive,
    is_task_active,
    list_quarantine_records,
    publish_staging_file,
    publish_staging_group,
    quarantine_staging_dir,
    quarantine_staging_file,
    recover_unclaimed_staging,
    task_staging_session,
)

if sys.platform == "win32":
    import winreg
else:
    winreg = None  # type: ignore[assignment]

_TEMP_KEYS = ("TMP", "TEMP", "TMPDIR")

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
    "export-image",
    "execute-java-graphics",
)
UNIVERSAL_CLASS_NAMES: tuple[str, ...] = (
    "UniversalWorkflowBridge55.class",
    "UniversalWorkflowBridge55$JsonParser.class",
    "UniversalWorkflowBridge55$WorkflowFailure.class",
    "UniversalWorkflowBridge55$CatalogDiscovery.class",
    "UniversalWorkflowBridge55$InterfaceInspector.class",
    "UniversalWorkflowBridge55$AllApplModesPredicate.class",
    "UniversalWorkflowBridge55$AllCouplingsPredicate.class",
)
_SOLVER_TIMEOUT_COMMANDS: frozenset[str] = frozenset(
    {"run-study", "run-workflow", "execute-java", "execute-java-graphics"}
)

_SOLVER_THREAD_LOCK = threading.Lock()
_RECOVERED_ROOTS: set[Path] = set()
_LAUNCH_LOCK = threading.Lock()


def _is_comsol55_root(path: Path) -> bool:
    """Return True if *path* looks like a valid COMSOL 5.5 installation root."""
    if not path.is_dir():
        return False
    arch = "win64" if sys.platform == "win32" else "glnxa64"
    if not (path / "bin" / arch).is_dir() or not (path / "plugins").is_dir():
        return False
    readme = path / "readme.txt"
    if readme.is_file():
        try:
            head = readme.read_text(encoding="utf-8", errors="replace")[:512]
            if "6.4" in head or "6.3" in head or "6.2" in head or "6.1" in head or "6.0" in head:
                return False
            if "5.5" in head:
                return True
        except OSError:
            pass
    name_upper = str(path).upper()
    if "COMSOL6" in name_upper:
        return False
    return "COMSOL55" in name_upper or any((path / "plugins").glob("com.comsol.model_*.jar"))


def find_comsol55_root() -> Path:
    """Discover the COMSOL Multiphysics 5.5 root directory without falling back to 6.4."""
    env_55 = os.environ.get("COMSOL55_ROOT", "").strip()
    if env_55:
        p = Path(env_55)
        if not _is_comsol55_root(p):
            raise ComsolConnectionError(
                f"COMSOL55_ROOT does not point to a valid COMSOL 5.5 installation: {p}"
            )
        return p

    for key in ("COMSOL_ROOT", "COMSOL_DIR"):
        val = os.environ.get(key, "").strip()
        if val and _is_comsol55_root(Path(val)):
            return Path(val)

    if sys.platform == "win32" and winreg is not None:
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\COMSOL\COMSOL55") as key:
                val, _ = winreg.QueryValueEx(key, "COMSOLROOT")
                if val and _is_comsol55_root(Path(val)):
                    return Path(val)
        except OSError:
            pass

    if sys.platform == "win32":
        candidates = [
            Path(r"C:\Program Files\COMSOL\COMSOL55\Multiphysics"),
            Path(r"D:\Program Files\COMSOL\COMSOL55\Multiphysics"),
            Path(r"C:\COMSOL55\Multiphysics"),
            Path(r"D:\COMSOL55\Multiphysics"),
        ]
    else:
        candidates = [
            Path("/usr/local/comsol55/multiphysics"),
            Path("/opt/comsol55/multiphysics"),
        ]
    for cand in candidates:
        if _is_comsol55_root(cand):
            return cand

    raise ComsolConnectionError(
        "COMSOL 5.5 installation root could not be located. "
        "Please install COMSOL 5.5 or set the COMSOL55_ROOT environment variable."
    )


find_comsol_root = find_comsol55_root


def get_comsol_bin_dir(root: Path | None = None) -> Path:
    """Get the COMSOL 5.5 bin directory for the current platform."""
    root = root or find_comsol55_root()
    arch = "win64" if sys.platform == "win32" else "glnxa64"
    bin_dir = root / "bin" / arch
    if not bin_dir.is_dir():
        raise ComsolConnectionError(f"COMSOL 5.5 bin directory not found at {bin_dir}")
    return bin_dir


def find_jdt_jar(root: Path | None = None) -> Path | None:
    """Locate Eclipse JDT batch compiler JAR inside COMSOL 5.5 plugins/."""
    root = root or find_comsol55_root()
    jars = sorted((root / "plugins").glob("org.eclipse.jdt.core_*.jar"))
    return jars[0] if jars else None


def get_comsol55_info(root: Path | None = None) -> dict[str, Any]:
    """Return non-JVM host metadata about the COMSOL 5.5 installation."""
    resolved = root or find_comsol55_root()
    arch = "win64" if sys.platform == "win32" else "glnxa64"
    java_bin = resolved / "java" / arch / "jre" / "bin"
    java_exe = java_bin / ("java.exe" if sys.platform == "win32" else "java")
    javac_exe = java_bin / ("javac.exe" if sys.platform == "win32" else "javac")
    jdt_jar = find_jdt_jar(resolved)
    readme_line = ""
    readme = resolved / "readme.txt"
    if readme.is_file():
        try:
            first_lines = readme.read_text(encoding="utf-8", errors="replace").splitlines()
            readme_line = first_lines[0].strip() if first_lines else ""
        except OSError:
            pass
    java_version = ""
    release_file = resolved / "java" / arch / "jre" / "release"
    if release_file.is_file():
        try:
            m = re.search(r'^JAVA_VERSION="([^"]+)"', release_file.read_text(encoding="utf-8", errors="replace"), re.M)
            if m:
                java_version = m.group(1)
        except OSError:
            pass
    return {
        "comsol_root": str(resolved),
        "readme_version": readme_line,
        "arch": arch,
        "java_exe": str(java_exe),
        "java_exists": java_exe.is_file(),
        "javac_exists": javac_exe.is_file(),
        "java_version": java_version,
        "jdt_compiler_jar": str(jdt_jar) if jdt_jar else None,
        "comsolcompile": str(get_comsol_bin_dir(resolved) / ("comsolcompile.exe" if sys.platform == "win32" else "comsolcompile")),
        "comsolbatch": str(get_comsol_bin_dir(resolved) / ("comsolbatch.exe" if sys.platform == "win32" else "comsolbatch")),
        "has_jna": any((resolved / "plugins").glob("com.sun.jna_*.jar")),
        "user_profile_v55_exists": (Path.home() / ".comsol" / "v55").is_dir(),
    }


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


def java_temp_roots(base: Path) -> Iterator[Path]:
    """Read-only ASCII temporary directory candidates shared by resource checks and JVM launches."""
    if sys.platform != "win32" or str(base).isascii():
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
                str(alias).isascii()
                and alias.samefile(parent)
                and os.access(alias, os.W_OK | os.X_OK)
            ):
                yield alias
        except OSError:
            continue


@contextmanager
def _java_workdir(prefix: str) -> Iterator[Path]:
    """Keep the Windows JVM and graphics preferences in an isolated ASCII-safe directory."""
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


@contextmanager
def launcher_root(configured: Path) -> Iterator[Path]:
    """Give Windows' bundled JRE an ASCII executable path via directory junction if needed."""
    root = configured.absolute()
    if os.name != "nt" or str(root).isascii():
        yield root
        return
    import _winapi

    with _java_workdir("c55_root_") as work:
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
                raise ComsolConnectionError("COMSOL 5.5 installation path alias verification failed")
            yield alias
        finally:
            alias.rmdir()


def record_launcher_root(result: dict[str, Any], configured: Path, used: Path) -> None:
    if configured.absolute() != used:
        result["installation_path"] = {
            "configured": str(configured.absolute()),
            "launcher": str(used),
            "verified_same_directory": True,
        }


def _needs_private_temp() -> bool:
    return sys.platform == "win32" and (
        not tempfile.gettempdir().isascii() or any(not os.getenv(k, "").isascii() for k in _TEMP_KEYS)
    )


def _comsol55_subprocess_env(base_env: dict[str, str] | None = None) -> dict[str, str]:
    """Build subprocess environment with Windows Intel OpenMP safety guard.

    On >64-CPU Windows hosts, COMSOL 5.5 Intel OpenMP aborts with
    ``OMP: Error #114: kmp_set_affinity: invalid mask.`` unless
    ``KMP_AFFINITY=disabled`` is set.
    """
    env = dict(base_env if base_env is not None else os.environ)
    if sys.platform == "win32":
        env.setdefault("KMP_AFFINITY", "disabled")
    return env


def java_temp_options(work: Path) -> dict[str, Any]:
    env = _comsol55_subprocess_env()
    if _needs_private_temp():
        env.update(dict.fromkeys(_TEMP_KEYS, str(work)))
    return {"env": env}


def _standalone_dll_paths(root: Path) -> list[Path]:
    """Collect native DLL directories needed by COMSOL 5.5 standalone JVM on Windows."""
    arch = "win64" if sys.platform == "win32" else "glnxa64"
    candidates = [
        root / "bin" / arch,
        root / "lib" / arch,
        root / "java" / arch / "jre" / "bin",
        root / "ext" / "cadimport" / arch,
        root / "ext" / "dcm" / arch,
        root / "ext" / "dnn" / arch,
    ]
    return [p for p in candidates if p.is_dir()]


def standalone_env(root: Path, work: Path, base_env: dict[str, str] | None = None) -> dict[str, str]:
    """Build subprocess environment with native COMSOL 5.5 DLL search paths (no JNA)."""
    env = _comsol55_subprocess_env(base_env)
    if _needs_private_temp():
        for k in _TEMP_KEYS:
            env[k] = str(work)
    dll_dirs = _standalone_dll_paths(root)
    if dll_dirs:
        prefix = os.pathsep.join(str(p) for p in dll_dirs)
        if sys.platform == "win32":
            existing = env.get("PATH", "")
            env["PATH"] = f"{prefix}{os.pathsep}{existing}" if existing else prefix
        else:
            existing = env.get("LD_LIBRARY_PATH", "")
            env["LD_LIBRARY_PATH"] = f"{prefix}{os.pathsep}{existing}" if existing else prefix
    return env


def standalone_library_path_flag(root: Path) -> list[str]:
    dll_dirs = _standalone_dll_paths(root)
    if not dll_dirs:
        return []
    return ["-Djava.library.path=" + os.pathsep.join(str(p) for p in dll_dirs)]


@contextmanager
def _native_temp_options() -> Iterator[dict[str, Any]]:
    if _needs_private_temp():
        with _java_workdir("c55_native_tmp_") as work:
            yield java_temp_options(work)
    else:
        yield {"env": _comsol55_subprocess_env()}


def java_work_arg(path: Path) -> str:
    """File in the subprocess cwd. Avoid Windows launcher code-page conversion."""
    return path.name if sys.platform == "win32" and not str(path).isascii() else str(path)


def _jar_classpath(jars: list[Path], work: Path, jar_name: str = "comsol55_plugins.jar") -> str:
    """Bundle explicit JAR file URLs in a manifest JAR for JRE/JDT classpath safety."""
    path = work / jar_name
    urls = " ".join(jar.absolute().as_uri() for jar in jars)
    line = "Class-Path: " + urls
    lines = [line[:72], *(" " + line[i:i + 71] for i in range(72, len(line), 71))]
    manifest = "\r\n".join(["Manifest-Version: 1.0", *lines, "", ""])
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("META-INF/MANIFEST.MF", manifest.encode("ascii"))
    return path.name


def collect_comsol55_jars(root: Path) -> list[Path]:
    """Return explicit sorted list of COMSOL 5.5 plugin and API JARs (no wildcards)."""
    jars: list[Path] = []
    seen_names: set[str] = set()
    for folder in (root / "plugins", root / "apiplugins"):
        if not folder.is_dir():
            continue
        for jar in sorted(folder.glob("*.jar")):
            if jar.name.startswith("org.osgi.slf4j.osgi"):
                continue
            if jar.name not in seen_names:
                seen_names.add(jar.name)
                jars.append(jar)
    return jars


def compile_classpath(root: Path, work: Path, extra_dirs: list[Path] | None = None) -> str:
    """Build explicit JAR classpath string for JDT 3.8.2 (never uses plugins/* wildcards)."""
    jars = collect_comsol55_jars(root)
    if not jars:
        raise ComsolConnectionError(f"No COMSOL 5.5 JARs found under {root / 'plugins'}")
    parts: list[str] = []
    if extra_dirs:
        parts.extend(str(d) for d in extra_dirs)
    cp_jars = os.pathsep.join(str(j) for j in jars)
    if sys.platform == "win32" and not cp_jars.isascii():
        parts.append(_jar_classpath(jars, work))
    else:
        parts.extend(str(j) for j in jars)
    parts.append(".")
    return os.pathsep.join(parts)


def runtime_classpath_args(root: Path, work: Path, extra_dirs: list[Path] | None = None) -> list[str]:
    """Build runtime -cp flags for JRE 8 standalone execution (JRE 8 has no @argfile)."""
    jars = collect_comsol55_jars(root)
    if not jars:
        raise ComsolConnectionError(f"No COMSOL 5.5 JARs found under {root / 'plugins'}")
    manifest_jar = _jar_classpath(jars, work, jar_name="comsol55_runtime.jar")
    cp_parts: list[str] = []
    if extra_dirs:
        cp_parts.extend(str(d) for d in extra_dirs)
    cp_parts.append(manifest_jar)
    cp_parts.append(".")
    return ["-cp", os.pathsep.join(cp_parts)]


def _default_lock_dir() -> Path:
    env_dir = os.environ.get("COMSOL55_MCP_LOCK_DIR", "").strip()
    base = Path(env_dir) if env_dir else Path(tempfile.gettempdir())
    return base / "comsol55_mcp_locks"


@contextmanager
def comsol_solver_lock(
    lock_dir: Path | str | None = None,
    timeout_sec: float = 3600.0,
    lock_name: str = "comsol55_solver.lock",
) -> Iterator[Path]:
    """Serialize COMSOL 5.5 solver/compiler executions across threads and processes."""
    resolved_dir = Path(lock_dir) if lock_dir is not None else _default_lock_dir()
    resolved_dir.mkdir(parents=True, exist_ok=True)
    lock_path = resolved_dir / lock_name
    with _SOLVER_THREAD_LOCK:
        with file_publish_lock(lock_path, timeout_sec=timeout_sec):
            yield lock_path


def extra_comsolbatch_args() -> list[str]:
    """Build opt-in comsolbatch runtime flags from COMSOL55_MCP_* env vars."""
    extra: list[str] = []
    flag_map = (
        ("COMSOL55_MCP_INIFILE", "-comsolinifile"),
        ("COMSOL55_MCP_NP", "-np"),
        ("COMSOL55_MCP_NUMASETS", "-numasets"),
        ("COMSOL55_MCP_NUMAFIRST", "-numafirst"),
        ("COMSOL55_MCP_MPMODE", "-mpmode"),
        ("COMSOL55_MCP_ALLOC", "-alloc"),
        ("COMSOL55_MCP_BLAS", "-blas"),
        ("COMSOL55_MCP_AUTOSAVE", "-autosave"),
        ("COMSOL55_MCP_TMPDIR", "-tmpdir"),
        ("COMSOL55_MCP_RECOVERYDIR", "-recoverydir"),
        ("COMSOL55_MCP_PREFSDIR", "-prefsdir"),
        ("COMSOL55_MCP_CONFIGURATION", "-configuration"),
        ("COMSOL55_MCP_DATA", "-data"),
    )
    for env_key, cli_flag in flag_map:
        val = os.environ.get(env_key, "").strip()
        if val:
            extra.extend([cli_flag, val])
    raw_batch = os.environ.get("COMSOL55_MCP_BATCH_ARGS", "").strip()
    if raw_batch:
        for tok in shlex.split(raw_batch, posix=(os.name != "nt")):
            if len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in ("'", '"'):
                tok = tok[1:-1]
            if tok:
                extra.append(tok)
    return extra


def _has_eclipse_security_restriction(root: Path) -> bool:
    """Return True if COMSOL 5.5 comsolbatch.ini enables -Declipse.security."""
    if sys.platform != "win32":
        return False
    ini = root / "bin" / "win64" / "comsolbatch.ini"
    if not ini.is_file():
        return False
    try:
        return "-Declipse.security" in ini.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False


def _standalone_preference(
    root: Path,
    process_runner: Callable[..., Any] | None,
    args: list[str] | None = None,
) -> str | None:
    if sys.platform != "win32":
        return None
    mode = os.environ.get("COMSOL55_MCP_LAUNCH_MODE", "").strip().lower() or "auto"
    if mode not in ("auto", "standalone", "native"):
        raise InvalidParameterError("COMSOL55_MCP_LAUNCH_MODE must be auto, native or standalone")
    if mode == "native":
        return None
    if mode == "standalone":
        if extra_comsolbatch_args():
            raise InvalidParameterError("Standalone launch cannot apply COMSOL batch flags")
        return "configured_standalone"
    if process_runner is not None or extra_comsolbatch_args():
        return None
    key = root.resolve()
    with _LAUNCH_LOCK:
        if key in _RECOVERED_ROOTS:
            return "previous_native_startup_failure"
    cmd_name = args[0] if args else ""
    if cmd_name != "inspect-api" and _has_eclipse_security_restriction(root):
        return "comsolbatch_eclipse_security_restriction"
    return None


def _native_required() -> bool:
    return os.environ.get("COMSOL55_MCP_LAUNCH_MODE", "").strip().lower() == "native"


def _batch_startup_failure(
    proc: subprocess.CompletedProcess,
    data: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    if sys.platform != "win32":
        return None
    details = (proc.stdout or "") + "\n" + (proc.stderr or "")
    if data and data.get("status") != "SUCCESS":
        err_blob = f"{data.get('message', '')}\n{data.get('details', '')}"
        if "AccessControlException" in err_blob or "java.io.FilePermission" in err_blob:
            return {
                "stdout": proc.stdout,
                "stderr": proc.stderr,
                "returncode": proc.returncode,
                "reason": "eclipse_security_access_denied",
            }
    if "OMP: Error #114" in details or "kmp_set_affinity" in details:
        return {
            "stdout": proc.stdout,
            "stderr": proc.stderr,
            "returncode": proc.returncode,
            "reason": "omp_affinity_error",
        }
    if "<<<JSON_START>>>" in details or "Failed to start COMSOL" not in details:
        return None
    if "FlNativeException" not in details and "UnsatisfiedLinkError" not in details:
        return None
    return {"stdout": proc.stdout, "stderr": proc.stderr, "returncode": proc.returncode}


def _remember_recovery(root: Path, process_runner: Callable[..., Any] | None) -> None:
    if process_runner is None and not extra_comsolbatch_args():
        key = root.resolve()
        with _LAUNCH_LOCK:
            _RECOVERED_ROOTS.add(key)


def compile_java_sources(
    root: Path,
    sources: list[Path],
    work_dir: Path,
    *,
    required_classes: list[Path] | None = None,
    process_runner: Callable[..., subprocess.CompletedProcess] | None = None,
    timeout_sec: float | None = None,
) -> None:
    """Compile Java 7 sources for COMSOL 5.5 using Eclipse JDT 3.8.2 (-1.7 -proc:none)
    or serialized comsolcompile fallback.
    """
    run_process = subprocess.run if process_runner is None else process_runner
    arch = "win64" if sys.platform == "win32" else "glnxa64"
    java_exe = root / "java" / arch / "jre" / "bin" / ("java.exe" if sys.platform == "win32" else "java")
    jdt_jar = find_jdt_jar(root)
    compiler_pref = os.environ.get("COMSOL55_MCP_COMPILER", "").strip().lower() or "auto"
    if compiler_pref not in ("auto", "jdt", "comsolcompile"):
        raise InvalidParameterError("COMSOL55_MCP_COMPILER must be auto, jdt, or comsolcompile")

    work_dir.mkdir(parents=True, exist_ok=True)
    for src in sources:
        dest = work_dir / src.name
        if src.resolve() != dest.resolve():
            shutil.copy2(src, dest)

    if compiler_pref != "comsolcompile" and jdt_jar is not None and java_exe.is_file():
        cp = compile_classpath(root, work_dir)
        cp_file = work_dir / "compile_cp.args"
        escaped_cp = cp.replace("\\", "\\\\").replace('"', '\\"')
        cp_file.write_text(f'-cp\n"{escaped_cp}"\n', encoding="utf-8")

        cmd = [
            str(java_exe),
            "-Xmx1g",
            "-cp",
            str(jdt_jar),
            "org.eclipse.jdt.internal.compiler.batch.Main",
            "-1.7",
            "-proc:none",
            "-encoding",
            "UTF-8",
            "-nowarn",
            f"@{java_work_arg(cp_file)}",
            "-d",
            ".",
            *(src.name for src in sources),
        ]
        kwargs: dict[str, Any] = {
            "cwd": str(work_dir),
            **java_temp_options(work_dir),
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "check": False,
        }
        if timeout_sec is not None:
            kwargs["timeout"] = timeout_sec
        proc = run_process(cmd, **kwargs)
        if proc.returncode != 0:
            raise ComsolConnectionError(
                f"Eclipse JDT (-1.7) compilation failed (exit code {proc.returncode}):\n{proc.stderr}\n{proc.stdout}"
            )
    else:
        if compiler_pref == "jdt":
            raise ComsolConnectionError(
                "Eclipse JDT compiler JAR or JRE java executable not found for COMSOL55_MCP_COMPILER=jdt"
            )
        bin_dir = get_comsol_bin_dir(root)
        comsolcompile = bin_dir / ("comsolcompile.exe" if sys.platform == "win32" else "comsolcompile")
        if not comsolcompile.is_file():
            raise ComsolConnectionError(f"Neither Eclipse JDT nor comsolcompile found under {root}")
        cmd = [str(comsolcompile), *(str(work_dir / src.name) for src in sources)]
        kwargs = {
            "cwd": str(work_dir),
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "check": False,
        }
        if timeout_sec is not None:
            kwargs["timeout"] = timeout_sec
        with comsol_solver_lock(lock_name="comsol55_compile.lock"):
            with _native_temp_options() as opts:
                proc = run_process(cmd, **kwargs, **opts)
        if (
            proc.returncode != 0
            or "ERROR: Compilation failed" in (proc.stdout or "")
            or "ERROR: Compilation failed" in (proc.stderr or "")
            or "ERROR: Failed to start COMSOL" in (proc.stdout or "")
            or "ERROR: Failed to start COMSOL" in (proc.stderr or "")
        ):
            raise ComsolConnectionError(
                f"comsolcompile failed (exit code {proc.returncode}):\n{proc.stderr}\n{proc.stdout}"
            )

    if required_classes:
        missing = [c.name for c in required_classes if not (work_dir / c.name).is_file()]
        if missing:
            raise ComsolConnectionError(
                f"Compilation did not produce required class files: {missing}"
            )


def ensure_bridge_compiled(
    root: Path | None = None,
    *,
    process_runner: Callable[..., subprocess.CompletedProcess] | None = None,
) -> Path:
    """Compile ComsolBridge55.java and UniversalWorkflowBridge55.java when any source changes."""
    root = root or find_comsol55_root()
    java_dir = Path(__file__).resolve().parent / "java"
    bridge_src = java_dir / "ComsolBridge55.java"
    univ_src = java_dir / "UniversalWorkflowBridge55.java"
    standalone_src = java_dir / "ComsolStandalone55.java"
    bridge_class = java_dir / "ComsolBridge55.class"

    for src in (bridge_src, univ_src, standalone_src):
        if not src.is_file():
            raise ComsolConnectionError(f"COMSOL 5.5 Java bridge source missing: {src}")

    sources = [bridge_src, univ_src, standalone_src]
    required_classes = [
        bridge_class,
        java_dir / "ComsolStandalone55.class",
        *(java_dir / name for name in UNIVERSAL_CLASS_NAMES),
    ]
    newest_source = max(src.stat().st_mtime for src in sources)
    needs_compile = any(
        not target.is_file() or target.stat().st_mtime < newest_source
        for target in required_classes
    )

    if needs_compile:
        with _java_workdir("c55_compile_") as work:
            compile_java_sources(
                root,
                sources,
                work,
                required_classes=required_classes,
                process_runner=process_runner,
            )
            for cls_file in work.glob("*.class"):
                shutil.copy2(cls_file, java_dir / cls_file.name)

    return bridge_class


def _graphics_preference_seed_dir(root: Path) -> Path | None:
    """Locate %USERPROFILE%/.comsol/v55 if it exists (derived from comsolbatch.ini)."""
    ini = root / "bin" / ("win64" if sys.platform == "win32" else "glnxa64") / "comsolbatch.ini"
    if ini.is_file():
        match = re.search(
            r"@user\.home/\.comsol/(v[0-9]+)/", ini.read_text(encoding="utf-8", errors="replace")
        )
        if match:
            cand = Path.home() / ".comsol" / match.group(1)
            if cand.is_dir():
                return cand
    v55 = Path.home() / ".comsol" / "v55"
    return v55 if v55.is_dir() else None


def prepare_graphics_preferences(root: Path, work: Path) -> tuple[Path, dict[str, str]]:
    """Seed isolated temporary preferences for COMSOL 5.5 headless software rendering.

    Uses %USERPROFILE%/.comsol/v55 if both comsol.prefs and comsolserver.prefs exist there;
    otherwise seeds from <COMSOL55_ROOT>/comsol.prefs (overriding graphics.rendering.3drend=sw)
    and creates a minimal comsolserver.prefs. Never modifies user profile files.
    """
    isolated_preferences = work / "preferences"
    isolated_preferences.mkdir(parents=True, exist_ok=True)
    # ZipMphLoader creates temporary recovery/zip files inside prefs/recoveries and prefs/tmp
    (isolated_preferences / "recoveries").mkdir(parents=True, exist_ok=True)
    (isolated_preferences / "tmp").mkdir(parents=True, exist_ok=True)
    seed_hashes: dict[str, str] = {}

    def _patch_prefs_lines(lines: list[str]) -> bytes:
        filtered = [
            ln
            for ln in lines
            if not ln.startswith("graphics.rendering.3drend=")
            and not ln.startswith("graphics.image.softwareimageexport=")
        ]
        filtered.append("graphics.rendering.3drend=sw")
        filtered.append("graphics.image.softwareimageexport=on")
        return ("\n".join(filtered) + "\n").encode("utf-8")

    seed_dir = _graphics_preference_seed_dir(root)
    if (
        seed_dir is not None
        and (seed_dir / "comsol.prefs").is_file()
        and (seed_dir / "comsolserver.prefs").is_file()
    ):
        for name in ("comsol.prefs", "comsolserver.prefs"):
            raw = (seed_dir / name).read_bytes()
            if name == "comsol.prefs":
                raw = _patch_prefs_lines(raw.decode("utf-8", errors="replace").splitlines())
            (isolated_preferences / name).write_bytes(raw)
            seed_hashes[name] = hashlib.sha256(raw).hexdigest()
        return isolated_preferences, seed_hashes

    root_prefs = root / "comsol.prefs"
    if root_prefs.is_file():
        lines = root_prefs.read_text(encoding="utf-8", errors="replace").splitlines()
    else:
        lines = ["# COMSOL 5.5 isolated preferences"]
    comsol_bytes = _patch_prefs_lines(lines)
    (isolated_preferences / "comsol.prefs").write_bytes(comsol_bytes)
    seed_hashes["comsol.prefs"] = hashlib.sha256(comsol_bytes).hexdigest()

    server_bytes = b"# COMSOL 5.5 minimal isolated server preferences\n"
    (isolated_preferences / "comsolserver.prefs").write_bytes(server_bytes)
    seed_hashes["comsolserver.prefs"] = hashlib.sha256(server_bytes).hexdigest()
    return isolated_preferences, seed_hashes


def _java_heap_flag() -> str:
    heap_env = os.environ.get("COMSOL55_MCP_JAVA_HEAP", "").strip()
    return f"-Xmx{heap_env}" if re.fullmatch(r"[0-9]+[kmgKMG]?", heap_env) else "-Xmx2g"


def build_standalone_java_cmd(
    root: Path,
    work: Path,
    main_class: str,
    encoded_args: list[str],
    *,
    is_graphics: bool = False,
) -> tuple[list[str], Path | None, dict[str, str], dict[str, str]]:
    """Build JRE 8 standalone Java command with DLL PATH/library-path and optional sw prefs."""
    arch = "win64" if sys.platform == "win32" else "glnxa64"
    java_exe = root / "java" / arch / "jre" / "bin" / ("java.exe" if sys.platform == "win32" else "java")
    if not java_exe.is_file():
        raise ComsolConnectionError(f"COMSOL 5.5 JRE executable not found at {java_exe}")

    isolated_preferences: Path | None = None
    preference_seed_hashes: dict[str, str] = {}
    gfx_flags: list[str] = []
    if is_graphics:
        isolated_preferences, preference_seed_hashes = prepare_graphics_preferences(root, work)
        gfx_flags = [
            "-Dcs.3drend=sw",
            "-Dcs.softwareimageexport=on",
            f"-Dcs.prefsdir={isolated_preferences}",
            f"-Dfl.prefsdir={isolated_preferences}",
            f"-Dcs.recoverydir={isolated_preferences / 'recoveries'}",
            f"-Dcs.tmpdir={isolated_preferences / 'tmp'}",
        ]
    else:
        # Ensure ZipMphLoader has a valid writable temp/recovery location even if ~/.comsol/v55 does not exist
        tmp_sub = work / "cs_tmp"
        rec_sub = work / "cs_recoveries"
        tmp_sub.mkdir(parents=True, exist_ok=True)
        rec_sub.mkdir(parents=True, exist_ok=True)
        gfx_flags = [
            f"-Dcs.tmpdir={tmp_sub}",
            f"-Dcs.recoverydir={rec_sub}",
        ]

    cp_args = runtime_classpath_args(root, work)
    lib_flags = standalone_library_path_flag(root)
    cmd = [
        str(java_exe),
        _java_heap_flag(),
        "-Xss4m",
        *lib_flags,
        *gfx_flags,
        *cp_args,
        main_class,
        *encoded_args,
    ]
    env = standalone_env(root, work)
    return cmd, isolated_preferences, preference_seed_hashes, env


def _run_standalone(
    root: Path,
    class_file: Path,
    args: list[str],
    *,
    process_runner: Callable[..., subprocess.CompletedProcess] | None = None,
    timeout_sec: float | None = None,
) -> subprocess.CompletedProcess:
    run_process = subprocess.run if process_runner is None else process_runner
    graphics = bool(args and args[0] in GRAPHICS_COMMANDS)
    with _java_workdir("c55_comsol_") as work:
        for cls in class_file.parent.glob("*.class"):
            shutil.copy2(cls, work / cls.name)
        encoded = [
            base64.b64encode(value.encode("utf-8")).decode("ascii")
            for value in [str(root.absolute()), *args]
        ]
        cmd, isolated_preferences, preference_seed_hashes, env = build_standalone_java_cmd(
            root,
            work,
            "ComsolStandalone55",
            encoded,
            is_graphics=graphics,
        )
        run_kwargs: dict[str, Any] = {
            "cwd": str(work),
            "env": env,
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
        }
        if timeout_sec is not None:
            run_kwargs["timeout"] = timeout_sec
        process = run_process(cmd, **run_kwargs)
        if isolated_preferences is not None:
            process.graphics_preferences_dir = str(isolated_preferences)  # type: ignore[attr-defined]
            process.graphics_preference_seed_hashes = preference_seed_hashes  # type: ignore[attr-defined]
        return process


def _raise_timeout_error(
    args: list[str],
    timeout_sec: float | None,
    exc: subprocess.TimeoutExpired,
) -> None:
    cmd_name = args[0] if args else "unknown"
    msg = f"[TIMEOUT_EXCEEDED] COMSOL 5.5 command '{cmd_name}' timed out after {timeout_sec}s"
    if cmd_name in _SOLVER_TIMEOUT_COMMANDS:
        raise SolverFailedError(msg, details=str(exc)) from exc
    raise ComsolConnectionError(msg, details=str(exc)) from exc


def _extract_bridge_json(stdout: str) -> Any:
    start_tag = "<<<JSON_START>>>"
    end_tag = "<<<JSON_END>>>"
    if start_tag in stdout and end_tag in stdout:
        json_str = stdout.split(start_tag, 1)[1].split(end_tag, 1)[0].strip()
        try:
            return json.loads(json_str)
        except json.JSONDecodeError:
            return None
    return None


def _run_bridge(
    args: list[str],
    root: Path | None = None,
    *,
    process_runner: Callable[..., subprocess.CompletedProcess] | None = None,
    timeout_sec: float | None = None,
) -> dict[str, Any]:
    root = root or find_comsol55_root()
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
    launch_reason = _standalone_preference(root, process_runner, args)
    if not launch_reason and not comsolbatch.is_file():
        raise ComsolConnectionError(f"comsolbatch executable not found at {comsolbatch}")

    process_options = {} if process_runner is None else {"process_runner": process_runner}
    standalone_options: dict[str, Any] = dict(process_options)
    if timeout_sec is not None:
        standalone_options["timeout_sec"] = timeout_sec
    class_file = ensure_bridge_compiled(root, **process_options)

    standalone_commands = (*GRAPHICS_COMMANDS, "discover-catalog", "inspect-interface", "export-to-java")
    run_process = subprocess.run if process_runner is None else process_runner

    if launch_reason or (sys.platform == "win32" and args and args[0] in standalone_commands):
        try:
            proc = _run_standalone(root, class_file, args, **standalone_options)
        except subprocess.TimeoutExpired as exc:
            _raise_timeout_error(args, timeout_sec, exc)
        launch_mode = "standalone_java_api"
        startup_failure = None
    else:
        extra_args = extra_comsolbatch_args()
        exec_class_file = class_file
        exec_cwd = class_file.parent
        custom_tmp = os.environ.get("COMSOL55_MCP_TMPDIR", "").strip()
        if custom_tmp:
            bridge_bin_dir = Path(custom_tmp) / "bridge55_bin"
            bridge_bin_dir.mkdir(parents=True, exist_ok=True)
            for f in class_file.parent.glob("*.class"):
                dest = bridge_bin_dir / f.name
                if not dest.is_file() or dest.stat().st_mtime < f.stat().st_mtime:
                    shutil.copy2(f, dest)
            exec_class_file = bridge_bin_dir / class_file.name
            exec_cwd = bridge_bin_dir

        cmd = [str(comsolbatch), "-nosave"]
        if args and args[0] in UNIVERSAL_COMMANDS:
            cmd.extend(["-classpathadd", to_safe_path(exec_class_file.parent)])
        cmd.extend(extra_args)
        cmd.extend(["-inputfile", str(exec_class_file), *args])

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
            with _native_temp_options() as opts:
                proc = run_process(cmd, **batch_kwargs, **opts)
        except subprocess.TimeoutExpired as exc:
            _raise_timeout_error(args, timeout_sec, exc)

        launch_mode = "comsolbatch"
        pre_parsed = _extract_bridge_json(proc.stdout or "")
        startup_failure = _batch_startup_failure(proc, pre_parsed if isinstance(pre_parsed, dict) else None)
        if startup_failure is not None and not _native_required():
            try:
                proc = _run_standalone(root, class_file, args, **standalone_options)
            except subprocess.TimeoutExpired as exc:
                _raise_timeout_error(args, timeout_sec, exc)
            launch_mode = "standalone_java_api"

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

    data: Any = None
    if start_tag in stdout and end_tag in stdout:
        json_str = stdout.split(start_tag, 1)[1].split(end_tag, 1)[0].strip()
        try:
            data = json.loads(json_str)
        except json.JSONDecodeError as err:
            raise ComsolConnectionError(
                f"Failed to decode JSON from ComsolBridge55: {err}\nRaw output: {json_str}"
            ) from err

    if data is not None and not isinstance(data, dict):
        raise ComsolConnectionError(
            f"ComsolBridge55 emitted invalid JSON payload: expected JSON object, got {type(data).__name__}"
        )

    if data and data.get("status") != "SUCCESS":
        err_code = data.get("error_code")
        if not isinstance(err_code, str):
            err_code = ERR_COMSOL_CONNECTION_FAILED
        msg = data.get("message", "Bridge execution failed")
        details = data.get("details", "")
        raw_preconditions = data.get("preconditions")
        preconditions = raw_preconditions if isinstance(raw_preconditions, dict) else None
        raise map_error(str(err_code), str(msg), str(details), preconditions=preconditions)

    if proc.returncode != 0:
        raise ComsolConnectionError(
            f"ComsolBridge55 process failed with exit code {proc.returncode}:\n"
            f"STDOUT:\n{stdout}\nSTDERR:\n{proc.stderr}"
        )

    if not data or data.get("status") != "SUCCESS":
        raise ComsolConnectionError(
            f"ComsolBridge55 execution produced invalid output without SUCCESS status "
            f"(exit code {proc.returncode}):\nSTDOUT:\n{stdout}\nSTDERR:\n{proc.stderr}"
        )

    op = data.get("operation")
    if not isinstance(op, str):
        if args and isinstance(args[0], str):
            op = str(args[0])
            data["operation"] = op
        else:
            raise ComsolConnectionError(
                "ComsolBridge55 JSON response missing valid string field 'operation'"
            )

    _validate_bridge_response_schema(op, data)

    data.setdefault("log", stdout)
    data["launch_mode"] = launch_mode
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
            "seed_preferences_sha256": getattr(proc, "graphics_preference_seed_hashes", {}),
        }
    if startup_failure is not None:
        data["batch_startup_failure"] = startup_failure
        _remember_recovery(root, process_runner)
    if launch_reason:
        data["launch_reason"] = launch_reason
    return data


def _validate_bridge_response_schema(op: str, data: dict[str, Any]) -> None:
    if op == "inspect_api":
        if "comsol_version" not in data or "api_specification" not in data:
            raise ComsolConnectionError("Schema violation in inspect_api response")
    elif op == "inspect_model":
        if "model_tag" not in data or "parameters" not in data or "components" not in data:
            raise ComsolConnectionError("Schema violation in inspect_model response")
    elif op == "update_parameter":
        if "param_name" not in data or "new_expr" not in data or "readback_value" not in data:
            raise ComsolConnectionError("Schema violation in update_parameter response")
    elif op == "run_study":
        if (
            "study_tag" not in data
            or "elapsed_ms" not in data
            or "sol_tags" not in data
            or "solution_stats" not in data
        ):
            raise ComsolConnectionError("Schema violation in run_study response")
    elif op == "discover_catalog":
        required = ("comsol_version", "licensed_products", "physics_interfaces", "multiphysics_couplings")
        if any(k not in data for k in required):
            raise ComsolConnectionError("Schema violation in discover_catalog response")
    elif op == "inspect_interface":
        if "id" not in data and "interface_id" not in data and "preconditions" not in data:
            raise ComsolConnectionError("Schema violation in inspect_interface response")
    elif op == "create_model":
        if any(k not in data for k in ("output_model", "comp_tag", "geom_tag")):
            raise ComsolConnectionError("Schema violation in create_model response")
    elif op == "run_workflow":
        if "stage_results" not in data:
            raise ComsolConnectionError("Schema violation in run_workflow response")
    elif op == "inspect_node":
        if "node_path" not in data and "properties" not in data:
            raise ComsolConnectionError("Schema violation in inspect_node response")
    elif op == "eval_expressions":
        if "results" not in data:
            raise ComsolConnectionError("Schema violation in eval_expressions response")
    elif op == "export_to_java":
        if "output_java_path" not in data:
            raise ComsolConnectionError("Schema violation in export_to_java response")
    elif op == "export_image":
        if "output_image_path" not in data or "plot_tag" not in data:
            raise ComsolConnectionError("Schema violation in export_image response")


def run_command(
    args: list[str],
    root: Path | None = None,
    *,
    process_runner: Callable[..., subprocess.CompletedProcess] | None = None,
    timeout_sec: float | None = None,
) -> dict[str, Any]:
    """Run one bridge command with an optional invocation-local process runner."""
    opts: dict[str, Any] = {}
    if process_runner is not None:
        opts["process_runner"] = process_runner
    if timeout_sec is not None:
        opts["timeout_sec"] = timeout_sec
    return _run_bridge(args, root=root, **opts)


def inspect_api(root: Path | None = None) -> dict[str, Any]:
    """Inspect current COMSOL 5.5 installation version and verified Java API specification."""
    return _run_bridge(["inspect-api"], root=root)


def inspect_model(model_path: Path | str, root: Path | None = None) -> dict[str, Any]:
    """Read full COMSOL 5.5 model structure in a strictly read-only manner."""
    model_path = Path(model_path)
    if not model_path.is_file():
        raise ModelNotFoundError(f"Model file does not exist: {model_path}")

    hash_before = compute_file_hash(model_path)
    res = _run_bridge(["inspect-model", str(model_path.resolve())], root=root)
    hash_after = compute_file_hash(model_path)
    if hash_before != hash_after:
        raise ModelValidationError(
            f"Integrity check failed: source model was modified during read-only inspection! "
            f"Before: {hash_before}, After: {hash_after}"
        )
    res["sha256"] = hash_after
    return res


def _paths_alias(src_p: Path, dst_p: Path) -> bool:
    """Return True if *src_p* and *dst_p* resolve to the same path or underlying hardlink/inode."""
    if src_p.resolve() == dst_p.resolve():
        return True
    try:
        if src_p.exists() and dst_p.exists() and os.path.samefile(src_p, dst_p):
            return True
    except OSError:
        pass
    return False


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
    if _paths_alias(model_path, output_path):
        raise ModelValidationError(
            "Refusing to overwrite original baseline model: source and output path are identical or hardlinked"
        )
    if not param_name or not param_name.strip():
        raise InvalidParameterError("Parameter name cannot be empty")
    if not param_expr or not param_expr.strip():
        raise InvalidParameterError("Parameter expression cannot be empty")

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

        hash_after = compute_file_hash(model_path)
        if hash_before != hash_after:
            quarantine_staging_file(staging_path, output_path, stage_id, reason="failed")
            raise ModelValidationError(
                f"Safety violation: original model file was modified during parameter update! "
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
    if _paths_alias(model_path, output_path):
        raise ModelValidationError(
            "Refusing to overwrite baseline model: source and output path are identical or hardlinked"
        )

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

        hash_after = compute_file_hash(model_path)
        if hash_before != hash_after:
            quarantine_staging_file(staging_path, output_path, stage_id, reason="failed")
            raise ModelValidationError(
                f"Safety violation: source model was modified during study run! "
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


def _encode_json_arg(payload: Any) -> str:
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
    """Discover all installed COMSOL 5.5 physics interfaces, couplings, and licensed modules."""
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
    """Inspect a single COMSOL 5.5 physics or multiphysics coupling interface."""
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
    """Create a blank COMSOL 5.5 model via atomic staging."""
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
    """Execute a declarative workflow with CoW, SHA-256 verification, and atomic staging."""
    if not isinstance(workflow_plan, dict):
        raise InvalidParameterError("workflow_plan must be a dictionary")

    src_p = Path(source_model) if source_model is not None else None
    out_p = Path(output_model) if output_model is not None else None

    hash_before: str | None = None
    if src_p is not None:
        if not src_p.is_file():
            raise ModelNotFoundError(f"Source model file does not exist: {src_p}")
        for stage, target, _ in staged_exports:
            if _paths_alias(src_p, stage) or _paths_alias(src_p, target):
                raise ModelValidationError("Refusing to overwrite source model via workflow export")
        hash_before = compute_file_hash(src_p)

    if out_p is not None:
        _validate_output_target(out_p, ".mph")
        if src_p is not None and _paths_alias(src_p, out_p):
            raise ModelValidationError(
                "Refusing to overwrite source model: source and output path are identical or hardlinked"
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
        if not staged_exports:
            if model is not None:
                publish_staging_file(*model, allow_overwrite=allow_overwrite)
                result["output_sha256"] = compute_file_hash(model[1])
            return
        files = staged_exports + ((model,) if model is not None else ())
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
    """Evaluate numerical expressions on a solved COMSOL 5.5 model without mutating the file."""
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
    """Export a COMSOL 5.5 .mph model to equivalent Java source via atomic staging."""
    src_p = Path(model_path)
    out_p = Path(output_java_path)
    if not src_p.is_file():
        raise ModelNotFoundError(f"Source model file does not exist: {src_p}")
    _validate_output_target(out_p, ".java")
    if not out_p.stem.replace("$", "_").isidentifier():
        raise InvalidParameterError("Use a Java class name as the filename, e.g. Channel.java")
    if _paths_alias(src_p, out_p):
        raise ModelValidationError("Source and output path cannot be identical or hardlinked")

    hash_before = compute_file_hash(src_p)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    staging_dir = out_p.parent / ".staging"
    staging_dir.mkdir(parents=True, exist_ok=True)
    stage_id = uuid.uuid4().hex[:12]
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
    """Render a COMSOL 5.5 plot group to PNG via isolated software rendering and atomic staging."""
    src_p = Path(model_path)
    out_p = Path(output_image_path)
    if not src_p.is_file():
        raise ModelNotFoundError(f"Source model file does not exist: {src_p}")
    _validate_output_target(out_p, ".png")
    if _paths_alias(src_p, out_p):
        raise ModelValidationError("Source and output path cannot be identical or hardlinked")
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


__all__ = [
    "ApiUnsupportedError",
    "ComsolConnectionError",
    "ComsolError",
    "ERR_API_UNSUPPORTED",
    "ERR_COMSOL_CONNECTION_FAILED",
    "ERR_INVALID_PARAMETER",
    "ERR_INVALID_UNIT",
    "ERR_MODEL_NOT_FOUND",
    "ERR_MODEL_VALIDATION_FAILED",
    "ERR_NODE_NOT_FOUND",
    "ERR_SOLVER_FAILED",
    "GRAPHICS_COMMANDS",
    "InvalidParameterError",
    "InvalidUnitError",
    "ModelNotFoundError",
    "ModelValidationError",
    "NodeNotFoundError",
    "SolverFailedError",
    "UNIVERSAL_CLASS_NAMES",
    "UNIVERSAL_COMMANDS",
    "_atomic_publish_new_file",
    "_is_file_locked",
    "_posix_rename_noreplace",
    "_safe_quarantine_move",
    "_safe_quarantine_move_dir",
    "build_standalone_java_cmd",
    "collect_comsol55_jars",
    "compile_classpath",
    "compile_java_sources",
    "compute_file_hash",
    "comsol_solver_lock",
    "create_blank_model",
    "discover_catalog",
    "downsample_bridge_payload",
    "ensure_bridge_compiled",
    "eval_expressions_command",
    "export_image_command",
    "export_to_java_command",
    "extra_comsolbatch_args",
    "file_publish_lock",
    "find_comsol55_root",
    "find_comsol_root",
    "find_jdt_jar",
    "get_comsol55_info",
    "get_comsol_bin_dir",
    "inspect_api",
    "inspect_interface_command",
    "inspect_model",
    "inspect_node_command",
    "is_pid_alive",
    "is_task_active",
    "java_temp_options",
    "java_temp_roots",
    "java_work_arg",
    "launcher_root",
    "list_quarantine_records",
    "map_error",
    "prepare_graphics_preferences",
    "publish_staging_file",
    "publish_staging_group",
    "quarantine_staging_dir",
    "quarantine_staging_file",
    "record_launcher_root",
    "recover_unclaimed_staging",
    "run_command",
    "run_study",
    "run_workflow_command",
    "runtime_classpath_args",
    "standalone_env",
    "standalone_library_path_flag",
    "task_staging_session",
    "to_safe_path",
    "update_parameter",
]
