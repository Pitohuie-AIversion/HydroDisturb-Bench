# 原模型固定 BDF1 续算的辅助场与速度导数

在 H 处重启后，重建动态辅助场能让本次试验的首步压差误差降至 3.05×10⁻¹⁵ Pa，但这组输入改动了 420 个原本为零的轴向速度导数。保留全部速度导数零值的另一组输入仍然超限。**两组都是诊断试验，未作为正式续算发布。** 本次加入生产 MCP 的功能是[按零值位置拒收](../../hydro_comsol_jobs.md#检查种子中为零的位置)。

[种子及参考作业](diagnostics.json) · [扰动对照](perturbations.csv) · [短算](diag_cases.csv) · [两组导数约束](trajectory_cases.csv) · [131 帧压差](pressure.csv) · [正式 MCP 验证](zero_check.json)

## 原模型与验证范围

2026-12-28，Windows 本机 COMSOL 6.4，通过已注册的 HydroDisturb COMSOL MCP 新建本机 stdio 会话。使用[固定一阶试验](../comsol-20261228-bdf-order/README.md)在 H = 1/512 s 的真实检查点，保留动态子网格时间尺度。3,525 个自由度，固定步长 1/65,536 s，压差为上下游截面平均压力之差。每个片段都经 `execute_java` 打开同一摘要的输入，未把试验用导数写回原检查点或正式作业。试验使用原有连续解作对照，全段限值 0.95 µPa、首个新增帧限值 0.5 µPa。未测试 BDF2 的历史恢复。

### 诊断结果

1. 第一个对照保留种子，另一个按实际步存储并关闭终点插值。两者的共享帧辅助场完全相同。通过 [SolverSequence](https://doc.comsol.com/6.4/doc/com.comsol.help.comsol/api/com/comsol/model/SolverSequence.html) 在原求解序列的内存副本重建解，逐项回读时间、解向量与导数再复制为试算种子。仅对独立的解副本设置研究时，COMSOL 拒绝创建解。
2. [扰动表](perturbations.csv)中编号 −1 为未重建，5 为按实际步保存，0 为不改变向量的重建对照。1 给全部辅助值加 100,000，2 将已求解标志置零，3 将辅助场清零，4 将三分量速度导数减半。前三种扰动对首步压差的影响均在舍入精度内，第四种使首步压差从 0.03751667 降至 0.03344248 Pa。
3. `withsol` 能读取该内部字段，普通初值赋值仍有 500 个值变化。尝试在断点和下一步触发[显式事件](https://doc.comsol.com/6.4/doc/com.comsol.help.comsol/comsol_api_general.47.59.html)时，COMSOL 编译方程阶段报告未知的重初始化变量。将空间表达式放入 Variables 的时间步常量也未能收敛。
4. 按 [XmeshInfoElements.dofs](https://doc.comsol.com/6.4/doc/com.comsol.help.comsol/api/com/comsol/model/XmeshInfoElements.html) 将每个单元映射到 8 个顶点、三分量速度及一个辅助自由度。在编号 741 的轴向速度导数上增加 0.001，共有 8 个关联单元的辅助场变化超过 10⁻⁵。其余 492 个均未超过该值。没有将零值位置等同于某个几何边界。

### 单元标定

对本模型在此断点的实测响应进行拟合。下式为本次试验的经验模型，适用范围限于该种子、网格、求解器和测过的扰动。有关动态时间尺度的背景见 [COMSOL 稳定化理论](https://doc.comsol.com/6.4/doc/com.comsol.help.comsol/comsol_ref_fluidflow.29.19.html)。

```text
A_e = 0.65 / s² + Σ_c d_ecᵀ M_ec d_ec
```

A 为重启首帧的 `duct.spf.dt2Inv_u`，s 为 Variables 初始化时间尺度，d 是单元 e 的速度分量 c 的 8 个节点导数。按三个方向坐标序号的奇偶性将规则网格分成 8 组。每个分量使用 8 次单组和 28 次双组试算，估算对称矩阵的 36 个独立系数。最初 0.001 的扰动出现截顶，4 个单元的拟合矩阵有负特征值。降至 0.00005 后重新标定。用三分量独立正弦扰动验证，500 个单元中扣除常数项后的最大相对预测误差为 2.14×10⁻¹⁰。

把种子辅助场作为目标，用阻尼最小二乘估算临时导数。校正没有使用连续参考的压差。表中两组均取 0.65 / s² = 320,000，导数变化量按三个速度分量合并计算，原零值变化计数阈值为 10⁻¹⁴。

| 试验条件 | 速度导数相对 L2 变化 | 原零值变化数 | 辅助场最大绝对跳变 | 首步压差偏差 (Pa) |
| --- | ---: | ---: | ---: | ---: |
| 固定所有原零值，拟合三个分量 | 18.79% | 0 | 633,068 | −0.00458753 |
| 仅拟合轴向导数，允许改变零值 | 45.58% | 420 | 0.0003045 | +3.05×10⁻¹⁵ |

第一组求解 4 步，拟合经过 100 次迭代仍有残差。这一结果不证明保留零值的解不存在。第二组从 H 走至 4H，日志核对 384 个 BDF1 步，没有时间步或非线性失败。保留共享帧、前 128 步、步 256 和步 384。131 条记录中最大绝对偏差为 2.56437×10⁻⁹ Pa，发生在第 101 步。未存储的时刻未作比较。这一段的压差结果不能证明第二次重启或整条三段轨迹合格。

### 本机复现

所有 Java 片段仅供 `hydro_comsol.execute_java` 在上述种子的只读诊断中使用，不指定输出模型。调用前通过 `list_checkpoints` 和返回的 `source_sha256` 核对种子身份。每次将[公共片段](../comsol-20261227-restart-fields/checkpoint-probe.java.txt)与下列一种片段拼接。每组独立打开同一检查点。

- [更改种子的单项输入](recreate.java.txt)、[单节点扰动](velocity.java.txt)和[事件诊断](event1.java.txt)用于检查不同初始化入口。后两组含预期失败的诊断，应逐条检查日志。
- 分别取得[轴向标定](small.java.txt)及[横向标定](cross.java.txt)的完整 MCP 响应。若有分块，先拼接并核对 SHA-256。这两次调用包含多次单步试算，使用 300 秒超时。
- [离线计算函数](prepare.py.txt)只处理这两份回执。将它们与[长段模板](trajectory.java.txt)文本传给 `prepare(small, cross, template)`，将返回片段接在公共片段后，通过 MCP 运行。复测确认离线函数生成的输入与本次实测一致。不要把模板占位符或临时导数作为正式求解参数。

## 正式作业

使用本机 MCP `0.1.0+6fa5d2e830e0` 的 `submit_solve`，CPU 单核，首段 128 步，续算 2 步。未应用临时导数校正。对轴向速度场值和导数、流场标志的导数设置零值限值。轴向速度和导数分别有 420 个原零值，最大跳变均为零。按每页一段调用 `list_checkpoints(verify_restart_fields=true)` 复核两段，并成功重验上一版 3 个检查点。此作业仅验证零值检查，未设置压力验收。

## 离线回归

Windows 本机临时路径含中文和 emoji。使用 `python -m pytest -q --strict-markers -p no:cacheprovider -m "not integration and not artifact" -n 6 --dist=loadfile`。

**4,389 项通过，13 项跳过，0 项失败。** 单独收集显示按标记排除了 102 项。[原零值验收测试](../../../tests/test_mcp_restart_zero_limits.py) 44 项全部通过。Ruff 与 `git diff --check` 通过。
