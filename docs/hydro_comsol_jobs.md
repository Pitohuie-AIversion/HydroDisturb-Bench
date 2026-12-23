# HydroDisturb COMSOL MCP 长任务

[实机验收快照](evidence/comsol-20261223/README.md)记录了算例进度和已知问题。部署时把新版 mcp 包安装到运行 hydro_comsol 的服务器环境，重启 MCP 并刷新工具列表。已有同步接口保留。后台进程需要使用相同的服务账户和持久磁盘。客户端路径应换为服务器绝对路径。

## 提交与查询

向 submit_solve 传入下列参数。示例标签仅供说明，模型须预先配置好物理场、网格和研究。默认情况下，先前未配置研究的纯 CAD 文件不能直接求解。

```json
{
  "source_model": "D:/cases/ready.mph",
  "output_model": "D:/cases/solved.mph",
  "study_tags": ["init", "steady"]
}
```

每个研究成功后自动保存一个完整 MPH。研究按顺序运行，研究之间如何使用前序解由原模型配置决定。如果同时提供 solver_tag，在研究之后运行该求解器。避免重复指定同一求解流程。原始文件从后台取得求解锁时开始计算 SHA-256，排队期间请保持不变。输出必须是新文件。

| 工具 | 输入 | 作用 |
|---|---|---|
| submit_solve | 上述模型与求解参数 | 提交并返回 job_id |
| list_jobs | limit、offset | 重连后查找任务 |
| get_job_status | job_id | 返回状态、阶段序号、最近进度日志、更新时间及最新检查点 |
| list_checkpoints | job_id、offset、limit | 逐页列出已提交的 MPH、SHA-256 和分段信息 |
| cancel_job | job_id | 请求停止，轮询至终态 |
| resume_job | job_id | 沿用原任务 ID，增加 attempt，从未完成段开始 |

status 表示工具调用结果。state 依次可能为 queued、running、publishing、succeeded。停止状态包括 cancelling、cancelled、failed、interrupted。重复提交会得到独立 ID。resume_job 拒绝并行恢复活动任务。worker.lock 丢失在下次查询时识别，启动宽限期 30 秒。最终发布期间停止请求不再生效。若发布后进程意外退出，续算会比对已有成品与末检查点哈希，二者一致时直接结束。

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

时间点使用绝对秒数。每两个输出区间自动写一份 MPH，两个时间段分别覆盖 [0, 0.10] 和 [0.10, 0.20]。仅用于单 Variables、单 Time 节点且按指定时间保存输出的求解器。程序要求保存时间序列与请求一致。后段通过 copySolution 和 Variables 引用前段末解。各段边界重复一帧，拼接训练数据时要去重。最终输出为末段模型，完整时序需读取各段检查点。

## 稳态分批

```json
{
  "source_model": "D:/cases/steady_ready.mph",
  "output_model": "D:/cases/steady_batches.mph",
  "solver_tag": "sol1",
  "stationary_batches": [8, 8, 8]
}
```

要求单 Variables、单 Stationary 和一个 Segregated 节点。每批显式改为固定迭代次数，后批使用上批解热启动。固定批次完成不说明达到收敛容差，输出仍保留固定迭代设置。分段会重启求解器，非线性迭代历史、伪时间步进及 BDF 历史可能变化。混合壁距初始化与稳态求解的多步序列需先拆分，或者只按完整研究保存检查点。

## 持久性与限制

- 默认目录为服务账户的 ~/.hydrodisturb/jobs，可通过 HYDROBENCH_JOB_DIR 指定持久路径。使用服务账户专属目录，各服务进程共享相同配置。state.json 为内部状态，路径及哈希不可手工修改。日志及所有分段 MPH 保留在任务目录，预留足够空间。
- 后台通过项目 execute_java 的独立 JVM 模式运行。异步队列按任务串行，同时使用输出目录下的求解锁。timeout_sec 默认无限制，设置后分别作用于每次编译及 JVM 调用，不包括排队。取消由工作进程对自己的直接子进程执行，文件复制、哈希与发布阶段可能延迟响应。若工作进程被外部强制杀死，恢复前应留意残余 JVM 的资源占用。
- 只有完整发布并记入状态的检查点才用于恢复。取消或崩溃时当前段未完成的计算会丢失。没有已完成段时从原始输入开始。哈希不符会停止。单个未分段研究仅在完成时保存，不具备任意迭代中途快照能力。服务端不会在重启时自动重新消耗计算资源，需要显式调用 resume_job。
- 新工具针对已经存在的 MPH，未接管同步调用或正在运行的旧任务。
