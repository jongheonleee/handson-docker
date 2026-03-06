"""
image.py - 도커 이미지 레이어 시스템 구현

도커 이미지의 핵심은 "레이어(Layer)" 개념입니다.

레이어 시스템의 장점:
1. 공간 효율성: 공통 레이어 공유 (ubuntu 이미지를 여러 컨테이너가 공유)
2. 빠른 빌드: 변경된 레이어만 다시 빌드
3. 빠른 배포: 변경된 레이어만 전송

Union Filesystem (OverlayFS):
- 여러 레이어를 하나의 통합된 파일시스템으로 보여줌
- lowerdir: 읽기 전용 레이어들 (이미지 레이어)
- upperdir: 쓰기 가능 레이어 (컨테이너 레이어)
- workdir: OverlayFS 내부 작업용
- merged: 통합된 뷰

예시:
    Layer 3 (upperdir): 컨테이너 변경사항
    Layer 2 (lowerdir): 애플리케이션
    Layer 1 (lowerdir): Python 설치
    Layer 0 (lowerdir): Ubuntu 베이스
    ─────────────────────────────────
    merged: 모든 레이어가 합쳐진 뷰
"""

import os
import json
import hashlib
import tarfile
import shutil
import uuid
from datetime import datetime
from typing import List, Dict, Optional, Any
from pathlib import Path


# 기본 저장소 경로 (도커는 /var/lib/docker 사용)
DEFAULT_STORAGE_PATH = "/var/lib/minidocker"


class ImageLayer:
    """
    단일 이미지 레이어를 표현하는 클래스

    각 레이어는:
    - 고유 ID (SHA256 해시)
    - 파일시스템 변경사항 (diff)
    - 메타데이터 (생성 명령, 시간 등)
    """

    def __init__(self, layer_id: str, storage_path: str):
        self.layer_id = layer_id
        self.storage_path = storage_path
        self.layer_path = os.path.join(storage_path, "layers", layer_id)

    @property
    def diff_path(self) -> str:
        """레이어의 파일시스템 diff 경로"""
        return os.path.join(self.layer_path, "diff")

    @property
    def metadata_path(self) -> str:
        """레이어 메타데이터 경로"""
        return os.path.join(self.layer_path, "metadata.json")

    def create(self, parent_id: Optional[str] = None, command: str = "") -> None:
        """
        새 레이어 생성

        Args:
            parent_id: 부모 레이어 ID
            command: 이 레이어를 생성한 Dockerfile 명령
        """
        os.makedirs(self.diff_path, exist_ok=True)

        metadata = {
            "id": self.layer_id,
            "parent": parent_id,
            "created": datetime.utcnow().isoformat() + "Z",
            "command": command,
        }

        with open(self.metadata_path, 'w') as f:
            json.dump(metadata, f, indent=2)

    def get_metadata(self) -> Dict[str, Any]:
        """레이어 메타데이터 조회"""
        if os.path.exists(self.metadata_path):
            with open(self.metadata_path) as f:
                return json.load(f)
        return {}

    def get_size(self) -> int:
        """레이어 크기 계산 (바이트)"""
        total = 0
        for dirpath, dirnames, filenames in os.walk(self.diff_path):
            for f in filenames:
                fp = os.path.join(dirpath, f)
                total += os.path.getsize(fp)
        return total


class Image:
    """
    도커 이미지를 표현하는 클래스

    이미지는 레이어들의 스택입니다.
    예: myapp:latest = [ubuntu layer] + [python layer] + [app layer]
    """

    def __init__(self, name: str, tag: str = "latest", storage_path: str = DEFAULT_STORAGE_PATH):
        self.name = name
        self.tag = tag
        self.storage_path = storage_path
        self.full_name = f"{name}:{tag}"

        # 이미지 ID는 설정의 SHA256 해시
        self._image_id = None
        self._layers: List[str] = []

    @property
    def image_id(self) -> str:
        if self._image_id is None:
            self._image_id = self._calculate_id()
        return self._image_id

    @property
    def image_path(self) -> str:
        """이미지 저장 경로"""
        return os.path.join(self.storage_path, "images", self.name, self.tag)

    @property
    def manifest_path(self) -> str:
        """이미지 매니페스트 경로"""
        return os.path.join(self.image_path, "manifest.json")

    def _calculate_id(self) -> str:
        """이미지 ID 계산 (레이어 체인의 해시)"""
        content = json.dumps(self._layers, sort_keys=True)
        return hashlib.sha256(content.encode()).hexdigest()[:12]

    def create(self, layers: List[str], config: Dict[str, Any] = None) -> None:
        """
        새 이미지 생성

        Args:
            layers: 레이어 ID 리스트 (아래부터 위 순서)
            config: 이미지 설정 (CMD, ENV, WORKDIR 등)
        """
        os.makedirs(self.image_path, exist_ok=True)

        self._layers = layers
        self._image_id = self._calculate_id()

        manifest = {
            "id": self.image_id,
            "name": self.name,
            "tag": self.tag,
            "created": datetime.utcnow().isoformat() + "Z",
            "layers": layers,
            "config": config or {
                "Cmd": ["/bin/sh"],
                "Env": ["PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"],
                "WorkingDir": "/",
            }
        }

        with open(self.manifest_path, 'w') as f:
            json.dump(manifest, f, indent=2)

        # 이미지 이름 인덱스 업데이트
        self._update_index()

    def _update_index(self) -> None:
        """이미지 인덱스 파일 업데이트"""
        index_path = os.path.join(self.storage_path, "images", "index.json")

        if os.path.exists(index_path):
            with open(index_path) as f:
                index = json.load(f)
        else:
            index = {}

        index[self.full_name] = {
            "id": self.image_id,
            "path": self.image_path,
        }

        os.makedirs(os.path.dirname(index_path), exist_ok=True)
        with open(index_path, 'w') as f:
            json.dump(index, f, indent=2)

    def load(self) -> Dict[str, Any]:
        """이미지 매니페스트 로드"""
        if os.path.exists(self.manifest_path):
            with open(self.manifest_path) as f:
                manifest = json.load(f)
                self._layers = manifest.get("layers", [])
                self._image_id = manifest.get("id")
                return manifest
        raise FileNotFoundError(f"Image not found: {self.full_name}")

    def get_layers(self) -> List[ImageLayer]:
        """이미지의 모든 레이어 객체 반환"""
        return [ImageLayer(lid, self.storage_path) for lid in self._layers]

    def get_config(self) -> Dict[str, Any]:
        """이미지 설정 반환"""
        manifest = self.load()
        return manifest.get("config", {})


class OverlayFS:
    """
    OverlayFS를 관리하는 클래스

    도커가 컨테이너 파일시스템을 구성하는 핵심 기술입니다.

    OverlayFS 구조:
    ```
    mount -t overlay overlay \
        -o lowerdir=/layer1:/layer2:/layer3,\
           upperdir=/container_rw,\
           workdir=/work \
        /merged
    ```

    - lowerdir: 읽기 전용 (이미지 레이어들, 콜론으로 구분)
    - upperdir: 읽기/쓰기 (컨테이너의 변경사항 저장)
    - workdir: OverlayFS 내부 작업용 (atomic 연산에 필요)
    - merged: 모든 레이어가 합쳐져 보이는 디렉토리

    Copy-on-Write (COW):
    - 읽기: merged에서 파일을 찾음 (upper → lower 순서)
    - 쓰기: lower의 파일을 upper로 복사 후 수정
    - 삭제: upper에 "whiteout" 파일 생성 (character device 0,0)
    """

    def __init__(self, container_id: str, storage_path: str = DEFAULT_STORAGE_PATH):
        self.container_id = container_id
        self.storage_path = storage_path
        self.container_path = os.path.join(storage_path, "containers", container_id)

    @property
    def merged_path(self) -> str:
        """통합 파일시스템 뷰 경로 (컨테이너가 보는 루트)"""
        return os.path.join(self.container_path, "merged")

    @property
    def upper_path(self) -> str:
        """쓰기 레이어 경로 (컨테이너 변경사항)"""
        return os.path.join(self.container_path, "upper")

    @property
    def work_path(self) -> str:
        """OverlayFS 작업 디렉토리"""
        return os.path.join(self.container_path, "work")

    def mount(self, lower_layers: List[str]) -> str:
        """
        OverlayFS 마운트

        여러 이미지 레이어를 하나의 통합된 파일시스템으로 마운트합니다.

        Args:
            lower_layers: 레이어 diff 경로 리스트 (아래부터 위 순서)

        Returns:
            마운트된 merged 경로

        Example:
            >>> overlay = OverlayFS("abc123")
            >>> rootfs = overlay.mount(["/layers/l1/diff", "/layers/l2/diff"])
            # 컨테이너는 rootfs를 루트로 사용
        """
        # 디렉토리 생성
        os.makedirs(self.merged_path, exist_ok=True)
        os.makedirs(self.upper_path, exist_ok=True)
        os.makedirs(self.work_path, exist_ok=True)

        # OverlayFS 마운트 옵션 구성
        # lowerdir는 상위 레이어부터 나열 (역순)
        lowerdir = ":".join(reversed(lower_layers))

        mount_options = f"lowerdir={lowerdir},upperdir={self.upper_path},workdir={self.work_path}"

        # mount 시스템 콜 (Python에서는 subprocess로 대체)
        import subprocess
        result = subprocess.run(
            ["mount", "-t", "overlay", "overlay", "-o", mount_options, self.merged_path],
            capture_output=True,
            text=True
        )

        if result.returncode != 0:
            raise RuntimeError(f"Failed to mount overlay: {result.stderr}")

        return self.merged_path

    def mount_simple(self, lower_layers: List[str]) -> str:
        """
        간단한 파일 복사 방식 (OverlayFS 없이)

        OverlayFS를 사용할 수 없는 환경에서의 폴백 구현입니다.
        실제 도커는 이렇게 하지 않지만, 학습 목적으로 포함합니다.

        Args:
            lower_layers: 레이어 diff 경로 리스트

        Returns:
            merged 경로
        """
        os.makedirs(self.merged_path, exist_ok=True)
        os.makedirs(self.upper_path, exist_ok=True)

        # 각 레이어를 순서대로 복사 (아래 레이어부터)
        for layer_path in lower_layers:
            if os.path.exists(layer_path):
                self._copy_layer(layer_path, self.merged_path)

        return self.merged_path

    def _copy_layer(self, src: str, dst: str) -> None:
        """
        레이어 복사 (whiteout 처리 포함)

        Whiteout 파일:
        - .wh.<filename>: 해당 파일이 삭제되었음을 표시
        - .wh..wh..opq: 해당 디렉토리가 불투명(opaque)임을 표시
        """
        for item in os.listdir(src):
            s = os.path.join(src, item)
            d = os.path.join(dst, item)

            # Whiteout 파일 처리
            if item.startswith('.wh.'):
                if item == '.wh..wh..opq':
                    # 디렉토리 불투명 마커 - 하위 내용 삭제
                    if os.path.exists(dst):
                        shutil.rmtree(dst)
                        os.makedirs(dst)
                else:
                    # 파일 삭제 마커
                    target = item[4:]  # '.wh.' 제거
                    target_path = os.path.join(dst, target)
                    if os.path.exists(target_path):
                        if os.path.isdir(target_path):
                            shutil.rmtree(target_path)
                        else:
                            os.remove(target_path)
                continue

            # 일반 파일/디렉토리 복사
            if os.path.isdir(s):
                os.makedirs(d, exist_ok=True)
                self._copy_layer(s, d)
            else:
                shutil.copy2(s, d)

    def umount(self) -> None:
        """OverlayFS 언마운트"""
        import subprocess
        subprocess.run(["umount", self.merged_path], capture_output=True)

    def cleanup(self) -> None:
        """컨테이너 파일시스템 정리"""
        try:
            self.umount()
        except:
            pass

        if os.path.exists(self.container_path):
            shutil.rmtree(self.container_path)

    def get_diff(self) -> List[str]:
        """
        컨테이너의 변경사항 목록 반환

        docker diff 명령의 구현입니다.
        upper 레이어의 내용을 분석합니다.

        Returns:
            변경된 파일 목록 (A: 추가, C: 변경, D: 삭제)
        """
        changes = []

        for root, dirs, files in os.walk(self.upper_path):
            rel_root = os.path.relpath(root, self.upper_path)
            if rel_root == '.':
                rel_root = ''

            for f in files:
                rel_path = os.path.join(rel_root, f) if rel_root else f

                if f.startswith('.wh.'):
                    # 삭제된 파일
                    if f != '.wh..wh..opq':
                        original = f[4:]
                        changes.append(f"D /{os.path.join(rel_root, original)}")
                else:
                    # 추가 또는 변경된 파일
                    changes.append(f"A /{rel_path}")

        return changes


class ImageBuilder:
    """
    Dockerfile로부터 이미지를 빌드하는 클래스

    docker build 명령의 내부 구현입니다.

    Dockerfile 명령어 처리:
    - FROM: 베이스 이미지 설정
    - RUN: 명령 실행 후 새 레이어 생성
    - COPY/ADD: 파일 복사 후 새 레이어 생성
    - ENV: 환경 변수 설정
    - WORKDIR: 작업 디렉토리 설정
    - CMD/ENTRYPOINT: 시작 명령 설정
    - EXPOSE: 포트 노출 선언
    """

    def __init__(self, storage_path: str = DEFAULT_STORAGE_PATH):
        self.storage_path = storage_path
        self.layers: List[str] = []
        self.config: Dict[str, Any] = {
            "Env": [],
            "Cmd": None,
            "Entrypoint": None,
            "WorkingDir": "/",
            "ExposedPorts": {},
            "Labels": {},
        }

    def build(self, dockerfile_path: str, context_path: str, tag: str) -> Image:
        """
        Dockerfile로부터 이미지 빌드

        Args:
            dockerfile_path: Dockerfile 경로
            context_path: 빌드 컨텍스트 경로
            tag: 이미지 태그 (name:tag 형식)

        Returns:
            생성된 Image 객체
        """
        with open(dockerfile_path) as f:
            dockerfile_content = f.read()

        instructions = self._parse_dockerfile(dockerfile_content)

        for instruction, args in instructions:
            self._execute_instruction(instruction, args, context_path)

        # 이미지 생성
        name, image_tag = tag.split(':') if ':' in tag else (tag, 'latest')
        image = Image(name, image_tag, self.storage_path)
        image.create(self.layers, self.config)

        return image

    def _parse_dockerfile(self, content: str) -> List[tuple]:
        """
        Dockerfile 파싱

        Returns:
            (명령어, 인자) 튜플 리스트
        """
        instructions = []
        current_instruction = None
        current_args = []

        for line in content.split('\n'):
            line = line.strip()

            # 빈 줄, 주석 무시
            if not line or line.startswith('#'):
                continue

            # 줄 연속 처리
            if line.endswith('\\'):
                if current_instruction:
                    current_args.append(line[:-1].strip())
                continue

            # 새 명령어 시작
            if current_instruction:
                current_args.append(line)
                instructions.append((current_instruction, ' '.join(current_args)))
                current_instruction = None
                current_args = []

            parts = line.split(None, 1)
            if len(parts) >= 1:
                instruction = parts[0].upper()
                args = parts[1] if len(parts) > 1 else ''

                if line.endswith('\\'):
                    current_instruction = instruction
                    current_args = [args[:-1].strip()]
                else:
                    instructions.append((instruction, args))

        return instructions

    def _execute_instruction(self, instruction: str, args: str, context_path: str) -> None:
        """Dockerfile 명령어 실행"""
        handlers = {
            'FROM': self._handle_from,
            'RUN': self._handle_run,
            'COPY': self._handle_copy,
            'ADD': self._handle_add,
            'ENV': self._handle_env,
            'WORKDIR': self._handle_workdir,
            'CMD': self._handle_cmd,
            'ENTRYPOINT': self._handle_entrypoint,
            'EXPOSE': self._handle_expose,
            'LABEL': self._handle_label,
            'USER': self._handle_user,
            'VOLUME': self._handle_volume,
        }

        handler = handlers.get(instruction)
        if handler:
            handler(args, context_path)

    def _handle_from(self, args: str, context_path: str) -> None:
        """FROM 명령어 처리 - 베이스 이미지 설정"""
        # args: "ubuntu:20.04" 또는 "ubuntu:20.04 AS builder"
        parts = args.split()
        image_ref = parts[0]

        if image_ref.lower() == 'scratch':
            # scratch는 빈 이미지
            self.layers = []
        else:
            # 베이스 이미지 로드
            name, tag = image_ref.split(':') if ':' in image_ref else (image_ref, 'latest')
            base_image = Image(name, tag, self.storage_path)
            try:
                base_image.load()
                self.layers = list(base_image._layers)
                self.config = base_image.get_config()
            except FileNotFoundError:
                # 이미지가 없으면 빈 상태로 시작
                self.layers = []

    def _handle_run(self, args: str, context_path: str) -> None:
        """
        RUN 명령어 처리 - 명령 실행 후 새 레이어 생성

        실제로는 컨테이너를 생성하고 명령을 실행한 후
        파일시스템 변경사항을 새 레이어로 커밋합니다.
        """
        layer_id = self._generate_layer_id(f"RUN {args}")
        layer = ImageLayer(layer_id, self.storage_path)
        layer.create(
            parent_id=self.layers[-1] if self.layers else None,
            command=f"RUN {args}"
        )
        self.layers.append(layer_id)

    def _handle_copy(self, args: str, context_path: str) -> None:
        """COPY 명령어 처리 - 파일 복사"""
        # args: "src dst" 또는 "--chown=user:group src dst"
        parts = args.split()

        # 옵션 파싱
        options = {}
        while parts and parts[0].startswith('--'):
            opt = parts.pop(0)
            if '=' in opt:
                key, value = opt[2:].split('=', 1)
                options[key] = value

        if len(parts) < 2:
            return

        *srcs, dst = parts

        layer_id = self._generate_layer_id(f"COPY {args}")
        layer = ImageLayer(layer_id, self.storage_path)
        layer.create(
            parent_id=self.layers[-1] if self.layers else None,
            command=f"COPY {args}"
        )

        # 파일 복사
        for src in srcs:
            src_path = os.path.join(context_path, src)
            dst_path = os.path.join(layer.diff_path, dst.lstrip('/'))

            os.makedirs(os.path.dirname(dst_path), exist_ok=True)

            if os.path.isdir(src_path):
                shutil.copytree(src_path, dst_path)
            else:
                shutil.copy2(src_path, dst_path)

        self.layers.append(layer_id)

    def _handle_add(self, args: str, context_path: str) -> None:
        """ADD 명령어 처리 - COPY와 유사하지만 URL 지원, tar 자동 해제"""
        # 간단히 COPY로 위임
        self._handle_copy(args, context_path)

    def _handle_env(self, args: str, context_path: str) -> None:
        """ENV 명령어 처리 - 환경 변수 설정"""
        # args: "KEY=value" 또는 "KEY value"
        if '=' in args:
            self.config.setdefault("Env", []).append(args)
        else:
            parts = args.split(None, 1)
            if len(parts) == 2:
                self.config.setdefault("Env", []).append(f"{parts[0]}={parts[1]}")

    def _handle_workdir(self, args: str, context_path: str) -> None:
        """WORKDIR 명령어 처리 - 작업 디렉토리 설정"""
        self.config["WorkingDir"] = args

    def _handle_cmd(self, args: str, context_path: str) -> None:
        """CMD 명령어 처리 - 기본 실행 명령"""
        if args.startswith('['):
            # JSON 배열 형식
            self.config["Cmd"] = json.loads(args)
        else:
            # 쉘 형식
            self.config["Cmd"] = ["/bin/sh", "-c", args]

    def _handle_entrypoint(self, args: str, context_path: str) -> None:
        """ENTRYPOINT 명령어 처리 - 진입점 설정"""
        if args.startswith('['):
            self.config["Entrypoint"] = json.loads(args)
        else:
            self.config["Entrypoint"] = ["/bin/sh", "-c", args]

    def _handle_expose(self, args: str, context_path: str) -> None:
        """EXPOSE 명령어 처리 - 포트 노출 선언"""
        for port in args.split():
            if '/' not in port:
                port = f"{port}/tcp"
            self.config.setdefault("ExposedPorts", {})[port] = {}

    def _handle_label(self, args: str, context_path: str) -> None:
        """LABEL 명령어 처리 - 메타데이터 레이블"""
        # args: "key=value" 또는 "key1=value1 key2=value2"
        for item in args.split():
            if '=' in item:
                key, value = item.split('=', 1)
                self.config.setdefault("Labels", {})[key] = value.strip('"\'')

    def _handle_user(self, args: str, context_path: str) -> None:
        """USER 명령어 처리 - 실행 사용자 설정"""
        self.config["User"] = args

    def _handle_volume(self, args: str, context_path: str) -> None:
        """VOLUME 명령어 처리 - 볼륨 마운트 포인트 선언"""
        if args.startswith('['):
            volumes = json.loads(args)
        else:
            volumes = args.split()

        for vol in volumes:
            self.config.setdefault("Volumes", {})[vol] = {}

    def _generate_layer_id(self, content: str) -> str:
        """레이어 ID 생성 (SHA256 해시)"""
        data = f"{content}:{datetime.utcnow().isoformat()}:{uuid.uuid4()}"
        return hashlib.sha256(data.encode()).hexdigest()[:64]


class ImageManager:
    """이미지 관리 유틸리티"""

    def __init__(self, storage_path: str = DEFAULT_STORAGE_PATH):
        self.storage_path = storage_path

    def list_images(self) -> List[Dict[str, Any]]:
        """
        모든 이미지 목록 반환

        docker images 명령의 구현입니다.
        """
        index_path = os.path.join(self.storage_path, "images", "index.json")

        if not os.path.exists(index_path):
            return []

        with open(index_path) as f:
            index = json.load(f)

        images = []
        for name, info in index.items():
            image_name, tag = name.rsplit(':', 1)
            image = Image(image_name, tag, self.storage_path)
            try:
                manifest = image.load()
                layers = image.get_layers()
                size = sum(l.get_size() for l in layers)

                images.append({
                    "repository": image_name,
                    "tag": tag,
                    "id": manifest.get("id", "")[:12],
                    "created": manifest.get("created", ""),
                    "size": size,
                })
            except FileNotFoundError:
                pass

        return images

    def pull_image(self, image_ref: str) -> Image:
        """
        레지스트리에서 이미지 풀

        docker pull 명령의 구현입니다.
        실제로는 레지스트리 API를 호출해야 하지만,
        여기서는 로컬 rootfs를 이미지로 변환하는 기능을 제공합니다.
        """
        # 간단한 구현: 로컬 파일시스템에서 이미지 생성
        name, tag = image_ref.split(':') if ':' in image_ref else (image_ref, 'latest')
        return Image(name, tag, self.storage_path)

    def remove_image(self, image_ref: str) -> None:
        """
        이미지 삭제

        docker rmi 명령의 구현입니다.
        """
        name, tag = image_ref.split(':') if ':' in image_ref else (image_ref, 'latest')
        image = Image(name, tag, self.storage_path)

        if os.path.exists(image.image_path):
            shutil.rmtree(image.image_path)

        # 인덱스 업데이트
        index_path = os.path.join(self.storage_path, "images", "index.json")
        if os.path.exists(index_path):
            with open(index_path) as f:
                index = json.load(f)

            full_name = f"{name}:{tag}"
            if full_name in index:
                del index[full_name]

            with open(index_path, 'w') as f:
                json.dump(index, f, indent=2)

    def import_rootfs(self, rootfs_path: str, image_ref: str) -> Image:
        """
        rootfs 디렉토리를 이미지로 임포트

        docker import 명령과 유사합니다.

        Args:
            rootfs_path: 임포트할 루트 파일시스템 경로
            image_ref: 생성할 이미지 이름 (name:tag)

        Returns:
            생성된 Image 객체
        """
        name, tag = image_ref.split(':') if ':' in image_ref else (image_ref, 'latest')

        # 단일 레이어 생성
        layer_id = hashlib.sha256(
            f"{rootfs_path}:{datetime.utcnow().isoformat()}".encode()
        ).hexdigest()[:64]

        layer = ImageLayer(layer_id, self.storage_path)
        layer.create(command=f"Imported from {rootfs_path}")

        # rootfs 복사
        shutil.copytree(rootfs_path, layer.diff_path, dirs_exist_ok=True)

        # 이미지 생성
        image = Image(name, tag, self.storage_path)
        image.create([layer_id])

        return image

    def export_image(self, image_ref: str, output_path: str) -> None:
        """
        이미지를 tar 파일로 내보내기

        docker save 명령의 구현입니다.
        """
        name, tag = image_ref.split(':') if ':' in image_ref else (image_ref, 'latest')
        image = Image(name, tag, self.storage_path)
        image.load()

        with tarfile.open(output_path, 'w:gz') as tar:
            # 매니페스트 추가
            tar.add(image.manifest_path, arcname='manifest.json')

            # 각 레이어 추가
            for layer in image.get_layers():
                tar.add(layer.layer_path, arcname=f"layers/{layer.layer_id}")
