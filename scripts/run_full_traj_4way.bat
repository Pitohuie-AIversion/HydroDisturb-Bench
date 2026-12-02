@echo off
setlocal
cd /d E:\cfd_3d\scripts
"C:\ProgramData\Anaconda3\python.exe" -u "E:\cfd_3d\scripts\batch_extract_full_traj_4way.py" >> "E:\cfd_3d\03_world_model_dataset\logs\batch_extract_full_traj_master.log" 2>&1
