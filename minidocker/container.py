"""
container.py - 컨테이너 런타임 핵심 구현

이 파일은 도커의 심장부입니다.
namespaces, cgroups, overlay filesystem을 조합하여
실제 컨테이너를 생성하고 실행합니다.

컨테이너 생성 과정:
1. 이미지에서 rootfs 준비 (OverlayFS)
2. cgroup 생성 및 리소스 제한 설정
3. namespace 생성 (fork 후 unshare)
4. 호스트명 설정 (UTS namespace)
5. 네트워크 설정 (veth, bridge)
6. 특수 파일시스템 마운트 (/proc, /sys, /dev)
7. pivot_root로 루트 변경
8. 사용자 프로세스 실행 (execve)

도커 아키텍처와 비교:
- dockerd (daemon): 컨테이너 관리, API 서버
- containerd: 컨테이너 라이프사이클 관리
- runc: OCI 런타임, 실제 컨테이너 생성
이 구현은 runc의 역할을 수행합니다.
"""

import os
import sys
import json
import uuid
import signal
import ctypes
import socket
import struct
from typing import Dict, List, Optional, Any
from datetime import datetime
from pathlib import Path

from .namespaces import (
    NamespaceManager,
    CLONE_NEWPID, CLONE_NEWNS, CLONE_NEWUTS,
    CLONE_NEWIPC, CLONE_NEWNET, CLONE_NEWUSER,
    MS_BIND, MS_REC, MS_PRIVATE, MS_RDONLY,
    MS_NOSUID, MS_NOEXEC, MS_NODEV,
    setup_container_mounts
)
from .cgroups import CgroupsManager, parse_memory_string, parse_cpu_string
from .image import Image, OverlayFS, ImageManager
from .network import NetworkManager, setup_resolv_conf, setup_hosts


# 기본 저장소 경로
DEFAULT_STORAGE_PATH = "/var/lib/minidocker"

# Linux 환경 확인
IS_LINUX = sys.platform.startswith('linux')

# libc 함수들 (Linux에서만)
libc = None
if IS_LINUX:
    try:
        libc = ctypes.CDLL("libc.so.6", use_errno=True)
    except OSError:
        pass


class ContainerConfig:
    """
    컨테이너 설정

    docker run 옵션들을 구조화합니다.
    """

    def __init__(self):
        # 기본 설정
        self.image: str = ""
        self.command: List[str] = []
        self.name: Optional[str] = None
        self.hostname: Optional[str] = None

        # 리소스 제한
        self.memory_limit: Optional[int] = None      # bytes
        self.cpu_limit: Optional[float] = None       # cores
        self.cpu_shares: int = 1024
        self.pids_limit: Optional[int] = None

        # 네트워크
        self.network: str = "bridge"
        self.port_mappings: List[str] = []           # ["8080:80", "443:443"]
        self.dns: List[str] = []

        # 볼륨
        self.volumes: List[str] = []                 # ["/host/path:/container/path"]
        self.read_only: bool = False

        # 환경 변수
        self.env: Dict[str, str] = {}

        # 사용자
        self.user: Optional[str] = None
        self.working_dir: str = "/"

        # 기타
        self.detach: bool = False
        self.tty: bool = False
        self.stdin_open: bool = False
        self.privileged: bool = False

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ContainerConfig":
        """딕셔너리에서 설정 로드"""
        config = cls()
        for key, value in data.items():
            if hasattr(config, key):
                setattr(config, key, value)
        return config

    def to_dict(self) -> Dict[str, Any]:
        """설정을 딕셔너리로 변환"""
        return {
            key: getattr(self, key)
            for key in dir(self)
            if not key.startswith('_') and not callable(getattr(self, key))
        }


class Container:
    """
    컨테이너 클래스

    단일 컨테이너의 라이프사이클을 관리합니다.
    """

    # 컨테이너 상태
    STATUS_CREATED = "created"
    STATUS_RUNNING = "running"
    STATUS_PAUSED = "paused"
    STATUS_STOPPED = "stopped"
    STATUS_DEAD = "dead"

    def __init__(self, container_id: str = None,
                 storage_path: str = DEFAULT_STORAGE_PATH):
        self.id = container_id or self._generate_id()
        self.short_id = self.id[:12]
        self.storage_path = storage_path
        self.container_path = os.path.join(storage_path, "containers", self.id)

        # 런타임 상태
        self.pid: Optional[int] = None
        self.status: str = self.STATUS_CREATED
        self.created_at: str = ""
        self.started_at: Optional[str] = None
        self.finished_at: Optional[str] = None
        self.exit_code: Optional[int] = None

        # 설정 및 관리자
        self.config: Optional[ContainerConfig] = None
        self.network_config: Dict[str, Any] = {}

        # 컴포넌트
        self.ns_manager = NamespaceManager()
        self.cgroup_manager: Optional[CgroupsManager] = None
        self.overlay: Optional[OverlayFS] = None
        self.network_manager = NetworkManager(storage_path)

    def _generate_id(self) -> str:
        """64자리 컨테이너 ID 생성"""
        return uuid.uuid4().hex + uuid.uuid4().hex

    @property
    def config_path(self) -> str:
        """컨테이너 설정 파일 경로"""
        return os.path.join(self.container_path, "config.json")

    @property
    def state_path(self) -> str:
        """컨테이너 상태 파일 경로"""
        return os.path.join(self.container_path, "state.json")

    @property
    def rootfs_path(self) -> str:
        """컨테이너 rootfs 경로"""
        return os.path.join(self.container_path, "rootfs")

    def create(self, config: ContainerConfig) -> None:
        """
        컨테이너 생성 (docker create)

        이미지로부터 rootfs를 준비하고
        컨테이너 메타데이터를 저장합니다.
        """
        self.config = config
        self.created_at = datetime.utcnow().isoformat() + "Z"

        # 컨테이너 디렉토리 생성
        os.makedirs(self.container_path, exist_ok=True)

        # 이름 설정
        if not config.name:
            config.name = self._generate_name()

        # 호스트명 설정
        if not config.hostname:
            config.hostname = self.short_id

        # 1. 이미지에서 rootfs 준비
        self._prepare_rootfs()

        # 2. cgroup 생성
        self.cgroup_manager = CgroupsManager(self.id)
        self.cgroup_manager.create()

        # 3. 리소스 제한 설정
        self._apply_resource_limits()

        # 4. 설정 저장
        self._save_config()
        self._save_state()

        print(f"Container {self.short_id} created")

    def _prepare_rootfs(self) -> None:
        """
        이미지로부터 rootfs 준비

        OverlayFS를 사용하여 이미지 레이어들을 합치고
        컨테이너의 쓰기 레이어를 추가합니다.
        """
        image_manager = ImageManager(self.storage_path)

        # 이미지 로드
        image_parts = self.config.image.split(':')
        name = image_parts[0]
        tag = image_parts[1] if len(image_parts) > 1 else 'latest'

        image = Image(name, tag, self.storage_path)

        try:
            image.load()
            layers = image.get_layers()
            layer_paths = [l.diff_path for l in layers]

            # OverlayFS 마운트
            self.overlay = OverlayFS(self.id, self.storage_path)

            try:
                rootfs = self.overlay.mount(layer_paths)
            except RuntimeError:
                # OverlayFS 실패 시 간단한 복사 방식 사용
                rootfs = self.overlay.mount_simple(layer_paths)

        except FileNotFoundError:
            # 이미지가 없으면 빈 rootfs 생성
            os.makedirs(self.rootfs_path, exist_ok=True)
            print(f"Warning: Image '{self.config.image}' not found, using empty rootfs")

    def _apply_resource_limits(self) -> None:
        """cgroup을 통한 리소스 제한 적용"""
        if not self.cgroup_manager:
            return

        if self.config.memory_limit:
            self.cgroup_manager.set_memory_limit(self.config.memory_limit)

        if self.config.cpu_limit:
            self.cgroup_manager.set_cpu_limit(self.config.cpu_limit)

        if self.config.cpu_shares != 1024:
            self.cgroup_manager.set_cpu_shares(self.config.cpu_shares)

        if self.config.pids_limit:
            self.cgroup_manager.set_pids_limit(self.config.pids_limit)

    def start(self) -> None:
        """
        컨테이너 시작 (docker start)

        fork()를 통해 자식 프로세스를 생성하고
        namespace 격리된 환경에서 사용자 명령을 실행합니다.
        """
        if self.status == self.STATUS_RUNNING:
            print(f"Container {self.short_id} is already running")
            return

        # rootfs 확인
        rootfs = self.overlay.merged_path if self.overlay else self.rootfs_path
        if not os.path.exists(rootfs):
            raise RuntimeError(f"Rootfs not found: {rootfs}")

        # 동기화용 소켓 쌍 생성
        # 부모-자식 간 통신에 사용
        parent_sock, child_sock = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)

        # fork!
        pid = os.fork()

        if pid == 0:
            # ========== 자식 프로세스 (컨테이너) ==========
            parent_sock.close()

            try:
                self._child_process(rootfs, child_sock)
            except Exception as e:
                print(f"Container error: {e}", file=sys.stderr)
                os._exit(1)
        else:
            # ========== 부모 프로세스 ==========
            child_sock.close()

            self.pid = pid
            self.status = self.STATUS_RUNNING
            self.started_at = datetime.utcnow().isoformat() + "Z"

            # 자식이 namespace 설정을 마칠 때까지 대기
            parent_sock.recv(1)

            # cgroup에 프로세스 추가
            if self.cgroup_manager:
                self.cgroup_manager.add_process(pid)

            # 네트워크 설정
            if self.config.network != "host" and self.config.network != "none":
                self.network_config = self.network_manager.connect_container(
                    self.id, pid,
                    self.config.network,
                    self.config.port_mappings
                )

            # 자식에게 계속 진행하라고 신호
            parent_sock.send(b'1')
            parent_sock.close()

            # 상태 저장
            self._save_state()

            print(f"Container {self.short_id} started (PID: {pid})")

            # 포그라운드 모드면 대기
            if not self.config.detach:
                self.wait()

    def _child_process(self, rootfs: str, sync_sock: socket.socket) -> None:
        """
        자식 프로세스에서 실행되는 컨테이너 초기화

        이 함수가 도커 컨테이너의 핵심 로직입니다.
        """
        # 1. 새로운 namespace 생성
        # PID namespace는 fork 후에 적용되므로 여기서 unshare
        namespaces = ['mnt', 'uts', 'ipc', 'pid']

        if self.config.network != "host":
            namespaces.append('net')

        self.ns_manager.create_namespaces(namespaces)

        # 부모에게 namespace 준비 완료 신호
        sync_sock.send(b'1')

        # 부모의 네트워크 설정 완료 대기
        sync_sock.recv(1)
        sync_sock.close()

        # PID namespace 적용을 위해 다시 fork
        child_pid = os.fork()
        if child_pid != 0:
            # 중간 프로세스는 자식 대기 후 종료
            _, status = os.waitpid(child_pid, 0)
            os._exit(os.WEXITSTATUS(status) if os.WIFEXITED(status) else 1)

        # ========== 실제 컨테이너 프로세스 (PID 1) ==========

        # 2. 호스트명 설정
        self.ns_manager.set_hostname(self.config.hostname)

        # 3. 루트 파일시스템을 private으로 설정
        # 마운트 이벤트가 호스트로 전파되지 않도록
        self.ns_manager.mount(None, "/", None, MS_PRIVATE | MS_REC)

        # 4. 볼륨 마운트
        self._mount_volumes(rootfs)

        # 5. 특수 파일시스템 마운트 (/proc, /sys, /dev)
        setup_container_mounts(rootfs, self.ns_manager)

        # 6. DNS 설정
        setup_resolv_conf(
            rootfs,
            self.config.dns if self.config.dns else None
        )

        # 7. /etc/hosts 설정
        container_ip = self.network_config.get("ip_address", "127.0.0.1")
        setup_hosts(rootfs, self.config.hostname, container_ip)

        # 8. pivot_root로 루트 파일시스템 변경
        self._pivot_root(rootfs)

        # 9. 환경 변수 설정
        self._setup_environment()

        # 10. 작업 디렉토리 변경
        os.chdir(self.config.working_dir)

        # 11. 사용자 변경 (지정된 경우)
        if self.config.user:
            self._drop_privileges()

        # 12. 사용자 명령 실행
        cmd = self.config.command
        if not cmd:
            cmd = ["/bin/sh"]

        # execve로 프로세스 교체
        os.execve(cmd[0], cmd, os.environ)

    def _mount_volumes(self, rootfs: str) -> None:
        """
        볼륨 바인드 마운트

        docker run -v /host/path:/container/path 옵션의 구현입니다.
        """
        for volume in self.config.volumes:
            parts = volume.split(':')
            if len(parts) < 2:
                continue

            host_path = parts[0]
            container_path = parts[1]
            options = parts[2] if len(parts) > 2 else 'rw'

            # 컨테이너 내 마운트 포인트 생성
            mount_point = os.path.join(rootfs, container_path.lstrip('/'))
            os.makedirs(mount_point, exist_ok=True)

            # 바인드 마운트
            flags = MS_BIND | MS_REC
            if 'ro' in options:
                flags |= MS_RDONLY

            self.ns_manager.mount(host_path, mount_point, None, flags)

    def _pivot_root(self, new_root: str) -> None:
        """
        pivot_root로 루트 파일시스템 변경

        chroot보다 안전한 방식으로 루트를 변경합니다.
        """
        # pivot_root는 new_root가 마운트 포인트여야 함
        # bind mount로 자기 자신을 마운트
        self.ns_manager.mount(new_root, new_root, None, MS_BIND | MS_REC)

        # 이전 루트를 옮길 디렉토리 생성
        old_root = os.path.join(new_root, ".pivot_root")
        os.makedirs(old_root, exist_ok=True)

        # 현재 디렉토리를 new_root로 변경
        os.chdir(new_root)

        # pivot_root 실행
        self.ns_manager.pivot_root(".", ".pivot_root")

        # 이전 루트 언마운트
        self.ns_manager.umount("/.pivot_root")
        os.rmdir("/.pivot_root")

    def _setup_environment(self) -> None:
        """환경 변수 설정"""
        # 기본 환경 변수
        os.environ.clear()
        os.environ["PATH"] = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
        os.environ["TERM"] = "xterm"
        os.environ["HOME"] = "/root"
        os.environ["HOSTNAME"] = self.config.hostname

        # 이미지 환경 변수 (나중에 이미지 config에서 로드)

        # 사용자 지정 환경 변수
        for key, value in self.config.env.items():
            os.environ[key] = value

    def _drop_privileges(self) -> None:
        """사용자 권한 변경"""
        import pwd
        import grp

        user = self.config.user
        if ':' in user:
            user, group = user.split(':')
        else:
            group = user

        try:
            # 사용자 정보 조회
            pw = pwd.getpwnam(user)
            uid = pw.pw_uid
            gid = pw.pw_gid

            # 그룹이 지정된 경우
            if group != user:
                gr = grp.getgrnam(group)
                gid = gr.gr_gid

            # 그룹 변경
            os.setgid(gid)
            os.setgroups([])

            # 사용자 변경
            os.setuid(uid)

            # HOME 환경 변수 업데이트
            os.environ["HOME"] = pw.pw_dir
            os.environ["USER"] = user

        except KeyError:
            # 숫자 UID로 시도
            try:
                uid = int(user)
                os.setuid(uid)
            except ValueError:
                pass

    def stop(self, timeout: int = 10) -> None:
        """
        컨테이너 중지 (docker stop)

        SIGTERM 전송 후 timeout 내에 종료되지 않으면 SIGKILL
        """
        if self.status != self.STATUS_RUNNING:
            return

        if self.pid:
            # SIGTERM 전송
            sigterm = getattr(signal, 'SIGTERM', 15)
            sigkill = getattr(signal, 'SIGKILL', 9)

            try:
                os.kill(self.pid, sigterm)
            except OSError:
                pass

            # timeout 동안 대기
            import time
            for _ in range(timeout):
                try:
                    pid, status = os.waitpid(self.pid, os.WNOHANG)
                    if pid != 0:
                        self._handle_exit(status)
                        return
                except ChildProcessError:
                    break
                time.sleep(1)

            # timeout 초과 시 SIGKILL
            try:
                os.kill(self.pid, sigkill)
                os.waitpid(self.pid, 0)
            except OSError:
                pass

        self.status = self.STATUS_STOPPED
        self.finished_at = datetime.utcnow().isoformat() + "Z"
        self._cleanup()
        self._save_state()

        print(f"Container {self.short_id} stopped")

    def kill(self, signal_num: int = None) -> None:
        """
        컨테이너에 시그널 전송 (docker kill)
        """
        if signal_num is None:
            signal_num = getattr(signal, 'SIGKILL', 9)  # SIGKILL = 9

        if self.pid:
            try:
                os.kill(self.pid, signal_num)
            except OSError:
                pass

    def wait(self) -> int:
        """
        컨테이너 종료 대기 (docker wait)

        Returns:
            종료 코드
        """
        if self.pid:
            try:
                _, status = os.waitpid(self.pid, 0)
                self._handle_exit(status)
            except ChildProcessError:
                pass

        return self.exit_code or 0

    def _handle_exit(self, status: int) -> None:
        """프로세스 종료 처리"""
        if os.WIFEXITED(status):
            self.exit_code = os.WEXITSTATUS(status)
        elif os.WIFSIGNALED(status):
            self.exit_code = 128 + os.WTERMSIG(status)

        self.status = self.STATUS_STOPPED
        self.finished_at = datetime.utcnow().isoformat() + "Z"
        self._cleanup()
        self._save_state()

    def _cleanup(self) -> None:
        """리소스 정리"""
        # 네트워크 정리
        self.network_manager.disconnect_container(self.id, self.config.network)

        # cgroup 정리
        if self.cgroup_manager:
            self.cgroup_manager.cleanup()

        # OverlayFS 정리 (stop에서는 안 함, rm에서 수행)

    def remove(self, force: bool = False) -> None:
        """
        컨테이너 제거 (docker rm)
        """
        if self.status == self.STATUS_RUNNING:
            if force:
                self.kill()
            else:
                raise RuntimeError(f"Container {self.short_id} is running. Stop or use -f")

        # OverlayFS 정리
        if self.overlay:
            self.overlay.cleanup()

        # 컨테이너 디렉토리 제거
        import shutil
        if os.path.exists(self.container_path):
            shutil.rmtree(self.container_path)

        print(f"Container {self.short_id} removed")

    def exec(self, command: List[str], user: str = None) -> int:
        """
        실행 중인 컨테이너에서 명령 실행 (docker exec)

        Args:
            command: 실행할 명령
            user: 실행 사용자

        Returns:
            명령 종료 코드
        """
        if self.status != self.STATUS_RUNNING:
            raise RuntimeError(f"Container {self.short_id} is not running")

        pid = os.fork()

        if pid == 0:
            # 자식 프로세스: 컨테이너 namespace에 진입
            try:
                # 각 namespace에 진입
                for ns_type in ['mnt', 'uts', 'ipc', 'pid', 'net']:
                    try:
                        self.ns_manager.enter_namespace(self.pid, ns_type)
                    except OSError:
                        pass

                # 환경 변수 설정
                self._setup_environment()

                # 사용자 변경
                if user:
                    self.config.user = user
                    self._drop_privileges()

                # 명령 실행
                os.execve(command[0], command, os.environ)

            except Exception as e:
                print(f"Exec error: {e}", file=sys.stderr)
                os._exit(1)
        else:
            # 부모: 자식 대기
            _, status = os.waitpid(pid, 0)
            if os.WIFEXITED(status):
                return os.WEXITSTATUS(status)
            return 1

    def logs(self, follow: bool = False, tail: int = None) -> str:
        """
        컨테이너 로그 조회 (docker logs)

        실제로는 컨테이너의 stdout/stderr를 파일로 캡처해야 함
        여기서는 간단히 로그 파일 경로만 반환
        """
        log_path = os.path.join(self.container_path, "container.log")
        if os.path.exists(log_path):
            with open(log_path) as f:
                return f.read()
        return ""

    def _generate_name(self) -> str:
        """랜덤 컨테이너 이름 생성"""
        import random
        adjectives = ["happy", "sleepy", "hungry", "busy", "lazy", "brave"]
        nouns = ["panda", "tiger", "eagle", "shark", "whale", "wolf"]
        return f"{random.choice(adjectives)}_{random.choice(nouns)}"

    def _save_config(self) -> None:
        """설정 저장"""
        with open(self.config_path, 'w') as f:
            json.dump(self.config.to_dict(), f, indent=2)

    def _save_state(self) -> None:
        """상태 저장"""
        state = {
            "id": self.id,
            "name": self.config.name if self.config else None,
            "pid": self.pid,
            "status": self.status,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "exit_code": self.exit_code,
            "network": self.network_config,
        }
        with open(self.state_path, 'w') as f:
            json.dump(state, f, indent=2)

    def load(self) -> None:
        """저장된 컨테이너 로드"""
        if os.path.exists(self.state_path):
            with open(self.state_path) as f:
                state = json.load(f)
                self.pid = state.get("pid")
                self.status = state.get("status", self.STATUS_CREATED)
                self.created_at = state.get("created_at", "")
                self.started_at = state.get("started_at")
                self.finished_at = state.get("finished_at")
                self.exit_code = state.get("exit_code")
                self.network_config = state.get("network", {})

        if os.path.exists(self.config_path):
            with open(self.config_path) as f:
                self.config = ContainerConfig.from_dict(json.load(f))


class ContainerManager:
    """
    컨테이너 관리자

    docker daemon의 역할 일부를 수행합니다.
    """

    def __init__(self, storage_path: str = DEFAULT_STORAGE_PATH):
        self.storage_path = storage_path
        self.containers_path = os.path.join(storage_path, "containers")
        os.makedirs(self.containers_path, exist_ok=True)

    def list(self, all: bool = False) -> List[Dict[str, Any]]:
        """
        컨테이너 목록 (docker ps)

        Args:
            all: 모든 컨테이너 표시 (중지된 것 포함)
        """
        containers = []

        if not os.path.exists(self.containers_path):
            return containers

        for container_id in os.listdir(self.containers_path):
            container = Container(container_id, self.storage_path)
            try:
                container.load()

                if not all and container.status != Container.STATUS_RUNNING:
                    continue

                containers.append({
                    "id": container.short_id,
                    "name": container.config.name if container.config else "",
                    "image": container.config.image if container.config else "",
                    "status": container.status,
                    "created": container.created_at,
                    "ports": container.config.port_mappings if container.config else [],
                })
            except Exception:
                pass

        return containers

    def get(self, container_id: str) -> Container:
        """컨테이너 ID 또는 이름으로 조회"""
        # ID로 먼저 검색
        for cid in os.listdir(self.containers_path):
            if cid.startswith(container_id):
                container = Container(cid, self.storage_path)
                container.load()
                return container

        # 이름으로 검색
        for cid in os.listdir(self.containers_path):
            container = Container(cid, self.storage_path)
            try:
                container.load()
                if container.config and container.config.name == container_id:
                    return container
            except Exception:
                pass

        raise KeyError(f"Container not found: {container_id}")

    def run(self, config: ContainerConfig) -> Container:
        """
        컨테이너 생성 및 실행 (docker run)

        create + start를 합친 편의 함수
        """
        container = Container(storage_path=self.storage_path)
        container.create(config)
        container.start()
        return container

    def inspect(self, container_id: str) -> Dict[str, Any]:
        """
        컨테이너 상세 정보 (docker inspect)
        """
        container = self.get(container_id)

        return {
            "Id": container.id,
            "Name": container.config.name,
            "Created": container.created_at,
            "State": {
                "Status": container.status,
                "Running": container.status == Container.STATUS_RUNNING,
                "Pid": container.pid,
                "ExitCode": container.exit_code,
                "StartedAt": container.started_at,
                "FinishedAt": container.finished_at,
            },
            "Config": container.config.to_dict() if container.config else {},
            "NetworkSettings": container.network_config,
        }

    def stats(self, container_id: str) -> Dict[str, Any]:
        """
        컨테이너 리소스 사용량 (docker stats)
        """
        container = self.get(container_id)

        if container.cgroup_manager is None:
            container.cgroup_manager = CgroupsManager(container.id)

        return container.cgroup_manager.get_stats()
