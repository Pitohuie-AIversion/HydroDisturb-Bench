"""COMSOL 5.5 vs 6.4 compatibility, Java 7 (-1.7) compliance, and namespace isolation tests."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from conftest import CONFIGS_DIR, JAVA_DIR, PACKAGE_ROOT, SRC_ROOT, make_completed_process

from comsol55_mcp import (
    errors,
    java_bridge,
    job_worker,
    jobs,
    license_probe,
    model_guard,
    quality_reader,
    toolbox,
)

_REQUIRED_JAVA_SOURCES = (
    "ComsolBridge55.java",
    "ComsolStandalone55.java",
    "UniversalWorkflowBridge55.java",
)


def _strip_java_comments_and_strings(source: str) -> str:
    """Remove Java // comments, /* */ comments, and string/char literals for static code scanning."""
    out: list[str] = []
    i = 0
    n = len(source)
    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""
        if ch == "/" and nxt == "/":
            i += 2
            while i < n and source[i] != "\n":
                i += 1
            out.append("\n")
        elif ch == "/" and nxt == "*":
            i += 2
            while i + 1 < n and not (source[i] == "*" and source[i + 1] == "/"):
                if source[i] == "\n":
                    out.append("\n")
                i += 1
            i += 2
            out.append(" ")
        elif ch == '"':
            i += 1
            while i < n:
                if source[i] == "\\":
                    i += 2
                    continue
                if source[i] == '"':
                    i += 1
                    break
                i += 1
            out.append('""')
        elif ch == "'":
            i += 1
            while i < n:
                if source[i] == "\\":
                    i += 2
                    continue
                if source[i] == "'":
                    i += 1
                    break
                i += 1
            out.append("''")
        else:
            out.append(ch)
            i += 1
    return "".join(out)


class TestJava7And64DiffStaticCompliance:
    @pytest.mark.parametrize("filename", _REQUIRED_JAVA_SOURCES)
    def test_java_sources_comply_with_java7_and_omit_64_only_apis(self, filename: str) -> None:
        src_path = JAVA_DIR / filename
        assert src_path.is_file(), f"Missing Java source: {src_path}"
        raw = src_path.read_text(encoding="utf-8")
        code = _strip_java_comments_and_strings(raw)

        # Java 8+ syntax / JDK 9+ APIs forbidden under Eclipse JDT 3.8.2 (-1.7) on JRE 8
        assert not re.search(r"\bvar\s+[A-Za-z_]\w*\s*=", code), f"{filename} uses Java 10+ 'var'"
        assert "->" not in code, f"{filename} uses Java 8+ lambda '->'"
        assert "::" not in code, f"{filename} uses Java 8+ method reference '::'"
        for forbidden in (
            "List.of(",
            "Set.of(",
            "Map.of(",
            "com.sun.jna",
            "ProcessHandle",
            "getPlatformClassLoader",
            "Files.readString",
            "Files.writeString",
            ".isBlank(",
        ):
            assert forbidden not in code, f"{filename} references forbidden token {forbidden!r}"

        # COMSOL 6.4-only Model APIs absent from COMSOL 5.5
        forbidden_64_apis = (
            ".hasTag(",
            "ThermodynamicsFeature",
            "ExternalInterfaceFeature",
            "ColorTableFeature",
            "ConfigurationFeature",
            ".envmap(",
            ".thermodynamics(",
            ".externalInterface(",
            ".colorTable(",
            ".configuration(",
            "getEntityFromModelPath",
            "excludeComputedDataInMph",
            ".lockMesh(",
            ".isLocked(",
            "exportTemplateFile",
            "importTemplateFile",
            ".addRows(",
            "isHiddenInModelWizard",
            "optionalCouplingTypes",
            ".extTol(",
            ".compatibleMeshesTol(",
            ".contactSearchDist(",
            ".contactSearchTol(",
            ".contactSelectionType(",
            ".excludeSource(",
            ".excludeDestination(",
            ".getArea(",
            ".getPerimeter(",
            ".clip(",
        )
        for api_call in forbidden_64_apis:
            assert api_call not in code, f"{filename} calls COMSOL 6.4-only API {api_call!r}"

        # ApplModeID in 5.5 omits isPubliclyHidden / isDeprecated / isReplaced / isDevelop / isPDE
        # (only MultiphysicsCouplingID exposes isPubliclyHidden/isDeprecated/isReplaced/isDevelop).
        assert "mode.isPubliclyHidden(" not in code
        assert "mode.isDeprecated(" not in code
        assert "mode.isReplaced(" not in code
        assert "mode.isDevelop(" not in code
        assert "mode.isPDE(" not in code

    def test_namespace_isolation_no_hydrobench_references(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        forbidden_tokens = ("HYDROBENCH_", "hydro_disturb_bench", ".hydrodisturb")
        checked = 0
        for path in sorted((SRC_ROOT / "comsol55_mcp").rglob("*.py")):
            text = path.read_text(encoding="utf-8")
            checked += 1
            for tok in forbidden_tokens:
                assert tok not in text, f"Namespace leak {tok!r} in {path}"
        for cfg in sorted(CONFIGS_DIR.glob("*.json")):
            text = cfg.read_text(encoding="utf-8")
            checked += 1
            for tok in forbidden_tokens:
                assert tok not in text, f"Namespace leak {tok!r} in {cfg}"
        assert checked >= 28

        monkeypatch.delenv("COMSOL55_MCP_JOB_DIR", raising=False)
        default_job_root = jobs.root()
        assert ".comsol55_mcp" in str(default_job_root)
        assert ".hydrodisturb" not in str(default_job_root)

        custom_dir = tmp_path / "custom_55_jobs"
        monkeypatch.setenv("COMSOL55_MCP_JOB_DIR", str(custom_dir))
        assert jobs.root() == custom_dir.resolve()

    def test_milestone2_generated_java_snippets_are_java7_compliant(self, tmp_path: Path) -> None:
        dummy_src = tmp_path / "m.mph"
        dummy_src.write_bytes(b"mph")
        snippets = {
            "toolbox.execute_java": toolbox._render_dynamic_executor_java(
                'model.param().set("L", "1[m]");', is_graphics=False
            ),
            "toolbox.execute_java_gfx": toolbox._render_dynamic_executor_java(
                'model.result("pg1").run();', is_graphics=True
            ),
            "license_probe": license_probe._snippet(dummy_src, ["COMSOL"], True),
            "model_guard": model_guard.snippet(
                [{"study": "std1"}, {"solver": "sol1", "times": [0.0, 0.5, 1.0]}],
                "physics",
                [{"component": "comp1", "selection": "sel1", "method": "IntSurface"}],
            ),
            "quality_reader": quality_reader.evaluation_code(
                [
                    {
                        "name": "q1",
                        "method": "IntSurface",
                        "expression": "T",
                        "unit": "K",
                        "component": "comp1",
                        "selection": "sel1",
                    }
                ],
                study=True,
            ),
            "job_worker._time_check": job_worker._time_check(
                {"times": [0.0, 0.5, 1.0], "timeline": [0.0, 0.5, 1.0]}
            ),
        }
        for name, snippet in snippets.items():
            code = _strip_java_comments_and_strings(snippet)
            assert not re.search(r"\bvar\s+[A-Za-z_]\w*\s*=", code), f"{name} uses 'var'"
            assert "->" not in code, f"{name} uses lambda '->'"
            assert "::" not in code, f"{name} uses method ref '::'"
            for forbidden in (
                "List.of(",
                "Set.of(",
                "Map.of(",
                "com.sun.jna",
                "ProcessHandle",
                "getPlatformClassLoader",
                "Files.readString",
                "Files.writeString",
                ".isBlank(",
                ".hasTag(",
            ):
                assert forbidden not in code, f"{name} contains forbidden token {forbidden!r}"


class TestConfigsManifests:
    def test_compatibility_matrix_json_schema_and_diffs(self) -> None:
        matrix_path = CONFIGS_DIR / "compatibility_matrix.json"
        assert matrix_path.is_file()
        data = json.loads(matrix_path.read_text(encoding="utf-8"))

        assert data["target_comsol_version"] == "5.5"
        assert data["verified_build"] == "5.5.0.359"
        assert data["reference_comsol_version"] == "6.4"

        tc = data["toolchain"]
        assert tc["javac_present"] is False
        assert tc["compiler"]["source_target_compliance"] == "-1.7"
        assert tc["compiler"]["wildcard_classpath_supported"] is False
        assert "-1.7" in tc["compiler"]["flags"]
        assert "-proc:none" in tc["compiler"]["flags"]
        assert "-XX:+UseAllWindowsProcessorGroups" in tc["unsupported_jvm_flags"]

        diff_ids = {item["id"] for item in data["model_api_differences"]}
        for expected_id in (
            "list_has_tag",
            "appl_mode_id_visibility",
            "multiphysics_coupling_id_extra",
            "model_metadata_extended",
            "model_get_entity_from_path",
            "model_envmap",
            "model_thermodynamics",
            "model_external_interface",
            "results_color_table",
            "results_configuration",
            "table_add_rows",
            "report_templates",
            "mesh_lock",
            "multiphysics_nested_features",
            "pair_contact_props",
            "geom_measure_final",
            "view_clip",
        ):
            assert expected_id in diff_ids

        ns = data["environment_namespace"]
        assert ns["root_env"] == "COMSOL55_ROOT"
        assert ns["job_dir_env"] == "COMSOL55_MCP_JOB_DIR"
        assert ns["default_job_dir"] == "~/.comsol55_mcp/jobs"
        assert ns["lock_dir_env"] == "COMSOL55_MCP_LOCK_DIR"

    def test_mcp_config_json_points_to_comsol55_mcp(self) -> None:
        cfg_path = CONFIGS_DIR / "mcp_config.json"
        assert cfg_path.is_file()
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        srv = data["mcpServers"]["comsol55_mcp"]
        assert any("comsol55_mcp" in a for a in srv["args"])
        assert srv["env"]["COMSOL55_ROOT"].endswith("COMSOL55\\Multiphysics")
        assert "COMSOL55_MCP_LAUNCH_MODE" in srv["env"]
        assert "COMSOL55_MCP_JAVA_HEAP" in srv["env"]

    def test_pyproject_packages_java_sources(self) -> None:
        pyproject = (PACKAGE_ROOT / "pyproject.toml").read_text(encoding="utf-8")
        assert 'comsol55-mcp = "comsol55_mcp.server:main"' in pyproject
        assert '"comsol55_mcp.java" = ["*.java"]' in pyproject


class TestJavaBridge55ToolchainAdaptations:
    def test_root_discovery_rejects_64_and_accepts_55(
        self, tmp_path: Path, fake_comsol55_root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake_64 = tmp_path / "COMSOL64" / "Multiphysics"
        arch = "win64" if java_bridge.sys.platform == "win32" else "glnxa64"
        (fake_64 / "bin" / arch).mkdir(parents=True)
        (fake_64 / "plugins").mkdir(parents=True)
        (fake_64 / "readme.txt").write_text("COMSOL 6.4.0.429 README\n", encoding="utf-8")

        monkeypatch.setenv("COMSOL55_ROOT", str(fake_64))
        with pytest.raises(errors.ComsolConnectionError):
            java_bridge.find_comsol55_root()

        monkeypatch.setenv("COMSOL55_ROOT", str(fake_comsol55_root))
        assert java_bridge.find_comsol55_root() == fake_comsol55_root

        # Non-5.5 COMSOL_ROOT is ignored when COMSOL55_ROOT is unset
        monkeypatch.delenv("COMSOL55_ROOT", raising=False)
        monkeypatch.setenv("COMSOL_ROOT", str(fake_64))
        assert not java_bridge._is_comsol55_root(fake_64)

    def test_compile_classpath_explicit_jars_no_wildcards_no_slf4j(
        self, fake_comsol55_root: Path, tmp_path: Path
    ) -> None:
        work = tmp_path / "work"
        work.mkdir()
        cp = java_bridge.compile_classpath(fake_comsol55_root, work)
        assert "*" not in cp
        assert "org.osgi.slf4j.osgi" not in cp
        assert "com.comsol.model_1.0.0.jar" in cp
        assert "com.comsol.api_1.0.0.jar" in cp

    def test_compile_java_sources_uses_jdt_17_proc_none(
        self, fake_comsol55_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("COMSOL55_MCP_COMPILER", raising=False)
        work = tmp_path / "jdt_work"
        recorded: list[list[str]] = []

        def mock_runner(cmd: list[str], **kwargs: Any) -> Any:
            recorded.append(cmd)
            for name in ("ComsolBridge55.class", "ComsolStandalone55.class"):
                (work / name).write_bytes(b"\xca\xfe\xba\xbe")
            return make_completed_process(cmd, returncode=0)

        java_bridge.compile_java_sources(
            fake_comsol55_root,
            [JAVA_DIR / "ComsolBridge55.java", JAVA_DIR / "ComsolStandalone55.java"],
            work,
            required_classes=[work / "ComsolBridge55.class", work / "ComsolStandalone55.class"],
            process_runner=mock_runner,
        )
        assert len(recorded) == 1
        cmd = recorded[0]
        assert "org.eclipse.jdt.internal.compiler.batch.Main" in cmd
        assert "-1.7" in cmd
        assert "-proc:none" in cmd
        assert "-1.8" not in cmd
        assert not any("javac" in part.lower() for part in cmd)
        assert not any("*" in part for part in cmd)
        assert (work / "compile_cp.args").is_file()

    def test_standalone_cmd_omits_jdk16_flags_and_seeds_fallback_graphics_prefs(
        self, fake_comsol55_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake_home = tmp_path / "home"
        fake_home.mkdir()
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
        monkeypatch.setenv("COMSOL55_MCP_JAVA_HEAP", "4g")

        work = tmp_path / "standalone_work"
        work.mkdir()
        cmd, prefs_dir, hashes, env = java_bridge.build_standalone_java_cmd(
            fake_comsol55_root,
            work,
            "ComsolStandalone55",
            ["dGVzdA=="],
            is_graphics=True,
        )
        assert "-Xmx4g" in cmd
        assert "-XX:+UseAllWindowsProcessorGroups" not in cmd
        assert "-Dcs.3drend=sw" in cmd
        assert prefs_dir is not None and prefs_dir.is_dir()
        assert (prefs_dir / "comsol.prefs").is_file()
        assert (prefs_dir / "comsolserver.prefs").is_file()
        prefs_text = (prefs_dir / "comsol.prefs").read_text(encoding="utf-8")
        assert "graphics.rendering.3drend=sw" in prefs_text
        assert "graphics.rendering.3drend=ogl" not in prefs_text
        assert "comsol.prefs" in hashes and "comsolserver.prefs" in hashes
        assert any(part.startswith("-Djava.library.path=") for part in cmd)
        path_key = "PATH" if java_bridge.sys.platform == "win32" else "LD_LIBRARY_PATH"
        assert str(fake_comsol55_root / "bin") in env[path_key]

    def test_extra_comsolbatch_args_uses_comsol55_namespace(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("COMSOL55_MCP_NP", "16")
        monkeypatch.setenv("COMSOL55_MCP_NUMASETS", "1")
        monkeypatch.setenv("COMSOL55_MCP_NUMAFIRST", "0")
        monkeypatch.setenv("COMSOL55_MCP_BATCH_ARGS", "-recover -alwayssave")

        args = java_bridge.extra_comsolbatch_args()
        assert args == [
            "-np",
            "16",
            "-numasets",
            "1",
            "-numafirst",
            "0",
            "-recover",
            "-alwayssave",
        ]


def _installed_comsol55_with_jdt() -> Path | None:
    try:
        root = java_bridge.find_comsol55_root()
    except errors.ComsolConnectionError:
        return None
    info = java_bridge.get_comsol55_info(root)
    if info.get("java_exists") and info.get("jdt_compiler_jar"):
        return root
    return None


@pytest.mark.skipif(
    _installed_comsol55_with_jdt() is None,
    reason="COMSOL 5.5 JRE and Eclipse JDT compiler not present on host",
)
def test_real_jdt_17_compiles_all_bridge_java_sources(tmp_path: Path) -> None:
    root = _installed_comsol55_with_jdt()
    assert root is not None
    sources = [JAVA_DIR / name for name in _REQUIRED_JAVA_SOURCES]
    required = [
        tmp_path / "ComsolBridge55.class",
        tmp_path / "ComsolStandalone55.class",
        *(tmp_path / name for name in java_bridge.UNIVERSAL_CLASS_NAMES),
    ]
    java_bridge.compile_java_sources(
        root,
        sources,
        tmp_path,
        required_classes=required,
        timeout_sec=120.0,
    )
    for cls in required:
        assert cls.is_file() and cls.stat().st_size > 0
