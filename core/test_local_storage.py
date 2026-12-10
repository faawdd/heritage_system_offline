import os
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import SimpleTestCase, override_settings
from rest_framework.test import APIClient


class LocalStorageStatusApiTests(SimpleTestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.environment = patch.dict(os.environ, {
            'HERITAGE_DATA_DIR': str(self.root / 'data'),
            'HERITAGE_USER_DATA_DIR': str(self.root),
            'HERITAGE_UPLOAD_DIR': str(self.root / 'uploads'),
            'HERITAGE_TILE_DIR': str(self.root / 'map-tiles'),
            'HERITAGE_BACKUP_DIR': str(self.root / 'backups'),
            'HERITAGE_LOG_DIR': str(self.root / 'logs'),
            'HERITAGE_CONFIG_DIR': str(self.root / 'config'),
        })
        self.environment.start()
        self.settings_override = override_settings(
            DATABASES={
                'default': {
                    'ENGINE': 'django.db.backends.sqlite3',
                    'NAME': str(self.root / 'data' / 'database.sqlite3'),
                },
            },
            MEDIA_ROOT=str(self.root / 'uploads'),
            DEM_TILES_DIR=str(self.root / 'data' / 'dem_tiles'),
            DESKTOP_MODE=True,
        )
        self.settings_override.enable()
        self.client = APIClient()

    def tearDown(self):
        self.settings_override.disable()
        self.environment.stop()
        self.temp_dir.cleanup()

    def test_status_returns_paths_sizes_and_disk_capacity_for_management_admin(self):
        database_path = self.root / 'data' / 'database.sqlite3'
        database_path.parent.mkdir(parents=True)
        database_path.write_bytes(b'database')
        Path(f'{database_path}-wal').write_bytes(b'wal')
        media_path = self.root / 'uploads' / 'heritage_sipu' / 'photos'
        media_path.mkdir(parents=True)
        (media_path / 'cover.jpg').write_bytes(b'image-data')

        admin = User(username='storage-admin', is_active=True, is_staff=True, is_superuser=True)
        admin.pk = 1
        self.client.force_authenticate(admin)

        response = self.client.get('/api/v1/system/storage-status/')

        self.assertEqual(response.status_code, 200)
        data = response.data['data']
        self.assertEqual(data['user_data_path'], str(self.root))
        self.assertTrue(data['desktop'])
        self.assertGreater(data['disk_total_bytes'], 0)
        self.assertGreater(data['disk_free_bytes'], 0)
        items = {item['name']: item for item in data['items']}
        self.assertEqual(items['数据库']['path'], str(database_path))
        self.assertEqual(items['数据库']['size_bytes'], len(b'database') + len(b'wal'))
        self.assertEqual(items['媒体附件']['size_bytes'], len(b'image-data'))
        self.assertFalse(items['离线地图']['exists'])

    def test_status_requires_management_authentication(self):
        response = self.client.get('/api/v1/system/storage-status/')

        self.assertEqual(response.status_code, 401)
