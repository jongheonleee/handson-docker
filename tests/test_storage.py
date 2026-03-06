"""
storage (Volume) 모듈 테스트 - 영속 스토리지 관리

도커 볼륨의 3가지 유형:
1. Named Volume: docker volume create mydata → /var/lib/docker/volumes/mydata/
2. Bind Mount: docker run -v /host/path:/container/path
3. tmpfs Mount: docker run --tmpfs /tmp (메모리 기반, 비영속)
"""
import unittest
import sys
import os
import tempfile
import shutil
import json

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from minidocker.storage import (
    Volume,
    VolumeManager,
    VolumeDriver,
    LocalVolumeDriver,
    BindMount,
    TmpfsMount,
    parse_volume_spec,
)


class TestVolume(unittest.TestCase):
    """볼륨 객체 테스트"""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_volume_creation(self):
        """볼륨 생성"""
        vol = Volume("test_vol", self.temp_dir)
        vol.create()
        self.assertTrue(os.path.exists(vol.data_path))
        self.assertTrue(os.path.exists(vol.metadata_path))

    def test_volume_metadata(self):
        """볼륨 메타데이터 저장/로드"""
        vol = Volume("test_vol", self.temp_dir)
        vol.create(labels={"app": "web", "env": "dev"})

        metadata = vol.get_metadata()
        self.assertEqual(metadata["name"], "test_vol")
        self.assertEqual(metadata["driver"], "local")
        self.assertIn("created_at", metadata)
        self.assertEqual(metadata["labels"]["app"], "web")

    def test_volume_data_path(self):
        """볼륨 데이터 경로"""
        vol = Volume("mydata", self.temp_dir)
        expected = os.path.join(self.temp_dir, "volumes", "mydata", "_data")
        self.assertEqual(vol.data_path, expected)

    def test_volume_inspect(self):
        """볼륨 상세 정보 (docker volume inspect)"""
        vol = Volume("test_vol", self.temp_dir)
        vol.create()

        info = vol.inspect()
        self.assertEqual(info["Name"], "test_vol")
        self.assertEqual(info["Driver"], "local")
        self.assertIn("Mountpoint", info)
        self.assertIn("CreatedAt", info)
        self.assertIn("Labels", info)
        self.assertIn("Scope", info)
        self.assertEqual(info["Scope"], "local")

    def test_volume_remove(self):
        """볼륨 삭제"""
        vol = Volume("test_vol", self.temp_dir)
        vol.create()
        self.assertTrue(os.path.exists(vol.volume_path))

        vol.remove()
        self.assertFalse(os.path.exists(vol.volume_path))

    def test_volume_in_use_check(self):
        """사용 중인 볼륨 확인"""
        vol = Volume("test_vol", self.temp_dir)
        vol.create()
        self.assertFalse(vol.is_in_use())

        # 컨테이너 참조 추가
        vol.add_container_ref("container123")
        self.assertTrue(vol.is_in_use())

    def test_volume_remove_in_use_fails(self):
        """사용 중인 볼륨 삭제 실패"""
        vol = Volume("test_vol", self.temp_dir)
        vol.create()
        vol.add_container_ref("container123")

        with self.assertRaises(RuntimeError):
            vol.remove()

    def test_volume_force_remove(self):
        """사용 중인 볼륨 강제 삭제"""
        vol = Volume("test_vol", self.temp_dir)
        vol.create()
        vol.add_container_ref("container123")

        vol.remove(force=True)
        self.assertFalse(os.path.exists(vol.volume_path))


class TestVolumeManager(unittest.TestCase):
    """볼륨 매니저 테스트"""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.manager = VolumeManager(self.temp_dir)

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_create_volume(self):
        """볼륨 생성 (docker volume create)"""
        vol = self.manager.create("mydata")
        self.assertEqual(vol.name, "mydata")
        self.assertTrue(os.path.exists(vol.data_path))

    def test_create_volume_with_labels(self):
        """레이블 포함 볼륨 생성"""
        vol = self.manager.create("mydata", labels={"env": "prod"})
        metadata = vol.get_metadata()
        self.assertEqual(metadata["labels"]["env"], "prod")

    def test_list_volumes(self):
        """볼륨 목록 (docker volume ls)"""
        self.manager.create("vol1")
        self.manager.create("vol2")
        self.manager.create("vol3")

        volumes = self.manager.list()
        names = [v["name"] for v in volumes]
        self.assertIn("vol1", names)
        self.assertIn("vol2", names)
        self.assertIn("vol3", names)

    def test_get_volume(self):
        """볼륨 조회"""
        self.manager.create("mydata")
        vol = self.manager.get("mydata")
        self.assertEqual(vol.name, "mydata")

    def test_get_nonexistent_volume(self):
        """존재하지 않는 볼륨 조회"""
        with self.assertRaises(KeyError):
            self.manager.get("nonexistent")

    def test_remove_volume(self):
        """볼륨 삭제 (docker volume rm)"""
        self.manager.create("mydata")
        self.manager.remove("mydata")

        with self.assertRaises(KeyError):
            self.manager.get("mydata")

    def test_prune_volumes(self):
        """미사용 볼륨 정리 (docker volume prune)"""
        self.manager.create("vol1")
        vol2 = self.manager.create("vol2")
        vol2.add_container_ref("container1")
        self.manager.create("vol3")

        removed = self.manager.prune()
        self.assertEqual(len(removed), 2)  # vol1, vol3만 삭제
        self.assertIn("vol1", removed)
        self.assertIn("vol3", removed)

        # vol2는 남아있어야 함
        vol = self.manager.get("vol2")
        self.assertEqual(vol.name, "vol2")

    def test_duplicate_volume_name(self):
        """중복 이름 볼륨 생성 실패"""
        self.manager.create("mydata")
        with self.assertRaises(ValueError):
            self.manager.create("mydata")


class TestParseVolumeSpec(unittest.TestCase):
    """볼륨 스펙 파싱 테스트"""

    def test_named_volume(self):
        """named volume: mydata:/app/data"""
        result = parse_volume_spec("mydata:/app/data")
        self.assertEqual(result["type"], "volume")
        self.assertEqual(result["source"], "mydata")
        self.assertEqual(result["target"], "/app/data")
        self.assertEqual(result["mode"], "rw")

    def test_bind_mount(self):
        """bind mount: /host/path:/container/path"""
        result = parse_volume_spec("/host/path:/container/path")
        self.assertEqual(result["type"], "bind")
        self.assertEqual(result["source"], "/host/path")
        self.assertEqual(result["target"], "/container/path")

    def test_bind_mount_readonly(self):
        """읽기 전용 바인드 마운트: /host:/container:ro"""
        result = parse_volume_spec("/host/path:/container/path:ro")
        self.assertEqual(result["type"], "bind")
        self.assertEqual(result["mode"], "ro")

    def test_anonymous_volume(self):
        """익명 볼륨: /container/path"""
        result = parse_volume_spec("/container/path")
        self.assertEqual(result["type"], "anonymous")
        self.assertEqual(result["target"], "/container/path")

    def test_windows_bind_mount(self):
        """Windows 스타일 바인드 마운트: C:\\Users\\data:/app/data"""
        result = parse_volume_spec("C:\\Users\\data:/app/data")
        self.assertEqual(result["type"], "bind")
        self.assertEqual(result["source"], "C:\\Users\\data")
        self.assertEqual(result["target"], "/app/data")


class TestBindMount(unittest.TestCase):
    """바인드 마운트 테스트"""

    def test_bind_mount_creation(self):
        """바인드 마운트 객체 생성"""
        bm = BindMount("/host/data", "/container/data")
        self.assertEqual(bm.source, "/host/data")
        self.assertEqual(bm.target, "/container/data")
        self.assertFalse(bm.readonly)

    def test_bind_mount_readonly(self):
        """읽기 전용 바인드 마운트"""
        bm = BindMount("/host/data", "/container/data", readonly=True)
        self.assertTrue(bm.readonly)

    def test_bind_mount_flags(self):
        """마운트 플래그 생성"""
        bm = BindMount("/host/data", "/container/data")
        flags = bm.get_mount_flags()
        # MS_BIND | MS_REC = 4096 | 16384
        self.assertTrue(flags & 4096)  # MS_BIND
        self.assertTrue(flags & 16384)  # MS_REC

    def test_bind_mount_readonly_flags(self):
        """읽기 전용 마운트 플래그"""
        bm = BindMount("/host/data", "/container/data", readonly=True)
        flags = bm.get_mount_flags()
        self.assertTrue(flags & 1)  # MS_RDONLY


class TestTmpfsMount(unittest.TestCase):
    """tmpfs 마운트 테스트"""

    def test_tmpfs_creation(self):
        """tmpfs 마운트 생성"""
        tm = TmpfsMount("/tmp", size="100m")
        self.assertEqual(tm.target, "/tmp")
        self.assertEqual(tm.size, "100m")

    def test_tmpfs_mount_options(self):
        """tmpfs 마운트 옵션"""
        tm = TmpfsMount("/tmp", size="64m", mode="1777")
        opts = tm.get_mount_options()
        self.assertIn("size=64m", opts)
        self.assertIn("mode=1777", opts)

    def test_tmpfs_default_mode(self):
        """tmpfs 기본 모드"""
        tm = TmpfsMount("/tmp")
        opts = tm.get_mount_options()
        self.assertIn("mode=1777", opts)


class TestLocalVolumeDriver(unittest.TestCase):
    """로컬 볼륨 드라이버 테스트"""

    def test_driver_name(self):
        """드라이버 이름"""
        driver = LocalVolumeDriver()
        self.assertEqual(driver.name, "local")

    def test_driver_create(self):
        """드라이버로 볼륨 생성"""
        temp_dir = tempfile.mkdtemp()
        try:
            driver = LocalVolumeDriver()
            path = driver.create("test_vol", temp_dir)
            self.assertTrue(os.path.exists(path))
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)


if __name__ == '__main__':
    unittest.main()
