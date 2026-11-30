import json
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from maiac.backfill import backfill


class NRTCacheTests(unittest.TestCase):
    def test_unchanged_granule_does_not_repeat_inference(self):
        with TemporaryDirectory() as temp:
            root=Path(temp)
            (root/'maiac_pm25_2026-11-30.csv').write_text('existing')
            (root/'maiac_pm25_2026-11-30.json').write_text(json.dumps({'hdf_files':['nrt.hdf'],'status':'Available','available_cells':4}))
            with patch('maiac.backfill.tiles_for_boundary',return_value={'h27v08'}), patch('maiac.backfill.discover_range',return_value={}), patch('maiac.backfill.discover',return_value=['https://example.test/nrt.hdf']), patch('maiac.backfill.download_nrt',return_value=root/'nrt.hdf'), patch('maiac.backfill.process_files') as process:
                backfill(date(2026,11,30),date(2026,11,30),root/'boundary',root/'grid',root/'model',root/'raw',root,'test-token',force=True)
                process.assert_not_called()

    def test_standard_granule_replaces_provisional_output(self):
        with TemporaryDirectory() as temp:
            root=Path(temp)
            (root/'maiac_pm25_2026-11-30.csv').write_text('existing')
            (root/'maiac_pm25_2026-11-30.json').write_text(json.dumps({'hdf_files':['nrt.hdf'],'status':'Available','available_cells':4}))
            with patch('maiac.backfill.tiles_for_boundary',return_value={'h27v08'}), patch('maiac.backfill.discover_range',return_value={date(2026,11,30):['https://example.test/standard.hdf']}), patch('maiac.backfill.download_archive',return_value=root/'standard.hdf'), patch('maiac.backfill.process_files') as process:
                backfill(date(2026,11,30),date(2026,11,30),root/'boundary',root/'grid',root/'model',root/'raw',root,'test-token',force=True)
                process.assert_called_once()

if __name__=='__main__':unittest.main()
