# 本机 MCP 检查点逐帧读取验证

2026-12-27 在 Windows 本机使用 HydroDisturb COMSOL MCP `0.1.0+ab2d5d0da0aa`，通过新建的 stdio 连接核对 33 个工具。求解工作进程与服务的源码指纹一致。三维直管模型有 256 个单元、1,957 个求解自由度，使用 COMSOL 6.4.0.429 和 RTX 5060。新提交的求解仅有一次三段回放。连续解与真实续算沿用[先前的本机作业](../comsol-20261227-bdf-horizon/README.md)。

## 如何核对

1. 通过 `inspect_environment` 确认本机路径、CUDA 可见设备和版本。用 `submit_solve(preflight_only=true)` 验证后端选择。新回放保留连续解的源文件摘要、求解器、输出网格和限步设置。基准首步为 3.90625 μs，最大步长为 488.28125 μs，输出间隔为 1.953125 ms。
2. 通过 `submit_solve` 提交 `solver_backend="cudss"`、`transient_mode="replay"` 的三段回放，轮询 `get_job_status` 至成功。各段均有 `cudss_log_and_settings` 证据。末段活动分离步骤指向 Direct 节点，记录了 31 个内部步。
3. 用 `list_checkpoints(limit=1)` 枚举已提交段。每段调用 `read_checkpoint_series(metric_name="pressure_drop", limit=2)` 直到 `next_offset` 为空，核对页边界、帧号、单位、尝试序号、摘要和参考误差。所有时刻取自已核验的请求网格。
4. 用[早先通过 MCP 的 execute_java 单独读取的 MPH 数值](../comsol-20261227-bdf-horizon/results.json)复核历史连续解和续算结果。新回放的各个前缀与该连续解的同一时刻比较，验收上限为 10⁻¹⁰ Pa。

## 结果

| 记录 | 各段帧数 | 页数 | 比较对象 | 最大绝对差值 |
|---|---|---:|---|---:|
| 历史连续解 | 7 | 4 | 自身 MPH 独立读数 | 0 Pa |
| 历史真实续算 | 3、3、3 | 6 | 各段 MPH 独立读数 | 0 Pa |
| 本轮三段回放 | 3、5、7 | 9 | 历史连续解 | 3.33 × 10⁻¹⁶ Pa |

共核对 19 页、31 条记录，覆盖 7 个独立时刻。真实续算第二段的第 2 个候选通过验收，第三段的第 1 个候选通过验收。第 2 段首个新帧的有符号误差为 −2.60544 × 10⁻⁵ Pa，第 3 段为 +2.46478 × 10⁻⁵ Pa。全程最大绝对误差为 4.46812 × 10⁻⁵ Pa。回放第二、三段的首个新帧分别为局部第 4、第 6 帧。

关闭验证用连接后，另开一个看不到 GPU 的本机 MCP 连接，指向同一份作业目录，以默认页长重新读取 7 个检查点。31 条记录、检查点摘要和时序摘要均与上一次完全一致。该读操作未启动新求解。

旧回放的三个检查点没有完整时序摘要，逐个查询均返回 `MODEL_VALIDATION_FAILED`。查询不存在的检查点、未知指标及超过 256 的页长均返回 `INVALID_PARAMETER`。各失败查询都没有返回数值行。

| 仅做预检的运行环境 | 省略后端 | `cpu` | `auto` | `cudss` |
|---|---|---|---|---|
| 1 张 GPU 可见 | CPU | CPU | cuDSS | cuDSS |
| 仅在测试进程设 `CUDA_VISIBLE_DEVICES=-1` | CPU | CPU | CPU，记录回退原因 | 拦截，未选择后端 |

8 个预检均使用 `model_check="off"`，没有创建作业。上述结果只验证主机可用性、指定模型上的实际后端和标量序列。回放从起点重新计算，不代表跨进程恢复了 BDF 历史。没有验证其他模型的显卡支持、提速比例或网格独立性。

## 数据与复现

- [逐帧数据 CSV](pressure.csv) 保留接缝两侧的值和完整回放前缀。`first_new_frame`、`shared_frame` 两列以 1 标识对应的行。
- [MCP 查询记录和回放请求模板](results.json) 含各段指纹、首个新帧、运行记录和预检结果。旧作业 ID 只在原作业目录有效。换环境时需重建连续解，替换参考 ID 和模型路径，并核对输入摘要。
- [接口说明及分页示例](../../hydro_comsol_jobs.md#读取检查点的逐帧压差) 展示如何读取相同指标。接口会重新核对日志和已保存的验收记录，不会重新打开 MPH 校验文件当前内容。

## 软件回归

Windows 本机以 `-m "not integration and not artifact"` 执行离线测试，3,191 项通过，13 项跳过，102 项排除。JUnit 记录确认 [25 项检查点时序测试](../../../tests/test_mcp_checkpoint_series.py) 全部通过，覆盖 517 帧跨块读取、按响应字节分页、固定步长回放、自动步长越过目标、候选切换、日志缺损和时间表篡改。相关 Python 文件通过 Ruff 检查，`git diff --check` 通过。上述 COMSOL 本机求解单独执行。
