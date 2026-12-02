import os

import psutil


def main():
    cpu = psutil.cpu_percent(interval=1)
    mem = psutil.virtual_memory()
    disk = psutil.disk_usage('E:\\')

    print("=" * 60)
    print(f"CPU Total: {cpu}% across {psutil.cpu_count(logical=True)} logical cores")
    print(f"RAM: Used {mem.used/(1024**3):.2f} GB / {mem.total/(1024**3):.2f} GB ({mem.percent}%), Available: {mem.available/(1024**3):.2f} GB")
    print(f"Disk E: Free {disk.free/(1024**3):.2f} GB / {disk.total/(1024**3):.2f} GB ({disk.percent}% used)")
    print("=" * 60)

    comsols = []
    pythons = []
    for p in psutil.process_iter(['pid', 'name', 'cpu_percent', 'memory_info']):
        try:
            name = p.info['name'].lower()
            if 'comsol' in name:
                comsols.append(p)
            elif 'python' in name:
                pythons.append(p)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass

    print(f"Active COMSOL processes: {len(comsols)}")
    comsol_mem = sum(p.info['memory_info'].rss for p in comsols) / (1024**3)
    print(f"Total COMSOL RAM: {comsol_mem:.2f} GB")

    print("\n--- Worker Slice Generation Progress ---")
    total_txt = 0
    total_mb = 0
    for i in range(1, 15):
        wdir = f"E:/comsol_scratch_w{i}"
        if not os.path.exists(wdir):
            continue
        all_files = os.listdir(wdir)
        txts = [f for f in all_files if f.endswith('.txt')]
        h5s = [f for f in all_files if f.endswith('.h5')]
        size_mb = sum(os.path.getsize(os.path.join(wdir, f)) for f in txts) / (1024 * 1024) if txts else 0
        total_txt += len(txts)
        total_mb += size_mb
        h5_info = f" [H5: {h5s[0]} ({os.path.getsize(os.path.join(wdir, h5s[0]))/(1024*1024):.1f} MB)]" if h5s else ""
        print(f"Worker {i:02d} ({wdir}): {len(txts):3d} txt slices ({size_mb:6.1f} MB){h5_info}")

    print(f"TOTAL txt slices currently on disk: {total_txt} ({total_mb/1024:.2f} GB)")
    print("=" * 60)

if __name__ == '__main__':
    main()
