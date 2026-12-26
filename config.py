#!/usr/bin/env python
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional


@dataclass(frozen=True)
class AlertThresholds:
    expiry_warning_days: int = 42
    expiry_critical_days: int = 14
    ibd_minutes: int = 60
    no_block_minutes: int = 60
    no_peers_minutes: int = 5
    difficulty_drop_percent: float = 50
    difficulty_lookback_blocks: Optional[int] = None  # Use the coin's blocks per day.
    free_space_warning_percent: float = 10
    free_space_critical_percent: float = 5
    # Record the file actually read at startup, even if it is later moved.
    source_path: Optional[Path] = field(default=None, compare=False)


DEFAULT_ALERTS = AlertThresholds()


def read_alerts(config_file, filename=None):
    """Keep viewer settings separate from the daemon's configuration."""
    path = (Path(filename).expanduser() if filename is not None
            else Path(config_file).with_suffix('.alerts.conf'))
    try:
        lines = path.read_text(encoding='utf-8-sig').splitlines()
    except FileNotFoundError:
        if filename is None:
            return DEFAULT_ALERTS
        raise
    except UnicodeError as error:
        raise ValueError(f'{path}: expected UTF-8 text') from error

    values = {}
    for number, line in enumerate(lines, 1):
        line = line.partition('#')[0].strip()
        if not line:
            continue
        where = f'{path}:{number}'
        key, separator, raw = line.partition('=')
        key = key.strip()
        if not separator or not key:
            raise ValueError(f'{where}: expected name=value')
        if key == 'source_path' or key not in vars(DEFAULT_ALERTS):
            raise ValueError(f'{where}: unknown alert setting {key!r}')
        if key in values:
            raise ValueError(f'{where}: duplicate alert setting {key!r}')
        percent = key.endswith('_percent')
        try:
            value = float(raw) if percent else int(raw)
            if not value > 0 or (percent and value > 100):
                raise ValueError
        except ValueError:
            expected = 'a percentage greater than 0 and at most 100' if percent else 'a positive integer'
            raise ValueError(f'{where}: {key} must be {expected}') from None
        values[key] = value

    thresholds = AlertThresholds(**values, source_path=path.absolute())
    if thresholds.expiry_critical_days > thresholds.expiry_warning_days:
        raise ValueError(f'{path}: expiry_critical_days must not exceed expiry_warning_days')
    if thresholds.free_space_critical_percent > thresholds.free_space_warning_percent:
        raise ValueError(f'{path}: free_space_critical_percent must not exceed free_space_warning_percent')
    return thresholds


# thanks go to wumpus / laanwj
def read_file(filename):
    f = open(filename)
    try:
        cfg = {}
        for line in f:
            line = line.strip()
            if line and not line.startswith("#"):
                try:
                    # replace maintains compatibility with older config files
                    (key, value) = line.replace(' = ','=').split('=', 1)
                    cfg[key] = value
                except ValueError:
                    pass # Happens when line has no '=', ignore
    finally:
        f.close()
    return cfg
