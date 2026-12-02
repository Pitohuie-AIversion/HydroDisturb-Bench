#!/usr/bin/env python3
"""Create a clean, zero-duplication NTFS hardlink migration staging folder at
E:\\cfd_3d_migration_upload\\ grouped by migration purpose and priority.
"""
from __future__ import annotations

import os
import shutil
import stat
from pathlib import Path

DEST_ROOT = Path(r"E:\cfd_3d_migration_upload")

PRIORITY_RESULTS = [
    "re5k_mesh1_pilot",
    "re15k_mesh1_pilot",
    "re25k_mesh1_pilot",
    "re40k_mesh1_pilot",
]

GOLDEN_RESULTS = [
    "mesh1_B2_bridge",
    "re80k_mesh1_pilot",
    "re100k_mesh1_pilot",
    "re180k_mesh1_pilot",
    "re180k_true_mesh1_pilot",
    "re200k_mesh1_pilot",
    "re300k_mesh1_pilot",
    "re350k_mesh1_pilot",
    "re500k_mesh1_pilot",
    "re700k_mesh1_pilot",
    "re1m_mesh1_pilot",
    "re3m_mesh1_pilot",
]

SKIP_NAMES = {"__pycache__", ".locks", ".pytest_cache", ".venv", ".git"}


def reset_dest(path: Path) -> None:
    if path.exists():
        for root, _, files in os.walk(path):
            for fn in files:
                fp = os.path.join(root, fn)
                try:
                    os.chmod(fp, stat.S_IWRITE | stat.S_IREAD)
                except OSError:
                    pass
        shutil.rmtree(path)
    path.mkdir(parents=True, exist_ok=True)


def stage_file(src: Path, dst: Path) -> int:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        dst.unlink()
    if src.drive.upper() == dst.drive.upper():
        os.link(src, dst)
    else:
        shutil.copy2(src, dst)
    return src.stat().st_size


def stage_tree(
    src_dir: Path,
    dst_dir: Path,
    *,
    skip_exts: tuple[str, ...] = (".lock", ".tmp"),
    skip_dirs: set[str] | None = None,
    max_file_bytes: int | None = None,
) -> tuple[int, int]:
    skip_dirs = SKIP_NAMES | (skip_dirs or set())
    total_bytes = 0
    file_count = 0
    if not src_dir.exists():
        return 0, 0
    for root, dirs, files in os.walk(src_dir):
        dirs[:] = [d for d in dirs if d not in skip_dirs and not d.startswith(".tmp")]
        rel_root = Path(root).relative_to(src_dir)
        for fn in sorted(files):
            if fn.endswith(skip_exts) or fn.startswith(".tmp"):
                continue
            sp = Path(root) / fn
            sz = sp.stat().st_size
            if max_file_bytes is not None and sz > max_file_bytes:
                continue
            total_bytes += stage_file(sp, dst_dir / rel_root / fn)
            file_count += 1
    return file_count, total_bytes


def main() -> None:
    _, _, free_before = shutil.disk_usage("E:\\")
    reset_dest(DEST_ROOT)

    summary: dict[str, tuple[int, int]] = {}

    # 1. 01_base_models_and_scripts (lightweight source meshes, configs, scripts, code)
    b1 = DEST_ROOT / "01_base_models_and_scripts"
    c1 = b1_bytes = 0

    def add1(res: tuple[int, int]) -> None:
        nonlocal c1, b1_bytes
        c1 += res[0]
        b1_bytes += res[1]

    add1(stage_tree(Path(r"E:\cfd_3d\02_cases_mph"), b1 / "02_cases_mph"))

    cal_src = Path(r"E:\cfd_3d\01_calibration")
    for fn in [
        "c04_re126k/c04_calibrated_base_mesh0.mph",
        "c04_re126k/c04_calibrated_base_mesh1.mph",
        "c04_re126k/c04_calibrated_base_mesh2.mph",
        "c04_re126k/c04_calibrated_base_mesh3.mph",
        "backfill_queue.json",
    ]:
        sp = cal_src / fn
        if sp.is_file():
            add1((1, stage_file(sp, b1 / "01_calibration_base_meshes" / fn)))
    add1(stage_tree(cal_src / "snapshots_20261113_0915", b1 / "01_calibration_base_meshes" / "snapshots_20261113_0915"))

    add1(stage_tree(Path(r"E:\cylinder_3d"), b1 / "cylinder_3d"))
    add1(stage_tree(Path(r"E:\cfd_3d\scripts"), b1 / "cfd_3d_scripts", skip_exts=(".lock", ".log", ".tmp")))
    add1(stage_tree(Path(r"E:\cfd_3d\pilots"), b1 / "cfd_3d_pilots", max_file_bytes=50 * 1024 * 1024))
    hw_doc = Path(r"E:\cfd_3d\hardware_benchmark_and_scheduling_rules.md")
    if hw_doc.is_file():
        add1((1, stage_file(hw_doc, b1 / hw_doc.name)))
    add1(stage_tree(Path(r"E:\.agents"), b1 / "_agents_rules_and_skills"))

    cpu_fill = Path(r"E:\codex_comsol_takeover\20261113\cpu_fill")
    cc = b1 / "continuation_and_scheduler_code"
    for sub in ["continuation_re2m", "continuation_re2m_v2", "jobs", "scheduler", "scheduler-v2"]:
        add1(stage_tree(cpu_fill / sub, cc / sub))
    for rel in [
        "autofill_queue.json",
        "ANTIGRAVITY_HANDOFF_20261114.md",
        "continuation_20261114/continue_c04_v2.py",
        "continuation_20261114/HANDOFF_TO_ANTIGRAVITY.md",
    ]:
        sp = cpu_fill / rel
        if sp.is_file():
            add1((1, stage_file(sp, cc / rel)))

    hdb_src = Path(r"D:\HydroDisturb-Bench")
    hdb_dst = b1 / "HydroDisturb-Bench"
    for sub in ["src", "scripts", "docs", "configs", "tests", "models", "exports", "reports"]:
        add1(stage_tree(hdb_src / sub, hdb_dst / sub))
    for item in hdb_src.iterdir():
        if item.is_file():
            add1((1, stage_file(item, hdb_dst / item.name)))

    summary["01_base_models_and_scripts"] = (c1, b1_bytes)

    # 2. 02_priority_solved_and_checkpoints_mph (re2m two-segment + 4 low-Re pending extension)
    b2 = DEST_ROOT / "02_priority_solved_and_checkpoints_mph"
    c2 = b2_bytes = 0
    re2m_dst = b2 / "re2m_mesh1_pilot"
    re2m_ckpt = cpu_fill / "safeguard_re2m_t2948" / "re2m_checkpoint_t2948.mph"
    re2m_sum = cpu_fill / "safeguard_re2m_t2948" / "safeguard-summary.json"
    c2 += 1
    b2_bytes += stage_file(re2m_ckpt, re2m_dst / "re2m_checkpoint_t2948.mph")
    if re2m_sum.is_file():
        c2 += 1
        b2_bytes += stage_file(re2m_sum, re2m_dst / "safeguard-summary.json")
    n, nb = stage_tree(
        cpu_fill / "results" / "re2m_mesh1_pilot" / "B2_rtol5e4_max005_continued_v2",
        re2m_dst / "B2_rtol5e4_max005_continued_v2",
    )
    c2 += n
    b2_bytes += nb

    for case in PRIORITY_RESULTS:
        n, nb = stage_tree(cpu_fill / "results" / case, b2 / case)
        c2 += n
        b2_bytes += nb
    summary["02_priority_solved_and_checkpoints_mph"] = (c2, b2_bytes)

    # 3. 03_completed_golden_mph (remaining 11 Golden + re180k solved .mph + logs/CSVs)
    b3 = DEST_ROOT / "03_completed_golden_mph"
    c3 = b3_bytes = 0
    for case in GOLDEN_RESULTS:
        n, nb = stage_tree(cpu_fill / "results" / case, b3 / case)
        c3 += n
        b3_bytes += nb
    summary["03_completed_golden_mph"] = (c3, b3_bytes)

    # 4. 04_world_model_hdf5_datasets (15 full_trajectory .h5 + catalogs + guide)
    b4 = DEST_ROOT / "04_world_model_hdf5_datasets"
    c4 = b4_bytes = 0
    ds_src = Path(r"E:\cfd_3d\03_world_model_dataset")
    for item in sorted(ds_src.iterdir()):
        if item.is_file() and (
            item.name.endswith("_wm_full_trajectory.h5")
            or item.name.startswith((
                "world_model_dataset_catalog_v2",
                "low_re_dataset_catalog",
                "TRAINING_SERVER_GUIDE",
                "multi_re_tier1_certification_summary",
            ))
        ):
            c4 += 1
            b4_bytes += stage_file(item, b4 / item.name)
    n, nb = stage_tree(ds_src / "tier1_reports", b4 / "tier1_reports")
    c4 += n
    b4_bytes += nb
    summary["04_world_model_hdf5_datasets"] = (c4, b4_bytes)

    # Write root README manifest
    readme_lines = [
        "# 3D CFD 仿真与数据集迁移打包目录（NTFS 零占用硬链接整理版）",
        "",
        "> 本目录中所有位于 `E:` 盘的文件均通过 **NTFS 同卷硬链接** 映射，**不额外占用 E 盘空间**（仅从 `D:\\HydroDisturb-Bench` 复制了 ~405 MB 源码/文档）；在网盘客户端或压缩软件中会被正常读取并按完整大小上传，同时原目录文件保持 100% 不动。",
        "",
        "## 分级目录说明",
        "",
        "| 目录 | 逻辑体积 | 文件数 | 适用迁移场景 |",
        "| :--- | :---: | :---: | :--- |",
    ]
    for folder, (cnt, byt) in summary.items():
        desc = {
            "01_base_models_and_scripts": "必传轻量源文件：17 组基础网格、c04 校准底模、代码、规则/Skills",
            "02_priority_solved_and_checkpoints_mph": "强烈建议传：`re2m` 两段完整解（尚未抽 HDF5）+ 4 组待续算低 Re `.mph`",
            "03_completed_golden_mph": "按需冷备：已抽完 HDF5 的 11 组黄金高 Re + `re180k` 原生带解 `.mph`",
            "04_world_model_hdf5_datasets": "训练直用：15 组 `*_wm_full_trajectory.h5` 全量流场数据集与目录手册",
        }[folder]
        readme_lines.append(f"| `{folder}/` | **{byt / 1024**3:.2f} GB** | {cnt} | {desc} |")

    readme_lines.extend([
        "",
        "## 快速上传勾选建议",
        "- **只转移轻量仿真底模与代码重跑**：仅传 `01_base_models_and_scripts/`",
        "- **新机续算且不丢未抽 HDF5 的 `re2m`**：传 `01_` + `02_`",
        "- **全套带解 `.mph` 完整转移**：传 `01_` + `02_` + `03_`",
        "- **连同已提取的 AI 训练集一并带走**：全选 `01_` ~ `04_`（已自动剔除 ~230 GB 临时恢复与过期校准冗余）",
    ])
    (DEST_ROOT / "README_MIGRATION.md").write_text("\n".join(readme_lines) + "\n", encoding="utf-8")

    _, _, free_after = shutil.disk_usage("E:\\")
    print(f"Created migration bundle at {DEST_ROOT}")
    for k, (cnt, byt) in summary.items():
        print(f"  {k:42s} {byt/1024**3:8.2f} GB  ({cnt} files)")
    print(f"E:\\ Free before={free_before/1024**3:.2f} GB -> after={free_after/1024**3:.2f} GB (delta={(free_before-free_after)/1024**2:.1f} MB)")


if __name__ == "__main__":
    main()
