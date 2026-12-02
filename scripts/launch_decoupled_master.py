import subprocess


def launch():
    cmd = [
        r"C:\ProgramData\Anaconda3\python.exe",
        "-u",
        r"E:\cfd_3d\scripts\batch_extract_11way_max_throughput.py",
        "--output-dir", r"E:\cfd_3d\03_world_model_dataset",
        "--batch-size", "100",
        "--progress-file", r"E:\cfd_3d\03_world_model_dataset\extraction_progress.md"
    ]
    log_path = r"E:\cfd_3d\03_world_model_dataset\logs\batch_extract_11way_master.log"
    log_file = open(log_path, "w", encoding="utf-8")

    DETACHED_PROCESS = 0x00000008
    CREATE_NEW_PROCESS_GROUP = 0x00000200

    p = subprocess.Popen(
        cmd,
        cwd=r"E:\cfd_3d\scripts",
        stdout=log_file,
        stderr=subprocess.STDOUT,
        creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP,
        close_fds=True
    )
    print(f"SUCCESSFULLY_LAUNCHED_PID: {p.pid}")

if __name__ == "__main__":
    launch()
