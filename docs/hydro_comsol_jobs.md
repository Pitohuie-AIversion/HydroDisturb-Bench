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

## 临时路径和资源预检

Windows 下可以保留中文、空格和表情符号所在的项目目录、模型名及临时目录。MCP 优先使用可验证为同一目录的 ASCII 短路径，必要时在本地用户或系统临时目录下创建独立工作目录。遇到非 ASCII 临时路径时，仅为编译器和 COMSOL 子进程调整 `TMP`、`TEMP`、`TMPDIR`，使 JVM 类加载和 JNA 解压 DLL 使用兼容路径。不会修改系统环境。若找不到可写的兼容路径，检查 MCP 进程的临时目录设置和权限。

给下面的 `submit_solve` 参数增加 `preflight_only: true`，可校验计划、源文件摘要和本机资源，不创建作业或启动求解器。收到 `SUCCESS` 后还要检查 `preflight.ready`、`blockers` 和 `warnings`。预检会读取输入文件。实际提交和每一段开始前都会检查资源。被资源门槛拦截的提交返回 `INSUFFICIENT_RESOURCES`，不会分配作业 ID。

| 参数 | 作用 |
|---|---|
| `min_free_disk_bytes` | 每个不同卷的最低可用字节数。检查作业目录、输出目录、临时目录和实际选用的 JVM 临时目录。最低要求同时覆盖一个输入文件，至少 1 字节。 |
| `min_available_memory_bytes` | 最低可用物理内存字节数。默认报告快照，内存小于输入文件时提示。 |

两项参数均为可选的非负整数。若无法测量某项资源，默认给出警告，明确设置正数门槛时拦截。同步工具 `create_and_run_study`、`manage_study_solver` 以及含研究或求解器的 `run_workflow` 也支持门槛和下面的许可证与内存参数。预检不预留空间，不估算全部检查点的累计大小。

Windows 的 COMSOL 安装根目录若含非 ASCII 字符，部分 JDK 启动器会在查找 `java.dll` 时失败。服务先创建指向该安装目录的临时 ASCII 目录联接，验证文件系统身份，再启动编译器、JVM 或批处理。无法创建联接时尝试验证已有 ASCII 短路径。调用结束仅移除临时联接。`installation_path.configured` 保留原配置，`installation_path.launcher` 记录调用时实际使用的入口，不能将后者写入永久配置。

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

对使用 `time_points_s` 的作业，`list_checkpoints` 的可选字段 `logged_steps` 记录该段日志中从 1 开始的连续编号步数。插值输出行不计步。日志表头无法识别、编号不连续或无可读数据时省略该字段，保留已验证的 `saved_frames`。末个内部步可能走过最后一个保存时刻。重放会重复计算前缀，重启会重复保存段界且可能保留上一段的辅助解。各段步数之和反映重复计算量，各段帧数之和不能当作独立时间点数。见[自动 BDF 分段验证](evidence/comsol-20261225-auto-segments/README.md)。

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
| cancel_job | job_id | 请求停止，轮询至终态 |
| resume_job | job_id，可选 preflight_only、timeout_sec、bdf_steps_per_interval、bdf_restart_refinement | 预览恢复，或沿用原任务 ID 从首个未完成段开始 |

普通研究执行后，至少一个关联的求解序列须有非空解。指定求解器时检查该求解器自身。空解会使任务进入 `failed`，该段不写检查点。非空检查不能证明数值收敛或物理量正确，仍需根据算例用 `evaluate_results` 校核。旧版本已写出的记录不会批量改写。

`list_jobs` 返回的 `unavailable_jobs` 列出本页无法读取的任务 ID 和错误类别。这些记录占用分页位置并计入 `total`。翻页时将 `next_offset` 传入下一次查询，直到它为 `null`。即便某页的 `jobs` 为空，后面仍可能有可读任务。

`get_job_status` 的 `status` 表示本次查询结果。即使返回 `SUCCESS`，也应检查 `state`。正常流程为 `queued`、`running`、`publishing`、`succeeded`。收到停止请求后任务进入 `cancelling`，清理完毕后进入 `cancelled`。最终发布期间停止请求不再生效。

若任务进入 `failed` 或 `interrupted`，查看 `error` 和 `job_error_code`，需要时再读 `job_error_details` 和求解日志。例如，编译或求解超时返回 `TIMEOUT_EXCEEDED`，输入或检查点哈希不符返回 `MODEL_VALIDATION_FAILED`，工作进程启动失败或失去租约返回 `COMSOL_CONNECTION_FAILED`。启动失败的提交回执包含 `job_id`，可在修复环境后使用。主动取消没有任务错误码。恢复时清空上一次的错误字段，旧版本记录可能仅有 `error`。

`job_diagnosis.symptoms` 可标明超时、非线性不收敛、迭代次数达到上限或病态预条件器。只有匹配已知诊断文本时才会出现相应标签，原始消息明确以秒给出时可同时返回 `time_s`。该值是报错时刻，恢复点以 `latest_checkpoint` 为准。诊断不会修改物理场、调参或自动重试。

重复提交会得到独立 ID。`resume_job` 拒绝并行恢复活动任务。工作进程在整个尝试期间持有 `worker.lock`。查询时若发现该锁已丢失，任务转入 `interrupted`，启动宽限期为 30 秒。若发布后进程意外退出，续算会比对已有成品与末检查点哈希，二者一致时直接结束。

## 失败后恢复

先读 `get_job_status` 中的 `recovery`。其中 `next_stage` 从 1 开始，`input_model` 和 `input_sha256` 对应实际续算起点。用 `resume_job(job_id=..., preflight_only=true)` 检查文件摘要、资源和拟用参数。预览不增加尝试次数，不改变失败状态。实际恢复也在入队前检查，取得求解锁后再核验输入。只有显式恢复才会启动新的尝试。新回执的 `previous_attempt` 保留上次尝试摘要，各检查点的 `attempt` 记录其产生批次。

| `recovery.action` | 处理建议 |
|---|---|
| `increase_timeout` | 检查编译或求解耗时，按需在恢复时传入正的 `timeout_sec`。 |
| `free_resources` | 检查 `preflight.volumes` 与可用物理内存，释放资源后重新预检。 |
| `check_license` | 查看 `preflight.license`，核对功能码、授权和可用席位后再显式恢复。 |
| `verify_input_or_checkpoint` | 核对原文件和检查点。恢复要求内容与已登记的摘要一致。 |
| `check_java_environment` | 排查 JVM 启动、DLL 依赖和临时路径。 |
| `review_solver` | 先读诊断和求解日志。仅未完成的 `restart` 时间段可在恢复时指定更严格的 `bdf_steps_per_interval`，已保存段保持原值。 |
| `publish_only` | 全部段已完成。只检查目标卷能否写出末检查点并重试发布，或核对已存在的成品。无需 JVM，不接受求解器参数。 |
| `retry_stage` | 检查停止原因，确认条件合适后再恢复。 |

预览不会求解或确认模型的 BDF 设置。首次在恢复时增加限步，若模型明确拒绝自动步长要求，服务会撤回这次未生效的限制，并在 `job_diagnosis.rejected_bdf_steps_per_interval` 记录该值。再次显式恢复可沿用模型原设置。分段变更限步后仍需复核段界和连续对照。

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

### 选择分段精度和成本

| 场景 | 提交选项 | 结果和限制 |
|---|---|---|
| 短算例需要复现原自动步长连续解 | `transient_mode="replay"` | 从同一初态重算每个前缀，最后一个 MPH 已含全时序。不能从上个前缀末解直接续步 |
| 短算例需要复现指定上限的连续解 | `transient_mode="replay"` 加同一 `bdf_steps_per_interval` 正整数 | 所有前缀从原初态开始，使用完整时间表的起点、首步和上限。末段保留完整序列 |
| 长算例需要断点续算，也要控制自动步长 | `transient_mode="restart"` 加 `bdf_steps_per_interval` 正整数 | BDF 仍然自适应选步，首步和上限按完整时间表统一计算。越大通常越慢 |
| 原模型已有明确的步长设置 | `transient_mode="restart"` | 保留原有设置。未限制的自动首步可能随段长变化 |

`replay` 和 `bdf_steps_per_interval` 可以同时使用。两者都要求 `time_points_s`，仅用于以秒为单位、`tstepsbdf=free`、`tout=tlist` 的隐式 BDF 时间求解器。限步时，原模型的首步和最大步长须设为自动。省略限步参数的重放保留原模型的步长与变量设置。资源预检不启动求解器，实际设置在执行每个前缀时核对。恢复重放时省略 `bdf_steps_per_interval`，服务会沿用提交时的参数。修改限步值需要新建对照作业。

对短时压力敏感模型，先用相同的时间表和限步参数做单段连续对照。检查接缝两侧、接缝后的第一个输出时刻以及整条压降曲线。接缝两侧一致仍可能出现首帧偏差。参见[三维重启诊断与限步重放验证](evidence/comsol-20261225-pressure-restart/README.md)。

**重算前缀**。保留完整输出时间表，非末段临时使用 [StopCondition](https://doc.comsol.com/6.4/doc/com.comsol.help.comsol/comsol_api_solver.51.48.html)。COMSOL 在接受内部步后判断条件，服务等待上一个内部时刻跨过目标，以便段界的插值输出已写入。已有活动停止条件时拒绝添加。检查点的 `target_time_s` 是目标，`time_s` 为实际末帧，可能越过目标，`saved_frames` 为累计帧数。请勿拼接这些重叠前缀。若任务带预备研究，重算起点为最后一项研究的检查点，否则为原始 MPH。恢复时会核验起点的 SHA-256，必须保留它。末段不加停止条件，完整求解一遍。等长 N 段的计算量和累计存储粗略为单次连续计算的 (N+1)/2 倍，具体取决于内部步数和模型开销。该模式不复用跨进程 BDF 历史，也不保证有随机输入或外部状态的模型完全复现。

**重启和重放共用的限步规则**。若最短输出间隔为 Δt、全程跨度为 T、参数为 N，则每段最大内部步长取 Δt/N，初始步长设置取 min(T/1000, Δt/N)。这是本服务的可选规则。COMSOL 可按误差控制继续缩小实际步长。若原模型已显式规定首步或最大步长，则拒绝覆盖。回执和检查点返回 `initial_step_s`、`max_step_s`。例如对 [0, 0.01, 0.02, 0.03, 0.04] s 取 N=200，对应 4×10⁻⁵ s 和 5×10⁻⁵ s。数值仅为本地小算例示例。做连续对照时，保持相同输出表和 N，将 `checkpoint_every` 设为不小于输出区间数。若输出间隔随采样密度改变，应一起调整 N，才能保持相同的最大内部步长。

### 从末帧续算时短暂缩小步长

对接缝后首帧压力敏感的模型，可在 `submit_solve` 或 `resume_job` 中显式传入 `bdf_restart_refinement=F`。F 为至少 2 的整数。作业须有 `bdf_steps_per_interval` 上限且仍有至少一个从检查点开始的 `restart` 段。单段、`replay`、稳态和仅发布结果的作业不接受此选项。

设 H 为 `max_step_s`，t₀ 为该段起点。服务选取上一段末帧，保留原始的输出时间表和首步请求，用 [COMSOL Time 求解器的最大步长表达式](https://doc.comsol.com/6.4/doc/com.comsol.help.comsol/comsol_api_solver.51.51.html)在 t < t₀ + H 时将最大步长设为 H/F，随后恢复 H。COMSOL 仍会根据误差控制选择实际步长。首段和预备研究不变。此设置用局部积分重新建立多步历史，没有恢复上一个进程的内部 BDF 状态。

例如，使用 17 个输出时刻 k/512 s，`checkpoint_every=8`，`bdf_steps_per_interval=4`。如作业停在第一段完成后，可先调用 `resume_job(job_id=原作业ID, bdf_restart_refinement=32, preflight_only=True)`，检查 `preflight.ready`、`recovery.next_stage` 和输入摘要后再以相同参数去掉预览标记恢复。第二段最初 488.28125 μs 的上限为 15.2587890625 μs，后续恢复为 488.28125 μs。

恢复时省略细化倍数会保留原值。若同时收紧全段上限，服务据此重新计算未完成段的细化窗口。检查点中的 `bdf_restart_refinement`、`restart_max_step_s` 和 `restart_until_s` 分别给出细化倍数、局部上限（秒）和切换时刻（绝对秒）。该选项会增加步数，建议先核对多处接缝和完整序列。参见[真实取消、续算及三段对照](evidence/comsol-20261225-bdf-history/README.md)。

### 检查重启接缝

每个瞬态检查点都要回读实际保存的时间表。逐帧检查有限值、严格递增及与请求值的偏差，容差最多为相邻最短帧间隔的四分之一，段界同时考虑左右两侧。重启复制前也校验上一段的时间表。缺失、重复或不匹配的回读不会登记为可恢复的检查点。`start_time_s`、`time_s`、`saved_frames` 来自回读，`target_time_s` 为请求的段末时刻。

新检查点用 `start_time_s` 和 `time_s` 标明起止时刻。重启前会核对前段实际保存的末时刻和本段起点。默认 `skip_repeated_bdf_init=true`，首段沿用模型初始化。后段从检查点取末解，若时间积分方法为 BDF 且 `consistent=bweuler`，将其设为 `off` 并回读，避免在同一时刻再次用后向欧拉步重算压力。求解后确认关闭的后续段记录 `bdf_restart_consistent="off"`。输出模型保留该设置。其他时间积分方法、显式 `consistent=on` 和稳态任务不受此选项影响。

若模型在段界有载荷突变、离散事件或需要重新满足代数约束，在提交时指定 `skip_repeated_bdf_init=false` 以沿用模型设置。该选项随任务计划保存。参见 COMSOL 的 [Time 求解器参数](https://doc.comsol.com/6.4/doc/com.comsol.help.comsol/comsol_api_solver.51.51.html) 与 [事件后的一致性初始化](https://doc.comsol.com/6.4/doc/com.comsol.help.comsol/comsol_ref_equationbased.32.103.html)。

多段任务返回 `solver_warning`。分段会重建积分历史，[自动初始步长](https://doc.comsol.com/6.4/doc/com.comsol.help.comsol/comsol_ref_solver.36.139.html)也可能随时段长度变化，影响首段压力。服务不会统一强制步长或修改入口条件。拼接训练数据前，先核对两份接缝帧的速度、压力和守恒量，再将后续时刻与连续解比较。需要保留完整积分历史时，只传 `solver_tag`，不传 `time_points_s`，由原求解器一次完成整段计算。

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

## 持久性与限制

- 默认目录为服务账户的 ~/.hydrodisturb/jobs，可通过 HYDROBENCH_JOB_DIR 指定持久路径。使用服务账户专属目录，各服务进程共享相同配置。state.json 为内部状态，路径及哈希不可手工修改。日志及所有分段 MPH 保留在任务目录，预留足够空间。
- 后台通过项目 execute_java 的独立 JVM 模式运行。异步队列按任务串行，同时使用输出目录下的求解锁。timeout_sec 默认无限制，设置后分别作用于每次编译及 JVM 调用，不包括排队。取消由工作进程对自己的直接子进程执行，文件复制、哈希与发布阶段可能延迟响应。若工作进程被外部强制杀死，恢复前应留意残余 JVM 的资源占用。
- 等待异步队列锁或输出目录求解锁时仍可取消。任务状态读写和编译器、JVM 的启动共用该任务的 `control.lock`，以免与取消请求冲突。求解执行期间会释放此锁，允许查询进度和发出停止请求。在 Windows 上若其他程序短暂占用状态文件，服务会在原子替换时有限重试。
- 只有完整发布并记入状态的检查点才用于恢复。取消或崩溃时当前段未完成的计算会丢失。没有已完成段时从原始输入开始。哈希不符会停止。单个未分段研究仅在完成时保存，不具备任意迭代中途快照能力。服务端不会在重启时自动重新消耗计算资源，需要显式调用 resume_job。
- 新工具针对已经存在的 MPH，未接管同步调用或正在运行的旧任务。
