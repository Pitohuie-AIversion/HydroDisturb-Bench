# 仿真执行规范

所有 COMSOL / CFD 仿真任务（包括模型检查、参数修改、网格/求解器运行与流场数据导出）必须统一通过 `hydro comsol mcp`（HydroDisturb-Bench COMSOL MCP Server）执行，禁止绕过 MCP 直接手写或调用裸 `comsolbatch` / 独立脚本执行仿真。若当前会话未挂载 `hydro comsol mcp`，必须先停止并提示用户启用或接入该 MCP，不得私自降级绕过。
