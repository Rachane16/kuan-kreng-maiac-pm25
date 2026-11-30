"""Contract tests use an explicit test predictor, never published scientific data."""
import copy
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cams.open_meteo import build, native_cells, publish, validate_response
from cams.gfs_wind import candidates, request_params


class TestPredictor:
    feature_names_in_ = ["AOD 0.47"]
    def predict(self, frame):
        return (frame["AOD 0.47"]**2*100).to_numpy()


class OpenMeteoTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 11, 30, 0, tzinfo=timezone.utc)
        self.cells = native_cells(Path(__file__).resolve().parents[1]/"data/boundaries/kkpsf_boundary.geojson")
        self.responses = [{"latitude": c["properties"]["latitude"], "longitude": c["properties"]["longitude"],
                           "utc_offset_seconds": 0, "hourly_units": {"aerosol_optical_depth": "", "pm2_5": "µg/m³"},
                           "hourly": {"time": [(self.now+timedelta(hours=h)).isoformat() for h in range(-24, 73)],
                                      "aerosol_optical_depth": [.1]*97, "pm2_5": [21]*97}} for c in self.cells]

    def test_native_grid_covers_exact_boundary(self):
        import geopandas as gpd
        import shapely
        boundary = gpd.read_file(Path(__file__).resolve().parents[1]/"data/boundaries/kkpsf_boundary.geojson").to_crs(32647).geometry.union_all()
        grid = gpd.GeoDataFrame.from_features(self.cells, crs=4326).to_crs(32647)
        self.assertEqual(len(self.cells), 5)
        self.assertLess(shapely.symmetric_difference(grid.geometry.union_all(), boundary).area, 1)

    def test_three_datasets_direct_is_not_transformed(self):
        observations = validate_response(self.responses, self.cells, self.now)
        result = build(observations, self.cells, TestPredictor(), self.now, "https://example.test")
        self.assertIsNone(result["model_run_time"])
        self.assertEqual(len(result["datasets"]["cams_et_pm25"]["hours"]), 97)
        self.assertAlmostEqual(result["datasets"]["cams_et_pm25"]["hours"][0]["mean_value"], 1)
        self.assertAlmostEqual(result["datasets"]["cams_direct_pm25"]["hours"][0]["mean_value"], 21)
        self.assertAlmostEqual(result["datasets"]["cams_aod550"]["hours"][0]["mean_value"], .1)

    def test_missing_aod_keeps_direct(self):
        for r in self.responses:
            r["hourly"]["aerosol_optical_depth"][0] = None
        result = build(validate_response(self.responses, self.cells, self.now), self.cells, TestPredictor(), self.now, "test")
        self.assertEqual(result["datasets"]["cams_et_pm25"]["hours"][0]["cells"], [])
        self.assertTrue(result["datasets"]["cams_direct_pm25"]["hours"][0]["cells"])

    def test_validation_rejects_shift_duplicate_units_and_missing_time(self):
        for mutation in (lambda r:r[0].update(latitude=8.9),
                         lambda r:r[0]["hourly_units"].update(pm2_5="mg/m³"),
                         lambda r:r[0]["hourly"]["time"].pop(),
                         lambda r:r[0]["hourly"]["aerosol_optical_depth"].__setitem__(0, -1)):
            records = copy.deepcopy(self.responses)
            mutation(records)
            with self.assertRaises(ValueError):
                validate_response(records, self.cells, self.now)

    def test_daily_nonlinearity_and_idempotent_atomic_publish(self):
        for r in self.responses:
            r["hourly"]["aerosol_optical_depth"] = [.1 if i%2 else .3 for i in range(97)]
        result = build(validate_response(self.responses, self.cells, self.now), self.cells, TestPredictor(), self.now, "test")
        self.assertAlmostEqual(result["datasets"]["cams_et_pm25"]["days"][0]["mean_value"], 4)
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp)/"cams.json"
            self.assertTrue(publish(result, target))
            result["retrieved_at_utc"] = (self.now+timedelta(minutes=30)).isoformat()
            self.assertFalse(publish(result, target))

    def test_noaa_requests_and_cycles(self):
        runs = candidates(self.now+timedelta(hours=7))
        self.assertEqual(runs[0].hour, 6)
        params = request_params(runs[0], 73, (98, 5, 103, 11))
        self.assertEqual(params["file"], "gfs.t06z.pgrb2.0p25.f073")
        self.assertEqual(params["lev_10_m_above_ground"], "on")


if __name__ == "__main__":
    unittest.main()
