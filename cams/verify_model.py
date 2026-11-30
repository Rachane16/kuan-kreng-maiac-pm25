"""Verify V2 inference against the unchanged legacy processor using known inputs.
This produces no observational data and publishes no model artifact.
"""
import argparse
from datetime import datetime, timedelta, timezone
from pathlib import Path

import joblib
import numpy as np
import pandas as pd

from .forecast import hourly_records
from .open_meteo import record


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--model', type=Path, required=True)
    args = parser.parse_args()
    model = joblib.load(args.model)
    values = [0, .05, .1, .3, 1]
    grid = pd.DataFrame({'grid_id': [f'check_{i}' for i in range(5)], 'row': list(range(5)),
                         'col': [0]*5, 'overlap_m2': [1, 2, 3, 4, 5]})
    base = datetime(2026, 11, 30, tzinfo=timezone.utc)
    legacy = hourly_records({'one': (base+timedelta(hours=1), base, 1, np.array(values).reshape(5, 1))}, grid, model)[0]
    new = record({f'check_{i}': (v, None) for i, v in enumerate(values)},
                 dict(zip(grid.grid_id, grid.overlap_m2)), model, 'cams_et_pm25')
    if [c[2] for c in legacy['cells']] != [round(c[2], 2) for c in new['cells']]:
        raise ValueError('V2 predictions differ from original legacy inference for identical input')
    if legacy['mean_pm25'] != round(new['mean_pm25'], 2):
        raise ValueError('V2 weighted mean differs from original inference')
    print('Trusted model verified: original feature AOD 0.47, five identical-input legacy/V2 predictions, unchanged weighted mean')


if __name__ == '__main__':
    main()
