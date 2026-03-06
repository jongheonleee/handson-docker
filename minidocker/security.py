"""
security.py - 컨테이너 보안 구현 (Capabilities, Seccomp, AppArmor)

도커 컨테이너의 보안은 3개의 주요 기술로 구현됩니다:

1. Linux Capabilities (권한 세분화)
   - root의 모든 권한을 약 40개의 세분화된 capability로 분리
   - 컨테이너에는 필요한 capability만 부여
   - 예: CAP_NET_BIND_SERVICE만 있으면 1024 미만 포트 바인딩 가능

2. Seccomp BPF (시스템 콜 필터링)
   - Berkeley Packet Filter를 활용한 시스템 콜 필터
   - 화이트리스트 방식으로 약 300+ 시스템 콜 중 ~300개 허용
   - 위험한 시스템 콜 (reboot, kexec_load 등) 차단
   - prctl(PR_SET_SECCOMP)로 적용

3. AppArmor (강제 접근 제어)
   - MAC(Mandatory Access Control) 프레임워크
   - 프로세스가 접근할 수 있는 파일, 네트워크, capability를 정의
   - SELinux와 유사하지만 경로 기반으로 더 직관적

보안 계층 다이어그램:
    ┌─────────────────────────────────────┐
    │           Container Process          │
    │                                     │
    │  ┌─────────────────────────────────┐│
    │  │     AppArmor Profile            ││
    │  │  (파일 접근, 네트워크 제어)       ││
    │  │  ┌─────────────────────────────┐││
    │  │  │    Seccomp BPF              │││
    │  │  │  (시스템 콜 필터링)          │││
    │  │  │  ┌─────────────────────────┐│││
    │  │  │  │   Capabilities          ││││
    │  │  │  │  (권한 세분화)          ││││
    │  │  │  │  ┌─────────────────────┐││││
    │  │  │  │  │ Namespaces          │││││
    │  │  │  │  │ (격리)              │││││
    │  │  │  │  └─────────────────────┘││││
    │  │  │  └─────────────────────────┘│││
    │  │  └─────────────────────────────┘││
    │  └─────────────────────────────────┘│
    └─────────────────────────────────────┘
"""

import os
import sys
import json
import ctypes
from typing import Dict, List, Set, Optional, Any


# ============================================================
# Linux Capabilities
# include/uapi/linux/capability.h에서 정의된 상수
# ============================================================

# 모든 Linux Capabilities 매핑 (이름 → 커널 번호)
# 커널 번호는 capability 비트마스크 계산에 사용
CAPABILITY_MAP = {
    "CAP_CHOWN": 0,             # 파일 소유자 변경
    "CAP_DAC_OVERRIDE": 1,      # DAC(Discretionary Access Control) 우회
    "CAP_DAC_READ_SEARCH": 2,   # 읽기/검색 DAC 우회
    "CAP_FOWNER": 3,            # 파일 소유자 검사 우회
    "CAP_FSETID": 4,            # SUID/SGID 비트 설정
    "CAP_KILL": 5,              # 프로세스 시그널 전송
    "CAP_SETGID": 6,            # GID 변경
    "CAP_SETUID": 7,            # UID 변경
    "CAP_SETPCAP": 8,           # capability 이전
    "CAP_LINUX_IMMUTABLE": 9,   # 불변 파일 플래그 설정
    "CAP_NET_BIND_SERVICE": 10, # 1024 미만 포트 바인딩
    "CAP_NET_BROADCAST": 11,    # 브로드캐스트 전송
    "CAP_NET_ADMIN": 12,        # 네트워크 설정 관리
    "CAP_NET_RAW": 13,          # RAW/PACKET 소켓 사용
    "CAP_IPC_LOCK": 14,         # 메모리 잠금
    "CAP_IPC_OWNER": 15,        # IPC 소유자 검사 우회
    "CAP_SYS_MODULE": 16,       # 커널 모듈 로드/언로드
    "CAP_SYS_RAWIO": 17,        # RAW I/O 접근
    "CAP_SYS_CHROOT": 18,       # chroot 사용
    "CAP_SYS_PTRACE": 19,       # 프로세스 추적 (strace, gdb)
    "CAP_SYS_PACCT": 20,        # 프로세스 어카운팅
    "CAP_SYS_ADMIN": 21,        # 시스템 관리 (가장 강력, 가장 위험)
    "CAP_SYS_BOOT": 22,         # reboot 호출
    "CAP_SYS_NICE": 23,         # 프로세스 우선순위 변경
    "CAP_SYS_RESOURCE": 24,     # 리소스 제한 변경
    "CAP_SYS_TIME": 25,         # 시스템 시간 변경
    "CAP_SYS_TTY_CONFIG": 26,   # TTY 설정
    "CAP_MKNOD": 27,            # 장치 파일 생성
    "CAP_LEASE": 28,            # 파일 리스 설정
    "CAP_AUDIT_WRITE": 29,      # 감사 로그 기록
    "CAP_AUDIT_CONTROL": 30,    # 감사 설정 변경
    "CAP_SETFCAP": 31,          # 파일 capability 설정
    "CAP_MAC_OVERRIDE": 32,     # MAC 정책 우회
    "CAP_MAC_ADMIN": 33,        # MAC 설정 관리
    "CAP_SYSLOG": 34,           # syslog 접근
    "CAP_WAKE_ALARM": 35,       # 시스템 깨우기 타이머
    "CAP_BLOCK_SUSPEND": 36,    # 시스템 절전 모드 차단
    "CAP_AUDIT_READ": 37,       # 감사 로그 읽기
    "CAP_PERFMON": 38,          # 성능 모니터링
    "CAP_BPF": 39,              # BPF 프로그램 로드
    "CAP_CHECKPOINT_RESTORE": 40,  # 체크포인트/복원
}

ALL_CAPABILITIES = list(CAPABILITY_MAP.keys())

# 도커 기본 capabilities
# 컨테이너가 일반적인 작업을 수행하기 위해 필요한 최소한의 권한
DEFAULT_CAPABILITIES = [
    "CAP_CHOWN",            # 파일 소유자 변경 (패키지 설치 등)
    "CAP_DAC_OVERRIDE",     # 파일 권한 우회 (root로 모든 파일 접근)
    "CAP_FSETID",           # SUID/SGID 비트 설정
    "CAP_FOWNER",           # 파일 소유자 검사 우회
    "CAP_MKNOD",            # 장치 파일 생성
    "CAP_NET_RAW",          # ping 등 RAW 소켓 사용
    "CAP_SETGID",           # GID 변경 (su, sudo 등)
    "CAP_SETUID",           # UID 변경 (su, sudo 등)
    "CAP_SETFCAP",          # 파일 capability 설정
    "CAP_SETPCAP",          # capability 이전
    "CAP_NET_BIND_SERVICE", # 80, 443 등 well-known 포트 사용
    "CAP_SYS_CHROOT",       # chroot 사용
    "CAP_KILL",             # 시그널 전송 (프로세스 관리)
    "CAP_AUDIT_WRITE",      # 감사 로그 기록
]

# 위험한 capabilities - --privileged에서만 사용
# 이들을 부여하면 컨테이너가 호스트를 장악할 수 있음
DANGEROUS_CAPABILITIES = [
    "CAP_SYS_ADMIN",       # 마운트, namespace, 다양한 시스템 관리 → 컨테이너 탈출 가능
    "CAP_NET_ADMIN",       # 네트워크 설정 변경 → 트래픽 스니핑 가능
    "CAP_SYS_PTRACE",      # 다른 프로세스 추적 → 메모리 읽기/쓰기
    "CAP_SYS_MODULE",      # 커널 모듈 로드 → 루트킷 설치 가능
    "CAP_SYS_RAWIO",       # RAW I/O → 디스크 직접 접근
    "CAP_SYS_BOOT",        # 시스템 재부팅
    "CAP_SYS_TIME",        # 시스템 시간 변경 → 로그 조작 가능
    "CAP_SYS_RESOURCE",    # 리소스 제한 변경 → cgroup 탈출 가능
    "CAP_LINUX_IMMUTABLE", # 불변 파일 변경
    "CAP_IPC_LOCK",        # 메모리 잠금 → DoS 가능
    "CAP_IPC_OWNER",       # IPC 소유자 우회
    "CAP_SYS_PACCT",       # 프로세스 어카운팅
    "CAP_SYS_NICE",        # 프로세스 우선순위 → CPU 독점 가능
    "CAP_SYS_TTY_CONFIG",  # TTY 설정
    "CAP_LEASE",           # 파일 리스
    "CAP_AUDIT_CONTROL",   # 감사 설정 → 로그 비활성화 가능
    "CAP_AUDIT_READ",      # 감사 로그 읽기
    "CAP_MAC_OVERRIDE",    # MAC 정책 우회
    "CAP_MAC_ADMIN",       # MAC 관리
    "CAP_SYSLOG",          # syslog 접근
    "CAP_WAKE_ALARM",      # 깨우기 타이머
    "CAP_BLOCK_SUSPEND",   # 절전 모드 차단
    "CAP_DAC_READ_SEARCH", # 파일 검색 우회
    "CAP_NET_BROADCAST",   # 브로드캐스트
    "CAP_PERFMON",         # 성능 모니터링
    "CAP_BPF",             # BPF 프로그램
    "CAP_CHECKPOINT_RESTORE",  # 체크포인트
]


class CapabilityManager:
    """
    Linux Capabilities 관리자

    root 권한을 세분화하여 컨테이너에 필요한 최소한의 권한만 부여합니다.

    커널 내부 구조:
    각 프로세스는 4개의 capability 세트를 가짐:
    - effective: 현재 사용 가능한 capabilities
    - permitted: effective에 추가할 수 있는 capabilities의 상한
    - inheritable: execve()를 통해 전달될 수 있는 capabilities
    - ambient: 비특권 프로그램에도 전달되는 capabilities (Linux 4.3+)

    도커에서의 사용:
    - docker run: 기본 capability 세트 적용
    - docker run --cap-add=NET_ADMIN: capability 추가
    - docker run --cap-drop=CHOWN: capability 제거
    - docker run --privileged: 모든 capability 부여
    """

    def __init__(self, privileged: bool = False):
        """
        Args:
            privileged: True이면 모든 capability를 부여 (--privileged)
        """
        if privileged:
            self.effective: Set[str] = set(ALL_CAPABILITIES)
            self.permitted: Set[str] = set(ALL_CAPABILITIES)
        else:
            self.effective: Set[str] = set(DEFAULT_CAPABILITIES)
            self.permitted: Set[str] = set(DEFAULT_CAPABILITIES)
        self.inheritable: Set[str] = set()
        self.ambient: Set[str] = set()

    @classmethod
    def from_list(cls, capabilities: List[str]) -> "CapabilityManager":
        """capability 리스트에서 생성"""
        mgr = cls.__new__(cls)
        mgr.effective = set(capabilities)
        mgr.permitted = set(capabilities)
        mgr.inheritable = set()
        mgr.ambient = set()
        return mgr

    def add(self, cap: str) -> None:
        """
        capability 추가 (docker run --cap-add=CAP_NAME)

        Args:
            cap: capability 이름 (예: "CAP_NET_ADMIN")

        Raises:
            ValueError: 존재하지 않는 capability
        """
        if cap == "ALL":
            self.add_all()
            return

        if cap not in CAPABILITY_MAP:
            raise ValueError(f"Unknown capability: {cap}")

        self.effective.add(cap)
        self.permitted.add(cap)

    def drop(self, cap: str) -> None:
        """
        capability 제거 (docker run --cap-drop=CAP_NAME)

        Args:
            cap: capability 이름 (예: "CAP_CHOWN")
        """
        if cap == "ALL":
            self.drop_all()
            return

        self.effective.discard(cap)
        self.permitted.discard(cap)
        self.inheritable.discard(cap)
        self.ambient.discard(cap)

    def add_all(self) -> None:
        """모든 capability 추가 (--cap-add=ALL)"""
        self.effective = set(ALL_CAPABILITIES)
        self.permitted = set(ALL_CAPABILITIES)

    def drop_all(self) -> None:
        """모든 capability 제거 (--cap-drop=ALL)"""
        self.effective = set()
        self.permitted = set()
        self.inheritable = set()
        self.ambient = set()

    def get_cap_number(self, cap: str) -> int:
        """
        capability 이름을 커널 번호로 변환

        커널은 숫자로 capabilities를 관리합니다.
        /proc/[pid]/status의 CapEff, CapPrm 등에서 비트마스크로 표현됩니다.

        Args:
            cap: capability 이름

        Returns:
            커널 capability 번호
        """
        if cap not in CAPABILITY_MAP:
            raise ValueError(f"Unknown capability: {cap}")
        return CAPABILITY_MAP[cap]

    def to_bitmask(self) -> int:
        """
        effective capabilities를 커널 비트마스크로 변환

        커널에서 capabilities는 64비트 비트마스크로 표현됩니다.
        /proc/[pid]/status의 CapEff 필드와 동일한 형식입니다.

        예: CAP_CHOWN(0) + CAP_KILL(5) = 0b100001 = 0x21

        Returns:
            비트마스크 정수
        """
        bitmask = 0
        for cap in self.effective:
            if cap in CAPABILITY_MAP:
                bitmask |= (1 << CAPABILITY_MAP[cap])
        return bitmask

    def apply(self, pid: int = None) -> None:
        """
        capabilities 적용

        실제로는 prctl(PR_CAP_AMBIENT_*) 및
        capset() 시스템 콜을 사용합니다.

        Args:
            pid: 대상 프로세스 PID (None이면 현재 프로세스)
        """
        if not sys.platform.startswith('linux'):
            return

        try:
            libc = ctypes.CDLL("libc.so.6", use_errno=True)
        except OSError:
            return

        # PR_SET_SECUREBITS로 no-root 모드 설정
        PR_SET_SECUREBITS = 28
        SECBIT_NOROOT = 1 << 0

        # PR_CAP_AMBIENT = 47
        PR_CAP_AMBIENT = 47
        PR_CAP_AMBIENT_CLEAR_ALL = 4

        # 모든 ambient capability 초기화
        libc.prctl(PR_CAP_AMBIENT, PR_CAP_AMBIENT_CLEAR_ALL, 0, 0, 0)

        # ambient capabilities 설정
        PR_CAP_AMBIENT_RAISE = 2
        for cap in self.ambient:
            cap_num = CAPABILITY_MAP.get(cap)
            if cap_num is not None:
                libc.prctl(PR_CAP_AMBIENT, PR_CAP_AMBIENT_RAISE, cap_num, 0, 0)

    def to_dict(self) -> Dict[str, Any]:
        """직렬화"""
        return {
            "effective": sorted(list(self.effective)),
            "permitted": sorted(list(self.permitted)),
            "inheritable": sorted(list(self.inheritable)),
            "ambient": sorted(list(self.ambient)),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "CapabilityManager":
        """역직렬화"""
        mgr = cls.__new__(cls)
        mgr.effective = set(data.get("effective", []))
        mgr.permitted = set(data.get("permitted", []))
        mgr.inheritable = set(data.get("inheritable", []))
        mgr.ambient = set(data.get("ambient", []))
        return mgr


# ============================================================
# Seccomp BPF (Secure Computing Mode)
# ============================================================

class SeccompAction:
    """
    Seccomp 액션 상수

    시스템 콜이 필터에 매칭될 때 수행되는 동작:
    - ALLOW: 시스템 콜 허용
    - ERRNO: EPERM 에러 반환
    - KILL: 프로세스 즉시 종료 (SIGSYS)
    - TRAP: SIGSYS 시그널 전송 (디버깅용)
    - LOG: 허용하되 로그에 기록
    """
    ALLOW = "SCMP_ACT_ALLOW"
    ERRNO = "SCMP_ACT_ERRNO"
    KILL = "SCMP_ACT_KILL"
    TRAP = "SCMP_ACT_TRAP"
    LOG = "SCMP_ACT_LOG"


# 도커 기본 seccomp 프로파일
# 약 300개의 시스템 콜을 허용하고, 위험한 것만 차단
DEFAULT_SECCOMP_PROFILE = {
    "defaultAction": "SCMP_ACT_ERRNO",
    "architectures": [
        "SCMP_ARCH_X86_64",
        "SCMP_ARCH_X86",
        "SCMP_ARCH_AARCH64",
    ],
    "syscalls": [
        {
            "names": [
                # 기본 I/O
                "read", "write", "open", "close", "stat", "fstat", "lstat",
                "poll", "lseek", "mmap", "mprotect", "munmap", "brk",
                "ioctl", "access", "pipe", "select", "sched_yield",
                "mremap", "msync", "mincore", "madvise",
                # 파일 시스템
                "dup", "dup2", "dup3", "fcntl", "flock",
                "fsync", "fdatasync", "truncate", "ftruncate",
                "getdents", "getdents64", "getcwd", "chdir", "fchdir",
                "rename", "mkdir", "rmdir", "creat", "link", "unlink",
                "symlink", "readlink", "chmod", "fchmod", "chown", "fchown",
                "lchown", "umask", "statfs", "fstatfs",
                "openat", "mkdirat", "mknodat", "fchownat", "unlinkat",
                "renameat", "renameat2", "linkat", "symlinkat", "readlinkat",
                "fchmodat", "faccessat", "newfstatat",
                # 프로세스 관리
                "fork", "vfork", "clone", "clone3", "execve", "execveat",
                "exit", "exit_group", "wait4", "waitid",
                "kill", "tgkill", "tkill",
                "getpid", "getppid", "gettid", "getuid", "getgid",
                "geteuid", "getegid", "getresuid", "getresgid",
                "setuid", "setgid", "setresuid", "setresgid",
                "setgroups", "getgroups",
                # 시그널
                "rt_sigaction", "rt_sigprocmask", "rt_sigreturn",
                "rt_sigpending", "rt_sigtimedwait", "rt_sigsuspend",
                "sigaltstack",
                # 시간
                "nanosleep", "clock_nanosleep", "clock_gettime",
                "clock_getres", "gettimeofday", "times",
                # 네트워크
                "socket", "connect", "accept", "accept4",
                "sendto", "recvfrom", "sendmsg", "recvmsg",
                "shutdown", "bind", "listen", "getsockname",
                "getpeername", "socketpair", "setsockopt", "getsockopt",
                "sendmmsg", "recvmmsg",
                # epoll / io_uring
                "epoll_create", "epoll_create1", "epoll_ctl",
                "epoll_wait", "epoll_pwait", "epoll_pwait2",
                "eventfd", "eventfd2",
                # 메모리
                "shmget", "shmat", "shmctl", "shmdt",
                "semget", "semop", "semctl", "semtimedop",
                "msgget", "msgsnd", "msgrcv", "msgctl",
                # 기타
                "uname", "sysinfo", "getrlimit", "setrlimit", "prlimit64",
                "getrusage",
                "prctl", "arch_prctl",
                "futex", "set_robust_list", "get_robust_list",
                "set_tid_address",
                "pipe2", "inotify_init", "inotify_init1",
                "inotify_add_watch", "inotify_rm_watch",
                "timerfd_create", "timerfd_settime", "timerfd_gettime",
                "signalfd", "signalfd4",
                "seccomp",
                "getrandom",
                "memfd_create",
                "copy_file_range",
                "statx",
                "io_uring_setup", "io_uring_enter", "io_uring_register",
                "rseq",
                "mlock", "mlock2", "munlock", "mlockall", "munlockall",
                "sched_getaffinity", "sched_setaffinity",
                "sched_getparam", "sched_setparam",
                "sched_getscheduler", "sched_setscheduler",
                "capget", "capset",
                "setpgid", "getpgid", "getpgrp", "setsid", "getsid",
                "personality",
                "sethostname", "setdomainname",
                "chroot",
                "mount", "umount2", "pivot_root",
                "mknod",
            ],
            "action": "SCMP_ACT_ALLOW"
        },
    ],
    "blocked_syscalls": [
        {
            "names": [
                # 시스템 제어 - 호스트에 영향
                "reboot",           # 시스템 재부팅
                "kexec_load",       # 커널 교체
                "kexec_file_load",  # 커널 교체 (파일 기반)
                # 커널 모듈
                "init_module",      # 커널 모듈 로드
                "finit_module",     # 커널 모듈 로드 (fd 기반)
                "delete_module",    # 커널 모듈 언로드
                # 키링/보안
                "keyctl",           # 커널 키링 조작
                "request_key",      # 키 요청
                "add_key",          # 키 추가
                # 어카운팅/스왑
                "acct",             # 프로세스 어카운팅
                "swapon",           # 스왑 활성화
                "swapoff",          # 스왑 비활성화
                # BPF (위험한 사용)
                "bpf",              # BPF 프로그램 로드
                # 성능 이벤트
                "perf_event_open",  # 성능 모니터링
                # userfaultfd
                "userfaultfd",      # 사용자 페이지 폴트 핸들링
                # 이름 변경
                "nfsservctl",       # NFS 서버 제어
                # VM 관리
                "vm86",             # x86 가상 8086 모드
                "vm86old",          # 구버전 vm86
                # 파일시스템 관련 위험 작업
                "mount_setattr",    # 마운트 속성 변경
                "move_mount",       # 마운트 이동
                "open_tree",        # 마운트 트리 열기
                "fsconfig",         # 파일시스템 설정
                "fsmount",          # 파일시스템 마운트
                "fsopen",           # 파일시스템 열기
                "fspick",           # 파일시스템 선택
            ],
            "action": "SCMP_ACT_ERRNO",
            "errnoRet": 1  # EPERM
        },
    ]
}


class SeccompProfile:
    """
    Seccomp BPF 프로파일 관리자

    도커의 기본 seccomp 프로파일을 구현합니다.

    동작 원리:
    1. prctl(PR_SET_NO_NEW_PRIVS, 1)로 권한 상승 방지
    2. seccomp(SECCOMP_SET_MODE_FILTER)로 BPF 필터 적용
    3. 이후 모든 시스템 콜이 필터를 통과

    필터 적용 과정:
    ```
    프로세스가 시스템 콜 호출
         │
         ▼
    BPF 필터 확인
         │
         ├── 허용 목록에 있음 → ALLOW (정상 실행)
         │
         ├── 차단 목록에 있음 → ERRNO (에러 반환)
         │
         └── 기본 동작 → ERRNO (화이트리스트 방식)
    ```
    """

    def __init__(self, privileged: bool = False):
        """
        Args:
            privileged: True이면 모든 시스템 콜 허용 (--privileged)
        """
        if privileged:
            self.default_action = SeccompAction.ALLOW
            self._allowed_syscalls: Set[str] = set()
            self._blocked_syscalls: Set[str] = set()
            self._rules = []
        else:
            self.default_action = SeccompAction.ERRNO
            self._allowed_syscalls = self._load_default_allowed()
            self._blocked_syscalls = self._load_default_blocked()
            self._rules = []

    def _load_default_allowed(self) -> Set[str]:
        """기본 허용 시스템 콜 로드"""
        allowed = set()
        for rule in DEFAULT_SECCOMP_PROFILE["syscalls"]:
            if rule["action"] == SeccompAction.ALLOW:
                allowed.update(rule["names"])
        return allowed

    def _load_default_blocked(self) -> Set[str]:
        """기본 차단 시스템 콜 로드"""
        blocked = set()
        for rule in DEFAULT_SECCOMP_PROFILE.get("blocked_syscalls", []):
            blocked.update(rule["names"])
        return blocked

    def get_allowed_syscalls(self) -> Set[str]:
        """허용된 시스템 콜 목록 반환"""
        return set(self._allowed_syscalls)

    def get_blocked_syscalls(self) -> Set[str]:
        """차단된 시스템 콜 목록 반환"""
        return set(self._blocked_syscalls)

    def allow_syscall(self, name: str) -> None:
        """시스템 콜 허용 추가"""
        self._allowed_syscalls.add(name)
        self._blocked_syscalls.discard(name)

    def block_syscall(self, name: str) -> None:
        """시스템 콜 차단 추가"""
        self._blocked_syscalls.add(name)
        self._allowed_syscalls.discard(name)

    def to_json(self) -> str:
        """프로파일을 JSON 문자열로 직렬화"""
        profile = {
            "defaultAction": self.default_action,
            "architectures": DEFAULT_SECCOMP_PROFILE["architectures"],
            "syscalls": [
                {
                    "names": sorted(list(self._allowed_syscalls)),
                    "action": SeccompAction.ALLOW,
                },
            ],
        }

        if self._blocked_syscalls:
            profile["syscalls"].append({
                "names": sorted(list(self._blocked_syscalls)),
                "action": SeccompAction.ERRNO,
            })

        return json.dumps(profile, indent=2)

    @classmethod
    def from_file(cls, path: str) -> "SeccompProfile":
        """
        파일에서 seccomp 프로파일 로드

        docker run --security-opt seccomp=/path/to/profile.json

        Args:
            path: JSON 프로파일 파일 경로

        Returns:
            SeccompProfile 인스턴스
        """
        with open(path) as f:
            data = json.load(f)

        profile = cls.__new__(cls)
        profile.default_action = data.get("defaultAction", SeccompAction.ERRNO)
        profile._allowed_syscalls = set()
        profile._blocked_syscalls = set()
        profile._rules = []

        for rule in data.get("syscalls", []):
            action = rule.get("action", SeccompAction.ERRNO)
            names = rule.get("names", [])

            if action == SeccompAction.ALLOW:
                profile._allowed_syscalls.update(names)
            else:
                profile._blocked_syscalls.update(names)

        return profile

    def apply(self) -> None:
        """
        seccomp 프로파일 적용

        실제로는 seccomp(2) 시스템 콜을 사용하여
        BPF 프로그램을 커널에 로드합니다.

        순서:
        1. prctl(PR_SET_NO_NEW_PRIVS, 1) - 필수
        2. seccomp(SECCOMP_SET_MODE_FILTER, 0, &bpf_prog)
        """
        if not sys.platform.startswith('linux'):
            return

        try:
            libc = ctypes.CDLL("libc.so.6", use_errno=True)
        except OSError:
            return

        # PR_SET_NO_NEW_PRIVS 설정 (seccomp 적용 전 필수)
        PR_SET_NO_NEW_PRIVS = 38
        ret = libc.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0)
        if ret != 0:
            return

        # BPF 프로그램 생성 및 적용은 구현 복잡도가 높으므로
        # 실제로는 libseccomp 라이브러리를 사용하는 것이 일반적


# ============================================================
# AppArmor
# ============================================================

class AppArmorProfile:
    """
    AppArmor 프로파일 관리자

    AppArmor는 Linux 보안 모듈(LSM)로,
    프로세스의 파일 접근, 네트워크 접근, capability 사용을 제한합니다.

    도커는 기본 AppArmor 프로파일을 제공하며,
    이를 통해 컨테이너의 접근을 제한합니다.

    프로파일 모드:
    - enforce: 규칙 위반 시 차단 및 로그
    - complain: 규칙 위반 시 로그만 기록 (디버깅용)
    - unconfined: 제한 없음

    docker run 옵션:
    - 기본: docker-default 프로파일 적용
    - --security-opt apparmor=unconfined: 프로파일 비활성화
    - --security-opt apparmor=custom-profile: 커스텀 프로파일
    """

    def __init__(self, name: str = "minidocker-default",
                 unconfined: bool = False):
        """
        Args:
            name: 프로파일 이름
            unconfined: True이면 제한 없음
        """
        self.name = name
        self.is_unconfined = unconfined
        self._rules: List[str] = []

        if not unconfined:
            self._load_default_rules()

    def _load_default_rules(self) -> None:
        """기본 AppArmor 규칙 로드"""
        self._rules = [
            # 네트워크 접근 허용
            "network inet stream,",
            "network inet dgram,",
            "network inet6 stream,",
            "network inet6 dgram,",
            "network unix stream,",
            "network unix dgram,",
            "network netlink raw,",

            # /proc 보호 - 호스트 정보 유출 방지
            "deny /proc/acpi/** rwklx,",
            "deny /proc/asound/** rwklx,",
            "deny /proc/kcore rwklx,",
            "deny /proc/keys rwklx,",
            "deny /proc/latency_stats rwklx,",
            "deny /proc/timer_list rwklx,",
            "deny /proc/timer_stats rwklx,",
            "deny /proc/sched_debug rwklx,",
            "deny /proc/scsi/** rwklx,",

            # /sys 보호 - 커널 설정 변경 방지
            "deny /sys/firmware/** rwklx,",
            "deny /sys/kernel/security/** rwklx,",
            "deny /sys/fs/** rwklx,",

            # 마운트 제한
            "deny mount,",
            "deny umount,",

            # ptrace 제한
            "deny ptrace (read, readby),",
            "deny ptrace (trace, traceby),",

            # 시그널 허용
            "signal (send, receive),",

            # 일반 파일 접근 허용
            "/** rwlkix,",
        ]

    def get_rules(self) -> List[str]:
        """프로파일 규칙 반환"""
        return list(self._rules)

    def add_rule(self, rule: str) -> None:
        """규칙 추가"""
        self._rules.append(rule)

    def generate(self) -> str:
        """
        AppArmor 프로파일 텍스트 생성

        이 텍스트를 /etc/apparmor.d/ 에 저장하고
        apparmor_parser로 로드합니다.

        Returns:
            AppArmor 프로파일 문자열
        """
        if self.is_unconfined:
            return f"profile {self.name} flags=(unconfined) {{\n}}\n"

        lines = [
            f"#include <tunables/global>",
            f"",
            f"profile {self.name} flags=(attach_disconnected,mediate_deleted) {{",
            f"  #include <abstractions/base>",
            f"",
        ]

        for rule in self._rules:
            lines.append(f"  {rule}")

        lines.append("}")
        lines.append("")

        return "\n".join(lines)

    def load(self) -> None:
        """
        AppArmor 프로파일을 커널에 로드

        실행 순서:
        1. 프로파일 파일 생성 (/etc/apparmor.d/minidocker-default)
        2. apparmor_parser -r 로 로드
        3. aa-enforce로 enforce 모드 설정
        """
        if not sys.platform.startswith('linux'):
            return

        import subprocess
        import tempfile

        profile_text = self.generate()

        with tempfile.NamedTemporaryFile(mode='w', suffix='.apparmor',
                                         delete=False) as f:
            f.write(profile_text)
            temp_path = f.name

        try:
            subprocess.run(
                ["apparmor_parser", "-r", temp_path],
                capture_output=True, check=True
            )
        except (subprocess.CalledProcessError, FileNotFoundError):
            pass
        finally:
            os.unlink(temp_path)

    def apply_to_process(self, pid: int) -> None:
        """
        실행 중인 프로세스에 프로파일 적용

        /proc/[pid]/attr/current에 프로파일 이름을 기록합니다.

        Args:
            pid: 대상 프로세스 PID
        """
        if self.is_unconfined or not sys.platform.startswith('linux'):
            return

        try:
            attr_path = f"/proc/{pid}/attr/current"
            with open(attr_path, 'w') as f:
                f.write(f"changeprofile {self.name}")
        except (PermissionError, FileNotFoundError):
            pass
