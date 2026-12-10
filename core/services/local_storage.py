from __future__ import annotations

import os
import shutil
from pathlib import Path

from django.conf import settings

from core.services.offline_tiles import get_tile_root


def _directory_size(path: Path) -> int:
    if path.is_symlink():
        return 0
    if path.is_file():
        size = path.stat().st_size
        for suffix in ('-wal', '-shm'):
            sidecar = Path(f'{path}{suffix}')
            if sidecar.is_file() and not sidecar.is_symlink():
                size += sidecar.stat().st_size
        return size
    if not path.is_dir():
        return 0

    size = 0
    for root, directories, filenames in os.walk(path, followlinks=False):
        directories[:] = [
            name for name in directories
            if not (Path(root) / name).is_symlink()
        ]
        for filename in filenames:
            file_path = Path(root) / filename
            if not file_path.is_symlink():
                size += file_path.stat().st_size
    return size


def get_storage_status() -> dict:
    database_path = Path(settings.DATABASES['default']['NAME']).expanduser().resolve()
    media_path = Path(settings.MEDIA_ROOT).expanduser().resolve()
    data_path = Path(os.environ.get('HERITAGE_DATA_DIR', settings.BASE_DIR)).expanduser().resolve()
    user_data_path = Path(
        os.environ.get('HERITAGE_USER_DATA_DIR')
        or (data_path.parent if data_path.name == 'data' else data_path)
    ).expanduser().resolve()
    paths = [
        ('数据库', database_path),
        ('媒体附件', media_path),
        ('离线地图', get_tile_root()),
        ('DEM 缓存', Path(settings.DEM_TILES_DIR).expanduser().resolve()),
        ('备份', Path(os.environ.get('HERITAGE_BACKUP_DIR', user_data_path / 'backups')).expanduser().resolve()),
        ('日志', Path(os.environ.get('HERITAGE_LOG_DIR', user_data_path / 'logs')).expanduser().resolve()),
        ('配置', Path(os.environ.get('HERITAGE_CONFIG_DIR', user_data_path / 'config')).expanduser().resolve()),
    ]
    rows = [
        {
            'name': name,
            'path': str(path),
            'exists': path.exists(),
            'size_bytes': _directory_size(path),
        }
        for name, path in paths
    ]
    disk = shutil.disk_usage(user_data_path)
    return {
        'desktop': settings.DESKTOP_MODE,
        'user_data_path': str(user_data_path),
        'items': rows,
        'total_bytes': sum(item['size_bytes'] for item in rows),
        'disk_total_bytes': disk.total,
        'disk_free_bytes': disk.free,
    }
