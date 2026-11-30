"""Bound only regenerable raw cache under this checkout; never touch published data."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
import shutil


def main():
    root = (Path(__file__).resolve().parents[1]/'data/raw').resolve()
    if not root.is_relative_to(Path(__file__).resolve().parents[1]):
        raise ValueError('Unexpected cache root')
    now = datetime.now(timezone.utc)
    for path in (root/'maiac').glob('*'):
        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', path.name):
            continue
        if datetime.fromisoformat(path.name).replace(tzinfo=timezone.utc) >= now-timedelta(days=4):
            continue
        target = path.resolve()
        if target.parent != (root/'maiac').resolve() or not target.is_relative_to(root):
            raise ValueError('Unsafe raw cache cleanup target')
        if target.is_dir():
            shutil.rmtree(target)
    for path in (root/'gfs').glob('gfs_*.grib2'):
        match = re.match(r'gfs_(\d{10})_', path.name)
        target = path.resolve()
        if match and datetime.strptime(match[1], '%Y%m%d%H').replace(tzinfo=timezone.utc) < now-timedelta(days=2):
            if target.parent != (root/'gfs').resolve() or not target.is_relative_to(root):
                raise ValueError('Unsafe GFS cache cleanup target')
            target.unlink()


if __name__ == '__main__':
    main()
