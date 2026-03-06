"""
utils.py - 유틸리티 함수들

도커 구현에 필요한 헬퍼 함수들을 모아둔 모듈입니다.
"""

import os
import sys
import hashlib
import tarfile
import json
from typing import Dict, Any, Optional, Generator
from pathlib import Path


def generate_id(length: int = 64) -> str:
    """
    랜덤 ID 생성 (도커 스타일)

    도커는 SHA256 해시의 64자리 16진수를 ID로 사용합니다.
    """
    import uuid
    data = str(uuid.uuid4()) + str(uuid.uuid4())
    return hashlib.sha256(data.encode()).hexdigest()[:length]


def short_id(full_id: str) -> str:
    """전체 ID에서 짧은 ID (12자리) 추출"""
    return full_id[:12]


def human_readable_size(size_bytes: int) -> str:
    """
    바이트를 사람이 읽기 쉬운 형식으로 변환

    Args:
        size_bytes: 바이트 크기

    Returns:
        "1.5GB", "256MB" 같은 문자열
    """
    for unit in ['B', 'KB', 'MB', 'GB', 'TB']:
        if abs(size_bytes) < 1024.0:
            return f"{size_bytes:.1f}{unit}"
        size_bytes /= 1024.0
    return f"{size_bytes:.1f}PB"


def parse_size(size_str: str) -> int:
    """
    크기 문자열을 바이트로 변환

    Args:
        size_str: "512m", "1g", "1024k" 형식

    Returns:
        바이트 단위 정수
    """
    units = {
        'b': 1,
        'k': 1024,
        'kb': 1024,
        'm': 1024 ** 2,
        'mb': 1024 ** 2,
        'g': 1024 ** 3,
        'gb': 1024 ** 3,
        't': 1024 ** 4,
        'tb': 1024 ** 4,
    }

    size_str = size_str.lower().strip()

    for suffix, multiplier in sorted(units.items(), key=lambda x: -len(x[0])):
        if size_str.endswith(suffix):
            return int(float(size_str[:-len(suffix)]) * multiplier)

    return int(size_str)


def copy_file_with_mode(src: str, dst: str) -> None:
    """파일을 권한, 소유자 정보와 함께 복사"""
    import shutil
    shutil.copy2(src, dst)

    # 소유자 정보 복사 (가능한 경우)
    try:
        stat = os.stat(src)
        os.chown(dst, stat.st_uid, stat.st_gid)
    except (PermissionError, AttributeError):
        pass


def create_tar(source_dir: str, output_path: str,
               compression: str = 'gz') -> None:
    """
    디렉토리를 tar 아카이브로 압축

    Args:
        source_dir: 압축할 디렉토리
        output_path: 출력 파일 경로
        compression: 압축 방식 ('gz', 'bz2', 'xz', '' for none)
    """
    mode = f'w:{compression}' if compression else 'w'

    with tarfile.open(output_path, mode) as tar:
        tar.add(source_dir, arcname='.')


def extract_tar(tar_path: str, dest_dir: str) -> None:
    """
    tar 아카이브 압축 해제

    Args:
        tar_path: tar 파일 경로
        dest_dir: 압축 해제할 디렉토리
    """
    os.makedirs(dest_dir, exist_ok=True)

    # 압축 형식 자동 감지
    with tarfile.open(tar_path, 'r:*') as tar:
        tar.extractall(dest_dir)


def calculate_sha256(file_path: str) -> str:
    """파일의 SHA256 해시 계산"""
    sha256 = hashlib.sha256()

    with open(file_path, 'rb') as f:
        for chunk in iter(lambda: f.read(8192), b''):
            sha256.update(chunk)

    return sha256.hexdigest()


def calculate_dir_sha256(dir_path: str) -> str:
    """
    디렉토리의 SHA256 해시 계산

    모든 파일의 경로와 내용을 해시합니다.
    """
    sha256 = hashlib.sha256()

    for root, dirs, files in sorted(os.walk(dir_path)):
        dirs.sort()
        for filename in sorted(files):
            filepath = os.path.join(root, filename)
            relpath = os.path.relpath(filepath, dir_path)

            # 경로 해시
            sha256.update(relpath.encode())

            # 내용 해시
            with open(filepath, 'rb') as f:
                for chunk in iter(lambda: f.read(8192), b''):
                    sha256.update(chunk)

    return sha256.hexdigest()


def ensure_dir(path: str) -> str:
    """디렉토리가 없으면 생성하고 경로 반환"""
    os.makedirs(path, exist_ok=True)
    return path


def read_json(path: str) -> Dict[str, Any]:
    """JSON 파일 읽기"""
    with open(path, 'r') as f:
        return json.load(f)


def write_json(path: str, data: Dict[str, Any], indent: int = 2) -> None:
    """JSON 파일 쓰기"""
    ensure_dir(os.path.dirname(path))
    with open(path, 'w') as f:
        json.dump(data, f, indent=indent)


def get_process_tree(pid: int) -> list:
    """
    프로세스 트리 조회

    Args:
        pid: 루트 프로세스 PID

    Returns:
        자식 프로세스 PID 리스트
    """
    children = []

    try:
        with open(f'/proc/{pid}/task/{pid}/children', 'r') as f:
            for child_pid in f.read().split():
                child_pid = int(child_pid)
                children.append(child_pid)
                children.extend(get_process_tree(child_pid))
    except (FileNotFoundError, PermissionError):
        pass

    return children


def is_process_running(pid: int) -> bool:
    """프로세스가 실행 중인지 확인"""
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def get_available_port(start: int = 49152, end: int = 65535) -> int:
    """
    사용 가능한 포트 번호 찾기

    Args:
        start: 시작 포트
        end: 끝 포트

    Returns:
        사용 가능한 포트 번호
    """
    import socket

    for port in range(start, end):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind(('', port))
            sock.close()
            return port
        except OSError:
            continue

    raise RuntimeError("No available ports")


def parse_image_reference(ref: str) -> Dict[str, str]:
    """
    이미지 참조 문자열 파싱

    예:
    - "ubuntu" → {"registry": "", "name": "ubuntu", "tag": "latest"}
    - "ubuntu:20.04" → {"registry": "", "name": "ubuntu", "tag": "20.04"}
    - "docker.io/library/ubuntu:20.04" → {"registry": "docker.io", "name": "library/ubuntu", "tag": "20.04"}

    Args:
        ref: 이미지 참조 문자열

    Returns:
        파싱된 컴포넌트 딕셔너리
    """
    result = {
        "registry": "",
        "name": "",
        "tag": "latest",
        "digest": "",
    }

    # 다이제스트 분리
    if '@' in ref:
        ref, result["digest"] = ref.rsplit('@', 1)

    # 태그 분리
    if ':' in ref.split('/')[-1]:
        ref, result["tag"] = ref.rsplit(':', 1)

    # 레지스트리 분리
    parts = ref.split('/')
    if len(parts) > 1 and ('.' in parts[0] or ':' in parts[0]):
        result["registry"] = parts[0]
        result["name"] = '/'.join(parts[1:])
    else:
        result["name"] = ref

    return result


def format_duration(seconds: float) -> str:
    """
    초를 사람이 읽기 쉬운 형식으로 변환

    Args:
        seconds: 초

    Returns:
        "2 hours ago", "3 days ago" 같은 문자열
    """
    if seconds < 60:
        return f"{int(seconds)} seconds ago"
    elif seconds < 3600:
        return f"{int(seconds / 60)} minutes ago"
    elif seconds < 86400:
        return f"{int(seconds / 3600)} hours ago"
    elif seconds < 604800:
        return f"{int(seconds / 86400)} days ago"
    elif seconds < 2592000:
        return f"{int(seconds / 604800)} weeks ago"
    else:
        return f"{int(seconds / 2592000)} months ago"


class ProgressBar:
    """간단한 프로그레스 바"""

    def __init__(self, total: int, prefix: str = '', width: int = 50):
        self.total = total
        self.prefix = prefix
        self.width = width
        self.current = 0

    def update(self, amount: int = 1) -> None:
        self.current += amount
        self._display()

    def set(self, value: int) -> None:
        self.current = value
        self._display()

    def _display(self) -> None:
        if self.total == 0:
            return

        percent = self.current / self.total
        filled = int(self.width * percent)
        bar = '=' * filled + '-' * (self.width - filled)
        sys.stdout.write(f'\r{self.prefix} [{bar}] {percent:.1%}')
        sys.stdout.flush()

        if self.current >= self.total:
            sys.stdout.write('\n')

    def finish(self) -> None:
        self.current = self.total
        self._display()


def stream_file(path: str, chunk_size: int = 8192) -> Generator[bytes, None, None]:
    """파일을 청크 단위로 스트리밍"""
    with open(path, 'rb') as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            yield chunk


class LockFile:
    """
    간단한 파일 기반 락

    동시에 여러 minidocker 프로세스가 실행될 때
    리소스 충돌을 방지합니다.
    """

    def __init__(self, path: str):
        self.path = path
        self.fd: Optional[int] = None

    def __enter__(self):
        import fcntl
        self.fd = os.open(self.path, os.O_CREAT | os.O_RDWR)
        fcntl.flock(self.fd, fcntl.LOCK_EX)
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        import fcntl
        if self.fd is not None:
            fcntl.flock(self.fd, fcntl.LOCK_UN)
            os.close(self.fd)
            try:
                os.remove(self.path)
            except OSError:
                pass
        return False


def setup_logging(verbose: bool = False) -> None:
    """로깅 설정"""
    import logging

    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
    )
