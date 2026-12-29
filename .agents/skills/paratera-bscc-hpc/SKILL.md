---
name: paratera-bscc-hpc
description: 并行云 (Paratera) BSCC-A8 超算使用规范、按核计费与 VNC 作业关闭纪律、SSH 直连与 VS Code Remote-SSH 清理流程，以及 COMSOL 6.4.0.293 安装路径与批处理迁移工具引用。当连接、配置、上传、提交作业或排查 BSCC-A8 / 并行云 / VNC / SSH 直连 / COMSOL 集群计算时使用。
---

# 并行云 HPC（`BSCC-A8`）使用指南与纪律

本技能记录 `BSCC-A8` 并行云账号的实测环境信息与平台运维规范（不包含任何密码或私钥）。

---

## 1. 账号与集群环境

- **集群 / 登录节点**：`BSCC-A8`（`ln301.para.bscc`）
- **账号**：`a8s002494`
- **COMSOL 安装版本**：`COMSOL 6.4.0.293`（唯一已安装版本，无 `6.4.0.429`）
- **安装路径（用户目录，非公共模块）**：
  `/publicfs01/fs1-a8/home/a8s002494/software-a8s002494/install/comsol64/multiphysics`（约 `27G`）
- **环境说明**：
  - 公共软件目录（`/public1/soft`、`/publica/soft`、`/publicfs01/fs1-share`、`/publicfs03/fs03-share`、`modulefiles`）均未发现 COMSOL；
  - 默认 `PATH`、`~/.bashrc`、`~/.bash_profile` 未配置 `comsol`，非交互会话下无 `module` 命令，需显式调用 `$COMSOL_ROOT/bin/comsol`（见 `scripts/hpc_bscc_a8/env_bscc.sh`）。
- **跨小版本兼容性**：
  - 本机 `COMSOL 6.4.0.429`（Update 3）与集群 `6.4.0.293` 底层 `fileversion` 均为 `2092`，`checkFileVersion` 仅判定 `2092 <= 2092`，不会因小构建号拒绝加载；
  - 正式迁入生产前**必须**先在计算节点完成 `pulse1.mph` 冒烟测试（验证 `CFD|HEATTRANSFER` 许可与速度）以及 2 步衔接连续性检查（验证 `6.4.0.429 → 6.4.0.293` 场连续性）。

---

## 2. 按核计费与 VNC 图形作业纪律（重要）

1. **按核计费**：该超算**按核收费**，VNC 作业所在分区支持按核分配。提交 VNC 或 Slurm 批处理作业时，**必须显式设置核数**，避免默认占用整节点或多余核心。
2. **启动 VNC 与 COMSOL 6.4 GUI**：
   - 若云桌面没有 `VNC` 图标：打开云桌面 **【应用中心】** → 搜索 **`VNC`** → 点击 **申请使用**，完成后云桌面会出现 `VNC` 图标。
   - 打开 `VNC` 图形界面后，点击软件图标即可启动 `COMSOL 6.4`。
3. **防空转浪费机时（硬性检查）**：
   - **VNC 作业一旦运行即开始计费**，启动后应及时运行程序。
   - **不用时务必立刻杀掉 VNC 作业**。
   - 杀掉后点击云桌面的 **`ssh`** 图标连接超算账号，执行：
     ```bash
     squeue
     ```
     确保列表中已无残留的 VNC 作业（如仍在运行，用 `scancel <JOBID>` 终止并再次用 `squeue` 确认）。
4. **长时间无人值守求解建议**：
   - 优先使用 `sbatch` + `comsol batch` 批处理作业（参见 `scripts/hpc_bscc_a8/`），求解完成或异常退出时作业自动结束并停止计费，避免挂着 VNC 空转扣费。

---

## 3. SSH 直连与 VS Code Remote-SSH 清理

1. **获取 SSH 直连信息**：
   - 打开 **【云桌面】** → 点击桌面 **【控制台】** → 点击 **【资源管理】** → 点击 **【SSH直连管理】**。
2. **免密登录排查备忘**：
   - 此前在 `~/.ssh/authorized_keys`（权限 `600`）写入 `ssh-ed25519` 公钥后，`ssh -o BatchMode=yes BSCC-A8` 仍曾返回 `Permission denied (password,publickey)`；若需免密，需检查并行云 Web 控制台是否要求在平台侧绑定公钥，或确认网关对密钥类型（如 `ed25519` vs `rsa`）的支持。
   - 本机 `WIN11-SZ-CPU` 默认 `C:\Users\senlien\.ssh\` 下无 `BSCC-A8` 的 `config`/私钥；如需直连须先按上述路径获取直连信息。
3. **VS Code Remote-SSH 结束清理（必做）**：
   - **不要直接关闭 VS Code 窗口**，否则远端登录节点会残留 VS Code Server 进程。
   - 使用完毕后必须手动执行：
     1. 打开菜单栏 `View` → `Command Palette...`（或快捷键 **`Ctrl+Shift+P`**）；
     2. 搜索并执行 **`Remote-SSH: Kill VS Code Server on Host...`**。

---

## 4. 本仓库配套批处理迁移工具（`scripts/hpc_bscc_a8/`）

- `env_bscc.sh`：配置 `COMSOL_ROOT`/`COMSOL_BIN`（指向 `6.4.0.293`），检查磁盘配额与 `sinfo`/`squeue`。
- `SmokeTestPulse1.java`：在计算节点用 `pulse1.mph` 验证加载、许可、壁距与短迭代测速。
- `ExportSlimSeed.java`：将 `35.54 GiB` 全帧检查点只读瘦身为单帧续算种子（`~0.35 GiB`）。
- `ResumeStageLinux.java`：Linux 端 Stages 8–41 续算（沿用 `pulse_snippet` 求解参数，支持 `maxsteps=2` 衔接核对、`dropseed=true`、`nextseed` 链式瘦身）。
- `run_smoke_bscc.sh` / `run_stage_chain_bscc.sh`：Slurm 批处理提交脚本（纯 LF；提交前按 `sinfo` 核对 `-p` 分区名与核数）。
