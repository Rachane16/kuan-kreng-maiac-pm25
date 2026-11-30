"""NOAA GFS 0.25-degree 10 m U/V, one verified run per atomic snapshot."""
from __future__ import annotations

import argparse
import json
import math
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

from .open_meteo import publish

ENDPOINT = "https://nomads.ncep.noaa.gov/cgi-bin/filter_gfs_0p25.pl"
LISTING = "https://nomads.ncep.noaa.gov/pub/data/nccf/com/gfs/prod"


def candidates(now):
    start = now.replace(hour=(now.hour//6)*6, minute=0, second=0, microsecond=0)
    return [start-timedelta(hours=6*i) for i in range(8)]


def request_params(run, lead, bounds):
    west, south, east, north = bounds
    return {"dir": f"/gfs.{run:%Y%m%d}/{run:%H}/atmos", "file": f"gfs.t{run:%H}z.pgrb2.0p25.f{lead:03d}",
            "lev_10_m_above_ground": "on", "var_UGRD": "on", "var_VGRD": "on", "subregion": "",
            "leftlon": west, "rightlon": east, "bottomlat": south, "toplat": north}


def decode(path, run, lead):
    from eccodes import (codes_grib_new_from_file, codes_get, codes_get_array, codes_release)
    components, axes = {}, None
    with open(path, "rb") as stream:
        while (message := codes_grib_new_from_file(stream)) is not None:
            try:
                name = codes_get(message, "shortName")
                if name not in ("10u", "10v"):
                    raise ValueError("Unexpected field in NOAA wind subset")
                if name in components or codes_get(message, "typeOfLevel") != "heightAboveGround" or codes_get(message, "level") != 10:
                    raise ValueError("Wrong/duplicate GFS wind level")
                if codes_get(message, "units") not in ("m s**-1", "m/s"):
                    raise ValueError("Wrong GFS wind units")
                base = datetime.strptime(str(codes_get(message, "dataDate"))+f"{codes_get(message, 'dataTime'):04d}", "%Y%m%d%H%M").replace(tzinfo=timezone.utc)
                if base != run or int(codes_get(message, "endStep")) != lead:
                    raise ValueError("NOAA model run/forecast lead differs from request")
                if not all(abs(float(codes_get(message, k))-.25) < 1e-6 for k in ("iDirectionIncrementInDegrees", "jDirectionIncrementInDegrees")):
                    raise ValueError("GFS native resolution is not 0.25 degrees")
                lats = codes_get_array(message, "latitudes")
                lons = codes_get_array(message, "longitudes")
                values = codes_get_array(message, "values")
                latitudes = sorted({round(float(v), 6) for v in lats})
                longitudes = sorted({round(float(v), 6) for v in lons})
                grid_axes = (latitudes, longitudes)
                if axes is not None and axes != grid_axes:
                    raise ValueError("U/V grid axes differ")
                axes = grid_axes
                indexed = {(round(float(lat), 6), round(float(lon), 6)): float(v) for lat, lon, v in zip(lats, lons, values)}
                if len(indexed) != len(latitudes)*len(longitudes):
                    raise ValueError("GFS grid is incomplete")
                flat = [indexed[(lat, lon)] for lat in latitudes for lon in longitudes]
                if not all(math.isfinite(v) and abs(v) < 150 for v in flat):
                    raise ValueError("Invalid/missing GFS U/V")
                components[name] = [round(v, 3) for v in flat]
            finally:
                codes_release(message)
    if set(components) != {"10u", "10v"}:
        raise ValueError("Missing GFS U or V")
    return {"model_run_time": run.isoformat(), "forecast_hour": lead,
            "valid_time": (run+timedelta(hours=lead)).isoformat(),
            "u": components["10u"], "v": components["10v"]}, axes


def refresh(output, cache, bounds=(98, 5, 103, 11), now=None, session=None, pause=1.1):
    now = now or datetime.now(timezone.utc)
    session = session or requests.Session()
    anchor = now.replace(minute=0, second=0, microsecond=0)
    cache.mkdir(parents=True, exist_ok=True)
    # Check that the final lead exists; a cycle being uploaded cannot replace a complete run.
    chosen = None
    for run in candidates(now):
        first = int((anchor-run).total_seconds()/3600)
        last = first+72
        url = f"{LISTING}/gfs.{run:%Y%m%d}/{run:%H}/atmos/gfs.t{run:%H}z.pgrb2.0p25.f{last:03d}.idx"
        try:
            response = session.get(url, timeout=25)
            if response.status_code == 200 and ":UGRD:10 m above ground:" in response.text and ":VGRD:10 m above ground:" in response.text:
                chosen = (run, first, last)
                break
        except requests.RequestException:
            pass
        time.sleep(pause)
    if chosen is None:
        raise ValueError("No complete available GFS run; previous wind snapshot retained")
    run, first, last = chosen
    frames, axes = [], None
    for lead in range(first, last+1):
        tag = "_".join(str(v) for v in bounds)
        path = cache/f"gfs_{run:%Y%m%d%H}_{lead:03d}_{tag}.grib2"
        params = request_params(run, lead, bounds)
        if not path.exists():
            for attempt in range(4):
                try:
                    response = session.get(ENDPOINT, params=params, timeout=90)
                    response.raise_for_status()
                    if not response.content.startswith(b"GRIB") or not response.content.endswith(b"7777"):
                        raise ValueError("NOAA response is not a complete GRIB2 subset")
                    temp = path.with_suffix(".tmp")
                    temp.write_bytes(response.content)
                    temp.replace(path)
                    break
                except (requests.RequestException, ValueError):
                    if attempt == 3:
                        raise
                    time.sleep(2**attempt)
            time.sleep(pause)  # NOMADS requests must be paced, not submitted concurrently.
        frame, current_axes = decode(path, run, lead)
        if axes is not None and axes != current_axes:
            raise ValueError("GFS grid changed within a run")
        axes = current_axes
        frame["source_url"] = requests.Request("GET", ENDPOINT, params=params).prepare().url
        frames.append(frame)
        if len(frames) % 12 == 0:
            print(f"GFS decoded {len(frames)}/73 hourly frames", flush=True)
    latitudes, longitudes = axes
    payload = {"schema_version": 2, "dataset_id": "noaa_gfs_10m_wind", "provider": "NOAA NOMADS",
               "model_run_time": run.isoformat(), "retrieval_started_at_utc": now.isoformat(),
               "retrieved_at_utc": datetime.now(timezone.utc).isoformat(),
               "window_start_utc": anchor.isoformat(), "window_end_utc": (anchor+timedelta(hours=72)).isoformat(),
               "native_resolution_degrees": .25, "height_m": 10, "unit": "m/s",
               "row_order": "south_to_north", "column_order": "west_to_east", "flattening": "row_major",
               "latitudes": latitudes, "longitudes": longitudes, "bounds": list(bounds), "frames": frames,
               "interpolation": {"spatial": "bilinear_uv", "temporal": "linear_uv_no_extrapolation"},
               "transport_note": "10 m wind only; not a dispersion prediction"}
    publish(payload, output)
    print(f"GFS complete: run {run.isoformat()}, leads {first}..{last}, {len(latitudes)}x{len(longitudes)}", flush=True)
    return payload


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=Path("docs/data/wind_gfs.json"))
    parser.add_argument("--cache", type=Path, default=Path("data/raw/gfs"))
    parser.add_argument("--bounds", type=float, nargs=4, default=(98, 5, 103, 11))
    args = parser.parse_args()
    west, south, east, north = args.bounds
    if not (-180 <= west < east <= 180 and -80 <= south < north <= 80) or (east-west)*(north-south) > 400:
        raise ValueError("Use a regional domain of at most 400 square degrees")
    refresh(args.output, args.cache, tuple(args.bounds))


if __name__ == "__main__":
    main()
