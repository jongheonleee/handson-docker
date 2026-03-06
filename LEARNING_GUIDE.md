# 도커 내부 구현 학습 가이드

이 문서는 MiniDocker 프로젝트를 통해 도커의 내부 동작 원리를 체계적으로 학습하는 방법을 안내합니다.

---

## 목차

1. [학습 목표](#학습-목표)
2. [사전 요구 지식](#사전-요구-지식)
3. [학습 환경 준비](#학습-환경-준비)
4. [단계별 학습 가이드](#단계별-학습-가이드)
5. [모듈별 심화 학습](#모듈별-심화-학습)
6. [실습 과제](#실습-과제)
7. [트러블슈팅](#트러블슈팅)
8. [참고 자료](#참고-자료)

---

## 학습 목표

이 프로젝트를 완료하면 다음을 이해할 수 있습니다:

- [ ] Linux Namespace가 프로세스를 격리하는 원리
- [ ] cgroups가 리소스를 제한하는 메커니즘
- [ ] OverlayFS가 이미지 레이어를 구성하는 방식
- [ ] 컨테이너 네트워킹의 동작 원리 (veth, bridge, NAT)
- [ ] `docker run` 명령이 내부적으로 수행하는 작업들
- [ ] 컨테이너와 가상머신의 근본적인 차이점

---

## 사전 요구 지식

### 필수
- Linux 기본 명령어 (ls, cd, mount, ps 등)
- Python 프로그래밍 기초
- 프로세스와 파일시스템 개념

### 권장
- 시스템 프로그래밍 기초 (fork, exec, signal)
- 네트워크 기초 (IP, 라우팅, NAT)
- Docker 사용 경험

---

## 학습 환경 준비

### 1. Linux 환경 설정

```bash
# Ubuntu/Debian 기준
# WSL2 또는 Linux VM 사용 권장

# 필수 패키지 설치
sudo apt update
sudo apt install -y python3 python3-pip iproute2 iptables

# 프로젝트 클론
git clone <repository-url>
cd docker-handson
```

### 2. 테스트 용 rootfs 준비

```bash
# Alpine Linux 미니 rootfs 다운로드 (학습용으로 적합)
mkdir -p /tmp/alpine-rootfs
cd /tmp/alpine-rootfs

# Alpine minirootfs 다운로드
wget https://dl-cdn.alpinelinux.org/alpine/v3.19/releases/x86_64/alpine-minirootfs-3.19.0-x86_64.tar.gz
tar xzf alpine-minirootfs-3.19.0-x86_64.tar.gz
rm alpine-minirootfs-3.19.0-x86_64.tar.gz

# 이미지로 임포트
sudo python -m minidocker import /tmp/alpine-rootfs alpine:latest
```

---

## 단계별 학습 가이드

### 1단계: Linux Namespace 이해하기 (namespaces.py)

**학습 시간: 2-3시간**

#### 핵심 개념

Namespace는 "무엇이 보이는가"를 제어합니다. 컨테이너는 호스트와 같은 커널을 공유하지만, namespace를 통해 격리된 환경처럼 보입니다.

```
┌─────────────────────────────────────────────┐
│              Linux Kernel                    │
├─────────────────────────────────────────────┤
│  Namespace A        │  Namespace B           │
│  ┌───────────┐     │  ┌───────────┐         │
│  │ PID: 1,2,3│     │  │ PID: 1,2  │         │
│  │ hostname: │     │  │ hostname: │         │
│  │ container1│     │  │ container2│         │
│  └───────────┘     │  └───────────┘         │
└─────────────────────────────────────────────┘
```

#### 실습 1: Namespace 직접 체험하기

```bash
# 1. 새로운 UTS namespace에서 쉘 실행
sudo unshare --uts /bin/bash

# 2. 호스트명 변경 (호스트에 영향 없음!)
hostname my-container
hostname  # my-container 출력

# 3. 다른 터미널에서 확인
hostname  # 원래 호스트명 그대로
```

```bash
# PID namespace 체험
sudo unshare --pid --fork --mount-proc /bin/bash

# 프로세스 목록 확인 - bash가 PID 1!
ps aux
# USER  PID %CPU %MEM    VSZ   RSS TTY   STAT START   TIME COMMAND
# root    1  0.0  0.0   4624  3856 pts/0 S    10:00   0:00 /bin/bash
```

#### 코드 분석

`namespaces.py`의 핵심 부분을 읽고 이해합니다:

```python
# 파일: minidocker/namespaces.py

# 1. unshare 시스템 콜 - 새 namespace 생성
def unshare(self, flags: int) -> None:
    """
    현재 프로세스를 새로운 namespace로 분리합니다.

    flags 예시:
    - CLONE_NEWPID: 새 PID namespace (컨테이너 내 PID 1부터 시작)
    - CLONE_NEWNS: 새 Mount namespace (독립적인 마운트 테이블)
    - CLONE_NEWUTS: 새 UTS namespace (독립적인 호스트명)
    """
    ret = self._unshare(flags)
    # ...

# 2. setns 시스템 콜 - 기존 namespace에 진입
def setns(self, fd: int, nstype: int = 0) -> None:
    """
    docker exec의 핵심!
    /proc/[pid]/ns/* 파일을 열어서 해당 namespace에 진입합니다.
    """
    # ...
```

#### 학습 질문

1. `unshare`와 `clone`의 차이점은 무엇인가요?
2. PID namespace에서 init(PID 1) 프로세스가 중요한 이유는?
3. User namespace는 왜 "rootless container"에 필수인가요?

---

### 2단계: cgroups로 리소스 제한하기 (cgroups.py)

**학습 시간: 2-3시간**

#### 핵심 개념

cgroups는 "얼마나 사용할 수 있는가"를 제어합니다. 파일시스템 인터페이스로 제어되어 직관적입니다.

```
/sys/fs/cgroup/
├── minidocker/
│   └── container-abc123/
│       ├── memory.max          # 메모리 제한
│       ├── memory.current      # 현재 사용량
│       ├── cpu.max             # CPU 제한
│       ├── cpu.stat            # CPU 통계
│       ├── pids.max            # 프로세스 수 제한
│       └── cgroup.procs        # 소속 프로세스 PID들
```

#### 실습 2: cgroups 직접 체험하기

```bash
# 1. 테스트용 cgroup 생성
sudo mkdir -p /sys/fs/cgroup/test-cgroup

# 2. 메모리 제한 설정 (50MB)
echo "52428800" | sudo tee /sys/fs/cgroup/test-cgroup/memory.max

# 3. 현재 쉘을 cgroup에 추가
echo $$ | sudo tee /sys/fs/cgroup/test-cgroup/cgroup.procs

# 4. 메모리 초과 테스트 (OOM Killer 발동!)
python3 -c "x = ' ' * 100000000"  # 100MB 할당 시도

# 5. 정리
sudo rmdir /sys/fs/cgroup/test-cgroup
```

#### 코드 분석

```python
# 파일: minidocker/cgroups.py

def set_memory_limit(self, limit_bytes: int) -> None:
    """
    docker run --memory=512m 의 내부 구현

    메모리 초과 시 OOM Killer가 프로세스를 종료합니다.
    """
    # v2: memory.max 파일에 바이트 값 기록
    memory_file = f"{self.cgroup_path}/memory.max"
    with open(memory_file, 'w') as f:
        f.write(str(limit_bytes))

def set_cpu_limit(self, cpu_quota: float) -> None:
    """
    docker run --cpus=0.5 의 내부 구현

    동작 원리:
    - period: 100ms (100000 마이크로초)
    - quota: 50000 마이크로초 (50% CPU)
    - 매 100ms마다 50ms만 CPU 사용 가능
    """
    period_us = 100000
    quota_us = int(period_us * cpu_quota)
    # cpu.max에 "quota period" 형식으로 기록
```

#### 학습 질문

1. cgroups v1과 v2의 주요 차이점은?
2. CPU shares와 CPU quota의 차이점은?
3. Fork bomb을 방지하려면 어떤 설정이 필요한가요?

---

### 3단계: Union Filesystem 이해하기 (image.py)

**학습 시간: 3-4시간**

#### 핵심 개념

OverlayFS는 여러 디렉토리를 하나로 합쳐 보여줍니다. Copy-on-Write로 공간을 효율적으로 사용합니다.

```
        Merged View (컨테이너가 보는 파일시스템)
        ┌─────────────────────────────────┐
        │ /bin/sh  /etc/passwd  /app/     │
        └─────────────────────────────────┘
                      ▲
         ┌────────────┴────────────┐
         │                         │
    Upper (쓰기)              Lower (읽기)
    ┌──────────┐         ┌──────────────────┐
    │ /app/    │         │ /bin/sh          │
    │ (새 파일) │         │ /etc/passwd      │
    └──────────┘         │ (이미지 레이어들) │
                         └──────────────────┘
```

#### 실습 3: OverlayFS 직접 체험하기

```bash
# 1. 디렉토리 구조 생성
mkdir -p /tmp/overlay/{lower,upper,work,merged}

# 2. lower에 기본 파일 생성 (이미지 레이어 역할)
echo "original content" > /tmp/overlay/lower/file.txt

# 3. OverlayFS 마운트
sudo mount -t overlay overlay \
    -o lowerdir=/tmp/overlay/lower,upperdir=/tmp/overlay/upper,workdir=/tmp/overlay/work \
    /tmp/overlay/merged

# 4. merged에서 파일 읽기 (lower에서 옴)
cat /tmp/overlay/merged/file.txt  # "original content"

# 5. merged에서 파일 수정 (Copy-on-Write!)
echo "modified" > /tmp/overlay/merged/file.txt

# 6. 결과 확인
cat /tmp/overlay/lower/file.txt   # "original content" (그대로!)
cat /tmp/overlay/upper/file.txt   # "modified" (복사 후 수정됨)

# 7. 정리
sudo umount /tmp/overlay/merged
rm -rf /tmp/overlay
```

#### 코드 분석

```python
# 파일: minidocker/image.py

class OverlayFS:
    def mount(self, lower_layers: List[str]) -> str:
        """
        여러 이미지 레이어를 하나로 마운트

        mount -t overlay overlay \
            -o lowerdir=layer3:layer2:layer1,\  # 읽기 전용 (위→아래)
               upperdir=container_rw,\           # 쓰기 가능
               workdir=work \
            merged
        """
        lowerdir = ":".join(reversed(lower_layers))
        mount_options = f"lowerdir={lowerdir},upperdir={self.upper_path},workdir={self.work_path}"
        # ...
```

#### Whiteout 파일 이해하기

```bash
# 파일 삭제 시 whiteout 생성
# .wh.filename 형태의 특수 파일이 upper에 생성됨

# lower에 있는 파일 삭제
rm /tmp/overlay/merged/some-file

# upper 확인
ls -la /tmp/overlay/upper/
# .wh.some-file  <- whiteout 파일!
```

#### 학습 질문

1. 왜 layer를 공유하면 디스크 공간이 절약되나요?
2. `docker commit`은 내부적으로 어떻게 동작하나요?
3. Whiteout 파일이 필요한 이유는?

---

### 4단계: 컨테이너 네트워킹 이해하기 (network.py)

**학습 시간: 3-4시간**

#### 핵심 개념

Docker는 가상 네트워크 장비를 소프트웨어로 구현합니다.

```
    ┌───────────────────────────────────────────────────┐
    │                    Host                            │
    │                                                    │
    │   Container A              Container B             │
    │   ┌─────────┐              ┌─────────┐            │
    │   │  eth0   │              │  eth0   │            │
    │   │ 172.17. │              │ 172.17. │            │
    │   │  0.2    │              │  0.3    │            │
    │   └────┬────┘              └────┬────┘            │
    │        │ veth-a                 │ veth-b          │
    │        │                        │                 │
    │   ┌────┴────────────────────────┴────┐            │
    │   │           docker0 bridge          │            │
    │   │            172.17.0.1             │            │
    │   └─────────────────┬─────────────────┘            │
    │                     │                              │
    │               iptables NAT                         │
    │                     │                              │
    │   ┌─────────────────┴─────────────────┐            │
    │   │              eth0                  │            │
    │   │         192.168.1.100             │            │
    │   └───────────────────────────────────┘            │
    └───────────────────────────────────────────────────┘
```

#### 실습 4: 가상 네트워크 직접 만들기

```bash
# 1. 브릿지 생성
sudo ip link add name testbr0 type bridge
sudo ip addr add 172.20.0.1/24 dev testbr0
sudo ip link set testbr0 up

# 2. veth pair 생성 (가상 이더넷 케이블)
sudo ip link add veth-host type veth peer name veth-container

# 3. 한쪽을 브릿지에 연결
sudo ip link set veth-host master testbr0
sudo ip link set veth-host up

# 4. 새 network namespace 생성
sudo ip netns add testns

# 5. veth 한쪽을 namespace로 이동
sudo ip link set veth-container netns testns

# 6. namespace 내에서 설정
sudo ip netns exec testns ip addr add 172.20.0.2/24 dev veth-container
sudo ip netns exec testns ip link set veth-container up
sudo ip netns exec testns ip link set lo up
sudo ip netns exec testns ip route add default via 172.20.0.1

# 7. 연결 테스트
sudo ip netns exec testns ping 172.20.0.1  # 브릿지로 ping

# 8. 정리
sudo ip netns del testns
sudo ip link del testbr0
```

#### 포트 매핑 (iptables NAT)

```bash
# docker run -p 8080:80의 내부 구현

# DNAT 규칙: 호스트:8080 → 컨테이너:80
sudo iptables -t nat -A PREROUTING \
    -p tcp --dport 8080 \
    -j DNAT --to-destination 172.20.0.2:80

# MASQUERADE: 컨테이너 → 외부 통신 가능하게
sudo iptables -t nat -A POSTROUTING \
    -s 172.20.0.0/24 ! -o testbr0 \
    -j MASQUERADE
```

#### 학습 질문

1. veth pair가 "양쪽이 연결된 케이블"인 이유는?
2. 브릿지와 스위치의 유사점은?
3. `--network=host`가 성능상 유리한 이유는?

---

### 5단계: 전체 통합 - 컨테이너 실행 흐름 (container.py)

**학습 시간: 2-3시간**

#### docker run의 내부 동작

```
docker run -d --name web -p 8080:80 --memory=512m nginx

┌─────────────────────────────────────────────────────────────┐
│ 1. 이미지 레이어 준비                                         │
│    - nginx 이미지의 레이어들을 OverlayFS로 마운트               │
│    - 컨테이너용 upper layer 생성                              │
├─────────────────────────────────────────────────────────────┤
│ 2. cgroup 생성                                               │
│    - /sys/fs/cgroup/minidocker/container-xxx/ 생성           │
│    - memory.max = 536870912 (512MB)                         │
├─────────────────────────────────────────────────────────────┤
│ 3. fork() - 자식 프로세스 생성                                │
├─────────────────────────────────────────────────────────────┤
│ 4. 자식 프로세스에서:                                         │
│    a. unshare() - 새 namespace 생성                          │
│       CLONE_NEWPID | CLONE_NEWNS | CLONE_NEWUTS |           │
│       CLONE_NEWIPC | CLONE_NEWNET                           │
│    b. hostname 설정                                          │
│    c. /proc, /sys, /dev 마운트                               │
│    d. pivot_root() - 루트 파일시스템 변경                      │
│    e. 환경변수 설정                                           │
│    f. execve("/usr/sbin/nginx") - nginx 실행                 │
├─────────────────────────────────────────────────────────────┤
│ 5. 부모 프로세스에서:                                         │
│    a. 자식 PID를 cgroup에 추가                                │
│    b. 네트워크 설정 (veth, bridge 연결)                        │
│    c. 포트 매핑 iptables 규칙 추가                             │
└─────────────────────────────────────────────────────────────┘
```

#### 코드로 보는 실행 흐름

```python
# 파일: minidocker/container.py

def start(self) -> None:
    # 1. fork로 자식 프로세스 생성
    pid = os.fork()

    if pid == 0:
        # ========== 자식: 컨테이너 프로세스 ==========
        self._child_process(rootfs, child_sock)
    else:
        # ========== 부모: 설정 및 관리 ==========
        self.pid = pid
        self.cgroup_manager.add_process(pid)
        self.network_manager.connect_container(...)

def _child_process(self, rootfs, sync_sock):
    # 1. namespace 생성
    self.ns_manager.create_namespaces(['mnt', 'uts', 'ipc', 'pid', 'net'])

    # 2. 부모와 동기화 (네트워크 설정 대기)
    sync_sock.send(b'1')
    sync_sock.recv(1)

    # 3. PID 1이 되기 위해 다시 fork
    child_pid = os.fork()
    if child_pid != 0:
        os.waitpid(child_pid, 0)
        os._exit(0)

    # ========== 진짜 컨테이너 (PID 1) ==========

    # 4. 호스트명 설정
    self.ns_manager.set_hostname(self.config.hostname)

    # 5. 특수 파일시스템 마운트
    setup_container_mounts(rootfs, self.ns_manager)

    # 6. 루트 변경
    self._pivot_root(rootfs)

    # 7. 사용자 명령 실행
    os.execve(cmd[0], cmd, os.environ)
```

---

## 모듈별 심화 학습

### namespaces.py 심화

| 토픽 | 학습 내용 | 난이도 |
|------|----------|--------|
| User Namespace | UID/GID 매핑, rootless 컨테이너 | ★★★ |
| pivot_root vs chroot | 보안 차이, 탈출 취약점 | ★★☆ |
| Namespace 조합 | 어떤 순서로 생성해야 하는가 | ★★☆ |

### cgroups.py 심화

| 토픽 | 학습 내용 | 난이도 |
|------|----------|--------|
| cgroups v2 통합 구조 | 단일 계층 vs v1 다중 계층 | ★★☆ |
| CPU bandwidth control | CFS scheduler와 quota | ★★★ |
| Memory pressure | memory.pressure와 PSI | ★★★ |

### image.py 심화

| 토픽 | 학습 내용 | 난이도 |
|------|----------|--------|
| Content-addressable storage | 레이어 ID가 해시인 이유 | ★★☆ |
| 이미지 매니페스트 | OCI Image Spec | ★★☆ |
| 빌드 캐시 | 레이어 재사용 최적화 | ★★★ |

### network.py 심화

| 토픽 | 학습 내용 | 난이도 |
|------|----------|--------|
| CNI (Container Network Interface) | 플러그인 구조 | ★★★ |
| Overlay Network | VXLAN, multi-host 통신 | ★★★ |
| Service Mesh | 사이드카 프록시 패턴 | ★★★ |

---

## 실습 과제

### 과제 1: 기본 (난이도 ★☆☆)

**목표**: 컨테이너 생성 및 실행

```bash
# 1. Alpine 이미지 준비
sudo python -m minidocker import /tmp/alpine-rootfs alpine:latest

# 2. 컨테이너 실행
sudo python -m minidocker run alpine:latest /bin/sh -c "echo Hello from container"

# 3. 호스트명 확인
sudo python -m minidocker run --hostname=mycontainer alpine:latest hostname
```

### 과제 2: 중급 (난이도 ★★☆)

**목표**: 리소스 제한 테스트

```bash
# 1. 메모리 제한 테스트
sudo python -m minidocker run --memory=50m alpine:latest \
    /bin/sh -c "dd if=/dev/zero of=/tmp/test bs=1M count=100"
# 예상: OOM으로 실패

# 2. CPU 제한 테스트
sudo python -m minidocker run --cpus=0.5 alpine:latest \
    /bin/sh -c "while true; do :; done" &

# top으로 CPU 사용률 확인 (50% 이하여야 함)
```

### 과제 3: 고급 (난이도 ★★★)

**목표**: 네트워크 포트 매핑

```bash
# 1. 웹 서버 컨테이너 실행
sudo python -m minidocker run -d -p 8080:80 alpine:latest \
    /bin/sh -c "while true; do echo -e 'HTTP/1.1 200 OK\r\n\r\nHello' | nc -l -p 80; done"

# 2. 호스트에서 접속 테스트
curl http://localhost:8080
```

### 과제 4: 도전 (난이도 ★★★)

**목표**: 새로운 기능 구현

다음 중 하나를 선택하여 구현해보세요:

1. **볼륨 드라이버**: tmpfs, bind mount 외에 NFS 볼륨 지원
2. **헬스체크**: `HEALTHCHECK` 명령어 구현
3. **로그 드라이버**: 컨테이너 로그를 파일로 저장
4. **시크릿 관리**: 민감 정보를 안전하게 컨테이너에 전달

---

## 트러블슈팅

### 자주 발생하는 오류

#### 1. Permission denied

```bash
# 원인: root 권한 필요
# 해결:
sudo python -m minidocker run ...
```

#### 2. unshare: Operation not permitted

```bash
# 원인: 커널 기능 제한 (특히 User namespace)
# 해결:
echo 1 | sudo tee /proc/sys/kernel/unprivileged_userns_clone
```

#### 3. pivot_root: Invalid argument

```bash
# 원인: new_root가 마운트 포인트가 아님
# 해결: bind mount 먼저 수행
mount --bind /new_root /new_root
```

#### 4. cgroup: No such file or directory

```bash
# 원인: cgroups v2가 마운트되지 않음
# 해결:
mount -t cgroup2 none /sys/fs/cgroup
```

---

## 참고 자료

### 공식 문서

- [Linux Namespaces man page](https://man7.org/linux/man-pages/man7/namespaces.7.html)
- [cgroups v2 Documentation](https://www.kernel.org/doc/html/latest/admin-guide/cgroup-v2.html)
- [OverlayFS Documentation](https://www.kernel.org/doc/html/latest/filesystems/overlayfs.html)
- [OCI Runtime Specification](https://github.com/opencontainers/runtime-spec)

### 추천 도서

- "Container Security" by Liz Rice
- "Docker Deep Dive" by Nigel Poulton
- "Linux Kernel Development" by Robert Love

### 관련 프로젝트

- [runc](https://github.com/opencontainers/runc) - OCI 런타임 참조 구현
- [containerd](https://github.com/containerd/containerd) - 컨테이너 런타임
- [crun](https://github.com/containers/crun) - C로 작성된 빠른 OCI 런타임
- [bocker](https://github.com/p8952/bocker) - Bash로 작성된 도커

### 온라인 자료

- [Containers from Scratch (Liz Rice)](https://www.youtube.com/watch?v=8fi7uSYlOdc)
- [What's a Linux Container?](https://www.redhat.com/en/topics/containers/whats-a-linux-container)
- [Docker Internals](http://docker-saigon.github.io/post/Docker-Internals/)

---

## 학습 체크리스트

학습을 완료하면서 체크해보세요:

### Namespace
- [ ] 6가지 namespace 종류와 역할을 설명할 수 있다
- [ ] `unshare` 명령어로 격리된 환경을 만들 수 있다
- [ ] `/proc/[pid]/ns/` 디렉토리의 의미를 안다

### cgroups
- [ ] cgroups로 메모리/CPU를 제한할 수 있다
- [ ] OOM Killer의 동작을 이해한다
- [ ] cgroups v1과 v2의 차이를 설명할 수 있다

### Filesystem
- [ ] OverlayFS 마운트를 직접 수행할 수 있다
- [ ] Copy-on-Write의 장점을 설명할 수 있다
- [ ] 이미지 레이어 공유의 이점을 안다

### Networking
- [ ] veth pair를 생성하고 namespace간 연결할 수 있다
- [ ] Linux bridge의 역할을 이해한다
- [ ] iptables NAT로 포트 포워딩을 설정할 수 있다

### 통합
- [ ] `docker run`의 전체 실행 흐름을 설명할 수 있다
- [ ] 컨테이너와 VM의 차이를 명확히 설명할 수 있다
- [ ] 컨테이너 보안의 한계를 이해한다

---

## 마무리

이 프로젝트를 통해 도커가 "마법"이 아니라 Linux 커널 기능들의 조합임을 이해하셨기를 바랍니다.

핵심 통찰:
> **컨테이너 = Namespace(격리) + cgroups(제한) + Union FS(이미지) + Network(연결)**

더 깊이 학습하고 싶다면 실제 runc 소스코드를 읽어보시는 것을 추천합니다. 이 프로젝트에서 배운 개념들이 그대로 적용되어 있습니다.

Happy Learning! 🐳
