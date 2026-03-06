"""
MiniDocker - 도커 내부 동작 원리 학습용 구현

이 패키지는 도커의 핵심 기술들을 Python으로 구현합니다:

1. **Namespaces** (namespaces.py)
   - Linux namespace를 사용한 프로세스 격리
   - PID, Mount, UTS, IPC, Network namespace

2. **Cgroups** (cgroups.py)
   - Control Groups를 사용한 리소스 제한
   - CPU, 메모리, 프로세스 수 제한

3. **Image Layers** (image.py)
   - Union Filesystem (OverlayFS)
   - Copy-on-Write 레이어 시스템
   - Dockerfile 빌드

4. **Networking** (network.py)
   - 가상 네트워크 브릿지
   - veth pair, iptables NAT
   - 포트 매핑

5. **Container Runtime** (container.py)
   - 모든 기술을 통합한 컨테이너 런타임
   - docker run, exec, stop 등 구현

6. **Security** (security.py)
   - Linux Capabilities (권한 세분화)
   - Seccomp BPF (시스템 콜 필터링)
   - AppArmor (강제 접근 제어)

7. **Storage/Volume** (storage.py)
   - Named Volume (명명된 볼륨)
   - Bind Mount, tmpfs Mount
   - 볼륨 라이프사이클 관리

8. **Registry** (registry.py)
   - Docker Registry v2 API 클라이언트
   - 이미지 풀(pull) 프로토콜 구현
   - 매니페스트, 블롭 다운로드

9. **Lifecycle** (lifecycle.py)
   - Health Check (상태 확인)
   - Restart Policy (재시작 정책)
   - Log Driver (로그 관리)
   - pause/unpause, commit, cp, top

사용법:
    # CLI 사용
    sudo python -m minidocker run ubuntu /bin/bash

    # 프로그래밍 방식 사용
    from minidocker import Container, ContainerConfig

    config = ContainerConfig()
    config.image = "ubuntu:latest"
    config.command = ["/bin/bash"]

    container = Container()
    container.create(config)
    container.start()

주의사항:
    - Linux 환경에서만 동작합니다
    - root 권한이 필요합니다
    - 학습 목적으로 만들어졌으며, 프로덕션 사용은 권장하지 않습니다

핵심 개념 다이어그램:

    ┌─────────────────────────────────────────────────────┐
    │                    Host System                       │
    │                                                      │
    │  ┌─────────────────┐    ┌─────────────────┐         │
    │  │   Container A    │    │   Container B    │         │
    │  │  ┌───────────┐  │    │  ┌───────────┐  │         │
    │  │  │ Namespace │  │    │  │ Namespace │  │         │
    │  │  │ (격리)     │  │    │  │ (격리)     │  │         │
    │  │  └───────────┘  │    │  └───────────┘  │         │
    │  │  ┌───────────┐  │    │  ┌───────────┐  │         │
    │  │  │  Cgroups  │  │    │  │  Cgroups  │  │         │
    │  │  │ (리소스)   │  │    │  │ (리소스)   │  │         │
    │  │  └───────────┘  │    │  └───────────┘  │         │
    │  │  ┌───────────┐  │    │  ┌───────────┐  │         │
    │  │  │ OverlayFS │  │    │  │ OverlayFS │  │         │
    │  │  │ (파일시스템)│  │    │  │ (파일시스템)│  │         │
    │  │  └───────────┘  │    │  └───────────┘  │         │
    │  └─────────────────┘    └─────────────────┘         │
    │           │                      │                  │
    │           └──────────┬───────────┘                  │
    │                      │                              │
    │              ┌───────┴───────┐                      │
    │              │ Docker Bridge │                      │
    │              │   (네트워크)    │                      │
    │              └───────────────┘                      │
    │                                                      │
    │  ┌─────────────────────────────────────────────┐    │
    │  │              Shared Image Layers             │    │
    │  │  Layer 3: Application                        │    │
    │  │  Layer 2: Runtime (Python, Node, etc.)       │    │
    │  │  Layer 1: Base OS (Ubuntu, Alpine, etc.)     │    │
    │  └─────────────────────────────────────────────┘    │
    └─────────────────────────────────────────────────────┘
"""

__version__ = "0.2.0"
__author__ = "Learning Docker Internals"

# 주요 클래스 노출
from .container import Container, ContainerConfig, ContainerManager
from .namespaces import NamespaceManager
from .cgroups import CgroupsManager
from .image import Image, ImageLayer, ImageManager, ImageBuilder, OverlayFS
from .network import NetworkManager, BridgeNetwork
from .security import CapabilityManager, SeccompProfile, AppArmorProfile
from .storage import Volume, VolumeManager, BindMount, TmpfsMount
from .registry import RegistryClient, ImageManifest
from .lifecycle import (
    HealthCheck, RestartPolicy, JsonFileLogDriver,
    ContainerCopy, ContainerCommit, ContainerTop, ContainerPause,
)

__all__ = [
    # Container
    'Container',
    'ContainerConfig',
    'ContainerManager',

    # Namespaces
    'NamespaceManager',

    # Cgroups
    'CgroupsManager',

    # Image
    'Image',
    'ImageLayer',
    'ImageManager',
    'ImageBuilder',
    'OverlayFS',

    # Network
    'NetworkManager',
    'BridgeNetwork',

    # Security
    'CapabilityManager',
    'SeccompProfile',
    'AppArmorProfile',

    # Storage (Volume)
    'Volume',
    'VolumeManager',
    'BindMount',
    'TmpfsMount',

    # Registry
    'RegistryClient',
    'ImageManifest',

    # Lifecycle
    'HealthCheck',
    'RestartPolicy',
    'JsonFileLogDriver',
    'ContainerCopy',
    'ContainerCommit',
    'ContainerTop',
    'ContainerPause',
]
