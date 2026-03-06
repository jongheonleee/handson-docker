"""
container 모듈 테스트
"""
import unittest
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from minidocker.container import ContainerConfig, Container


class TestContainerConfig(unittest.TestCase):
    """컨테이너 설정 테스트"""

    def test_default_values(self):
        """기본값 확인"""
        config = ContainerConfig()
        self.assertEqual(config.image, "")
        self.assertEqual(config.command, [])
        self.assertEqual(config.network, "bridge")
        self.assertEqual(config.cpu_shares, 1024)
        self.assertEqual(config.working_dir, "/")
        self.assertFalse(config.detach)
        self.assertFalse(config.tty)

    def test_from_dict(self):
        """딕셔너리에서 설정 로드"""
        data = {
            "image": "ubuntu:20.04",
            "command": ["/bin/bash"],
            "memory_limit": 536870912,
            "cpu_limit": 0.5,
            "network": "host",
        }
        config = ContainerConfig.from_dict(data)

        self.assertEqual(config.image, "ubuntu:20.04")
        self.assertEqual(config.command, ["/bin/bash"])
        self.assertEqual(config.memory_limit, 536870912)
        self.assertEqual(config.cpu_limit, 0.5)
        self.assertEqual(config.network, "host")

    def test_to_dict(self):
        """설정을 딕셔너리로 변환"""
        config = ContainerConfig()
        config.image = "nginx:latest"
        config.port_mappings = ["8080:80"]

        data = config.to_dict()
        self.assertEqual(data["image"], "nginx:latest")
        self.assertEqual(data["port_mappings"], ["8080:80"])


class TestContainerIdGeneration(unittest.TestCase):
    """컨테이너 ID 생성 테스트"""

    def test_id_length(self):
        """ID 길이 확인"""
        container = Container()
        self.assertEqual(len(container.id), 64)

    def test_short_id(self):
        """짧은 ID 확인"""
        container = Container()
        self.assertEqual(len(container.short_id), 12)
        self.assertEqual(container.short_id, container.id[:12])

    def test_id_uniqueness(self):
        """ID 고유성 확인"""
        containers = [Container() for _ in range(100)]
        ids = [c.id for c in containers]
        self.assertEqual(len(set(ids)), 100)

    def test_custom_id(self):
        """커스텀 ID 사용"""
        custom_id = "a" * 64
        container = Container(container_id=custom_id)
        self.assertEqual(container.id, custom_id)


class TestContainerStatus(unittest.TestCase):
    """컨테이너 상태 테스트"""

    def test_initial_status(self):
        """초기 상태 확인"""
        container = Container()
        self.assertEqual(container.status, Container.STATUS_CREATED)

    def test_status_constants(self):
        """상태 상수 확인"""
        self.assertEqual(Container.STATUS_CREATED, "created")
        self.assertEqual(Container.STATUS_RUNNING, "running")
        self.assertEqual(Container.STATUS_PAUSED, "paused")
        self.assertEqual(Container.STATUS_STOPPED, "stopped")
        self.assertEqual(Container.STATUS_DEAD, "dead")


class TestContainerName(unittest.TestCase):
    """컨테이너 이름 생성 테스트"""

    def test_generate_name(self):
        """이름 생성 형식 확인"""
        container = Container()
        name = container._generate_name()

        # 형식: adjective_noun
        self.assertIn('_', name)
        parts = name.split('_')
        self.assertEqual(len(parts), 2)


if __name__ == '__main__':
    unittest.main()
