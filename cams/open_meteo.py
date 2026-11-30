"""CAMS Global from Open-Meteo. ADS files remain immutable legacy datasets.

One request for the intersecting native cells, never 1,052 reporting points.
The API exposes retrieval/valid times, not the underlying CAMS model run.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import geopandas as gpd
import joblib
import numpy as np
import pandas as pd
import requests
from shapely.geometry import box, mapping

URL = "https://air-quality-api.open-meteo.com/v1/air-quality"
THAI = ZoneInfo("Asia/Bangkok")
FEATURE = "AOD 0.47"
DATASETS = ("cams_et_pm25", "cams_direct_pm25", "cams_aod550")


def utc(value):
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return result.replace(tzinfo=timezone.utc) if result.tzinfo is None else result.astimezone(timezone.utc)


def finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0


def native_cells(boundary: Path) -> list[dict]:
    shape = gpd.read_file(boundary).to_crs(4326).geometry.union_all()
    west, south, east, north = shape.bounds
    cells = []
    for iy in range(math.floor((south-.2)/.4), math.ceil((north+.2)/.4)+1):
        for ix in range(math.floor((west-.2)/.4), math.ceil((east+.2)/.4)+1):
            lat, lon = round(iy*.4, 1), round(ix*.4, 1)
            clip = shape.intersection(box(lon-.2, lat-.2, lon+.2, lat+.2))
            if clip.is_empty or clip.area == 0:
                continue
            weight = float(gpd.GeoSeries([clip], crs=4326).to_crs(32647).area.iloc[0])
            cells.append({"type": "Feature", "properties": {
                "grid_id": f"CAMS_{lat:.1f}_{lon:.1f}", "latitude": lat, "longitude": lon,
                "overlap_m2": weight, "resolution_degrees": .4}, "geometry": mapping(clip)})
    if not cells or len(cells) > 30:
        raise ValueError("Unexpected study-area CAMS native cell count")
    return cells


def fetch(cells, past_hours=24, session=None):
    session = session or requests.Session()
    params = {"latitude": ",".join(str(c["properties"]["latitude"]) for c in cells),
              "longitude": ",".join(str(c["properties"]["longitude"]) for c in cells),
              "hourly": "aerosol_optical_depth,pm2_5", "domains": "cams_global",
              "cell_selection": "nearest", "timezone": "GMT", "forecast_hours": 73,
              "past_hours": past_hours}
    for attempt in range(4):
        try:
            response = session.get(URL, params=params, timeout=90)
            response.raise_for_status()
            payload = response.json()
            if isinstance(payload, dict) and payload.get("error"):
                raise ValueError("Open-Meteo returned an API error")
            return payload if isinstance(payload, list) else [payload], response.url
        except (requests.RequestException, ValueError):
            if attempt == 3:
                raise
            time.sleep(2**attempt)


def validate_response(responses, cells, now, past_hours=24):
    if len(responses) != len(cells):
        raise ValueError("Multi-location response count differs from request")
    start = now.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
    wanted = {start+timedelta(hours=i) for i in range(-past_hours, 73)}
    seen, observations = set(), {}
    for response, cell in zip(responses, cells):
        p = cell["properties"]
        lat, lon = response.get("latitude"), response.get("longitude")
        if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in (lat, lon)):
            raise ValueError("Missing native response coordinates")
        if abs(lat-p["latitude"]) > .002 or abs(lon-p["longitude"]) > .002:
            raise ValueError("API returned a different native grid cell")
        key = (round(lat, 3), round(lon, 3))
        if key in seen:
            raise ValueError("Duplicate native cells returned by API")
        seen.add(key)
        units = response.get("hourly_units", {})
        if units.get("aerosol_optical_depth") not in ("", "dimensionless") or units.get("pm2_5") not in ("µg/m³", "μg/m³"):
            raise ValueError("Unexpected AOD or PM2.5 units")
        if response.get("utc_offset_seconds") != 0:
            raise ValueError("CAMS hourly timestamps must be UTC")
        h = response.get("hourly", {})
        times = [utc(t) for t in h.get("time", [])]
        if len(times) != len(set(times)) or times != sorted(times) or set(times) != wanted:
            raise ValueError("Incomplete/non-hourly rolling CAMS window")
        if any(len(h.get(name, [])) != len(times) for name in ("aerosol_optical_depth", "pm2_5")):
            raise ValueError("Hourly arrays differ in length")
        for t, aod, direct in zip(times, h["aerosol_optical_depth"], h["pm2_5"]):
            if aod is not None and (not finite(aod) or aod > 10):
                raise ValueError("Invalid AOD550")
            if direct is not None and not finite(direct):
                raise ValueError("Invalid direct PM2.5")
            observations.setdefault(t, {})[p["grid_id"]] = (aod, direct)
    return observations


def predict(model, values):
    if list(getattr(model, "feature_names_in_", [])) != [FEATURE]:
        raise ValueError("Trusted Extra Trees feature contract changed")
    result = np.asarray(model.predict(pd.DataFrame({FEATURE: values})), dtype=float)
    if result.shape != (len(values),) or not np.isfinite(result).all() or (result < 0).any():
        raise ValueError("Invalid trusted-model prediction")
    return result.tolist()


def record(observations, weights, model, dataset, **identity):
    cells = []
    for grid_id, (aod, direct) in observations.items():
        value = direct if dataset == "cams_direct_pm25" else aod
        if finite(value):
            cells.append([grid_id, aod, float(value)])
    if cells and dataset == "cams_et_pm25":
        for c, value in zip(cells, predict(model, [c[1] for c in cells])):
            c[2] = value
    mean = float(np.average([c[2] for c in cells], weights=[weights[c[0]] for c in cells])) if cells else None
    return {**identity, "status": "Available" if cells else "NoData", "available_cells": len(cells),
            "mean_pm25": mean, "mean_value": mean, "cells": cells,
            "forecast_base_time": None, "model_run_time": None}


def build(observations, cells, model, now, request_url, previous=None):
    weights = {c["properties"]["grid_id"]: c["properties"]["overlap_m2"] for c in cells}
    datasets = {}
    for dataset in DATASETS:
        hours = [record(values, weights, model, dataset, valid_time=t.isoformat()) for t, values in sorted(observations.items())]
        by_day = {}
        for t, values in observations.items():
            by_day.setdefault(t.astimezone(THAI).date().isoformat(), []).append((t, values))
        # Daily ET(mean AOD) is intentionally distinct from mean(ET hourly).
        days = {d["date"]: d for d in (previous or {}).get("datasets", {}).get(dataset, {}).get("days", [])}
        for day, entries in by_day.items():
            if len(entries) != 24:
                continue
            average = {}
            for grid_id in weights:
                pairs = [v.get(grid_id, (None, None)) for _, v in entries]
                aod = sum(p[0] for p in pairs)/24 if all(finite(p[0]) for p in pairs) else None
                direct = sum(p[1] for p in pairs)/24 if all(finite(p[1]) for p in pairs) else None
                average[grid_id] = (aod, direct)
            days[day] = record(average, weights, model, dataset, date=day, available_hours=24)
        cutoff = (now.astimezone(THAI).date()-timedelta(days=91)).isoformat()
        datasets[dataset] = {"dataset_id": dataset, "unit": "1" if dataset == "cams_aod550" else "µg/m³",
                             "aggregation": "ET(mean24h AOD550)" if dataset == "cams_et_pm25" else "mean24h",
                             "hours": hours, "days": [days[d] for d in sorted(days) if d >= cutoff]}
    return {"schema_version": 2, "provider": "Open-Meteo", "source_model": "CAMS Global",
            "model_run_time": None, "run_time_status": "not_exposed_by_provider",
            "retrieved_at_utc": now.isoformat(), "source_url": request_url,
            "native_resolution_degrees": .4, "native_time_step_hours": 3, "output_time_step_hours": 1,
            "aod_wavelength_nm": 550, "et_training_wavelength_nm": 470,
            "model_feature": FEATURE, "model_id": "Extra_Trees_model.pkl.aesgcm",
            "wavelength_note": "AOD550 used with original AOD470-trained model; transfer not independently validated",
            "grid": {"type": "FeatureCollection", "features": cells}, "grid_count": len(cells),
            "window_start_utc": min(observations).isoformat(), "window_end_utc": max(observations).isoformat(),
            "datasets": datasets}


def publish(payload, target):
    # Retrieval time alone must not create an unchanged-data commit.
    target = Path(target)
    old = json.loads(target.read_text(encoding="utf-8")) if target.exists() else {}
    content = lambda p: json.dumps({k: v for k, v in p.items() if k not in ("retrieved_at_utc", "retrieval_started_at_utc", "content_sha256")}, sort_keys=True, separators=(",", ":"))
    payload["content_sha256"] = hashlib.sha256(content(payload).encode()).hexdigest()
    if old and content(old) == content(payload):
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix(".tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False), encoding="utf-8")
    temp.replace(target)
    return True


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--boundary", type=Path, required=True)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=Path("docs/data/cams_v2.json"))
    parser.add_argument("--past-hours", type=int, default=24)
    args = parser.parse_args()
    if not 24 <= args.past_hours <= 92*24:
        raise ValueError("past-hours must be 24..2208")
    now = datetime.now(timezone.utc)
    cells = native_cells(args.boundary)
    responses, url = fetch(cells, args.past_hours)
    observations = validate_response(responses, cells, now, args.past_hours)
    model = joblib.load(args.model)  # Decrypted trusted original, available only in CI.
    previous = json.loads(args.output.read_text(encoding="utf-8")) if args.output.exists() else None
    payload = build(observations, cells, model, now, url, previous)
    payload['native_coordinate_mapping'] = [
        {'grid_id': c['properties']['grid_id'],
         'requested_latitude': c['properties']['latitude'], 'requested_longitude': c['properties']['longitude'],
         'returned_latitude': r['latitude'], 'returned_longitude': r['longitude']}
        for c, r in zip(cells, responses)]
    encrypted = Path(__file__).resolve().parents[1]/'models/Extra_Trees_model.pkl.aesgcm'
    if encrypted.exists():
        payload['model_artifact_sha256'] = hashlib.sha256(encrypted.read_bytes()).hexdigest()
    changed = publish(payload, args.output)
    print(f"Open-Meteo: {len(cells)} native cells, {len(observations)} UTC hours, changed={changed}")


if __name__ == "__main__":
    main()
