# V2 public snapshots

Legacy `cams_history.json`, `cams_forecast.json` and `cams_grid.geojson` remain ADS products.
They are not relabeled as Open-Meteo. NASA MAIAC Standard/NRT stays in `history.json`.

`cams_v2.json` is an atomic publication with schema_version=2:

- Native clipped grid: 0.4° CAMS Global, actual intersection area in EPSG:32647.
- `datasets.cams_et_pm25`: original encrypted Extra Trees model, unchanged feature `AOD 0.47`, input AOD550.
- `datasets.cams_direct_pm25`: API `pm2_5`, µg/m³, never passed through ET.
- `datasets.cams_aod550`: API `aerosol_optical_depth`, dimensionless 550 nm.
- Each dataset contains `hours` with UTC valid_time and `days` with Thai date.
- `cells=[native_grid_id,aod550_or_null,value]`; missing values are absent cells, not invented zeroes.
- Every hourly output covers current UTC hour through +72h inclusive, plus at least 24 preceding hours.
- Native time step is 3h; provider output step is 1h. This does not increase native spatial resolution.
- Daily rows require all 24 hours for each cell. ET daily = ET(mean AOD); not mean(hourly ET).
- Complete Open-Meteo daily rows accumulate for 92 days. Older ADS history remains separate and is labeled in the frontend.
- model_run_time=null because the endpoint does not expose it. Retrieval time is never a substitute.
- The AOD470→550 wavelength transfer has user approval but no new independent calibration/validation.

`wind_gfs.json` is a separate atomic snapshot:

- NOAA NOMADS native GFS 0.25°, 10 m UGRD/VGRD, m/s; regional domain configurable (default 98..103°E, 5..11°N).
- Exactly 73 consecutive hourly valid times, all from one verified 00/06/12/18 UTC run.
- Latest candidate is accepted only when its requested final forecast lead is available in NOAA's index.
- `latitudes` ascending south→north; `longitudes` ascending west→east; row-major U/V arrays.
- Every frame records model_run_time, forecast_hour, valid_time and exact NOAA subset URL.
- Validate GRIB units, level, grid increment, base time, lead, U/V pairing and array dimensions before publication.
- Bilinear interpolation is on U and V. Temporal interpolation is only between adjacent hours of the same run, with no extrapolation.
- Meteorological direction is FROM: atan2(-u,-v), normalized to [0,360). Calm (<0.05 m/s) has no direction.

Failures leave the previous file and its original timestamps untouched. Data hash comparison ignores only retrieval time;
unchanged values/window do not generate commits. Raw NOAA requests are paced and cached; missing frames never produce a partially replaced snapshot.

The V2 validation workflow runs on `codex/platform-v2`, decrypts the existing model only in CI and publishes only public-data evidence artifacts.
The production workflow is guarded to main. Its proposed schedule checks CAMS/GFS every 30 minutes and MAIAC every hour.
No production migration occurs merely by pushing a development branch.

Phase 2 can consume UTC hourly U/V, native grid, run/lead, units and clipped areas. It still needs emissions in rate units,
injection height, vertical meteorology, deposition, turbulence and validation. A 10 m vector field alone is not a smoke-dispersion model.
