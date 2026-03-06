# MiniDocker - 도커 내부 구현 학습 프로젝트

도커의 핵심 기술을 Python으로 직접 구현하여 컨테이너 기술의 내부 동작 원리를 이해합니다.

## 프로젝트 구조

```
minidocker/
├── __init__.py      # 패키지 초기화 및 전체 아키텍처 설명
├── __main__.py      # CLI 엔트리포인트
├── namespaces.py    # Linux Namespace 구현 (프로세스 격리)
├── cgroups.py       # Control Groups 구현 (리소스 제한)
├── image.py         # 이미지 레이어 시스템 (OverlayFS)
├── network.py       # 가상 네트워킹 (Bridge, veth, NAT)
├── container.py     # 컨테이너 런타임 핵심
├── cli.py           # 도커 CLI 인터페이스
└── utils.py         # 유틸리티 함수
```

## 핵심 기술 설명

### 1. Linux Namespaces (`namespaces.py`)

도커 컨테이너 격리의 핵심입니다. 각 namespace는 시스템 리소스의 특정 측면을 격리합니다.

```python
# unshare(2) 시스템 콜로 새로운 namespace 생성
self._unshare(CLONE_NEWPID | CLONE_NEWNS | CLONE_NEWUTS | CLONE_NEWIPC | CLONE_NEWNET)
```

| Namespace | 플래그 | 격리 대상 |
|-----------|--------|----------|
| PID | `CLONE_NEWPID` | 프로세스 ID (컨테이너 내부에서 PID 1부터 시작) |
| Mount | `CLONE_NEWNS` | 파일시스템 마운트 포인트 |
| UTS | `CLONE_NEWUTS` | 호스트명, 도메인명 |
| IPC | `CLONE_NEWIPC` | 프로세스간 통신 (세마포어, 메시지 큐) |
| Network | `CLONE_NEWNET` | 네트워크 스택 (인터페이스, 라우팅 테이블) |
| User | `CLONE_NEWUSER` | UID/GID 매핑 |

### 2. Control Groups (`cgroups.py`)

프로세스 그룹의 리소스 사용을 제한합니다.

```python
# 메모리 제한 (docker run --memory=512m)
echo "536870912" > /sys/fs/cgroup/minidocker/{container_id}/memory.max

# CPU 제한 (docker run --cpus=0.5)
echo "50000 100000" > /sys/fs/cgroup/minidocker/{container_id}/cpu.max
```

| 컨트롤러 | 제한 대상 | docker 옵션 |
|---------|----------|------------|
| memory | 메모리 사용량 | `--memory`, `-m` |
| cpu | CPU 시간 | `--cpus`, `--cpu-shares` |
| pids | 프로세스 수 | `--pids-limit` |
| io | I/O 대역폭 | `--device-read-bps` |

### 3. Union Filesystem (`image.py`)

여러 레이어를 하나의 통합된 파일시스템으로 보여주는 OverlayFS를 사용합니다.

```
mount -t overlay overlay \
    -o lowerdir=/layer1:/layer2:/layer3,\
       upperdir=/container_rw,\
       workdir=/work \
    /merged
```

```
    Layer 3 (upperdir): 컨테이너 변경사항 (쓰기 가능)
    Layer 2 (lowerdir): 애플리케이션
    Layer 1 (lowerdir): Python 설치
    Layer 0 (lowerdir): Ubuntu 베이스
    ─────────────────────────────────────────
    merged: 모든 레이어가 합쳐진 뷰 (컨테이너가 보는 루트)
```

**Copy-on-Write (COW):**
- 읽기: merged에서 파일을 찾음 (upper → lower 순서)
- 쓰기: lower의 파일을 upper로 복사 후 수정
- 삭제: upper에 "whiteout" 파일 생성

### 4. 네트워킹 (`network.py`)

```
    Host
    ┌─────────────────────────────────────────┐
    │   Container A          Container B      │
    │   ┌─────────┐          ┌─────────┐      │
    │   │  eth0   │          │  eth0   │      │
    │   │172.30.  │          │172.30.  │      │
    │   │  0.2    │          │  0.3    │      │
    │   └────┬────┘          └────┬────┘      │
    │        │veth-a              │veth-b     │
    │   ┌────┴────────────────────┴────┐      │
    │   │      minidocker0 bridge      │      │
    │   │        172.30.0.1            │      │
    │   └──────────────┬───────────────┘      │
    │             iptables NAT                │
    │   ┌──────────────┴───────────────┐      │
    │   │         eth0 (호스트)         │      │
    │   └──────────────────────────────┘      │
    └─────────────────────────────────────────┘
```

**핵심 기술:**
- **veth pair**: 가상 이더넷 쌍 (양 끝이 연결된 가상 케이블)
- **Linux bridge**: 가상 스위치
- **iptables NAT**: MASQUERADE로 외부 통신 가능하게

### 5. 컨테이너 런타임 (`container.py`)

모든 기술을 통합하여 실제 컨테이너를 생성합니다.

**컨테이너 생성 과정:**
1. 이미지에서 rootfs 준비 (OverlayFS)
2. cgroup 생성 및 리소스 제한 설정
3. `fork()` 후 자식 프로세스에서:
   - `unshare()`로 새 namespace 생성
   - 호스트명 설정
   - 볼륨 마운트
   - `/proc`, `/sys`, `/dev` 마운트
   - `pivot_root()`로 루트 변경
   - 환경 변수 설정
   - `execve()`로 사용자 명령 실행

## 사용법

### 요구사항

- Linux (커널 4.x 이상)
- Python 3.8+
- root 권한

### 실행

```bash
# 컨테이너 실행
sudo python -m minidocker run ubuntu:latest /bin/bash

# 리소스 제한과 함께 실행
sudo python -m minidocker run --memory=512m --cpus=0.5 ubuntu /bin/bash

# 포트 매핑
sudo python -m minidocker run -p 8080:80 nginx

# 볼륨 마운트
sudo python -m minidocker run -v /host/path:/container/path ubuntu /bin/bash

# 백그라운드 실행
sudo python -m minidocker run -d nginx

# 컨테이너 목록
sudo python -m minidocker ps
sudo python -m minidocker ps -a

# 컨테이너에서 명령 실행
sudo python -m minidocker exec <container_id> /bin/sh

# 컨테이너 중지/삭제
sudo python -m minidocker stop <container_id>
sudo python -m minidocker rm <container_id>

# 이미지 목록
sudo python -m minidocker images

# 이미지 빌드
sudo python -m minidocker build -t myapp:latest .

# rootfs 임포트
sudo python -m minidocker import /path/to/rootfs myimage:latest
```

## 프로그래밍 API

```python
from minidocker import Container, ContainerConfig, ContainerManager

# 설정 생성
config = ContainerConfig()
config.image = "ubuntu:latest"
config.command = ["/bin/bash", "-c", "echo Hello World"]
config.memory_limit = 512 * 1024 * 1024  # 512MB
config.cpu_limit = 0.5  # 50% CPU

# 컨테이너 생성 및 실행
container = Container()
container.create(config)
container.start()

# 또는 ContainerManager 사용
manager = ContainerManager()
container = manager.run(config)

# 실행 중인 컨테이너에서 명령 실행
container.exec(["/bin/sh", "-c", "ps aux"])

# 컨테이너 중지
container.stop()

# 리소스 통계
manager = ContainerManager()
stats = manager.stats(container.id)
print(f"Memory usage: {stats['memory']}")
```

## 도커와의 비교

| 기능 | MiniDocker | Docker |
|------|-----------|--------|
| Namespace 격리 | ✅ | ✅ |
| Cgroups 리소스 제한 | ✅ | ✅ |
| OverlayFS 레이어 | ✅ | ✅ |
| 네트워크 브릿지 | ✅ | ✅ |
| 포트 매핑 | ✅ | ✅ |
| 볼륨 마운트 | ✅ | ✅ |
| Dockerfile 빌드 | ⚠️ 기본 | ✅ 전체 |
| 이미지 레지스트리 | ❌ | ✅ |
| Swarm/Compose | ❌ | ✅ |
| seccomp/AppArmor | ❌ | ✅ |
| 프로덕션 사용 | ❌ | ✅ |

## 학습 포인트

1. **프로세스 격리의 본질**: namespace는 단순히 "보이는 것"을 제한하는 것
2. **리소스 제한의 원리**: cgroup은 파일시스템 인터페이스로 제어
3. **레이어 시스템의 효율성**: Copy-on-Write로 공간 절약
4. **네트워크 가상화**: 실제 물리 네트워크와 동일한 구조를 소프트웨어로 구현
5. **pivot_root vs chroot**: 보안상 pivot_root가 더 안전한 이유

## 참고 자료

- [Linux Namespaces](https://man7.org/linux/man-pages/man7/namespaces.7.html)
- [cgroups v2](https://www.kernel.org/doc/html/latest/admin-guide/cgroup-v2.html)
- [OverlayFS](https://www.kernel.org/doc/html/latest/filesystems/overlayfs.html)
- [Docker Architecture](https://docs.docker.com/get-started/overview/)
- [OCI Runtime Spec](https://github.com/opencontainers/runtime-spec)

## 라이선스

MIT License - 학습 목적으로 자유롭게 사용하세요.
