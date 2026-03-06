"""
storage.py - 도커 볼륨(Volume) 관리 구현

도커의 데이터 영속성은 3가지 방법으로 구현됩니다:

1. Named Volumes (명명된 볼륨)
   - docker volume create mydata
   - docker run -v mydata:/app/data
   - 저장 위치: /var/lib/docker/volumes/mydata/_data/
   - 도커가 관리하며, 컨테이너 삭제 후에도 유지
   - 가장 권장되는 방식

2. Bind Mounts (바인드 마운트)
   - docker run -v /host/path:/container/path
   - 호스트의 특정 디렉토리를 컨테이너에 연결
   - 개발 환경에서 소스 코드 공유에 유용
   - 호스트 파일시스템에 직접 접근하므로 보안 주의 필요

3. tmpfs Mounts (임시 파일시스템)
   - docker run --tmpfs /tmp
   - 메모리에 저장되므로 매우 빠름
   - 컨테이너 종료 시 데이터 사라짐
   - 민감한 데이터 임시 저장에 적합

볼륨 아키텍처:
    ┌──────────────────────────────────┐
    │         Container                │
    │                                  │
    │  /app/data ──── Named Volume     │ → /var/lib/docker/volumes/mydata/_data
    │  /src     ──── Bind Mount       │ → /home/user/project/src
    │  /tmp     ──── tmpfs            │ → RAM (메모리)
    │  /var/log ──── Named Volume     │ → /var/lib/docker/volumes/logs/_data
    │                                  │
    └──────────────────────────────────┘

볼륨 드라이버 플러그인 시스템:
    도커는 플러그인 방식으로 다양한 스토리지 백엔드를 지원:
    - local: 로컬 파일시스템 (기본)
    - nfs: NFS 원격 마운트
    - aws-ebs: AWS EBS 볼륨
    - azure-file: Azure File Storage
    - portworx: 분산 스토리지
"""

import os
import json
import shutil
from datetime import datetime
from typing import Dict, List, Optional, Any
from pathlib import Path


DEFAULT_STORAGE_PATH = "/var/lib/minidocker"


class VolumeDriver:
    """
    볼륨 드라이버 기본 클래스

    도커는 플러그인 시스템을 통해 다양한 스토리지 백엔드를 지원합니다.
    각 드라이버는 이 인터페이스를 구현합니다.
    """

    @property
    def name(self) -> str:
        raise NotImplementedError

    def create(self, volume_name: str, base_path: str, **options) -> str:
        """볼륨 생성, 데이터 디렉토리 경로 반환"""
        raise NotImplementedError

    def remove(self, volume_name: str, base_path: str) -> None:
        """볼륨 삭제"""
        raise NotImplementedError

    def mount(self, volume_name: str, base_path: str) -> str:
        """볼륨 마운트, 마운트 포인트 반환"""
        raise NotImplementedError

    def unmount(self, volume_name: str, base_path: str) -> None:
        """볼륨 언마운트"""
        raise NotImplementedError


class LocalVolumeDriver(VolumeDriver):
    """
    로컬 볼륨 드라이버

    도커의 기본 볼륨 드라이버입니다.
    호스트의 로컬 파일시스템에 볼륨을 생성합니다.

    저장소 구조:
    /var/lib/minidocker/volumes/
    ├── mydata/
    │   ├── _data/           # 실제 데이터 디렉토리
    │   └── metadata.json    # 볼륨 메타데이터
    ├── logs/
    │   ├── _data/
    │   └── metadata.json
    └── index.json           # 볼륨 인덱스
    """

    @property
    def name(self) -> str:
        return "local"

    def create(self, volume_name: str, base_path: str, **options) -> str:
        """
        로컬 볼륨 생성

        Args:
            volume_name: 볼륨 이름
            base_path: 기본 저장소 경로

        Returns:
            생성된 데이터 디렉토리 경로
        """
        data_path = os.path.join(base_path, "volumes", volume_name, "_data")
        os.makedirs(data_path, exist_ok=True)
        return data_path

    def remove(self, volume_name: str, base_path: str) -> None:
        """로컬 볼륨 삭제"""
        vol_path = os.path.join(base_path, "volumes", volume_name)
        if os.path.exists(vol_path):
            shutil.rmtree(vol_path)

    def mount(self, volume_name: str, base_path: str) -> str:
        """로컬 볼륨은 마운트가 필요 없음, 경로만 반환"""
        return os.path.join(base_path, "volumes", volume_name, "_data")

    def unmount(self, volume_name: str, base_path: str) -> None:
        """로컬 볼륨은 언마운트 불필요"""
        pass


class Volume:
    """
    도커 볼륨

    하나의 명명된 볼륨을 표현합니다.
    볼륨은 컨테이너의 수명과 독립적으로 존재하며,
    여러 컨테이너에서 공유할 수 있습니다.

    볼륨 라이프사이클:
    1. docker volume create mydata  → 볼륨 생성
    2. docker run -v mydata:/data   → 컨테이너에 연결
    3. 컨테이너 삭제해도 볼륨은 유지
    4. docker volume rm mydata      → 볼륨 삭제
    """

    def __init__(self, name: str, storage_path: str = DEFAULT_STORAGE_PATH,
                 driver: str = "local"):
        """
        Args:
            name: 볼륨 이름
            storage_path: 기본 저장소 경로
            driver: 볼륨 드라이버 이름
        """
        self.name = name
        self.storage_path = storage_path
        self.driver_name = driver
        self._container_refs: List[str] = []

    @property
    def volume_path(self) -> str:
        """볼륨 루트 경로"""
        return os.path.join(self.storage_path, "volumes", self.name)

    @property
    def data_path(self) -> str:
        """볼륨 데이터 경로 (_data 디렉토리)"""
        return os.path.join(self.volume_path, "_data")

    @property
    def metadata_path(self) -> str:
        """볼륨 메타데이터 파일 경로"""
        return os.path.join(self.volume_path, "metadata.json")

    def create(self, labels: Dict[str, str] = None,
               options: Dict[str, str] = None) -> None:
        """
        볼륨 생성

        Args:
            labels: 볼륨 레이블 (key-value 메타데이터)
            options: 드라이버별 옵션
        """
        os.makedirs(self.data_path, exist_ok=True)

        metadata = {
            "name": self.name,
            "driver": self.driver_name,
            "created_at": datetime.utcnow().isoformat() + "Z",
            "labels": labels or {},
            "options": options or {},
            "container_refs": [],
        }

        with open(self.metadata_path, 'w') as f:
            json.dump(metadata, f, indent=2)

    def get_metadata(self) -> Dict[str, Any]:
        """볼륨 메타데이터 조회"""
        if os.path.exists(self.metadata_path):
            with open(self.metadata_path) as f:
                return json.load(f)
        return {}

    def _save_metadata(self, metadata: Dict[str, Any]) -> None:
        """메타데이터 저장"""
        with open(self.metadata_path, 'w') as f:
            json.dump(metadata, f, indent=2)

    def inspect(self) -> Dict[str, Any]:
        """
        볼륨 상세 정보 (docker volume inspect)

        Returns:
            도커 호환 형식의 볼륨 정보
        """
        metadata = self.get_metadata()

        return {
            "Name": self.name,
            "Driver": self.driver_name,
            "Mountpoint": self.data_path,
            "CreatedAt": metadata.get("created_at", ""),
            "Labels": metadata.get("labels", {}),
            "Scope": "local",
            "Options": metadata.get("options", {}),
        }

    def is_in_use(self) -> bool:
        """볼륨이 컨테이너에 의해 사용 중인지 확인"""
        metadata = self.get_metadata()
        refs = metadata.get("container_refs", [])
        return len(refs) > 0

    def add_container_ref(self, container_id: str) -> None:
        """컨테이너 참조 추가"""
        metadata = self.get_metadata()
        refs = metadata.get("container_refs", [])
        if container_id not in refs:
            refs.append(container_id)
            metadata["container_refs"] = refs
            self._save_metadata(metadata)

    def remove_container_ref(self, container_id: str) -> None:
        """컨테이너 참조 제거"""
        metadata = self.get_metadata()
        refs = metadata.get("container_refs", [])
        if container_id in refs:
            refs.remove(container_id)
            metadata["container_refs"] = refs
            self._save_metadata(metadata)

    def remove(self, force: bool = False) -> None:
        """
        볼륨 삭제

        Args:
            force: True이면 사용 중인 볼륨도 강제 삭제

        Raises:
            RuntimeError: 볼륨이 사용 중이고 force가 False인 경우
        """
        if not force and self.is_in_use():
            metadata = self.get_metadata()
            refs = metadata.get("container_refs", [])
            raise RuntimeError(
                f"Volume '{self.name}' is in use by containers: {refs}"
            )

        if os.path.exists(self.volume_path):
            shutil.rmtree(self.volume_path)


class VolumeManager:
    """
    볼륨 관리자

    docker volume 명령의 구현체입니다.

    주요 기능:
    - create: 볼륨 생성
    - ls: 볼륨 목록
    - inspect: 볼륨 상세 정보
    - rm: 볼륨 삭제
    - prune: 미사용 볼륨 정리
    """

    def __init__(self, storage_path: str = DEFAULT_STORAGE_PATH):
        self.storage_path = storage_path
        self.volumes_path = os.path.join(storage_path, "volumes")
        self.drivers: Dict[str, VolumeDriver] = {
            "local": LocalVolumeDriver(),
        }

    def create(self, name: str, driver: str = "local",
               labels: Dict[str, str] = None,
               options: Dict[str, str] = None) -> Volume:
        """
        볼륨 생성 (docker volume create)

        Args:
            name: 볼륨 이름
            driver: 드라이버 이름 (기본: local)
            labels: 볼륨 레이블
            options: 드라이버 옵션

        Returns:
            생성된 Volume 객체

        Raises:
            ValueError: 동일 이름의 볼륨이 존재하는 경우
        """
        vol_path = os.path.join(self.volumes_path, name)
        if os.path.exists(vol_path):
            raise ValueError(f"Volume '{name}' already exists")

        vol = Volume(name, self.storage_path, driver)
        vol.create(labels=labels, options=options)

        return vol

    def get(self, name: str) -> Volume:
        """
        볼륨 조회

        Args:
            name: 볼륨 이름

        Returns:
            Volume 객체

        Raises:
            KeyError: 볼륨이 존재하지 않는 경우
        """
        vol_path = os.path.join(self.volumes_path, name)
        if not os.path.exists(vol_path):
            raise KeyError(f"Volume not found: {name}")

        vol = Volume(name, self.storage_path)
        return vol

    def list(self, filters: Dict[str, str] = None) -> List[Dict[str, Any]]:
        """
        볼륨 목록 (docker volume ls)

        Args:
            filters: 필터 조건 (label, driver 등)

        Returns:
            볼륨 정보 리스트
        """
        volumes = []

        if not os.path.exists(self.volumes_path):
            return volumes

        for name in os.listdir(self.volumes_path):
            vol_path = os.path.join(self.volumes_path, name)
            if not os.path.isdir(vol_path):
                continue

            vol = Volume(name, self.storage_path)
            metadata = vol.get_metadata()

            # 필터 적용
            if filters:
                if "label" in filters:
                    labels = metadata.get("labels", {})
                    filter_label = filters["label"]
                    if "=" in filter_label:
                        key, value = filter_label.split("=", 1)
                        if labels.get(key) != value:
                            continue
                    elif filter_label not in labels:
                        continue

                if "driver" in filters:
                    if metadata.get("driver") != filters["driver"]:
                        continue

            volumes.append({
                "name": name,
                "driver": metadata.get("driver", "local"),
                "mountpoint": vol.data_path,
                "labels": metadata.get("labels", {}),
            })

        return volumes

    def remove(self, name: str, force: bool = False) -> None:
        """
        볼륨 삭제 (docker volume rm)

        Args:
            name: 볼륨 이름
            force: 강제 삭제 여부
        """
        vol = self.get(name)
        vol.remove(force=force)

    def prune(self) -> List[str]:
        """
        미사용 볼륨 정리 (docker volume prune)

        사용 중이지 않은 모든 볼륨을 삭제합니다.

        Returns:
            삭제된 볼륨 이름 리스트
        """
        removed = []

        if not os.path.exists(self.volumes_path):
            return removed

        for name in list(os.listdir(self.volumes_path)):
            vol_path = os.path.join(self.volumes_path, name)
            if not os.path.isdir(vol_path):
                continue

            vol = Volume(name, self.storage_path)
            if not vol.is_in_use():
                vol.remove()
                removed.append(name)

        return removed

    def inspect(self, name: str) -> Dict[str, Any]:
        """
        볼륨 상세 정보 (docker volume inspect)

        Args:
            name: 볼륨 이름

        Returns:
            볼륨 상세 정보
        """
        vol = self.get(name)
        return vol.inspect()


class BindMount:
    """
    바인드 마운트

    호스트의 디렉토리나 파일을 컨테이너에 직접 연결합니다.

    docker run -v /host/path:/container/path
    docker run -v /host/path:/container/path:ro

    바인드 마운트 vs 볼륨:
    ┌──────────────────┬──────────────────┬──────────────────┐
    │     특성          │   Named Volume   │   Bind Mount     │
    ├──────────────────┼──────────────────┼──────────────────┤
    │ 관리             │ Docker가 관리     │ 사용자가 관리     │
    │ 위치             │ Docker 영역       │ 호스트 어디서나   │
    │ 초기 내용         │ 이미지에서 복사   │ 호스트 내용 그대로 │
    │ 백업             │ docker volume 명령│ 직접 백업         │
    │ 이식성           │ 높음              │ 호스트 의존      │
    │ 보안             │ 격리됨            │ 호스트 접근      │
    └──────────────────┴──────────────────┴──────────────────┘
    """

    # 마운트 플래그 상수
    MS_RDONLY = 1
    MS_BIND = 4096
    MS_REC = 16384

    def __init__(self, source: str, target: str, readonly: bool = False,
                 propagation: str = "rprivate"):
        """
        Args:
            source: 호스트 경로
            target: 컨테이너 내 경로
            readonly: 읽기 전용 여부
            propagation: 마운트 전파 모드
                - private: 마운트 이벤트 전파 안 함 (기본)
                - rprivate: 재귀적 private
                - shared: 양방향 전파
                - rshared: 재귀적 shared
                - slave: 호스트→컨테이너 단방향 전파
                - rslave: 재귀적 slave
        """
        self.source = source
        self.target = target
        self.readonly = readonly
        self.propagation = propagation

    def get_mount_flags(self) -> int:
        """
        mount(2) 시스템 콜에 사용할 플래그 반환

        Returns:
            마운트 플래그 비트마스크
        """
        flags = self.MS_BIND | self.MS_REC

        if self.readonly:
            flags |= self.MS_RDONLY

        return flags

    def validate(self) -> None:
        """
        바인드 마운트 유효성 검사

        Raises:
            FileNotFoundError: 소스 경로가 존재하지 않는 경우
        """
        if not os.path.exists(self.source):
            raise FileNotFoundError(
                f"Bind mount source not found: {self.source}"
            )


class TmpfsMount:
    """
    tmpfs 마운트

    메모리 기반 임시 파일시스템을 컨테이너에 마운트합니다.

    docker run --tmpfs /tmp
    docker run --tmpfs /tmp:rw,noexec,nosuid,size=64m

    특징:
    - RAM에 저장되므로 매우 빠름
    - 컨테이너 종료 시 데이터 삭제
    - 민감한 데이터(비밀번호, 토큰 등) 임시 저장에 적합
    - 디스크에 기록되지 않으므로 보안에 유리

    사용 사례:
    - 세션 데이터
    - 임시 파일
    - 빌드 캐시
    - 민감 정보 임시 저장
    """

    def __init__(self, target: str, size: str = None, mode: str = "1777"):
        """
        Args:
            target: 컨테이너 내 마운트 경로
            size: 최대 크기 (예: "64m", "1g")
            mode: 디렉토리 퍼미션 (기본: 1777 = sticky bit + rwxrwxrwx)
        """
        self.target = target
        self.size = size
        self.mode = mode

    def get_mount_options(self) -> str:
        """
        tmpfs 마운트 옵션 문자열 반환

        mount -t tmpfs -o size=64m,mode=1777 tmpfs /tmp

        Returns:
            마운트 옵션 문자열
        """
        opts = []

        if self.size:
            opts.append(f"size={self.size}")

        opts.append(f"mode={self.mode}")

        return ",".join(opts)


def parse_volume_spec(spec: str) -> Dict[str, Any]:
    """
    볼륨 스펙 문자열을 파싱

    docker run -v 옵션의 다양한 형식을 파싱합니다:

    1. Named volume:  "mydata:/app/data"
    2. Bind mount:    "/host/path:/container/path"
    3. Bind (ro):     "/host/path:/container/path:ro"
    4. Anonymous vol: "/container/path"
    5. Windows:       "C:\\Users\\data:/app/data"

    Args:
        spec: 볼륨 스펙 문자열

    Returns:
        파싱된 볼륨 정보 딕셔너리:
        - type: "volume", "bind", "anonymous"
        - source: 소스 경로 또는 볼륨 이름
        - target: 컨테이너 내 경로
        - mode: "rw" 또는 "ro"
    """
    result = {
        "type": "anonymous",
        "source": "",
        "target": "",
        "mode": "rw",
    }

    # Windows 경로 처리 (C:\Users\... 형식)
    # C:\path:/container 형태는 두 번째 : 이후가 컨테이너 경로
    if len(spec) >= 2 and spec[1] == ':' and spec[0].isalpha():
        # Windows 절대 경로
        # C:\Users\data:/app/data 또는 C:\Users\data:/app/data:ro
        rest = spec[2:]
        colon_pos = rest.find(':')
        if colon_pos >= 0:
            source = spec[:2] + rest[:colon_pos]
            remainder = rest[colon_pos + 1:]
            parts = remainder.split(':')
            result["type"] = "bind"
            result["source"] = source
            result["target"] = parts[0]
            if len(parts) > 1:
                result["mode"] = parts[1]
            return result

    parts = spec.split(':')

    if len(parts) == 1:
        # 익명 볼륨: /container/path
        result["type"] = "anonymous"
        result["target"] = parts[0]

    elif len(parts) == 2:
        source = parts[0]
        target = parts[1]

        if source.startswith('/') or source.startswith('.'):
            # 바인드 마운트: /host/path:/container/path
            result["type"] = "bind"
        else:
            # 명명된 볼륨: mydata:/app/data
            result["type"] = "volume"

        result["source"] = source
        result["target"] = target

    elif len(parts) == 3:
        source = parts[0]
        target = parts[1]
        mode = parts[2]

        if source.startswith('/') or source.startswith('.'):
            result["type"] = "bind"
        else:
            result["type"] = "volume"

        result["source"] = source
        result["target"] = target
        result["mode"] = mode

    return result
