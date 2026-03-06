"""
registry.py - Docker Registry v2 API 클라이언트

Docker Hub에서 이미지를 가져오는(pull) 전체 과정을 구현합니다.

Docker Registry HTTP API v2 사양:
https://docs.docker.com/registry/spec/api/

이미지 풀 과정 (docker pull ubuntu:20.04):

1단계: 이미지 참조 해석
    ubuntu:20.04
    → registry: registry-1.docker.io
    → repository: library/ubuntu
    → tag: 20.04

2단계: 인증 토큰 획득
    GET https://registry-1.docker.io/v2/ → 401 Unauthorized
    WWW-Authenticate: Bearer realm="https://auth.docker.io/token",...
    GET https://auth.docker.io/token?service=...&scope=... → Bearer Token

3단계: 매니페스트 가져오기
    GET /v2/library/ubuntu/manifests/20.04
    → 매니페스트 리스트 (멀티 아키텍처)
    → 현재 아키텍처에 맞는 매니페스트 선택

4단계: 이미지 설정 다운로드
    GET /v2/library/ubuntu/blobs/sha256:config_digest
    → 이미지 설정 (CMD, ENV, WORKDIR 등)

5단계: 레이어 블롭 다운로드
    각 레이어에 대해:
    HEAD /v2/library/ubuntu/blobs/sha256:layer_digest → 이미 있는지 확인
    GET /v2/library/ubuntu/blobs/sha256:layer_digest → tar.gz 다운로드
    → 압축 해제 후 로컬 레이어로 저장

6단계: 로컬 이미지 등록
    이미지 매니페스트와 레이어를 로컬 저장소에 등록

아키텍처 다이어그램:
    ┌──────────────────────────────────────────────────────┐
    │                   docker pull                         │
    │                                                       │
    │  ┌─────────┐    ┌──────────────┐    ┌──────────────┐ │
    │  │  Auth   │───▶│  Registry    │───▶│   Storage    │ │
    │  │ Service │    │   API        │    │  (Local)     │ │
    │  └─────────┘    └──────────────┘    └──────────────┘ │
    │  auth.docker.io  registry-1.       /var/lib/docker/  │
    │                  docker.io          image/overlay2/   │
    │                                                       │
    │  1. 토큰 획득    2. 매니페스트     3. 블롭(레이어)     │
    │                     가져오기          다운로드 & 저장   │
    └──────────────────────────────────────────────────────┘
"""

import os
import sys
import json
import hashlib
import platform
from typing import Dict, List, Optional, Any, Tuple
from pathlib import Path
import re


# 기본 레지스트리 설정
DEFAULT_REGISTRY = "registry-1.docker.io"
DEFAULT_AUTH_URL = "https://auth.docker.io/token"
DEFAULT_NAMESPACE = "library"
DEFAULT_STORAGE_PATH = "/var/lib/minidocker"

# 미디어 타입 상수
MEDIA_TYPE_MANIFEST_V2 = "application/vnd.docker.distribution.manifest.v2+json"
MEDIA_TYPE_MANIFEST_LIST = "application/vnd.docker.distribution.manifest.list.v2+json"
MEDIA_TYPE_IMAGE_CONFIG = "application/vnd.docker.container.image.v1+json"
MEDIA_TYPE_LAYER_TAR_GZIP = "application/vnd.docker.image.rootfs.diff.tar.gzip"

# OCI 미디어 타입
OCI_MEDIA_TYPE_MANIFEST = "application/vnd.oci.image.manifest.v1+json"
OCI_MEDIA_TYPE_INDEX = "application/vnd.oci.image.index.v1+json"


def parse_image_reference(ref: str) -> Dict[str, str]:
    """
    도커 이미지 참조 문자열을 파싱

    Docker 이미지 참조 형식:
    [registry[:port]/][namespace/]name[:tag|@digest]

    파싱 규칙:
    1. '@'가 있으면 다이제스트 분리
    2. ':'가 있으면 태그 분리 (단, 레지스트리 포트와 구별)
    3. '/'가 있으면 레지스트리/네임스페이스 분리
    4. 네임스페이스가 없으면 'library' (Docker Hub 공식 이미지)
    5. 레지스트리가 없으면 'registry-1.docker.io'

    Examples:
        >>> parse_image_reference("ubuntu")
        {"registry": "registry-1.docker.io", "namespace": "library",
         "name": "ubuntu", "tag": "latest", ...}

        >>> parse_image_reference("myuser/myapp:v1.0")
        {"registry": "registry-1.docker.io", "namespace": "myuser",
         "name": "myapp", "tag": "v1.0", ...}

        >>> parse_image_reference("gcr.io/project/app:latest")
        {"registry": "gcr.io", "namespace": "project",
         "name": "app", "tag": "latest", ...}

    Args:
        ref: 이미지 참조 문자열

    Returns:
        파싱된 컴포넌트 딕셔너리
    """
    result = {
        "registry": DEFAULT_REGISTRY,
        "namespace": DEFAULT_NAMESPACE,
        "name": "",
        "tag": "latest",
        "digest": "",
        "repository": "",
    }

    # 다이제스트 분리 (@sha256:...)
    if '@' in ref:
        ref, result["digest"] = ref.rsplit('@', 1)

    # 태그 분리 (마지막 컴포넌트에서만)
    parts = ref.split('/')
    last_part = parts[-1]
    if ':' in last_part:
        # 레지스트리 포트가 아닌 태그인지 확인
        # 레지스트리는 첫 번째 부분에만 있고 '.'이 포함됨
        name_part, tag_part = last_part.rsplit(':', 1)
        parts[-1] = name_part
        result["tag"] = tag_part

    if len(parts) == 1:
        # 단순 이름: ubuntu
        result["name"] = parts[0]
    elif len(parts) == 2:
        first = parts[0]
        # 레지스트리인지 네임스페이스인지 판별
        # 레지스트리: '.'이 포함되거나 ':' 포함 (포트) 또는 'localhost'
        if '.' in first or ':' in first or first == 'localhost':
            result["registry"] = first
            result["name"] = parts[1]
        else:
            result["namespace"] = first
            result["name"] = parts[1]
    elif len(parts) >= 3:
        result["registry"] = parts[0]
        result["namespace"] = parts[1]
        result["name"] = '/'.join(parts[2:])

    # repository = namespace/name
    result["repository"] = f"{result['namespace']}/{result['name']}"

    return result


class RegistryAuth:
    """
    Docker Registry 인증 관리

    Docker Hub 인증 흐름 (Bearer Token):

    1. 클라이언트가 레지스트리에 요청
    2. 레지스트리가 401 + WWW-Authenticate 헤더 반환:
       WWW-Authenticate: Bearer realm="https://auth.docker.io/token",
                         service="registry.docker.io",
                         scope="repository:library/ubuntu:pull"
    3. 클라이언트가 realm URL에서 토큰 요청:
       GET https://auth.docker.io/token?
           service=registry.docker.io&
           scope=repository:library/ubuntu:pull
    4. 토큰 서비스가 JWT 토큰 반환
    5. 클라이언트가 토큰으로 레지스트리 API 호출:
       Authorization: Bearer <token>

    인증 방식:
    - 익명(anonymous): 공개 이미지 풀
    - 기본(basic): 사용자명/비밀번호 (docker login)
    - OAuth2: 서드파티 인증
    """

    def __init__(self, username: str = None, password: str = None):
        """
        Args:
            username: 레지스트리 사용자명 (docker login)
            password: 레지스트리 비밀번호
        """
        self.username = username
        self.password = password
        self.token: Optional[str] = None

    def parse_www_authenticate(self, header: str) -> Dict[str, str]:
        """
        WWW-Authenticate 헤더 파싱

        형식: Bearer realm="...",service="...",scope="..."

        Args:
            header: WWW-Authenticate 헤더 값

        Returns:
            파싱된 인증 파라미터 딕셔너리
        """
        params = {}

        # "Bearer " 제거
        if header.startswith("Bearer "):
            header = header[7:]

        # key="value" 쌍 파싱
        pattern = r'(\w+)="([^"]*)"'
        matches = re.findall(pattern, header)
        for key, value in matches:
            params[key] = value

        return params

    def build_scope(self, repository: str, action: str = "pull") -> str:
        """
        인증 스코프 생성

        Args:
            repository: 저장소 경로 (예: library/ubuntu)
            action: 요청 권한 (pull, push, pull,push)

        Returns:
            스코프 문자열 (예: "repository:library/ubuntu:pull")
        """
        return f"repository:{repository}:{action}"

    def set_token(self, token: str) -> None:
        """토큰 설정"""
        self.token = token

    def get_auth_header(self) -> Dict[str, str]:
        """
        인증 HTTP 헤더 생성

        Returns:
            Authorization 헤더 딕셔너리
        """
        if self.token:
            return {"Authorization": f"Bearer {self.token}"}
        return {}

    def get_token_url(self, realm: str, service: str, scope: str) -> str:
        """
        토큰 요청 URL 생성

        Args:
            realm: 토큰 서비스 URL
            service: 레지스트리 서비스 이름
            scope: 인증 스코프

        Returns:
            토큰 요청 URL
        """
        url = f"{realm}?service={service}&scope={scope}"
        if self.username and self.password:
            # Basic 인증 포함
            import base64
            creds = base64.b64encode(
                f"{self.username}:{self.password}".encode()
            ).decode()
            url += f"&account={self.username}"
        return url


class ImageManifest:
    """
    Docker Image Manifest

    매니페스트는 이미지의 구조를 설명합니다:
    - 어떤 레이어로 구성되어 있는지
    - 이미지 설정(config)은 무엇인지
    - 각 레이어의 다이제스트와 크기

    매니페스트 형식:
    1. Image Manifest V2 Schema 2 (단일 아키텍처):
       - config: 이미지 설정 블롭 참조
       - layers: 파일시스템 레이어 리스트

    2. Manifest List (멀티 아키텍처):
       - manifests: 각 플랫폼별 매니페스트 참조

    Content Addressable Storage:
    모든 블롭(레이어, 설정)은 SHA256 해시로 주소를 지정합니다.
    이를 통해 중복 제거(deduplication)가 가능합니다.

    예: ubuntu:20.04와 python:3.9-slim이 동일한 베이스 레이어를 공유하면
    해당 레이어는 한 번만 저장/다운로드됩니다.
    """

    def __init__(self, data: Dict[str, Any]):
        """
        Args:
            data: 매니페스트 JSON 데이터
        """
        self._data = data
        self.schema_version = data.get("schemaVersion", 2)
        self.media_type = data.get("mediaType", "")

    @property
    def is_manifest_list(self) -> bool:
        """매니페스트 리스트(멀티 아키텍처)인지 확인"""
        return (
            self.media_type == MEDIA_TYPE_MANIFEST_LIST or
            self.media_type == OCI_MEDIA_TYPE_INDEX or
            "manifests" in self._data
        )

    @property
    def config_digest(self) -> str:
        """이미지 설정 블롭 다이제스트"""
        config = self._data.get("config", {})
        return config.get("digest", "")

    @property
    def config_size(self) -> int:
        """이미지 설정 블롭 크기"""
        config = self._data.get("config", {})
        return config.get("size", 0)

    @property
    def layers(self) -> List[Dict[str, Any]]:
        """레이어 정보 리스트"""
        return self._data.get("layers", [])

    @property
    def total_size(self) -> int:
        """전체 이미지 크기 (설정 + 레이어)"""
        size = self.config_size
        for layer in self.layers:
            size += layer.get("size", 0)
        return size

    def get_layer_digests(self) -> List[str]:
        """모든 레이어의 다이제스트 리스트"""
        return [layer["digest"] for layer in self.layers]

    def get_platform_digest(self, architecture: str, os_name: str) -> Optional[str]:
        """
        매니페스트 리스트에서 특정 플랫폼의 다이제스트 반환

        Args:
            architecture: 아키텍처 (예: "amd64", "arm64")
            os_name: OS 이름 (예: "linux")

        Returns:
            매니페스트 다이제스트 또는 None
        """
        if not self.is_manifest_list:
            return None

        for manifest in self._data.get("manifests", []):
            plat = manifest.get("platform", {})
            if (plat.get("architecture") == architecture and
                    plat.get("os") == os_name):
                return manifest.get("digest")

        return None

    def to_dict(self) -> Dict[str, Any]:
        """매니페스트 데이터 반환"""
        return dict(self._data)


class RegistryClient:
    """
    Docker Registry v2 API 클라이언트

    이미지를 레지스트리에서 가져오고(pull) 올리는(push) 기능을 제공합니다.

    주요 API 엔드포인트:
    - GET /v2/                              → API 버전 확인
    - GET /v2/<name>/manifests/<reference>  → 매니페스트 가져오기
    - GET /v2/<name>/blobs/<digest>         → 블롭 다운로드
    - HEAD /v2/<name>/blobs/<digest>        → 블롭 존재 확인
    - POST /v2/<name>/blobs/uploads/        → 블롭 업로드 시작
    - PUT /v2/<name>/manifests/<reference>  → 매니페스트 업로드

    블롭 다운로드 최적화:
    - HEAD 요청으로 로컬에 이미 있는지 확인 (Content-Addressable)
    - Range 요청으로 이어받기 지원
    - 병렬 다운로드 가능
    """

    def __init__(self, registry: str = DEFAULT_REGISTRY,
                 storage_path: str = DEFAULT_STORAGE_PATH):
        """
        Args:
            registry: 레지스트리 주소
            storage_path: 로컬 저장소 경로
        """
        self.registry = registry
        self.storage_path = storage_path
        self.auth = RegistryAuth()
        self._api_base = f"https://{registry}/v2"

    def _build_api_url(self, repository: str, path: str) -> str:
        """
        API URL 생성

        Args:
            repository: 저장소 경로 (예: "library/ubuntu")
            path: API 경로 (예: "manifests/latest")

        Returns:
            전체 API URL
        """
        return f"{self._api_base}/{repository}/{path}"

    def _http_get(self, url: str, headers: Dict[str, str] = None,
                  stream: bool = False) -> Tuple[int, str, Dict[str, str]]:
        """
        HTTP GET 요청

        실제로는 urllib 또는 requests 라이브러리를 사용합니다.

        Args:
            url: 요청 URL
            headers: HTTP 헤더
            stream: 스트리밍 다운로드 여부

        Returns:
            (상태 코드, 응답 본문, 응답 헤더)
        """
        import urllib.request
        import urllib.error

        req_headers = headers or {}
        req_headers.update(self.auth.get_auth_header())

        try:
            req = urllib.request.Request(url, headers=req_headers)
            with urllib.request.urlopen(req) as response:
                body = response.read().decode('utf-8') if not stream else ""
                resp_headers = dict(response.headers)
                return response.status, body, resp_headers
        except urllib.error.HTTPError as e:
            return e.code, "", dict(e.headers) if e.headers else {}
        except Exception:
            return 0, "", {}

    def authenticate(self, repository: str) -> bool:
        """
        레지스트리 인증 수행

        1. /v2/ 에 요청하여 401을 받으면
        2. WWW-Authenticate 헤더에서 토큰 서비스 정보 추출
        3. 토큰 서비스에서 Bearer 토큰 획득

        Args:
            repository: 저장소 경로

        Returns:
            인증 성공 여부
        """
        # 1. /v2/에 요청
        status, body, headers = self._http_get(f"{self._api_base}/")

        if status == 200:
            return True  # 인증 불필요

        if status != 401:
            return False

        # 2. WWW-Authenticate 파싱
        www_auth = headers.get("Www-Authenticate", headers.get("www-authenticate", ""))
        if not www_auth:
            return False

        params = self.auth.parse_www_authenticate(www_auth)
        realm = params.get("realm", "")
        service = params.get("service", "")
        scope = self.auth.build_scope(repository, "pull")

        # 3. 토큰 획득
        token_url = self.auth.get_token_url(realm, service, scope)
        status, body, _ = self._http_get(token_url)

        if status == 200:
            try:
                token_data = json.loads(body)
                self.auth.set_token(token_data.get("token", ""))
                return True
            except json.JSONDecodeError:
                return False

        return False

    def get_manifest(self, repository: str, reference: str) -> ImageManifest:
        """
        이미지 매니페스트 가져오기

        GET /v2/<repository>/manifests/<reference>

        Args:
            repository: 저장소 경로 (예: "library/ubuntu")
            reference: 태그 또는 다이제스트

        Returns:
            ImageManifest 객체
        """
        url = self._build_api_url(repository, f"manifests/{reference}")

        # Accept 헤더로 원하는 매니페스트 형식 지정
        headers = {
            "Accept": ", ".join([
                MEDIA_TYPE_MANIFEST_V2,
                MEDIA_TYPE_MANIFEST_LIST,
                OCI_MEDIA_TYPE_MANIFEST,
                OCI_MEDIA_TYPE_INDEX,
            ])
        }

        status, body, _ = self._http_get(url, headers)

        if status != 200:
            raise RuntimeError(f"Failed to get manifest: HTTP {status}")

        data = json.loads(body)
        return ImageManifest(data)

    def check_blob_exists(self, repository: str, digest: str) -> bool:
        """
        블롭 존재 확인 (HEAD 요청)

        이미 로컬에 있는 레이어는 다시 다운로드하지 않기 위해 확인합니다.
        Content-Addressable Storage의 핵심 기능입니다.

        Args:
            repository: 저장소 경로
            digest: 블롭 다이제스트

        Returns:
            블롭 존재 여부
        """
        url = self._build_api_url(repository, f"blobs/{digest}")
        status, _, _ = self._http_get(url)
        return status == 200

    def download_blob(self, repository: str, digest: str,
                      output_path: str) -> str:
        """
        블롭 다운로드

        GET /v2/<repository>/blobs/<digest>

        다운로드 후 SHA256 검증을 수행합니다.
        해시가 일치하지 않으면 다운로드가 손상된 것입니다.

        Args:
            repository: 저장소 경로
            digest: 블롭 다이제스트 (sha256:...)
            output_path: 저장할 파일 경로

        Returns:
            다운로드된 파일 경로
        """
        url = self._build_api_url(repository, f"blobs/{digest}")

        import urllib.request
        import urllib.error

        headers = {}
        headers.update(self.auth.get_auth_header())

        os.makedirs(os.path.dirname(output_path), exist_ok=True)

        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req) as response:
                sha256 = hashlib.sha256()
                with open(output_path, 'wb') as f:
                    while True:
                        chunk = response.read(8192)
                        if not chunk:
                            break
                        f.write(chunk)
                        sha256.update(chunk)

                # 다이제스트 검증
                expected_hash = digest.replace("sha256:", "")
                actual_hash = sha256.hexdigest()

                if expected_hash != actual_hash:
                    os.remove(output_path)
                    raise RuntimeError(
                        f"Blob verification failed: "
                        f"expected {expected_hash}, got {actual_hash}"
                    )

            return output_path

        except urllib.error.HTTPError as e:
            raise RuntimeError(f"Failed to download blob: HTTP {e.code}")

    def pull(self, image_ref: str) -> Dict[str, Any]:
        """
        이미지 풀 (docker pull)

        전체 이미지 풀 과정을 실행합니다:
        1. 이미지 참조 파싱
        2. 인증
        3. 매니페스트 가져오기
        4. 레이어 다운로드
        5. 로컬 저장소에 등록

        Args:
            image_ref: 이미지 참조 (예: "ubuntu:20.04")

        Returns:
            풀 결과 정보 (이미지 ID, 다운로드된 레이어 등)
        """
        # 1. 이미지 참조 파싱
        ref = parse_image_reference(image_ref)
        repository = ref["repository"]
        reference = ref["digest"] or ref["tag"]

        print(f"Pulling {repository}:{reference}...")

        # 2. 인증
        if not self.authenticate(repository):
            print("Warning: Authentication failed, trying anonymous access")

        # 3. 매니페스트 가져오기
        manifest = self.get_manifest(repository, reference)

        # 매니페스트 리스트인 경우 현재 아키텍처 선택
        if manifest.is_manifest_list:
            arch = platform.machine()
            arch_map = {"x86_64": "amd64", "aarch64": "arm64", "armv7l": "arm"}
            target_arch = arch_map.get(arch, "amd64")

            digest = manifest.get_platform_digest(target_arch, "linux")
            if digest:
                manifest = self.get_manifest(repository, digest)

        # 4. 이미지 설정 다운로드
        config_path = os.path.join(
            self.storage_path, "blobs",
            manifest.config_digest.replace("sha256:", "sha256_")
        )
        if not os.path.exists(config_path):
            print(f"Pulling config {manifest.config_digest[:19]}...")
            self.download_blob(repository, manifest.config_digest, config_path)

        # 5. 레이어 다운로드
        layer_ids = []
        for i, layer_info in enumerate(manifest.layers):
            digest = layer_info["digest"]
            size = layer_info.get("size", 0)
            size_mb = size / (1024 * 1024)

            layer_path = os.path.join(
                self.storage_path, "blobs",
                digest.replace("sha256:", "sha256_")
            )

            if os.path.exists(layer_path):
                print(f"Layer {i + 1}/{len(manifest.layers)}: "
                      f"{digest[:19]} already exists")
            else:
                print(f"Layer {i + 1}/{len(manifest.layers)}: "
                      f"{digest[:19]} ({size_mb:.1f}MB)")
                self.download_blob(repository, digest, layer_path)

            layer_ids.append(digest)

        # 6. 로컬 이미지 등록
        from .image import Image, ImageLayer

        # 각 레이어를 로컬 레이어로 변환
        local_layer_ids = []
        for digest in layer_ids:
            layer_id = digest.replace("sha256:", "")[:64]
            layer = ImageLayer(layer_id, self.storage_path)

            if not os.path.exists(layer.diff_path):
                layer.create(command=f"FROM registry ({digest[:19]})")
                # tar.gz 압축 해제
                blob_path = os.path.join(
                    self.storage_path, "blobs",
                    digest.replace("sha256:", "sha256_")
                )
                if os.path.exists(blob_path):
                    import tarfile
                    try:
                        with tarfile.open(blob_path, 'r:*') as tar:
                            tar.extractall(layer.diff_path)
                    except (tarfile.TarError, Exception):
                        pass

            local_layer_ids.append(layer_id)

        # 이미지 생성
        image = Image(ref["name"], ref["tag"], self.storage_path)

        # 설정 로드
        config = {}
        if os.path.exists(config_path):
            with open(config_path) as f:
                try:
                    config = json.load(f).get("config", {})
                except json.JSONDecodeError:
                    pass

        image.create(local_layer_ids, config)

        print(f"Successfully pulled {ref['name']}:{ref['tag']}")

        return {
            "image": f"{ref['name']}:{ref['tag']}",
            "image_id": image.image_id,
            "layers": len(local_layer_ids),
            "total_size": manifest.total_size,
        }
