"""
cgroups.py - Linux Control Groups 구현

cgroups(Control Groups)는 프로세스 그룹의 리소스 사용을 제한하고 격리합니다.
도커는 cgroups를 사용하여 컨테이너가 사용할 수 있는 리소스를 제한합니다.

cgroups v1 vs v2:
- v1: 각 리소스 컨트롤러가 독립적인 계층 구조 (/sys/fs/cgroup/cpu, /sys/fs/cgroup/memory 등)
- v2: 통합된 계층 구조 (/sys/fs/cgroup/unified)

이 구현은 v2를 우선으로 하고 v1을 폴백으로 지원합니다.

주요 리소스 컨트롤러:
- cpu: CPU 사용량 제한
- memory: 메모리 사용량 제한
- pids: 프로세스 수 제한
- io: I/O 대역폭 제한
"""

import os
import shutil
from pathlib import Path
from typing import Optional, Dict, Any


# cgroups 마운트 경로
CGROUP_V2_PATH = "/sys/fs/cgroup"
CGROUP_V1_PATH = "/sys/fs/cgroup"


class CgroupsManager:
    """
    Linux cgroups를 관리하는 클래스

    도커가 컨테이너의 리소스를 제한하는 방식을 구현합니다.
    docker run --memory=512m --cpus=0.5 와 같은 옵션의 내부 동작입니다.
    """

    def __init__(self, container_id: str):
        """
        cgroup 관리자 초기화

        Args:
            container_id: 컨테이너 ID (cgroup 이름으로 사용)
        """
        self.container_id = container_id
        self.cgroup_version = self._detect_cgroup_version()
        self.cgroup_path = self._get_cgroup_path()

    def _detect_cgroup_version(self) -> int:
        """
        시스템의 cgroup 버전 감지

        /sys/fs/cgroup/cgroup.controllers 파일이 있으면 v2
        없으면 v1으로 판단합니다.
        """
        if os.path.exists(f"{CGROUP_V2_PATH}/cgroup.controllers"):
            return 2
        return 1

    def _get_cgroup_path(self) -> str:
        """컨테이너용 cgroup 경로 반환"""
        if self.cgroup_version == 2:
            return f"{CGROUP_V2_PATH}/minidocker/{self.container_id}"
        else:
            # v1에서는 각 컨트롤러별로 별도 경로 사용
            return f"{CGROUP_V1_PATH}/minidocker/{self.container_id}"

    def create(self) -> None:
        """
        컨테이너용 cgroup 생성

        cgroup은 파일시스템 디렉토리로 표현됩니다.
        디렉토리를 생성하면 cgroup이 자동으로 생성됩니다.
        """
        if self.cgroup_version == 2:
            self._create_cgroup_v2()
        else:
            self._create_cgroup_v1()

    def _create_cgroup_v2(self) -> None:
        """cgroups v2 생성"""
        # 부모 cgroup 생성 (minidocker/)
        parent_path = f"{CGROUP_V2_PATH}/minidocker"
        os.makedirs(parent_path, exist_ok=True)

        # 컨테이너 cgroup 생성
        os.makedirs(self.cgroup_path, exist_ok=True)

        # 필요한 컨트롤러 활성화
        # 부모 cgroup에서 자식이 사용할 컨트롤러를 지정해야 함
        controllers = "+cpu +memory +io +pids"
        subtree_control = f"{parent_path}/cgroup.subtree_control"

        if os.path.exists(subtree_control):
            try:
                with open(subtree_control, 'w') as f:
                    f.write(controllers)
            except PermissionError:
                pass  # 이미 활성화되어 있거나 권한 없음

    def _create_cgroup_v1(self) -> None:
        """cgroups v1 생성 - 각 컨트롤러별로 디렉토리 생성"""
        controllers = ['cpu', 'cpuacct', 'memory', 'pids', 'blkio']

        for controller in controllers:
            path = f"{CGROUP_V1_PATH}/{controller}/minidocker/{self.container_id}"
            os.makedirs(path, exist_ok=True)

    def add_process(self, pid: int) -> None:
        """
        프로세스를 cgroup에 추가

        cgroup.procs 파일에 PID를 쓰면 해당 프로세스가
        cgroup에 추가되고 리소스 제한을 받게 됩니다.

        Args:
            pid: 추가할 프로세스의 PID
        """
        if self.cgroup_version == 2:
            procs_file = f"{self.cgroup_path}/cgroup.procs"
        else:
            # v1에서는 각 컨트롤러의 cgroup.procs에 추가
            procs_file = f"{CGROUP_V1_PATH}/cpu/minidocker/{self.container_id}/cgroup.procs"

        with open(procs_file, 'w') as f:
            f.write(str(pid))

    def set_memory_limit(self, limit_bytes: int) -> None:
        """
        메모리 제한 설정

        docker run --memory=512m 옵션의 내부 구현입니다.
        컨테이너가 지정된 메모리 이상을 사용하려 하면
        OOM Killer에 의해 프로세스가 종료됩니다.

        Args:
            limit_bytes: 메모리 제한 (바이트 단위)

        Example:
            >>> cg.set_memory_limit(512 * 1024 * 1024)  # 512MB
        """
        if self.cgroup_version == 2:
            # v2: memory.max 파일에 바이트 값 기록
            memory_file = f"{self.cgroup_path}/memory.max"
        else:
            # v1: memory.limit_in_bytes 파일에 기록
            memory_file = f"{CGROUP_V1_PATH}/memory/minidocker/{self.container_id}/memory.limit_in_bytes"

        with open(memory_file, 'w') as f:
            f.write(str(limit_bytes))

    def set_memory_swap_limit(self, limit_bytes: int) -> None:
        """
        메모리+스왑 제한 설정

        Args:
            limit_bytes: 메모리+스왑 제한 (바이트)
        """
        if self.cgroup_version == 2:
            swap_file = f"{self.cgroup_path}/memory.swap.max"
        else:
            swap_file = f"{CGROUP_V1_PATH}/memory/minidocker/{self.container_id}/memory.memsw.limit_in_bytes"

        with open(swap_file, 'w') as f:
            f.write(str(limit_bytes))

    def set_cpu_limit(self, cpu_quota: float) -> None:
        """
        CPU 사용량 제한

        docker run --cpus=0.5 옵션의 내부 구현입니다.
        CPU 시간의 비율을 제한합니다.

        동작 원리:
        - period: CPU 시간 계산 주기 (기본 100ms = 100000us)
        - quota: period 동안 사용 가능한 CPU 시간
        - 예: quota=50000, period=100000 → CPU 50% 사용

        Args:
            cpu_quota: CPU 사용 비율 (0.5 = 50%, 2.0 = 2 CPU 코어)

        Example:
            >>> cg.set_cpu_limit(0.5)   # CPU 50% 제한
            >>> cg.set_cpu_limit(2.0)   # 2 코어 사용 가능
        """
        # 기본 period: 100ms (마이크로초 단위)
        period_us = 100000
        # quota 계산: period * cpu_quota
        quota_us = int(period_us * cpu_quota)

        if self.cgroup_version == 2:
            # v2: cpu.max 파일에 "quota period" 형식으로 기록
            cpu_file = f"{self.cgroup_path}/cpu.max"
            with open(cpu_file, 'w') as f:
                f.write(f"{quota_us} {period_us}")
        else:
            # v1: cpu.cfs_quota_us와 cpu.cfs_period_us 별도 파일
            base_path = f"{CGROUP_V1_PATH}/cpu/minidocker/{self.container_id}"

            with open(f"{base_path}/cpu.cfs_period_us", 'w') as f:
                f.write(str(period_us))

            with open(f"{base_path}/cpu.cfs_quota_us", 'w') as f:
                f.write(str(quota_us))

    def set_cpu_shares(self, shares: int) -> None:
        """
        CPU 상대적 가중치 설정

        docker run --cpu-shares=512 옵션의 내부 구현입니다.
        다른 컨테이너 대비 상대적인 CPU 시간을 지정합니다.
        기본값은 1024입니다.

        예: 컨테이너 A(shares=1024), B(shares=512)가 CPU 경쟁 시
           A는 B의 2배 CPU 시간을 받음

        Args:
            shares: CPU 가중치 (기본 1024)
        """
        if self.cgroup_version == 2:
            # v2에서는 cpu.weight 사용 (1-10000, 기본 100)
            # shares를 weight로 변환: weight = shares * 100 / 1024
            weight = max(1, min(10000, int(shares * 100 / 1024)))
            cpu_file = f"{self.cgroup_path}/cpu.weight"
            with open(cpu_file, 'w') as f:
                f.write(str(weight))
        else:
            cpu_file = f"{CGROUP_V1_PATH}/cpu/minidocker/{self.container_id}/cpu.shares"
            with open(cpu_file, 'w') as f:
                f.write(str(shares))

    def set_pids_limit(self, max_pids: int) -> None:
        """
        프로세스 수 제한

        docker run --pids-limit=100 옵션의 내부 구현입니다.
        포크 폭탄(fork bomb) 공격을 방지합니다.

        Args:
            max_pids: 최대 프로세스 수
        """
        if self.cgroup_version == 2:
            pids_file = f"{self.cgroup_path}/pids.max"
        else:
            pids_file = f"{CGROUP_V1_PATH}/pids/minidocker/{self.container_id}/pids.max"

        with open(pids_file, 'w') as f:
            f.write(str(max_pids))

    def set_io_limit(self, device: str, read_bps: int = None, write_bps: int = None) -> None:
        """
        I/O 대역폭 제한

        docker run --device-read-bps=/dev/sda:10mb 옵션의 내부 구현입니다.

        Args:
            device: 장치 경로 (예: '/dev/sda')
            read_bps: 읽기 제한 (bytes/sec)
            write_bps: 쓰기 제한 (bytes/sec)
        """
        # 장치의 major:minor 번호 가져오기
        stat = os.stat(device)
        major = os.major(stat.st_rdev)
        minor = os.minor(stat.st_rdev)

        if self.cgroup_version == 2:
            io_file = f"{self.cgroup_path}/io.max"
            limits = []
            if read_bps:
                limits.append(f"rbps={read_bps}")
            if write_bps:
                limits.append(f"wbps={write_bps}")

            with open(io_file, 'w') as f:
                f.write(f"{major}:{minor} {' '.join(limits)}")
        else:
            base_path = f"{CGROUP_V1_PATH}/blkio/minidocker/{self.container_id}"

            if read_bps:
                with open(f"{base_path}/blkio.throttle.read_bps_device", 'w') as f:
                    f.write(f"{major}:{minor} {read_bps}")

            if write_bps:
                with open(f"{base_path}/blkio.throttle.write_bps_device", 'w') as f:
                    f.write(f"{major}:{minor} {write_bps}")

    def get_stats(self) -> Dict[str, Any]:
        """
        리소스 사용량 통계 조회

        docker stats 명령의 내부 구현입니다.

        Returns:
            CPU, 메모리, I/O 사용량 통계 딕셔너리
        """
        stats = {
            'memory': self._get_memory_stats(),
            'cpu': self._get_cpu_stats(),
            'pids': self._get_pids_stats(),
        }
        return stats

    def _get_memory_stats(self) -> Dict[str, int]:
        """메모리 사용량 통계"""
        stats = {}

        if self.cgroup_version == 2:
            # v2: memory.current - 현재 사용량
            current_file = f"{self.cgroup_path}/memory.current"
            if os.path.exists(current_file):
                with open(current_file) as f:
                    stats['usage'] = int(f.read().strip())

            # memory.max - 제한값
            max_file = f"{self.cgroup_path}/memory.max"
            if os.path.exists(max_file):
                with open(max_file) as f:
                    value = f.read().strip()
                    stats['limit'] = int(value) if value != 'max' else -1
        else:
            base = f"{CGROUP_V1_PATH}/memory/minidocker/{self.container_id}"

            usage_file = f"{base}/memory.usage_in_bytes"
            if os.path.exists(usage_file):
                with open(usage_file) as f:
                    stats['usage'] = int(f.read().strip())

            limit_file = f"{base}/memory.limit_in_bytes"
            if os.path.exists(limit_file):
                with open(limit_file) as f:
                    stats['limit'] = int(f.read().strip())

        return stats

    def _get_cpu_stats(self) -> Dict[str, int]:
        """CPU 사용량 통계"""
        stats = {}

        if self.cgroup_version == 2:
            stat_file = f"{self.cgroup_path}/cpu.stat"
            if os.path.exists(stat_file):
                with open(stat_file) as f:
                    for line in f:
                        key, value = line.strip().split()
                        stats[key] = int(value)
        else:
            usage_file = f"{CGROUP_V1_PATH}/cpuacct/minidocker/{self.container_id}/cpuacct.usage"
            if os.path.exists(usage_file):
                with open(usage_file) as f:
                    stats['usage_usec'] = int(f.read().strip()) // 1000

        return stats

    def _get_pids_stats(self) -> Dict[str, int]:
        """프로세스 수 통계"""
        stats = {}

        if self.cgroup_version == 2:
            current_file = f"{self.cgroup_path}/pids.current"
            if os.path.exists(current_file):
                with open(current_file) as f:
                    stats['current'] = int(f.read().strip())
        else:
            current_file = f"{CGROUP_V1_PATH}/pids/minidocker/{self.container_id}/pids.current"
            if os.path.exists(current_file):
                with open(current_file) as f:
                    stats['current'] = int(f.read().strip())

        return stats

    def cleanup(self) -> None:
        """
        cgroup 정리

        컨테이너 종료 시 호출되어 cgroup을 삭제합니다.
        디렉토리를 삭제하면 cgroup도 자동으로 삭제됩니다.
        """
        if self.cgroup_version == 2:
            if os.path.exists(self.cgroup_path):
                try:
                    os.rmdir(self.cgroup_path)
                except OSError:
                    pass  # 프로세스가 아직 남아있으면 실패할 수 있음
        else:
            controllers = ['cpu', 'cpuacct', 'memory', 'pids', 'blkio']
            for controller in controllers:
                path = f"{CGROUP_V1_PATH}/{controller}/minidocker/{self.container_id}"
                if os.path.exists(path):
                    try:
                        os.rmdir(path)
                    except OSError:
                        pass


def parse_memory_string(memory_str: str) -> int:
    """
    메모리 문자열을 바이트로 변환

    docker run -m 512m 같은 형식을 파싱합니다.

    Args:
        memory_str: 메모리 문자열 (예: '512m', '1g', '1024k')

    Returns:
        바이트 단위 정수

    Examples:
        >>> parse_memory_string('512m')
        536870912
        >>> parse_memory_string('1g')
        1073741824
    """
    units = {
        'b': 1,
        'k': 1024,
        'm': 1024 * 1024,
        'g': 1024 * 1024 * 1024,
    }

    memory_str = memory_str.lower().strip()

    if memory_str[-1] in units:
        return int(memory_str[:-1]) * units[memory_str[-1]]
    else:
        return int(memory_str)


def parse_cpu_string(cpu_str: str) -> float:
    """
    CPU 문자열을 비율로 변환

    Args:
        cpu_str: CPU 문자열 (예: '0.5', '2', '500m')

    Returns:
        CPU 비율 (float)

    Examples:
        >>> parse_cpu_string('0.5')
        0.5
        >>> parse_cpu_string('500m')  # 500 밀리코어 = 0.5 코어
        0.5
    """
    cpu_str = cpu_str.lower().strip()

    if cpu_str.endswith('m'):
        # 밀리코어 단위
        return float(cpu_str[:-1]) / 1000
    else:
        return float(cpu_str)
