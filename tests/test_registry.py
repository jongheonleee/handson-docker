"""
registry 모듈 테스트 - Docker Registry v2 API 클라이언트

Docker Registry HTTP API v2 프로토콜을 테스트합니다.

이미지 풀 과정:
1. 인증 토큰 획득 (auth.docker.io)
2. 매니페스트 가져오기 (registry-1.docker.io)
3. 각 레이어 블롭 다운로드
4. 로컬에 레이어 저장
"""
import unittest
import sys
import os
import json
import tempfile
import shutil
from unittest.mock import patch, MagicMock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from minidocker.registry import (
    RegistryClient,
    RegistryAuth,
    ImageManifest,
    parse_image_reference,
    DEFAULT_REGISTRY,
    DEFAULT_NAMESPACE,
)


class TestParseImageReference(unittest.TestCase):
    """이미지 참조 파싱 테스트

    도커 이미지 참조 형식:
    [registry/][namespace/]name[:tag|@digest]
    """

    def test_simple_name(self):
        """단순 이름: ubuntu → docker.io/library/ubuntu:latest"""
        ref = parse_image_reference("ubuntu")
        self.assertEqual(ref["registry"], DEFAULT_REGISTRY)
        self.assertEqual(ref["namespace"], DEFAULT_NAMESPACE)
        self.assertEqual(ref["name"], "ubuntu")
        self.assertEqual(ref["tag"], "latest")

    def test_name_with_tag(self):
        """태그 포함: ubuntu:20.04"""
        ref = parse_image_reference("ubuntu:20.04")
        self.assertEqual(ref["name"], "ubuntu")
        self.assertEqual(ref["tag"], "20.04")

    def test_name_with_namespace(self):
        """네임스페이스 포함: myuser/myapp"""
        ref = parse_image_reference("myuser/myapp")
        self.assertEqual(ref["namespace"], "myuser")
        self.assertEqual(ref["name"], "myapp")
        self.assertEqual(ref["tag"], "latest")

    def test_full_reference(self):
        """전체 참조: registry.example.com/myns/myapp:v1.0"""
        ref = parse_image_reference("registry.example.com/myns/myapp:v1.0")
        self.assertEqual(ref["registry"], "registry.example.com")
        self.assertEqual(ref["namespace"], "myns")
        self.assertEqual(ref["name"], "myapp")
        self.assertEqual(ref["tag"], "v1.0")

    def test_digest_reference(self):
        """다이제스트 참조: ubuntu@sha256:abc123..."""
        ref = parse_image_reference("ubuntu@sha256:abc123def")
        self.assertEqual(ref["name"], "ubuntu")
        self.assertEqual(ref["digest"], "sha256:abc123def")

    def test_docker_hub_official(self):
        """Docker Hub 공식 이미지: library/nginx"""
        ref = parse_image_reference("library/nginx:alpine")
        self.assertEqual(ref["namespace"], "library")
        self.assertEqual(ref["name"], "nginx")
        self.assertEqual(ref["tag"], "alpine")

    def test_private_registry_with_port(self):
        """포트 포함 레지스트리: localhost:5000/myapp"""
        ref = parse_image_reference("localhost:5000/myapp:latest")
        self.assertEqual(ref["registry"], "localhost:5000")
        self.assertEqual(ref["name"], "myapp")

    def test_repository_property(self):
        """전체 저장소 경로: namespace/name"""
        ref = parse_image_reference("myuser/myapp:v2")
        self.assertEqual(ref["repository"], "myuser/myapp")


class TestRegistryAuth(unittest.TestCase):
    """레지스트리 인증 테스트

    Docker Hub 인증 흐름:
    1. registry-1.docker.io에 요청 → 401 Unauthorized + WWW-Authenticate 헤더
    2. WWW-Authenticate에서 토큰 서비스 URL 파싱
    3. auth.docker.io에서 Bearer 토큰 획득
    4. 토큰으로 레지스트리 API 호출
    """

    def test_auth_creation(self):
        """인증 객체 생성"""
        auth = RegistryAuth()
        self.assertIsNone(auth.token)
        self.assertIsNone(auth.username)

    def test_parse_www_authenticate(self):
        """WWW-Authenticate 헤더 파싱

        형식: Bearer realm="https://auth.docker.io/token",
              service="registry.docker.io",
              scope="repository:library/ubuntu:pull"
        """
        header = (
            'Bearer realm="https://auth.docker.io/token",'
            'service="registry.docker.io",'
            'scope="repository:library/ubuntu:pull"'
        )
        auth = RegistryAuth()
        params = auth.parse_www_authenticate(header)

        self.assertEqual(params["realm"], "https://auth.docker.io/token")
        self.assertEqual(params["service"], "registry.docker.io")
        self.assertEqual(params["scope"], "repository:library/ubuntu:pull")

    def test_build_scope(self):
        """인증 스코프 생성"""
        auth = RegistryAuth()
        scope = auth.build_scope("library/ubuntu", "pull")
        self.assertEqual(scope, "repository:library/ubuntu:pull")

    def test_token_management(self):
        """토큰 관리"""
        auth = RegistryAuth()
        auth.set_token("test-token-123")
        self.assertEqual(auth.token, "test-token-123")

    def test_auth_header(self):
        """인증 헤더 생성"""
        auth = RegistryAuth()
        auth.set_token("mytoken")
        header = auth.get_auth_header()
        self.assertEqual(header, {"Authorization": "Bearer mytoken"})


class TestImageManifest(unittest.TestCase):
    """이미지 매니페스트 테스트

    Docker Image Manifest v2:
    - mediaType: 매니페스트 형식
    - config: 이미지 설정 블롭 참조
    - layers: 파일시스템 레이어 블롭 리스트
    """

    def test_parse_manifest_v2(self):
        """v2 매니페스트 파싱"""
        manifest_data = {
            "schemaVersion": 2,
            "mediaType": "application/vnd.docker.distribution.manifest.v2+json",
            "config": {
                "mediaType": "application/vnd.docker.container.image.v1+json",
                "size": 1234,
                "digest": "sha256:config_digest_here"
            },
            "layers": [
                {
                    "mediaType": "application/vnd.docker.image.rootfs.diff.tar.gzip",
                    "size": 50000000,
                    "digest": "sha256:layer1_digest"
                },
                {
                    "mediaType": "application/vnd.docker.image.rootfs.diff.tar.gzip",
                    "size": 20000000,
                    "digest": "sha256:layer2_digest"
                },
            ]
        }

        manifest = ImageManifest(manifest_data)
        self.assertEqual(manifest.schema_version, 2)
        self.assertEqual(manifest.config_digest, "sha256:config_digest_here")
        self.assertEqual(len(manifest.layers), 2)

    def test_get_layer_digests(self):
        """레이어 다이제스트 목록"""
        manifest_data = {
            "schemaVersion": 2,
            "config": {"digest": "sha256:config"},
            "layers": [
                {"digest": "sha256:aaa", "size": 100},
                {"digest": "sha256:bbb", "size": 200},
                {"digest": "sha256:ccc", "size": 300},
            ]
        }

        manifest = ImageManifest(manifest_data)
        digests = manifest.get_layer_digests()
        self.assertEqual(digests, ["sha256:aaa", "sha256:bbb", "sha256:ccc"])

    def test_total_size(self):
        """전체 이미지 크기 계산"""
        manifest_data = {
            "schemaVersion": 2,
            "config": {"digest": "sha256:config", "size": 50},
            "layers": [
                {"digest": "sha256:a", "size": 100},
                {"digest": "sha256:b", "size": 200},
            ]
        }

        manifest = ImageManifest(manifest_data)
        self.assertEqual(manifest.total_size, 350)

    def test_manifest_list(self):
        """매니페스트 리스트 (멀티 아키텍처)

        하나의 태그가 여러 아키텍처 이미지를 가리킬 수 있음:
        - linux/amd64
        - linux/arm64
        - linux/arm/v7
        """
        manifest_list = {
            "schemaVersion": 2,
            "mediaType": "application/vnd.docker.distribution.manifest.list.v2+json",
            "manifests": [
                {
                    "mediaType": "application/vnd.docker.distribution.manifest.v2+json",
                    "digest": "sha256:amd64_digest",
                    "platform": {"architecture": "amd64", "os": "linux"}
                },
                {
                    "mediaType": "application/vnd.docker.distribution.manifest.v2+json",
                    "digest": "sha256:arm64_digest",
                    "platform": {"architecture": "arm64", "os": "linux"}
                },
            ]
        }

        manifest = ImageManifest(manifest_list)
        self.assertTrue(manifest.is_manifest_list)

        amd64 = manifest.get_platform_digest("amd64", "linux")
        self.assertEqual(amd64, "sha256:amd64_digest")

        arm64 = manifest.get_platform_digest("arm64", "linux")
        self.assertEqual(arm64, "sha256:arm64_digest")


class TestRegistryClient(unittest.TestCase):
    """레지스트리 클라이언트 테스트"""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_client_creation(self):
        """클라이언트 생성"""
        client = RegistryClient(storage_path=self.temp_dir)
        self.assertEqual(client.registry, DEFAULT_REGISTRY)

    def test_build_api_url(self):
        """API URL 생성"""
        client = RegistryClient(storage_path=self.temp_dir)
        url = client._build_api_url("library/ubuntu", "manifests/latest")
        self.assertIn("library/ubuntu", url)
        self.assertIn("manifests/latest", url)

    def test_build_blob_url(self):
        """블롭 다운로드 URL 생성"""
        client = RegistryClient(storage_path=self.temp_dir)
        url = client._build_api_url("library/ubuntu", "blobs/sha256:abc123")
        self.assertIn("blobs/sha256:abc123", url)

    @patch('minidocker.registry.RegistryClient._http_get')
    def test_get_manifest(self, mock_get):
        """매니페스트 가져오기 (모킹)"""
        mock_response = {
            "schemaVersion": 2,
            "config": {"digest": "sha256:config", "size": 100},
            "layers": [
                {"digest": "sha256:layer1", "size": 5000},
            ]
        }
        mock_get.return_value = (200, json.dumps(mock_response), {})

        client = RegistryClient(storage_path=self.temp_dir)
        manifest = client.get_manifest("library/ubuntu", "latest")

        self.assertIsInstance(manifest, ImageManifest)
        self.assertEqual(len(manifest.layers), 1)

    @patch('minidocker.registry.RegistryClient._http_get')
    def test_check_blob_exists(self, mock_get):
        """블롭 존재 확인 (HEAD 요청)"""
        mock_get.return_value = (200, "", {"content-length": "5000"})

        client = RegistryClient(storage_path=self.temp_dir)
        exists = client.check_blob_exists("library/ubuntu", "sha256:abc123")
        self.assertTrue(exists)

    @patch('minidocker.registry.RegistryClient._http_get')
    def test_check_blob_not_exists(self, mock_get):
        """블롭 미존재 확인"""
        mock_get.return_value = (404, "", {})

        client = RegistryClient(storage_path=self.temp_dir)
        exists = client.check_blob_exists("library/ubuntu", "sha256:nonexistent")
        self.assertFalse(exists)


if __name__ == '__main__':
    unittest.main()
