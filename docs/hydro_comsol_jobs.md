# HydroDisturb COMSOL MCP 长任务

[新入口的自动步长续算验证](evidence/comsol-20261224-inlet-auto/README.md)比较了两套通道网格、两档内部步长上限及从起点重算。128 × 54 网格上，每 250 μs 输出，使用 40 μs 首步和 125 μs 内部步长上限，[分段续算](evidence/comsol-20261224-inlet-auto/tightRestart.json)与[同设置连续解](evidence/comsol-20261224-inlet-auto/tight.json)的入口均压时序相差 0.000418%，整壁剪切分布相差 0.00131%。输出间隔和流动时间尺度变化时需要重新验证。

[入口角点和整壁剪切验证](evidence/comsol-20261224-corner/README.md)给出了二维通道的[流量归一化入口请求](evidence/comsol-20261224-corner/m8.json)及[逐帧校验请求](evidence/comsol-20261224-corner/read_wall.json)。对相同的 128 × 54 和 128 × 82 网格，160 个正时间点上的整壁剪切相对差从 33.947% 降到 0.592%。过渡宽度是该算例的入口条件，改变它会改变局部剪切峰值。

[分段续算、全场积分与壁面剪切验证](evidence/comsol-20261224-wall/README.md)提供了本机通道算例的[限步续算请求](evidence/comsol-20261224-wall/capSplit.json)和[同设置连续对照](evidence/comsol-20261224-wall/capWhole.json)。在 128 × 54 网格、2.5 ms 输出间隔下，指定 40 μs 首步和 250 μs 步长上限后，入口压力时序相对差由 0.55811% 降到 0.01655%。该取值仅在这套模型和时间表上做过配对验证。

[对称网格和速度峰值复核](evidence/comsol-20261224-spatial/README.md)记录了通道算例的四边节点检查、局部极值搜索、时间步验证及 P1/P1 对照。

[二维通道的初值与固定步长 BDF2 验证](evidence/comsol-20261224-bdf2/README.md)包含本机 MCP 请求、五级网格对照和时间收敛结果。该算例通过 `execute_java` 单独生成一致初值，保留所有内部步以便核验。

[实机验收快照](evidence/comsol-20261223/README.md)记录了算例进度和已知问题。部署时把新版 mcp 包安装到运行 hydro_comsol 的服务器环境，重启 MCP 并刷新工具列表。已有同步接口保留。后台进程需要使用相同的服务账户和持久磁盘。客户端路径应换为服务器绝对路径。

## 确认运行位置和版本

在新连接中先调用 `inspect_environment(use_runtime=false)`，核对 `mcp_server.host`、`comsol_root` 和 `mcp_server.version`。这里读取本地目录，不启动求解器，不核验许可证。版本后缀是 MCP、Java 桥和工具箱源码摘要的前 12 位。完整摘要为 `mcp_server.source_sha256`，源码读取失败时为空。该摘要在服务进程加载时生成，忽略换行风格，不涵盖 COMSOL 安装和 Python 依赖。它与模型文件的哈希用途不同。

本机与工作区共用版本时，启动命令应指向工作区虚拟环境的 Python，参数为 `-m hydro_disturb_bench.mcp --transport stdio`，工作目录为项目根目录，`PYTHONPATH` 指向其 `src`。修改启动配置不会替换已连接的进程。新连接还应通过工具列表核对 `submit_solve` 的参数，单看工具数无法确认版本。切换主机不会迁移作业和检查点。

### 识别旧连接和后台进程版本

`inspect_environment(use_runtime=false)` 返回 `solve_parameters.submit_solve` 与 `solve_parameters.resume_job`，列出本进程实际加载的参数。客户端可以与 `tools/list` 对比，识别缓存的旧工具定义。`mcp_server.disk_source_sha256` 每次重新读取磁盘源码，`mcp_server.source_sha256` 保留进程启动时的值。

| `mcp_server.restart_required` | 含义与操作 |
| --- | --- |
| `false` | 已加载源码摘要和磁盘一致。 |
| `true` | 源码已变。重新连接本机 `hydro_comsol`，刷新 `tools/list`，再做预检。 |
| `null` 或无此字段 | 读取不到摘要或接入了早期版本。此时不能确认版本一致。 |

可用 `python scripts/check_hydro_mcp.py --local` 离线查看当前工作区指纹和求解参数。若有同一连接保存的完整环境回执和工具清单，运行 `python scripts/check_hydro_mcp.py environment.json --tools-list tools.json`，核对主机、源码指纹、求解参数和工具声明。退出码 0 表示本次核对通过，1 表示不一致或证据不足，2 表示输入无效。仅查看工作区不能确认已挂载版本。工具不会重启进程或修改配置。

新版服务在检查许可证之前比对版本。同步求解与 `execute_java` 中可直接识别的 `continueRun()` 和 `continueWithoutModelUpdate()` 也会进行此检查。若确认已过期，求解预检返回 `preflight.ready=false` 和 `action=reconnect_mcp`。实际提交或恢复求解时返回 `MCP_VERSION_MISMATCH`，不会创建作业或消耗恢复次数。查询、取消和只发布已有检查点仍可使用。

每次提交或恢复时，服务记录 `mcp_version`、`mcp_source_sha256`。后台进程记录 `worker_version` 与 `worker_version_match`。进程尚未启动或旧记录缺少摘要时，匹配状态为空。若启动后确认摘要不一致，后台进程在求解前停止。重新连接后从 `get_job_status` 核对 `recovery`，再对原 ID 预检 `resume_job`。上一次尝试的版本可在 `previous_attempt` 中看到，新增检查点也记录了 `worker_version`。旧记录不补填。

### 预览下一处真实断点

`submit_solve`、`resume_job` 的预检和作业详情在存在待完成的瞬态续算段时返回 `next_restart`。其中 `stage_index` 从 1 开始，`remaining_restarts` 包含当前待续算段。预备研究和第一段求解可能排在它前面，实际恢复入口仍以 `recovery.next_stage` 为准。

`start_time_s` 是共享时刻，`first_new_time_s` 是需要与连续解对比的首个新时刻。启用细化时可同时确认 `effective_window_s`、`restart_max_step_s` 及 `restart_until_s`。`check_first_frame=true` 提醒调用方核验压力等输出，不代表数值误差已经通过验收。单段、重放、稳态和仅发布任务不提供该预览。

## 临时路径和资源预检

Windows 下可以保留中文、空格和表情符号所在的项目目录、模型名及临时目录。MCP 优先使用可验证为同一目录的 ASCII 短路径，必要时在本地用户或系统临时目录下创建独立工作目录。遇到非 ASCII 临时路径时，仅为编译器和 COMSOL 子进程调整 `TMP`、`TEMP`、`TMPDIR`，使 JVM 类加载和 JNA 解压 DLL 使用兼容路径。不会修改系统环境。若找不到可写的兼容路径，检查 MCP 进程的临时目录设置和权限。

给下面的 `submit_solve` 参数增加 `preflight_only: true`，可校验计划、源文件摘要和本机资源，不创建作业或启动求解器。收到 `SUCCESS` 后还要检查 `preflight.ready`、`blockers` 和 `warnings`。预检会读取输入文件。实际提交和每一段开始前都会检查资源。被资源门槛拦截的提交返回 `INSUFFICIENT_RESOURCES`，不会分配作业 ID。

| 参数 | 作用 |
|---|---|
| `min_free_disk_bytes` | 每个不同卷的最低可用字节数。检查作业目录、输出目录、临时目录和实际选用的 JVM 临时目录。最低要求同时覆盖一个输入文件，至少 1 字节。 |
| `min_available_memory_bytes` | 最低可用物理内存字节数。默认报告快照，内存小于输入文件时提示。 |

两项参数均为可选的非负整数。若无法测量某项资源，默认给出警告，明确设置正数门槛时拦截。同步工具 `create_and_run_study`、`manage_study_solver` 以及含研究或求解器的 `run_workflow` 也支持门槛和下面的许可证与内存参数。预检不预留空间，不估算全部检查点的累计大小。

Windows 的 COMSOL 安装根目录若含非 ASCII 字符，部分 JDK 启动器会在查找 `java.dll` 时失败。服务先创建指向该安装目录的临时 ASCII 目录联接，验证文件系统身份，再启动编译器、JVM 或批处理。无法创建联接时尝试验证已有 ASCII 短路径。调用结束仅移除临时联接。`installation_path.configured` 保留原配置，`installation_path.launcher` 记录调用时实际使用的入口，不能将后者写入永久配置。

### 固定每段的 CPU 核数

在 `submit_solve` 中传入正整数 `solver_cores`。例如，分别提交 `solver_backend="cpu"` 与 `solver_backend="cudss"` 的作业时，两份都加上 `solver_cores=1`。这会控制两种后端的 CPU 核数，GPU 的选择保持原逻辑。省略该参数或传入 `null` 时沿用原来的启动设置。

1. 先设 `preflight_only=true`。检查 `preflight.ready`、`preflight.solver_cores` 和 `preflight.available_logical_cpus`。后者是系统报告的逻辑处理器上限，无法反映物理核的空闲程度。读不到上限或请求超过上限时阻止求解。每个待运行阶段都会重新检查容量，只剩发布时跳过。
2. 实际提交后，MCP 只在独立求解进程中设置 JVM、OpenMP 和 MKL 核数，使用临时偏好目录。许可证探测和编译进程不受该参数控制。每段都核对 JVM 读数和完整日志中的 COMSOL 核数。未识别到中英文原生核数记录、核数不一致或 JVM 标记重复，都会阻止该段验收。此时可检查日志语言、启动参数和原有偏好中的核数限制。
3. 用 `list_checkpoints` 或 `read_checkpoint_series` 查看 `solver_cores` 和 `solver_cores_evidence="jvm_and_comsol_log"`。该记录证明求解器报告的核数，无法证明每一时刻的线程数、CPU 亲和性或浮点结果逐位一致。
4. `resume_job` 继承原作业的核数，包括替换剩余稳态批次时。连续参考、跨后端参考、两次求解对照、重复性、时间步和网格比较都要求核数设置一致。历史作业若未指定核数，仍可与同样未指定的作业比较。若要改变核数，请建立新作业并按核数分组分析。

若 `job_diagnosis.symptoms` 包含 `solver_core_conflict`，优先按 `recovery.action="check_solver_cores"` 排查。比如错误信息中有 `requested=1, observed=2`，先检查 MCP 启动环境中的 `_JAVA_OPTIONS` 等 JVM 选项是否覆盖了请求。若问题来自原生核数日志，还要检查 COMSOL 的核数偏好以及日志语言和完整性。排除冲突后再用 `resume_job(preflight_only=true)` 预览原作业，已验收的检查点会保留。

参见[本机单核与双核验证](evidence/comsol-20261227-solver-cores/README.md)。

### CUDA/cuDSS 后端预检

`submit_solve` 通过 `solver_backend` 选择直接线性求解器。建议先用 `model_check="structure"`、`preflight_only=true` 预览，检查 `preflight.ready`、`solver_backend_selected` 和 `solver_backend_reason`。

| 请求 | 入队前的行为 |
|---|---|
| `cpu`（默认） | 跳过 GPU 探测，已有的 CPU 直接法和迭代法保持原设置。识别到选中的 cuDSS 直接求解器时改用 PARDISO。 |
| `cudss` | 运行时不可用时，预览返回 `ready=false`，提交不会创建作业。启用模型检查后，缺少受支持的直接求解器也会阻止提交。 |
| `auto` | 优先 cuDSS。硬件探测失败，或启用模型检查后未找到受支持的直接求解器时，记录原因并选择 CPU。 |

`inspect_environment(use_runtime=false)` 和 GPU 预检在限时子进程内加载 COMSOL 安装目录中的 CUDA 与 cuDSS，检查 `cudssCreate` 入口并调用 `cudaGetDeviceCount`。在 `gpu_capability` 中，`gpu_count` 来自 `nvidia-smi`，`visible_device_count` 才是当前 CUDA 进程的可见数量。该检查不分配求解句柄，也不能保证显存充足。Windows 下的 Java 子进程会单独注册 DLL 目录。

模型检查和求解使用相同的选择规则。仅统计活动的 FullyCoupled 或 SegregatedStep 通过 `linsolver` 引用的活动 Direct 节点。按研究提交 cuDSS 时须有已附着的序列，执行 `study.runNoGen()` 保留其设置。默认 `model_check="off"` 时仅做硬件预检，工作进程仍会在实际求解前检查节点，不兼容时终止。cuDSS 使用双精度，默认关闭混合计算及单节点多 GPU。求解后再次读取节点与配置，检查点中的 `solver_backend_direct_nodes` 对应日志里的 `HYDRO_SOLVER_BACKEND`。这些字段证明被选中的线性求解器设置，无法衡量显卡利用率或保证提速。

#### 选卡、混合计算与显存比例

将下列字段合并到 `submit_solve` 的顶层参数。保留已有的输入路径、独立输出路径和求解序列。先用 `preflight_only=true` 和 `model_check="structure"` 检查设备和活动节点，正式提交时去掉预览标志。

```json
{
  "solver_backend": "cudss",
  "solver_cores": 8,
  "gpu_ids": [0],
  "use_multiple_gpus": false,
  "hybrid_compute": true,
  "hybrid_memory_mode": "auto",
  "gpu_memory_fraction": 0.9,
  "precision": "double"
}
```

- 显式 GPU 控制仅接受 `solver_backend="cudss"`。使用 `gpu_ids=[0,1]` 时删去 `use_multiple_gpus` 或设为 `true`。仅设 `use_multiple_gpus=true` 会请求使用同一节点上所有符合要求的可见 GPU，至少需两张可见卡。预检不能保证硬件组合和驱动支持多卡求解。
- 编号从 0 开始，按父进程 CUDA 可见顺序解释。例如父进程 `CUDA_VISIBLE_DEVICES=5,3,2` 时，`gpu_ids=[2,0]` 将探测进程及求解 JVM 的可见列表限制为 `2,5`。不会修改父进程或其他作业。多卡时每张选中卡分别检查可用显存门槛。Windows 进程显存采样仍为各适配器合计。
- `hybrid_compute=true` 允许 cuDSS 在 CPU 与 GPU 间分配计算。与之独立的 `hybrid_memory_mode` 支持 `auto`、`always`、`never`。显式传入 `gpu_memory_fraction` 时仅允许 `auto`，取值为 (0, 1]，同时关闭该节点原有的手动 MB 限制。此值影响混合内存策略，不能强制分配指定显存或保证计算利用率。不传内存字段时保留输入模型的内存策略。参见 [COMSOL 6.4 Direct 设置](https://doc.comsol.com/6.4/doc/com.comsol.help.comsol/comsol_ref_solver.36.173.html)。
- 预检和检查点中的 `gpu_options` 保存规范化后的设置。各活动 Direct 节点在求解前后均需回读一致，日志中有 `HYDRO_CUDSS_OPTIONS` 记录。续算沿用已保存的参数。检查点的 `solver_backend_evidence` 另行记录原生后端证据。设置回读无法证明各张卡的负载和 CPU 所占的计算比例。
- 比较两组显卡配置时可用 `compare_solver_runs`，查看返回结果左右两侧的 `gpu_options`。检查同一后端的重复性、网格收敛或时间步收敛时，显式 GPU 设置必须一致。旧作业未记录设置时，不推断其与显式设置相同。

#### 核对每个求解步骤

GPU 预检启用 `model_check="structure"` 或 `"physics"` 时，查看 `preflight.solver_backend_routes`。求解后用 `list_checkpoints` 读取每段的 `solver_backend_routes`。后者也覆盖 CPU 作业。字段含义见下表。

| 字段 | 含义 |
|---|---|
| `references`、`segregated_steps` | 活动的线性求解器引用总数，以及其中来自分离步骤的数量 |
| `direct`、`direct_nodes` | 指向直接求解器的引用数，以及去重后的直接求解器节点数。两组共享同一个节点时分别为 2、1 |
| `iterative`、`unresolved` | 指向迭代求解器的引用数，以及缺失、未启用或无法识别的引用数 |
| `assignments` | 各步骤的 `caller`、目标 `target` 和类别 `kind`。列表为空或原始明细超过 1,536 字节时省略，计数和摘要仍完整保留 |
| `sha256` | 按求解顺序对所有活动步骤及其目标、类别计算的摘要 |

混合配置会提示 `mixed_linear_solvers:cudss_direct_only`。仅选中的 Direct 节点改用 cuDSS，迭代组保留原设置。若存在未解析引用，开启模型检查时显式 cuDSS 预检失败，`auto` 在入队前可回退到 CPU。硬件可用但关闭模型检查时，工作进程会在执行 cuDSS 前拒绝未解析的引用。

每次 cuDSS 求解均比对执行前后的分组引用。直接指定单个求解序列时，也会与模型预检和前一求解器检查点核对。先执行研究的作业允许研究和后续求解器使用不同的节点。新检查点的 `solver_backend_sha256` 关联该段输出哈希、分配记录、后端证据、节点数和稳态批次设置。旧版检查点只能复核原有字段。

工作进程扫描完整私有日志中的后端、分组、自由度、时间网格和 BDF 重启标记。长进度输出不会挤掉这些记录。重复或过长的控制行会阻止验收。恢复时按阶段顺序复核新检查点的 `index`，重复、倒序或跳号均会阻止续算和仅发布操作。

稳态分批要求存在一个活动的 Segregated 节点，其中至少一个 SegregatedStep 已启用。每批执行前后均读回终止方式和设定的迭代次数。`iterations` 表示核实过的配置，收敛性仍需检查残差和物理量。见[本机两组求解器对照](evidence/comsol-20261227-solver-groups/README.md)。

检查点还记录 `solver_backend_evidence`。当完整日志中出现可识别的中英文 cuDSS 启用信息，并且求解后配置一致时，值为 `cudss_log_and_settings`。仅验证了设置时，值为 `settings_only`。日志语言、详细程度和是否需要矩阵分解都会影响原生提示是否出现。CPU 作业若出现 cuDSS 启用信息会被阻止验收。

检查作业状态中的 `solver_backend_requested`、`solver_backend` 和 `solver_backend_reason` 可追溯选择结果。入队后各阶段和续算必须保留选定后端。默认的 `reference_mode="segmentation"` 要求分段作业与连续对照使用相同后端。cuDSS 在中途失效时保留已验收的检查点，恢复环境后再预览续算。改用 CPU 需要新建作业。参见[本机 CPU、cuDSS、显卡隐藏和取消续算验证](evidence/comsol-20261227-cudss/README.md)。

### 对照 CPU 与 cuDSS 的逐帧结果

使用 `submit_solve(reference_mode="backend")` 可以在发布结果前检查切换线性求解后端产生的数值差异。该模式比较两个独立的单段瞬态作业，不改变已有分段验收规则。

1. 先按[连续压差对照](#用连续解验收重启后的压力)建立一份独立的 CPU 基准。指定 `solver_backend="cpu"`、`solver_tag` 和 `quality_checks`。使用 `transient_mode="restart"`，不设前置研究，将 `checkpoint_every` 设为不小于输出区间数。省略参考作业和参考误差限值。
2. 基准成功后，复制其提交参数，改用新的输出文件，指定 `solver_backend="cudss"`、`reference_mode="backend"` 和基准的 `reference_job_id`。给需要比较的指标加上 `max_abs_error`。至少要比较一项。单段无断点，不接受 `max_first_new_error` 和 `max_seam_gap`。也可以先求 cuDSS 基准，再用 CPU 验收。对照作业不接受 `auto`。
3. 用 `preflight_only=true` 预览。加上 `model_check="structure"` 可在入队前对照两侧活动线性求解器的分配。预检就绪后去掉预览标志再提交。执行时核对输入文件摘要、求解序列、时间表、基础步长、指标定义、Direct 引用和可用的自由度读数。两侧都需有活动 Direct 节点，且不能存在未解析的引用。迭代组保留原求解方式。cuDSS 一侧必须同时有求解器配置和可识别的原生启用日志。
4. 在 `get_job_status` 中查看 `reference.solver_backend`、`reference.solver_backend_evidence` 和 `latest_checkpoint.quality.checks[].reference`。通过验收后用 `read_checkpoint_series` 读取每帧误差，其符号为新作业值减去参考值。超差时返回 `RESULT_QUALITY_FAILED`，查看 `failed_quality`，该段不会登记或发布。

以下片段用在已有 CPU 基准的三维方管模型上。另需提供相同的 `source_model`、新 `output_model` 和真实的 `reference_job_id`。示例阈值只用于这次对照。

```json
{
  "solver_backend": "cudss",
  "reference_mode": "backend",
  "model_check": "structure",
  "solver_tag": "sol1",
  "time_points_s": [0, 0.001953125, 0.00390625, 0.005859375, 0.0078125, 0.009765625, 0.01171875],
  "checkpoint_every": 6,
  "bdf_steps_per_interval": 4,
  "bdf_initial_step_s": 0.00000390625,
  "quality_checks": [{
    "name": "pressure_drop", "method": "AvSurface", "expression": "p", "unit": "Pa",
    "component": "duct", "selection": "upstream", "reference_selection": "downstream",
    "min": -0.01, "max": 0.35, "max_abs_error": 1e-10
  }],
  "preflight_only": true
}
```

请保留两个作业的日志与验收记录。恢复求解不能改变步长，恢复发布和逐帧查询都会再核对两侧记录。若要更换基准、后端或阈值，请另建作业。详见[本机双向对照与超差拒收记录](evidence/comsol-20261227-backend-reference/README.md)。

### cuDSS 显存与进程内存

调用 `inspect_environment(use_runtime=false)` 时，查看 `gpu_capability.device_memory`。其中 `device` 为 CUDA 进程可见的设备序号，`free_bytes` 和 `total_bytes` 来自 [CUDA Runtime 的 cudaMemGetInfo](https://docs.nvidia.com/cuda/cuda-runtime-api/cuda_runtime_api/group__CUDART__MEMORY.html)。隔离探测进程会初始化 CUDA 上下文，退出后不保留资源。多卡机器请先确认 CUDA 默认设备与 COMSOL 目标一致。数值是预检当时的快照，其他进程可以随后占用显存。

将下面的字段加入已有的 `submit_solve` 请求即可预览显存要求。示例使用 256 MiB 的显式下限，样本来自本机轻量三维模型。给自己的模型估算时，应替换为同一设备、物理场、求解器和存储策略下的实际样本。

```json
{
  "solver_backend": "cudss",
  "model_check": "structure",
  "preflight_only": true,
  "min_free_gpu_memory_bytes": 268435456,
  "gpu_memory_profile": {
    "samples": [{"dofs": 5765, "gpu_peak_bytes": 146288640}],
    "target_dofs": 5765,
    "safety_factor": 1.25
  }
}
```

- 两个参数均可单独使用。默认 `cpu` 不探测设备。设置显存要求时应选择 `cudss` 或 `auto`。主机内存继续单独使用 `min_available_memory_bytes` 和 `memory_profile`。
- 预检按 `min_free_gpu_memory_bytes` 和 `gpu_memory_estimate.recommended_available_bytes` 中的较大值设置 `required_gpu_memory_bytes`。正值要求有效的可用显存读数。显存不足或无法测量时，显式 cuDSS 提交会被拦截，`auto` 可在入队前回退到 CPU。入队后、每段开始及续算预检都会对已选定的 cuDSS 重新检查。只发布完成的检查点时跳过 GPU 探测。
- 可用 `list_checkpoints` 中的 `gpu_memory_sample` 作为一个样本。该项要求 COMSOL 原生日志和节点设置都确认 cuDSS，并且采到了正值。Windows 以约 0.2 秒间隔读取求解 JVM 对应 PID 在所有适配器上的专用显存，记录 `gpu_memory_sampled_peak_bytes`、`gpu_memory_sample_count` 和采样范围。未取得有效读数时检查 `gpu_memory_sampling_error`。采样可能漏掉瞬时峰值，[微软也记录了部分系统上计数器读数异常的情况](https://learn.microsoft.com/en-us/troubleshoot/windows-client/performance/gpu-process-memory-counters-report-wrong-value)。这些数据只用于容量规划。
- 省略 `target_dofs` 时按最大样本估算。指定后，每个样本都要有 `dofs`。已有规模内取不低于目标规模的下一档及更小档的最大值。超出样本范围时沿用幂律外推，可选 `exponent`，只有一个规模时默认按二次增长。样本数有限或模型结构变化时，建议补测接近目标的网格。显存估计不保证分解过程中一定有足够空间。
- 设置 `gpu_memory_profile.calibration="direct_3d"` 可查看固定开销加自由度数的 4/3 次幂的拟合结果。有重复样本时还会报告离散程度。该拟合仅供比较，不降低提交门槛。用 `get_job_status` 或 `list_jobs` 查看 `checkpoint_gpu_memory`，其中保留已验收、确认启用 cuDSS 且显存计数器读数有效的阶段峰值。见[本机三档网格显存和分离求解器验证](evidence/comsol-20261227-gpu-memory/README.md)。

### 许可证

| `license_check` | 行为 |
|---|---|
| `off`（默认） | 跳过检查，保持原有无 JVM 的预检方式。`ready=true` 不代表许可证可用。 |
| `entitlement` | 用 `ModelUtil.hasProductForFile` 检查 MPH 所需产品的授权覆盖，返回 `covered` 或 `not_covered`。不测试浮动席位。 |
| `checkout` | 覆盖检查通过后调用 `checkoutLicenseForFile` 实际尝试签出，返回 `checked_out` 或 `checkout_denied`。检查 JVM 退出时释放，不为排队中的作业保留席位。 |

可用 `license_products` 列出额外需要的 COMSOL 许可证功能码。没有源模型时，启用检查必须提供功能码。检查文件授权不会自动推断后续脚本新增的物理场。[COMSOL 6.4 ModelUtil 文档](https://doc.comsol.com/6.4/doc/com.comsol.help.comsol/api/com/comsol/model/util/ModelUtil.html)说明了检查覆盖与实际签出的区别。

启用检查会启动独立 JVM，即使是 `preflight_only=true` 也有启动开销。资源不满足时跳过签出。实际提交时会检查一次，后台获得锁后按每段实际输入复查，恢复沿用原选项。仅重试发布时不启动 JVM。查看 `preflight.license.outcome`。明确未覆盖或拒绝签出时返回 `LICENSE_UNAVAILABLE`。启动失败、功能码查询异常或无有效回读时为 `unknown` 和 `LICENSE_CHECK_FAILED`。两类都阻止求解。不要把查询失败解释为席位耗尽。

### 从小模型估算峰值内存

Windows 后台求解成功后，在 `latest_checkpoint` 或 `list_checkpoints` 里查找 `memory_sample`。其中 `peak_bytes` 是单个求解 java.exe 进程的生存期峰值工作集，包含 JVM 及其进程内原生库，排除编译器、子进程和其他作业。指定求解器时，服务用 [SolverSequence.getSize()](https://doc.comsol.com/6.4/doc/com.comsol.help.comsol/api/com/comsol/model/SolverSequence.html) 读取解的自由度数。多序列研究不会猜测自由度。系统计数器不可用时省略样本。

分段作业比较峰值时，先检查 `get_job_status` 返回的 `state` 是否为 `succeeded`，再读取 `checkpoint_memory`。`list_jobs` 的每个作业条目也提供相同的汇总。各段串行运行，取最高单段峰值。只看 `latest_checkpoint` 可能漏掉前段峰值。没有可用的进程峰值记录时，`checkpoint_memory` 为空。

| `checkpoint_memory` 字段 | 含义 |
|---|---|
| `peak_working_set_bytes`、`peak_stage_index` | 已提交检查点中最大的单进程峰值及其段号。峰值相同时取最早一段。 |
| `peak_working_set_scope` | 仅统计 `windows_java_process`。不计其他进程，也不包含失败后未保存检查点的求解尝试。 |
| `measured_stages`、`all_stages_measured` | 有有效测量的段数、是否覆盖全部计划段。缺失、运行中或取消的段不能按零计。 |

对使用 `time_points_s` 的作业，`list_checkpoints` 的可选字段 `logged_steps` 记录该段日志中从 1 开始的连续编号步数。后台进程逐行读取本段完整日志，自动步长统计不受进度摘要长度限制。插值输出行不计步。日志表头无法识别、编号不连续或缺少结束标记时省略自动步长统计，保留已验证的 `saved_frames`。末个内部步可能走过最后一个保存时刻。重放会重复计算前缀，重启会重复保存段界且可能保留上一段的辅助解。各段步数之和反映重复计算量，各段帧数之和不能当作独立时间点数。见[自动 BDF 分段验证](evidence/comsol-20261225-auto-segments/README.md)。

按 [COMSOL 内存规划建议](https://www.comsol.com/support/knowledgebase/1030)，先在物理场、求解器、并行度和保存策略相同的几个较小规模上测量，再决定是否细化。将这些检查点的 `memory_sample` 作为 `memory_profile.samples` 传入。下例仅演示接口，数值为构造的样本。

```json
{
  "source_model": "D:/cases/ready.mph",
  "output_model": "D:/cases/solved.mph",
  "solver_tag": "sol1",
  "preflight_only": true,
  "license_check": "checkout",
  "memory_profile": {
    "samples": [
      {"dofs": 100000, "peak_bytes": 2147483648},
      {"dofs": 200000, "peak_bytes": 4294967296}
    ],
    "target_dofs": 400000,
    "safety_factor": 1.25
  }
}
```

本服务的估算规则如下。缺省 `target_dofs` 表示同工况重复，取样本最大峰值。目标在样本范围内时，取到首个不小于目标的规模为止的历史最大值。超出范围时，用实测最大峰值乘以（目标自由度 / 最大实测自由度）的幂。默认指数取首末规模的对数增长斜率，最低为 1。仅一个规模时按指数 2 给出规划情景并警告。可用 `exponent` 显式指定指数。外推跨度大时应补测更接近目标的规模。

示例的 `preflight.memory_estimate.estimated_peak_bytes` 为 8 GiB，计入默认 25% 余量后为 10 GiB。`required_memory_bytes` 取含余量的估计和显式内存门槛的较大值。预估会参与拦截，不代表实际峰值上限。未提供样本时估计为空，不从 MPH 文件大小推断求解内存。

### 如何解读小模型的固定开销

[三维方管层流校准](evidence/comsol-20261224-3d-memory/README.md)记录了五套六面体网格和一次重复求解。三次逐级预测的平均绝对百分比误差为 11.23%。[三维样本参数](evidence/comsol-20261224-3d-memory/memory_profile.json)仅适用于同类稳态模型、求解器和并行设置，不应与下方二维样本合并。

[本机四网格校准](evidence/comsol-20261224-memory/README.md)中，用两套网格预测 4,808 自由度模型的峰值，高估 3.45%。加入第三套数据后，预测 18,540 自由度模型时低估 3.55%。这两次预测只验证了同一系列的短瞬态算例。

当自由度增加多倍、进程峰值只略有增加时，把全部工作集按自由度放大会高估同系列小模型的需求。此时查看 `preflight.memory_estimate.fixed_cost_fit`。它用不同规模的实测峰值分别估算固定开销和每个自由度的增量。相同规模重复测量时取最大值，避免某一规模因重复次数较多而主导拟合。

| 返回字段 | 解读 |
|---|---|
| `distinct_dof_count` | 不同的实测自由度数目。两个点可以确定直线，仍需用第三套网格验证。 |
| `reference_dofs`、`reference_peak_dofs` | 前者是保守计算的参考规模，后者是贡献参考峰值的实测规模。若峰值随网格细化下降，两者可能不同。 |
| `fixed_cost_fit.intercept_bytes` | 最小二乘直线的截距，包含各类固定开销，不能单独归因于 JVM。 |
| `fixed_cost_fit.bytes_per_dof` | 拟合直线的斜率。 |
| `fixed_cost_fit.estimated_peak_bytes` | 截距加斜率乘目标自由度，向上取整且至少为已测最大峰值。仅作参考。 |
| `fixed_cost_fit.max_fit_error_pct` | 各训练规模相对实测峰值的最大绝对拟合误差。评估外推精度时应另用未参与拟合的网格。 |

仅当目标在实测范围以外、至少有两个不同规模、端点增长低于线性、截距和斜率为正且未指定指数时，才返回该参考拟合。否则该字段为空。资源检查继续使用外层 `estimated_peak_bytes` 和原有余量，较低的参考值不会放宽门槛。若需要估算远大于历史样本的模型，应先补做相近规模的测量。

### 三维直接求解与重复波动

对同一系列的三维直接求解，在 `memory_profile` 内设置 `"calibration": "direct_3d"`，并传入大于全部实测规模的 `target_dofs`。可直接在[七档网格样本](evidence/comsol-20261224-3d-growth/memory_profile.json)中补上目标自由度。先用 `preflight_only=true` 查看 `preflight.memory_estimate.direct_3d_fit`。省略 `calibration` 时保持原返回结构。

| 字段 | 含义 |
|---|---|
| `estimated_peak_bytes` | 每个规模只取一次最高峰值，拟合固定开销加自由度的 4/3 次幂项，至少取已测最高值。 |
| `typical_peak_bytes` | 每档先对峰值求算术平均，向上取整到字节，再用同一曲线拟合。 |
| `repeated_dof_count`、`max_repeat_spread_pct` | 有复跑的规模数，以及这些规模中最大的一组（最高值 / 最低值 − 1）× 100%。 |
| `max_peak_over_mean_pct` | 同规模最高值相对该组均值的最大增幅。与最高值对最低值的涨幅区分。 |
| `repeat_adjusted_peak_bytes` | 把最大增幅用于均值预测，再与最高值拟合结果取较大者。避免对已经取高的峰值重复加成。 |

至少需要两个不同的实测规模。缺少外推目标、指定了 `exponent`、拟合截距或增量非正、预测越界时，`direct_3d_fit` 为空。没有复跑时，波动百分比和补偿预测为空。同值复跑的波动为零。均值拟合失败或补偿越界时不返回补偿值。相同自由度只有在其余设置一致时才可视为复跑。

4/3 是本机小算例的候选指数。它只作用在随规模增长的部分，不要用 `exponent` 替代这个选项。后者会缩放整个进程峰值并影响拦截。[两档新网格验证](evidence/comsol-20261224-3d-growth/README.md)中，线性拟合对各档最高峰值的平均绝对百分比误差为 2.85%，4/3 次幂为 3.62%。建议优先参照线性拟合，用补偿结果检查波动风险。所有可选拟合仅供参考，`required_memory_bytes` 计算不变。

### 瞬态求解的内部步数与保存解数

在同一网格上估算改变步数或输出密度的影响时，使用 `memory_profile.calibration="transient"`。请保持物理场、材料、离散、求解器、并行度、终止时刻及每帧保存的变量相同。不要把这些测量当作同自由度的普通复跑，也不要与 `direct_3d` 或 `exponent` 混用。

可直接复用[本机三维瞬态校准参数](evidence/comsol-20261225-transient-memory/memory_profile.json)。先执行 `submit_solve(preflight_only=true)`，查看 `preflight.ready` 和 `preflight.memory_estimate.transient_fit`。所有计数均为正整数，预估参数不会改变模型中的步长、求解次数或保存策略。

| 输入 | 取值方式 |
|---|---|
| `target_dofs` | 固定的自由度数，必须与每条样本的 `dofs` 相同。 |
| `target_steps`、`target_stored_solutions` | 计划接受的内部时间步数和计划保存的解数，两者独立。 |
| `samples[].dofs`、`samples[].peak_bytes` | 取自同一次求解的 `latest_checkpoint.memory_sample`。 |
| `samples[].accepted_steps` | 实际接受步数。本例取到达终点的 BDF 日志行的步编号，插值输出行不计步。 |
| `samples[].stored_solutions` | 实际保存的解数。通过 MCP 的 `execute_java` 回读 `sol.getSize()[1]` 与 `sol.getPVals()` 交叉核实。保存初始解时要把它计入。 |

上述计数针对单段、单时间序列的求解进程。自动步长下，输出间隔数不能代替内部步数。作业进度只保留尾部日志，缺少可核实的终点步编号时不要推算。分段重启或重放会改变各进程实际求解和保存的范围，不要直接合并各段计数。

在两个维度上各选至少两个水平，交叉测量并复跑。MCP 使用包围目标的相邻水平，目标正好在内部测点上时取前一区间。缺少四角中任一组合、自由度不同或目标超出范围，预检返回 `INVALID_PARAMETER`。独立验证点单独保留，避免把未补齐的新水平混入校准网格。

| `transient_fit` 字段 | 含义 |
|---|---|
| `step_range`、`stored_solution_range` | 本次插值用的两个内部步数和两个保存解数。 |
| `estimated_peak_bytes`、`mean_peak_bytes` | 分别对四组最高值、四组均值做双线性插值，向上取整到字节。 |
| `step_effect_bytes`、`storage_effect_bytes` | 在另一因素的两个水平上，分别计算组均值的高档减低档，再取两者平均。是整个区间的变化量，不能直接当作每步或每帧开销。 |
| `interaction_bytes` | 高保存量与低保存量下，步数变化带来的两项差值之差。 |
| `repeated_group_count`、`max_repeat_range_bytes` | 做过重复测量的组合数、同组最高与最低峰值之差的最大值。未做复跑时极差为空。 |

插值和差值仅用于分析。预检继续以**全部样本中的最高峰值**乘 `safety_factor`，与手动内存下限取较大值。负差值不足以支持下调内存门槛。详见[三维瞬态试验与独立验证](evidence/comsol-20261225-transient-memory/README.md)。

## 提交与查询

向 submit_solve 传入下列参数。示例标签仅供说明，模型须预先配置好物理场、网格和研究。默认情况下，先前未配置研究的纯 CAD 文件不能直接求解。

```json
{
  "source_model": "D:/cases/ready.mph",
  "output_model": "D:/cases/solved.mph",
  "study_tags": ["init", "steady"]
}
```

每个研究成功后自动保存一个完整 MPH。研究按顺序运行，研究之间如何使用前序解由原模型配置决定。如果同时提供 solver_tag，在研究之后运行该求解器。避免重复指定同一求解流程。输出必须是新文件。

新任务在入队前读取一次原始文件并将 SHA-256 写入回执及持久状态，提交大文件时需计入这次读取的耗时。若要确保提交的是先前检查过的文件，可将 `inspect_model` 的 `sha256` 原样传给 `expected_source_sha256`。值必须是 64 位十六进制字符。格式错误或内容不符时不创建作业。取得求解锁后再次核对输入，排队期间文件内容改变会停止该任务。已有检查点的恢复按实际使用的检查点及重算起点校验。

| 工具 | 输入 | 作用 |
|---|---|---|
| submit_solve | 上述模型与求解参数 | 提交并返回 job_id |
| list_jobs | limit、offset | 重连后查找任务 |
| get_job_status | job_id | 返回状态、阶段序号、最近进度日志、更新时间及最新检查点 |
| list_checkpoints | job_id、offset、limit | 逐页列出已提交的 MPH、SHA-256 和分段信息 |
| read_checkpoint_series | job_id、checkpoint_index、metric_name，可选 offset、limit | 读取已验收瞬态检查点的逐帧数值和可用的连续解误差 |
| read_restart_trial_series | job_id、stage_index、trial_index、metric_name，可选 offset、limit | 复核未通过参考误差验收的候选，读取该段保存的指标与有符号偏差 |
| estimate_restart_timescale | job_id、checkpoint_index、field_names，可选 timeout_sec | 只读访问已验收检查点的末帧，估计 Variables 初始化时间尺度 |
| assess_time_step_convergence | job_ids、metric_name、max_abs_change，可选 max_first_new_change | 比较三至八档时间步，核对最近两次细化的全帧变化和各段首个新时刻的变化 |
| assess_mesh_convergence | job_ids、metric_name、component_tag、mesh_tag、max_abs_change，可选 max_first_new_change、max_change_fraction_of_peak | 在相同步长控制下比较三至八档网格，核对原始模型和实际求解自由度 |
| compare_solver_runs | left_job_id、right_job_id、metric_name、max_abs_error，可选 max_first_new_error | 比较相同 BDF 设置的两次求解，定位首次差异、首次超差和最大偏差 |
| assess_solver_repeatability | job_ids、metric_name、max_abs_error，可选 max_first_new_error | 逐帧统计同一后端的波动及 CPU 与 cuDSS 的跨组差异，每个参与的后端至少提供两份作业 |
| assess_restart_accuracy | job_ids、metric_name、max_abs_error、max_first_new_error，可选 max_seam_gap | 每份真实续算分别对照自己的连续解，区分初始段、接缝与重启后新增帧的误差 |
| read_response_chunk | response_id、offset | 在同一进程中按字节取回完整响应 |
| cancel_job | job_id | 请求停止，轮询至终态 |
| resume_job | job_id，可选 preflight_only、timeout_sec、bdf_steps_per_interval、bdf_restart_refinement、bdf_restart_window_s、bdf_restart_candidates | 预览恢复，或沿用原任务 ID 从首个未完成段开始 |

普通研究执行后，至少一个关联的求解序列须有非空解。指定求解器时检查该求解器自身。空解会使任务进入 `failed`，该段不写检查点。非空检查不能证明数值收敛或物理量正确，仍需根据算例用 `evaluate_results` 校核。旧版本已写出的记录不会批量改写。

`list_checkpoints` 和 `list_jobs` 的 `limit` 是条数上限（1–50，默认 20）。服务按 UTF-8 JSON 的 50,000 字节预算整条分页。首次从 `offset=0` 开始，后续用返回的 `next_offset`，直到它为 `null`。用 `returned` 核对本页占用的位置数。按请求的 `limit` 翻页可能漏项。`list_jobs` 的 `unavailable_jobs` 也占用位置，即使 `jobs` 为空也要核对下一页。任务按更新时间排序，轮询期间有变动时应按 ID 去重并重新核对。

**大响应回读**。若单条记录超过预算，页面保留标识和游标，完整页面由 `_full_response` 引用。大型日志和其他经服务裁剪的工具响应也可通过该字段回读。对于同步工具错误，`details` 超过 4,000 字符就会生成带句柄的预览，即使整包小于 50,000 字节。后台作业只持久化有限长度的错误详情，客户端不能跨进程使用工作进程中的临时句柄。务必先恢复完整页，再处理记录。以下示例中 `call` 为返回结构化字典的异步 MCP 调用。

```python
import base64
import hashlib
import json


async def complete(call, reply):
    if not reply.get("_truncated"):
        return reply
    ref = reply.get("_full_response", {})
    if not ref.get("available"):
        raise ValueError("Full response unavailable, reduce the request size")
    data = bytearray()
    while True:
        part = await call("read_response_chunk", response_id=ref["response_id"], offset=len(data))
        if part["status"] != "SUCCESS" or part["offset"] != len(data):
            raise ValueError("Missing response chunk")
        data.extend(base64.b64decode(part["data_base64"], validate=True))
        if part["next_offset"] is None:
            break
        if part["next_offset"] != len(data):
            raise ValueError("Inconsistent response offset")
    if len(data) != ref["total_bytes"] or hashlib.sha256(data).hexdigest() != ref["sha256"]:
        raise ValueError("Incomplete response")
    return json.loads(data)
```

每块最多 32 KiB 原始数据，逐块解码 Base64，合并字节后再解码 UTF-8。句柄只在当前 MCP 进程有效，应按敏感信息保管。内存缓存总计 64 MiB，最长可读取 10 分钟，容量不足时最早的结果会先失效。超过容量的响应会标记不可用，单条超容量分页记录会报错。已失效时可重新查询只读数据，避免重复执行写入或求解操作。分块仅恢复 MCP 裁剪前的工具结果，不会补齐上游已省略的数据或将进度尾部变成完整求解日志。

`get_job_status` 的 `status` 表示本次查询结果。即使返回 `SUCCESS`，也应检查 `state`。正常流程为 `queued`、`running`、`publishing`、`succeeded`。收到停止请求后任务进入 `cancelling`，清理完毕后进入 `cancelled`。最终发布期间停止请求不再生效。

若任务进入 `failed` 或 `interrupted`，查看 `error` 和 `job_error_code`，需要时再读 `job_error_details` 和求解日志。例如，编译或求解超时返回 `TIMEOUT_EXCEEDED`，输入或检查点哈希不符返回 `MODEL_VALIDATION_FAILED`，工作进程启动失败或失去租约返回 `COMSOL_CONNECTION_FAILED`。启动失败的提交回执包含 `job_id`，可在修复环境后使用。主动取消没有任务错误码。恢复时清空上一次的错误字段，旧版本记录可能仅有 `error`。

`job_diagnosis.symptoms` 可标明超时、非线性不收敛、迭代次数达到上限或病态预条件器。只有匹配已知诊断文本时才会出现相应标签，原始消息明确以秒给出时可同时返回 `time_s`。该值是报错时刻，恢复点以 `latest_checkpoint` 为准。中英文日志中能明确识别的故障还会给出 `job_diagnosis.suggestions`。诊断不会修改物理场、调参或自动重试。

重复提交会得到独立 ID。`resume_job` 拒绝并行恢复活动任务。工作进程在整个尝试期间持有 `worker.lock`。查询时若发现该锁已丢失，任务转入 `interrupted`，启动宽限期为 30 秒。若发布后进程意外退出，续算会比对已有成品与末检查点哈希，二者一致时直接结束。

### 读取检查点的逐帧压差

若求解跨次复用了拒收测量，分页读取会复核从首段到所选检查点的恢复回执和对应日志摘要。跨作业比较会复核各作业的全部恢复回执。缺失或改动这些日志会得到 `MODEL_VALIDATION_FAILED`。保留作业目录中的原始日志，单独复制 MPH 无法复核完整历史。对绑定连续参考的分段作业，恢复前和最终发布前还会重新读取各已验收段的完整指标流并校验摘要。

先从 `list_checkpoints` 取得已验收检查点的 `index`，再将 `quality_checks` 中的指标原名传给 `read_checkpoint_series`。仅接受作业 ID，不接受文件路径。查询使用本机作业目录中已登记的那次求解及通过验收的候选日志，无需打开 MPH 或重新求解。即使后续段失败，仍能查询已提交的前几段。

下面沿用上文的 `call` 和 `complete`，读取第二个检查点的压差。帧号和检查点序号从 1 开始，分页偏移从 0 开始。每页默认 100 帧，允许 1–256 帧，响应字节限制可能使实际帧数更少。

```python
async def pressure_history(call, job_id, checkpoint_index=2):
    offset, receipt, rows = 0, None, []
    while offset is not None:
        reply = await call("read_checkpoint_series", job_id=job_id,
                           checkpoint_index=checkpoint_index, metric_name="pressure_drop",
                           offset=offset, limit=100)
        page = await complete(call, reply)
        if page["status"] != "SUCCESS":
            raise ValueError(page["message"])
        current = (page["checkpoint_sha256"], page["series_sha256"],
                   page.get("reference_series_sha256"), page["total"])
        if receipt is not None and current != receipt:
            raise ValueError("Checkpoint changed between pages")
        receipt = current
        if page["offset"] != len(rows) or page["returned"] != len(page["rows"]):
            raise ValueError("Unexpected page boundary")
        rows.extend(page["rows"])
        offset = page["next_offset"]
        if offset is not None and (not page["returned"] or offset != len(rows)):
            raise ValueError("Missing or duplicated frames")
    if len(rows) != receipt[-1]:
        raise ValueError("Incomplete series")
    return rows
```

| 返回字段 | 如何使用 |
|---|---|
| `rows[].frame`、`global_frame` | 分别对应本段帧号和完整输出网格的帧号。跨段对照用后者。 |
| `time_s`、`value`、顶层 `unit` | 时间取自求解时已核验的请求网格，`time_basis="requested_grid"`。数值来自已保存的逐帧标量。未指定单位时 `unit` 为空。 |
| `reference_value`、`signed_error` | 仅为配置了 `max_abs_error` 的指标返回，符号为本段值减去连续解。 |
| `shared_first_frame`、`first_new_frame` | 真实续算保留接缝两侧读数，后续段第 2 帧才是首个新时刻。回放按上一个计划目标定位首个新时刻，保留实际保存的完整前缀。第一段 `first_new_frame` 为空。 |
| `attempt`、`accepted_trial` | 前者为此次任务运行的序号，后者为该段通过验收的候选序号。未启用候选时后者为空。 |
| `series_sha256`、`checkpoint_sha256` | 每页重新核对整段所有指标的二进制数值、时间表和定义。模型摘要沿用登记时的记录，查询不会重新读取 MPH。 |
| `bdf_fixed_order`、`bdf1_steps`、`bdf1_startup_steps`、`bdf2_steps` | 显式指定阶数时回显配置。一阶方案的 `bdf1_steps` 为总步数，另外两个计数为零。二阶方案分别记录一阶启动步数和二阶步数。旧检查点即使只登记了总步数，也会从日志读取阶次。 |

查询还会重新核对已绑定的连续解及固定 BDF 的步长日志。页外数据损坏、缺少日志或旧回放未存时序摘要都会返回 `MODEL_VALIDATION_FAILED`，不返回部分帧。未登记指标、尚未提交的段和非瞬态检查点返回 `INVALID_PARAMETER`。缺少时序摘要时，仍可用 `list_checkpoints` 查询已有摘要。若需要逐帧数据，请用新版 MCP 和 `quality_checks` 另建作业，保留历史记录。见[三段回放和真实续算逐帧对照](evidence/comsol-20261227-checkpoint-series/README.md)。

以下四种瞬态比较都会核对每段的活动线性求解器分配。若只记录了空列表，或有任何引用无法解析，工具会拒绝比较。CPU 作业可以只使用迭代求解器。CPU 与 cuDSS 跨后端对照另需核实 Direct 节点和原生 cuDSS 日志。使用同一固定步长的两次求解对照、重复性检查和网格比较还要求每段的一阶启动步数相同。

### 查看拒收候选的压力时序

当 `get_job_status` 显示作业已失败、取消或中断，且 `failed_restart_trials` 保留了参考偏差超限的候选时，可以读取当前未验收段的测量记录。无需保留拒收的 MPH 或再次求解。下面读取第二段的第一个候选。

```json
{
  "job_id": "<作业编号>",
  "stage_index": 2,
  "trial_index": 1,
  "metric_name": "pressure_drop",
  "offset": 0,
  "limit": 100
}
```

段和候选均从 1 计数。候选序号按当前 `failed_restart_trials` 的顺序排列。跨次继续搜索时，`attempt` 表示该测量的原始提交序号。每次取 1–256 帧，沿用上文的分页和大响应处理方式，读到 `next_offset=null`。跨页核对 `attempt`、`trial_log_sha256`、`series_sha256`、`input_sha256` 和 `reference_series_sha256`，以免混合不同次提交。

只支持设置了 `max_abs_error` 的指标。每一页都要核对同组拒收候选、已验收段和连续解。缺少原始日志或证据摘要时拒绝返回数据。已验收段、正在运行的任务、尚未确定优胜者的临时候选，以及未使用候选列表的单次失败不属于这个接口。返回的 `accepted` 与 `passed` 始终为 `false`。`input_sha256` 指向启动该段的已验收检查点，拒收读数不能作为续算初值或已验收训练数据。

如果最后一个候选触发数值范围或接缝限制，MCP 停止自动搜索。作业以 `RESULT_QUALITY_FAILED` 结束后，只要全部测量有限、原始日志摘要完整、重算的失败报告与 `failed_quality` 完全一致，就可以只读查看这一组记录。`continue_restart_trials` 和 `extend_restart_search` 仍会拒绝复用这组测量。若要更换候选，请先保存所需诊断页，再预检新列表。新搜索只从已验收的检查点起算。见[本机压力上限超限与恢复试验](evidence/comsol-20261228-bdf-order/README.md)。

### 检查固定步启动阶段的采样

固定步真实续算的预检结果在 `next_restart.fixed_step_sampling` 标出首个新增帧对应的内部步号 `first_new_solver_step`、此前未保存的步数 `unsaved_before_first_new` 和从第一步开始连续保存的步数 `consecutive_steps_saved`。已验收及拒收的时序页还会报告实际未保存的一阶启动步数 `unsaved_bdf1_steps`。拒收页的每一行另有段内 `solver_step` 和按核验日志得到的 `bdf_order`。共享帧的步号为 0，阶数为空。自动步长下不推断步号和阶数。

`assess_restart_accuracy` 的每份固定步结果将这些信息汇总到 `fixed_step_sampling`。`within_tolerance` 只评价已保存的时刻。若 `restarts_missing_first_step` 大于零，至少一处断点未保存首个内部步。要检查启动峰值，请同时加密连续解与续算的输出时间表。

### 自动加密断点后的输出

在 `submit_solve` 的连续参考和分段请求中使用相同的 `bdf_startup_sampling`，可在每个指定时刻后逐步保存解。下面的示例保留原 7 帧，补齐两个断点后的前 128 个固定步。原有第 128 步只保留一次，两份作业的输出时间表均有 261 个不同时刻。

```python
times = [k / 512 for k in range(7)]
breaks = [1 / 512, 4 / 512]
shared = dict(
    solver_tag="sol1",
    time_points_s=times,
    bdf_fixed_step_s=1 / 65536,
    bdf_startup_sampling={"steps": 128, "after_s": breaks},
)
continuous = dict(shared, checkpoint_every=len(times) - 1)
restart = dict(shared, checkpoint_times_s=breaks)
replay = dict(restart, transient_mode="replay")
```

这三组参数用于补充已有的模型、输出路径、求解控制和质量检查。先预检并完成单段连续作业，再把它的 `job_id` 作为分段作业的 `reference_job_id`。每次预检核对 `startup_sampling_summary.output_grid_sha256`，确认连续与分段时间表相同。参考求解的指标定义也须匹配。见[三维方管自动采样复测](evidence/comsol-20261228-startup-sampling/README.md)。

- `steps` 为正整数，按内部步计数，不含共享帧。各窗口都必须放得下指定步数，不能跨过下一个断点或求解终点。每次请求自动新增帧数上限为 100,000，防止极小步长导致无界展开。仅支持固定 BDF。
- `after_s` 按严格递增顺序列出原始输出表中的内部时刻。单段连续作业必须提供。多段作业默认使用原断点，显式提供时必须与全部断点一致。服务先按原时间表解释 `checkpoint_every` 或 `checkpoint_times_s`，再插入采样时刻。固定步回放也保留原段界。
- `next_restart.first_new_time_s` 对应加密后的第一步，首帧限值和候选搜索都在这个时刻计算。`original_first_new_time_s` 是原有的下一帧。提交和恢复时，初始化倍数始终乘以原间隔 `interval_factor_basis_s`。若改为自行编辑 `time_points_s`，服务只能看到编辑后的间隔，宜直接传初始化秒数。
- `startup_sampling_summary` 列出原帧数、展开帧数、实际新增帧数及每次求解最多保存的帧数 `max_saved_frames_per_solve`。后者包含初始帧，回放还包含完整前缀。使用瞬态内存标定时，`memory_profile.target_stored_solutions` 应覆盖这个数量。更密的输出会增加内存、存储与后处理开销。
- 恢复沿用已提交的采样设置。服务重建加密时间表，核对原始输出、段界、日志中的实际帧数和首末时刻。需要更改窗口时另建匹配的连续和分段作业。未保存的旧帧无法从原有稀疏结果推断。参见[逐步测量发现的压力峰值](evidence/comsol-20261227-restart-sampling/README.md)和[自动加密与手工时间表对照](evidence/comsol-20261228-startup-sampling/README.md)。

### 比较两次求解

已有两个 `succeeded` 瞬态作业时，用 `compare_solver_runs` 比较同一后端的重复运行，或比较 CPU 与 cuDSS。它只读取本机作业，重新校验验收记录、指标时序、求解器日志和已绑定的参考解。比较结果不会更改原作业状态。若要在求解时就按连续基准验收，请使用[后端对照验收](#对照-cpu-与-cudss-的逐帧结果)。

以下示例将右侧作业的压差减去左侧作业的压差，限值单位为 Pa。

```json
{
  "left_job_id": "<第一次求解的 ID>",
  "right_job_id": "<第二次求解的 ID>",
  "metric_name": "pressure_drop",
  "max_abs_error": 1e-10,
  "max_first_new_error": 1e-10
}
```

**可比条件**。两份作业必须来自同一份输入 MPH，直接指定相同求解序列且不含前置研究。时间表、分段位置、实际采用的重启策略、指标定义与单位、求解器分配和记录的自由度均须匹配。各段须沿用同一固定步长或同一自动步长上限。两侧的步长、基准首步与相对容差设置也须一致。恢复时改变了后续段步长上限的作业不适用。不同后端还须逐段确认选中的 Direct 节点和原生 cuDSS 启用证据。工具会拒绝重复 ID、不可比或证据损坏的作业。旧版作业若缺少输入摘要绑定，仍须保留原始 MPH 供复核。旧版真实续算还须有验收时绑定的重启策略，否则工具会拒绝比较。

**读取结果**。只有 `status="SUCCESS"` 时才有数值结论。此时仍须检查 `within_tolerance`。各限值包含等号，设为零可检查逐帧相等。自动限步下，内部实际步数允许不同。步号记录有缺口时，该侧的 `logged_steps` 为空，原因见 `step_log_issue`。

| 字段 | 含义 |
|---|---|
| `compared_frames`、`unique_times` | 前者计入续算接缝两侧和重放前缀，后者只统计不同输出时刻 |
| `first_difference`、`first_violation` | 按段号、段内帧号找到的首次非零差和首次超限。未出现时为 `null` |
| `max_abs_error`、`worst` | 所有已保存帧中的最大绝对差及首次达到该值的位置 |
| `max_first_new_error`、`first_new` | 各段首个新输出的最大绝对差及位置。初段和续算段取第 2 帧，重放段跳过已有前缀 |
| `different_frames`、`violating_frames` | 数值有差异的帧数和超限帧数。同一帧触发两个限值只计一次 |

定位记录保留两侧原值、右减左的 `signed_error`、从 1 起算的 `checkpoint_index`、`frame`、`global_frame` 和秒数 `time_s`。省略首个新输出限值时仍会报告该项差异。见[本机同后端重复与跨后端试验](evidence/comsol-20261227-compare-runs/README.md)。

### 检查重复求解的波动

一次 CPU 与 cuDSS 的差异可能也包含重复运行的波动。对同一输入文件和相同[求解条件](#比较两次求解)独立提交多次作业，保留每次结果。用 `assess_solver_repeatability` 读取 2 至 8 个成功作业的验收记录。作业 ID 必须互异，每个参与的后端至少提供两个作业。只提供一个后端也可以。以下示例用较严的 10⁻¹⁰ Pa 检查压力差异。

```json
{
  "job_ids": ["<CPU 作业 1>", "<cuDSS 作业 1>", "<CPU 作业 2>", "<cuDSS 作业 2>"],
  "metric_name": "pressure_drop",
  "max_abs_error": 1e-10
}
```

服务按实际选用的后端分组。它逐段核对已保存的步进表、求解器分配、指标和参考解，无需启动新求解。默认检查每一帧。可选 `max_first_new_error` 另限每段首个新增帧的差异，包括初段。两项限值都使用指标本身的单位，恰好等于限值时通过。

| 字段 | 解释 |
|---|---|
| `groups.cpu`、`groups.cudss` | 在每个保存位置计算该组最大值减最小值。只返回参与的组。`runs` 按请求顺序列出该组各作业及可核实的步数。 |
| `cross_backend` | 每个位置在所有跨组组合中找出绝对差最大的一对。带符号差值取 cuDSS 减 CPU。只比较同一后端时为 `null`。 |
| `worst`、`first_new`、`first_violation` | 最大差值、各段首个新增位置的最大差值和首次超差。包含作业 ID、段号、帧号、时间和两个实测值。并列时保留最早的位置。 |
| `different_frames`、`violating_frames` | 组内或跨组有差异、超限的保存位置数。同一位置多对超限只计一次。保留接缝两侧和每次重放的前缀。 |
| `cross_backend.disjoint_frames` | 两组观测区间完全分离的帧数。仅在端点相接也算重叠。 |
| `cross_backend.max_gap`、`largest_gap` | 逐帧取两个闭区间最近端点的距离，重叠时记零。报告其中的最大距离及所在位置。`signed_gap` 为近端点的 cuDSS 值减 CPU 值。全部重叠时 `largest_gap` 为空。 |
| `fixed_order_matched`、`solver_dofs_verified` | 固定 BDF 阶次已逐段匹配时前者为真，自动限步时为空。各作业都缺少自由度记录时后者为假。 |

**判定按所有作业对的实际差值执行**。组内和跨组的全部限值都满足，顶层 `within_tolerance` 才为真。某帧 CPU 结果范围为 [1, 3]，cuDSS 为 [2, 4] 时，区间重叠，间隔为 0，跨组最大绝对差仍为 3。区间来自所选样本，不能凭重叠或分离判定误差成因。参见[本机固定步长、自动限步和三段续算对照](evidence/comsol-20261227-repeatability/README.md)。

### 按连续参考核验断点误差

用 `assess_restart_accuracy` 复核 1 至 8 份已成功的分段作业。每份作业至少两段，使用 `transient_mode="restart"`，不含预备研究。须在提交时绑定[连续参考](#用连续解验收重启后的压力)，并对该指标启用 `max_abs_error`。只填分段作业的 ID，每个 ID 只能出现一次。下面示例的压差限值单位为 Pa。

```json
{
  "job_ids": ["<分段作业一>", "<分段作业二>"],
  "metric_name": "pressure_drop",
  "max_abs_error": 9.5e-7,
  "max_first_new_error": 5e-7,
  "max_seam_gap": 1e-9
}
```

不同作业可以使用不同断点、网格或后端，但须有相同的指标定义和输出时刻。每份作业与自己的连续参考须使用相同输入、求解器、后端、核数设置和基准步长控制。工具复核逐帧数据、验收摘要、日志、活动线性求解器路由及记录的自由度。cuDSS 还须有实际使用记录。旧版记录若未绑定源文件摘要，需要保留原始输入文件，缺少路由证据的作业需要重新计算。此工具只读取已有证据，不启动 COMSOL。

先检查 `status`。若返回 `SUCCESS`，再看 `within_tolerance`、`failed_job_ids` 和按输入顺序列出的 `runs`。限值为非负有限数，恰好相等视为通过。重新评估不改变原作业验收状态。

| 字段 | 统计范围 |
|---|---|
| `worst` 与 `max_abs_error` | 所有保存帧与连续解的差值，接缝的两份记录都参与 |
| `initial_peak` 与 `restarted_peak` | 前者统计第一次重启前的所有帧，后者只统计每个续段第 2 帧起的新增时刻 |
| `first_new` 与 `max_first_new_error` | 每个续段第 2 帧与连续解的差值，不含初始段 |
| `worst_seam` 与 `max_seam_gap` | 续段首帧减上一段末帧，省略接缝限值时仍报告差值 |
| `violating_frames` | 超过任意一项限值的保存帧数，同一帧最多计一次 |

各峰值位置保留有符号差值 `signed_error`。除接缝外，方向均为分段值减同一时刻的连续值。若要直接比较两次使用相同分段方案的结果，使用 [`compare_solver_runs`](#比较两次求解)。若要判断网格是否足够细，使用[多档网格对照](#比较多档网格)。参见[本机断点偏移和后端对照](evidence/comsol-20261227-restart-accuracy/README.md)。

### 比较多档时间步

对同一输入和输出时间表分别计算三至八档步长。确认各作业均为 `succeeded` 后，从粗到细将 ID 传给 `assess_time_step_convergence`。该工具只读取本机已验收数据，无需运行求解器。例如，以下请求使用 Pa 作为压差单位，两个绝对变化限值仅用于示例。

```json
{
  "job_ids": ["<粗档作业 ID>", "<中档作业 ID>", "<细档作业 ID>"],
  "metric_name": "pressure_drop",
  "max_abs_change": 0.0002,
  "max_first_new_change": 0.00005
}
```

**保持其他条件一致**。只比较直接指定求解序列的瞬态作业，不带前置研究。各档需有相同的输入文件摘要、求解器、后端、分段位置、有效重启设置、输出网格、已保存帧数和指标定义。各段核对活动线性求解器分配和已有的自由度记录。cuDSS 需要原生启用日志。所有阶段都要有可复核的标量时序。工具也会核对已绑定的连续基准。

- 固定 BDF 使用递减的 `bdf_fixed_step_s`，工具重新检查每段的步进表。
- 自动限步使用递增的 `bdf_steps_per_interval`，实际的 `max_step_s` 上限必须严格递减。保持同一基准首步，可显式指定不超过最细上限的 `bdf_initial_step_s`。上限缩小不能保证每个内部步都同比缩小。
- 工具会重读每档的内部步进表。自动步长的记录不完整时，`levels[].logged_steps` 为 `null`，`step_log_issue` 指明首个异常检查点和已确认的连续行数。例如 `unexpected_step` 表示下一条步号与预期不符。工具仍可比较通过校验的输出帧。固定步长必须有完整步进表才能验收。
- 各档要么全部省略 `bdf_relative_tolerance`，要么使用相同的显式值。不要把收紧容差和缩小步长上限放在相邻两档。参见[同一模型上的两组自动限步试验](evidence/comsol-20261227-bdf-rtol/README.md)。
- 一个请求只比较一种步长控制方式。若要评估 CPU 和 cuDSS 的差异，使用[后端对照验收](#对照-cpu-与-cudss-的逐帧结果)。

**读取判断结果**。先检查 `status`。成功表示数据可比较。每个 `comparisons` 条目对应相邻两档，带符号变化均为细档减粗档。最后两项都满足限值时，顶层 `within_tolerance` 才为 `true`。等于限值视为通过。较早的超差记录保留在报告内。没有指定 `max_first_new_change` 时，只将全帧限值作为通过条件。

| 返回值 | 含义 |
|---|---|
| `levels[].step_s`、`step_control` | 固定步长 `fixed` 或自动步长上限 `adaptive_max`，单位秒 |
| `max_abs_change`、`worst` | 每对结果的全帧最大绝对变化及其首次出现的位置。真实续算保留接缝两侧，重放保留每段保存的前缀 |
| `first_after_start` | 初段第 2 帧，即起点后的首个输出 |
| `max_first_new_change`、`first_new` | 各段首个新输出中最大的绝对变化及其位置。续算取第 2 帧，回放取上一计划终点之后的第 1 帧 |
| `final_signed_change` | 最后一段末帧的变化。不能用它代替全时序判断 |
| `change_fraction_of_peak` | 全帧最大绝对变化除以细档绝对峰值，分母为 0 或比值无法表示时为空 |
| `last_change_decreased` | 最近一次全帧最大变化是否比前一次小。独立报告趋势，不代替限值检查 |

新版瞬态检查点的 `quality_binding_version=2` 将输入摘要和当段设置纳入验收记录，不会固定尚未执行的后续阶段。对未带该字段的旧记录，工具需要原输入 MPH 仍存在并与登记的摘要相符。同一请求中同一路径只计算一次文件摘要。工具不会打开 COMSOL 模型。时序或步进证据损坏、后端混用、步长乱序时返回 `MODEL_VALIDATION_FAILED`，不返回部分对照表。

通过阈值仅表示在该输入、该网格和这些已保存时刻上，该指标对最近两次细化的变化满足要求。它不能证明解的绝对精度、网格独立性或未保存时刻上的误差。参见[本机三维方管逐帧验证](evidence/comsol-20261227-time-refinement/README.md)。

### 比较多档网格

将 3 至 8 个已完成的瞬态作业按网格从粗到细传给 `assess_mesh_convergence`。保留每档的原始输入 MPH 和验收记录。先用同一网格做[时间步对照](#比较多档时间步)，再固定步长设置考察网格加密。连续解和三段续算要分别提交比较。以下为方管压差的示例，三个限值均可按工程要求自行选取。

```json
{
  "job_ids": ["<粗网格作业 ID>", "<中网格作业 ID>", "<细网格作业 ID>"],
  "component_tag": "duct",
  "mesh_tag": "grid",
  "metric_name": "pressure_drop",
  "max_abs_change": 0.0002,
  "max_first_new_change": 0.00005,
  "max_change_fraction_of_peak": 0.01
}
```

**选择可比的作业**。使用相同的求解序列、后端、BDF 控制、起始步长、相对容差设置、输出时间表、分段、实际采用的重启设置和指标定义。自动限步时各档的内部步数仍可能不同。若要隔离时间步变化，请用已核验完整步进表的固定 BDF。每段须有 `quality_binding_version=2` 的验收记录。工具会重新核对时序、求解日志和已绑定的参考解。

- 每档原始 MPH 的 SHA-256 必须不同且与作业登记值一致。所选网格须已完成，单元数和求解自由度逐档严格增加，顶点数不得减少。每档的各段自由度必须相同。
- 工具比较 `inspect_model` 返回的参数、几何、物理场、材料、研究、求解器、数据集等可见结构。仅所选网格的单元数和顶点数允许变化。若通过全局参数改变网格尺寸，参数表差异也会导致拒绝。可在同一输入的副本上直接调整网格节点并重新建网。
- 缺少检查记录时，工具会在本机只读打开原模型，不重新求解。首次比较耗时较长时，可先在同一 MCP 连接中逐档调用 `inspect_model`。服务进程最多缓存 24 份结构摘要，每次比较仍重新计算文件摘要。`levels[].inspection_reused` 表示本次是否命中缓存。

**判断变化**。逐帧变化取细档减粗档，保留接缝两侧和重放前缀。全帧上限 `max_abs_change` 必填。可用 `max_first_new_change` 另限各段首个新时刻的变化，包括初段。两者单位与指标一致。可选的 `max_change_fraction_of_peak` 比较全帧最大绝对变化与细档全帧最大绝对值之比，0.01 表示 1%。细档峰值为零时比值返回 `null`，启用相对限值时只接受全帧完全相同的情况。

先看 `status`，再看 `within_tolerance`。最后两对相邻网格均满足全部已设限值才通过，等于限值也通过。用 `worst` 定位全帧最大变化，用 `first_new` 定位首个新时刻的最大变化。末帧值 `coarse_final_value` 与 `fine_final_value` 仅用来辅助判断。网格顺序错误、源文件变化或求解条件不一致时返回 `MODEL_VALIDATION_FAILED`。

**结论范围**。报告始终标记 `physics_equivalence_verified=false`。模型结构无法覆盖所有节点属性。需另行确认研究实际使用所选网格，并核对几何尺寸、材料数值、载荷、边界条件和离散阶次。通过只说明指定指标在采样时刻满足变化限值。参见[本机连续解与三段续算的网格对照](evidence/comsol-20261227-mesh-assessment/README.md)。

## 求解前检查模型和逐段验收

`submit_solve` 的两项可选参数独立生效。默认 `model_check="off"`，省略 `quality_checks` 时沿用原先的非空解和时间网格检查。也可先带 `preflight_only=true` 预览。预览不会计算表达式或求解，启用模型检查会启动本机 JVM 读取 MPH，实际提交和从检查点恢复时会再核对相应输入。

| `model_check` | 检查范围 |
|---|---|
| `structure` | 研究及活动步骤、指定求解序列、分段类型、限步所需的 BDF 设置、网格状态和质量指标引用的命名选择。 |
| `physics` | 在结构检查基础上，检查同一活动物理场的入口、出口和壁面有效选择。入口或出口为空、边界实体重复归属会阻止提交。 |

从 `preflight.model` 读取计数和问题标签。每类问题最多列出前 20 条，完整数量在 `counts` 中。模型错误会使 `preflight.ready=false`，实际提交返回 `MODEL_VALIDATION_FAILED`。资源不足时跳过模型读取。网格未构建、没有组件材料或壁面选择为空等情形会给出提示，部分模型在研究运行时生成网格或使用全局材料。物理检查仅覆盖 `InletBoundary`、`OutletBoundary` 和 `WallBC`，无法据此证明角点处的速度相容性、材料属性完整性或方程适定性。

以下为本地三维直管模型使用的附加参数。给已有的分段求解请求增加这些字段前，请按实际量纲、工况和误差预算设置阈值。

```json
{
  "model_check": "physics",
  "quality_checks": [
    {
      "name": "pressure_drop",
      "method": "AvSurface",
      "component": "duct",
      "selection": "upstream",
      "reference_selection": "downstream",
      "expression": "p",
      "unit": "Pa",
      "min": -0.01,
      "max": 0.2,
      "max_abs_step": 0.1,
      "max_seam_gap": 1e-9
    }
  ]
}
```

- 每次可配置 1 至 16 个不同名称的指标。每项需要 `name` 和 `expression`，默认用 `EvalGlobal`。对线、面、体分别使用后缀 `Line`、`Surface`、`Volume`，加上前缀 `Av`（平均）、`Int`（积分）、`Max` 或 `Min`（空间极值）。例如 `MaxSurface` 可检查二维流体域每帧的最大速度。COMSOL 的[空间极值 API](https://doc.comsol.com/6.4/doc/com.comsol.help.comsol/comsol_api_results.52.102.html)返回每帧的极值，检查项中的 `min` 和 `max` 仍表示允许的数值范围。
- 空间指标必须指定组件和命名选择。指定 `reference_selection` 时先对两个选择分别计算指标，再逐帧相减。组件应只有一个几何，选择维度须与线、面、体对应。读取时再次核对求解器、数据集组件、几何和命名选择，即使没有启用模型预检也会执行。建议显式给出 `unit`。
- 每项每帧都必须是有限实数。可设置闭区间端点 `min`、`max`，以及相邻帧绝对变化上限 `max_abs_step`。仅有一帧时无法通过变化量检查。`max_seam_gap` 比较上一段末帧和本段同一时刻的首帧，只适用于有真实重启的瞬态计划。首个新时刻在第 2 帧，其与第 1 帧的绝对差单列为 `first_abs_step`。接缝相等不能证明 BDF 历史已恢复，也不能替代连续解对照。
- 指定求解器时，每个求解器阶段都验收。仅指定研究时检查最后一个研究，要求恰好一个非空关联求解序列。检查在求解 JVM 内进行，临时结果节点会被移除。查看 `list_checkpoints` 中各段的 `quality` 或 `get_job_status.latest_checkpoint.quality`。
- 超限时返回作业错误码 `RESULT_QUALITY_FAILED`。`failed_quality` 保留首个违规帧号、测量值和阈值。该段不登记为检查点，最终文件不发布，已通过的段可用于恢复。若指标读取本身失败，应同时查看 `error` 和求解日志。恢复沿用原验收标准，如需调整指标应另建作业。
- 启用验收时，新提交的作业用 `quality_checks_sha256` 固定表达式、选择和阈值等定义。每个需要验收的检查点用 `quality_sha256` 将报告与检查点编号、文件哈希和定义关联。使用连续参考解的作业沿用含参考信息的 `acceptance_sha256`。这些摘要用于发现数据损坏，无法防止有写权限的人同时替换记录和摘要。
- 预览恢复、实际恢复、后台启动和发布前均复核已登记的验收报告。摘要、名称、单位或帧数不符，极值、首末值或步间变化超限，或真实瞬态重启的接缝差与相邻两段记录不符时，返回 `MODEL_VALIDATION_FAILED`。稳态分批和从头重放没有共享瞬态帧。旧版普通检查点仍可用现有字段复核，但缺失的历史摘要无法追溯补验。

参见[本地 MCP 验证记录](evidence/comsol-20261225-mcp-acceptance/README.md)。

### 用连续解验收重启后的压力

先在同一个本机 MCP 作业目录中计算连续对照。给 `submit_solve` 传入 `solver_tag` 和完整的 `time_points_s`，将 `checkpoint_every` 设为至少总时刻数减一。用 `transient_mode="restart"`，不加前置研究。连续作业只有一段。用 `quality_checks` 指定要比较的量。下面示例测量直管两端的截面平均压差。

```json
{
  "name": "pressure_drop",
  "method": "AvSurface",
  "expression": "p",
  "unit": "Pa",
  "component": "duct",
  "selection": "upstream",
  "reference_selection": "downstream"
}
```

等对照作业进入 `succeeded`，并确认 `latest_checkpoint.quality.series_sha256` 已生成。另建分段作业，指定新的输出文件、较小的 `checkpoint_every` 和顶层 `reference_job_id`。使用原始输入 MPH 和相同的求解器、完整时间表与基础步长设置。至少一个同名指标需增加 `max_abs_error`。可另外指定 `max_first_new_error`。两者均为非负绝对容差，单位与该指标相同，等于限值时通过。没有增加误差上限的其他指标仍按原规则独立验收。

| 检查项 | 比较对象 |
|---|---|
| `max_seam_gap` | 上一段末帧与当前段第 1 帧在同一时刻的值 |
| `max_abs_step` | 本段内相邻输出时刻的值 |
| `max_first_new_error` | 真实续算时比较第 2 帧。固定或限步自动 BDF 重放时比较上一个计划目标之后的第一帧。首段不适用 |
| `max_abs_error` | 当前段每一帧与连续解在对应时刻的值，包含共享帧和首段。重放核对整个已保存前缀，含越过目标的帧 |

前两项不能替代连续对照。预检只核对配置和已保存的参考数据，不计算新解。比较使用通过时间网格回读的同一组输出索引，不插值。对照必须是带有标量摘要的单段瞬态作业。请保留对照作业的状态文件与求解日志，摘要覆盖时间表、求解器步长设置、指标定义和每一帧实测值。缺日志、摘要变化、选择或单位不同等情况会在启动求解前被拦截。省略 `reference_job_id` 时不做连续解比较。

在检查点的 `quality.checks[i].reference` 或失败时的 `failed_quality.checks[i].reference` 中读取以下字段。

- `first_new_signed_error` 表示续算值减连续解值。首段没有真实重启，该值为空。
- `max_abs_error`、`max_abs_error_frame`、`max_abs_error_time_s` 分别为本段最大绝对偏差、段内帧号（从 1 开始）和发生时刻。并列最大时取首次出现。另有实测值和对应的参考值。
- `max_error_fraction_of_peak` 为该段最大绝对偏差除以连续对照全程的最大绝对值。它是比值，换算成百分数时乘以 100。参考峰值为零时留空。

超限会阻止该段登记和最终发布。核对 `recovery` 后，可以用 `resume_job` 在保持基础步长设置和验收标准不变的前提下调整重启细化倍数及持续时间。先用 `preflight_only=true` 检查，确认后再显式恢复。服务会核验已通过段的报告和对照摘要。若要改基础步长，需要相应的连续对照和新作业。

参见[本机运行中恢复与连续解对照](evidence/comsol-20261225-reference-restart/README.md)。本例用首个新时刻 0.00005 Pa、各帧 0.0002 Pa 两项绝对容差，其他模型需独立确定阈值。

## 失败后恢复

先读 `get_job_status` 中的 `recovery`。其中 `next_stage` 从 1 开始，`input_model` 和 `input_sha256` 对应实际续算起点。用 `resume_job(job_id=..., preflight_only=true)` 检查文件摘要、资源和拟用参数。预览不增加尝试次数，不改变失败状态。实际恢复也在入队前检查，取得求解锁后再核验输入。只有显式恢复才会启动新的尝试。新回执的 `previous_attempt` 保留上次尝试摘要，各检查点的 `attempt` 记录其产生批次。

| `recovery.action` | 处理建议 |
|---|---|
| `increase_timeout` | 检查编译或求解耗时，按需在恢复时传入正的 `timeout_sec`。 |
| `review_result_quality` | 核对失败帧、单位和选择。若参考解误差超限，先读 `recovery.reference_failure_scope` 与 `recovery.reference_guidance`。 |
| `check_constraints` | 检查冲突约束、奇异矩阵涉及的自由度和参考条件。 |
| `check_materials`、`check_variables`、`check_selections` | 分别检查材料覆盖、表达式作用域和实体选择。 |
| `review_time_steps` | 出现重复误差测试失败时，检查初始值、载荷变化和重启后的步长。 |
| `free_disk_space` | 检查临时目录、检查点和输出卷剩余容量，保留已登记检查点。 |
| `free_resources` | 检查 `preflight.volumes` 与可用物理内存，释放资源后重新预检。 |
| `check_license` | 查看 `preflight.license`，核对功能码、授权和可用席位后再显式恢复。 |
| `verify_input_or_checkpoint` | 核对原文件和检查点。恢复要求内容与已登记的摘要一致。 |
| `check_java_environment` | 排查 JVM 启动、DLL 依赖和临时路径。 |
| `review_solver` | 先读诊断和求解日志。仅未完成的 `restart` 时间段可在恢复时指定更严格的 `bdf_steps_per_interval`，已保存段保持原值。 |
| `publish_only` | 全部段已完成。只检查目标卷能否写出末检查点并重试发布，或核对已存在的成品。无需 JVM，不接受求解器参数。 |
| `retry_stage` | 检查停止原因，确认条件合适后再恢复。 |

当 `max_abs_error` 或 `max_first_new_error` 超限时，`recovery.reference_failure_scope` 标明超差发生在哪一类求解中。它用于定位，不能单独证明成因。

- `initial_segment` 表示第一次断点前已超差。先用相同设置重复连续解，检查起步段的差异。调整断点候选不会影响首段。
- `restarted_segment` 表示从检查点启动的段超差。分别检查共享时刻、首个新增时刻及全段峰值。
- `replay_prefix` 表示从原输入重放时超差。核对整个前缀，包含先前输出过的时刻。
- `backend` 表示单段后端对照超差。分别在两个后端重复计算，评估各自的结果波动。

预览不会求解。启用模型检查时会读取相关 BDF 设置。首次在恢复时增加限步，若模型明确拒绝自动步长要求，服务会撤回这次未生效的限制，并在 `job_diagnosis.rejected_bdf_steps_per_interval` 记录该值。再次显式恢复可沿用模型原设置。分段变更限步后仍需复核段界和连续对照。

### 从中断的候选搜索继续

先读取 `get_job_status`。若本段已经有拒收记录，可按下表选择 `resume_job` 的预检参数。状态中的建议只依据已登记的记录，预检才会复核日志、参考解和资源。

| 现场 | 预检时的选择 | 对候选的处理 |
| --- | --- | --- |
| `recovery.restart_trials.continue_available=true` | `continue_restart_trials=true` | 按原计划从本段的 `next_trial` 开始。中途退出且未登记的候选会重算。 |
| 原额度耗尽，存在 `recovery.restart_search_extensions` | 将其中一个对象传给 `extend_restart_search` | 复用已核验的拒收测量，只为当前断点追加试算。 |
| 希望重新搜索 | 省略上述两项 | 从未完成段的第一个候选重新开始。可用 `bdf_restart_candidates` 替换剩余各段的候选。 |

例如，末段的两个 Variables 候选均因首帧压差超限被拒，偏差异号，状态建议可以插值。先预检以下请求。

```json
{
  "job_id": "<失败作业 ID>",
  "extend_restart_search": {
    "interpolate_first_new_error": "pressure_drop",
    "max_trials": 4
  },
  "preflight_only": true
}
```

这里的 `max_trials` 是**本次追加的次数上限**，取整数 1 至 4。当前断点连同复用的试算总共最多 6 次。上例预检应显示 `next_restart.completed_trials=2`、`next_trial=3`、`remaining_trials=4`。若末段每次需要 128 步，剩余的 `expected_steps` 为 128，`max_steps_with_retries` 为 512。已有达标结果、接缝或物理范围超差、缺少可用的新点时，均不能追加。无建议时请先核查失败原因。

普通列表要追加二分或插值，须有至少两个不同的纯 Variables 尺度和可用的变号区间。已有搜索策略时只能增加同一策略、同一指标的额度。`minimize_restart_error` 仅能在原有选优策略上追加。两种复用操作互斥，除 `timeout_sec` 外不能变更求解设置或候选列表。

预检逐个读取拒收日志，核对检查点摘要、时间网格、步数、后端、质量误差和候选顺序。确认 `preflight.ready` 和 `next_restart.next_candidate` 后，去掉 `preflight_only` 再提交。worker 会再次核验恢复回执。候选序号在同一断点内跨提交连续编号，换段后从 1 开始。每次求解均以最近通过验收的检查点为初值，拒收的 MPH 不参与后续计算。参见[进程中断实测](evidence/comsol-20261227-trial-resume/README.md)和[追加搜索对照](evidence/comsol-20261227-extend-search/README.md)。

新版在登记拒收记录时同步保存 `restart_trial_evidence_version=1` 和 `restart_trial_evidence_sha256`。任意一项缺失、版本不符、日志或计划与摘要不符都会阻止复用。旧版作业没有这两个字段，首次恢复只能从现有日志重建并交叉核对测量，无法追溯此前未改变测量值的日志改动。入队时写入新摘要，验收完成后清除当前段的临时字段。已复用的历史前缀可在对应检查点的 `restart_trial_resume` 中复核。

## 瞬态分段

```json
{
  "source_model": "D:/cases/transient_ready.mph",
  "output_model": "D:/cases/end.mph",
  "solver_tag": "sol2",
  "time_points_s": [0, 0.05, 0.10, 0.15, 0.20],
  "checkpoint_every": 2
}
```

时间点使用绝对秒数。仅用于具有单个活动 Variables 和单个活动 Time 节点且按指定时间保存输出的求解器。程序核对实际保存的时间。上述示例每两个输出区间写一份 MPH。为兼容原任务，默认 `transient_mode="restart"`，不指定额外步长限制。此时两段分别覆盖 [0, 0.10] 和 [0.10, 0.20]。后段通过 copySolution 和 Variables 引用前段末解。最终输出为末段模型，完整时序需读取各段检查点。

### 自定义断点时刻

`submit_solve` 可按绝对秒数指定 `checkpoint_times_s`。各项必须严格递增，并精确等于 `time_points_s` 中的内部时刻。空列表、端点、重复值、非输出时刻都会被拒绝。服务不会补点或就近取值。此参数与 `checkpoint_every` 互斥，即使显式传入 20 也会冲突。两个参数都省略时仍按每 20 个输出区间分段。

以下是一次预检的参数片段。补充输入和目标模型路径后可用。输出时刻为 k/512 s，在 k = 1 和 4 分段。

```json
{
  "solver_tag": "sol1",
  "time_points_s": [0, 0.001953125, 0.00390625, 0.005859375, 0.0078125, 0.009765625, 0.01171875],
  "checkpoint_times_s": [0.001953125, 0.0078125],
  "transient_mode": "restart",
  "bdf_fixed_step_s": 0.0000152587890625,
  "preflight_only": true
}
```

在此步长下，`restart` 三段各走 128、384、256 步，共 768 步。改用 `replay` 后，每个前缀都从头开始，预算为 128 + 512 + 768 = 1,408 步。两种模式也支持自动步长。恢复作业会复核原分段计划，包括尚未求解的断点。移动断点需另建作业。

### 选择分段精度和成本

| 场景 | 提交选项 | 结果和限制 |
|---|---|---|
| 短算例需要复现原自动步长连续解 | `transient_mode="replay"` | 从同一初态重算每个前缀，最后一个 MPH 已含全时序。不能从上个前缀末解直接续步 |
| 短算例需要复现指定上限的连续解 | `transient_mode="replay"` 加同一 `bdf_steps_per_interval` 正整数 | 所有前缀从原初态开始，使用完整时间表的起点、首步和上限。末段保留完整序列 |
| 长算例需要断点续算，也要控制自动步长 | `transient_mode="restart"` 加 `bdf_steps_per_interval` 正整数 | BDF 仍然自适应选步，首步和上限按完整时间表统一计算。越大通常越慢 |
| 固定内部步长对照 | `transient_mode="restart"` 加 `bdf_fixed_step_s` | 默认手动 BDF2，设 `bdf_fixed_order=1` 可全程使用 BDF1。各段保持相同的步长和阶数配置，逐步核验日志 |
| 固定步长下保持原模型，并消除反复重启造成的历史偏差 | `transient_mode="replay"` 加 `bdf_fixed_step_s` | 每段从原初态算到当前目标，可按固定步长连续对照验收。最终文件含全部时刻 |
| 原模型已有明确的步长设置 | `transient_mode="restart"` | 保留原有设置。未限制的自动首步可能随段长变化 |

`replay` 和 `bdf_steps_per_interval` 可以同时使用。两者都要求 `time_points_s`，仅用于以秒为单位、`tstepsbdf=free`、`tout=tlist` 的隐式 BDF 时间求解器。限步时，原模型的首步和最大步长须设为自动。省略限步参数的重放保留原模型的步长与变量设置。资源预检不启动求解器，实际设置在执行每个前缀时核对。恢复重放时省略 `bdf_steps_per_interval`，服务会沿用提交时的参数。修改限步值需要新建对照作业。

对短时压力敏感模型，先用相同的时间表和限步参数做单段连续对照。检查接缝两侧、接缝后的第一个输出时刻以及整条压降曲线。接缝两侧一致仍可能出现首帧偏差。参见[三维重启诊断与限步重放验证](evidence/comsol-20261225-pressure-restart/README.md)。

**自由 BDF 的前缀重放**。保留完整输出时间表，非末段临时使用 [StopCondition](https://doc.comsol.com/6.4/doc/com.comsol.help.comsol/comsol_api_solver.51.48.html)。COMSOL 在接受内部步后判断条件，服务等待上一个内部时刻跨过目标，以便段界的插值输出已写入。已有活动停止条件时拒绝添加。检查点的 `target_time_s` 是目标，`time_s` 为实际末帧，可能越过目标，`saved_frames` 为累计帧数。请勿拼接这些重叠前缀。若任务带预备研究，重算起点为最后一项研究的检查点，否则为原始 MPH。恢复时会核验起点的 SHA-256，必须保留它。末段不加停止条件，完整求解一遍。等长 N 段的计算量和累计存储粗略为单次连续计算的 (N+1)/2 倍，具体取决于内部步数和模型开销。该模式不复用跨进程 BDF 历史，也不保证有随机输入或外部状态的模型完全复现。

### 指定 BDF 相对容差

`submit_solve` 的 `bdf_relative_tolerance` 接受大于 0 且小于 1 的有限数值。省略时保留原模型的相对容差。显式设置时需提供 `solver_tag` 和 `time_points_s`，源模型使用隐式自由步长 BDF、指定时刻输出和秒作为时间单位。可以单独设置容差，也可以搭配自动限步或手动固定步长，适用于真实续算与前缀重放。

下面是[本机方管验证](evidence/comsol-20261227-bdf-rtol/README.md)的单段参数片段。提交时还需提供输入文件、新的输出路径和压差检查定义。可先用 `preflight_only=true` 预检，检查通过后再去掉该选项运行。

```json
{
  "solver_tag": "sol1",
  "solver_backend": "cpu",
  "time_points_s": [0, 0.001953125, 0.00390625, 0.005859375, 0.0078125, 0.009765625, 0.01171875],
  "checkpoint_every": 6,
  "bdf_steps_per_interval": 256,
  "bdf_initial_step_s": 0.00000390625,
  "bdf_relative_tolerance": 0.00001
}
```

求解器在每段运行前后核对 Time 节点的 `control` 和 `rtol`，使用上一段解时还会先检查其保存值。回读缺失、重复或与请求值不一致时，这一段不能登记为已完成。检查点和 `read_checkpoint_series` 返回显式指定的容差。恢复时 `resume_job` 继承原值。改变容差需要新建作业，分段基准和跨后端基准也必须匹配。

相对容差控制求解过程，压差的验收限值仍由 `quality_checks` 或时间步比较请求指定。若模型通过系数关联绝对容差，改变相对容差也可能改变有效绝对容差。请结合实际步进表和输出量判断精度，过严的容差可能导致频繁拒步。

### 指定分离迭代的容差系数

在瞬态 BDF 作业中，可通过 `submit_solve` 的 `bdf_segregated_tolerance_factor` 调整分离迭代的停止条件。该值对应 Segregated 节点的 `ntolfact`。根据 [COMSOL 的分离求解器说明](https://doc.comsol.com/6.4/doc/com.comsol.help.comsol/comsol_ref_solver.36.201.html)，迭代容差为时间求解器的相对容差乘以该系数。下例的乘积为 10⁻⁷。压差仍按 `quality_checks` 中的 Pa 限值验收。

以下是可合并到单段请求的参数。另需指定源模型和未占用的输出路径。先确认预检中 `preflight.ready` 为真，实际提交时去掉 `preflight_only`。

```json
{
  "solver_tag": "sol1",
  "solver_backend": "cpu",
  "solver_cores": 1,
  "time_points_s": [0, 0.001953125, 0.00390625, 0.005859375, 0.0078125, 0.009765625, 0.01171875],
  "checkpoint_every": 6,
  "bdf_fixed_step_s": 0.0000152587890625,
  "bdf_relative_tolerance": 0.00001,
  "bdf_segregated_tolerance_factor": 0.01,
  "model_check": "structure",
  "preflight_only": true
}
```

- 系数接受有限正数，包括大于 1 的数。省略或传入 `null` 时保留模型原值。可单独设置系数，也可同时指定 `bdf_relative_tolerance`。两者都适用于自动限步和固定步长。
- 时间求解器需要恰好一个活动的 Segregated 组，按容差终止（`segterm=tol`），且至少有一个活动的 SegregatedStep。活动的 FullyCoupled、固定迭代次数和混合终止方式均不支持该参数。结构预检只读，不切换求解器，也不改子步骤的 `subntolfact`。
- 对显式指定的容差，MCP 在每段求解前后读回设置，续算前还要检查已保存的种子。日志必须完整，容差标记必须唯一且数值一致。发布和恢复时复核已验收段及绑定的连续参考。缺失或不一致时停止发布。
- `resume_job` 继承原控制值。更改系数时需另建参考作业。参考绑定、结果比较和收敛性评估均要求组内使用相同设置。显式指定 1 与省略参数分开处理。

收紧系数可能改变连续解本身。先用同一后端做重复连续求解，通过 [assess_solver_repeatability](#检查重复求解的波动) 检查波动，再用同设置的参考解判断重启误差。参见[本机 CPU 与 cuDSS 验证](evidence/comsol-20261227-solver-reproducibility/README.md)。

### 指定分离步骤的雅可比更新策略

瞬态 BDF 的 `submit_solve` 可以指定 `bdf_segregated_jacobian_update`。它对应 COMSOL 的 `subjtech`，控制非线性迭代中何时重新计算雅可比矩阵。省略参数或传 `null` 时保留各步骤的模型设置。下表依据 COMSOL 6.4 的 [SegregatedStep](https://doc.comsol.com/6.4/doc/com.comsol.help.comsol/comsol_api_solver.51.43.html) 和 [FullyCoupled](https://doc.comsol.com/6.4/doc/com.comsol.help.comsol/comsol_api_solver.51.28.html) 说明。

| 参数值 | 重新计算雅可比矩阵的时机 |
|---|---|
| `minimal` | 尽量复用已有矩阵，每个时间步至多更新一次 |
| `once` | 每个时间步更新一次 |
| `onfirst` | 每次求解该分离步骤时，在第一次子迭代更新 |
| `onevery` | 每次牛顿迭代都更新 |

下面的参数可合并到[瞬态求解请求](#指定分离迭代的容差系数)。先预检源模型，实际求解时去掉 `preflight_only`。可以单独指定更新策略，也可同时设置时间相对容差和分离迭代容差系数。

```json
{
  "bdf_segregated_jacobian_update": "once",
  "model_check": "structure",
  "preflight_only": true
}
```

1. 时间求解器需使用隐式 BDF，只有一个活动的 Segregated 组和至少一个活动的 SegregatedStep，且无活动的 FullyCoupled。所有活动分离步骤都要支持所选值并使用固定阻尼或回溯法（`subdtech=const` 或 `bcktrack`）。MCP 不会自动改变阻尼方式。
2. 提交后每个瞬态段都对**全部活动分离步骤**设置并核对同一策略。续算前先核对已保存的种子，防止覆盖时掩盖设置漂移。求解后逐步读回，完整日志中须有唯一的 `HYDRO_BDF_SUBJTECH` 记录。检查点、时序页、恢复预检和参考凭据会带回该值。
3. `resume_job` 继承原策略。修改策略时新建作业和匹配的连续参考。显式设置与省略分开处理。更新频率可能影响连续解和运行成本，不能保证提高精度。仍须按原压差限值验收，参见[本机三维方管对照](evidence/comsol-20261227-jacobian/README.md)。

### 在不同计算时长下保持同一基准首步

设最短输出间隔为 Δt，时间表跨度为 T，`bdf_steps_per_interval` 为 N。常规步长上限 H = Δt/N，默认基准首步为 min(T/1000, H)。例如输出表为 [0, 0.01, 0.02, 0.03, 0.04] s、N = 200 时，初始请求值是 4×10⁻⁵ s，上限是 5×10⁻⁵ s。仅延长终止时间也可能改变首步。

为隔离这个影响，可在 `submit_solve` 中同时给出 `bdf_steps_per_interval` 和 `bdf_initial_step_s`。后者以秒为单位，必须为有限正数、不超过 H，且在积分器每次起步时都能推进时间。真实续算逐个检查段首，重放始终检查原始起点。手动固定步长不能混用。原模型的 BDF 首步和最大步长需要保持自动。

**首步恰好取上限时，请直接使用预检返回的 `max_step_s` 原值。** 先省略 `bdf_initial_step_s` 做预检，再将返回值原样传入。十进制时间点相减时可能发生浮点舍入。上例的实际 H 为 `4.9999999999999996e-05` s，手动填写 `5e-05` 会略高于上限，触发 `INVALID_PARAMETER`。

预检、回执和检查点以 `initial_step_s` 表示基准请求值，显式设置时另有 `bdf_initial_step_s`。该值适用于首段和后续各段。某个候选的 `restart_initial_step_s` 只覆盖该次续算。COMSOL 可按误差控制缩小首步，完整日志可用时，显式设置基准的检查点还给出 `first_accepted_step_s`，该数值有日志舍入误差。`resume_job` 保留已指定的基准首步，收紧上限时若新 H 小于该值，预检和提交都会拒绝修改。

用相同的输入、时间表、后端、N 和基准请求值做单段连续对照，将 `checkpoint_every` 设为不小于输出区间数。绑定 `reference_job_id` 时检查实际采用的基准设置，允许默认计算值与显式设置值相同。不同终止时间的作业不能直接互绑。改变采样密度时，应核对实际 H 是否仍然相同。

限步自动 BDF 的 `replay` 可用 `max_abs_error` 和 `max_first_new_error` 验收。未限步的重放不接受连续参考。重放前缀可能多保存一帧或多帧，首个新帧基于上一个计划目标定位。例如目标为第 3 帧，即使上次已提前保存第 4 帧，下次仍在第 4 帧检查首个新帧偏差。重放不使用续算初值，不设置 `max_seam_gap`。参见[本机首步与多帧重放对照](evidence/comsol-20261227-bdf-horizon/README.md)。

下列 `submit_solve` 参数片段适用于该方管试验。另需提供 `source_model`、新的 `output_model` 和实际的 `reference_job_id`。先用同一输入和后端求连续解，设 `transient_mode="restart"`、`checkpoint_every=6`，省略参考作业 ID 和两项误差限值，保留压差指标。连续作业成功后，在重放请求中填入它的作业 ID。两个请求都先用 `preflight_only=true` 检查 `preflight.ready`，就绪后再提交。此例的误差限值用于比较同设置重放与连续解。

```json
{
  "solver_tag": "sol1",
  "solver_backend": "cudss",
  "time_points_s": [0, 0.001953125, 0.00390625, 0.005859375, 0.0078125, 0.009765625, 0.01171875],
  "bdf_steps_per_interval": 4,
  "bdf_initial_step_s": 0.00000390625,
  "transient_mode": "replay",
  "checkpoint_every": 2,
  "quality_checks": [
    {
      "name": "pressure_drop",
      "method": "AvSurface",
      "expression": "p",
      "unit": "Pa",
      "component": "duct",
      "selection": "upstream",
      "reference_selection": "downstream",
      "min": -0.01,
      "max": 0.35,
      "max_abs_error": 1e-10,
      "max_first_new_error": 1e-10
    }
  ]
}
```

### 固定内部步长与验收

对已检查的隐式 BDF 求解器，在 `submit_solve` 中提供 `solver_tag`、`time_points_s`、`bdf_fixed_step_s`。例如 `time_points_s=[k/512 for k in range(17)]`、`checkpoint_every=6`、`bdf_fixed_step_s=1/4096` 对应 48、48、32 个内部步。先以 `preflight_only=true` 查看 `expected_steps` 和 `max_steps_with_retries`。两者分别统计每段只运行一次的步数和尝试全部候选的步数上限。恢复预览只统计未完成的段。所有输出时刻必须落在以起点为基准的整数步上。步长只接受有限正数，不能与自动限步或断点局部细化混用。恢复沿用原步长，改步长要新建作业和匹配的连续对照。

源求解器须使用秒、指定输出表、自由 BDF 和自动首步及最大步长。服务按 [COMSOL 6.4 Time API](https://doc.comsol.com/6.4/doc/com.comsol.help.comsol/comsol_api_solver.51.51.html) 设置 `tstepsbdf=manual` 和 `timestepbdf=Δt`。可选参数 `bdf_fixed_order` 仅用于 `bdf_fixed_step_s`，接受整数 1 或 2。

| 提交选项 | 控制与核验 | 保存的计数 |
| --- | --- | --- |
| 省略或指定 2 | 设 `bdforder=2`、`initialstepfractionbdf-2=1`，至多允许两步一阶启动，升阶后禁止降阶 | `bdf1_startup_steps + bdf2_steps = logged_steps` |
| 指定 1 | 设 `bdforder=1`，全程使用后向欧拉法，任何一步升阶即拒收 | `bdf1_steps = logged_steps`，`bdf1_startup_steps` 和 `bdf2_steps` 均为零 |

例如，在[自动加密示例](#自动加密断点后的输出)的 `shared` 中加入 `bdf_fixed_order=1`，先单独运行一阶连续作业，再以其 ID 验收一阶续算。使用一阶可检查去掉启动升阶后还有多少偏差，时间离散误差也会改变。需要二阶精度时，仍须用二阶连续解验收相同阶数的分段作业。全程一阶的 `fixed_step_sampling.unsaved_order1_steps` 统计断点后未保存的内部步数，`unsaved_bdf1_steps` 只计二阶方案漏存的启动步。

显式指定阶数时，工作进程求解后将阶数回读值写入日志。即使短段只走一两步，也能区分全程一阶和二阶启动。恢复沿用原配置。绑定连续参考、比较重复性、比较 CPU 与 cuDSS、评估网格和时间步收敛均须使用相同的固定阶数。旧版未指定阶数的手动作业沿用二阶规则。

服务回读设置和输出时间表，从完整作业日志核对步号、时间、步长、阶数、失败计数及总步数。重新绑定固定步长连续对照时，会再次检查其原始步进表。日志缺失、不支持的表头、缩步或额外内部步都会阻止登记该段。检查点返回 `fixed_step_verified`、`logged_steps`、`logged_min_step_s` 和 `logged_max_step_s`。日志按五位有效数字核验，读数精度低于配置值。模型如启用一致性初始化，还需独立检查可能的微小时刻偏移。

`restart` 从末帧开始，会丢失上一段的多步历史。建议对同网格同固定步长的连续解启用 `max_first_new_error` 和 `max_abs_error`。`model_check="physics"` 对即将重启的层流模型检查动态子网格时间尺度。`dynamic_subgrid_restart_risk/组件/物理场` 提醒用户检查重启后的压力，服务会保留原稳定化设置。关闭该项会改变离散结果，如需试验，请使用副本并另跑匹配的连续对照，重新评估时间步和网格收敛。

固定步长 `replay` 从同一起点重算每个前缀，在目标时刻结束，不添加停止条件。上例三个前缀分别需要 48、96 和 128 步，预检的 `expected_steps=272` 包括重复工作。可指定同输入、同时间网格、同固定步长的连续 `reference_job_id` 并设置压力误差上限。重放没有共享的续算初值，不能设置 `max_seam_gap`。用最后一个前缀读取完整时序。参见[原始断点对照](evidence/comsol-20261225-fixed-bdf/README.md)和[固定重放与稳定化试验](evidence/comsol-20261226-fixed-restart/README.md)。

### 从末帧续算时短暂缩小步长

对接缝后首帧压力敏感的模型，可在 `submit_solve` 或 `resume_job` 中显式传入 `bdf_restart_refinement=F`。F 为至少 2 的整数。作业须有 `bdf_steps_per_interval` 上限且仍有至少一个从检查点开始的 `restart` 段。单段、`replay`、稳态和仅发布结果的作业不接受此选项。

设 H 为 `max_step_s`，t₀ 为该段起点。服务选取上一段末帧，在设置时间表后回读初值来源、解标签和末帧选择。输出时刻和首步请求保持不变。[COMSOL Time 求解器的最大步长表达式](https://doc.comsol.com/6.4/doc/com.comsol.help.comsol/comsol_api_solver.51.51.html)在 t < t₀ + W 时将最大步长设为 H/F，随后恢复 H。COMSOL 仍会根据误差控制选择实际步长。首段和预备研究不变。此设置用局部积分重新建立多步历史，没有恢复上一个进程的内部 BDF 状态。

默认细化时长 W 等于 H。若希望在收紧 H 时保持相同的物理时长，可通过 `bdf_restart_window_s` 指定 W，单位为秒。该参数需要有效的细化倍数，W 至少为 H/F，且不能超过任一待续算段的第一个输出间隔。预检会校验所有待续算段。已设置 W 的作业在恢复时省略该参数会沿用原时长，已完成的检查点不会随新设置改变。

例如，使用 17 个输出时刻 k/512 s，`checkpoint_every=8`，`bdf_steps_per_interval=4`。如作业停在第一段完成后，可先调用 `resume_job(job_id=原作业ID, bdf_restart_refinement=32, preflight_only=True)`，检查 `preflight.ready`、`recovery.next_stage` 和输入摘要后再以相同参数去掉预览标记恢复。第二段最初 488.28125 μs 的上限为 15.2587890625 μs，后续恢复为 488.28125 μs。

恢复时省略细化倍数会保留原值。检查点中的 `bdf_restart_refinement`、`restart_max_step_s` 和 `restart_until_s` 分别给出细化倍数、局部上限（秒）和切换时刻（绝对秒）。显式时长记录为 `bdf_restart_window_s`。该选项会增加步数，建议先核对多处接缝和完整序列。参见[真实取消和续算](evidence/comsol-20261225-bdf-history/README.md)及[固定细化时长对照](evidence/comsol-20261225-bdf-window/README.md)。

### 固定步长下调整断点初始化

对固定步长的真实续算，`bdf_restart_candidates` 中的每个候选可指定一个正数。用 `restart_variables_timestep_s` 直接指定秒数，或用 `restart_variables_interval_factor` 指定相对于断点后首个原始输出间隔的倍数。MCP 暂时设置 Variables 中的初始 `timestep`，求解后恢复原初始化方式。积分器仍按提交的固定步长和阶数执行。首段从原始输入起算，不使用这些候选。若首段已经超差，应先排查连续基准和初值。

例如，下面的请求预览一个已有首段检查点的固定步长作业。原作业要先绑定相同输入和固定步长的连续参考解，并对目标指标设置 `max_abs_error` 和 `max_first_new_error`。

```json
{
  "job_id": "<固定步长作业 ID>",
  "preflight_only": true,
  "bdf_restart_candidates": [
    {"restart_variables_timestep_s": 0.00390625},
    {"restart_variables_timestep_s": 0.001953125}
  ]
}
```

用 `resume_job` 预览，核对 `recovery.input_sha256`、`next_restart.candidates` 和 `bdf_fixed_step_s` 后，移除 `preflight_only` 提交。新作业可直接把相同的候选列表传给 `submit_solve`。固定步长候选不支持 `refinement`、`window_s`、`restart_initial_step_s`、`first_interval_factor`、`second_interval_factor` 或重放。

每次试算均核对 Variables 回读值与完整步进表。只有新帧的参考误差超限才可从同一检查点继续试下一个候选。核对 `restart_trials` 中的输入摘要、步数、`fixed_step_verified` 和带符号偏差。恢复时重新验证已保存的步进表。使用 `read_checkpoint_series` 可同时读取选中的初始化时间尺度、固定步长和已接受步数。这项控制不能恢复原进程中的 BDF 历史。参见[方管三段固定步长实测](evidence/comsol-20261227-fixed-seed/README.md)。

### 多处断点的自适应细化

两段或更多段重启可传入 `bdf_restart_candidates`，由服务按列表顺序为每个未完成断点独立试算。候选数为 1–6。该模式需要连续对照、`max_abs_error`、`max_first_new_error` 和至少一个待续算的 restart 段，不能与顶层的 `bdf_restart_refinement` 或 `bdf_restart_window_s` 混用。下文的自适应限步选项要求 `bdf_steps_per_interval`。固定步长下仅可[调整断点初始化](#固定步长下调整断点初始化)。

每个候选可只设 Variables 初始化时间尺度，也可以同时指定 `refinement` 和 `window_s` 以做局部限步。限步候选还可以指定 `restart_initial_step_s`、`first_interval_factor`、`second_interval_factor`。细化倍数为至少 2 的整数，后两个区间因子满足 1 < factor ≤ refinement。

区间因子只收紧对应输出间隔的最大步长。首个间隔默认保持 H，设置 `first_interval_factor=f` 后为 H/f。第二个间隔默认保持 H，设置 `second_interval_factor=f` 后为 H/f。初始重启窗口仍使用 H/F，随后恢复为 H 或这些区间因子的上限。短末段只有一个新输出时，等效候选会合并并保持原顺序。

`restart_initial_step_s` 单独指定该候选请求的 BDF 首步，单位为秒。必须为有限正数，不超过 H/F，且加到每个待续算断点时刻后都能推进时间。省略时使用作业的基准 `initial_step_s`。连续对照、首段和其余候选保持原设置。预检可从 `next_restart.candidates` 查看展开后的上限和指定的首步。实际接受的首步可能更小。

以下是本机三维方管试验在 `submit_solve` 中使用的候选片段，H 为 1/2048 s。恢复时也可把该列表传给 `resume_job`。请先为目标模型和输出网格生成同一后端的连续对照，再设定验收限值。

```json
{
  "bdf_restart_candidates": [
    {"refinement": 2, "window_s": 0.00048828125},
    {"refinement": 4, "window_s": 0.00048828125},
    {"refinement": 4, "window_s": 0.00048828125, "restart_initial_step_s": 0.000003814697265625}
  ]
}
```

在 `restart_trials` 或 `failed_restart_trials` 中，`restart_initial_step_s` 只出现在显式指定首步的候选上。步表完整时，`first_accepted_step_s` 记录日志中的实际接受值。检查点保留基准 `initial_step_s` 和选中候选的设置。默认每段执行到第一个通过的候选就停止试算。参见[按断点选择首步的本机验证](evidence/comsol-20261227-bdf-startup/README.md)。

每个候选从同一个已验收检查点启动，失败 MPH 不登记为检查点，也不会成为下一段的输入。只有失败原因全部属于新帧的 `max_first_new_error` 或 `max_abs_error` 时才会继续下一候选。接缝不连续、守恒量失败、非有限值、输入摘要变化、求解器异常、取消和 MCP 版本变化都会立即停止。检查点的 `restart_trials` 保存每次试算的参数、输入摘要、内部步数、峰值内存和误差，验收摘要同时绑定最终选中的参数。

该策略是局部误差控制，不恢复 COMSOL 进程中已经丢失的原生 BDF 历史，也不能替代连续解或网格收敛性验证。不同断点可能需要不同候选，建议先用轻量模型校准，再在目标模型上保留连续对照。

本地三段算例的收敛性记录见 [自适应恢复与收敛性验证](evidence/comsol-20261225-adaptive-restart/README.md)。时间步细化在固定 864 单元网格上比较 F=16、32、64。网格验证使用 MCP Java API 生成不同规模的自由四面体网格。若相邻网格差值尚未稳定下降，应继续细化或改用目标量的空间误差估计，不应把一次短算例当作网格独立性证明。
日志包含完整内部步表时，限步续算检查点的 `bdf_restart_diagnostics` 给出首个接受步长 `first_accepted_step_s`、首次达到二阶或更高阶的步号 `first_order_ge_2_step`（从 1 开始，未达到时省略）、最高阶数 `max_order`、累计时间步失败次数 `time_step_failures` 及累计非线性失败次数 `nonlinear_failures`。日志中的步长经过舍入。诊断缺失时不能推定失败次数为零。即使迅速升阶且没有失败，仍需与同设置连续解比较第一张新输出帧。

[长日志和三维方管对照](evidence/comsol-20261227-bdf-log/README.md)给出了 8,192 步的合成日志测试，以及 CPU、cuDSS 各两段的实际步数、压差和续算误差。

### 独立设置续算的初始化时间尺度

已分别校准每处断点时，可以把所有待续段的倍数写进同一候选。下例用于 [k = 2 和 4 的三段对照](evidence/comsol-20261227-restart-accuracy/README.md)，输出间隔为 1/512 s。需配合真实续算、连续参考和质量验收参数使用。

```json
{
  "checkpoint_times_s": [0.00390625, 0.0078125],
  "bdf_restart_candidates": [
    {"restart_variables_interval_factors": [0.7875, 2.125]}
  ]
}
```

数组顺序对应尚未完成的各处重启，排除初始段。每个正有限数乘以该断点后的首个原始输出间隔，得到 Variables 初始化的秒数。自动加密采用插入采样时刻之前的间隔。它不会改变 BDF 积分步长。一个候选只能选用秒数、单个倍数或倍数数组中的一项。多个候选在每处断点换算后都须互不重复。

调用 `resume_job` 时省略候选可沿用原计划。若只剩最后一段并希望替换候选，上例数组改为 `[2.125]`。这些倍数仅针对实测算例。移动断点或更换网格、后端后应[复核各段误差](#按连续参考核验断点误差)。

对不等间隔输出，可用 `restart_variables_interval_factor` 按每个断点的局部时间间隔给出候选。例如，传入以下片段会让每个断点先试 1.25 倍，再按验收结果决定是否试 2 倍。

```json
{
  "bdf_restart_candidates": [
    {"restart_variables_interval_factor": 1.25},
    {"restart_variables_interval_factor": 2}
  ],
  "preflight_only": true
}
```

计算式为 `倍数 × (首个新增输出时刻 − 当前断点时刻)`。假设两个断点到各自首个新增输出的间隔分别为 2 ms 和 3 ms，则第一个候选在两处对应 2.5 ms 和 3.75 ms。倍数及换算后的秒数都必须为有限正数。单个候选中倍数与秒数互斥。任一断点出现换算后重复的初始化候选会使预检失败。用 `next_restart.candidates` 检查换算后的秒数，执行时以 `restart_trials` 和 `read_checkpoint_series` 中的 `restart_variables_timestep_s` 为准。恢复时只更新尚未完成的段。

每个断点都从候选列表开头独立试算，默认通过全部指标即停止。某个候选可减小首个新增时刻的误差，却增大末帧误差，并影响下一个断点。参见[本机单核三段验证](evidence/comsol-20261227-restart-search/README.md)。需要在多个合格候选间选择时，可[同时优化首帧和全段偏差](#同时优化首帧和全段偏差)。

如果共享帧连续，下一帧的压差却超限，尤其在物理预检出现 `dynamic_subgrid_restart_risk` 时，可用连续解检验 `restart_variables_timestep_s`。它设置 Variables 节点初始化使用的 `timestep` 常量，单位为秒，必须为有限正数。这个常量可以大于 BDF 最大步长。它不改变时间求解器的首步请求、步长上限、输出时间表或物理场稳定化设置。省略时保持原行为。

下例用于[本机三维方管](evidence/comsol-20261227-bdf-seed/README.md)，输出间隔为 1/512 s，每两段输出间隔保存一个检查点，选择一个分段的时长 1/256 s 作为试验值。该值不适合直接作为其他模型的默认值。

```json
{
  "bdf_restart_candidates": [
    {"restart_variables_timestep_s": 0.00390625}
  ],
  "preflight_only": true
}
```

在满足上述连续对照条件的 `submit_solve` 参数中合并此片段。对已有失败作业，也可提供原 `job_id` 后传给 `resume_job`，仅替换尚未完成的断点候选。核对 `preflight.ready`、`next_restart.candidates`，恢复时还要比对 `recovery.input_sha256` 与上一检查点的摘要。正式提交时移除预览标记。

结构或物理预检会检查 Variables 节点是否支持手动设置。试算期间，服务将 `initparametersmethod` 切到 `manual`，在运行前后核对段首时间、初始化常量和 BDF 步长设置，随后恢复该候选覆盖前的参数及控制模式。使用 `list_checkpoints` 检查获选值和各次 `restart_trials`，或用 `read_checkpoint_series` 核对获选值和逐帧偏差。时间步收敛对照要求对应断点采用相同的初始化设置。

对手动配置的 [Variables 常量](https://doc.comsol.com/6.4/doc/com.comsol.help.comsol/comsol_api_solver.51.57.html)，MCP 按名称更新 `t` 和 `timestep`，保留其他常量的名称、值和次序。名称重复、空白或与值列表长度不符时停止求解。试算后先在手动模式核对该段的基础常量，再恢复原模式。原模式为自动时，COMSOL 可以按时间表重新生成带单位的常量列表。

### 从检查点的场变量估算初始化时间尺度

当首个新增帧的压力偏差较大时，可用 `estimate_restart_timescale` 从前一段的末帧取得一个初始化候选。以下请求选择已登记的第 1 份检查点，使用三维速度的三个分量。

```json
{
  "job_id": "<作业 ID>",
  "checkpoint_index": 1,
  "field_names": ["duct.u", "duct.v", "duct.w"],
  "timeout_sec": 120
}
```

此工具会启动本机 COMSOL 只读打开 MPH，可能占用许可证和内存。它核对已登记的模型和日志，读取 `restart` 模式下的实数解及其时间导数，不调用求解器，也不会修改作业或生成新模型。检查点序号从 1 开始，必须来自 `list_checkpoints`。求解失败后仍可读取先前已通过验收的段。

- `field_names` 为同一组件下 1 至 3 个不同的完整自由度名称，使用模型实际的 ASCII 标识符。只选同一物理量、同单位的分量。工具按名称查找自由度，不推断量纲。不要混合速度、压力和稳定化辅助变量。
- `value_l2` 和 `derivative_l2` 是选中自由度的欧氏范数。两者之比 `norm_ratio_s` 的单位为秒。这里每个自由度权重相同，网格密集区域的影响会更大。`alignment` 是场向量与导数向量的方向余弦，接近 0 时应特别检查所选场是否适合描述当前变化。任一范数为零时，`alignment` 按约定返回 0，`norm_ratio_s` 和 `candidate` 均为 `null`。
- `candidate` 非空时，直接把该对象放入当前断点的 `bdf_restart_candidates` 列表。它给出 `restart_variables_timestep_s`，仅改变 Variables 初始化，固定的 BDF 积分步长保持原值。若不同断点使用不同候选，按下节的 `by_restart` 组织。先以 `preflight_only=true` 预检。
- 显式替换候选会启动本段的新搜索，不要同时指定 `continue_restart_trials` 或 `extend_restart_search`。使用原连续对照和原质量限值验收。范数比仅提供试算起点，无法保证压力达标或延续积分器历史。参见[本机断点与连续参考对照](evidence/comsol-20261227-restart-timescale/README.md)。

### 为各断点单独设置试算方案

两处断点所需的试算次数不同时，用 `by_restart` 分别给出各段的候选和搜索策略。它是 `bdf_restart_candidates` 中唯一的条目。每个内层列表对应一次尚未完成的真实重启，按时间先后排列，不包含初始段。以下请求片段适用于[三段固定步长试验](evidence/comsol-20261227-restart-interpolation/README.md)，需补充源模型、新的输出路径、求解器、时间表、连续参考和质量检查。

```json
{
  "checkpoint_times_s": [0.00390625, 0.009765625],
  "bdf_restart_candidates": [
    {
      "by_restart": [
        [{"restart_variables_interval_factor": 0.7875}],
        [
          {"restart_variables_interval_factor": 2.125},
          {"restart_variables_interval_factor": 4.25},
          {"interpolate_first_new_error": "pressure_drop", "max_trials": 4}
        ]
      ]
    }
  ],
  "preflight_only": true
}
```

在输出时刻 k/512 s（k = 0 至 6）、固定步长 1/65,536 s 下，此例各段分别推进 256、384 和 128 步。首次重启只试 1 次，末次重启最多试 6 次。预检返回 `expected_steps=768` 和 `max_steps_with_retries=1408`，后者为 256 + 384 + 128 × 6。`next_restart` 描述下一处重启，后面的列表也会在入队前验证。

- 每一组都可按原有规则给出候选及最多一种搜索策略。组内使用单数 `restart_variables_interval_factor` 或秒数。禁止嵌套 `by_restart` 或在组内使用 `restart_variables_interval_factors`。自动限步模式也可在一组使用局部细化，在另一组单独校准 Variables。
- `resume_job` 默认从未完成段的第一个候选开始，已验收的段不会重算。显式替换时只提供剩余组。若上例已通过第二段，恢复时只保留最后的内层列表。若要沿用本段的拒收测量，请按[候选搜索恢复说明](#从中断的候选搜索继续)预检。

### 在变号区间内插值试算

末项 `interpolate_first_new_error` 用实测的首个新增时刻偏差，在相邻异号候选之间估计下一次 Variables 初始化尺度。也可像下文的二分设置一样直接放在普通候选列表末尾。固定步长和有上限的自动步长均支持。要求同一指标的 `max_first_new_error` 和 `max_abs_error` 均为正。前面须有至少两个互不重复的纯 Variables 候选，`max_trials` 为 1 至 4 次额外试算，每处重启总计最多 6 次。

1. 按初始化秒数从小到大排列当前断点的实测候选，包括显式复用的历史测量。对每个候选计算首帧绝对误差与全段最大绝对误差各自占限值的比例，取较大者作为分数。
2. 只考虑相邻且首帧偏差严格异号的区间。优先选择两端较高分数最小的区间，再比较较低分数、区间宽度和位置。没有可用区间时停止。
3. 设端点偏差为 a 和 b。从左端起取区间宽度的 `|a| / (|a| + |b|)`。比例小于 1/8 或大于 7/8 时改取中点。若浮点取整后仍没有严格位于区间内的数值，则跳过该区间。
4. 用同一检查点重新求解，按原限值验收所有指标。全部达标即停止。若仍有允许重试的新帧超差且还有预算，重新排序并选取区间。插值只用于提出候选，所有发布的压力读数均来自求解器。多次变号或不连续时，区间缩小也可能无法达标。

### 用首个新时刻的有符号误差做二分试算

对同一断点的两个初始化时间尺度，如果首个新增时刻的压差偏差一正一负，可以在两者之间继续试算。先在 `quality_checks` 中为同一指标设置 `max_abs_error` 和 `max_first_new_error`，并提供匹配的连续参考作业。下面的请求片段可用于 `submit_solve`，也适用于向 `resume_job` 提交新的候选列表。

```json
{
  "bdf_restart_candidates": [
    {"restart_variables_interval_factor": 2},
    {"restart_variables_interval_factor": 2.25},
    {"bisect_first_new_error": "pressure_drop", "max_trials": 2}
  ],
  "preflight_only": true
}
```

- 将二分设置放在列表末尾。前面提供至少两个不同的 Variables 初始化尺度，可分别用秒或局部间隔倍数表示。不要在同一列表中更改积分器的首步、细化窗口或步长上限。固定步长和自动限步都支持这一策略。
- 末项 `max_trials` 只计算额外的二分次数。每个断点的全部试算合计最多 6 次。例中 `next_restart.max_trials` 为 4，`next_restart.restart_bisection.max_trials` 为 2。固定步长的 `max_steps_with_retries` 已计入二分预算。
- MCP 先按列表顺序试算，全部条件满足就停止。仍未通过时，按秒数排列同一断点的读数，包括显式复用的历史测量，从有符号误差相反的相邻尺度中取最窄区间。宽度相同时选左端点更小的区间。下一次使用两个尺度的算术中点，仍从同一已验收检查点求解。不插值压力，不修改连续参考。
- 首个新增时刻的误差为零、没有变号区间、无法表示新的中点或达到预算时停止二分。接缝或物理量范围超限时也不会再试。即使目标指标达到限值，仍须通过所有其他验收条件。若未通过，作业会保留已验收段并返回失败。
- 通过 `restart_trials` 核对实际初始化秒数、首帧有符号误差和全段最大差。恢复时默认重新执行原列表，显式复用时从下一候选继续。提供新列表会替换所有未完成段的策略。每个断点分别判断变号，不跨段复用误差。变号并不保证单调收敛，需核对整段和后续断点。

### 同时优化首帧和全段偏差

若第一个达标的候选仍有明显末帧偏差，可让 MCP 比较所有指定候选，并额外试算若干中点。在 `submit_solve` 或 `resume_job` 中合并以下片段，先检查预览。需要同一后端的连续参考，并为选优指标同时设置严格为正的 `max_first_new_error` 和 `max_abs_error`。固定步长和自动限步均可使用。

```json
{
  "bdf_restart_candidates": [
    {"restart_variables_interval_factor": 1},
    {"restart_variables_interval_factor": 0.8125},
    {"restart_variables_interval_factor": 2},
    {"restart_variables_interval_factor": 2.25},
    {"minimize_restart_error": "pressure_drop", "max_trials": 1}
  ],
  "preflight_only": true
}
```

- 前面给出 2 至 6 个不同的 Variables 初始化尺度。末项 `max_trials` 是额外试算次数，允许 0 至 4，合计最多 6 次。设为 0 时只比较明确给定的候选。此策略与 `bisect_first_new_error` 互斥。示例的 `next_restart.restart_minimization.max_trials` 是 1，`next_restart.max_trials` 是 5。固定步长还应核对 `max_steps_with_retries`。
- 对每次实测，分别计算首个新时刻绝对偏差与首帧限值之比、整段最大绝对偏差与全段限值之比。取两个比值中较大的一个作为分数。**只在满足所有验收条件的候选中选分数最小者。** 分数相同时依次优先选择全段偏差更小、首帧绝对偏差更小、试算顺序更早者。其他指标同样参与验收。
- 若有额外预算，按初始化秒数排列当前断点的实测点，包括显式复用的历史测量。标记每个点限制更强的一项，全段比值更大时标记为全段，否则按首帧正负号区分。两比值都为零时归入全段。优先细分相邻标记不同的区间，这也覆盖首帧同号但分别受不同限值约束的情形。依次比较两端较高分、较低分、区间宽度和左端点，均取较小者。每次从同一检查点用中点尺度实际求解，直至预算用完或没有可表示的新中点。
- 比较期间，`pending_restart_trials` 是未完成段的试算回执。第一份达标的解仍可能被后面的解取代。仅新帧参考偏差超限可继续比较。接缝超限、物理量越界、求解失败、取消或证据变化会终止该段，即使先前已有达标候选，也不会发布半轮结果。恢复时从最后一份已验收的检查点重新比较。
- 成功后，`list_checkpoints` 中的 `restart_trials` 保留完整试算顺序。**从 1 开始的 `accepted_trial` 标明获选候选**，不能以列表末项代替。通过 `read_checkpoint_series` 可核对相同序号、获选秒数和逐帧偏差。每次求解可能临时同时保留先前最优模型和正在求解的模型，磁盘预检在每轮启动前重新执行。

选优范围是当前断点的实测候选。更小的单段偏差不保证后续各段都改善。有关适用范围和实测对照，见[本机三段联合选优记录](evidence/comsol-20261227-restart-minimization/README.md)。

### 检查重启接缝

每个瞬态检查点都要回读实际保存的时间表。逐帧检查有限值、严格递增及与请求值的偏差，容差最多为相邻最短帧间隔的四分之一，段界同时考虑左右两侧。重启复制前也校验上一段的时间表。缺失、重复或不匹配的回读不会登记为可恢复的检查点。`start_time_s`、`time_s`、`saved_frames` 来自回读，`target_time_s` 为请求的段末时刻。

新检查点用 `start_time_s` 和 `time_s` 标明起止时刻。重启前会核对前段实际保存的末时刻和本段起点。默认 `skip_repeated_bdf_init=true`，首段沿用模型初始化。后段从检查点取末解，若时间积分方法为 BDF 且 `consistent=bweuler`，将其设为 `off` 并回读，避免在同一时刻再次用后向欧拉步重算压力。求解后确认关闭的后续段记录 `bdf_restart_consistent="off"`。输出模型保留该设置。其他时间积分方法、显式 `consistent=on` 和稳态任务不受此选项影响。

若模型在段界有载荷突变、离散事件或需要重新满足代数约束，在提交时指定 `skip_repeated_bdf_init=false` 以沿用模型设置。该选项随任务计划保存。参见 COMSOL 的 [Time 求解器参数](https://doc.comsol.com/6.4/doc/com.comsol.help.comsol/comsol_api_solver.51.51.html) 与 [事件后的一致性初始化](https://doc.comsol.com/6.4/doc/com.comsol.help.comsol/comsol_ref_equationbased.32.103.html)。

多段任务返回 `solver_warning`。分段会重建积分历史，[自动初始步长](https://doc.comsol.com/6.4/doc/com.comsol.help.comsol/comsol_ref_solver.36.139.html)也可能随时段长度变化，影响首段压力。服务不会统一强制步长或修改入口条件。拼接训练数据前，先核对两份接缝帧的速度、压力和守恒量，再将后续时刻与连续解比较。需要保留完整积分历史时，只传 `solver_tag`，不传 `time_points_s`，由原求解器一次完成整段计算。

### 比较接缝两侧的自由度

当接缝处的压差连续、下一帧的偏差却很大时，可在 `submit_solve` 中加入以下参数。这里的名称来自三维方管算例，其他模型应使用自身的完整自由度名称。

```json
{
  "transient_mode": "restart",
  "restart_probe_fields": ["duct.p", "duct.u", "duct.v", "duct.w", "duct.spf.dt2Inv_u"]
}
```

- 至少要有一段从前一检查点启动。传入 1 至 8 个互异的 ASCII 限定名，每个最长 128 字符。稳态、单段和 `replay` 不支持。首次提交时确定字段，恢复作业时沿用。预检能确认参数与计划，字段是否存在要在求解时核对。
- 每次续算后，服务在同一 JVM 读取种子解末帧和新段首帧的解向量及其时间导数。只接受同一时刻、相同自由度映射的实数数据。字段缺失、映射不一致或诊断记录无效都会阻止该段发布。诊断默认关闭，启用后额外占用的内存随完整解向量长度增长。
- `restart_field_diagnostics.fields` 按名称分组。`dofs` 为该场的自由度数，`value` 和 `derivative` 各记录种子与首帧的最大绝对值、最大绝对跳变、未加权均方根跳变和变化数。`changed` 统计所有非零差值，含浮点舍入差。字段沿用解向量的单位，不能跨物理量直接比较数值大小。
- 用 `list_checkpoints` 查询已验收段及其 `restart_trials`。如果记录了指标，`read_checkpoint_series` 的每一页都会返回该段获选的诊断。首段没有接缝。质量拒收时用 `get_job_status` 查看候选列表 `failed_restart_trials`，未设候选列表时查看 `failed_quality.restart_field_diagnostics`。失败段不会生成可用于续算的检查点。

诊断只读取共享时刻的场量，无法还原 BDF 多步历史。仍须用同一模型、同一步长的连续参考核验新增帧。参见[本机三段试验及独立对照](evidence/comsol-20261227-restart-fields/README.md)。

### 按接缝场量拒收

在 `submit_solve` 中设置 `restart_field_limits`，可以只凭场量决定是否拒收，也可与压差等 `quality_checks` 同时使用。下例取自本机三维方管对照，数值只适用于本次检查。

```json
{
  "transient_mode": "restart",
  "restart_field_limits": {
    "duct.p": {
      "value": {"max_abs_jump": 1e-9},
      "derivative": {"rms_jump": 1e-8}
    },
    "duct.u": {"value": {"rms_jump": 1e-10}}
  }
}
```

- 省略 `restart_probe_fields` 时，MCP 会测量所有设限字段。显式列出探针时，列表须包含全部设限字段。未设限字段仍报告统计值。仅设探针时不会因跳变量大而拒收。
- 每个字段可指定场值 `value`、时间导数 `derivative` 或两者。每类至少指定一种限值，可选择最大绝对跳变 `max_abs_jump`、未加权均方根跳变 `rms_jump`、仅检查种子零值位置的 `max_abs_jump_from_zero`。只接受有限非负数，等于限值时通过。零表示不允许任何数值差异，可能连舍入误差也拒收。应结合各场自身的单位、数值精度和参考解选择限值。
- 任一项超限即停止本段搜索，即使已有候选通过压差检查也不发布。查看 `get_job_status.failed_quality.restart_field_failures` 中的字段、测量项、实测值和限值。此时 `recovery.action` 为 `review_restart_fields`。有参考指标和候选时，可用 `read_restart_trial_series` 分页读被拒候选，先前通过但未提交的候选不能当作拒收曲线读取。
- `resume_job(preflight_only=true)` 可复核原计划。普通恢复会从最后一个已验收检查点按原限值重算，不能继续复用或扩展这轮被硬性拒收的搜索。若需修改限值，须另行提交。首段没有接缝，也会绑定后续各段的限值摘要。

`get_job_status.latest_checkpoint` 和默认的 `list_checkpoints` 返回保存的快照。若需复核，调用 `list_checkpoints(job_id=..., verify_restart_fields=true, limit=1)`，沿 `next_offset` 读取至空。服务核对计划和已提交记录，再核对本页已验收接缝的求解日志，成功返回 `restart_fields_verified=true`。首段无接缝可核。仅测场量、未设标量指标的作业也可使用。此操作不重新求解，不核验未获选候选的原始日志。

参见[本机原生续算、场量拒收与三段通过对照](evidence/comsol-20261228-restart-guard/README.md)。即使接缝压力没有跳变，内部辅助场和下一步压差仍可能出现明显偏差。

### 检查种子中为零的位置

若要求接缝两侧原本为零的轴向速度和时间导数分别保持为零，可提交以下参数。对浮点舍入敏感的模型应分别选取这两个量的容差。

```json
{
  "transient_mode": "restart",
  "restart_field_limits": {
    "duct.u": {
      "value": {"max_abs_jump_from_zero": 0},
      "derivative": {"max_abs_jump_from_zero": 0}
    }
  }
}
```

任一字段请求此项后，全部探针的场值和导数各自报告 `seed_zero_dofs` 与 `max_abs_jump_from_zero`。前者是种子中精确等于零的自由度数，含正零和负零，不含非零的小量。后者取这些位置在新段首帧的最大绝对值。若计数为零，峰值为零，此项没有覆盖任何位置。零值可能出现在域内，不能据此认定测到的都是无滑移壁面。未设此限值的作业沿用原有记录格式。

此项只约束共享帧上的零值位置。非零位置仍需设置全场限值，新增帧仍应核对连续参考。[本机导数扰动试验](evidence/comsol-20261228-state-history/README.md)中，一组压差达标的试算改变了 420 个原本为零的导数，不适合直接发布。

### 离线拼接已导出的时序

对 `restart` 检查点，先通过 MCP 按段导出时间和物理量。将提交时的完整输出表传给 [join_segments](../src/hydro_disturb_bench/restart_series.py)，按求解顺序提供各段的时间与数据。数据第一维为时间，其他维度必须相同。该函数只处理实数数组，不读取 MPH。

```python
from hydro_disturb_bench.restart_series import join_segments

history = join_segments(time_points_s, [(time_a, pressure_a), (time_b, pressure_b)])
seam_times = history.times[history.indices]
pressure_jumps = history.jumps
```

相邻段应恰好共享一帧。函数保留前段末值，`jumps` 记录后段首值减前段末值。先核对跳变量，再使用 `history.values`。缺帧、多帧重叠、时间错位会抛出 `ValueError`。`replay` 的每个检查点是从起点开始的累计结果，直接使用末次完整序列。

## 稳态分批

```json
{
  "source_model": "D:/cases/steady_ready.mph",
  "output_model": "D:/cases/steady_batches.mph",
  "solver_tag": "sol1",
  "stationary_batches": [8, 8, 8]
}
```

要求各有一个活动的 Variables、Stationary 和 Segregated 节点。已停用的 Segregated 节点不计入。每批显式改为固定迭代次数，后批使用上批解热启动。固定批次完成不说明达到收敛容差，输出仍保留固定迭代设置。分段会重启求解器，非线性迭代历史、伪时间步进及 BDF 历史可能变化。混合壁距初始化与稳态求解的多步序列需先拆分，或者只按完整研究保存检查点。

### 末批变化检查

设置 `quality_checks[].max_batch_change` 后，MCP 会检查相邻两批的指标绝对差。每个指标使用自己的单位，限值可以为零。检查需要至少两个稳态批次，前置研究不计入批次数。每批每个指标应只返回一个实数，不能混用瞬态帧间变化限值 `max_abs_step`。

下面的 `submit_solve` 预览使用示例模型中的流体域选择 `hdfluid` 和标量场 `hdphi`。实际使用时按模型调整选择、表达式、单位和容差。

```json
{
  "source_model": "D:/cases/feedback.mph",
  "output_model": "D:/cases/feedback-out.mph",
  "solver_tag": "sol1",
  "stationary_batches": [2, 36, 8],
  "solver_backend": "auto",
  "model_check": "structure",
  "preflight_only": true,
  "quality_checks": [
    {
      "name": "avg_p",
      "method": "AvSurface",
      "component": "comp1",
      "selection": "hdfluid",
      "expression": "p",
      "unit": "Pa",
      "max_batch_change": 0.00001
    },
    {
      "name": "mean_phi",
      "method": "AvSurface",
      "component": "comp1",
      "selection": "hdfluid",
      "expression": "hdphi",
      "unit": "1",
      "max_batch_change": 0.0001
    }
  ]
}
```

通过 `list_checkpoints` 查看 `quality.checks[].batch_change`。首批还没有对照值，`previous`、`absolute`、`within_limit` 均为 `null`。后续批次按指标名称关联前一批，记录前值、绝对差、限值 `limit` 和是否在限值内。只有 `final=true` 时该变化限值决定验收，等于限值时通过。所有批次仍须满足有限性和显式 `min`、`max` 要求。稳态批次的 `seam_gap` 为空。

从第二批起，求解前核实 Variables 选用上一批的最后一个解，检查点的 `seed_verified` 记录设置回读。恢复和发布前会核对初始解标签及批间比较记录。历史版本的检查点没有这项回读证据。

当最后一批变化超限时，作业返回 `RESULT_QUALITY_FAILED`。若仅有这类超限，`recovery.action` 为 `review_stationary_batches`。查看 `failed_quality` 确认失败指标和差值。该批不会成为检查点或下一批的初始解。

### 调整尚未验收的稳态批次

假设原计划为 `[2,2]`，第一批已通过，第二批失败。下面的 `resume_job` 预览用 `[36,8]` 替换剩余的 `[2]`。

```json
{
  "job_id": "替换为原作业编号",
  "preflight_only": true,
  "remaining_stationary_batches": [36, 8]
}
```

核对 `preflight.ready`、`recovery.input_sha256` 和 `remaining_stationary_batches` 后，去掉预览参数即可提交。成功后实际接受的批次为 `[2,36,8]`。预览不会改动原计划。实际恢复保留前置研究、已通过的批次、后端和验收限值，`previous_attempt` 记录原来的剩余计划和失败报告。省略该参数时沿用未完成计划。只剩发布操作时不能再增加批次。稳态批次和 BDF 调参不能在同一恢复请求中使用。

指标变化很小仍可能来自迭代停滞，或观测量对耦合误差不敏感。应结合残差、多个物理场和独立对照判断。参见[双向耦合算例及失败恢复实测](evidence/comsol-20261227-coupled-batches/README.md)。

## 持久性与限制

- 默认目录为服务账户的 ~/.hydrodisturb/jobs，可通过 HYDROBENCH_JOB_DIR 指定持久路径。使用服务账户专属目录，各服务进程共享相同配置。state.json 为内部状态，路径及哈希不可手工修改。日志及所有分段 MPH 保留在任务目录，预留足够空间。
- 后台通过项目 execute_java 的独立 JVM 模式运行。异步队列按任务串行，同时使用输出目录下的求解锁。timeout_sec 默认无限制，设置后分别作用于每次编译及 JVM 调用，不包括排队。取消由工作进程对自己的直接子进程执行，文件复制、哈希与发布阶段可能延迟响应。若工作进程被外部强制杀死，恢复前应留意残余 JVM 的资源占用。
- 等待异步队列锁或输出目录求解锁时仍可取消。任务状态读写和编译器、JVM 的启动共用该任务的 `control.lock`，以免与取消请求冲突。求解执行期间会释放此锁，允许查询进度和发出停止请求。在 Windows 上若其他程序短暂占用状态文件，服务会在原子替换时有限重试。
- 只有完整发布并记入状态的检查点才用于恢复。取消或崩溃时当前段未完成的计算会丢失。没有已完成段时从原始输入开始。哈希不符会停止。单个未分段研究仅在完成时保存，不具备任意迭代中途快照能力。服务端不会在重启时自动重新消耗计算资源，需要显式调用 resume_job。
- 新工具针对已经存在的 MPH，未接管同步调用或正在运行的旧任务。
