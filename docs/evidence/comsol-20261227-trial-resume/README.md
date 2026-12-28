# 本机候选搜索中断续算

## 范围

本记录验证 HydroDisturb COMSOL MCP 的 `continue_restart_trials` 选项。目标是让同一断点的 BDF 候选搜索在 worker 中断后继续使用已经核验的拒收测量，而不把拒收的 MPH 文件当作下一次求解的初值。所有 COMSOL 访问均通过本机 `hydro_comsol` MCP，未在服务器执行。

## 离线验证

`tests/test_mcp_continue_search.py` 的 7 项测试通过。覆盖首个候选后中断、已形成二分或插值提案后中断、最小化搜索的全局 trial 序号、跨断点搜索重置、候选耗尽、无可用括区和未提交的已通过候选拒绝。

随后执行完整离线门禁 `pytest -q --strict-markers -m "not integration and not artifact" -n 3`，结果为 **3,938 passed, 13 skipped**。Ruff 和 `git diff --check` 也通过。

## 本机 MCP 预检

在一个三段固定步长算例上，原作业的第二段已经有两个拒收候选。通过本机 MCP 预检得到以下结果。

| 项目 | 结果 |
|---|---:|
| 已核验拒收候选 | 2 |
| 下一 trial | 3 |
| 剩余候选 | 1 |
| 原预计固定步数 | 640 |
| 原最大重试步数 | 1,920 |
| 续算后的最大重试步数 | 1,152 |
| 预检资源状态 | ready |

预检核对了连续参考、输入摘要、固定 BDF 步长、压力误差、CPU 后端回读和前两个候选的完整日志。组合新的 BDF 控制或候选列表会返回 `INVALID_PARAMETER`，且不会改变失败作业。

## worker 丢失现场

第二次提交时，第三个候选的求解日志推进到约 22% 后 worker 进程丢失。该次尝试未登记第三个候选，也没有新的检查点。状态轮询随后将作业标为 `interrupted`，保留前两个拒收记录和可恢复标志。没有使用中断时的不完整测量。

收口后再次通过本机 MCP 做 `continue_restart_trials=true, preflight_only=true`，预检仍为 `ready`，并返回下一候选为第 3 个、剩余 1 个、最大重试步数 1,152。该结果保存在 [`continuation_preflight.json`](continuation_preflight.json)。

随后按该预检结果提交了实际续算。第 3 个候选完成了 384 个固定 BDF 步，但压力验收仍未通过，首个新时刻误差为 `1.7047507279e-05 Pa`，因此作业以 `RESULT_QUALITY_FAILED` 结束，检查点数量仍为 1。此时再次用 `continue_restart_trials=true` 预检会返回 `INVALID_PARAMETER`，因为候选额度已经耗尽。三个候选的拒收记录都保留在失败作业中，详见 [`actual_resume_result.json`](actual_resume_result.json)。

## 运行限制

第四次提交使用 `extend_restart_search` 复核上述三次拒收测量，在同一检查点追加了三次试算。六次均未达到首帧容差，未发布输出。参见[追加搜索与对照作业](../comsol-20261227-extend-search/README.md)。这些试验不检验网格或时间步收敛性。
