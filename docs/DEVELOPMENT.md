# 开发状态与证据索引

实验记录更新至 **2026-11-09**，另附 [COMSOL MCP](#comsol-mcp) 的服务入口与 2026-12-23 验收快照。本页汇总 `main` 的开发历史、功能分支、正式 Python/Java 入口、测试、阶段报告和归档日志。软件回归与数值实验分别统计。

数值成果以 [`195d613decee0f960b86f2dd588592f60fc01856`](https://github.com/Pitohuie-AIversion/HydroDisturb-Bench/commit/195d613decee0f960b86f2dd588592f60fc01856) 为实验基线；局部体力参数与真实续算入口已在 [`a91a2e2`](https://github.com/Pitohuie-AIversion/HydroDisturb-Bench/commit/a91a2e241246d60f994018e1eb4439a32322086f) 补齐。后续软件维护不改变历史证据身份。开发变更按日期见 [CHANGELOG](../CHANGELOG.md)，科学验收边界见 [VALIDATION](VALIDATION.md)。

## 当前状态

项目已从参数规划脚手架推进到 **M3 原生状态下的一组受控未来分支**：保留零扰动对照，在同一 checkpoint 上得到 0.0025、0.005、0.010 m/s² 三档局部脉冲响应。连续基线、原生重启、单位来源、场采样与读回均有真实 COMSOL 执行证据。当前尚不是多起点、未知机制泛化数据集，也没有训练模型结果。

| 开发线 | 本次核实的提交 | 处理状态 |
| --- | --- | --- |
| `main` | 实验基线 `195d613`；局部体力入口 `a91a2e2`；C04 3D 基准与观测算子体系已合入 | 数值结果保留；包含 C04 窗口索引、时空基线、观测算子、移动扰动源与概率评测 |
| [COMSOL MCP](#comsol-mcp) | 服务和插件模板已进入 `main` | 当前工作区注册 40 个工具，其中 14 个用于后台求解、检查点和结果比较，另有 `read_response_chunk` 用于完整读取大响应 |
| `codex/m3-pulse-amplitudes` | 本次核查时与实验提交 `195d613` 相同 | 已完成工作的工作分支，不是另一套实验结果 |
| `codex/m3-pulse-full-local` | `6ab889cc160d74cf779dee85fcfee442bdb2f5d7` | 保留的历史大型归档方案，不属于 `main` 当前交付 |

本次直接复用原仓库，不新建副本或 worktree。后续以当前主工作目录开发，代码与大型数据位置分别记录；历史分支或仍被会话占用的工作区不等于需要重新求解或再次交付。

软件维护已完成 uv 锁定安装、测试分层和分支执行服务抽取；`c28aded` 的 [Windows/Linux CI](https://github.com/Pitohuie-AIversion/HydroDisturb-Bench/actions/runs/42202843334) 各有 522 passed、37 deselected。随后将 bridge 的文件锁、staging、发布与恢复抽到独立模块，保留公开入口和失败留存语义，见 [第二轮拆分报告](reports/FILE_TRANSACTION_REFACTOR_20261106.md)。各次执行的测试范围和数量分别记录，不累计为同一次验证。

数据使用层现提供按批读取、跨批时间窗口和显式轨迹族划分。已有五条序列的 555 帧、21 批次被用于生成 105 个窗口，统一归入一个 train 族，validation/test 为空；未新增物理工况。见 [使用接口](DATA_USAGE.md) 与 [真实数据审计](reports/DATA_USAGE_20261106.md)。

预测层在同一固定索引上增加末帧保持和末两帧线性外推，两者都不拟合参数。只向预测器提供历史与已知时间表；报告按提前量/通道计算原始单位 MAE/RMSE，并以独立原始 NPZ 读取及 `math.fsum` 核对。当前是一个 train 族的管线验证，不是独立留出或自由滚动结果。见 [预测接口](FORECAST_BASELINES.md) 与 [实际评估报告](reports/FORECAST_BASELINE_20261106.md)。

PDF 规划中的局部定向高斯体力已新增独立参数入口，实际回读位置、方向、幅值、σ、时间门、Fx/Fy/Fz、单位和 Dataset/Solution，并从共同 M3 原生起点完成一次全参数变化续算。入口变化、移动源、复合事件和移动几何仍未接入。见 [局部体力参数说明](LOCAL_PULSE_PARAMETERS.md) 与 [真实报告](reports/LOCAL_PULSE_PARAMETERS_20261106.md)。

当前还保留一个不启动 COMSOL 的小规模参数矩阵预注册入口。它只提交三组局部体力配置、基础配置哈希和同一 checkpoint 族策略；实际续算仍须逐案新建输出目录并保留真实回读。见 [矩阵配置](../configs/m3_local_pulse_sweep.json) 与 `hydro_disturb_bench.pulse_sweep`。

2026-11-09 的局部体力验证进一步固定位置、幅值和宽度，仅比较方向与持续时间：复用默认 +90°／2 s，新增 −90°／2 s、+90°／1.2 s 和 +90°／3.2 s。共同中心 `(0.15,0.12) m`、`A=0.005 m/s²`、`sigma=0.01 m`、`on=181 s`，保持同一 180 s 原生 checkpoint、网格、时间策略及 `(101,3,97,161)` 采样。各案原窗口门槛保留，横向比较另用共同 ROI `[0.12,0.18,0.09,0.15] m` 和窗口 `(181,188] s`；不直接引用历史幅值报告中不同 ROI／窗口的峰值，也不假设施力反向导致流场逐点反号或响应随冲量线性变化。实际完成状态与证据见 [方向／持续时间报告](reports/M3_PULSE_DIRECTION_DURATION_20261109.md)。

三个新增案例的真实 `inspect/solve/sample/analyze` 均已完成并逐案通过；各有 457 个接受的内部步、实际最大步长 0.05 s 和 101 帧输出。824 个历史文件的哈希保持一致。共同窗口比较及本轮测试范围另由阶段报告记录。

反向采样的目录发布曾出现 `WinError 5`；原失败记录保留，核验 117 个 staging 文件及七个数组后仅重试发布并成功，未重新求解或采样，不宣称根因修复。本次仍按轻量方式交付，不提交模型和完整张量，不生成新训练索引；新增兄弟分支仍属于同一祖先族。

## 已合入的阶段与复核入口

下表描述最终阶段结论，不把早期失败或待修复报告当作最终证据。历史报告保留原样；其中旧措辞与当前状态不一致时，以最终结构化结果、修复提交和本页限定范围为准。

| 阶段 | 最终开发成果与状态 | 报告 / 结构化证据 |
| --- | --- | --- |
| 基础接口与 S0 | 官方 Java API、独立输出与失败保留；建立 0.40×0.24 m 的低阻塞 Re=100 模型，区别于原始通道流夹具 | [API 文档](COMSOL_API_INTEGRATION.md)、[模型说明](../models/cylinder_2d/README.md) |
| S1-A / S1-A2 | 100 s 试运行后扩展到 200 s；建立周期稳定性、升阻力与尾流诊断、涡量可视化 | [S1-A](STAGE_S1A_VERIFICATION.md)、[S1-A2](STAGE_S1A2_VERIFICATION.md) |
| S1-B1 A/B | 容差策略比较；修复整周期端点插值积分，四指标共同判定 | [A/B 报告](STAGE_S1B1_VERIFICATION.md) |
| 真实单位与 Case C | 移除入口固定补写单位；同次导出节点实际回读表达式、单位、Dataset，绑定模型与文件；修复 `csutil.dll` 启动依赖；C 采用 `1e-4 / const / 0.05 s` | [最终报告](UNIT_SOURCE_CASE_C_VERIFIED_20261104.md)、[C 回读](evidence/unit_source_verified_20261104/c_probe_readback.json)、[B/C 指标](evidence/unit_source_verified_20261104/case_c_report.json) |
| Case D | 同网格 cap=0.025 s；C/D 四指标均变化 <0.1%，采用 C 作为后续起始设置 | [报告](STAGE_S1B1_CASE_D_20261104.md)、[比较 JSON](evidence/case_d_20261104/case_d_report.json)、[D 回读](evidence/case_d_20261104/d_probe_readback.json) |
| S1-B2 M0–M3 | 原生网格细化；M1/M2 阶段仍有指标超 1%，最终 M2/M3 四项进入 ≤1% 门槛；选择 M3 | [M1](STAGE_S1B2_M1_20261105.md)、[M2](STAGE_S1B2_M2_20261105.md)、[M3](STAGE_S1B2_M3_20261105.md)、[四网格 JSON](evidence/s1b2_m3_20261105/mesh_report.json) |
| S1-B3 | 同 M3 网格 cap 0.05→0.025 s，四指标变化均 <0.07%；保留 0.05 s | [报告](STAGE_S1B3_M3_TIME_20261105.md)、[比较 JSON](evidence/s1b3_m3_time_20261105/m3_time_report.json) |
| Git 证据归档 | 默认保持证据二进制字节，仅明确文本后缀规范化 LF；实际暂存和 Git blob 清单核验 | [规则](../.gitattributes)、[检查器](../scripts/check_git_attributes.py)、[测试](../tests/test_git_attributes.py) |
| 五帧全域采样 | 已有 M3 解的 180/185/190/195/200 s，81×49 与 161×97；不重新求解 | [报告](STAGE_M3_FIELD_SAMPLING_20261105.md)、[审计](evidence/m3_field_sampling_20261105/sample_artifact_audit.json) |
| 151 帧连续基线 | 170–200 s、0.2 s 间隔、161×97；32+32+32+32+23 批次；严格检查跨批时间、坐标、掩码与来源 | [报告](STAGE_M3_FIELD_SEQUENCE_20261105.md)、[序列结果](evidence/m3_field_sequence_20261105/sequence_report.json) |
| 零分支 / 单脉冲 | 同原生 `sol1 / solnum 901 / t=180 s`；分别比较 Z−B 与 P−Z，区分重启差异和响应 | [报告](STAGE_M3_BRANCH_PULSE_20261105.md)、[零分支回读](evidence/m3_branch_pulse_20261105/zero_readback_summary.json)、[脉冲回读](evidence/m3_branch_pulse_20261105/pulse_readback_summary.json) |
| 多幅值组 | 复用零分支及 0.005；新增 0.0025、0.010；只改变预注册幅值及其源积分参考值 | [阶段报告](reports/M3_PULSE_AMPLITUDE_SERIES_20261106.md)、[系列结果](evidence/m3_pulse_amplitude_series_20261106/analysis/report.json)、[完整精度指标](evidence/m3_pulse_amplitude_series_20261106/series_metrics.json) |
| C04 三维流场世界模型基准 | Re=126,167 单圆柱绕流 1.55M 网格基线；严格对齐 COMSOL 展向坐标映射；三维滑窗索引与无拟合直接外推时空基线 | [基准规范](C04_WORLD_MODEL_BENCHMARK.md)、[三维模型说明](../models/cylinder_3d/README.md) |
| 世界模型 GPU 训练数据流 | 11 组 Re 黄金 HDF5 v2.0 归档、4 通道 BFloat16 Memmap 转换与 PyTorch GPU 零拷贝读取 / 端到端涡量与受力算子 | [GPU 训练数据流规范](WORLD_MODEL_TRAINING_PIPELINE.md) |
| 稀疏观测算子与评测体系 | 下游 2D/3D 耙式测线、柱体表面测环与移动 AUV 轨迹；测量噪声注入；移动扰动源几何准入；CRPS/SSR 与流体受限全域重构评测 | [观测算子规范](OBSERVATION_OPERATORS.md)、[测试](../tests/test_observation_operator.py) |
| 涡动力学与反演基准 | 2D/3D 涡量、Q 准则涡核识别、拟涡能与不可压缩连续性残差；隐式扰动反演评测指标、能量异常检测与对流渡越时间反投影；自包含 SHA-256 加密基准 Bundle 打包 | [涡动力学规范](VORTICITY_AND_KINEMATICS.md)、[反演评测规范](DISTURBANCE_INVERSION_BENCHMARK.md) |

时间与网格结论仅适用于已测试配置下的 St、平均 Cd、升力半峰峰振幅及去均值 RMS。它们不是相对真解的误差上界，不证明计算域独立性或全场逐点收敛。未建立形式化 Richardson/GCI 外推结论。

## 当前实验配置与数据契约

| 项目 | 当前冻结配置 |
| --- | --- |
| 原生模型 | M3，34,752 个二维单元、88,483 个报告自由度；非 161×97 采样网格 |
| 基线求解 | `rtol=1e-4`、`maxstepconstraintbdf=const`、`maxstepbdf=0.05 s`；输出每 0.2 s |
| 共同起点 | 已保存 M3 原生解 `sol1 / solnum 901 / 180 s`，复制 U、UDot；不由规则张量反插值 |
| 分支重启 | `native-restart-consistent-off-v2`；`consistent=off`；不声称恢复原 BDF 内部历史 |
| 脉冲 | 中心 (0.15,0.12) m，σ=0.01 m，+y 方向，181–183 s 紧支撑 sin² 时间包络 |
| 源项单位 | A 是 m/s²；乘实际密度形成 N/m³ 体力，记录实际源项积分 |
| 分支输出 | 180–200 s 共 101 帧，每档 `(101,3,97,161)` |
| 连续基线 | 170–200 s 共 151 帧，`(151,3,97,161)` |
| 坐标与通道 | `float64`、`[u,v,p]`、递增 x/y，包含全域端点；匹配保存时刻/解编号 |
| 掩码 | 几何掩码、原始无效点与最终掩码明确区分；掩码内 NaN，流体区域非有限值拒绝发布 |
| 来源 | 表头与实际节点单位、Dataset/Solution、模型/文件身份、批次时间及读回检查 |

151 帧只有一条轨迹，不是 151 个独立工况。当前三个非零幅值也只有一个共同起点。采样分辨率验证的是数据接口，不提前认定为最终训练规格。

三档的响应窗口 `(181,186] s` 内 ROI 速度 RMS 峰值/U 分别为 **2.922887%、5.847157%、11.688384%**，约为同 ROI 重启差异峰值的 **55.5、111.0、222.0 倍**。三个峰值均出现在窗口右端 186 s；这不代表完整轨迹的全局峰值或一般线性定律。

上段为历史幅值系列的固定统计口径。2026-11-09 方向／持续时间对照已从默认案原场数据重新计算共同 ROI／窗口指标，两组数值不可直接混用。

## 最新交付的直接入口

| 内容 | 入口 |
| --- | --- |
| 方向／持续时间对照 | [本轮报告](reports/M3_PULSE_DIRECTION_DURATION_20261109.md)、[参数与对照口径](LOCAL_PULSE_PARAMETERS.md#2026-11-09-方向与持续时间对照)、[只读比较入口](../scripts/compare_m3_pulse_direction_duration.py)；三份配置见 [reverse](../configs/m3_pulse_direction_duration/reverse.json)、[short](../configs/m3_pulse_direction_duration/short.json)、[long](../configs/m3_pulse_direction_duration/long.json) |
| 报告与冻结计划 | [报告](reports/M3_PULSE_AMPLITUDE_SERIES_20261106.md)、[计划](evidence/m3_pulse_amplitude_series_20261106/preregistered_plan.json)、[冻结记录](evidence/m3_pulse_amplitude_series_20261106/plan_freeze_record.json) |
| 两支真实回读 | [a0025](evidence/m3_pulse_amplitude_series_20261106/a0025_readback_summary.json)、[a0100](evidence/m3_pulse_amplitude_series_20261106/a0100_readback_summary.json) |
| 两支完整步进 stdout | [a0025](evidence/m3_pulse_amplitude_series_20261106/a0025_solver_stdout.txt)、[a0100](evidence/m3_pulse_amplitude_series_20261106/a0100_solver_stdout.txt) |
| 原生来源及实际源积分 | [a0025](evidence/m3_pulse_amplitude_series_20261106/analysis/a0025/native_validation.json)、[a0100](evidence/m3_pulse_amplitude_series_20261106/analysis/a0100/native_validation.json) |
| 历史幅值归档回归 | [同步后 stdout：514 passed / 30 deselected](evidence/m3_pulse_amplitude_series_20261106/logs/offline_regression_after_remote_sync/stdout.txt)；局部体力参数入口另有 1021 passed / 13 deselected 记录 |
| 同步后正式 loader 重验 | [post_sync_validation.json](evidence/m3_pulse_amplitude_series_20261106/post_sync_validation.json) |
| Git 与本地数据身份 | [轻量交付清单](evidence/m3_pulse_amplitude_series_20261106/lightweight_export_manifest.json)、[本地文件清单](evidence/m3_pulse_amplitude_series_20261106/local_artifact_inventory.json) |
| 局部体力矩阵预注册 | [矩阵配置](../configs/m3_local_pulse_sweep.json)；校验与 manifest 入口为 `hydro_disturb_bench.pulse_sweep`；本项不含 COMSOL 或大文件 |

纯远程材料复核使用固定的实验提交，输出路径必须尚不存在：

```powershell
python -X utf8 docs/evidence/m3_pulse_amplitude_series_20261106/audit_delivery.py --git-ref 195d613decee0f960b86f2dd588592f60fc01856 --output amplitude_delivery_review_01.json
```

审计读取实际 Git blob、清单、冻结引用、摘要披露和日志结构；不启动 COMSOL，不要求大型本地数据，不重新证明全部原生向量/全场数值。审计器绑定交付父提交，因此后续文档提交不能用 `HEAD` 代替上述实验哈希。

## 正式入口与运行影响

从仓库根目录调用。Python 环境安装 `.[dev]`；绘图增加 `.[analysis]`；Java 路径需要本机 COMSOL，MPh adapter 才需要 `.[comsol]`。源码入口比历史报告中的临时执行命令优先。

| 入口 | 作用及前提 |
| --- | --- |
| `hydrobench plan` / `inspect` | 通用参数规划与查看，不求解；`configs/base_case.json` 不是冻结 M3 计划 |
| `hydrobench java-inspect-api` / `java-inspect --model ...` | 读取本机安装或实际模型，使用 Java bridge；完整语法见 [API 文档](COMSOL_API_INTEGRATION.md) |
| [sample_re100_m3_fields.py](../scripts/sample_re100_m3_fields.py) `--output <新目录>` | 从已保存 M3 解导出五帧、两档网格，不调用求解 |
| [sample_re100_m3_sequence.py](../scripts/sample_re100_m3_sequence.py) `--output <新目录>` | 151 帧连续导出；需已保存 M3 模型及旧五帧重叠参考，不调用求解 |
| [run_m3_branch_pulse.py](../scripts/run_m3_branch_pulse.py) `--output <新目录> --stage all` | 准备原生起点并实际求解零/0.005 两分支；不是旧结果只读复核命令 |
| [run_m3_pulse_amplitude_series.py](../scripts/run_m3_pulse_amplitude_series.py) `--output <新目录> --stage precheck` | 检查冻结计划、旧模型及数据身份，不进行新的 Time 求解 |
| 同上 `--stage all` | 实际求解两个新增幅值并采样；不能用于重复确认已验收成果 |
| [prepare_m3_data_usage.py](../scripts/prepare_m3_data_usage.py) `--output <新目录>` | 只读核验已有数据的来源族，创建小型窗口索引；不加载 MPH 或启动 COMSOL；可选固定旧 reader 对照 |
| [evaluate_m3_baselines.py](../scripts/evaluate_m3_baselines.py) `--output <新目录>` | 从固定窗口索引逐窗评估两个无拟合基线，输出小型指标/执行 JSON；不保存预测张量 |
| [audit_forecast_baselines.py](../scripts/audit_forecast_baselines.py) | 显式提供固定索引及 SHA、报告和新输出路径，独立重读原始 NPZ 复算；[完整命令](FORECAST_BASELINES.md) |
| [run_m3_local_pulse.py](../scripts/run_m3_local_pulse.py) `--stage precheck/inspect/all` | 读取严格局部体力配置；真实回读和续算均使用新输出目录，不修改已验收模型 |
| `hydrobench c04-inspect-windows` / `c04-evaluate-baselines` | C04 三维流场滑动窗口提取与无拟合基线（持续性/双帧线性）流体受限物理指标打分 |
| `hydrobench observation-plan` | 生成水动力学稀疏测点拓扑布局方案（2D/3D 耙式、表面测环、AUV 轨迹） |
| `hydrobench observation-sample` | 从稠密流场 NPZ 中提取稀疏测点时序观测并注入现实测量噪声模型 |
| `hydrobench reconstruction-eval` | 评测流场重构或生成结果（固体掩码隔离、Rel-$L_2$、PSNR、皮尔逊相关系数） |
| `hydrobench vorticity-eval` | 流场全域涡量、Q 准则涡核识别、拟涡能及连续性质量守恒残差计算与诊断 |
| `hydrobench inversion-eval` | 隐式水动力学扰动反演参数识别误差打分（定位、时序、幅值、方向、轨迹追踪） |
| `hydrobench bundle-create` / `bundle-verify` | 自包含防篡改基准数据集 NPZ 打包与 SHA-256 数字清单完整性核验 |
| `hydrobench convert-memmap` / `benchmark-memmap` | 黄金 HDF5 v2.0 解包至 4 通道 BFloat16 Memmap（剥离静态几何与对齐 `/aerodynamics`）及 GPU 读取压测 |
| [check_git_attributes.py](../check_git_attributes.py) `--attributes .gitattributes` | Git 属性、真实暂存行为及清单检查；仅在归档规则或相应证据改变时按需运行 |

旧五帧/151 帧脚本按源码定位仓库内的固定历史 `runs/` 路径。幅值系列入口支持 `HYDRO_DATA_ROOT`，其冻结相对路径必须指向持有旧模型、checkpoint 和样本的数据根目录；该环境变量不是所有旧入口统一支持的重定向参数。不要以改哈希、删除检查或重算历史模型来绕过缺数据。

既有 `run_re100_*` 脚本保留用于复现旧阶段，部分旧脚本使用固定输出路径并允许覆写。调用前查看实现及报告；不把整套旧求解作为常规开发检查。新的代码工作与新的输出各自明确定位，避免将临时 worktree 当作数据源。

## 测试与已知限制

| 用途 | 命令 / 前提 |
| --- | --- |
| 干净克隆的规划示例 | `python -m pytest -q tests/test_planning.py`，不要求 COMSOL 或历史模型 |
| 采样、序列与分支修改 | 按变更选择 `tests/test_full_field_sampling.py`、`tests/test_field_sequence.py`、`tests/test_branch_pulse.py`、`tests/test_branch_pulse_runner.py`、`tests/test_pulse_amplitude_series.py` |
| 干净环境 CI | `uv sync --locked --extra dev --extra analysis --extra mcp`，随后 `uv run --no-sync pytest -q --strict-markers -m "not integration and not artifact"`。包含 MCP 工具注册检查，无需 COMSOL 或本地历史数据 |
| 配有历史夹具的离线回归 | `python -m pytest -q -m "not integration"`，包含 `artifact` 历史验收；缺文件时仍失败 |
| 真实接口验证 | `tests/test_comsol_integration.py` 及对应阶段运行证据；需要真实环境，部分测试会求解，不与离线通过数混算 |

定向测试是相关回归的子集，不能相加为独立总数。514 项记录是实验交付时的 Windows 离线执行；新的 CI/测试分层及 Python 服务抽取记录见 [代码健康修复报告](reports/CODE_HEALTH_CI_20261106.md)。测试数随新增覆盖和标记校正变化，不将旧数量作为永久验收目标。真实两条新分支另有回读、步进和场验证记录。

当前可见限制：

- **测试分层**：历史产物检查现单列 `artifact`，真实求解/安装检查标 `integration`，模拟事务测试使用临时假模型保留在普通 CI。首次幅值回归缺夹具的 29 项历史失败保留原记录，不改写成当时通过。CI 显式安装锁定依赖并排除这两类外部环境检查；实际运行结果以对应提交的 Actions 为准。
- **Windows 发布可靠性 P2**：曾出现目录 rename 的 `WinError 5`。失败现场保留、重测通过不等于根因已解决；将事务代码抽成独立模块也不等于修复该故障。
- **初始化边界**：分支协议把 `consistent` 从连续基线的 `bweuler` 改成 `off`，用 Z−B 测量影响，不能称所有求解设置未变。
- **科学边界**：未完成计算域扫描、独立求解器验证、完整动量收支、全域真解误差估计或 ML 泛化评估；施加源项积分不等于流体净动量变化。
- **存储边界**：Git 保存必要证据，完整 MPH/向量/TXT/NPZ 在本地；清单中独立备份为 `not_configured`，不宣称已备份，也不作为本轮数值通过的门禁。见 [交付规则](PUBLISHING.md)。

## COMSOL MCP

在服务端安装 `python -m pip install -e ".[mcp]"`，将客户端的 `hydro_comsol` 服务配置为通过同一环境的 `python -m hydro_disturb_bench.mcp` 启动。默认传输方式为 stdio。[服务源码](../src/hydro_disturb_bench/mcp/server.py)和 [Universal Software MCP Builder 模板](../.agents/plugins/universal-software-mcp-builder/)均在当前仓库。

已有模型先通过 `inspect_model` 查明节点标签，修改和求解使用新的输出路径。长任务使用 `submit_solve` 提交，通过 `get_job_status` 查看 `state`。返回中的 `status` 仅表示工具调用结果。

用 `list_checkpoints` 查找已验收的瞬态检查点，将其 `index` 作为 `checkpoint_index`，并将 `quality_checks` 中的指标名作为 `metric_name` 传给 `read_checkpoint_series`。检查点列表和指标时序分别分页，每次将返回的 `next_offset` 作为下一页的 `offset`，直到返回 `null`。详情见[长任务指南](hydro_comsol_jobs.md)。

[`read_restart_trial_series`](hydro_comsol_jobs.md#查看拒收候选的压力时序) 复核停止作业的拒收记录，读取原始指标日志并对齐连续参考。修改时运行[拒收时序测试](../tests/test_mcp_restart_trial_series.py)，确认读取不会改变作业或登记检查点。固定步重启还须核对 `fixed_step_sampling`，见[启动阶段实测](evidence/comsol-20261227-restart-sampling/README.md)。

[`bdf_startup_sampling`](hydro_comsol_jobs.md#自动加密断点后的输出) 在分段后插入观测时刻。改动时间表、候选换算或恢复流程时，请运行[采样回归](../tests/test_mcp_startup_sampling.py)，并比较连续、续算、回放三种请求的 `output_grid_sha256`。逐段保存的帧数上限可以不同。参见[自动加密与手工时间表对照](evidence/comsol-20261228-startup-sampling/README.md)。

[`bdf_fixed_order`](hydro_comsol_jobs.md#固定内部步长与验收) 只用于手动步长。显式选择阶数时，求解后须回读一次 `HYDRO_BDF_FIXED_ORDER`，再逐行核对步进表。回归覆盖[阶数与恢复](../tests/test_mcp_fixed_bdf_order.py)、[对比工具](../tests/test_mcp_order_comparison.py)及[触发硬性限值后的只读诊断](../tests/test_mcp_terminal_trial_series.py)。参见[本机一阶与二阶对照](evidence/comsol-20261228-bdf-order/README.md)。

[`estimate_restart_timescale`](hydro_comsol_jobs.md#从检查点的场变量估算初始化时间尺度) 通过 MCP 的 `execute_java` 只读访问真实检查点末帧。离线回归覆盖参数、摘要、时间与自由度校验。修改 Java 片段后需用本机 MCP 实测，核对 `isRealU(n)`、`isRealUDot(n)` 和 `isRealPVals()` 与当前版本的接口一致。见[速度时间尺度实测](evidence/comsol-20261227-restart-timescale/README.md)。

[`restart_probe_fields`](hydro_comsol_jobs.md#比较接缝两侧的自由度) 在续算完成并核对时间表后比较共享帧。修改诊断时，请用 [离线测试](../tests/test_mcp_restart_field_probes.py) 检查普通拒收、候选复用、选优和分页，再通过本机 MCP 分别验证已验收和未验收的段。检查点和试算记录必须与各自求解日志中的 `HYDRO_RESTART_FIELDS` 一致。见[三段诊断与对照](evidence/comsol-20261227-restart-fields/README.md)。

[`restart_field_limits`](hydro_comsol_jobs.md#按接缝场量拒收) 将场值和导数的接缝限值绑定到各段，含未测接缝的首段。用[场量验收测试](../tests/test_mcp_restart_field_limits.py)检查无标量作业、候选择优中途超限、拒收曲线复核、未获选记录和按页核验获选日志。修改 `_page` 时应在分页确定后、写入大响应缓存前核验本页，避免误读下一页。参见[原生续算与场量拒收实测](evidence/comsol-20261228-restart-guard/README.md)。

[`max_abs_jump_from_zero`](hydro_comsol_jobs.md#检查种子中为零的位置) 由本段限值决定记录格式。旧格式每字段 12 项，新格式 16 项，包含名称和自由度数。禁止按缺失数据推断零跳变。用[零值验收测试](../tests/test_mcp_restart_zero_limits.py)复核两种格式、只改变原零值位置的输入，以及拒收与恢复。参见[单元响应及本机作业回执](evidence/comsol-20261228-state-history/README.md)。

要检查时间步细化对某项指标的影响，请按时间步从粗到细的顺序，将 3 至 8 个已完成作业的 ID 作为 `job_ids` 传给 `assess_time_step_convergence`。用 `metric_name` 指定指标，用 `max_abs_change` 限制所有输出帧的绝对变化。可另设 `max_first_new_change` 检查首个新帧。工具按最后两次相邻细化的结果判断是否满足容差。

要检查网格加密对同一指标的影响，请保留每档原始 MPH，固定 BDF 控制和分段位置，用 [`assess_mesh_convergence`](hydro_comsol_jobs.md#比较多档网格) 指定组件和网格标签。工具核对单元数、求解自由度和可见模型结构。仍需核实各档实际使用的网格和物理条件。参见[本机固定步长压差对照](evidence/comsol-20261227-mesh-assessment/README.md)。

已有两个相同步长设置的成功作业时，用 [`compare_solver_runs`](hydro_comsol_jobs.md#比较两次求解) 检查同一后端重复运行的差异，或比较 CPU 与 cuDSS。先核对 `within_tolerance`，再用 `first_violation` 和 `worst` 定位超差帧。

每个后端有多份独立结果时，用 [`assess_solver_repeatability`](hydro_comsol_jobs.md#检查重复求解的波动) 区分同一后端的波动与跨后端差值。各组结果范围是否重叠单独报告，不改变误差限值。参见[本机重复求解实测](evidence/comsol-20261227-repeatability/README.md)。

在重复求解或比较不同后端时，可以用 [`solver_cores`](hydro_comsol_jobs.md#固定每段的-cpu-核数) 固定每段报告的 CPU 核数。仅调整 JVM 的处理器数量时，本机 COMSOL 仍可能使用不同核数。验收需要同时核实求解进程设置和原生日志。参见[本机核数与压差实测](evidence/comsol-20261227-solver-cores/README.md)。

续算首个新增时刻的误差超限时，可在 `bdf_restart_candidates` 中用 `restart_variables_interval_factor` 按每个断点后的输出间隔换算初始化尺度。选做[二分试算](hydro_comsol_jobs.md#用首个新时刻的有符号误差做二分试算)时，以同一指标的有符号误差确定下一次初始化尺度，每个断点最多试算六次。参见[本机恢复过程与手动常量核验](evidence/comsol-20261227-restart-search/README.md)。

若需比较多个达标候选，可选用 [`minimize_restart_error`](hydro_comsol_jobs.md#同时优化首帧和全段偏差)。每个断点先核验所有指标，再按首个新增时刻和全段偏差各自占限值的比例择优。通过 `accepted_trial` 定位实际获选的解和日志。参见[三段联合选优和逐帧复核](evidence/comsol-20261227-restart-minimization/README.md)。

在同一输出时间表上，可用 [`checkpoint_times_s`](hydro_comsol_jobs.md#自定义断点时刻) 移动断点，用 `restart_variables_interval_factors` 分别指定各段的初始化倍数。用 [`assess_restart_accuracy`](hydro_comsol_jobs.md#按连续参考核验断点误差) 对照每个作业自己的连续参考。参见[移动断点、切换后端与细化网格的本机实测](evidence/comsol-20261227-restart-accuracy/README.md)。

需要按断点分配不同的试算次数时，用 [`by_restart`](hydro_comsol_jobs.md#为各断点单独设置试算方案) 单独配置每组。可选择 [`interpolate_first_new_error`](hydro_comsol_jobs.md#在变号区间内插值试算) 在实测异号区间内提出新的初始化尺度。参见[本机插值试算与恢复验证](evidence/comsol-20261227-restart-interpolation/README.md)。

分离求解器的 [`bdf_segregated_tolerance_factor`](hydro_comsol_jobs.md#指定分离迭代的容差系数) 与时间相对容差分别绑定。修改任一项时，检查参考匹配、种子读回、完整日志、恢复发布与跨作业比较。参考 [CPU 和 cuDSS 重复求解记录](evidence/comsol-20261227-solver-reproducibility/README.md) 及 `tests/test_mcp_tolerance_publication.py` 中不指定核心数的故障用例。

对 [`bdf_segregated_jacobian_update`](hydro_comsol_jobs.md#指定分离步骤的雅可比更新策略)，逐个核对活动分离步骤的 `subdtech` 和 `subjtech`。只检查可选值会漏掉阻尼方法使选项失效的情况。参见[本机结构预检与三段断点对照](evidence/comsol-20261227-jacobian/README.md)。

中断后用 [`continue_restart_trials`](hydro_comsol_jobs.md#从中断的候选搜索继续) 从原计划的下一候选继续。原额度耗尽时，可预检 `recovery.restart_search_extensions` 提示的 `extend_restart_search` 策略。检查点、原计划、拒收测量及其日志摘要在每次登记时一并绑定。恢复时先核验原计划，再绑定追加额度后的计划。旧作业没有登记摘要，首次恢复仍会逐项重读原日志，入队时补上绑定。参见[进程中断实测](evidence/comsol-20261227-trial-resume/README.md)和[追加搜索实测](evidence/comsol-20261227-extend-search/README.md)。

运行[离线注册测试](../tests/test_comsol_mcp_toolbox.py)需要安装 `mcp` 可选依赖。缺少该依赖时，pytest 会跳过服务注册检查。

[2026-12-23 实机验收快照](evidence/comsol-20261223/README.md)记录了最初 25 个工具的验收范围。接口创建或调用通过 670/671 项。643 个物理场及耦合算例中，511 个已求解，490 个已通过物理量校核。

## 后续开发约定

按批读取、窗口索引和两个无拟合预测基线已用现有数据贯通；5 帧历史、5 帧未来、步幅 5 是管线样例，不是最终训练规格。共享 checkpoint 的兄弟分支与重叠窗口仍不能随机分散到训练/验证两侧。下一次模型实验前须补充独立轨迹族并明确任务与留出策略，或明确只做当前族内的管线试运行，不包装为独立泛化评估。

保持已验收基线、配置和历史证据不变；局部体力参数入口已完成一组全参数变化验证，下一次扩展仍须为入口/移动源/复合事件单独冻结范围。独立起点/轨迹族、隐藏信息、时间窗口、数据划分和数据预算仍须在训练任务前明确。参见 [研究计划](RESEARCH_PLAN.md)。

文档随实际开发更新：将新能力记入 CHANGELOG，并提供固定提交、报告、真实回读、测试范围与数据位置。发布继续采用轻量方式，避免上传完整模型和张量，也避免用“全部验证”代替具体的验收范围。
