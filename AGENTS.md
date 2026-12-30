# 仿真执行规范

所有 COMSOL / CFD 仿真任务（包括模型检查、参数修改、网格/求解器运行与流场数据导出）必须统一通过对应的 COMSOL MCP Server 执行，禁止绕过 MCP 直接手写或调用裸 `comsolbatch` / 独立脚本执行仿真。若当前会话未挂载对应版本的 COMSOL MCP，必须先停止并提示用户启用或接入该 MCP，不得私自降级绕过。

## 1. COMSOL 多版本 MCP 路由规范 (5.5 / 6.0 / 6.4)

根据目标 `.mph` 文件版本与计算环境选择对应 MCP（`configs/compatibility_matrix.json`）：

| COMSOL 主版本 | 本地 Verified Build | `.mph` `fileversion` | 路由 MCP Server | 本地安装根路径 | 关键 API / 编译约束 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **5.5** | `5.5.0.359` / `5.5.0.264` | `1406` | `comsol55_mcp` | `C:\Program Files\COMSOL\COMSOL55\Multiphysics` | Java 7 (`-1.7` / Eclipse JDT)，无 `thermodynamics`/`external_interfaces`/`envmap`/`colorTable`/`configuration`/`lockMesh`/`Ode.field`/`GeomExport.setType` |
| **6.0** | `6.0.0.318` / `6.0.0.286` | `1651` | `comsol60_mcp` | `C:\Program Files\COMSOL\COMSOL60\Multiphysics` | OpenJDK 11 (`javac`)，无 `envmap`/`colorTable`/`configuration`/`lockMesh`/`Ode.field`/`GeomExport.setType` 与 8 项接触 `Pair` 属性 |
| **6.4** | `6.4.0.429` (本地) / `6.4.0.293` (BSCC-A8) | `2092` | `hydro_comsol` | `C:\Program Files\COMSOL\COMSOL64\Multiphysics` | OpenJDK 21，支持全部 28 个生命周期子系统与 HPC/流场导出扩展 |

## 2. 跨主版本检查点与跨平台路径铁律

1. **严禁跨主版本续算 (Cross-Major BDF Resume Forbidden)**：
   - BDF 检查点与求解器重启严格执行 `same_major_only`：禁止将 5.5 / 6.0 / 6.4 的 `.mph` 检查点跨主版本互传续算（`5.5 <-> 6.0 <-> 6.4` 将在 `submit_solve` / `resume_job` 触发 `MODEL_VALIDATION_FAILED` 拒绝）。
   - **同主版本小版本可互通**：本地 `6.4.0.429` 与超算 `6.4.0.293` 同属主版本 `6.4`（`fileversion == 2092`），可互通准备模型、执行预检并打包上云/下载续算。
2. **跨平台路径与换行纪律 (Windows ↔ Linux BSCC-A8)**：
   - 任何需跨平台执行的 `.mph` 模型、Java 源码及 Slurm 作业脚本中，**禁止硬编码** Windows 盘符路径（`C:\`、`D:\`、`E:\`）；必须使用相对路径或由超算作业脚本环境变量注入的 POSIX 路径。
   - 所有 `.sh` / Slurm 提交脚本必须严格使用纯 **LF (`\n`)** 换行符与 UTF-8（无 BOM）编码。
