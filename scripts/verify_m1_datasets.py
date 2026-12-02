import os
import sys

import h5py
import numpy as np

TARGET_CASES = [
    ('re5k_wm_50steps.h5', 5001.0, 0.01982),
    ('re15k_wm_50steps.h5', 14999.0, 0.05944),
    ('re25k_wm_50steps.h5', 24999.0, 0.09907),
    ('re40k_wm_50steps.h5', 40000.0, 0.15852),
    ('re80k_wm_50steps.h5', 80000.0, 0.31704),
    ('re100k_wm_50steps.h5', 100000.0, 0.39630),
    ('re180k_true_wm_50steps.h5', 180000.0, 0.71334),
    ('re300k_wm_50steps.h5', 300000.0, 1.18890),
    ('re500k_wm_50steps.h5', 500000.0, 1.98150),
    ('re700k_wm_50steps.h5', 700000.0, 2.77410),
    ('re3m_wm_50steps.h5', 3000000.0, 11.88900),
]

DATASET_DIR = r"E:\cfd_3d\03_world_model_dataset"
summary = []

for fname, exp_re, exp_u0 in TARGET_CASES:
    p = os.path.join(DATASET_DIR, fname)
    if not os.path.isfile(p):
        print(f"[FAIL] Missing file: {p}")
        sys.exit(1)

    size_mb = os.path.getsize(p) / (1024 * 1024)

    with h5py.File(p, 'r') as f:
        dset = f['flow_fields']
        shape = dset.shape
        chunks = dset.chunks
        dtype = dset.dtype

        assert shape == (50, 6, 64, 96, 192), f"{fname} bad shape {shape}"
        assert chunks == (1, 6, 64, 96, 192), f"{fname} bad chunks {chunks}"
        assert dtype == np.float32, f"{fname} bad dtype {dtype}"

        # Check finite across first, middle, last steps
        for step_idx in [0, 25, 49]:
            frame = dset[step_idx]
            assert np.isfinite(frame).all(), f"{fname} non-finite at step {step_idx}"
            # Check cylinder interior invariant: solid mask == 1 implies u*, vc*, ws*, p* == 0
            solid = frame[5] == 1
            assert np.allclose(frame[0][solid], 0.0), f"{fname} non-zero u* in solid"
            assert np.allclose(frame[1][solid], 0.0), f"{fname} non-zero v* in solid"
            assert np.allclose(frame[2][solid], 0.0), f"{fname} non-zero w* in solid"
            assert np.allclose(frame[3][solid], 0.0), f"{fname} non-zero p* in solid"

        # Check attributes
        re_val = float(f.attrs['reynolds_number'])
        u0_val = float(f.attrs['u0_m_s'])
        d_val = float(f.attrs['cylinder_diameter_m'])

        re_err = abs(re_val - exp_re) / exp_re
        u0_err = abs(u0_val - exp_u0) / exp_u0
        assert re_err <= 0.01, f"{fname} Re mismatch: got {re_val}, expected {exp_re}"
        assert u0_err <= 0.01, f"{fname} U0 mismatch: got {u0_val}, expected {exp_u0}"
        assert d_val == 0.30, f"{fname} D mismatch: got {d_val}"

        summary.append({
            'file': fname,
            'size_mb': round(size_mb, 1),
            'shape': str(shape),
            're': re_val,
            'u0': u0_val,
            'status': 'VERIFIED_PASS'
        })

print(f"=== All {len(summary)} Target HDF5 Datasets Verified Successfully ===")
for s in summary:
    print(f"  {s['file']:28s} {s['size_mb']:6.1f} MB  Re={s['re']:9.1f}  U0={s['u0']:8.5f}  {s['status']}")
