# COMSOL 算例与物理量校核进度

台账更新于 2026-12-23T19:23:45+08:00。以 506 项已求解、459 项已校核为本轮起点。

| 范围 | 已求解 | 待求解 | 已通过校核 | 待校核 |
|---|---:|---:|---:|---:|
| 物理场 | 403 | 60 | 388 | 75 |
| 多物理场耦合 | 108 | 72 | 102 | 78 |
| 全部 | 511 | 132 | 490 | 153 |

固定清单新增求解 5/137 项，新增校核通过 31/184 项。待校核包含待求解项。[基线文件](baseline506.csv)中另有 47 项已求解待校核。

[求解清单](cohort137.csv) · [校核清单](cohort184.csv) · [待求解](pending_solve.csv) · [待校核](pending_check.csv) · [总表](matrix643.csv)


## 验收范围

2026-12-21 的初次实机验收覆盖当时注册的 25 个 MCP 工具。后续服务增加了 6 个后台任务工具。[接口验收表](interfaces671.csv)记录 463 个物理场、180 个耦合和 28 个 API 子系统的创建或调用结果，其中 670 项通过。算例求解与物理量校核另按上表的 643 项统计。

此目录是固定快照。原始模型、逐项回执和运行日志保留在计算环境，表中对应文件名用于追溯。待校核清单包含未求解项。

## CPU 稳定性

从 2026-12-23T18:53:31+08:00 至 2026-12-23T19:23:31+08:00，整机平均负载 99.99%，满足整机至少 95% 且 92 个逻辑处理器各自至少 90% 的采样为 702/702。可归属本项目的 MCP 求解进程平均占用 78.17 个逻辑核，峰值 81.99。本轮整机最长连续达标 16896.38 秒。本轮与求解进程同时达标最长 42.36 秒。进程要求至少占用 87.4 个逻辑核，间隔超过 8 秒中断计时。

30 分钟同步满载验证未通过。未登记进程不计入项目用量。[采样汇总](cpu137.json)

整机最长连续区间为 2026-12-23T14:41:55+08:00 至 2026-12-23T19:23:31+08:00，整机 30 分钟判定为通过。

[整机 30 分钟原始采样存档](host30min137.json)仅反映系统占用。

自 2026-12-23T14:45:59+08:00 起使用加密采样，不拼补历史缺口。早期整机窗口曾有 355 次采样全部达到负载要求，最长采样间隔为 8.77 秒。

从 2026-12-23T13:51:33+08:00 起，进程采样同时识别已登记的异步任务及 MCP 在本批次目录写入算例的 Java 进程。两份记录按时间切换，不累加重复进程。

计算节点补丁启用了 Windows 跨处理器组参数。旧进程复测中 JVM 只识别到 28 个逻辑处理器。

新进程实测确认跨处理器组参数已生效，JVM 可识别全部 92 个逻辑处理器。满载时长仍按实测 CPU 利用率计算。

COMSOL 处理器设置复测显示默认内核数为 46，手动指定 92 后回读为 92。测试结束已恢复自动配置。此项仅确认设置可读写。

## 接口创建

第 16 项 VmFormulationTest 原生创建仍失败。COMSOL 6.4.0.429 在解析目标参数 targ.name_s 时报错。MCP 调用栈和对照结果

运行时目录显示许可证可用，接口标为隐藏开发项。二维、轴对称和三维各复测 4 个原生创建方式，12 次均遇到同一参数错误。同样条件下，常规磁标势接口 12 次均创建成功。

本轮原生节点恢复试验在二维、二维轴对称及三维空几何下再次得到同一错误。失败后留存的标签没有默认节点。尝试添加自由空间节点时，三个维度都触发了 COMSOL 内部空指针异常。此项仍未通过。

进程采样修订在 MCP 重连后按已有进程号、启动时间、父进程号和暂存模型路径继续跟踪求解器。没有归属证据的采样和采样中断不补计。

## 本轮有新结果或需复核的条目

| 编号 | 接口 | 状态 | 证据 |
|---:|---|---|---|
| 18 | MagnetostaticsNoCurrents | 通过 | magnetPeek137.json. Permanent magnet, 4 domains, 1541214 DOFs. Peak B 4.67193 T, peak component of magnetization contribution 4.03067 T. Three-component constitutive check B=mu0(H+M), largest absolute component residual 4.441e-16 T. magBalance137.json + magnetfinished18.json + magnetcheck.json. 4 x rod Fx 14.84465 N, independent solve 14.84466 N. Relative error vs archived 14.94445249 N 0.6678%, tolerance 1%. |
| 56 | ThermoacousticsSinglePhysicsTransient | 通过 | direct_thermalfilm56_1798005269953000000.json. Glycerol film, eleven times 0..200 ns. Transverse viscous shear mode, maximum normalized error in mean velocity and kinetic energy 7.783e-07, combined with peak field error 9.467e-07 (<1e-5). |
| 62 | CDBEM | 通过 | pairVerify137.json + direct_currentpair62_1798009473228000000.json. SHA-256 matched. 1 A source/sink, potential difference 0.561101433 V vs acosh(3)/pi 0.561099852 V. Reopened model relative error 2.81641e-06. |
| 142 | TernaryPhaseField | 需复核 | axisVol137.json. Independent integration with 2*pi*r at 41 times, raw drift 3.153e-14, coupled drift 1.09809% (limit 1%), normalized absolute phase-sum error 2.964e-05 (limit 1e-6). Retain prior review until a new solve passes both checks. |
| 160 | FreePorous | 通过 | direct_quadraticduct160_1798006563182000000.json. Planar water flow with 1 Pa drop over 10 mm and gap 1 mm. Inlet and outlet flux per unit depth 8.333333333e-06, 8.333333333e-06 vs 8.333333333e-06 m2/s. Maximum normalized velocity, pressure and flux error 2.565e-14, quadratic velocity elements. Linear trial failed the 1e-5 threshold. |
| 190 | DilutedSpecies | 通过 | porousNodes137.json + poresFlow137.json + faraday137.json. Rotating-cylinder cell, 9 current densities from -1 to -130 A/m2. Two-electron Faraday residual 1.363e-13, net flux imbalance 3.766e-08, current vs setpoint 3.766e-08, Fick residual 0 mol/(m2 s). Minimum concentration 0.38657 mol/m3. |
| 232 | OrbitalThermalLoadsEvents | 通过 | eventsScout137.json + orbitPath137.json + solar137.json + eclipse137.json. 400 km, 50 deg circular orbit, 521 outputs. Kepler period 5553.533615 s, 5 orbits, 10 shadow transitions repeat to 4.55e-12 s. Earth blockage vs direct flux outside 100 km projection margin, 0 disagreements across 160 dark and 331 lit samples. Radiation sum residual 1.95e-14 W. |
| 307 | NonIsothermalFlowTurbulentSpalartAllmaras | 通过 | direct_eddyheat307_1798008986400000000.json + saRead137.json. Minimum working variable 0 m2/s, dynamic vs kinematic viscosity conversion error 1.355e-20 Pa s. Short start-up transient, five states over 0.2 ms. Mass and sensible heat per unit depth 20 kg/(m s) and 1.672 MW/m, combined field and flux residual 3.414e-09. Spalart-Allmaras eddy viscosity law residual 2.711e-20 Pa s. Working variable varies spatially, maximum deviation from inlet 100.00%. |
| 322 | RotatingMachineryNonIsothermalFlowTurbulentSpalartAllmaras | 通过 | direct_casingheat322_1798009108910000000.json + saRead137.json. Minimum working variable 3e-06 m2/s, dynamic vs kinematic viscosity conversion error 2.711e-20 Pa s. Stationary casing at zero rpm. Short start-up transient, five states over 0.2 ms. Mass and sensible heat per unit depth 20 kg/(m s) and 1.672 MW/m, combined field and flux residual 2.999e-09. Spalart-Allmaras eddy viscosity law residual 5.421e-20 Pa s. Working variable varies spatially, maximum deviation from inlet 0.00%. |
| 375 | ElectricalBreakdownDetection | 通过 | eventsScout137.json + breakdown137.json. 51.8 kV gap in dry air, 76 states over 0.15 s. Number density error 0, voltage extremes within 2.18e-11 V, field peak 4.14746e+06 V/m. 2436 trajectories counted, collection fraction error 0. Validates field and collection only, no independent breakdown-voltage estimate. sphereField137.json. All 185136 trajectory/state values finite. E vs negative voltage gradient within 0 V/m and dielectric relation within 1.355e-20 C/m2. |
| 377 | CurvilinearCoordinates | 通过 | porousNodes137.json + poresFlow137.json + curved137.json. Orthotropic container, 78 load points. Tested unit vector lengths, pairwise orthogonality, determinant +1 and alignment with normalized diffusion direction on both domains. Max error 8.882e-16 (<1e-8). Peak displacement grows by a factor 2.546. |
| 378 | Events | 通过 | eventsScout137.json + cellEvent137.json. LFP cell. All 7 changes of C-rate at prescribed times, 16 states through 10800 s. Signed integration of 18 A/m2 per C-rate gives 63000 C/m2 vs 63000. Max deviation 0.036 C/m2 (5.56e-07 of capacity), all voltage jumps have the current-step sign. |
| 400 | ColdPlasmaTimePeriodic | 通过 | ccpProbe137.json + ccpLaw137.json + ccpSpace137.json + ccpTerm137.json. Helium, 3 pressures 0.3..0.03 torr. Neutral density vs ideal gas. Cycle averages on extended coordinate using atxd0 at both electrodes, 67 mm gap. Maximum average current imbalance 0.0408%, symmetry error 7.485e-13, driven voltage 90.685..257.612 V RMS with zero DC bias. |
| 419 | SolidRotor | 通过 | shaftFull137.json + rotorRamp137.json. Engine shaft, 241 states, 0..0.12 s, ramp to 3000 rpm. Angular speed vs prescribed ramp at 25 times 0, angle vs integrated angular speed 0.0270%. Peak von Mises and hydrostatic stress reconstruction errors 7.45e-09 and 7.45e-09 Pa. |
| 439 | MoistureTransportInSolids | 通过 | paperProbe137.json + paperLaw137.json + paperFluid137.json. Paperboard roll at 293.15 K, 111 outputs over 90 days. Kelvin capillary pressure error 1.252 Pa. Water storage vs liquid plus ideal vapor 2.842e-14 kg/m3, cross-section integral increase 15.8436%. |
| 452 | PhaseTransportFree | 需复核 | dset1 checks=True. dset2 negative phase fraction unresolved. mixPeek137.json + mixLaw137.json. 55 rpm suspension, 4 times to 1000 s. Mean solids from density 0.35 to 0.350075, worst drift vs 0.35 0.0214%. Krieger-Dougherty viscosity from opposite density extrema, maximum relative difference 1.81e-14. |
| 456 | PorousMediaFlowRichards | 通过 | porousNodes137.json + richardsFlow137.json + hydraulic137.json. 15 times in five days, two soils. Reconstructed van Genuchten effective saturation from pressure head, max error 0, minimum saturation 0.65957. Pressure, total head and prescribed head errors at most 2.22e-16 m. |
| 459 | ElectromagneticWavesBEM | 通过 | extraScout137.json + antenna137.json. 570 nm Yagi-Uda, 25 material domains and exterior. Vacuum frequency and wavenumber vs input wavelength relative error 0, peak complex electric vector norm reconstruction error normalized by peak field 6.262e-17. This checks boundary fields and dispersion only, not far-field gain. |
| 482 | RayHeatSource | 通过 | lensVerify137.json + direct_lenssteady482_1798009388368000000.json. SHA-256 matched. 1 W laser, 5 iterations. Absorbed 4.8323137 mW vs outgoing 4.8322884 mW. 1 W case only. Reopened model relative error 5.23395e-06. |
| 507 | EquilibriumDischargeBoundaryHeatSource | 通过 | arcData137.json + arcTerm137.json + cathode137.json. 80 A arc, cathode heat from ion energy minus thermionic work, emission limited by local normal current. Reconstructed 31.958 W vs 31.958 W, relative residual 3.404e-15. Quadrature sensitivity 0.3905% (<1%), volume energy residual 3.331e-15. |
| 510 | ElectrochemicalHeating | 通过 | fcBalance137.json + fcLoss137.json + fcSource137.json. Passive PEM cell, 7 loads at 1.0 to 0.4 V. Volume source transfer residual 0. Total heating including interfaces 0.0348703..7.19965 W, vs outward flux and independently integrated convection plus Stefan-Boltzmann losses (emissivities 0.3 and 0.8). Largest relative imbalance 3.023e-05 (<1e-4). |
| 537 | MultiphaseFlowMixtureModel | 需复核 | dset1 checks=True. dset2 negative phase fraction unresolved. mixPeek137.json + mixLaw137.json. 55 rpm suspension, 4 times to 1000 s. Mean solids from density 0.35 to 0.350075, worst drift vs 0.35 0.0214%. Krieger-Dougherty viscosity from opposite density extrema, maximum relative difference 1.58e-14. |
| 551 | ReactingFlowH2GasPhase | 通过 | steam137.json + steamLaw137.json. Steam electrolysis at 1073.15 K over 1 to 10 kA/m2. Hydrogen production and steam consumption vs two-electron Faraday law 1.455e-05, net mass flow vs reaction source 1.457e-05, source transfer 8.554e-17. Checks apply to total gas flow and volumetric species rates, not individual boundary gradients. |
| 572 | EquilibriumDischargeHeatSource | 通过 | arcData137.json + arcTerm137.json. Axisymmetric arc at 100, 200 and 300 A, heat deposited 596.7946..2264.5403 W. Joule plus electron enthalpy transport (5 kB/2e) J.grad(T) minus radiation, L1 and integrated closure 5.995e-15 (<1e-6). Integrated J.E vs Joule heating relative error 0.0003362 (<0.1%). |
| 573 | PlasmaConductivityMultiphysicsCoupling | 通过 | lampData137.json + lampCoil137.json + drude137.json. 2 MHz, 80 W electrode-free lamp, 4 frames over 2 ms. Relative L1 errors, complex Drude conductivity 1.529e-09, current including displacement 4.131e-17, electron heat vs real conductivity dissipation 2.22e-16. Electron + coil vs circuit and input power 0.02629% (<0.1%). |
| 574 | ElectronHeatSourceMultiphysicsCoupling | 通过 | lampData137.json + lampCoil137.json + drude137.json. 2 MHz, 80 W electrode-free lamp, 4 frames over 2 ms. Relative L1 errors, complex Drude conductivity 1.529e-09, current including displacement 4.131e-17, electron heat vs real conductivity dissipation 2.22e-16. Electron + coil vs circuit and input power 0.02629% (<0.1%). |
| 576 | NonIsothermalPlasmaFlowMultiphysicsCoupling | 通过 | thermalScout137.json + argonFlow137.json. Argon, 22 outputs from 0 to 10 ms. Rebuilt absolute pressure from neutral density and temperature within 5.68e-14 Pa. Thermal, flow and plasma temperature, pressure and density transfer checked. Peak temperature 1551.7 K, peak volumetric coupling source 1.2398e+06 W/m3. argonLaw137.json + argonHeat137.json. Peak mismatch in plasma gas heat delivered to the coupling 0 W/m3. Used the model molar mass 40 g/mol. Gas-law residual 1.14e-13 Pa, mass-density residual 2.17e-18 kg/m3. |
| 586 | SemiconductorElectromagneticWavesCoupling | 通过 | coupledScout137.json + pin137.json. GaAs PIN, 10 uW, 41 wavelengths 875 to 475 nm, Eg=1.424 eV. Below gap at 875 nm, current 5.675e-14 A. Optical R+T+A error 8.79e-07, contact current imbalance normalized to peak 0.0411%. Collected carriers per absorbed photon over 40 above-gap points 0.993218..0.999757. |
| 601 | NonlinearMagnetostriction | 通过 | magStrain137.json + magTensor137.json + magShear137.json. Nonlinear, isotropic magnetostrictive rod. Subtracted linear elastic strain from total strain and checked quadratic magnetization law in all axisymmetric components. Maximum normal residual 3.73e-20, shear 5.61e-21, volumetric 7.06e-21. B vs mu0(H+M) within 3.33e-16 T. |
| 608 | PoroelasticCoupling | 通过 | porousNodes137.json + poresFlow137.json + biot137.json + biotStress137.json + darcyWell137.json + wellGradient137.json. Biot well. Darcy velocity residual 1.059e-22 m/s, prescribed pressure 2.328e-10 Pa, coupling input vs pressure 5.821e-11 Pa. Effective mean stress vs elastic volumetric compression 9.313e-10 Pa. Separate solid.pf vs p discrepancy, L1 0.1640%, peak 34044 Pa (4.032% of range). |
| 613 | UnsaturatedPoroelasticCoupling | 通过 | paperProbe137.json + paperLaw137.json + paperFluid137.json. Paperboard roll at 293.15 K, 111 outputs over 90 days. Kelvin capillary pressure error 1.252 Pa. Water storage vs liquid plus ideal vapor 2.842e-14 kg/m3, cross-section integral increase 15.8436%. Unsaturated coupling, effective pressure vs atmospheric minus saturation times suction 1.252 Pa. Peak transferred pressure change 4.5133e+06 Pa. Solid pressure vs change in fluid pressure, max integrated absolute discrepancy normalized to peak integrated magnitude 0.4978% (<1%). Maximum local discrepancy 2.6709e+05 Pa. |
| 616 | FluidStructureInteractionPair | 通过 | pump137.json + pumpVolume137.json. Piezoelectric pump, fluid-solid pair 6/20, 201 samples over 1/12 s. Cumulative inlet/outlet 1.31611/1.31619 uL (0.0066% difference). Reintegrated signed surface flow by trapezoids, maximum history discrepancy normalized to final volume 0.5803%. |
| 627 | EmbeddedReinforcement | 通过 | rebar137.json + porousNodes137.json + bond137.json. Embedded bar 480 mm2, 208 GPa, edge 9. 31 steps. Peak accumulated slip 0.570376 mm. Peak bond strength 1 to 6 MPa. Perimeter times hardening stress vs cohesion, maximum residual 1.16e-10 N/m. |
| 633 | LayeredShellShellConnection | 通过 | bladeModes137.json. First six ordered eigenfrequencies of mixed shell blade 13.0225..181.1913 Hz. Maximum difference from fully layered reference 0.1336% (<0.5%). Separate conventional shell comparison 46.130%. Summed Ws vs twice Wk across active sections, relative residual across 18 modes 2.2e-09. |
