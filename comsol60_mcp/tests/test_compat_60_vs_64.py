"""COMSOL 6.0 vs 6.4 compatibility, Java 11 (javac) compliance, and namespace isolation tests."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from conftest import CONFIGS_DIR, JAVA_DIR, PACKAGE_ROOT, SRC_ROOT, make_completed_process

from comsol60_mcp import (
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
    "ComsolBridge60.java",
    "ComsolStandalone60.java",
    "UniversalWorkflowBridge60.java",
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


class TestJava11And64DiffStaticCompliance:
    @pytest.mark.parametrize("filename", _REQUIRED_JAVA_SOURCES)
    def test_java_sources_have_no_bom_adapt_60_and_omit_64_only_apis(
        self, filename: str
    ) -> None:
        src_path = JAVA_DIR / filename
        assert src_path.is_file(), f"Missing Java source: {src_path}"
        raw_bytes = src_path.read_bytes()
        assert not raw_bytes.startswith(b"\xef\xbb\xbf"), f"{filename} has UTF-8 BOM (javac rejects BOM)"

        raw = raw_bytes.decode("utf-8")
        code = _strip_java_comments_and_strings(raw)

        # COMSOL 6.4-only APIs still ABSENT in COMSOL 6.0
        forbidden_64_apis = (
            ".hasTag(",
            "ColorTableFeature",
            "ConfigurationFeature",
            ".envmap(",
            ".colorTable(",
            ".configuration(",
            ".lockMesh(",
            ".isLocked(",
            ".extTol(",
            ".compatibleMeshesTol(",
            ".contactSearchDist(",
            ".contactSearchTol(",
            ".contactSelectionType(",
            ".manualFrame(",
            ".excludeSource(",
            ".excludeDestination(",
            ".getArea(",
            ".getPerimeter(",
        )
        for api_call in forbidden_64_apis:
            assert api_call not in code, f"{filename} calls COMSOL 6.4-only API {api_call!r}"

        # ApplModeID in 6.0 exposes isPDE(), but still omits the 6 wizard visibility methods
        for absent_mode_method in (
            "mode.isHiddenInModelWizard(",
            "mode.isPubliclyHidden(",
            "mode.isDeprecated(",
            "mode.isReplaced(",
            "mode.isDevelop(",
            "mode.isVisible(",
        ):
            assert absent_mode_method not in code, (
                f"{filename} calls absent COMSOL 6.0 ApplModeID method {absent_mode_method!r}"
            )

    def test_60_supported_apis_are_adopted_in_java_bridge(self) -> None:
        standalone_src = (JAVA_DIR / "ComsolStandalone60.java").read_text(encoding="utf-8")
        assert 'NativeLibrary.getInstance("kernel32")' in standalone_src
        assert "AddDllDirectory" in standalone_src
        assert "SetDefaultDllDirectories" in standalone_src
        init_idx = standalone_src.index("ModelUtil.initStandalone(graphics)")
        set_rend_idx = standalone_src.index('ModelUtil.setPreference("graphics.rendering.3drend", "sw")')
        set_sw_idx = standalone_src.index('ModelUtil.setPreference("graphics.image.softwareimageexport", "on")')
        assert init_idx < set_rend_idx
        assert init_idx < set_sw_idx

        univ_src = (JAVA_DIR / "UniversalWorkflowBridge60.java").read_text(encoding="utf-8")
        for expected_60_api in (
            "model.thermodynamics()",
            "model.externalInterface()",
            "excludeComputedDataInMph",
            "getEntityFromModelPath",
            ".addRows(",
            "exportTemplateFile",
            "importTemplateFile",
            ".clip(",
            "mode.isPDE()",
            "isHiddenInModelWizard",
            "optionalCouplingTypes",
            "requiredCouplingTypes",
            "elementwise",
        ):
            assert expected_60_api in univ_src, (
                f"UniversalWorkflowBridge60.java should adopt COMSOL 6.0 API {expected_60_api!r}"
            )

    def test_namespace_isolation_no_hydrobench_or_comsol55_references(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        forbidden_tokens = (
            "HYDROBENCH_",
            "hydro_disturb_bench",
            ".hydrodisturb",
            "comsol55_mcp",
            "COMSOL55_",
            "org.eclipse.jdt.core",
        )
        checked = 0
        for path in sorted((SRC_ROOT / "comsol60_mcp").rglob("*.py")):
            text = path.read_text(encoding="utf-8")
            checked += 1
            for tok in forbidden_tokens:
                assert tok not in text, f"Namespace/toolchain leak {tok!r} in {path}"
        for cfg in sorted(CONFIGS_DIR.glob("*.json")):
            text = cfg.read_text(encoding="utf-8")
            checked += 1
            for tok in forbidden_tokens:
                assert tok not in text, f"Namespace/toolchain leak {tok!r} in {cfg}"
        assert checked >= 28

        monkeypatch.delenv("COMSOL60_MCP_JOB_DIR", raising=False)
        default_job_root = jobs.root()
        assert ".comsol60_mcp" in str(default_job_root)
        assert ".hydrodisturb" not in str(default_job_root)
        assert ".comsol55_mcp" not in str(default_job_root)

        custom_dir = tmp_path / "custom_60_jobs"
        monkeypatch.setenv("COMSOL60_MCP_JOB_DIR", str(custom_dir))
        assert jobs.root() == custom_dir.resolve()

    def test_generated_java_snippets_omit_has_tag_and_bom(self, tmp_path: Path) -> None:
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
            assert not snippet.startswith("\ufeff"), f"{name} contains BOM"
            code = _strip_java_comments_and_strings(snippet)
            assert ".hasTag(" not in code, f"{name} calls absent .hasTag("
            assert "com.sun.jna" in code or name != "toolbox.execute_java" or java_bridge.sys.platform != "win32"


class TestConfigsManifests:
    def test_compatibility_matrix_json_schema_and_diffs(self) -> None:
        matrix_path = CONFIGS_DIR / "compatibility_matrix.json"
        assert matrix_path.is_file()
        data = json.loads(matrix_path.read_text(encoding="utf-8"))

        assert data["target_comsol_version"] == "6.0"
        assert data["verified_build"] == "6.0.0.318"
        assert data["reference_comsol_version"] == "6.4"

        tc = data["toolchain"]
        assert tc["bundled_jre"] == "11.0.13"
        assert tc["javac_present"] is True
        assert tc["compiler"]["primary"] == "javac.exe"
        assert tc["compiler"]["source_target_compliance"] == "11"
        assert tc["compiler"]["wildcard_classpath_supported"] is False
        assert tc["compiler"]["jdt_supported"] is False
        assert "-proc:none" in tc["compiler"]["flags"]
        assert "-XX:+UseAllWindowsProcessorGroups" in tc["unsupported_jvm_flags"]
        assert "org.osgi.slf4j.osgi*.jar" in tc["excluded_libraries"]

        diff_map = {item["id"]: item for item in data["model_api_differences"]}
        for expected_id in (
            "list_has_tag",
            "appl_mode_id_visibility",
            "appl_mode_id_is_pde",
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
            "pair_elementwise",
            "pair_contact_props",
            "geom_measure_final",
            "geom_export_set_type",
            "ode_field",
            "view_clip",
        ):
            assert expected_id in diff_map

        assert diff_map["model_thermodynamics"]["behavior"] == "supported"
        assert diff_map["model_external_interface"]["behavior"] == "supported"
        assert diff_map["pair_elementwise"]["behavior"] == "supported"
        assert diff_map["model_envmap"]["behavior"] == "API_UNSUPPORTED"
        assert diff_map["results_color_table"]["behavior"] == "API_UNSUPPORTED"
        assert diff_map["results_configuration"]["behavior"] == "API_UNSUPPORTED"
        assert diff_map["mesh_lock"]["behavior"] == "API_UNSUPPORTED"
        assert diff_map["ode_field"]["behavior"] == "API_UNSUPPORTED"
        assert diff_map["geom_export_set_type"]["behavior"] == "API_UNSUPPORTED"

        ns = data["environment_namespace"]
        assert ns["root_env"] == "COMSOL60_ROOT"
        assert ns["job_dir_env"] == "COMSOL60_MCP_JOB_DIR"
        assert ns["default_job_dir"] == "~/.comsol60_mcp/jobs"
        assert ns["lock_dir_env"] == "COMSOL60_MCP_LOCK_DIR"

    def test_mcp_config_json_points_to_comsol60_mcp(self) -> None:
        cfg_path = CONFIGS_DIR / "mcp_config.json"
        assert cfg_path.is_file()
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        srv = data["mcpServers"]["comsol60_mcp"]
        assert any("comsol60_mcp" in a for a in srv["args"])
        assert any("runpy" in a for a in srv["args"])
        assert srv["env"]["COMSOL60_ROOT"].endswith("COMSOL60\\Multiphysics")
        assert srv["env"]["KMP_AFFINITY"] == "disabled"
        assert "COMSOL60_MCP_LAUNCH_MODE" in srv["env"]
        assert "COMSOL60_MCP_JAVA_HEAP" in srv["env"]

    def test_pyproject_packages_java_sources(self) -> None:
        pyproject = (PACKAGE_ROOT / "pyproject.toml").read_text(encoding="utf-8")
        assert 'comsol60-mcp = "comsol60_mcp.server:main"' in pyproject
        assert '"comsol60_mcp.java" = ["*.java"]' in pyproject


class TestJavaBridge60ToolchainAdaptations:
    def test_root_discovery_rejects_55_and_64_and_accepts_60(
        self, tmp_path: Path, fake_comsol60_root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        arch = "win64" if java_bridge.sys.platform == "win32" else "glnxa64"
        for ver_dir, readme_ver in (("COMSOL55", "5.5.0.359"), ("COMSOL64", "6.4.0.429")):
            bad_root = tmp_path / ver_dir / "Multiphysics"
            (bad_root / "bin" / arch).mkdir(parents=True)
            (bad_root / "plugins").mkdir(parents=True)
            (bad_root / "readme.txt").write_text(f"COMSOL {readme_ver} README\n", encoding="utf-8")

            monkeypatch.setenv("COMSOL60_ROOT", str(bad_root))
            with pytest.raises(errors.ComsolConnectionError):
                java_bridge.find_comsol60_root()

            monkeypatch.delenv("COMSOL60_ROOT", raising=False)
            monkeypatch.setenv("COMSOL_ROOT", str(bad_root))
            assert not java_bridge._is_comsol60_root(bad_root)

        monkeypatch.setenv("COMSOL60_ROOT", str(fake_comsol60_root))
        assert java_bridge.find_comsol60_root() == fake_comsol60_root

    def test_compile_and_runtime_classpath_exclude_slf4j_and_wildcards(
        self, fake_comsol60_root: Path, tmp_path: Path
    ) -> None:
        work = tmp_path / "work"
        work.mkdir()
        jars = java_bridge.collect_comsol60_jars(fake_comsol60_root)
        jar_names = {j.name for j in jars}
        assert "com.comsol.model_1.0.0.jar" in jar_names
        assert "com.sun.jna_5.8.0.v20210503-0343.jar" in jar_names
        assert "org.osgi.slf4j.osgi_1.0.0.jar" not in jar_names

        cp = java_bridge.compile_classpath(fake_comsol60_root, work)
        assert "*" not in cp
        assert "org.osgi.slf4j.osgi" not in cp
        assert "com.comsol.model_1.0.0.jar" in cp
        assert "com.comsol.api_1.0.0.jar" in cp

        rt_args = java_bridge.runtime_classpath_args(fake_comsol60_root, work)
        assert rt_args[0] == "-cp"
        assert "*" not in rt_args[1]
        assert (work / "comsol60_runtime.jar").is_file()

    def test_compile_java_sources_uses_javac_11_and_rejects_jdt(
        self, fake_comsol60_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        work = tmp_path / "javac_work"
        recorded: list[list[str]] = []

        def mock_runner(cmd: list[str], **kwargs: Any) -> Any:
            recorded.append(cmd)
            for name in ("ComsolBridge60.class", "ComsolStandalone60.class"):
                (work / name).write_bytes(b"\xca\xfe\xba\xbe")
            return make_completed_process(cmd, returncode=0)

        java_bridge.compile_java_sources(
            fake_comsol60_root,
            [JAVA_DIR / "ComsolBridge60.java", JAVA_DIR / "ComsolStandalone60.java"],
            work,
            required_classes=[work / "ComsolBridge60.class", work / "ComsolStandalone60.class"],
            process_runner=mock_runner,
        )
        assert len(recorded) == 1
        cmd = recorded[0]
        assert "javac" in Path(cmd[0]).name.lower()
        assert "-encoding" in cmd and "UTF-8" in cmd
        assert "-proc:none" in cmd
        assert "org.eclipse.jdt.internal.compiler.batch.Main" not in cmd
        assert not any("*" in part for part in cmd)
        assert (work / "compile_cp.args").is_file()

        # Verify javac-written sources have no UTF-8 BOM
        copied = (work / "ComsolBridge60.java").read_bytes()
        assert not copied.startswith(b"\xef\xbb\xbf")

        # JDT compiler preference must fail closed
        monkeypatch.setenv("COMSOL60_MCP_COMPILER", "jdt")
        with pytest.raises(errors.InvalidParameterError, match="jdt is unsupported"):
            java_bridge.compile_java_sources(
                fake_comsol60_root,
                [JAVA_DIR / "ComsolBridge60.java"],
                work,
                process_runner=mock_runner,
            )

    def test_v60_prefs_require_both_files_and_standalone_cmd_sets_dll_and_kmp(
        self, fake_comsol60_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake_home = tmp_path / "home"
        v60_dir = fake_home / ".comsol" / "v60"
        v60_dir.mkdir(parents=True)
        # Only comsol.prefs exists (missing comsolserver.prefs) -> must NOT seed from v60
        (v60_dir / "comsol.prefs").write_text("from.incomplete.v60=true\n", encoding="utf-8")
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
        monkeypatch.setenv("COMSOL60_MCP_JAVA_HEAP", "4g")

        work_incomplete = tmp_path / "standalone_incomplete"
        work_incomplete.mkdir()
        cmd, prefs_dir, hashes, env = java_bridge.build_standalone_java_cmd(
            fake_comsol60_root,
            work_incomplete,
            "ComsolStandalone60",
            ["dGVzdA=="],
            is_graphics=True,
        )
        assert "-Xmx4g" in cmd
        assert "-XX:+UseAllWindowsProcessorGroups" not in cmd
        assert "-Dcs.3drend=sw" in cmd
        assert "-Dcs.softwareimageexport=on" in cmd
        assert prefs_dir is not None and prefs_dir.is_dir()
        assert (prefs_dir / "recoveries").is_dir()
        assert (prefs_dir / "tmp").is_dir()
        prefs_text = (prefs_dir / "comsol.prefs").read_text(encoding="utf-8")
        assert "from.incomplete.v60" not in prefs_text
        assert "graphics.rendering.3drend=sw" in prefs_text
        assert "graphics.image.softwareimageexport=on" in prefs_text
        assert "comsol.prefs" in hashes and "comsolserver.prefs" in hashes

        assert any(part.startswith("-Djava.library.path=") for part in cmd)
        path_key = "PATH" if java_bridge.sys.platform == "win32" else "LD_LIBRARY_PATH"
        assert str(fake_comsol60_root / "bin") in env[path_key]
        assert str(fake_comsol60_root / "ext" / "sqlite") in env[path_key]
        if java_bridge.sys.platform == "win32":
            assert env.get("KMP_AFFINITY") == "disabled"

        # Now add comsolserver.prefs so BOTH files exist -> should seed from v60
        (v60_dir / "comsolserver.prefs").write_text("# real v60 server prefs\n", encoding="utf-8")
        work_complete = tmp_path / "standalone_complete"
        work_complete.mkdir()
        _, prefs_dir2, _, _ = java_bridge.build_standalone_java_cmd(
            fake_comsol60_root,
            work_complete,
            "ComsolStandalone60",
            ["dGVzdA=="],
            is_graphics=True,
        )
        assert prefs_dir2 is not None
        assert "from.incomplete.v60=true" in (prefs_dir2 / "comsol.prefs").read_text(encoding="utf-8")
        assert "real v60 server prefs" in (prefs_dir2 / "comsolserver.prefs").read_text(
            encoding="utf-8"
        )

    def test_extra_comsolbatch_args_uses_comsol60_namespace(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("COMSOL60_MCP_NP", "16")
        monkeypatch.setenv("COMSOL60_MCP_NUMASETS", "1")
        monkeypatch.setenv("COMSOL60_MCP_NUMAFIRST", "0")
        monkeypatch.setenv("COMSOL60_MCP_BATCH_ARGS", "-recover -alwayssave")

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


def _installed_comsol60_with_javac() -> Path | None:
    try:
        root = java_bridge.find_comsol60_root()
    except errors.ComsolConnectionError:
        return None
    info = java_bridge.get_comsol60_info(root)
    if info.get("java_exists") and info.get("javac_exists"):
        return root
    return None


@pytest.mark.skipif(
    _installed_comsol60_with_javac() is None,
    reason="COMSOL 6.0 JRE and javac not present on host",
)
def test_real_javac11_compiles_all_bridge_java_sources(tmp_path: Path) -> None:
    root = _installed_comsol60_with_javac()
    assert root is not None
    sources = [JAVA_DIR / name for name in _REQUIRED_JAVA_SOURCES]
    required = [
        tmp_path / "ComsolBridge60.class",
        tmp_path / "ComsolStandalone60.class",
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
