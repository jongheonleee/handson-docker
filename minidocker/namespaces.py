"""
namespaces.py - Linux Namespace 구현

Linux Namespace는 도커 컨테이너 격리의 핵심입니다.
각 namespace는 시스템 리소스의 특정 측면을 격리합니다:

- CLONE_NEWPID:  PID namespace - 프로세스 ID 격리 (컨테이너 내에서 PID 1부터 시작)
- CLONE_NEWNS:   Mount namespace - 파일시스템 마운트 포인트 격리
- CLONE_NEWUTS:  UTS namespace - 호스트명, 도메인명 격리
- CLONE_NEWIPC:  IPC namespace - 프로세스간 통신 격리
- CLONE_NEWNET:  Network namespace - 네트워크 스택 격리
- CLONE_NEWUSER: User namespace - UID/GID 매핑 격리
"""

import ctypes
import os
import sys
from ctypes import c_int, c_void_p, c_char_p, c_ulong, c_size_t

# Linux 환경 확인
IS_LINUX = sys.platform.startswith('linux')

# libc 로드 (Linux에서만)
libc = None
if IS_LINUX:
    try:
        libc = ctypes.CDLL("libc.so.6", use_errno=True)
    except OSError:
        pass

# ============================================================
# Linux Namespace 플래그 상수
# 이 값들은 Linux 커널 헤더(include/uapi/linux/sched.h)에서 정의됨
# ============================================================

CLONE_NEWNS = 0x00020000    # Mount namespace
CLONE_NEWUTS = 0x04000000   # UTS namespace (hostname)
CLONE_NEWIPC = 0x08000000   # IPC namespace
CLONE_NEWPID = 0x20000000   # PID namespace
CLONE_NEWNET = 0x40000000   # Network namespace
CLONE_NEWUSER = 0x10000000  # User namespace
CLONE_NEWCGROUP = 0x02000000  # Cgroup namespace

# 모든 namespace 플래그 조합
ALL_NAMESPACES = (
    CLONE_NEWNS |
    CLONE_NEWUTS |
    CLONE_NEWIPC |
    CLONE_NEWPID |
    CLONE_NEWNET
)


class NamespaceManager:
    """
    Linux Namespace를 관리하는 클래스

    도커가 컨테이너를 격리하는 방식을 그대로 구현합니다.
    """

    # namespace 이름과 플래그 매핑
    NAMESPACE_FLAGS = {
        'mnt': CLONE_NEWNS,      # 마운트 포인트 격리
        'uts': CLONE_NEWUTS,     # 호스트명 격리
        'ipc': CLONE_NEWIPC,     # IPC 격리
        'pid': CLONE_NEWPID,     # PID 격리
        'net': CLONE_NEWNET,     # 네트워크 격리
        'user': CLONE_NEWUSER,   # 사용자 격리
        'cgroup': CLONE_NEWCGROUP,  # cgroup 격리
    }

    def __init__(self):
        """namespace 관리자 초기화"""
        self._setup_syscalls()

    def _setup_syscalls(self):
        """
        Linux 시스템 콜 설정

        Python에서 직접 커널 시스템 콜을 호출하기 위해
        ctypes를 사용하여 libc 함수들을 설정합니다.
        """
        if not IS_LINUX or libc is None:
            # Linux가 아닌 환경에서는 스텁 함수 설정
            self._unshare = None
            self._setns = None
            self._sethostname = None
            self._mount = None
            self._umount = None
            self._pivot_root = None
            return

        # unshare(2) - 새로운 namespace 생성
        # int unshare(int flags);
        self._unshare = libc.unshare
        self._unshare.argtypes = [c_int]
        self._unshare.restype = c_int

        # setns(2) - 기존 namespace에 진입
        # int setns(int fd, int nstype);
        self._setns = libc.setns
        self._setns.argtypes = [c_int, c_int]
        self._setns.restype = c_int

        # sethostname(2) - 호스트명 설정
        # int sethostname(const char *name, size_t len);
        self._sethostname = libc.sethostname
        self._sethostname.argtypes = [c_char_p, c_size_t]
        self._sethostname.restype = c_int

        # mount(2) - 파일시스템 마운트
        # int mount(const char *source, const char *target,
        #           const char *filesystemtype, unsigned long mountflags,
        #           const void *data);
        self._mount = libc.mount
        self._mount.argtypes = [c_char_p, c_char_p, c_char_p, c_ulong, c_void_p]
        self._mount.restype = c_int

        # umount(2) - 파일시스템 언마운트
        self._umount = libc.umount
        self._umount.argtypes = [c_char_p]
        self._umount.restype = c_int

        # pivot_root(2) - 루트 파일시스템 변경
        # int pivot_root(const char *new_root, const char *put_old);
        self._pivot_root = libc.pivot_root
        self._pivot_root.argtypes = [c_char_p, c_char_p]
        self._pivot_root.restype = c_int

    def _check_linux(self):
        """Linux 환경인지 확인"""
        if not IS_LINUX:
            raise OSError("This feature requires Linux")

    def unshare(self, flags: int) -> None:
        """
        unshare(2) 시스템 콜 - 새로운 namespace 생성

        현재 프로세스를 지정된 namespace에서 분리하여
        새로운 namespace를 생성합니다.

        이것이 도커가 컨테이너를 생성할 때 사용하는 핵심 시스템 콜입니다.

        Args:
            flags: namespace 플래그 (CLONE_NEW* 상수들의 OR 조합)

        Raises:
            OSError: 시스템 콜 실패 시
        """
        self._check_linux()
        ret = self._unshare(flags)
        if ret != 0:
            errno = ctypes.get_errno()
            raise OSError(errno, f"unshare failed: {os.strerror(errno)}")

    def setns(self, fd: int, nstype: int = 0) -> None:
        """
        setns(2) 시스템 콜 - 기존 namespace에 진입

        파일 디스크립터가 가리키는 namespace에 현재 프로세스를 진입시킵니다.
        docker exec가 실행 중인 컨테이너에 진입할 때 사용됩니다.

        Args:
            fd: namespace 파일 디스크립터 (/proc/[pid]/ns/* 파일)
            nstype: namespace 타입 (0이면 fd의 타입 사용)
        """
        self._check_linux()
        ret = self._setns(fd, nstype)
        if ret != 0:
            errno = ctypes.get_errno()
            raise OSError(errno, f"setns failed: {os.strerror(errno)}")

    def set_hostname(self, hostname: str) -> None:
        """
        컨테이너의 호스트명 설정

        UTS namespace 내에서 호스트명을 설정합니다.
        이렇게 하면 컨테이너 내부에서 보이는 호스트명이
        호스트 시스템과 다르게 됩니다.

        Args:
            hostname: 설정할 호스트명
        """
        self._check_linux()
        hostname_bytes = hostname.encode('utf-8')
        ret = self._sethostname(hostname_bytes, len(hostname_bytes))
        if ret != 0:
            errno = ctypes.get_errno()
            raise OSError(errno, f"sethostname failed: {os.strerror(errno)}")

    def mount(self, source: str, target: str, fstype: str,
              flags: int = 0, data: str = None) -> None:
        """
        mount(2) 시스템 콜 - 파일시스템 마운트

        컨테이너의 파일시스템을 구성할 때 사용됩니다.

        Args:
            source: 마운트할 소스 (장치 또는 디렉토리)
            target: 마운트 포인트
            fstype: 파일시스템 타입 (proc, sysfs, tmpfs 등)
            flags: 마운트 플래그
            data: 파일시스템별 옵션
        """
        self._check_linux()
        source_b = source.encode('utf-8') if source else None
        target_b = target.encode('utf-8')
        fstype_b = fstype.encode('utf-8') if fstype else None
        data_b = data.encode('utf-8') if data else None

        ret = self._mount(source_b, target_b, fstype_b, flags, data_b)
        if ret != 0:
            errno = ctypes.get_errno()
            raise OSError(errno, f"mount failed: {os.strerror(errno)}")

    def umount(self, target: str) -> None:
        """파일시스템 언마운트"""
        self._check_linux()
        ret = self._umount(target.encode('utf-8'))
        if ret != 0:
            errno = ctypes.get_errno()
            raise OSError(errno, f"umount failed: {os.strerror(errno)}")

    def pivot_root(self, new_root: str, put_old: str) -> None:
        """
        pivot_root(2) 시스템 콜 - 루트 파일시스템 전환

        chroot보다 더 안전한 방식으로 루트 파일시스템을 변경합니다.
        도커는 pivot_root를 사용하여 컨테이너의 루트를 설정합니다.

        chroot vs pivot_root:
        - chroot: 단순히 '/'의 의미를 변경 (탈출 가능한 취약점 존재)
        - pivot_root: 실제로 루트 마운트 포인트를 교체 (더 안전)

        Args:
            new_root: 새로운 루트가 될 디렉토리
            put_old: 기존 루트를 옮길 디렉토리 (new_root 하위에 있어야 함)
        """
        self._check_linux()
        ret = self._pivot_root(
            new_root.encode('utf-8'),
            put_old.encode('utf-8')
        )
        if ret != 0:
            errno = ctypes.get_errno()
            raise OSError(errno, f"pivot_root failed: {os.strerror(errno)}")

    def create_namespaces(self, namespaces: list = None) -> None:
        """
        지정된 namespace들을 생성

        Args:
            namespaces: 생성할 namespace 이름 리스트
                       None이면 기본값 ['mnt', 'uts', 'ipc', 'pid', 'net'] 사용

        Example:
            >>> ns = NamespaceManager()
            >>> ns.create_namespaces(['pid', 'mnt', 'uts'])
        """
        if namespaces is None:
            namespaces = ['mnt', 'uts', 'ipc', 'pid', 'net']

        flags = 0
        for ns in namespaces:
            if ns in self.NAMESPACE_FLAGS:
                flags |= self.NAMESPACE_FLAGS[ns]

        self.unshare(flags)

    def enter_namespace(self, pid: int, ns_type: str) -> None:
        """
        실행 중인 컨테이너의 namespace에 진입

        docker exec 구현의 핵심입니다.
        /proc/[pid]/ns/ 디렉토리의 파일을 열어서 setns로 진입합니다.

        Args:
            pid: 대상 프로세스 PID
            ns_type: namespace 타입 ('mnt', 'uts', 'ipc', 'pid', 'net' 등)
        """
        ns_path = f"/proc/{pid}/ns/{ns_type}"

        with open(ns_path, 'r') as f:
            fd = f.fileno()
            self.setns(fd, self.NAMESPACE_FLAGS.get(ns_type, 0))


# ============================================================
# Mount 플래그 상수 (mount(2)에서 사용)
# ============================================================

MS_RDONLY = 1           # 읽기 전용 마운트
MS_NOSUID = 2           # SUID 비트 무시
MS_NODEV = 4            # 장치 파일 접근 불가
MS_NOEXEC = 8           # 실행 불가
MS_SYNCHRONOUS = 16     # 동기 쓰기
MS_REMOUNT = 32         # 다시 마운트
MS_MANDLOCK = 64        # 강제 잠금 허용
MS_DIRSYNC = 128        # 디렉토리 동기화
MS_NOATIME = 1024       # 접근 시간 갱신 안함
MS_NODIRATIME = 2048    # 디렉토리 접근 시간 갱신 안함
MS_BIND = 4096          # 바인드 마운트
MS_MOVE = 8192          # 마운트 포인트 이동
MS_REC = 16384          # 재귀적 마운트
MS_PRIVATE = 1 << 18    # 프라이빗 마운트
MS_SLAVE = 1 << 19      # 슬레이브 마운트
MS_SHARED = 1 << 20     # 공유 마운트


def setup_container_mounts(rootfs: str, ns_manager: NamespaceManager) -> None:
    """
    컨테이너의 특수 파일시스템 마운트 설정

    도커 컨테이너는 다음과 같은 특수 파일시스템들이 필요합니다:
    - /proc: 프로세스 정보 (ps, top 등이 사용)
    - /sys: 시스템/하드웨어 정보
    - /dev: 장치 파일들
    - /dev/pts: 의사 터미널

    Args:
        rootfs: 컨테이너 루트 파일시스템 경로
        ns_manager: NamespaceManager 인스턴스
    """
    # /proc 마운트 - 프로세스 정보
    proc_path = os.path.join(rootfs, 'proc')
    os.makedirs(proc_path, exist_ok=True)
    ns_manager.mount('proc', proc_path, 'proc', MS_NOSUID | MS_NOEXEC | MS_NODEV)

    # /sys 마운트 - 시스템 정보
    sys_path = os.path.join(rootfs, 'sys')
    os.makedirs(sys_path, exist_ok=True)
    ns_manager.mount('sysfs', sys_path, 'sysfs', MS_NOSUID | MS_NOEXEC | MS_NODEV)

    # /dev 마운트 - 장치 파일
    dev_path = os.path.join(rootfs, 'dev')
    os.makedirs(dev_path, exist_ok=True)
    ns_manager.mount('tmpfs', dev_path, 'tmpfs', MS_NOSUID, 'mode=755')

    # 필수 장치 파일 생성
    _create_device_nodes(dev_path)

    # /dev/pts 마운트 - 의사 터미널
    pts_path = os.path.join(dev_path, 'pts')
    os.makedirs(pts_path, exist_ok=True)
    ns_manager.mount('devpts', pts_path, 'devpts', MS_NOSUID | MS_NOEXEC,
                     'newinstance,ptmxmode=0666')

    # /dev/shm 마운트 - 공유 메모리
    shm_path = os.path.join(dev_path, 'shm')
    os.makedirs(shm_path, exist_ok=True)
    ns_manager.mount('tmpfs', shm_path, 'tmpfs', MS_NOSUID | MS_NODEV, 'mode=1777')


def _create_device_nodes(dev_path: str) -> None:
    """
    필수 장치 파일 생성

    컨테이너 내부에서 기본적인 I/O를 위해 필요한 장치 파일들:
    - /dev/null: 버림 장치
    - /dev/zero: 0 바이트 생성
    - /dev/random, /dev/urandom: 난수 생성
    - /dev/tty: 제어 터미널
    """
    devices = [
        # (이름, 타입, major, minor, 모드)
        ('null', 'c', 1, 3, 0o666),
        ('zero', 'c', 1, 5, 0o666),
        ('random', 'c', 1, 8, 0o666),
        ('urandom', 'c', 1, 9, 0o666),
        ('tty', 'c', 5, 0, 0o666),
        ('console', 'c', 5, 1, 0o620),
    ]

    for name, dtype, major, minor, mode in devices:
        path = os.path.join(dev_path, name)
        if not os.path.exists(path):
            # mknod로 장치 파일 생성
            # device number = major * 256 + minor
            dev_num = os.makedev(major, minor)
            os.mknod(path, mode | 0o020000, dev_num)  # 0o020000 = S_IFCHR (문자 장치)
