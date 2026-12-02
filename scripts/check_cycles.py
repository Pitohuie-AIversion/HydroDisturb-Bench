import glob
import os

import h5py

files = sorted(glob.glob(r"E:\cfd_3d\03_world_model_dataset\*wm_*steps*.h5"))
print(f"=== 已找到数据集文件总数: {len(files)} ===")
header = f"{'Filename':30s} {'Re':>9s} {'Steps':>6s} {'Delta_t(s)':>12s} {'Delta_CTU':>10s} {'Est_St':>8s} {'Cycles':>9s}"
print(header)
print("-" * len(header))

total_steps = 0
for fpath in files:
    fname = os.path.basename(fpath)
    if "test" in fname:
        continue
    try:
        with h5py.File(fpath, "r") as f:
            re = float(f.attrs.get("reynolds_number", 0.0))
            u0 = float(f.attrs.get("u0_m_s", 0.0))
            d = float(f.attrs.get("cylinder_diameter_m", 0.3))
            steps = f["flow_fields"].shape[0]
            total_steps += steps
            t_phys = f["time_physical_s"][:]
            delta_t_s = float(t_phys[-1] - t_phys[0])
            t_ctu = f["time_nondim_ctu"][:]
            delta_ctu = float(t_ctu[-1] - t_ctu[0])

            # 圆柱绕流经验 Strouhal 数
            st = 0.21
            # 涡周期数 N = Delta_CTU * St
            n_cycles = delta_ctu * st
            print(f"{fname:30s} {re:9.0f} {steps:6d} {delta_t_s:12.3f}s {delta_ctu:10.2f} {st:8.2f} {n_cycles:9.2f}")
    except Exception as e:
        print(f"{fname:30s} ERROR: {e}")

print("-" * len(header))
print(f"Total Trajectories: {len([f for f in files if 'test' not in f])}, Total Extracted Steps: {total_steps}")
