# 本机 CUDA、cuDSS 和断点续算验证

2026-12-27 在 Windows 本机通过 HydroDisturb COMSOL MCP 的 stdio 连接验证。每次连接先检查服务主机、源码指纹、32 个工具和 `submit_solve` 的参数，再用 `inspect_model` 返回的 SHA-256 固定输入。原始 MPH 和大日志保留在本地，标量、检查点哈希和日志片段见 [results.json](results.json)。

COMSOL 6.4.0.429，RTX 5060，驱动 621.47，CUDA Runtime 12.9。测试进程将临时目录设在包含中文和表情符号的工作区，资源预检与 JVM 都使用了本机用户目录下的安全临时路径。未更改系统变量。

## 同一三维层流模型的对照

864 个六面体单元，5,765 个自由度。使用 `sol1`，时间为 0、1/512、2/512 秒，`checkpoint_every=1`，`bdf_steps_per_interval=4`。两段各保存两帧。压差为 `duct` 的 `upstream` 面平均压力减去 `downstream` 面平均压力，单位 Pa。下表最大差值涵盖两段每一帧，包括重启时重复的帧。

| 请求和条件 | 最终后端 | 段一末压差 (Pa) | 段二末压差 (Pa) | 与 CPU 的最大绝对差 (Pa) |
|---|---|---:|---:|---:|
| `cpu` | CPU | 0.04647316470674269 | 0.09416405097558594 | 0 |
| `cudss` | cuDSS | 0.04647316470674268 | 0.09416405097558596 | 1.39e-17 |
| `auto` | cuDSS | 0.046473164706742676 | 0.09416405097558594 | 1.39e-17 |
| `auto` 隐藏 GPU | CPU | 0.04647316470674269 | 0.09416405097558597 | 2.78e-17 |
| `auto` 取消后续算 | cuDSS | 0.046473164706742676 | 0.09416405097558596 | 2.08e-17 |

前四行来自 `0.1.0+6d1c8dea0922`。每次均接受 11 和 14 个内部步。COMSOL 进度日志报告 RTX 5060 和“正在使用 cuDSS”。通过 `study_tags=["pulse"]` 另跑了一次模型原有的 17 帧研究，求解后读回一个选中的 Direct 节点，压差最大值为 0.306125490603272 Pa。该研究使用自身的时间表，未纳入两段结果比较。

本例的已附着序列在求解前报告 `getSequenceType()="None"`。原先只查询 `getSolverSequences("SolverSequence")` 得到空列表。现从 `getSolverSequences("All")` 取出附着序列，排除历史存储解。cuDSS 研究使用 [COMSOL 6.4 Study API](https://doc.comsol.com/6.4/doc/com.comsol.help.comsol/api/com/comsol/model/Study.html) 的 `runNoGen()` 执行已配置的序列。

## 作业中断和恢复

最后一行使用 `0.1.0+4f4ab2724126`。在第一个检查点完成后调用 `cancel_job`。新建的隔离 MCP 进程设置 `CUDA_VISIBLE_DEVICES=-1`，此时 `nvidia-smi` 仍报告一张显卡，CUDA 返回 `cudaErrorNoDevice`，可见设备数为 0。原作业已选择 cuDSS，故 `resume_job(preflight_only=true)` 返回 `ready=false`。恢复可见性后预检通过，实际续算只执行了第二段，第一次的检查点哈希保持不变。两个检查点都包含 `cudss_log_and_settings`。分页读取使用 `limit=1`，跟随 `next_offset` 到末页。

新作业在无可见 GPU 时显式请求 `cudss`，预览为不可用，正式提交返回 `INSUFFICIENT_RESOURCES`，未产生作业编号。新作业请求 `auto` 时允许在提交前选择 CPU，状态保留回退原因。

## 迭代求解器负对照

通过 MCP 的 `execute_java` 在副本中把 `sol1/t1/fc1` 的线性求解器从 `d1` 切换到 `i1`。读回 `FC1=i1 D1_ACTIVE=false`，重新检查副本并固定其独立哈希。在同一张可见显卡上，用 `0.1.0+c4398e239c04` 和 `model_check="structure"` 做两次只读预览。显式 `cudss` 返回 `ready=false`、`solver_backend_selected=null`，而 `auto` 返回 `ready=true`、`solver_backend_selected="cpu"`，两者都报告 `no_selected_direct_solver`。本对照只检查预检行为，未启动迭代求解。

本组小模型验证本机的求解后端选择、核验和恢复。后续的[分离求解器和显存测试](../comsol-20261227-gpu-memory/README.md)补充了三档三维网格和二维稳态分批对照。大型模型显存上限、加速比和其他物理接口仍需分别验证。
