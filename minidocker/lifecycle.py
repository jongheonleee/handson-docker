"""
lifecycle.py - 컨테이너 라이프사이클 확장 기능

도커 컨테이너의 추가 기능들을 구현합니다:

1. Health Check (상태 확인)
   - 컨테이너가 정상 동작하는지 주기적 확인
   - HEALTHCHECK CMD / --health-cmd

2. Restart Policy (재시작 정책)
   - 컨테이너 비정상 종료 시 자동 재시작
   - --restart=always|on-failure|unless-stopped

3. Log Driver (로그 관리)
   - 컨테이너 stdout/stderr 로그 수집 및 관리
   - json-file, syslog, journald 등

4. pause/unpause (일시 정지/재개)
   - cgroup freezer를 사용한 프로세스 일시 정지

5. commit (컨테이너 → 이미지)
   - 실행 중인 컨테이너를 이미지로 저장

6. cp (파일 복사)
   - 호스트 ↔ 컨테이너 간 파일 복사

7. top (프로세스 목록)
   - 컨테이너 내 프로세스 조회

컨테이너 상태 다이어그램:
    ┌──────────┐
    │ Created  │
    └────┬─────┘
         │ start
         ▼
    ┌──────────┐  pause   ┌──────────┐
    │ Running  │─────────▶│  Paused  │
    │          │◀─────────│          │
    └────┬─────┘ unpause  └──────────┘
         │
         │ stop/kill/exit
         ▼
    ┌──────────┐          ┌──────────┐
    │ Stopped  │  rm ───▶ │ Removed  │
    └────┬─────┘          └──────────┘
         │
         │ restart (if policy allows)
         ▼
    ┌──────────┐
    │ Running  │
    └──────────┘
"""

import os
import sys
import json
import hashlib
import shutil
from datetime import datetime
from typing import Dict, List, Optional, Any


# ============================================================
# Health Check
# ============================================================

class HealthStatus:
    """헬스 체크 상태 상수"""
    STARTING = "starting"    # 초기 대기 기간
    HEALTHY = "healthy"      # 정상
    UNHEALTHY = "unhealthy"  # 비정상


class HealthCheck:
    """
    컨테이너 Health Check

    Dockerfile 예시:
    ```dockerfile
    HEALTHCHECK --interval=30s --timeout=10s --retries=3 \
        CMD curl -f http://localhost:8080/health || exit 1
    ```

    docker run 예시:
    ```bash
    docker run --health-cmd="curl -f http://localhost/" \
               --health-interval=10s \
               --health-timeout=5s \
               --health-retries=3 \
               --health-start-period=30s \
               nginx
    ```

    동작 원리:
    1. start_period 동안은 실패해도 unhealthy로 전환하지 않음
    2. interval 간격으로 health command 실행
    3. timeout 내에 응답하지 않으면 실패로 간주
    4. retries 횟수만큼 연속 실패하면 unhealthy
    5. 한 번이라도 성공하면 healthy로 복구

    상태 전이:
        starting → (성공) → healthy → (연속 실패 ≥ retries) → unhealthy
                                    ↑                           │
                                    └─── (성공) ────────────────┘
    """

    def __init__(self, command: List[str],
                 interval: int = 30,
                 timeout: int = 30,
                 retries: int = 3,
                 start_period: int = 0):
        """
        Args:
            command: 헬스 체크 명령 (예: ["CMD", "curl", "-f", "http://localhost/"])
                     또는 ["CMD-SHELL", "curl localhost || exit 1"]
                     또는 ["NONE"] (비활성화)
            interval: 체크 간격 (초)
            timeout: 타임아웃 (초)
            retries: unhealthy 전환을 위한 최소 연속 실패 횟수
            start_period: 초기 대기 기간 (초)
        """
        self.command = command
        self.interval = interval
        self.timeout = timeout
        self.retries = retries
        self.start_period = start_period

        self.status = HealthStatus.STARTING
        self.consecutive_failures = 0
        self._log: List[Dict[str, Any]] = []
        self._started_at: Optional[str] = None

    @property
    def is_disabled(self) -> bool:
        """헬스 체크가 비활성화되었는지 확인"""
        return self.command == ["NONE"]

    def record_result(self, exit_code: int, output: str = "") -> None:
        """
        헬스 체크 결과 기록

        Args:
            exit_code: 명령 종료 코드 (0: 성공, 1: 실패)
            output: 명령 출력
        """
        timestamp = datetime.utcnow().isoformat() + "Z"

        self._log.append({
            "timestamp": timestamp,
            "exit_code": exit_code,
            "output": output[:4096],  # 출력을 4KB로 제한
        })

        # 최대 5개 로그만 유지 (도커와 동일)
        if len(self._log) > 5:
            self._log = self._log[-5:]

        if exit_code == 0:
            # 성공 → healthy
            self.consecutive_failures = 0
            self.status = HealthStatus.HEALTHY
        else:
            # 실패
            self.consecutive_failures += 1
            if (self.status != HealthStatus.STARTING and
                    self.consecutive_failures >= self.retries):
                self.status = HealthStatus.UNHEALTHY

    def get_log(self) -> List[Dict[str, Any]]:
        """헬스 체크 로그 반환"""
        return list(self._log)

    def to_dict(self) -> Dict[str, Any]:
        """직렬화"""
        return {
            "command": self.command,
            "interval": self.interval,
            "timeout": self.timeout,
            "retries": self.retries,
            "start_period": self.start_period,
            "status": self.status,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "HealthCheck":
        """역직렬화"""
        return cls(
            command=data.get("command", ["CMD", "true"]),
            interval=data.get("interval", 30),
            timeout=data.get("timeout", 30),
            retries=data.get("retries", 3),
            start_period=data.get("start_period", 0),
        )


# ============================================================
# Restart Policy
# ============================================================

class RestartPolicyType:
    """재시작 정책 타입"""
    NO = "no"                       # 재시작 안 함
    ALWAYS = "always"               # 항상 재시작
    ON_FAILURE = "on-failure"       # 비정상 종료 시만 재시작
    UNLESS_STOPPED = "unless-stopped"  # 수동 중지 전까지 재시작


class RestartPolicy:
    """
    컨테이너 재시작 정책

    도커 재시작 정책 비교:
    ┌──────────────────┬──────┬──────────┬─────────┬────────────────┐
    │                  │  no  │  always  │on-failure│ unless-stopped │
    ├──────────────────┼──────┼──────────┼─────────┼────────────────┤
    │ 정상 종료 (0)    │  ✗   │    ✓     │    ✗    │       ✓        │
    │ 비정상 종료 (≠0) │  ✗   │    ✓     │    ✓    │       ✓        │
    │ 데몬 재시작 후   │  ✗   │    ✓     │    ✗    │       ✓*       │
    │ 수동 중지 후     │  ✗   │    ✓     │    ✗    │       ✗        │
    └──────────────────┴──────┴──────────┴─────────┴────────────────┘
    * 중지되지 않은 상태에서 데몬이 재시작된 경우

    docker run --restart=always nginx
    docker run --restart=on-failure:5 myapp  (최대 5번 재시도)
    """

    def __init__(self, type: str = RestartPolicyType.NO,
                 max_retries: int = 0):
        """
        Args:
            type: 재시작 정책 타입
            max_retries: 최대 재시도 횟수 (on-failure에서만 사용, 0=무제한)
        """
        self.type = type
        self.max_retries = max_retries
        self.restart_count = 0
        self.manually_stopped = False

    def should_restart(self, exit_code: int) -> bool:
        """
        재시작 여부 판단

        Args:
            exit_code: 컨테이너 종료 코드

        Returns:
            재시작해야 하면 True
        """
        if self.type == RestartPolicyType.NO:
            return False

        if self.type == RestartPolicyType.ALWAYS:
            return True

        if self.type == RestartPolicyType.ON_FAILURE:
            if exit_code == 0:
                return False
            if self.max_retries > 0 and self.restart_count >= self.max_retries:
                return False
            return True

        if self.type == RestartPolicyType.UNLESS_STOPPED:
            if self.manually_stopped:
                return False
            return True

        return False

    def record_restart(self) -> None:
        """재시작 횟수 기록"""
        self.restart_count += 1

    @classmethod
    def from_string(cls, policy_str: str) -> "RestartPolicy":
        """
        문자열에서 RestartPolicy 파싱

        형식: "no", "always", "on-failure[:max_retries]", "unless-stopped"

        Args:
            policy_str: 정책 문자열

        Returns:
            RestartPolicy 인스턴스
        """
        max_retries = 0

        if ':' in policy_str:
            policy_type, retries_str = policy_str.split(':', 1)
            max_retries = int(retries_str)
        else:
            policy_type = policy_str

        return cls(type=policy_type, max_retries=max_retries)

    def to_dict(self) -> Dict[str, Any]:
        """직렬화 (도커 호환 형식)"""
        return {
            "Name": self.type,
            "MaximumRetryCount": self.max_retries,
        }


# ============================================================
# Log Driver
# ============================================================

class LogEntry:
    """
    로그 항목

    도커 로그 형식 (json-file 드라이버):
    {"log":"message\\n","stream":"stdout","time":"2024-01-01T00:00:00.000000000Z"}
    """

    def __init__(self, timestamp: str, stream: str, message: str):
        """
        Args:
            timestamp: ISO 8601 타임스탬프
            stream: 스트림 종류 ("stdout" 또는 "stderr")
            message: 로그 메시지
        """
        self.timestamp = timestamp
        self.stream = stream
        self.message = message

    def to_json(self) -> str:
        """JSON 문자열로 변환"""
        return json.dumps({
            "log": self.message,
            "stream": self.stream,
            "time": self.timestamp,
        })

    @classmethod
    def from_json(cls, json_str: str) -> "LogEntry":
        """JSON 문자열에서 LogEntry 생성"""
        data = json.loads(json_str)
        return cls(
            timestamp=data.get("time", ""),
            stream=data.get("stream", "stdout"),
            message=data.get("log", ""),
        )


class LogDriver:
    """로그 드라이버 기본 클래스"""

    @property
    def name(self) -> str:
        raise NotImplementedError

    def write(self, message: str, stream: str = "stdout") -> None:
        raise NotImplementedError

    def read(self, tail: int = None, since: str = None) -> List[LogEntry]:
        raise NotImplementedError

    def clear(self) -> None:
        raise NotImplementedError


class JsonFileLogDriver(LogDriver):
    """
    JSON File 로그 드라이버

    도커의 기본 로그 드라이버입니다.

    로그 파일 위치: /var/lib/docker/containers/<id>/<id>-json.log

    각 줄은 JSON 형식:
    {"log":"Hello World\\n","stream":"stdout","time":"2024-01-01T00:00:00Z"}

    로그 로테이션:
    - max-size: 파일 최대 크기 (기본: -1, 무제한)
    - max-file: 로테이션 파일 최대 개수 (기본: 1)
    - 파일 이름: container.log, container.log.1, container.log.2, ...

    docker run --log-driver=json-file \
               --log-opt max-size=10m \
               --log-opt max-file=3 \
               nginx
    """

    def __init__(self, container_path: str,
                 max_size: int = -1,
                 max_file: int = 1):
        """
        Args:
            container_path: 컨테이너 디렉토리 경로
            max_size: 로그 파일 최대 크기 (바이트, -1=무제한)
            max_file: 로테이션 파일 최대 개수
        """
        self._path = container_path
        self._log_file = os.path.join(container_path, "container.log")
        self._max_size = max_size
        self._max_file = max_file

    @property
    def name(self) -> str:
        return "json-file"

    def write(self, message: str, stream: str = "stdout") -> None:
        """
        로그 기록

        Args:
            message: 로그 메시지
            stream: "stdout" 또는 "stderr"
        """
        entry = LogEntry(
            timestamp=datetime.utcnow().isoformat() + "Z",
            stream=stream,
            message=message,
        )

        os.makedirs(self._path, exist_ok=True)

        with open(self._log_file, 'a') as f:
            f.write(entry.to_json() + "\n")

        # 로테이션 확인
        if self._max_size > 0:
            self._rotate_if_needed()

    def _rotate_if_needed(self) -> None:
        """필요 시 로그 로테이션"""
        if not os.path.exists(self._log_file):
            return

        size = os.path.getsize(self._log_file)
        if size <= self._max_size:
            return

        # max_file이 1이면 로테이션 없이 현재 파일을 잘라냄
        if self._max_file <= 1:
            # 파일 내용을 비우고 처음부터 다시
            open(self._log_file, 'w').close()
            return

        # 기존 로테이션 파일 이동
        for i in range(self._max_file - 1, 0, -1):
            old_file = f"{self._log_file}.{i}"
            new_file = f"{self._log_file}.{i + 1}"
            if os.path.exists(old_file):
                if i + 1 >= self._max_file:
                    os.remove(old_file)
                else:
                    os.rename(old_file, new_file)

        # 현재 파일을 .1로 이동
        os.rename(self._log_file, f"{self._log_file}.1")

        # 새 빈 파일 생성
        open(self._log_file, 'w').close()

    def read(self, tail: int = None, since: str = None) -> List[LogEntry]:
        """
        로그 읽기

        Args:
            tail: 마지막 N 줄만 읽기
            since: 이 시각 이후 로그만 읽기 (ISO 8601)

        Returns:
            LogEntry 리스트
        """
        if not os.path.exists(self._log_file):
            return []

        entries = []
        with open(self._log_file) as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = LogEntry.from_json(line)

                    if since and entry.timestamp < since:
                        continue

                    entries.append(entry)
                except (json.JSONDecodeError, KeyError):
                    continue

        if tail is not None:
            entries = entries[-tail:]

        return entries

    def clear(self) -> None:
        """로그 초기화"""
        if os.path.exists(self._log_file):
            open(self._log_file, 'w').close()

        # 로테이션 파일도 삭제
        for i in range(1, self._max_file + 1):
            rotated = f"{self._log_file}.{i}"
            if os.path.exists(rotated):
                os.remove(rotated)


class SyslogLogDriver(LogDriver):
    """
    Syslog 로그 드라이버

    컨테이너 로그를 syslog 서버로 전송합니다.

    docker run --log-driver=syslog \
               --log-opt syslog-address=udp://192.168.1.1:514 \
               nginx

    syslog 형식:
    <priority>timestamp hostname appname[pid]: message

    장점:
    - 중앙 집중식 로그 관리
    - 기존 syslog 인프라 활용
    - 디스크 공간 절약 (원격 전송)
    """

    def __init__(self, address: str = "udp://localhost:514",
                 facility: str = "daemon",
                 tag: str = "minidocker"):
        self._address = address
        self._facility = facility
        self._tag = tag
        self._buffer: List[LogEntry] = []

    @property
    def name(self) -> str:
        return "syslog"

    def write(self, message: str, stream: str = "stdout") -> None:
        """syslog로 로그 전송"""
        entry = LogEntry(
            timestamp=datetime.utcnow().isoformat() + "Z",
            stream=stream,
            message=message,
        )
        self._buffer.append(entry)

        # 실제로는 syslog 프로토콜로 전송
        # import syslog
        # syslog.syslog(syslog.LOG_INFO, message)

    def read(self, tail: int = None, since: str = None) -> List[LogEntry]:
        """로컬 버퍼에서 읽기 (syslog는 원격이므로 제한적)"""
        entries = list(self._buffer)
        if tail:
            entries = entries[-tail:]
        return entries

    def clear(self) -> None:
        """버퍼 초기화"""
        self._buffer.clear()


# ============================================================
# Container Copy (docker cp)
# ============================================================

class ContainerCopy:
    """
    docker cp 구현

    호스트 ↔ 컨테이너 간 파일/디렉토리 복사

    사용법:
    - 호스트 → 컨테이너: docker cp ./file.txt container:/path/
    - 컨테이너 → 호스트: docker cp container:/path/file.txt ./local/

    동작 원리:
    - 실행 중인 컨테이너: nsenter로 namespace에 진입 후 복사
    - 중지된 컨테이너: 직접 파일시스템(rootfs)에서 복사

    주의사항:
    - 심볼릭 링크는 해제됨 (실제 파일이 복사됨)
    - 파일 권한은 유지됨
    - SELinux 레이블은 재설정될 수 있음
    """

    def __init__(self, rootfs_path: str):
        """
        Args:
            rootfs_path: 컨테이너의 루트 파일시스템 경로
        """
        self.rootfs = rootfs_path

    def copy_to_container(self, src: str, dst: str) -> None:
        """
        호스트 → 컨테이너 파일 복사

        Args:
            src: 호스트 소스 경로
            dst: 컨테이너 내 목적지 경로
        """
        # 컨테이너 내 실제 경로 계산
        container_path = os.path.join(self.rootfs, dst.lstrip('/'))

        # 디렉토리 생성
        os.makedirs(os.path.dirname(container_path), exist_ok=True)

        if os.path.isdir(src):
            if os.path.exists(container_path):
                shutil.rmtree(container_path)
            shutil.copytree(src, container_path)
        else:
            shutil.copy2(src, container_path)

    def copy_from_container(self, src: str, dst: str) -> None:
        """
        컨테이너 → 호스트 파일 복사

        Args:
            src: 컨테이너 내 소스 경로
            dst: 호스트 목적지 경로
        """
        # 컨테이너 내 실제 경로 계산
        container_path = os.path.join(self.rootfs, src.lstrip('/'))

        if not os.path.exists(container_path):
            raise FileNotFoundError(f"No such file in container: {src}")

        # 목적지 디렉토리 생성
        os.makedirs(os.path.dirname(dst), exist_ok=True)

        if os.path.isdir(container_path):
            if os.path.exists(dst):
                shutil.rmtree(dst)
            shutil.copytree(container_path, dst)
        else:
            shutil.copy2(container_path, dst)


# ============================================================
# Container Commit (docker commit)
# ============================================================

class ContainerCommit:
    """
    docker commit 구현

    실행 중인(또는 중지된) 컨테이너의 파일시스템 변경사항을
    새 이미지 레이어로 커밋합니다.

    동작 원리:
    1. OverlayFS의 upper 디렉토리에서 변경사항 수집
    2. 변경사항으로 새 레이어 생성
    3. 기존 이미지 레이어 + 새 레이어로 새 이미지 생성

    docker commit 옵션:
    - -a: 작성자
    - -m: 커밋 메시지
    - -c: Dockerfile 명령 적용 (CMD, ENV 등)

    예: docker commit -m "Added app" my_container my_image:v1
    """

    def __init__(self, storage_path: str):
        self.storage_path = storage_path

    def create_layer_from_diff(self, diff_path: str,
                                message: str = "") -> str:
        """
        변경사항에서 새 레이어 생성

        Args:
            diff_path: 변경사항 디렉토리 경로 (OverlayFS upper)
            message: 커밋 메시지

        Returns:
            새 레이어 ID
        """
        # 레이어 ID 생성 (diff 내용의 해시)
        layer_id = self._generate_layer_id(diff_path, message)

        # 레이어 디렉토리 생성
        layer_path = os.path.join(self.storage_path, "layers", layer_id)
        layer_diff = os.path.join(layer_path, "diff")
        os.makedirs(layer_diff, exist_ok=True)

        # 변경사항 복사
        if os.path.exists(diff_path):
            for item in os.listdir(diff_path):
                src = os.path.join(diff_path, item)
                dst = os.path.join(layer_diff, item)
                if os.path.isdir(src):
                    shutil.copytree(src, dst)
                else:
                    shutil.copy2(src, dst)

        # 메타데이터 저장
        metadata = {
            "id": layer_id,
            "created": datetime.utcnow().isoformat() + "Z",
            "command": f"COMMIT: {message}",
        }

        metadata_path = os.path.join(layer_path, "metadata.json")
        with open(metadata_path, 'w') as f:
            json.dump(metadata, f, indent=2)

        return layer_id

    def create_image(self, name: str, tag: str,
                     layer_ids: List[str],
                     config: Dict[str, Any] = None) -> Dict[str, Any]:
        """
        레이어들로 새 이미지 생성

        Args:
            name: 이미지 이름
            tag: 이미지 태그
            layer_ids: 레이어 ID 리스트
            config: 이미지 설정

        Returns:
            이미지 정보
        """
        from .image import Image

        image = Image(name, tag, self.storage_path)
        image.create(layer_ids, config)

        return {
            "name": name,
            "tag": tag,
            "image_id": image.image_id,
            "layers": len(layer_ids),
        }

    def _generate_layer_id(self, diff_path: str, message: str) -> str:
        """레이어 ID 생성"""
        import uuid
        content = f"{diff_path}:{message}:{datetime.utcnow().isoformat()}:{uuid.uuid4()}"
        return hashlib.sha256(content.encode()).hexdigest()[:64]


# ============================================================
# Container Top (docker top)
# ============================================================

class ContainerTop:
    """
    docker top 구현

    컨테이너 내 프로세스 목록을 조회합니다.

    동작 원리:
    - 컨테이너의 PID namespace에서 ps 명령 실행
    - nsenter -t <pid> -p ps aux
    - 또는 /proc/<pid>/task/ 디렉토리를 직접 읽기

    docker top 출력 형식:
    PID   USER   TIME   COMMAND
    1     root   0:01   nginx: master process
    10    www    0:00   nginx: worker process
    """

    def parse_ps_output(self, output: str) -> List[Dict[str, str]]:
        """
        ps 명령 출력 파싱

        Args:
            output: ps 명령의 stdout

        Returns:
            프로세스 정보 딕셔너리 리스트
        """
        lines = output.strip().split('\n')
        if len(lines) < 2:
            return []

        # 헤더 파싱
        header = lines[0].split()

        processes = []
        for line in lines[1:]:
            if not line.strip():
                continue

            # 마지막 필드(CMD)는 공백이 포함될 수 있으므로 특별 처리
            parts = line.split(None, len(header) - 1)
            if len(parts) >= len(header):
                process = {}
                for i, key in enumerate(header):
                    process[key] = parts[i] if i < len(parts) else ""
                processes.append(process)

        return processes

    def format_output(self, processes: List[Dict[str, str]]) -> str:
        """
        프로세스 목록을 보기 좋은 형식으로 포맷

        Args:
            processes: 프로세스 정보 리스트

        Returns:
            포맷된 문자열
        """
        if not processes:
            return "No processes found"

        # 헤더 결정
        headers = list(processes[0].keys())

        # 각 컬럼 너비 계산
        widths = {h: len(h) for h in headers}
        for proc in processes:
            for h in headers:
                widths[h] = max(widths[h], len(str(proc.get(h, ""))))

        # 헤더 출력
        header_line = "  ".join(h.ljust(widths[h]) for h in headers)
        lines = [header_line]

        # 프로세스 출력
        for proc in processes:
            line = "  ".join(
                str(proc.get(h, "")).ljust(widths[h]) for h in headers
            )
            lines.append(line)

        return "\n".join(lines)

    def get_processes(self, pid: int) -> List[Dict[str, str]]:
        """
        컨테이너의 프로세스 목록 가져오기

        /proc/<pid>/task/ 디렉토리에서 프로세스 정보를 읽습니다.

        Args:
            pid: 컨테이너 init 프로세스 PID

        Returns:
            프로세스 정보 리스트
        """
        if not sys.platform.startswith('linux'):
            return []

        import subprocess
        try:
            result = subprocess.run(
                ["nsenter", "-t", str(pid), "-p", "ps", "aux"],
                capture_output=True, text=True
            )
            if result.returncode == 0:
                return self.parse_ps_output(result.stdout)
        except FileNotFoundError:
            pass

        return []


# ============================================================
# Container Pause (docker pause/unpause)
# ============================================================

class ContainerPause:
    """
    docker pause / unpause 구현

    cgroup freezer 서브시스템을 사용하여
    컨테이너의 모든 프로세스를 일시 정지/재개합니다.

    동작 원리:
    - cgroup v2: cgroup.freeze 파일에 1(정지) / 0(재개) 기록
    - cgroup v1: freezer.state 파일에 FROZEN(정지) / THAWED(재개) 기록

    freeze가 적용되면:
    - 모든 프로세스가 커널 수준에서 정지 (SIGSTOP과 다름)
    - CPU 시간을 전혀 소비하지 않음
    - 메모리는 그대로 유지
    - 네트워크 연결도 유지 (타임아웃은 발생 가능)

    사용 사례:
    - 시스템 백업 시 일관된 스냅샷
    - 리소스 절약 (CPU 해제)
    - 디버깅 시 상태 고정
    """

    CGROUP_V2_PATH = "/sys/fs/cgroup"
    CGROUP_V1_PATH = "/sys/fs/cgroup"

    def __init__(self, container_id: str, cgroup_version: int = 2):
        """
        Args:
            container_id: 컨테이너 ID
            cgroup_version: cgroup 버전 (1 또는 2)
        """
        self.container_id = container_id
        self.cgroup_version = cgroup_version

    @property
    def freeze_path(self) -> str:
        """freeze 파일 경로"""
        if self.cgroup_version == 2:
            return (f"{self.CGROUP_V2_PATH}/minidocker/"
                    f"{self.container_id}/cgroup.freeze")
        else:
            return (f"{self.CGROUP_V1_PATH}/freezer/minidocker/"
                    f"{self.container_id}/freezer.state")

    @property
    def freeze_value(self) -> str:
        """freeze 시 기록할 값"""
        return "1" if self.cgroup_version == 2 else "FROZEN"

    @property
    def thaw_value(self) -> str:
        """thaw(해제) 시 기록할 값"""
        return "0" if self.cgroup_version == 2 else "THAWED"

    def pause(self) -> None:
        """
        컨테이너 일시 정지

        모든 프로세스를 freeze하여 CPU 사용을 중단시킵니다.
        """
        try:
            with open(self.freeze_path, 'w') as f:
                f.write(self.freeze_value)
        except (FileNotFoundError, PermissionError) as e:
            raise RuntimeError(f"Failed to pause container: {e}")

    def unpause(self) -> None:
        """
        컨테이너 재개

        freeze된 프로세스를 다시 실행시킵니다.
        """
        try:
            with open(self.freeze_path, 'w') as f:
                f.write(self.thaw_value)
        except (FileNotFoundError, PermissionError) as e:
            raise RuntimeError(f"Failed to unpause container: {e}")

    def is_paused(self) -> bool:
        """
        현재 pause 상태 확인

        Returns:
            True이면 paused 상태
        """
        try:
            with open(self.freeze_path) as f:
                value = f.read().strip()
                if self.cgroup_version == 2:
                    return value == "1"
                else:
                    return value == "FROZEN"
        except (FileNotFoundError, PermissionError):
            return False
