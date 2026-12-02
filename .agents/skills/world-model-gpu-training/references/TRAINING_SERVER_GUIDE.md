# 3D CFD 世界模型黄金数据集 — 训练服务器部署与 GPU 极限吞吐操作手册

本手册说明如何将当前仿真机上的 **11 组黄金全时空物理场归档**（`244.39 GB` / `13,552` 时步）无损迁移至您的 **GPU 训练服务器**，并转化为面向 PyTorch / 神经算子（FNO / Transolver / U-Net / Poseidon）的**零拷贝 `4ch BFloat16 Memmap` 极速训练缓存**，使 GPU 在训练期间吃满 I/O 带宽、消除 CPU `gzip` 解压饥饿。

---

## 一、 核心架构设计与空间规划

```
[当前仿真机 · 压缩黄金归档]              [训练服务器 · 本地 NVMe SSD]
11 个 *_wm_full_trajectory.h5   ──拷贝──▶  1. 校验 244.39 GB HDF5 完整性
(6ch fp32, gzip-4, 244.39 GB)             2. 就地解包为 4ch BFloat16 Memmap (~119.1 GiB)
                                             + 1份共享 geometry_static.npy (3.0 MiB)
                                             + 11份轻量 *_aux.npz (含 /aerodynamics 受力)
                                          3. PyTorch DataLoader 零拷贝读 + GPU 端拼回 6ch
```

| 指标 | 原版归档 HDF5 (`gzip-4`, 6ch `fp32`) | 训练加速缓存 (`4ch BFloat16 Memmap`) |
| :--- | :---: | :---: |
| **每帧数据读取体量** | 27.0 MiB raw（含实时 CPU `gzip` 解压） | **9.0 MiB/帧（下降 3 倍，零解压）** |
| **静态几何冗余** | 每帧重复存 `sdf_star` + `solid_mask` (33.3%) | **剥离只存 1 份（3.0 MiB），常驻 GPU 显存** |
| **数值动态范围** | IEEE-754 `float32` | IEEE-754 `bfloat16`（保持 8 位指数域，防溢出） |
| **多进程并发锁** | HDF5 文件存在全局锁，并发受限 | **无锁只读 `np.memmap`，直接走 OS Page Cache** |
| **所需磁盘空间** | 244.39 GB | **119.1 GiB**（建议训练机准备 $\ge 400\text{ GiB}$ 本地 NVMe） |

> [!TIP]
> 若训练机单盘空间紧张（例如只有 ~300 GiB），可在运行完第 3 步 `--verify` 确认 Memmap 转换全部校验通过后，将原 `.h5` 归档移至冷备盘/NAS，只留 119.1 GiB Memmap 缓存开训。

---

## 二、 第一步：数据与配套脚本传输至训练服务器

### 1. 需要打包带走的文件清单
1. **数据归档目录**：`E:\cfd_3d\03_world_model_dataset\` 下全部 11 个 `*_wm_full_trajectory.h5` 文件以及编目清单 `world_model_dataset_catalog_v2.json`、`world_model_dataset_catalog_v2.md`。
2. **配套转换与读取脚本**（已在仿真机生成并验证）：
   - `E:\cfd_3d\scripts\convert_h5_to_memmap_cache.py`
   - `E:\cfd_3d\scripts\world_model_dataloader.py`

### 2. 跨机高速传输参考命令
* **若从 Windows 仿真机传往 Linux 训练服务器（推荐 `rsync` over SSH / WSL / OpenSSH，支持断点续传）**：
  ```bash
  # 在训练服务器拉取，或从仿真机推送到训练机本地高速 NVMe 路径（例如 /data/cfd_world_model/h5_archive）
  rsync -avP --partial --info=progress2 \
    administrator@<仿真机IP>:"/e/cfd_3d/03_world_model_dataset/*_wm_full_trajectory.h5" \
    /data/cfd_world_model/h5_archive/

  rsync -avP \
    administrator@<仿真机IP>:"/e/cfd_3d/scripts/{convert_h5_to_memmap_cache,world_model_dataloader}.py" \
    /data/cfd_world_model/scripts/
  ```
* **若训练服务器同样为 Windows（局域网 SMB 多线程并发拷贝）**：
  ```powershell
  robocopy E:\cfd_3d\03_world_model_dataset \\<训练机IP>\nvme_data\h5_archive *_wm_full_trajectory.h5 /J /MT:16 /Z
  ```

---

## 三、 第二步：训练服务器底层环境准备（Linux 推荐调优）

转换后的 Memmap 极度依赖操作系统的 **Page Cache（内存页面缓存）** 和 **NVMe 直连带宽**，请务必把 `--output-dir` 设在训练机的**本地 NVMe SSD（或 RAID0）**上，**切勿放在普通 NAS/NFS 网络共享盘上读取 Memmap**。

1. **安装最小依赖**：
   ```bash
   pip install h5py numpy torch
   ```
2. **Linux 内核与预读优化（可选，拥有 `sudo` 权限时执行）**：
   ```bash
   # 打开足够的文件句柄上限，避免多 Worker DataLoader 报 Too many open files
   ulimit -n 65535

   # 若使用本地 NVMe（假设设备为 /dev/nvme0n1），适当增大顺序块预读窗口到 4MB（滑窗连续读有利）
   sudo blockdev --setra 8192 /dev/nvme0n1
   ```

---

## 四、 第三步：在训练服务器一键解包生成 Memmap 缓存

在训练服务器上执行转换脚本（默认 `4` 个并发进程，内存峰值仅约 3~4 GB）：

```bash
python /data/cfd_world_model/scripts/convert_h5_to_memmap_cache.py \
  --input-dir /data/cfd_world_model/h5_archive \
  --output-dir /data/cfd_world_model/memmap_bf16 \
  --dtype bf16 \
  --workers 4 \
  --verify \
  --benchmark
```

### 运行后会产出以下文件：
* `memmap_index.json`：全量 11 工况总索引（含各工况 $Re, U_0, \Delta t^*$、平稳涡脱落起点 `stationary_start_idx`）。
* `geometry_static.npy`：全工况共享的 `(2, 64, 96, 192)` 静态几何张量（`sdf_star`, `solid_mask`，仅 **3.0 MiB**）。
* `coordinates.npz`：单调 1D 空间坐标轴（`dx* = dy* = dz* = 0.0625`）。
* `*_dyn4ch_bf16.dat`：11 个纯 4 通道动态流场无压缩 `Memmap` 文件（总计约 **119.1 GiB**）。
* `*_aux.npz`：与流动帧严格对齐的气动力时序 `flow_aligned_cd`、`flow_aligned_cl` 与原始高采样率 `/aerodynamics` 数据。
* 命令末尾 `--verify` 会自动比对写盘数据与原始 HDF5 的最大相对误差，`--benchmark` 会直接测出训练机真实的 `MiB/s` 随机读速度。

> 如需要保留全 `float32` 精度训练（需 ~238.2 GiB 空间），只需把 `--dtype bf16` 改为 `--dtype fp32`。

---

## 五、 第四步：压测 GPU DataLoader 与训练代码接入

### 1. 训练前 H2D（主机到 GPU 显存）极限吞吐压测
运行配套脚本内置 benchmark，验证从 NVMe Memmap $\to$ Pin Memory $\to$ GPU 显存拼接 6 通道 + GPU 即时涡量计算的全链路真实帧率：

```bash
python /data/cfd_world_model/scripts/world_model_dataloader.py \
  --cache-dir /data/cfd_world_model/memmap_bf16 \
  --batch-size 4 \
  --context-len 4 \
  --pred-len 4 \
  --num-workers 8 \
  --max-batches 50
```

### 2. PyTorch 训练循环标准接法（即插即用）

```python
import torch
from world_model_dataloader import (
    create_high_throughput_loader,
    attach_static_geometry_gpu,
    compute_vorticity_3d_gpu,
)

device = torch.device("cuda")

# 1. 创建高吞吐 DataLoader（默认仅采样 stationary_vortex_shedding_ctu 统计平稳极限环区间）
ds, loader = create_high_throughput_loader(
    cache_dir="/data/cfd_world_model/memmap_bf16",
    batch_size=4,
    context_len=4,
    pred_len=4,
    stride=1,
    regime="stationary",   # 可选: "stationary" | "transient" | "full"
    num_workers=8,         # 建议设为物理核数的 1/2 ~ 2/3，避免抢占过多 CPU
    prefetch_factor=4,
    return_bf16=True,
)

# 2. 将 3.0 MiB 静态几何 (sdf_star, solid_mask) 预先常驻 GPU 显存
static_geom_gpu = ds.get_static_geometry_tensor(device=device, dtype=torch.bfloat16)

# 3. 训练循环（异步 PCIe 搬运 + GPU 端拼回 6 通道 + GPU 端即时算涡量 Loss）
for batch in loader:
    x_4ch = batch["x_ctx"].to(device, non_blocking=True)  # (B, T_ctx, 4, 64, 96, 192)
    y_4ch = batch["y_fut"].to(device, non_blocking=True)  # (B, T_fut, 4, 64, 96, 192)
    cond  = batch["cond"].to(device, non_blocking=True)   # (B, 3): [log10(Re), U0, D]

    # GPU 显存内零 I/O 成本拼接为完整 6 通道 [u*, v*, w*, p*, sdf*, solid_mask]
    x_6ch = attach_static_geometry_gpu(x_4ch, static_geom_gpu)

    # 若需 Sobolev H1 / 涡量守恒正则（不建议从硬盘读取 3D 涡量），直接在 GPU 算：
    omega_gt = compute_vorticity_3d_gpu(y_4ch[:, :, :3].float(), ds.grid_spacing_star)

    # pred = model(x_6ch, cond) ...
```

---

## 六、 实用调优清单（跑满训练卡最后 10% 性能）

1. **Multi-GPU DDP 分布式训练**：使用 `torch.utils.data.distributed.DistributedSampler(ds, shuffle=True)` 传入 `DataLoader`，注意将 `shuffle=False` 交给 `sampler`。此时各卡总 `num_workers` 不宜超过整机物理核数。
2. **Linux 多卡共享 Memmap 小技巧**：在训练正式开始前，若训练机系统内存足够大（例如 $\ge 128\text{ GiB}$ RAM），可以把高频训练的几个工况文件用 `vmtouch -t` 或简单读一遍预热进 Linux Page Cache，训练直接变纯内存带宽速度（数十 GB/s）。
3. **验证阶段回归原版精度与受力曲线**：Memmap 目录下的 `*_aux.npz` 保留了 100% 原版 `float32` 的 `flow_aligned_cd` 与 `flow_aligned_cl`；若模型需要输出宏观气动力做 **Field-to-Force** 评测，可直接用 `batch["cd"]` 与 `batch["cl"]` 监督或验证。
