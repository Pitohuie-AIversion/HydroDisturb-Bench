# 海床实验的离线内存批处理

仅对 HydroDisturb MCP 已完整导出的固定网格 NPY 目录运行。不要传入 MPH 或正在写入的文件。独立 Python 环境需要 numpy、scipy、psutil、h5py 和 vtk。以下命令从项目根目录执行，示例目录应替换为已完成导出的实际路径。

```powershell
python scripts/auv_ram_pack.py D:/export/unstructured_nodes_mmap D:/packed/nodes.h5
python scripts/auv_ram_pack.py D:/export/unstructured_nodes_mmap D:/packed/grid.h5 --roi D:/export/wake_roi_grid_mmap --workers 4
```

节点目录沿用 fields.npy (T,N,C)、coords、cells_tet、cells_prism、pipe_surface_tri、wall_distance、node_mask、times、dt、clean_window_mask。单元从零编号，棱柱按 VTK wedge 两个三角面对应顶点排列。ROI 需要同一网格对应的 x、y、z、fluid_mask、wall_distance。输入场按 C 顺序连续存储。时间轴完全沿用输入，若需要 0.05 s 须在导出阶段选帧。

使用独立输出路径，按顺序运行，每次仅启动一个实例。Windows 进程优先级低于正常值。检测到 COMSOL 或关联 Java 时等待，批次中途检测到则丢弃未写部分、等待并重算。轮询有延迟，无法保证零资源竞争，建议在求解空档运行。按可用内存、提交余量、进程 RSS 动态计算批量，224 GiB 机器预留至少 24 GiB 物理内存预算，进程目标上限 128 GiB，非操作系统硬限制。

权重按坐标、连接关系、ROI 和掩码摘要存入输出目录的 weights 子目录。只支持线性四面体和六节点棱柱。网格外流体点报错，不做最近邻填补。ROI 插值不保证散度守恒，应另做物理误差核验。保留原节点和 MCP 精确探针文件作为参考。

单帧分块、无压缩，回读核验每帧摘要和静态数组后才发布。异常留下 .partial 供排查，使用新文件名重跑。回读不代替训练验收或与精确探针的对比。工具不注册后台服务，不修改求解配置。
